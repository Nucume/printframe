# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Nucume
"""PrintFrame: a PDF viewer that prints exactly the part you frame."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from html import escape
from pathlib import Path

import pymupdf
from PySide6.QtCore import QObject, QSettings, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (QAction, QColor, QDesktopServices, QIcon, QKeySequence, QPainter,
                           QPixmap)
from PySide6.QtWidgets import (QApplication, QButtonGroup, QCheckBox, QComboBox,
                               QDoubleSpinBox, QFileDialog, QFormLayout, QFrame, QGridLayout,
                               QGroupBox, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMainWindow, QMessageBox, QProgressBar,
                               QPushButton, QRadioButton, QScrollArea, QSizePolicy, QSpinBox,
                               QSplitter, QStyle, QToolBar, QToolButton, QVBoxLayout, QWidget)

from . import layout as L
from . import printers as P
from .layout import PT_PER_MM
from .views import PageView, SheetPreview, render, to_qpixmap

APP = "PrintFrame"
COMMON_OPTIONS = ["Duplex", "sides", "Resolution", "cupsPrintQuality", "print-quality",
                  "ColorModel", "print-color-mode", "InputSlot", "media-source",
                  "MediaType", "media-type", "OutputBin"]


def mm(pt: float) -> float:
    return pt / PT_PER_MM


def pt(mm_: float) -> float:
    return mm_ * PT_PER_MM


def parse_ranges(text: str, n: int) -> list[int]:
    """'1-3, 5, 8-' -> zero-based page indices."""
    out: list[int] = []
    for part in text.replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, _, b = part.partition("-")
            a = int(a) if a.strip() else 1
            b = int(b) if b.strip() else n
        else:
            a = b = int(part)
        for i in range(max(a, 1), min(b, n) + 1):
            if i - 1 not in out:
                out.append(i - 1)
    return out


class Bus(QObject):
    """Results from worker threads, delivered on the GUI thread."""
    status = Signal(str, object)        # printer name, Status
    job = Signal(int, int, str)         # job id, state, message
    printer_loaded = Signal(object)     # Printer or Exception


def run_bg(fn, *args):
    threading.Thread(target=fn, args=args, daemon=True).start()


def section(title: str) -> tuple[QGroupBox, QVBoxLayout]:
    box = QGroupBox(title)
    lay = QVBoxLayout(box)
    lay.setContentsMargins(10, 8, 10, 10)
    lay.setSpacing(6)
    return box, lay


def mm_spin(lo=-2000.0, hi=2000.0, dec=1) -> QDoubleSpinBox:
    s = QDoubleSpinBox()
    s.setRange(lo, hi)
    s.setDecimals(dec)
    s.setSuffix(" mm")
    s.setSingleStep(1.0)
    s.setKeyboardTracking(False)
    s.setAccelerated(True)
    return s


class TonerBar(QWidget):
    def __init__(self, marker: P.Marker):
        super().__init__()
        self.m = marker
        self.setFixedHeight(16)
        self.setToolTip(f"{marker.name}: {marker.level}%" if marker.level >= 0 else marker.name)

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = self.rect().adjusted(0, 3, -1, -3)
        p.setPen(QColor("#888"))
        p.setBrush(QColor(0, 0, 0, 0))
        p.drawRoundedRect(r, 3, 3)
        lvl = self.m.level
        if lvl >= 0:
            fill = r.adjusted(1, 1, -1, -1)
            fill.setWidth(int(fill.width() * min(lvl, 100) / 100))
            c = QColor(self.m.color)
            if c == QColor("#FFFF00"):
                c = QColor("#e8d400")
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(c)
            p.drawRoundedRect(fill, 2, 2)
        p.end()


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP)
        self.settings = QSettings(APP, APP)
        self.bus = Bus()
        self.bus.status.connect(self._on_status)
        self.bus.job.connect(self._on_job)
        self.bus.printer_loaded.connect(self._on_printer_loaded)

        self.doc: pymupdf.Document | None = None
        self.path: str | None = None
        self.pno = 0
        self.printer: P.Printer | None = None
        self.status: P.Status | None = None
        self.option_boxes: dict[str, QComboBox] = {}
        self.placement = L.Placement()
        self.jobs: dict[int, str] = {}
        self._syncing = False

        self._build_ui()
        self._build_actions()
        self._restore()

        self.preview_timer = QTimer(self, singleShot=True, interval=25)
        self.preview_timer.timeout.connect(self.update_preview)
        self.status_timer = QTimer(self, interval=5000)
        self.status_timer.timeout.connect(self.poll_status)
        self.status_timer.start()
        self.job_timer = QTimer(self, interval=1000)
        self.job_timer.timeout.connect(self.poll_jobs)

        self.load_printers()
        self.setAcceptDrops(True)

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        self.thumbs = QListWidget()
        self.thumbs.setViewMode(QListWidget.ViewMode.IconMode)
        self.thumbs.setFlow(QListWidget.Flow.TopToBottom)
        self.thumbs.setWrapping(False)
        self.thumbs.setMovement(QListWidget.Movement.Static)
        self.thumbs.setIconSize(QSize(110, 150))
        self.thumbs.setSpacing(6)
        self.thumbs.setMinimumWidth(140)
        self.thumbs.setMaximumWidth(200)
        self.thumbs.currentRowChanged.connect(lambda r: r >= 0 and self.go_to(r))
        self._thumb_next = 0
        self.thumb_timer = QTimer(self, interval=0)
        self.thumb_timer.timeout.connect(self._render_thumbs)

        self.view = PageView()
        self.view.frame.changed.connect(self._on_frame_changed)
        self.view.frame.released.connect(self._on_frame_changed)
        self.view.pageStep.connect(lambda d: self.go_to(self.pno + d))
        self.view.nudge.connect(self._nudge)
        self.view.zoomChanged.connect(lambda s: self.zoom_label.setText(f"{s * 100 / (96 / 72):.0f}%"))

        self.empty = QLabel("Open a PDF (Ctrl+O) or drop one here")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setStyleSheet("color:#9aa0a6; font-size:15px; background:#3a3d42")

        self.center = QWidget()
        cl = QVBoxLayout(self.center)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.addWidget(self.empty)
        cl.addWidget(self.view)
        self.view.hide()

        # right panel -------------------------------------------------------
        self.preview = SheetPreview()
        self.preview.placed.connect(self._on_preview_placed)
        self.preview.setMinimumHeight(260)

        panel = QWidget()
        pl = QVBoxLayout(panel)
        pl.setContentsMargins(8, 8, 8, 8)
        pl.setSpacing(10)
        pl.addWidget(self._region_box())
        pl.addWidget(self._sheet_box())
        pl.addWidget(self._printer_box())
        pl.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(panel)
        scroll.setFrameShape(QFrame.Shape.NoFrame)

        self.warn = QLabel()
        self.warn.setWordWrap(True)
        self.warn.setStyleSheet("color:#e8a33d; padding:2px 4px")
        self.warn.hide()

        self.print_btn = QPushButton("Print")
        self.print_btn.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_DialogApplyButton))
        self.print_btn.setMinimumHeight(36)
        self.print_btn.setStyleSheet("QPushButton{font-weight:600; font-size:14px}")
        self.print_btn.clicked.connect(self.do_print)
        self.save_btn = QPushButton("Save as PDF…")
        self.save_btn.clicked.connect(self.save_pdf)
        btns = QHBoxLayout()
        btns.addWidget(self.save_btn)
        btns.addWidget(self.print_btn, 1)

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(4)
        head = QLabel("What will print")
        head.setStyleSheet("font-weight:600; padding:6px 8px 0 8px")
        rl.addWidget(head)
        rl.addWidget(self.preview, 3)
        rl.addWidget(self.warn)
        rl.addWidget(scroll, 4)
        bw = QWidget()
        bw.setLayout(btns)
        btns.setContentsMargins(8, 4, 8, 8)
        rl.addWidget(bw)
        right.setMinimumWidth(360)

        split = QSplitter()
        split.addWidget(self.thumbs)
        split.addWidget(self.center)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        split.setSizes([160, 820, 400])
        self.splitter = split
        self.setCentralWidget(split)

        self.job_label = QLabel()
        self.job_cancel = QPushButton("Cancel job")
        self.job_cancel.clicked.connect(self.cancel_jobs)
        self.job_cancel.hide()
        self.statusBar().addPermanentWidget(self.job_label)
        self.statusBar().addPermanentWidget(self.job_cancel)

    def _region_box(self) -> QGroupBox:
        box, lay = section("Region on the page")
        row = QHBoxLayout()
        self.size_combo = QComboBox()
        self.size_combo.addItem("Whole page", "page")
        for name, (w, h) in L.REGION_PRESETS.items():
            self.size_combo.addItem(f"{name}  ({w:g} × {h:g} mm)", name)
        self.size_combo.addItem("Custom (drag the edges)", "custom")
        self.size_combo.setCurrentIndex(self.size_combo.findData("A6"))
        self.size_combo.currentIndexChanged.connect(self._on_size_preset)
        row.addWidget(self.size_combo, 1)
        self.orient_btn = QToolButton()
        self.orient_btn.setCheckable(True)
        self.orient_btn.setText("Portrait")
        self.orient_btn.setToolTip("Turn the frame between portrait and landscape (R)")
        self.orient_btn.toggled.connect(self._on_orientation)
        self.orient_btn.setMinimumWidth(80)
        row.addWidget(self.orient_btn)
        lay.addLayout(row)

        g = QGridLayout()
        self.w_spin, self.h_spin = mm_spin(1, 5000), mm_spin(1, 5000)
        self.x_spin, self.y_spin = mm_spin(), mm_spin()
        for s in (self.w_spin, self.h_spin):
            s.valueChanged.connect(self._on_size_spin)
        for s in (self.x_spin, self.y_spin):
            s.valueChanged.connect(self._on_pos_spin)
        g.addWidget(QLabel("Width"), 0, 0); g.addWidget(self.w_spin, 0, 1)
        g.addWidget(QLabel("Height"), 0, 2); g.addWidget(self.h_spin, 0, 3)
        g.addWidget(QLabel("Left"), 1, 0); g.addWidget(self.x_spin, 1, 1)
        g.addWidget(QLabel("Top"), 1, 2); g.addWidget(self.y_spin, 1, 3)
        lay.addLayout(g)

        row = QHBoxLayout()
        self.snap_check = QCheckBox("Snap to page edges and centre")
        self.snap_check.setChecked(True)
        self.snap_check.setToolTip("Hold Shift while dragging to move freely")
        self.snap_check.toggled.connect(lambda v: setattr(self.view.frame, "snapping", v))
        row.addWidget(self.snap_check, 1)
        c = QPushButton("Centre")
        c.clicked.connect(self._center_frame)
        row.addWidget(c)
        lay.addLayout(row)

        hint = QLabel("Drag the frame, click to move it there, arrows nudge 1 mm "
                      "(Shift 10 mm, Alt 0.1 mm).")
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#8a9099; font-size:11px")
        lay.addWidget(hint)

        prow = QHBoxLayout()
        self.pages_group = QButtonGroup(self)
        self.pages_current = QRadioButton("This page")
        self.pages_all = QRadioButton("All")
        self.pages_range = QRadioButton("Pages")
        self.range_edit = QLineEdit()
        self.range_edit.setPlaceholderText("1-3, 5")
        self.range_edit.textEdited.connect(lambda _: self.pages_range.setChecked(True))
        self.range_edit.textChanged.connect(self.schedule_preview)
        for i, b in enumerate((self.pages_current, self.pages_all, self.pages_range)):
            self.pages_group.addButton(b, i)
            prow.addWidget(b)
        self.pages_current.setChecked(True)
        self.pages_group.idToggled.connect(lambda *_: self.schedule_preview())
        prow.addWidget(self.range_edit, 1)
        lay.addLayout(prow)
        return box

    def _sheet_box(self) -> QGroupBox:
        box, lay = section("Sheet")
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        prow = QHBoxLayout()
        self.paper_combo = QComboBox()
        self.paper_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.paper_combo.setMinimumContentsLength(16)
        self.paper_combo.currentIndexChanged.connect(self._on_paper)
        prow.addWidget(self.paper_combo, 1)
        self.sheet_orient = QToolButton()
        self.sheet_orient.setCheckable(True)
        self.sheet_orient.setText("Portrait")
        self.sheet_orient.setMinimumWidth(80)
        self.sheet_orient.toggled.connect(self._on_sheet_orient)
        prow.addWidget(self.sheet_orient)
        form.addRow("Paper", prow)
        self.follow_check = QCheckBox("Match paper to region size")
        self.follow_check.setChecked(True)
        self.follow_check.setToolTip("Pick the printer's paper that has the region's size, "
                                     "e.g. an A6 region prints on A6 paper")
        self.follow_check.toggled.connect(lambda v: v and self._match_paper())
        form.addRow("", self.follow_check)

        srow = QHBoxLayout()
        self.scale_combo = QComboBox()
        self.scale_combo.addItem("Actual size (100%)", "actual")
        self.scale_combo.addItem("Fit to printable area", "fit")
        self.scale_combo.addItem("Custom", "custom")
        self.scale_combo.currentIndexChanged.connect(self._on_scale)
        self.scale_spin = QDoubleSpinBox()
        self.scale_spin.setRange(1, 1000)
        self.scale_spin.setSuffix(" %")
        self.scale_spin.setValue(100)
        self.scale_spin.setKeyboardTracking(False)
        self.scale_spin.setEnabled(False)
        self.scale_spin.valueChanged.connect(self._on_scale)
        srow.addWidget(self.scale_combo, 1)
        srow.addWidget(self.scale_spin)
        form.addRow("Scale", srow)

        grid = QGridLayout()
        grid.setSpacing(2)
        self.anchor_group = QButtonGroup(self)
        arrows = ["↖", "↑", "↗", "←", "•", "→", "↙", "↓", "↘"]
        for i, (name, a) in enumerate(zip(L.ANCHORS, arrows)):
            b = QToolButton()
            b.setText(a)
            b.setCheckable(True)
            b.setFixedSize(26, 22)
            b.setToolTip(f"Put it {name.replace('-', ' ')} on the sheet")
            self.anchor_group.addButton(b, i)
            grid.addWidget(b, i // 3, i % 3)
        self.anchor_group.idClicked.connect(self._on_anchor)
        arow = QHBoxLayout()
        arow.addLayout(grid)
        ac = QVBoxLayout()
        self.px_spin, self.py_spin = mm_spin(), mm_spin()
        for s in (self.px_spin, self.py_spin):
            s.valueChanged.connect(self._on_place_spin)
        f2 = QFormLayout()
        f2.addRow("Left", self.px_spin)
        f2.addRow("Top", self.py_spin)
        ac.addLayout(f2)
        arow.addLayout(ac, 1)
        form.addRow("Position", arow)
        self.printable_check = QCheckBox("Align to the printable area, not the paper edge")
        self.printable_check.setChecked(True)
        self.printable_check.toggled.connect(self._on_placement_opts)
        form.addRow("", self.printable_check)
        mrow = QHBoxLayout()
        self.marks_check = QCheckBox("Crop marks")
        self.outline_check = QCheckBox("Cut line")
        self.marks_check.toggled.connect(self.schedule_preview)
        self.outline_check.toggled.connect(self.schedule_preview)
        mrow.addWidget(self.marks_check)
        mrow.addWidget(self.outline_check)
        mrow.addStretch(1)
        form.addRow("Extras", mrow)
        lay.addLayout(form)
        tip = QLabel("Drag the cut-out in the preview to put it anywhere on the sheet.")
        tip.setWordWrap(True)
        tip.setStyleSheet("color:#8a9099; font-size:11px")
        lay.addWidget(tip)
        return box

    def _printer_box(self) -> QGroupBox:
        box, lay = section("Printer")
        row = QHBoxLayout()
        self.printer_combo = QComboBox()
        self.printer_combo.currentIndexChanged.connect(self._on_printer_selected)
        row.addWidget(self.printer_combo, 1)
        rb = QToolButton()
        rb.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_BrowserReload))
        rb.setToolTip("Look for printers again")
        rb.clicked.connect(self.load_printers)
        row.addWidget(rb)
        qb = QToolButton()
        qb.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_FileDialogDetailedView))
        qb.setToolTip("Open this printer's queue in CUPS (browser)")
        qb.clicked.connect(lambda: self.printer and QDesktopServices.openUrl(
            QUrl(f"http://localhost:631/printers/{self.printer.name}")))
        row.addWidget(qb)
        lay.addLayout(row)

        self.state_label = QLabel("…")
        self.state_label.setWordWrap(True)
        self.state_label.setTextFormat(Qt.TextFormat.RichText)
        lay.addWidget(self.state_label)
        self.toner_box = QWidget()
        self.toner_lay = QGridLayout(self.toner_box)
        self.toner_lay.setContentsMargins(0, 0, 0, 0)
        self.toner_lay.setHorizontalSpacing(8)
        self.toner_lay.setVerticalSpacing(2)
        lay.addWidget(self.toner_box)
        self.loaded_label = QLabel()
        self.loaded_label.setWordWrap(True)
        self.loaded_label.setStyleSheet("color:#8a9099")
        lay.addWidget(self.loaded_label)

        self.opts_form = QFormLayout()
        self.opts_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.copies = QSpinBox()
        self.copies.setRange(1, 999)
        crow = QHBoxLayout()
        crow.addWidget(self.copies)
        self.collate = QCheckBox("Collate")
        self.collate.setChecked(True)
        self.reverse = QCheckBox("Reverse order")
        crow.addWidget(self.collate)
        crow.addWidget(self.reverse)
        crow.addStretch(1)
        self.opts_form.addRow("Copies", crow)
        lay.addLayout(self.opts_form)

        self.more_btn = QToolButton()
        self.more_btn.setText("More printer options")
        self.more_btn.setCheckable(True)
        self.more_btn.setArrowType(Qt.ArrowType.RightArrow)
        self.more_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.more_btn.setStyleSheet("QToolButton{border:none}")
        lay.addWidget(self.more_btn)
        self.more_w = QWidget()
        self.more_form = QFormLayout(self.more_w)
        self.more_form.setContentsMargins(0, 0, 0, 0)
        self.more_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.more_w.hide()
        self.more_btn.toggled.connect(lambda v: (self.more_w.setVisible(v), self.more_btn.setArrowType(
            Qt.ArrowType.DownArrow if v else Qt.ArrowType.RightArrow)))
        lay.addWidget(self.more_w)
        return box

    def _build_actions(self):
        tb = QToolBar("Main")
        tb.setMovable(False)
        tb.setIconSize(QSize(18, 18))
        self.addToolBar(tb)
        st = self.style()

        def act(text, icon, shortcut, fn, tip=None):
            a = QAction(st.standardIcon(icon) if icon is not None else QIcon(), text, self)
            if shortcut:
                a.setShortcut(QKeySequence(shortcut))
            a.triggered.connect(fn)
            a.setToolTip(tip or text)
            tb.addAction(a)
            return a

        act("Open", QStyle.StandardPixmap.SP_DialogOpenButton, "Ctrl+O", self.open_dialog)
        tb.addSeparator()
        act("Previous page", QStyle.StandardPixmap.SP_ArrowUp, None, lambda: self.go_to(self.pno - 1))
        self.page_spin = QSpinBox()
        self.page_spin.setMinimum(1)
        self.page_spin.setKeyboardTracking(False)
        self.page_spin.valueChanged.connect(lambda v: self.go_to(v - 1))
        tb.addWidget(self.page_spin)
        self.page_count = QLabel(" / 0 ")
        tb.addWidget(self.page_count)
        act("Next page", QStyle.StandardPixmap.SP_ArrowDown, None, lambda: self.go_to(self.pno + 1))
        tb.addSeparator()
        act("−", None, "Ctrl+-", lambda: self.view.zoom_by(1 / 1.2))
        self.zoom_label = QLabel(" 100% ")
        self.zoom_label.setMinimumWidth(48)
        self.zoom_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        tb.addWidget(self.zoom_label)
        act("+", None, "Ctrl++", lambda: self.view.zoom_by(1.2))
        act("Fit page", None, "Ctrl+0", lambda: self.view.fit("page"))
        act("Fit width", None, "Ctrl+9", lambda: self.view.fit("width"))
        tb.addSeparator()
        act("Save as PDF…", QStyle.StandardPixmap.SP_DialogSaveButton, "Ctrl+S", self.save_pdf,
            "Save exactly what would print as a PDF")
        act("Print", None, "Ctrl+P", self.do_print)
        rot = QAction(self)
        rot.setShortcut(QKeySequence("R"))
        rot.triggered.connect(self.orient_btn.toggle)
        self.addAction(rot)

    # ------------------------------------------------------------------ documents
    def open_dialog(self):
        start = self.settings.value("last_dir", str(Path.home()))
        path, _ = QFileDialog.getOpenFileName(
            self, "Open", start,
            "Documents (*.pdf *.xps *.oxps *.epub *.cbz *.fb2 *.svg *.png *.jpg *.jpeg *.tif *.tiff *.bmp *.gif *.webp);;All files (*)")
        if path:
            self.open_file(path)

    def open_file(self, path: str):
        try:
            doc = L.open_document(path)
        except Exception as exc:
            QMessageBox.warning(self, APP, f"Could not open {path}:\n{exc}")
            return
        if self.doc:
            self.doc.close()
        self.doc, self.path = doc, path
        self.settings.setValue("last_dir", str(Path(path).parent))
        self.setWindowTitle(f"{Path(path).name} — {APP}")
        self.empty.hide()
        self.view.show()
        self.page_spin.blockSignals(True)
        self.page_spin.setMaximum(len(doc))
        self.page_spin.blockSignals(False)
        self.page_count.setText(f" / {len(doc)} ")
        self.thumbs.clear()
        for i in range(len(doc)):
            it = QListWidgetItem(str(i + 1))
            it.setTextAlignment(Qt.AlignmentFlag.AlignHCenter)
            it.setSizeHint(QSize(130, 175))
            self.thumbs.addItem(it)
        self._thumb_next = 0
        self.thumb_timer.start()
        self.pno = -1
        self.go_to(0)
        self._apply_region_preset(center=True)

    def _render_thumbs(self):
        if not self.doc or self._thumb_next >= len(self.doc):
            self.thumb_timer.stop()
            return
        i = self._thumb_next
        page = self.doc[i]
        f = 150 / max(page.rect.width, page.rect.height) * self.devicePixelRatioF()
        pm = render(page, f)
        qp = to_qpixmap(pm, self.devicePixelRatioF())
        self.thumbs.item(i).setIcon(QIcon(qp))
        self._thumb_next += 1

    def go_to(self, i: int):
        if not self.doc or not (0 <= i < len(self.doc)) or i == self.pno:
            return
        old_rect = self.doc[self.pno].rect if self.pno >= 0 else None
        self.pno = i
        self.view.set_page(self.doc[i])
        for w, v in ((self.page_spin, i + 1),):
            w.blockSignals(True); w.setValue(v); w.blockSignals(False)
        self.thumbs.blockSignals(True)
        self.thumbs.setCurrentRow(i)
        self.thumbs.blockSignals(False)
        if self.size_combo.currentData() == "page" or (old_rect and old_rect != self.doc[i].rect
                                                       and self.size_combo.currentData() == "page"):
            self._apply_region_preset()
        self._sync_frame_spins()
        self.schedule_preview()

    def dragEnterEvent(self, ev):
        if ev.mimeData().hasUrls():
            ev.acceptProposedAction()

    def dropEvent(self, ev):
        urls = [u for u in ev.mimeData().urls() if u.isLocalFile()]
        if urls:
            self.open_file(urls[0].toLocalFile())

    # ------------------------------------------------------------------ region
    def _region_mm(self) -> tuple[float, float] | None:
        key = self.size_combo.currentData()
        if key in L.REGION_PRESETS:
            w, h = L.REGION_PRESETS[key]
            return (h, w) if self.orient_btn.isChecked() else (w, h)
        return None

    def _apply_region_preset(self, center: bool = False):
        key = self.size_combo.currentData()
        f = self.view.frame
        whole = key == "page"
        f.setVisible(not whole and self.doc is not None)
        self.view.show_frame = not whole
        f.resizable = key == "custom"
        for s in (self.w_spin, self.h_spin):
            s.setEnabled(key == "custom")
        for s in (self.x_spin, self.y_spin, self.orient_btn):
            s.setEnabled(not whole)
        if whole and self.doc:
            r = self.doc[self.pno].rect
            f.setPos(0, 0)
            f.set_size(r.width, r.height)
        elif key in L.REGION_PRESETS:
            w, h = self._region_mm()
            cx, cy = f.pos().x() + f.w / 2, f.pos().y() + f.h / 2
            f.set_size(pt(w), pt(h))
            if not center:
                f.setPos(cx - f.w / 2, cy - f.h / 2)
        if center:
            self._center_frame()
        self._update_frame_label()
        self.view.viewport().update()
        if self.follow_check.isChecked():
            self._match_paper()
        self._sync_frame_spins()
        self.schedule_preview()

    def _update_frame_label(self):
        f = self.view.frame
        key = self.size_combo.currentData()
        size = f"{mm(f.w):.0f} × {mm(f.h):.0f} mm"
        f.label = f"{key} · {size}" if key in L.REGION_PRESETS else size
        f.update()

    def _on_size_preset(self, *_):
        self._apply_region_preset()

    def _on_orientation(self, landscape: bool):
        self.orient_btn.setText("Landscape" if landscape else "Portrait")
        key = self.size_combo.currentData()
        f = self.view.frame
        if key == "custom":
            cx, cy = f.pos().x() + f.w / 2, f.pos().y() + f.h / 2
            f.set_size(f.h, f.w)
            f.setPos(cx - f.w / 2, cy - f.h / 2)
            self._sync_frame_spins()
            if self.follow_check.isChecked():
                self._match_paper()
            self.schedule_preview()
        else:
            self._apply_region_preset()

    def _center_frame(self):
        if not self.doc:
            return
        r = self.doc[self.pno].rect
        f = self.view.frame
        f.setPos((r.width - f.w) / 2, (r.height - f.h) / 2)
        self._sync_frame_spins()
        self.schedule_preview()

    def _nudge(self, dx_mm: float, dy_mm: float):
        f = self.view.frame
        f.setPos(f.pos().x() + pt(dx_mm), f.pos().y() + pt(dy_mm))

    def _on_frame_changed(self):
        self._update_frame_label()
        self._sync_frame_spins()
        if self.size_combo.currentData() == "custom" and self.follow_check.isChecked():
            self._match_paper()
        self.view.viewport().update()
        self.schedule_preview()

    def _sync_frame_spins(self):
        f = self.view.frame
        self._syncing = True
        for s, v in ((self.w_spin, mm(f.w)), (self.h_spin, mm(f.h)),
                     (self.x_spin, mm(f.pos().x())), (self.y_spin, mm(f.pos().y()))):
            s.blockSignals(True)
            s.setValue(v)
            s.blockSignals(False)
        self._syncing = False

    def _on_size_spin(self, *_):
        f = self.view.frame
        f.set_size(pt(self.w_spin.value()), pt(self.h_spin.value()))
        self._update_frame_label()
        self.view.viewport().update()

    def _on_pos_spin(self, *_):
        self.view.frame.setPos(pt(self.x_spin.value()), pt(self.y_spin.value()))
        self.view.viewport().update()

    def clip_rect(self) -> pymupdf.Rect | None:
        if self.size_combo.currentData() == "page":
            return None
        r = self.view.frame.rect_pt()
        return pymupdf.Rect(r.left(), r.top(), r.right(), r.bottom())

    def selected_pages(self) -> list[int]:
        if not self.doc:
            return []
        if self.pages_all.isChecked():
            return list(range(len(self.doc)))
        if self.pages_range.isChecked():
            try:
                return parse_ranges(self.range_edit.text(), len(self.doc))
            except ValueError:
                return []
        return [self.pno]

    # ------------------------------------------------------------------ sheet
    def current_paper(self) -> P.Paper | None:
        return self.paper_combo.currentData()

    def sheet(self) -> L.Sheet:
        p = self.current_paper()
        if p is None:
            w, h, m = pt(210), pt(297), (0, 0, 0, 0)
        else:
            w, h, m = p.width, p.height, p.margins()
        if self.sheet_orient.isChecked():
            return L.Sheet(h, w, L.rotate_margins(m))
        return L.Sheet(w, h, m)

    def _fill_papers(self):
        keep = self.current_paper().key if self.current_paper() else self.settings.value("paper")
        self.paper_combo.blockSignals(True)
        self.paper_combo.clear()
        if self.printer:
            ready = self.status.media_ready_mm if self.status else []

            def loaded(p):
                w, h = p.size_mm()
                return any(abs(w - a) < 1.5 and abs(h - b) < 1.5 or abs(w - b) < 1.5 and abs(h - a) < 1.5
                           for a, b in ready)
            first = [p for p in self.printer.papers if loaded(p) and not p.borderless]
            first += [p for p in self.printer.papers if loaded(p) and p.borderless]
            rest = [p for p in self.printer.papers if p not in first]
            for p in first:
                self.paper_combo.addItem(f"● {p.label}", p)
                self.paper_combo.setItemData(self.paper_combo.count() - 1,
                                             "Loaded in the printer right now", Qt.ItemDataRole.ToolTipRole)
            if first and rest:
                self.paper_combo.insertSeparator(self.paper_combo.count())
            for p in rest:
                self.paper_combo.addItem(p.label, p)
            if self.printer.custom_paper:
                self.paper_combo.insertSeparator(self.paper_combo.count())
                self.paper_combo.addItem("Custom: same size as the region", "custom")
        idx = next((i for i in range(self.paper_combo.count())
                    if isinstance(self.paper_combo.itemData(i), P.Paper)
                    and self.paper_combo.itemData(i).key == keep), -1)
        if idx < 0:
            idx = next((i for i in range(self.paper_combo.count())
                        if isinstance(self.paper_combo.itemData(i), P.Paper)), 0)
        self.paper_combo.setCurrentIndex(idx)
        self.paper_combo.blockSignals(False)
        if self.follow_check.isChecked():
            self._match_paper()

    def _custom_paper(self) -> P.Paper | None:
        f = self.view.frame
        if not self.printer or not self.printer.custom_paper:
            return None
        w, h = (f.w, f.h)
        if w > h:  # feed custom sizes portrait; the sheet is turned instead
            w, h = h, w
        mnw, mnh, mxw, mxh = self.printer.custom_paper
        if not (mnw - 1 <= w <= mxw + 1 and mnh - 1 <= h <= mxh + 1):
            return None
        l, t, r, b = self.printer.custom_margins
        return P.Paper(f"Custom.{mm(w):.1f}x{mm(h):.1f}mm", f"Custom {mm(w):.1f} × {mm(h):.1f} mm",
                       w, h, (l, b, w - r, h - t), custom=True)

    def _match_paper(self):
        """Pick the paper that has the region's size (either way round)."""
        if not self.printer or self.size_combo.currentData() == "page":
            return
        f = self.view.frame
        rw, rh = mm(f.w), mm(f.h)
        best = None
        for i in range(self.paper_combo.count()):
            p = self.paper_combo.itemData(i)
            if not isinstance(p, P.Paper):
                continue
            w, h = p.size_mm()
            for land, (a, b) in ((False, (w, h)), (True, (h, w))):
                if abs(a - rw) < 1.5 and abs(b - rh) < 1.5:
                    score = (p.borderless, land, "●" not in self.paper_combo.itemText(i))
                    if best is None or score < best[0]:
                        best = (score, i, land)
        self.paper_combo.blockSignals(True)
        self.sheet_orient.blockSignals(True)
        custom_idx = next((i for i in range(self.paper_combo.count())
                           if self.paper_combo.itemData(i) == "custom"
                           or getattr(self.paper_combo.itemData(i), "custom", False)), -1)
        if best:
            self.paper_combo.setCurrentIndex(best[1])
            self.sheet_orient.setChecked(best[2])
        elif custom_idx >= 0 and self._custom_paper():
            self.paper_combo.setCurrentIndex(custom_idx)
            self.sheet_orient.setChecked(f.w > f.h)
        else:
            # No paper of that size: take the smallest one it fits on (loaded paper first).
            fits = []
            for i in range(self.paper_combo.count()):
                p = self.paper_combo.itemData(i)
                if not isinstance(p, P.Paper) or p.custom:
                    continue
                w, h = p.size_mm()
                for land, (a, b) in ((False, (w, h)), (True, (h, w))):
                    if a + 0.5 >= rw and b + 0.5 >= rh:
                        turned = land != ((rw > rh) != (w > h))  # against the region's own way round
                        fits.append(("●" not in self.paper_combo.itemText(i), p.borderless,
                                     w * h, turned, land, i))
            if fits:
                *_, land, i = min(fits)
                self.paper_combo.setCurrentIndex(i)
                self.sheet_orient.setChecked(land)
        self.sheet_orient.setText("Landscape" if self.sheet_orient.isChecked() else "Portrait")
        self.paper_combo.blockSignals(False)
        self.sheet_orient.blockSignals(False)
        self._resolve_custom_paper()
        self.schedule_preview()

    def _resolve_custom_paper(self):
        idx = self.paper_combo.currentIndex()
        if self.paper_combo.itemData(idx) == "custom" or (
                isinstance(self.paper_combo.itemData(idx), P.Paper) and self.paper_combo.itemData(idx).custom):
            cp = self._custom_paper()
            if cp:
                self.paper_combo.blockSignals(True)
                self.paper_combo.setItemData(idx, cp)
                self.paper_combo.setItemText(idx, f"{cp.label} (custom)")
                self.paper_combo.blockSignals(False)

    def _on_paper(self, *_):
        self._resolve_custom_paper()
        self.schedule_preview()

    def _on_sheet_orient(self, v: bool):
        self.sheet_orient.setText("Landscape" if v else "Portrait")
        self.schedule_preview()

    def _on_scale(self, *_):
        mode = self.scale_combo.currentData()
        self.scale_spin.setEnabled(mode == "custom")
        self.placement.scale_mode = mode
        self.placement.scale_pct = self.scale_spin.value()
        if mode == "fit" and self.placement.anchor == "custom":
            self._set_anchor("center")
        self.schedule_preview()

    def _set_anchor(self, name: str):
        self.placement.anchor = name
        if name in L.ANCHORS:
            self.anchor_group.button(L.ANCHORS.index(name)).setChecked(True)
        else:
            self.anchor_group.setExclusive(False)
            for b in self.anchor_group.buttons():
                b.setChecked(False)
            self.anchor_group.setExclusive(True)

    def _on_anchor(self, i: int):
        self._set_anchor(L.ANCHORS[i])
        self.schedule_preview()

    def _on_placement_opts(self, *_):
        self.placement.within_printable = self.printable_check.isChecked()
        self.schedule_preview()

    def _on_preview_placed(self, x: float, y: float):
        self._set_anchor("custom")
        self.placement.x, self.placement.y = x, y
        self.schedule_preview()

    def _on_place_spin(self, *_):
        if self._syncing:
            return
        self._set_anchor("custom")
        self.placement.x, self.placement.y = pt(self.px_spin.value()), pt(self.py_spin.value())
        self.schedule_preview()

    # ------------------------------------------------------------------ preview
    def schedule_preview(self, *_):
        if hasattr(self, "preview_timer"):
            self.preview_timer.start()

    def update_preview(self):
        sheet = self.sheet()
        if not self.doc:
            self.preview.show_sheet(sheet.width, sheet.height, sheet.margins, pymupdf.Rect(), None, None)
            self.print_btn.setEnabled(False)
            self.save_btn.setEnabled(False)
            return
        page = self.doc[self.pno]
        clip = self.clip_rect() or page.rect
        target = L.target_rect(clip, sheet, self.placement)
        self.preview.show_sheet(sheet.width, sheet.height, sheet.margins, target, page, clip,
                                self.marks_check.isChecked(), self.outline_check.isChecked())
        self._syncing = True
        for s, v in ((self.px_spin, mm(target.x0)), (self.py_spin, mm(target.y0))):
            s.blockSignals(True); s.setValue(v); s.blockSignals(False)
        self._syncing = False

        pages = self.selected_pages()
        p = self.current_paper()
        scale = target.width / clip.width
        bits = [f"{p.label.split(' · ')[0] if p else 'Paper'} {'landscape' if self.sheet_orient.isChecked() else 'portrait'}",
                f"{scale * 100:.0f}%"]
        if len(pages) != 1 or pages[0] != self.pno:
            bits.append(f"{len(pages)} sheet{'s' if len(pages) != 1 else ''}"
                        + ("" if self.pno in pages else " · this page is not included"))
        self.preview.note = "  ·  ".join(bits)
        self.preview.viewport().update()

        warns = []
        pr = sheet.printable
        paper_r = pymupdf.Rect(-0.5, -0.5, sheet.width + 0.5, sheet.height + 0.5)
        if not paper_r.contains(target):
            warns.append("Part of the region is off the paper and will not print.")
        elif sheet.margins != (0, 0, 0, 0) and not pr.contains(target - (0.5, 0.5, -0.5, -0.5)):
            m = max(sheet.margins)
            warns.append(f"Part of the region lies in the printer's {mm(m):.0f} mm margin and will be cut off "
                         "(hatched). Use the borderless paper, 'Fit to printable area', or move it.")
        if not pages:
            warns.append("No pages selected.")
        self.warn.setText("\n".join(warns))
        self.warn.setVisible(bool(warns))
        ok = bool(pages)
        self.print_btn.setEnabled(ok and self.printer is not None)
        self.save_btn.setEnabled(ok)

    # ------------------------------------------------------------------ output
    def build_output(self) -> pymupdf.Document:
        sheet = self.sheet()
        return L.build(self.doc, self.selected_pages(), self.clip_rect(), sheet, self.placement,
                       crop_marks=self.marks_check.isChecked(), outline=self.outline_check.isChecked(),
                       landscape_on_portrait=self.sheet_orient.isChecked())

    def save_pdf(self):
        if not self.doc:
            return
        base = Path(self.path).stem if self.path else "output"
        out, _ = QFileDialog.getSaveFileName(self, "Save as PDF",
                                             str(Path(self.settings.value("last_dir", str(Path.home())))
                                                 / f"{base}-print.pdf"), "PDF (*.pdf)")
        if not out:
            return
        doc = self.build_output()
        doc.save(out, garbage=3, deflate=True)
        self.statusBar().showMessage(f"Saved {len(doc)} page(s) to {out}", 6000)

    def job_options(self) -> dict[str, str]:
        p = self.current_paper()
        opts: dict[str, str] = {}
        if p:
            opts["PageSize"] = p.key
            opts["media"] = p.key
        for kw, box in self.option_boxes.items():
            opts[kw] = box.currentData()
        opts["print-scaling"] = "none"
        opts["fit-to-page"] = "false"
        opts["scaling"] = "100"
        opts["copies"] = str(self.copies.value())
        opts["collate"] = "true" if self.collate.isChecked() else "false"
        opts["outputorder"] = "reverse" if self.reverse.isChecked() else "normal"
        return opts

    def do_print(self):
        if not self.doc or not self.printer:
            return
        doc = self.build_output()
        fd, tmp = tempfile.mkstemp(prefix="printframe-", suffix=".pdf")
        os.close(fd)
        try:
            doc.save(tmp, garbage=3, deflate=True)
            title = f"{Path(self.path).name if self.path else 'document'}"
            if self.clip_rect() is not None:
                title += f" ({self.view.frame.label})"
            opts = self.job_options()
            job = P.submit(self.printer.name, tmp, title, opts)
        except Exception as exc:
            QMessageBox.warning(self, APP, f"The printer did not take the job:\n{exc}")
            return
        finally:
            os.unlink(tmp)
        self.jobs[job] = title
        self._save_printer_options()
        self.job_label.setText(f"Job {job}: sent to {self.printer.name}")
        self.job_cancel.show()
        self.job_timer.start()

    def poll_jobs(self):
        for job in list(self.jobs):
            run_bg(self._job_worker, job)

    def _job_worker(self, job: int):
        try:
            state, msg = P.job_state(job)
        except Exception as exc:
            state, msg = 0, str(exc)
        self.bus.job.emit(job, state, msg)

    def _on_job(self, job: int, state: int, msg: str):
        if job not in self.jobs:
            return
        name = P.JOB_STATES.get(state, "unknown")
        text = f"Job {job}: {name}"
        if msg and msg != "none":
            text += f" — {msg}"
        self.job_label.setText(text)
        if state in P.FINAL_JOB_STATES or state == 0:
            self.jobs.pop(job, None)
            self.statusBar().showMessage(text, 10000)
        if not self.jobs:
            self.job_timer.stop()
            self.job_cancel.hide()
            QTimer.singleShot(8000, lambda: not self.jobs and self.job_label.clear())

    def cancel_jobs(self):
        for job in list(self.jobs):
            try:
                P.cancel(job)
            except Exception as exc:
                self.statusBar().showMessage(f"Could not cancel job {job}: {exc}", 8000)

    # ------------------------------------------------------------------ printers
    def load_printers(self):
        try:
            names, default = P.list_printers()
        except Exception as exc:
            self.state_label.setText(f"<span style='color:#e06c6c'>CUPS is not reachable: {escape(str(exc))}</span>")
            return
        keep = self.printer_combo.currentText() or self.settings.value("printer") or default
        self.printer_combo.blockSignals(True)
        self.printer_combo.clear()
        self.printer_combo.addItems(names)
        if not names:
            self.state_label.setText("No printers are set up in CUPS.")
        idx = self.printer_combo.findText(keep) if keep else -1
        self.printer_combo.setCurrentIndex(max(idx, 0))
        self.printer_combo.blockSignals(False)
        self._on_printer_selected()

    def _on_printer_selected(self, *_):
        name = self.printer_combo.currentText()
        if not name:
            return
        self.state_label.setText("Asking the printer what it can do…")
        run_bg(self._load_printer_worker, name)

    def _load_printer_worker(self, name: str):
        try:
            prn = P.load_printer(name)
            status = P.get_status(name)
            self.bus.printer_loaded.emit((prn, status))
        except Exception as exc:
            self.bus.printer_loaded.emit(exc)

    def _on_printer_loaded(self, res):
        if isinstance(res, Exception):
            self.state_label.setText(f"<span style='color:#e06c6c'>Could not read this printer: {escape(str(res))}</span>")
            return
        prn, status = res
        if prn.name != self.printer_combo.currentText():
            return
        if self.printer:
            self._save_printer_options()
        self.printer, self.status = prn, status
        self.settings.setValue("printer", prn.name)
        self._build_option_widgets()
        self._fill_papers()
        self._show_status(status)
        self.schedule_preview()

    def _build_option_widgets(self):
        while self.opts_form.rowCount() > 1:
            self.opts_form.removeRow(1)
        while self.more_form.rowCount():
            self.more_form.removeRow(0)
        self.option_boxes.clear()
        prn = self.printer
        saved = json.loads(self.settings.value(f"options/{prn.name}", "{}") or "{}")
        opts = sorted(prn.options, key=lambda o: COMMON_OPTIONS.index(o.keyword)
                      if o.keyword in COMMON_OPTIONS else 99)
        has_res = any(o.keyword in ("Resolution", "printer-resolution") for o in opts)
        for o in opts:
            box = QComboBox()
            for value, label in o.choices:
                box.addItem(label, value)
            want = saved.get(o.keyword, o.default)
            i = box.findData(want)
            box.setCurrentIndex(i if i >= 0 else max(box.findData(o.default), 0))
            if o.keyword == "Duplex":
                box.setToolTip("Long edge: flip like a book. Short edge: flip like a notepad.")
                for i, (value, label) in enumerate(o.choices):
                    nice = {"None": "Off (one-sided)", "DuplexNoTumble": "Both sides · flip on long edge",
                            "DuplexTumble": "Both sides · flip on short edge"}.get(value)
                    if nice:
                        box.setItemText(i, nice)
            self.option_boxes[o.keyword] = box
            if o.keyword in COMMON_OPTIONS:
                self.opts_form.addRow(o.label, box)
            else:
                self.more_form.addRow(o.label, box)
        if not has_res and prn.resolution_text:
            lab = QLabel(f"{prn.resolution_text} <span style='color:#8a9099'>(the only resolution "
                         f"this printer reports)</span>")
            lab.setTextFormat(Qt.TextFormat.RichText)
            lab.setWordWrap(True)
            self.opts_form.addRow("Resolution", lab)
        self.more_btn.setVisible(self.more_form.rowCount() > 0)

    def _save_printer_options(self):
        if self.printer and self.option_boxes:
            self.settings.setValue(f"options/{self.printer.name}",
                                   json.dumps({k: b.currentData() for k, b in self.option_boxes.items()}))

    def poll_status(self):
        if self.printer:
            run_bg(lambda n=self.printer.name: self.bus.status.emit(n, P.get_status(n)))

    def _on_status(self, name: str, status: P.Status):
        if not self.printer or name != self.printer.name:
            return
        old_ready = self.status.media_ready_mm if self.status else None
        self.status = status
        self._show_status(status)
        if status.media_ready_mm != old_ready:
            self._fill_papers()

    def _show_status(self, s: P.Status):
        if s.error:
            self.state_label.setText(f"<span style='color:#e06c6c'>● Not reachable</span> — {escape(s.error)}")
            return
        color = {"idle": "#4caf50", "printing": "#2f7dd1", "stopped": "#e06c6c"}.get(s.state, "#999")
        text = f"<span style='color:{color}'>●</span> <b>{s.state.capitalize()}</b>"
        if s.message and s.message != "none":
            text += f" — {escape(s.message)}"
        if s.reasons:
            text += f"<br><span style='color:#e8a33d'>{escape(', '.join(r.replace('-', ' ') for r in s.reasons))}</span>"
        if not s.accepting:
            text += "<br><span style='color:#e06c6c'>Not accepting jobs</span>"
        if s.queued:
            text += f"<br>{s.queued} job(s) in the queue"
        self.state_label.setText(text)

        while self.toner_lay.count():
            w = self.toner_lay.takeAt(0).widget()
            if w:
                w.deleteLater()
        # Drop what all names share, e.g. "Brand Cartridge 12 " in front of the colour.
        shared = os.path.commonprefix([m.name for m in s.markers]) if len(s.markers) > 1 else ""
        shared = shared[:shared.rfind(" ") + 1]
        for i, m in enumerate(s.markers):
            lab = QLabel(m.name[len(shared):])
            lab.setTextFormat(Qt.TextFormat.PlainText)
            lab.setStyleSheet("font-size:11px")
            pct = QLabel(f"{m.level}%" if m.level >= 0 else "?")
            pct.setStyleSheet("font-size:11px" + ("; color:#e06c6c; font-weight:600" if 0 <= m.level <= m.low else ""))
            self.toner_lay.addWidget(lab, i, 0)
            self.toner_lay.addWidget(TonerBar(m), i, 1)
            self.toner_lay.addWidget(pct, i, 2)
        self.toner_lay.setColumnStretch(1, 1)
        if s.media_ready_mm:
            names = []
            for w, h in s.media_ready_mm:
                n = next((p.label.split(" · ")[0] for p in (self.printer.papers if self.printer else [])
                          if not p.borderless and abs(p.size_mm()[0] - w) < 1.5 and abs(p.size_mm()[1] - h) < 1.5),
                         f"{w:g}×{h:g} mm")
                names.append(n)
            self.loaded_label.setText("Paper loaded: " + ", ".join(names))
        else:
            self.loaded_label.setText("")

    # ------------------------------------------------------------------ settings
    def _restore(self):
        g = self.settings.value("geometry")
        if g:
            self.restoreGeometry(g)
        else:
            self.resize(1400, 900)
        key = self.settings.value("region")
        if key:
            i = self.size_combo.findData(key)
            if i >= 0:
                self.size_combo.blockSignals(True)
                self.size_combo.setCurrentIndex(i)
                self.size_combo.blockSignals(False)
        self.orient_btn.blockSignals(True)
        self.orient_btn.setChecked(self.settings.value("landscape", "false") == "true")
        self.orient_btn.setText("Landscape" if self.orient_btn.isChecked() else "Portrait")
        self.orient_btn.blockSignals(False)
        self.snap_check.setChecked(self.settings.value("snap", "true") == "true")
        self._set_anchor(self.settings.value("anchor", "top-left") or "top-left")
        if self.placement.anchor == "custom":
            self._set_anchor("top-left")
        i = self.scale_combo.findData(self.settings.value("scale", "actual"))
        self.scale_combo.setCurrentIndex(max(i, 0))
        self._apply_region_preset()

    def closeEvent(self, ev):
        s = self.settings
        s.setValue("geometry", self.saveGeometry())
        s.setValue("region", self.size_combo.currentData())
        s.setValue("landscape", "true" if self.orient_btn.isChecked() else "false")
        s.setValue("snap", "true" if self.snap_check.isChecked() else "false")
        s.setValue("anchor", self.placement.anchor)
        s.setValue("scale", self.scale_combo.currentData())
        if self.current_paper():
            s.setValue("paper", self.current_paper().key)
        self._save_printer_options()
        super().closeEvent(ev)


def main():
    app = QApplication(sys.argv)
    app.setApplicationName(APP)
    app.setDesktopFileName("printframe")
    app.setStyle("Fusion")
    app.setWindowIcon(QIcon(str(Path(__file__).with_name("data") / "printframe.png")))
    w = MainWindow()
    w.show()
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    if args:
        QTimer.singleShot(0, lambda: w.open_file(args[0]))
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
