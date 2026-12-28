# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Nucume
"""The two canvases: the page with its region frame, and the sheet preview."""

from __future__ import annotations

import pymupdf
from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (QBrush, QColor, QCursor, QFont, QImage, QPainter, QPainterPath,
                           QPen, QPixmap)
from PySide6.QtWidgets import (QGraphicsItem, QGraphicsObject, QGraphicsPixmapItem,
                               QGraphicsRectItem, QGraphicsScene, QGraphicsView)

from .layout import PT_PER_MM

ACCENT = QColor("#2f7dd1")
MAX_RENDER_PX = 7000


def to_qpixmap(pm: pymupdf.Pixmap, dpr: float) -> QPixmap:
    fmt = QImage.Format.Format_RGB888 if pm.n == 3 else QImage.Format.Format_RGBA8888
    img = QImage(pm.samples, pm.width, pm.height, pm.stride, fmt).copy()
    qp = QPixmap.fromImage(img)
    qp.setDevicePixelRatio(dpr)
    return qp


def render(page: pymupdf.Page, factor: float, clip: pymupdf.Rect | None = None) -> pymupdf.Pixmap:
    """Render at `factor` device pixels per point, capped to a sane size."""
    r = clip or page.rect
    factor = min(factor, MAX_RENDER_PX / max(r.width, r.height, 1))
    return page.get_pixmap(matrix=pymupdf.Matrix(factor, factor), clip=clip, alpha=False)


def snap(value: float, size: float, targets: list[float], tol: float) -> tuple[float, float | None]:
    """Snap an interval [value, value+size] so its start, middle or end meets a target."""
    best, guide = value, None
    best_d = tol
    for t in targets:
        for off in (0.0, size / 2, size):
            d = abs(value + off - t)
            if d < best_d:
                best_d, best, guide = d, t - off, t
    return best, guide


# --------------------------------------------------------------------------- page view

