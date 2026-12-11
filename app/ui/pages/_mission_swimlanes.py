"""Runtime swimlane progress panel for mission timeline execution."""

from __future__ import annotations
from app.i18n import tr

import re

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLayout,
    QLayoutItem,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from app.missions.timeline import LaneItemSnap, TimelineView

_STATUS_CN = {
    "pending": tr("lane.pending"),
    "running": tr("lane.running"),
    "waiting_complete": tr("lane.waiting_complete"),
    "waiting_online": tr("lane.waiting_online"),
    "delay_after": tr("lane.delay_after"),
    "done": tr("lane.done"),
    "failed": tr("lane.failed"),
    "skipped": tr("lane.skipped"),
}

_LANE_CN = {
    "analyzer": tr("lane.analyzer"),
    "ctd": tr("lane.ctd"),
    "motor": tr("lane.motor"),
    "relay": tr("lane.relay"),
    "script": tr("lane.script"),
    "timer": tr("lane.timer"),
    "default": tr("lane.default"),
}

_STATUS_COLORS = {
    "pending": QColor(140, 140, 150),
    "running": QColor(46, 140, 220),
    "waiting_complete": QColor(60, 170, 180),
    "waiting_online": QColor(220, 150, 40),
    "delay_after": QColor(100, 160, 200),
    "done": QColor(56, 160, 90),
    "failed": QColor(210, 70, 70),
    "skipped": QColor(120, 120, 120),
}

_DUR_SUFFIX_RE = re.compile(r"\s*[@·]\s*\d+(\.\d+)?\s*s\s*$", re.IGNORECASE)


def _item_caption(it: LaneItemSnap) -> str:
    """Node label + duration; avoid double `@…s` if label already has one."""
    lab = (it.label or "").strip() or it.stage_id or "?"
    lab = _DUR_SUFFIX_RE.sub("", lab).strip() or lab
    dur = max(0.0, float(it.duration_est_s or 0.0))
    return f"{lab}@{dur:.0f}s"


