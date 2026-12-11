from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QObject, QTimer, Signal

from app.missions.models import MissionDoc, SuiteDoc

log = logging.getLogger("decor.mission")

PackageLike = MissionDoc | SuiteDoc


class MissionScheduler(QObject):
    """墙钟 HH:MM 触发；持久化已触发记录，启动时补跑漏项。"""

    trigger = Signal(object)  # MissionDoc | SuiteDoc
    status = Signal(str)

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        state_path: Optional[Path] = None,
        catch_up_hours: float = 6.0,
    ) -> None:
        super().__init__(parent)
        self._missions: list[PackageLike] = []
        self._enabled = True
        self._fired: set[str] = set()  # YYYY-MM-DD|name|HH:MM
        self._state_path = Path(state_path) if state_path else None
        self._catch_up_hours = max(0.0, float(catch_up_hours))
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)
        self._load_state()

    @property
    def enabled(self) -> bool:
        return self._enabled

    def set_enabled(self, on: bool) -> None:
        self._enabled = bool(on)
        self.status.emit("scheduler enabled" if self._enabled else "scheduler paused")

    def set_missions(self, missions: list[PackageLike]) -> None:
        self._missions = list(missions)

    def set_state_path(self, path: Path) -> None:
        self._state_path = Path(path)
        self._load_state()

    def start(self, *, catch_up: bool = True) -> None:
        if not self._timer.isActive():
            self._timer.start()
            self.status.emit("scheduler running")
        # 进程宕机/重启期间错过的时段（可推迟到启动静默连接之后）
        if catch_up:
            n = self.catch_up_missed()
            if n:
                self.status.emit(f"catch-up: {n} missed run(s)")

    def stop(self) -> None:
        self._timer.stop()
        self._save_state()
        self.status.emit("scheduler stopped")


    def next_fires(self, *, limit: int = 12) -> list[tuple[str, str]]:
        now = datetime.now()
        today = now.strftime("%Y-%m-%d")
        hhmm_now = now.strftime("%H:%M")
        upcoming: list[tuple[str, str, str]] = []
        for m in self._missions:
            if not m.schedule_enabled:
                continue
            for t in m.schedule.times:
                key = f"{today}|{m.name}|{t}"
                if key in self._fired:
                    continue
                if t >= hhmm_now:
                    upcoming.append((t, m.name, t))
        upcoming.sort(key=lambda x: x[0])
        return [(name, t) for _, name, t in upcoming[:limit]]

    # 补跑今日已过但未记录的时段（崩溃恢复）
    def catch_up_missed(self) -> int:
        """今日已过时段在 catch_up_hours 内则补触发。"""
        if not self._enabled or self._catch_up_hours <= 0:
            return 0
        now = datetime.now()
        today = now.strftime("%Y-%m-%d")
        grace = timedelta(hours=self._catch_up_hours)
        fired_n = 0
        # 按时刻排序，早的先入队
        pending: list[tuple[datetime, PackageLike, str]] = []
        dirty = False
        for m in self._missions:
            if not m.schedule_enabled:
                continue
            for t in m.schedule.times:
                key = f"{today}|{m.name}|{t}"
                if key in self._fired:
                    continue
                try:
                    slot = datetime.strptime(f"{today} {t}", "%Y-%m-%d %H:%M")
                except ValueError:
                    continue
                if slot > now:
                    continue
                if now - slot > grace:
                    # 超时 — 标记跳过，避免反复尝试
                    self._fired.add(key)
                    dirty = True
                    log.info(
                        "schedule miss expired %s @ %s (>%sh)",
                        m.name,
                        t,
                        self._catch_up_hours,
                    )
                    continue
                pending.append((slot, m, t))
        pending.sort(key=lambda x: x[0])
        for _slot, m, t in pending:
            key = f"{today}|{m.name}|{t}"
            if key in self._fired:
                continue
            self._fired.add(key)
            fired_n += 1
            dirty = True
            log.info("schedule catch-up %s @ %s", m.name, t)
            self.trigger.emit(m)
        if dirty:
            self._save_state()
        return fired_n

    def _tick(self) -> None:
        if not self._enabled:
            return
        now = datetime.now()
        today = now.strftime("%Y-%m-%d")
        hhmm = now.strftime("%H:%M")
        # 清除非今日 key
        before = len(self._fired)
        self._fired = {k for k in self._fired if k.startswith(today)}
        if len(self._fired) != before:
            self._save_state()
        for m in self._missions:
            if not m.schedule_enabled:
                continue
            for t in m.schedule.times:
                if t != hhmm:
                    continue
                key = f"{today}|{m.name}|{t}"
                if key in self._fired:
                    continue
                self._fired.add(key)
                self._save_state()
                log.info("schedule fire %s @ %s", m.name, t)
                self.trigger.emit(m)

    def _load_state(self) -> None:
        if not self._state_path or not self._state_path.is_file():
            return
        try:
            data = json.loads(self._state_path.read_text(encoding="utf-8"))
            items = data.get("fired") or []
            self._fired = {str(x) for x in items}
            log.info("schedule state loaded · %s keys", len(self._fired))
        except Exception as e:
            log.warning("schedule state load: %s", e)

    def _save_state(self) -> None:
        if not self._state_path:
            return
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "fired": sorted(self._fired),
                "updated_at": datetime.now().isoformat(timespec="seconds"),
            }
            tmp = self._state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self._state_path)
        except OSError as e:
            log.warning("schedule state save: %s", e)