class FrameItem(QGraphicsObject):
    """The region you print: move it, and in Custom size drag its edges."""

    changed = Signal()
    released = Signal()

    HANDLE_PX = 9

    def __init__(self):
        super().__init__()
        self.w = 105 * PT_PER_MM
        self.h = 148 * PT_PER_MM
        self.resizable = False
        self.snapping = True
        self.label = ""
        self.page_rect = QRectF()
        self.guides: list[tuple[str, float]] = []
        self._drag = None  # (edges, press_scene_pos, start_rect)
        self.setFlags(QGraphicsItem.GraphicsItemFlag.ItemIsMovable
                      | QGraphicsItem.GraphicsItemFlag.ItemIsFocusable
                      | QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        self.setAcceptHoverEvents(True)
        self.setCursor(Qt.CursorShape.SizeAllCursor)
        self.setZValue(10)

    # geometry ---------------------------------------------------------------
    def rect_pt(self) -> QRectF:
        return QRectF(self.pos().x(), self.pos().y(), self.w, self.h)

    def set_size(self, w: float, h: float):
        self.prepareGeometryChange()
        self.w, self.h = max(w, 5.0), max(h, 5.0)
        self.update()
        self.changed.emit()

    def _scale(self) -> float:
        views = self.scene().views() if self.scene() else []
        return views[0].transform().m11() if views else 1.0

    def boundingRect(self) -> QRectF:
        pad = (self.HANDLE_PX + 30) / self._scale()
        return QRectF(0, 0, self.w, self.h).adjusted(-pad, -pad, pad, pad)

    def shape(self) -> QPainterPath:
        pad = self.HANDLE_PX / self._scale()
        p = QPainterPath()
        p.addRect(QRectF(0, 0, self.w, self.h).adjusted(-pad, -pad, pad, pad))
        return p

    def paint(self, painter: QPainter, option, widget=None):
        s = self._scale()
        r = QRectF(0, 0, self.w, self.h)
        pen = QPen(ACCENT, 2)
        pen.setCosmetic(True)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(r)
        if self.resizable:
            hs = 7 / s
            painter.setBrush(QBrush(QColor("white")))
            for x in (0, self.w / 2, self.w):
                for y in (0, self.h / 2, self.h):
                    if (x, y) != (self.w / 2, self.h / 2):
                        painter.drawRect(QRectF(x - hs / 2, y - hs / 2, hs, hs))
        if self.label:
            painter.save()
            painter.scale(1 / s, 1 / s)
            f = QFont()
            f.setPointSizeF(9)
            f.setBold(True)
            painter.setFont(f)
            text_r = painter.fontMetrics().boundingRect(self.label).adjusted(-6, -3, 6, 3)
            text_r.moveTopLeft(QPointF(0, -text_r.height() - 4).toPoint())
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(ACCENT)
            painter.drawRoundedRect(text_r, 4, 4)
            painter.setPen(QColor("white"))
            painter.drawText(text_r, Qt.AlignmentFlag.AlignCenter, self.label)
            painter.restore()

    # interaction ------------------------------------------------------------
    def _edges_at(self, p: QPointF) -> str:
        if not self.resizable:
            return ""
        tol = self.HANDLE_PX / self._scale()
        e = ""
        if abs(p.y()) < tol: e += "t"
        elif abs(p.y() - self.h) < tol: e += "b"
        if abs(p.x()) < tol: e += "l"
        elif abs(p.x() - self.w) < tol: e += "r"
        return e

    _CURSORS = {"t": Qt.CursorShape.SizeVerCursor, "b": Qt.CursorShape.SizeVerCursor,
                "l": Qt.CursorShape.SizeHorCursor, "r": Qt.CursorShape.SizeHorCursor,
                "tl": Qt.CursorShape.SizeFDiagCursor, "br": Qt.CursorShape.SizeFDiagCursor,
                "tr": Qt.CursorShape.SizeBDiagCursor, "bl": Qt.CursorShape.SizeBDiagCursor}

    def hoverMoveEvent(self, ev):
        e = self._edges_at(ev.pos())
        self.setCursor(self._CURSORS.get(e, Qt.CursorShape.SizeAllCursor))

    def mousePressEvent(self, ev):
        self.setFocus()
        e = self._edges_at(ev.pos())
        if e:
            self._drag = (e, ev.scenePos(), self.rect_pt())
            ev.accept()
            return
        self._drag = None
        super().mousePressEvent(ev)

    def mouseMoveEvent(self, ev):
        if not self._drag:
            super().mouseMoveEvent(ev)
            return
        edges, start, r0 = self._drag
        d = ev.scenePos() - start
        x0, y0, x1, y1 = r0.left(), r0.top(), r0.right(), r0.bottom()
        tol = 6 / self._scale()
        pr = self.page_rect
        free = ev.modifiers() & Qt.KeyboardModifier.ShiftModifier or not self.snapping
        xs = [pr.left(), pr.center().x(), pr.right()]
        ys = [pr.top(), pr.center().y(), pr.bottom()]
        if "l" in edges: x0 = min(x0 + d.x(), x1 - 5); x0 = x0 if free else snap(x0, 0, xs, tol)[0]
        if "r" in edges: x1 = max(x1 + d.x(), x0 + 5); x1 = x1 if free else snap(x1, 0, xs, tol)[0]
        if "t" in edges: y0 = min(y0 + d.y(), y1 - 5); y0 = y0 if free else snap(y0, 0, ys, tol)[0]
        if "b" in edges: y1 = max(y1 + d.y(), y0 + 5); y1 = y1 if free else snap(y1, 0, ys, tol)[0]
        self.prepareGeometryChange()
        self.w, self.h = x1 - x0, y1 - y0
        self.setPos(x0, y0)
        self.update()
        self.changed.emit()

    def mouseReleaseEvent(self, ev):
        self._drag = None
        self.guides = []
        self.scene().update() if self.scene() else None
        super().mouseReleaseEvent(ev)
        self.released.emit()

    def itemChange(self, change, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionChange and not self._drag:
            p = QPointF(value)
            from PySide6.QtWidgets import QApplication
            free = QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier
            self.guides = []
            if self.snapping and not free and self.page_rect.isValid() and self.scene() \
                    and self.scene().mouseGrabberItem() is self:
                tol = 6 / self._scale()
                pr = self.page_rect
                x, gx = snap(p.x(), self.w, [pr.left(), pr.center().x(), pr.right()], tol)
                y, gy = snap(p.y(), self.h, [pr.top(), pr.center().y(), pr.bottom()], tol)
                p = QPointF(x, y)
                if gx is not None: self.guides.append(("v", gx))
                if gy is not None: self.guides.append(("h", gy))
            return p
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
            self.changed.emit()
        return super().itemChange(change, value)


class PageView(QGraphicsView):
    """Shows one page, dims everything outside the frame."""

    zoomChanged = Signal(float)
    pageStep = Signal(int)
    nudge = Signal(float, float)

    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        self.setBackgroundBrush(QColor("#3a3d42"))
        self.setDragMode(QGraphicsView.DragMode.NoDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.FullViewportUpdate)
        self.page: pymupdf.Page | None = None
        self.pix = QGraphicsPixmapItem()
        self.pix.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        self.scene().addItem(self.pix)
        self.frame = FrameItem()
        self.scene().addItem(self.frame)
        self.show_frame = True
        self.fit_mode = "page"  # "page" | "width" | None (manual zoom)
        self._render_timer = QTimer(self, singleShot=True, interval=120)
        self._render_timer.timeout.connect(self._render)
        self._rendered_factor = 0.0
        self._panning = None

    def set_page(self, page: pymupdf.Page | None):
        self.page = page
        self._rendered_factor = 0.0
        if page is None:
            self.pix.setPixmap(QPixmap())
            return
        r = page.rect
        self.frame.page_rect = QRectF(0, 0, r.width, r.height)
        pad = max(r.width, r.height) * 0.6
        self.scene().setSceneRect(QRectF(-pad, -pad, r.width + 2 * pad, r.height + 2 * pad))
        if self.fit_mode:
            self.fit(self.fit_mode)
        self._render()

    def fit(self, mode: str):
        if not self.page:
            return
        self.fit_mode = mode
        r = self.page.rect
        vw, vh = self.viewport().width() - 40, self.viewport().height() - 60
        s = vw / r.width if mode == "width" else min(vw / r.width, vh / r.height)
        self._set_scale(s)
        if mode == "page":
            self.centerOn(r.width / 2, r.height / 2)
        else:
            self.centerOn(r.width / 2, (vh / s) / 2 - 20 / s)

    def zoom_by(self, f: float):
        self.fit_mode = None
        self._set_scale(self.transform().m11() * f)

    def _set_scale(self, s: float):
        s = max(0.05, min(s, 40.0))
        self.setTransform(self.transform().fromScale(s, s))
        self.zoomChanged.emit(s)
        self._render_timer.start()

    def _render(self):
        if not self.page:
            return
        dpr = self.devicePixelRatioF()
        factor = self.transform().m11() * dpr
        if abs(factor - self._rendered_factor) / max(factor, 1e-6) < 0.02:
            return
        pm = render(self.page, factor)
        qp = to_qpixmap(pm, 1.0)
        self.pix.setPixmap(qp)
        self.pix.setScale(self.page.rect.width / pm.width)
        self._rendered_factor = factor

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if self.fit_mode:
            self.fit(self.fit_mode)

    def wheelEvent(self, ev):
        if ev.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.zoom_by(1.15 if ev.angleDelta().y() > 0 else 1 / 1.15)
            return
        sb = self.verticalScrollBar()
        at_end = (ev.angleDelta().y() < 0 and sb.value() >= sb.maximum()) or \
                 (ev.angleDelta().y() > 0 and sb.value() <= sb.minimum())
        if self.fit_mode == "page" or at_end and sb.maximum() == sb.minimum():
            self.pageStep.emit(-1 if ev.angleDelta().y() > 0 else 1)
            return
        super().wheelEvent(ev)

    def mousePressEvent(self, ev):
        if ev.button() == Qt.MouseButton.MiddleButton or (
                ev.button() == Qt.MouseButton.LeftButton and self.itemAt(ev.position().toPoint()) is not self.frame
                and ev.modifiers() & Qt.KeyboardModifier.ControlModifier):
            self._panning = ev.position()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            return
        if ev.button() == Qt.MouseButton.LeftButton and self.show_frame and \
                self.frame.isVisible() and self.itemAt(ev.position().toPoint()) is not self.frame:
            # Click on the page: move the frame there (centred on the click).
            p = self.mapToScene(ev.position().toPoint())
            self.frame.setPos(p.x() - self.frame.w / 2, p.y() - self.frame.h / 2)
            self.frame.released.emit()
            return
        super().mousePressEvent(ev)

    def mouseMoveEvent(self, ev):
        if self._panning is not None:
            d = ev.position() - self._panning
            self._panning = ev.position()
            self.horizontalScrollBar().setValue(int(self.horizontalScrollBar().value() - d.x()))
            self.verticalScrollBar().setValue(int(self.verticalScrollBar().value() - d.y()))
            return
        super().mouseMoveEvent(ev)

    def mouseReleaseEvent(self, ev):
        if self._panning is not None:
            self._panning = None
            self.unsetCursor()
            return
        super().mouseReleaseEvent(ev)

    def keyPressEvent(self, ev):
        k = ev.key()
        step = 10 if ev.modifiers() & Qt.KeyboardModifier.ShiftModifier else (
            0.1 if ev.modifiers() & Qt.KeyboardModifier.AltModifier else 1)
        moves = {Qt.Key.Key_Left: (-step, 0), Qt.Key.Key_Right: (step, 0),
                 Qt.Key.Key_Up: (0, -step), Qt.Key.Key_Down: (0, step)}
        if k in moves and self.frame.isVisible():
            self.nudge.emit(*moves[k])
            return
        if k in (Qt.Key.Key_PageDown, Qt.Key.Key_Space):
            self.pageStep.emit(1); return
        if k in (Qt.Key.Key_PageUp, Qt.Key.Key_Backspace):
            self.pageStep.emit(-1); return
        super().keyPressEvent(ev)

    def drawForeground(self, painter: QPainter, rect: QRectF):
        if not self.page:
            return
        pr = QRectF(0, 0, self.page.rect.width, self.page.rect.height)
        if self.show_frame and self.frame.isVisible():
            outside = QPainterPath()
            outside.addRect(pr)
            inner = QPainterPath()
            inner.addRect(self.frame.rect_pt())
            painter.fillPath(outside.subtracted(inner), QColor(20, 24, 30, 110))
            pen = QPen(QColor("#ff9f1a"), 1, Qt.PenStyle.DashLine)
            pen.setCosmetic(True)
            painter.setPen(pen)
            for kind, v in self.frame.guides:
                if kind == "v":
                    painter.drawLine(QPointF(v, rect.top()), QPointF(v, rect.bottom()))
                else:
                    painter.drawLine(QPointF(rect.left(), v), QPointF(rect.right(), v))

    def drawBackground(self, painter: QPainter, rect: QRectF):
        super().drawBackground(painter, rect)
        if self.page:
            s = self.transform().m11()
            r = QRectF(0, 0, self.page.rect.width, self.page.rect.height)
            painter.fillRect(r.translated(3 / s, 4 / s), QColor(0, 0, 0, 90))
            painter.fillRect(r, QColor("white"))


# --------------------------------------------------------------------------- sheet preview

class ContentItem(QGraphicsRectItem):
    """The cut-out on the sheet; drag it to place it anywhere."""

    def __init__(self, preview: "SheetPreview"):
        super().__init__()
        self.preview = preview
        self.setFlags(QGraphicsItem.GraphicsItemFlag.ItemIsMovable
                      | QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        self.setCursor(Qt.CursorShape.SizeAllCursor)
        pen = QPen(ACCENT, 1, Qt.PenStyle.DashLine)
        pen.setCosmetic(True)
        self.setPen(pen)
        self.pix = QGraphicsPixmapItem(self)
        self.pix.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        self.pix.setZValue(-1)
        self.moved_by_user = False

    def itemChange(self, change, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionChange and self.scene() \
                and self.scene().mouseGrabberItem() is self:
            from PySide6.QtWidgets import QApplication
            p = QPointF(value)
            sheet = self.preview.sheet_rect
            pa = self.preview.printable
            r = self.rect()
            tol = 6 / self.preview.transform().m11()
            if not QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier:
                xs = [sheet.left(), sheet.center().x(), sheet.right(), pa.left(), pa.right()]
                ys = [sheet.top(), sheet.center().y(), sheet.bottom(), pa.top(), pa.bottom()]
                x, _ = snap(p.x() + r.left(), r.width(), xs, tol)
                y, _ = snap(p.y() + r.top(), r.height(), ys, tol)
                p = QPointF(x - r.left(), y - r.top())
            self.moved_by_user = True
            return p
        return super().itemChange(change, value)

    def mouseReleaseEvent(self, ev):
        super().mouseReleaseEvent(ev)
        if self.moved_by_user:
            self.moved_by_user = False
            r = self.mapRectToScene(self.rect())
            self.preview.placed.emit(r.left(), r.top())


class SheetPreview(QGraphicsView):
    """The sheet as it will come out of the printer."""

    placed = Signal(float, float)   # new top-left of the cut-out on the sheet (pt)

    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        self.setBackgroundBrush(QColor("#2b2d31"))
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setMinimumHeight(220)
        self.sheet_rect = QRectF(0, 0, 595, 842)
        self.printable = QRectF(self.sheet_rect)
        self.paper = QGraphicsRectItem()
        self.paper.setBrush(QColor("white"))
        self.paper.setPen(QPen(Qt.PenStyle.NoPen))
        self.paper.setFlag(QGraphicsItem.GraphicsItemFlag.ItemClipsChildrenToShape)
        self.scene().addItem(self.paper)
        self.content = ContentItem(self)
        self.content.setParentItem(self.paper)
        self.extras: list[QGraphicsItem] = []
        self.note = ""

    def show_sheet(self, sheet_w: float, sheet_h: float, margins, target: pymupdf.Rect,
                   page: pymupdf.Page | None, clip: pymupdf.Rect | None,
                   crop_marks: bool = False, outline: bool = False):
        self.sheet_rect = QRectF(0, 0, sheet_w, sheet_h)
        l, t, r, b = margins
        self.printable = QRectF(l, t, sheet_w - l - r, sheet_h - t - b)
        self.paper.setRect(self.sheet_rect)
        pad = max(sheet_w, sheet_h) * 0.04
        self.scene().setSceneRect(self.sheet_rect.adjusted(-pad, -pad, pad, pad))
        self.fitInView(self.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)

        for it in self.extras:
            self.scene().removeItem(it)
        self.extras = []

        if page is None or target.is_empty:
            self.content.setVisible(False)
            return
        self.content.setVisible(True)
        clip = clip or page.rect
        s = target.width / clip.width
        self.content.setPos(0, 0)
        self.content.setRect(QRectF(target.x0, target.y0, target.width, target.height))
        visible = clip & page.rect
        if visible.is_empty:
            self.content.pix.setPixmap(QPixmap())
        else:
            dpr = self.devicePixelRatioF()
            factor = s * self.transform().m11() * dpr * 1.5
            pm = render(page, factor, visible)
            self.content.pix.setPixmap(to_qpixmap(pm, 1.0))
            self.content.pix.setScale(visible.width * s / pm.width)
            self.content.pix.setPos(target.x0 + (visible.x0 - clip.x0) * s,
                                    target.y0 + (visible.y0 - clip.y0) * s)
        if outline:
            self.content.setPen(QPen(QColor(150, 150, 150), 0.3, Qt.PenStyle.DashLine))
        else:
            pen = QPen(ACCENT, 1, Qt.PenStyle.DashLine)
            pen.setCosmetic(True)
            self.content.setPen(pen)
        if crop_marks:
            gap, ln = 3 * PT_PER_MM, 5 * PT_PER_MM
            pen = QPen(QColor("black"), 0.25)
            for x in (target.x0, target.x1):
                for y, d in ((target.y0, -1), (target.y1, 1)):
                    self.extras.append(self.scene().addLine(x, y + d * gap, x, y + d * (gap + ln), pen))
            for y in (target.y0, target.y1):
                for x, d in ((target.x0, -1), (target.x1, 1)):
                    self.extras.append(self.scene().addLine(x + d * gap, y, x + d * (gap + ln), y, pen))
            for it in self.extras:
                it.setParentItem(self.paper)

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self.fitInView(self.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)

    def drawBackground(self, painter: QPainter, rect: QRectF):
        super().drawBackground(painter, rect)
        s = self.transform().m11() or 1
        painter.fillRect(self.sheet_rect.translated(2 / s, 3 / s), QColor(0, 0, 0, 120))

    def drawForeground(self, painter: QPainter, rect: QRectF):
        # Non-printable margin: hatched, so you can see what the printer will cut off.
        if self.printable != self.sheet_rect:
            band = QPainterPath()
            band.addRect(self.sheet_rect)
            inner = QPainterPath()
            inner.addRect(self.printable)
            band = band.subtracted(inner)
            brush = QBrush(QColor(220, 60, 60, 70), Qt.BrushStyle.BDiagPattern)
            painter.save()
            painter.setTransform(painter.transform())
            painter.fillPath(band, QColor(220, 60, 60, 28))
            painter.fillPath(band, brush)
            pen = QPen(QColor(220, 60, 60, 140), 1, Qt.PenStyle.DotLine)
            pen.setCosmetic(True)
            painter.setPen(pen)
            painter.drawRect(self.printable)
            painter.restore()
        if self.note:
            painter.save()
            painter.resetTransform()
            f = QFont()
            f.setPointSizeF(8.5)
            painter.setFont(f)
            painter.setPen(QColor("#d0d3d8"))
            painter.drawText(self.viewport().rect().adjusted(6, 0, -6, -4),
                             Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignLeft, self.note)
            painter.restore()