class SwimlaneCanvas(QWidget):
    """Gantt-style swimlanes with per-task progress fill."""

    LABEL_W = 90
    PAD = 12
    TOP = 10
    TRACK_H = 26
    CAPTION_H = 15
    ROW_PAD = 14
    CAPTION_GAP = 8
    PX_PER_S = 3.0
    MIN_TRACK_W = 360
    MAX_LANES = 4

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._view = TimelineView()
        self._content = QSize(480, self.height_for_lanes(1))
        self._min_w = 480  # natural minimum computed from timeline
        self._viewport_w = 480  # last known scroll viewport width
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, False)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(self._content)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(self._min_w, self._content.height())

    def set_viewport_width(self, vw: int) -> None:
        """Called by the parent panel whenever the scroll viewport resizes."""
        target_w = max(self._min_w, vw)  # Keep minimum width; scrollbar will appear if viewport narrower
        if target_w != self._content.width():
            self._content = QSize(target_w, self._content.height())
            self.setFixedSize(self._content)
            self.update()

    @classmethod
    def height_for_lanes(cls, n: int) -> int:
        n = max(1, min(cls.MAX_LANES, int(n)))
        return cls.TOP + 26 + n * (cls.CAPTION_H + cls.TRACK_H + cls.ROW_PAD) - cls.ROW_PAD + cls.PAD

    def content_height(self) -> int:
        return int(self._content.height())

    def lane_count(self) -> int:
        return max(1, len(self._lanes(self._view)))

    def set_view(self, view: TimelineView | None) -> None:
        self._view = view or TimelineView()
        self._recompute_size()
        self.update()

    def _row_pitch(self) -> int:
        return self.CAPTION_H + self.TRACK_H + self.ROW_PAD

    def _theme_is_light(self) -> bool:
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance()
        return bool(app and str(app.property("marineTheme") or "") == "light")

    def _palette_tones(self) -> dict[str, QColor]:
        """Softer chart tones (background was previously too heavy)."""
        if self._theme_is_light():
            return {
                "bg": QColor(245, 248, 251),
                "row_alt": QColor(230, 238, 245, 70),
                "chip": QColor(200, 214, 226, 90),
                "track": QColor(190, 206, 220, 55),
                "grid": QColor(150, 170, 190, 45),
                "ruler": QColor(150, 170, 190, 100),
            }
        return {
            "bg": QColor(40, 62, 82),
            "row_alt": QColor(255, 255, 255, 10),
            "chip": QColor(160, 185, 205, 40),
            "track": QColor(150, 175, 200, 28),
            "grid": QColor(160, 185, 205, 35),
            "ruler": QColor(160, 185, 205, 80),
        }
    def _lanes(self, view: TimelineView) -> list[str]:
        lanes = list(view.lanes or ["default"])
        for it in view.items:
            if it.lane not in lanes:
                lanes.append(it.lane)
        return lanes or ["default"]

    def _items_by_lane(
        self, view: TimelineView, lanes: list[str]
    ) -> dict[str, list[LaneItemSnap]]:
        by_lane: dict[str, list[LaneItemSnap]] = {ln: [] for ln in lanes}
        for it in view.items:
            by_lane.setdefault(it.lane, []).append(it)
        for ln in by_lane:
            by_lane[ln].sort(key=lambda it: (float(it.start_at_s), it.stage_id))
        return by_lane

    def _pack_captions(
        self,
        items: list[LaneItemSnap],
        *,
        track_x0: float,
        track_w: float,
        span: float,
        fm: QFontMetrics,
    ) -> list[tuple[LaneItemSnap, QRectF, float, str]]:
        """Place captions left-to-right without overlap.

        Prefer aligning to bar start; if the previous caption still occupies that
        x, push this one right so text remains readable across connecting bars.
        """
        chart_right = track_x0 + track_w
        next_free = track_x0
        placed: list[tuple[LaneItemSnap, QRectF, float, str]] = []
        for it in items:
            tip = _item_caption(it)
            tw = float(fm.horizontalAdvance(tip) + 2)
            x0 = track_x0 + track_w * (float(it.start_at_s) / span)
            bw = max(10.0, track_w * (float(it.duration_est_s) / span))
            if x0 + bw > chart_right:
                bw = max(10.0, chart_right - x0)
            bar = QRectF(x0, 0.0, bw, 1.0)  # y filled by caller
            tx = max(x0, next_free)
            avail = max(12.0, chart_right - tx)
            if tw > avail:
                tip = fm.elidedText(tip, Qt.TextElideMode.ElideRight, int(avail))
                tw = float(fm.horizontalAdvance(tip) + 2)
            placed.append((it, bar, tx, tip))
            next_free = tx + tw + self.CAPTION_GAP
        return placed

    def _needed_track_w(self, view: TimelineView, span: float, fm: QFontMetrics) -> int:
        """Track width must fit timeline scale and packed captions."""
        by_time = max(self.MIN_TRACK_W, int(span * self.PX_PER_S))
        lanes = self._lanes(view)
        by_lane = self._items_by_lane(view, lanes)
        track_w = float(by_time)
        for _ in range(3):
            need = track_w
            for items in by_lane.values():
                if not items:
                    continue
                packed = self._pack_captions(
                    items, track_x0=0.0, track_w=track_w, span=span, fm=fm
                )
                if not packed:
                    continue
                _it, _bar, tx, tip = packed[-1]
                end = tx + fm.horizontalAdvance(tip) + 2
                need = max(need, end)
            if need <= track_w + 0.5:
                break
            track_w = need
        return max(by_time, int(track_w + 0.5))

    def _recompute_size(self) -> None:
        view = self._view
        lanes = self._lanes(view)
        n = max(1, len(lanes))
        span = max(1.0, float(view.span_s or 1.0))
        font = QFont(self.font())
        font.setPointSize(max(8, font.pointSize() - 1))
        fm = QFontMetrics(font)
        track_w = self._needed_track_w(view, span, fm)
        w = self.LABEL_W + self.PAD * 2 + track_w
        # Height follows lane count (not a fixed tall minimum)
        h = self.TOP + 26 + n * self._row_pitch() - self.ROW_PAD + self.PAD
        self._min_w = max(320, w)
        # Apply viewport width to maintain responsiveness when data refreshes
        target_w = max(self._min_w, self._viewport_w)
        self._content = QSize(target_w, max(72, h))
        self.setFixedSize(self._content)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        w = self.width()
        h = self.height()
        fg = self.palette().color(self.foregroundRole())
        muted = QColor(fg)
        muted.setAlpha(130)
        tones = self._palette_tones()

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(tones["bg"])
        p.drawRect(0, 0, w, h)

        view = self._view
        lanes = self._lanes(view)
        by_lane = self._items_by_lane(view, lanes)
        span = max(1.0, float(view.span_s or 1.0))
        elapsed = max(0.0, float(view.elapsed_s or 0.0))

        label_w = self.LABEL_W
        pad = self.PAD
        top = self.TOP
        track_h = self.TRACK_H
        caption_h = self.CAPTION_H
        row_pitch = self._row_pitch()
        track_x0 = float(label_w + pad)
        track_w = float(max(40, w - label_w - pad * 2))

        font = QFont(self.font())
        font.setPointSize(max(8, font.pointSize() - 1))
        p.setFont(font)
        fm = p.fontMetrics()

        p.setPen(QPen(tones["ruler"], 1))
        p.drawLine(int(track_x0), top + 16, int(track_x0 + track_w), top + 16)
        for i in range(5):
            frac = i / 4.0
            x = track_x0 + track_w * frac
            p.setPen(QPen(tones["ruler"], 1))
            p.drawLine(int(x), top + 12, int(x), top + 16)
            p.setPen(muted)
            p.drawText(
                QRectF(x - 28, top - 2, 56, 14),
                Qt.AlignmentFlag.AlignCenter,
                f"{span * frac:.0f}s",
            )
        chart_top = top + 26

        for row, lane in enumerate(lanes):
            row_y = chart_top + row * row_pitch
            cap_y = row_y
            bar_y = row_y + caption_h
            name = _LANE_CN.get(lane, lane)
            items = by_lane.get(lane, [])

            if row % 2 == 1:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(tones["row_alt"])
                p.drawRect(QRectF(0, row_y - 2, w, row_pitch - 2))

            chip = QRectF(pad, bar_y + 2, label_w - 10, track_h - 4)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(tones["chip"])
            p.drawRoundedRect(chip, 6, 6)
            p.setPen(fg)
            elided = fm.elidedText(name, Qt.TextElideMode.ElideRight, int(chip.width() - 4))
            p.drawText(chip, Qt.AlignmentFlag.AlignCenter, elided)

            track = QRectF(track_x0, bar_y, track_w, track_h)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(tones["track"])
            p.drawRoundedRect(track, 6, 6)
            p.setPen(QPen(tones["grid"], 1, Qt.PenStyle.DotLine))
            for i in range(1, 4):
                gx = track_x0 + track_w * (i / 4.0)
                p.drawLine(int(gx), int(bar_y + 2), int(gx), int(bar_y + track_h - 2))

            packed = self._pack_captions(
                items,
                track_x0=track_x0,
                track_w=track_w,
                span=span,
                fm=fm,
            )

            for it, bar0, _tx, _tip in packed:
                bar = QRectF(bar0.x(), bar_y + 3, bar0.width(), track_h - 6)
                base = self._bar_color(it.status)
                p.setBrush(QColor(base.red(), base.green(), base.blue(), 48))
                p.setPen(QPen(base.darker(110), 1))
                p.drawRoundedRect(bar, 4, 4)
                fill_w = bar.width() * max(0.0, min(1.0, it.progress))
                if fill_w > 0:
                    fill = QRectF(bar.x(), bar.y(), fill_w, bar.height())
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(base)
                    p.drawRoundedRect(fill, 4, 4)

            p.setPen(fg)
            for _it, _bar0, tx, tip in packed:
                tw = float(fm.horizontalAdvance(tip) + 2)
                p.drawText(
                    QRectF(tx, cap_y, tw, caption_h),
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                    tip,
                )

        if elapsed > 0 and lanes:
            px = track_x0 + track_w * min(1.0, elapsed / span)
            bottom = chart_top + len(lanes) * row_pitch - self.ROW_PAD + 2
            # 判断是否运行完成（通过检查是否还有活跃的任务）
            # 如果所有 lane item 都是 done/failed/skipped，则视为完成
            is_active = any(it.status in ("running", "waiting_complete", "waiting_online", "delay_after") 
                           for items in by_lane.values() for it in items)
            is_completed = not is_active and len([it for items in by_lane.values() for it in items]) > 0
            line_color = QColor(255, 200, 50, 220) if is_completed else QColor(220, 90, 70, 220)
            p.setPen(QPen(line_color, 1.6))
            # 运行完成时标尺线顶部无箭头
            top_offset = chart_top if is_completed else chart_top - 4
            p.drawLine(int(px), int(top_offset), int(px), int(bottom))
            # 只在未完成时绘制箭头
            if not is_completed:
                p.setBrush(QColor(220, 90, 70))
                p.setPen(Qt.PenStyle.NoPen)
                tri = [
                    (px, chart_top - 8),
                    (px - 4, chart_top - 2),
                    (px + 4, chart_top - 2),
                ]
                p.drawPolygon(QPolygonF([QPointF(x, y) for x, y in tri]))

    @staticmethod
    def _bar_color(status: str) -> QColor:
        return _STATUS_COLORS.get(status, QColor(140, 140, 150))


