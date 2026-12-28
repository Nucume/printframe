# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Nucume
"""Talking to printers through CUPS.

Everything here is read from the printer itself: the option list (from the
PPD CUPS keeps or generates for the queue), paper sizes with their printable
area, and live status over IPP (state, toner/ink levels, paper loaded).
Nothing is hard-coded for one model, so any CUPS printer gets its own
controls: duplex, resolution, quality, colour, trays, media type, finishing
and whatever vendor options its driver offers.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

import cups

PT_PER_MM = 72 / 25.4

# Options the app drives itself instead of showing them as plain choices.
HANDLED_KEYWORDS = {"PageSize", "PageRegion", "print-scaling"}

JOB_STATES = {
    3: "waiting", 4: "held", 5: "printing", 6: "stopped",
    7: "cancelled", 8: "aborted", 9: "done",
}
FINAL_JOB_STATES = {7, 8, 9}
PRINTER_STATES = {3: "idle", 4: "printing", 5: "stopped"}


@dataclass
class Paper:
    key: str                      # PPD PageSize choice, e.g. "A6.Borderless"
    label: str
    width: float                  # points
    height: float
    imageable: tuple[float, float, float, float]  # x0, y0, x1, y1 from bottom-left (PPD)
    custom: bool = False

    @property
    def borderless(self) -> bool:
        x0, y0, x1, y1 = self.imageable
        return x0 < 0.5 and y0 < 0.5 and self.width - x1 < 0.5 and self.height - y1 < 0.5

    def margins(self) -> tuple[float, float, float, float]:
        """left, top, right, bottom non-printable margins in points."""
        x0, y0, x1, y1 = self.imageable
        return x0, self.height - y1, self.width - x1, y0

    def size_mm(self) -> tuple[float, float]:
        return self.width / PT_PER_MM, self.height / PT_PER_MM


@dataclass
class Option:
    keyword: str
    label: str
    group: str
    default: str
    choices: list[tuple[str, str]]  # (value, label)


@dataclass
class Printer:
    name: str
    info: str
    papers: list[Paper]
    options: list[Option]
    resolution_text: str          # e.g. "300 dpi" when the printer offers no choice
    custom_paper: tuple[float, float, float, float] | None = None  # min w, min h, max w, max h (pt)
    custom_margins: tuple[float, float, float, float] = (0, 0, 0, 0)


@dataclass
class Marker:
    name: str
    color: str
    level: int
    low: int
    kind: str


@dataclass
class Status:
    state: str = "unknown"
    message: str = ""
    reasons: list[str] = field(default_factory=list)
    accepting: bool = True
    markers: list[Marker] = field(default_factory=list)
    media_ready_mm: list[tuple[float, float]] = field(default_factory=list)
    queued: int = 0
    error: str = ""


def _connect() -> cups.Connection:
    return cups.Connection()


def list_printers() -> tuple[list[str], str | None]:
    c = _connect()
    names = sorted(c.getPrinters().keys())
    try:
        default = c.getDefault()
    except cups.IPPError:
        default = None
    return names, default


def _pretty_paper(key: str, w: float, h: float, ppd_text: str) -> str:
    base, dot, variant = key.rpartition(".")
    if not (dot and variant[:1].isalpha() and variant != "mm"):
        base, variant = key, ""
    text = ppd_text or base
    try:  # pycups hands back UTF-8 PPD text decoded as Latin-1
        text = text.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        pass
    name = re.sub(r"\s*\(.*?\)\s*$", "", text).replace("″", " in").replace('"', " in")
    if re.fullmatch(r"[\d.]+\s*x\s*[\d.]+\s*(mm)?", name):
        name = ""
    wmm, hmm = w / PT_PER_MM, h / PT_PER_MM
    size = f"{wmm:.0f} × {hmm:.0f} mm" if abs(wmm - round(wmm)) < 0.2 and abs(hmm - round(hmm)) < 0.2 \
        else f"{wmm:.1f} × {hmm:.1f} mm"
    text = f"{name} · {size}" if name else size
    if variant:
        text += f" · {variant.lower()}"
    return text


def load_printer(name: str) -> Printer:
    c = _connect()
    attrs = c.getPrinters().get(name, {})
    ppd_path = c.getPPD(name)
    try:
        ppd = cups.PPD(ppd_path)
        with open(ppd_path, encoding="latin-1") as fh:
            raw = fh.read()
    finally:
        os.unlink(ppd_path)

    dims = {m[0]: tuple(map(float, m[1].split()))
            for m in re.findall(r'^\*PaperDimension ([^/:]+)(?:/[^:]*)?:\s*"([^"]+)"', raw, re.M)}
    areas = {m[0]: tuple(map(float, m[1].split()))
             for m in re.findall(r'^\*ImageableArea ([^/:]+)(?:/[^:]*)?:\s*"([^"]+)"', raw, re.M)}

    papers: list[Paper] = []
    options: list[Option] = []
    for group in ppd.optionGroups:
        for opt in group.options:
            if opt.keyword == "PageSize":
                for ch in opt.choices:
                    key = ch["choice"]
                    if key not in dims:
                        continue
                    w, h = dims[key]
                    papers.append(Paper(key, _pretty_paper(key, w, h, ch["text"]),
                                        w, h, areas.get(key, (0, 0, w, h))))
                continue
            if opt.keyword in HANDLED_KEYWORDS:
                continue
            choices = [(ch["choice"], ch["text"] or ch["choice"]) for ch in opt.choices]
            if len(choices) < 2:
                continue  # nothing to choose
            options.append(Option(opt.keyword, opt.text or opt.keyword, group.text or group.name,
                                  opt.defchoice, choices))

    custom = None
    m = re.search(r'^\*ParamCustomPageSize Width: \d+ points ([\d.]+) ([\d.]+)', raw, re.M)
    m2 = re.search(r'^\*ParamCustomPageSize Height: \d+ points ([\d.]+) ([\d.]+)', raw, re.M)
    if m and m2:
        custom = (float(m[1]), float(m2[1]), float(m[2]), float(m2[2]))
    elif re.search(r"Custom\.WIDTHxHEIGHT|\*CustomPageSize True", raw):
        custom = (0.0, 0.0, 10000.0, 10000.0)
    default_key = next((o.defchoice for g in ppd.optionGroups for o in g.options
                        if o.keyword == "PageSize"), None)
    p = next((p for p in papers if p.key == default_key), None)
    custom_margins = p.margins() if p else (0.0, 0.0, 0.0, 0.0)

    res = re.search(r"^\*DefaultResolution:\s*(\S+)", raw, re.M)
    resolution_text = res[1].replace("dpi", " dpi") if res else ""

    return Printer(name, attrs.get("printer-info", name), papers, options,
                   resolution_text, custom, custom_margins)


_MEDIA_DIM = re.compile(r"_([\d.]+)x([\d.]+)(mm|in)$")


def get_status(name: str) -> Status:
    try:
        a = _connect().getPrinterAttributes(name, requested_attributes=[
            "printer-state", "printer-state-message", "printer-state-reasons",
            "printer-is-accepting-jobs", "queued-job-count", "media-ready",
            "marker-names", "marker-colors", "marker-levels", "marker-low-levels",
            "marker-types"])
    except Exception as exc:  # CUPS down, queue deleted, ...
        return Status(error=str(exc))
    s = Status(
        state=PRINTER_STATES.get(a.get("printer-state"), "unknown"),
        message=a.get("printer-state-message") or "",
        reasons=[r for r in _aslist(a.get("printer-state-reasons")) if r != "none"],
        accepting=bool(a.get("printer-is-accepting-jobs", True)),
        queued=a.get("queued-job-count", 0) or 0,
    )
    names = _aslist(a.get("marker-names"))
    colors = _aslist(a.get("marker-colors"))
    levels = _aslist(a.get("marker-levels"))
    lows = _aslist(a.get("marker-low-levels"))
    kinds = _aslist(a.get("marker-types"))
    for i, n in enumerate(names):
        s.markers.append(Marker(
            n,
            _first_color(colors[i] if i < len(colors) else ""),
            levels[i] if i < len(levels) else -1,
            lows[i] if i < len(lows) else 0,
            kinds[i] if i < len(kinds) else ""))
    for media in _aslist(a.get("media-ready")):
        m = _MEDIA_DIM.search(str(media))
        if m:
            k = 25.4 if m[3] == "in" else 1.0
            s.media_ready_mm.append((float(m[1]) * k, float(m[2]) * k))
    return s


def _first_color(value: str) -> str:
    """IPP marker colours look like '#00FFFF', '#00FFFF#FF00FF' or 'none'."""
    m = re.search(r"#[0-9A-Fa-f]{6}", value or "")
    return m[0] if m else "#888888"


def _aslist(v) -> list:
    if v is None:
        return []
    return list(v) if isinstance(v, (list, tuple)) else [v]


def submit(printer: str, pdf_path: str, title: str, options: dict[str, str]) -> int:
    return _connect().printFile(printer, pdf_path, title, options)


def job_state(job_id: int) -> tuple[int, str]:
    a = _connect().getJobAttributes(job_id, requested_attributes=[
        "job-state", "job-printer-state-message", "job-state-reasons"])
    state = a.get("job-state", 0)
    msg = a.get("job-printer-state-message") or ""
    reasons = [r for r in _aslist(a.get("job-state-reasons")) if r not in ("none", "job-printing")]
    if not msg and reasons:
        msg = ", ".join(reasons)
    return state, msg


def cancel(job_id: int) -> None:
    _connect().cancelJob(job_id)