class _StatusLegend(QWidget):
    """Compact color chips for task status."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        keys = (
            "pending",
            "running",
            "waiting_complete",
            "done",
            "failed",
        )
        for key in keys:
            chip = QLabel(f"● {_STATUS_CN[key]}")
            chip.setObjectName("muted")
            c = _STATUS_COLORS[key]
            chip.setStyleSheet(f"color: rgb({c.red()},{c.green()},{c.blue()});")
            lay.addWidget(chip)
        lay.addStretch(1)


class _FlowLayout(QLayout):
    """Left-to-right wrapping row layout for instrument chips + arrows."""

    def __init__(self, parent=None, *, h_spacing: int = 4, v_spacing: int = 4) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._h = h_spacing
        self._v = v_spacing

    def addItem(self, item: QLayoutItem) -> None:  # noqa: N802
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:  # noqa: N802
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int) -> QLayoutItem | None:  # noqa: N802
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self) -> Qt.Orientation:  # noqa: N802
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:  # noqa: N802
        return self.minimumSize()

    def minimumSize(self) -> QSize:  # noqa: N802
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        size += QSize(m.left() + m.right(), m.top() + m.bottom())
        return size

    def _do_layout(self, rect: QRect, *, test_only: bool) -> int:
        x = rect.x()
        y = rect.y()
        line_h = 0
        right = rect.right()
        for item in self._items:
            w = item.sizeHint()
            next_x = x + w.width() + self._h
            if line_h and next_x - self._h > right + 1:
                x = rect.x()
                y += line_h + self._v
                next_x = x + w.width() + self._h
                line_h = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), w))
            x = next_x
            line_h = max(line_h, w.height())
        return y + line_h - rect.y()


def _apply_flow_chip_status(chip: QLabel, status: str) -> None:
    """Color chip via dynamic property (theme QSS); never setStyleSheet on chip.

    Inline stylesheets on QLabel leak into that widget's QToolTip in Qt
    (tooltip then looks like another flow chip after the run starts).
    """
    key = (status or "pending").strip().lower() or "pending"
    if chip.property("taskStatus") == key and not chip.styleSheet():
        return
    chip.setProperty("taskStatus", key)
    # Clear any leftover inline sheet from older builds
    if chip.styleSheet():
        chip.setStyleSheet("")
    sty = chip.style()
    if sty is not None:
        sty.unpolish(chip)
        sty.polish(chip)
    chip.update()


class _InstrumentFlowStrip(QWidget):
    """Node-order instrument chain: 电化学 → 电机 → … (wraps; no horizontal scroll).

    Chips take swimlane task status colors while a run is active
    (blue=running, green=done, red=failed).
    """

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("flowStrip")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._flow = _FlowLayout(h_spacing=4, v_spacing=4)
        self._flow.setContentsMargins(0, 0, 0, 0)
        self.setLayout(self._flow)
        self._chips: list[QLabel] = []
        self._structure: tuple[str, ...] = ()

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._flow.heightForWidth(width)

    def clear(self) -> None:
        self.set_steps([])

    def set_from_view(self, view: TimelineView | None) -> None:
        if view is None or not view.items:
            self.set_steps([])
            return
        steps: list[tuple[str, str, str]] = []
        for it in view.items:
            label = _LANE_CN.get(it.lane, it.lane or tr("lane.device.default"))
            st = (it.status or "pending").strip().lower() or "pending"
            # Single short status word — chip already shows the instrument name
            tip = _STATUS_CN.get(st, st)
            steps.append((label, st, tip))
        self.set_steps(steps)

    def set_steps(self, steps: list) -> None:
        """Accept ``list[str]`` (preview labels) or ``list[(label, status, tip)]``."""
        normalized: list[tuple[str, str, str]] = []
        for step in steps:
            if isinstance(step, tuple):
                label = str(step[0] if len(step) > 0 else "")
                status = str(step[1] if len(step) > 1 else "pending")
                tip = str(step[2] if len(step) > 2 else "")
            else:
                label, status, tip = str(step), "pending", ""
            normalized.append((label, status, tip))

        structure = tuple(label for label, _, _ in normalized)
        if structure == self._structure and self._chips and len(self._chips) == len(normalized):
            # Same node order — only refresh colors / tooltips (avoids flicker on 100ms ticks)
            for chip, (label, status, tip) in zip(self._chips, normalized):
                chip.setText(label)
                chip.setToolTip(tip)
                _apply_flow_chip_status(chip, status)
            return

        while self._flow.count():
            item = self._flow.takeAt(0)
            if item is None:
                break
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._chips = []
        self._structure = structure

        if not normalized:
            empty = QLabel(tr("lane.no_nodes"))
            empty.setObjectName("muted")
            empty.setStyleSheet("font-size: 11px;")
            self._flow.addWidget(empty)
            self.updateGeometry()
            return

        for i, (text, status, tip) in enumerate(normalized):
            if i:
                arrow = QLabel("→")
                arrow.setObjectName("flowArrow")
                arrow.setAlignment(Qt.AlignmentFlag.AlignCenter)
                self._flow.addWidget(arrow)
            chip = QLabel(text)
            chip.setObjectName("flowChip")
            chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
            chip.setToolTip(tip)
            _apply_flow_chip_status(chip, status)
            self._flow.addWidget(chip)
            self._chips.append(chip)
        self.updateGeometry()


class MissionSwimlanePanel(QWidget):
    """Swimlane chart + status legend + instrument flow (inside GroupBox)."""

    _HSB_RESERVE = 12  # room for horizontal scrollbar inside the gray zone

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        lay = QVBoxLayout(self)
        # Top-aligned: extra window height goes to the instrument-flow footer
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.setAlignment(Qt.AlignmentFlag.AlignTop)

        head = QWidget()
        head.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        hl = QVBoxLayout(head)
        hl.setContentsMargins(8, 2, 8, 6)
        hl.setSpacing(0)
        self.sub = QLabel(tr("lane.waiting_start"))
        self.sub.setObjectName("muted")
        self.sub.setWordWrap(True)
        self.sub.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        hl.addWidget(self.sub)

        self.canvas = SwimlaneCanvas()
        self.scroll = QScrollArea()
        self.scroll.setObjectName("swimScroll")
        self.scroll.setWidgetResizable(False)
        self.scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        # Vertical rarely needed (≤4 lanes); keep as-needed for safety
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.scroll.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.scroll.setWidget(self.canvas)
        self.scroll.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.scroll.setViewportMargins(0, 0, 0, 0)

        foot = QWidget()
        foot.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        fl = QVBoxLayout(foot)
        fl.setContentsMargins(8, 6, 8, 4)
        fl.setSpacing(2)
        fl.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.status_legend = _StatusLegend()
        self.status_legend.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum
        )
        self.flow_strip = _InstrumentFlowStrip()
        self.flow_strip.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        fl.addWidget(self.status_legend, 0)
        fl.addSpacing(5)
        fl.addWidget(self.flow_strip, 1)

        self.title = QLabel("")
        self.title.hide()
        self.legend = self.sub
        lay.addWidget(head, 0)
        lay.addWidget(self.scroll, 0)
        lay.addWidget(foot, 1)
        self._sync_scroll_height()

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        # Minimum natural height (flow at wrap size); extra space is filled by stretch
        w = max(80, width - 16)
        flow_h = self.flow_strip.heightForWidth(w)
        legend_h = max(22, self.status_legend.sizeHint().height())
        head_h = max(20, self.sub.sizeHint().height()) + 8
        chart_h = self.scroll.height() or SwimlaneCanvas.height_for_lanes(1)
        return head_h + chart_h + 10 + legend_h + flow_h + 8

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        w = max(320, self.width() or 480)
        return QSize(w, self.heightForWidth(w))

    def sizeHint(self) -> QSize:  # noqa: N802
        return self.minimumSizeHint()

    def _sync_scroll_height(self) -> None:
        """Adaptive chart height + width: fill viewport, capped at 4-lane height."""
        vw = self.scroll.viewport().width()
        self.canvas._viewport_w = max(self.canvas._min_w, vw)
        self.canvas.set_viewport_width(vw)
        n = self.canvas.lane_count()
        content_h = self.canvas.content_height()
        cap_h = SwimlaneCanvas.height_for_lanes(SwimlaneCanvas.MAX_LANES)
        target = min(content_h, SwimlaneCanvas.height_for_lanes(n), cap_h)
        target = max(SwimlaneCanvas.height_for_lanes(1), target)
        self.scroll.setFixedHeight(int(target) + self._HSB_RESERVE)
        self.scroll.setMaximumHeight(cap_h + self._HSB_RESERVE)
        self.updateGeometry()
        parent = self.parentWidget()
        if parent is not None:
            parent.updateGeometry()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._sync_scroll_height()

    def clear(self) -> None:
        self.sub.setText(tr("lane.idle"))
        self.canvas.set_view(None)
        self.flow_strip.clear()
        self._sync_scroll_height()

    def apply_preview(
        self, title: str, view: TimelineView, *, execution: str = "timeline"
    ) -> None:
        mode_cn = tr("lane.preview_timeline") if execution == "timeline" else tr("lane.preview_serial")
        self.sub.setText(
            f"{title} · {mode_cn} · {tr('lane.ruler').format(s=view.span_s)} {tr('lane.not_running')}"
        )
        self.canvas.set_view(view)
        self.flow_strip.set_from_view(view)
        self._sync_scroll_height()

    def apply_snapshot(self, snap) -> None:
        name = (getattr(snap, "mission", "") or "").strip()
        exp = (getattr(snap, "experiment", "") or "").strip()
        title = exp or name or tr("lane.mission_fallback")
        if exp and name and exp != name:
            title = f"{exp}（{name}）"
        mode = getattr(snap, "execution", "serial") or "serial"
        mode_cn = tr("lane.running_timeline") if mode == "timeline" else tr("lane.running_serial")
        snap_state = getattr(snap, "state", "") or ""
        tv = getattr(snap, "timeline", None)
        if tv is None:
            self.sub.setText(f"{title} · {mode_cn} · {snap_state}")
            self.canvas.set_view(None)
            self.flow_strip.clear()
            self._sync_scroll_height()
            return
        self.canvas.set_view(tv)
        self.flow_strip.set_from_view(tv)
        
        # 检查是否所有任务都已完成（通过检查所有 lane item 的状态）
        # 如果所有 item 都处于终态（done/failed/skipped），显示对应的完成状态
        elapsed = float(tv.elapsed_s or 0.0)
        span = float(tv.span_s or 1.0)
        
        # 收集所有 lane item 的终态信息
        all_items = tv.items or []
        if all_items:
            final_states = [it.status for it in all_items]
            is_active = any(s in ("running", "waiting_complete", "waiting_online", "pending") 
                           for s in final_states)
            
            # 状态优先级：failed > aborted > done/skipped
            has_failed = any(s == "failed" for s in final_states)
            has_aborted = any(s == "aborted" for s in final_states)
            
            if not is_active:
                # 所有任务都已完成
                if has_failed:
                    time_text = tr("lane.mission_failed")
                elif has_aborted:
                    time_text = tr("lane.mission_aborted")
                else:
                    time_text = tr("lane.mission_completed")
            else:
                # 任务仍在运行
                time_text = f"{tr('lane.elapsed').format(s=elapsed)} / {tr('lane.ruler').format(s=span)}"
        else:
            time_text = f"{tr('lane.elapsed').format(s=elapsed)} / {tr('lane.ruler').format(s=span)}"
        
        self.sub.setText(
            f"{title} · {mode_cn} · {time_text}"
            + (f" · {tr('lane.queue').format(n=snap.queue_len)}" if getattr(snap, "queue_len", 0) else "")
        )
        self._sync_scroll_height()
