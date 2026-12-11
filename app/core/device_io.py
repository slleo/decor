"""后台设备 I/O：优先级队列、超时与挂死隔离。

- SerialIo：电机/继电器/CTD（单队列，RS485 有序）
- AnalyzerSta：CSStudio COM 生命周期（CoInitialize）
- 超时后放弃 worker 线程并重建，队列可继续（孤儿线程或至进程退出）
"""

from __future__ import annotations

import logging
import queue
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from PySide6.QtCore import QObject, QThread, QTimer, Signal

log = logging.getLogger("decor.io")

OnOk = Callable[[Any], None]
OnErr = Callable[[str], None]

# 数值越小优先级越高
PRIORITY_ESTOP = 0
PRIORITY_CONTROL = 10
PRIORITY_CONNECT = 15
PRIORITY_NORMAL = 20
PRIORITY_HEALTH = 50
PRIORITY_POLL = 60

DEFAULT_TIMEOUT_S = {
    PRIORITY_ESTOP: 8.0,
    PRIORITY_CONTROL: 30.0,
    PRIORITY_CONNECT: 120.0,
    PRIORITY_NORMAL: 60.0,
    PRIORITY_HEALTH: 8.0,
    PRIORITY_POLL: 5.0,
}

# 限制低优先级积压；控制/急停始终入队
_MAX_LOW_PRIO_QUEUED = 8


@dataclass(order=True)
class _QueueItem:
    priority: int
    seq: int
    cmd: "IoCommand" = field(compare=False)


@dataclass
class IoCommand:
    # 显式 I/O 命令（审计/优先级/超时）
    name: str
    fn: Callable[[], Any]
    channel: str  # "serial" | "analyzer"
    priority: int = PRIORITY_NORMAL
    timeout_s: float = 60.0
    coalesce_key: str = ""  # 同键已排队/执行中则丢弃
    job_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    created_at: float = field(default_factory=time.time)
    generation: int = 0  # 出队时写入 worker 代数


def _noop() -> None:
    return None


# 唤醒阻塞中的 get()，不执行业务（最高优先级，便于停机）
_STOP_SENTINEL = IoCommand(
    name="__stop__", fn=_noop, channel="", priority=PRIORITY_ESTOP, timeout_s=0.1
)


class _IoWorker(QThread):
    finished_ok = Signal(str, object, int)  # job_id, result, generation
    finished_err = Signal(str, str, int)  # job_id, message, generation

    def __init__(
        self,
        name: str,
        work_q: queue.PriorityQueue,
        *,
        apartment: Optional[str] = None,
        generation: int = 0,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName(name)
        self._q = work_q
        self._apartment = apartment
        self._generation = generation
        self._stopping = False
        self._active_job_id: Optional[str] = None
        self._active_name: str = ""
        self._active_t0: float = 0.0
        self._active_timeout: float = 0.0

    @property
    def generation(self) -> int:
        return self._generation

    def active_snapshot(self) -> Optional[tuple[str, str, float, float]]:
        # job_id, name, started_at, timeout_s；无活动任务时 None
        jid = self._active_job_id
        if not jid:
            return None
        return (jid, self._active_name, self._active_t0, self._active_timeout)

    def request_stop(self) -> None:
        self._stopping = True

    def wake_stop(self) -> None:
        """投递停机毒丸（仅优雅退出时用；隔离换代勿调用，以免被新 worker 误吞）。"""
        try:
            self._q.put(_QueueItem(priority=PRIORITY_ESTOP, seq=0, cmd=_STOP_SENTINEL))
        except Exception:
            pass

    def run(self) -> None:  # noqa: N802
        com_ready = False
        if self._apartment == "sta":
            try:
                import pythoncom  # type: ignore

                pythoncom.CoInitialize()
                com_ready = True
                log.info("%s STA apartment initialized · gen=%s", self.objectName(), self._generation)
            except Exception as e:
                log.exception("%s CoInitialize failed: %s", self.objectName(), e)

        try:
            # 空闲用较长 get 超时，避免 50ms 空转唤醒；停机靠 request_stop 毒丸
            while not self._stopping:
                try:
                    item: _QueueItem = self._q.get(timeout=1.0)
                except queue.Empty:
                    continue
                cmd = item.cmd
                if cmd is _STOP_SENTINEL or cmd.name == "__stop__":
                    break
                cmd.generation = self._generation
                self._active_job_id = cmd.job_id
                self._active_name = cmd.name
                # monotonic for timeout watch (immune to wall-clock jumps / sleep skew)
                self._active_t0 = time.monotonic()
                self._active_timeout = float(cmd.timeout_s or 60.0)
                t0 = time.perf_counter()
                try:
                    result = cmd.fn()
                    ms = (time.perf_counter() - t0) * 1000
                    # Avoid flooding DEBUG on high-rate poll/health success (IPC disk/CPU)
                    if ms >= 200.0 or cmd.priority <= PRIORITY_CONTROL:
                        log.debug(
                            "%s job %s (%s) ok · %.0fms · gen=%s",
                            self.objectName(),
                            cmd.job_id[:8],
                            cmd.name,
                            ms,
                            self._generation,
                        )
                    self.finished_ok.emit(cmd.job_id, result, self._generation)
                except Exception as e:
                    ms = (time.perf_counter() - t0) * 1000
                    log.warning(
                        "%s job %s (%s) fail · %.0fms · gen=%s · %s",
                        self.objectName(),
                        cmd.job_id[:8],
                        cmd.name,
                        ms,
                        self._generation,
                        e,
                    )
                    self.finished_err.emit(cmd.job_id, str(e), self._generation)
                finally:
                    self._active_job_id = None
                    self._active_name = ""
                    self._active_t0 = 0.0
        finally:
            if com_ready:
                try:
                    import pythoncom  # type: ignore

                    pythoncom.CoUninitialize()
                except Exception:
                    pass
            log.info("%s stopped · gen=%s", self.objectName(), self._generation)


# 将阻塞驱动调用提交到 GUI 外线程
class DeviceIoService(QObject):
    worker_isolated = Signal(str, str)  # channel, reason

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        # job_id -> (on_ok, on_err, channel)
        self._callbacks: dict[str, tuple[Optional[OnOk], Optional[OnErr], str]] = {}
        self._job_coalesce: dict[str, str] = {}
        self._lock = threading.Lock()
        self._seq = 0
        self._serial_q: queue.PriorityQueue = queue.PriorityQueue()
        self._analyzer_q: queue.PriorityQueue = queue.PriorityQueue()
        self._queued_keys: set[str] = set()
        self._serial_gen = 1
        self._analyzer_gen = 1
        self._serial: Optional[_IoWorker] = None
        self._analyzer: Optional[_IoWorker] = None
        self._abandoned: list[_IoWorker] = []
        self._shutting_down = False
        self._last_ok_mono: float = 0.0

        self._serial = self._spawn("serial")
        self._analyzer = self._spawn("analyzer")
        self._analyzer_ready = threading.Event()
        self.submit_analyzer(
            lambda: None,
            on_ok=lambda _r: self._analyzer_ready.set(),
            name="sta.ready",
            priority=PRIORITY_ESTOP,
            timeout_s=5.0,
        )

        self._watch = QTimer(self)
        self._watch.setInterval(500)
        self._watch.timeout.connect(self._watch_timeouts)
        self._watch.start()

    def last_ok_age_s(self) -> Optional[float]:
        """距上次 I/O 成功的秒数；尚无成功记录时返回 None。"""
        if self._last_ok_mono <= 0:
            return None
        return max(0.0, time.monotonic() - self._last_ok_mono)

    def _spawn(self, channel: str) -> _IoWorker:
        if channel == "analyzer":
            gen = self._analyzer_gen
            w = _IoWorker(
                f"AnalyzerSta-g{gen}",
                self._analyzer_q,
                apartment="sta",
                generation=gen,
                parent=None,  # 被放弃的 worker 不随父对象销毁
            )
            w.finished_ok.connect(self._on_ok)
            w.finished_err.connect(self._on_err)
            w.start()
            self._analyzer = w
            return w
        gen = self._serial_gen
        w = _IoWorker(
            f"SerialIo-g{gen}",
            self._serial_q,
            apartment=None,
            generation=gen,
            parent=None,
        )
        w.finished_ok.connect(self._on_ok)
        w.finished_err.connect(self._on_err)
        w.start()
        self._serial = w
        return w

    def queue_depth(self, channel: str) -> int:
        q = self._analyzer_q if channel == "analyzer" else self._serial_q
        return int(q.qsize())

    # 提交串口 I/O 任务
    def submit_serial(
        self,
        fn: Callable[[], Any],
        *,
        on_ok: Optional[OnOk] = None,
        on_err: Optional[OnErr] = None,
        name: str = "serial",
        priority: int = PRIORITY_NORMAL,
        timeout_s: Optional[float] = None,
        coalesce_key: str = "",
    ) -> str:
        return self._enqueue(
            "serial",
            fn,
            on_ok=on_ok,
            on_err=on_err,
            name=name,
            priority=priority,
            timeout_s=timeout_s,
            coalesce_key=coalesce_key,
        )

    # 提交电化学 I/O 任务
    def submit_analyzer(
        self,
        fn: Callable[[], Any],
        *,
        on_ok: Optional[OnOk] = None,
        on_err: Optional[OnErr] = None,
        name: str = "analyzer",
        priority: int = PRIORITY_NORMAL,
        timeout_s: Optional[float] = None,
        coalesce_key: str = "",
    ) -> str:
        return self._enqueue(
            "analyzer",
            fn,
            on_ok=on_ok,
            on_err=on_err,
            name=name,
            priority=priority,
            timeout_s=timeout_s,
            coalesce_key=coalesce_key,
        )

    def submit_estop_serial(
        self,
        fn: Callable[[], Any],
        *,
        on_ok: Optional[OnOk] = None,
        on_err: Optional[OnErr] = None,
        name: str = "estop.serial",
    ) -> str:
        return self.submit_serial(
            fn,
            on_ok=on_ok,
            on_err=on_err,
            name=name,
            priority=PRIORITY_ESTOP,
            timeout_s=DEFAULT_TIMEOUT_S[PRIORITY_ESTOP],
        )

    def submit_estop_analyzer(
        self,
        fn: Callable[[], Any],
        *,
        on_ok: Optional[OnOk] = None,
        on_err: Optional[OnErr] = None,
        name: str = "estop.analyzer",
    ) -> str:
        return self.submit_analyzer(
            fn,
            on_ok=on_ok,
            on_err=on_err,
            name=name,
            priority=PRIORITY_ESTOP,
            timeout_s=DEFAULT_TIMEOUT_S[PRIORITY_ESTOP],
        )

    # 阻塞调用线程直到完成（勿在 GUI 线程使用）
    def call_serial_sync(self, fn: Callable[[], Any], timeout_s: float = 60.0) -> Any:
        return self._call_sync("serial", fn, timeout_s)

    def call_analyzer_sync(self, fn: Callable[[], Any], timeout_s: float = 180.0) -> Any:
        self._analyzer_ready.wait(timeout=5.0)
        return self._call_sync("analyzer", fn, timeout_s)

    # 停止 watcher、请求 worker 退出并短暂等待
    def graceful_shutdown(self, timeout_s: float = 4.0) -> bool:
        self._shutting_down = True
        self._watch.stop()
        clean = True
        for w, label in ((self._serial, "serial"), (self._analyzer, "analyzer")):
            if w is None:
                continue
            w.request_stop()
            w.wake_stop()
            if not w.wait(int(max(0.2, timeout_s / 2) * 1000)):
                log.error(
                    "device I/O %s worker did not stop in %.1fs — abandoning (unclean)",
                    label,
                    timeout_s / 2,
                )
                self._abandoned.append(w)
                clean = False
            else:
                try:
                    w.finished_ok.disconnect(self._on_ok)
                    w.finished_err.disconnect(self._on_err)
                except Exception:
                    pass
        self._serial = None
        self._analyzer = None
        if not clean:
            log.error(
                "UNCLEAN SHUTDOWN: device I/O worker hung; instruments may still be running"
            )
        return clean

    # 兼容旧别名
    def shutdown(self, timeout_s: float = 8.0) -> None:
        self.graceful_shutdown(timeout_s=timeout_s)

    def _enqueue(
        self,
        channel: str,
        fn: Callable[[], Any],
        *,
        on_ok: Optional[OnOk],
        on_err: Optional[OnErr],
        name: str,
        priority: int,
        timeout_s: Optional[float],
        coalesce_key: str,
    ) -> str:
        if self._shutting_down and priority > PRIORITY_ESTOP:
            if on_err:
                on_err("I/O service shutting down")
            return ""

        to = float(
            timeout_s
            if timeout_s is not None
            else DEFAULT_TIMEOUT_S.get(priority, 60.0)
        )
        key = coalesce_key.strip()
        with self._lock:
            if key and key in self._queued_keys:
                log.debug("coalesce drop %s (%s)", key, name)
                # 静默跳过；健康检查已有 inflight 保护
                return ""
            if priority >= PRIORITY_HEALTH:
                q = self._analyzer_q if channel == "analyzer" else self._serial_q
                if q.qsize() >= _MAX_LOW_PRIO_QUEUED:
                    log.debug("drop low-prio %s — queue full (%s)", name, q.qsize())
                    return ""
            self._seq += 1
            seq = self._seq
            cmd = IoCommand(
                name=name,
                fn=fn,
                channel=channel,
                priority=int(priority),
                timeout_s=to,
                coalesce_key=key,
            )
            if key:
                self._queued_keys.add(key)
                self._job_coalesce[cmd.job_id] = key
            self._callbacks[cmd.job_id] = (on_ok, on_err, channel)
            q = self._analyzer_q if channel == "analyzer" else self._serial_q
            q.put(_QueueItem(priority=cmd.priority, seq=seq, cmd=cmd))
            return cmd.job_id

    def _call_sync(self, channel: str, fn: Callable[[], Any], timeout_s: float) -> Any:
        done = threading.Event()
        box: dict[str, Any] = {}

        def job() -> Any:
            try:
                result = fn()
                box["ok"] = True
                box["result"] = result
                return result
            except Exception as e:
                box["ok"] = False
                box["error"] = str(e)
                raise
            finally:
                done.set()

        submit = self.submit_analyzer if channel == "analyzer" else self.submit_serial
        jid = submit(
            job,
            on_ok=None,
            on_err=None,
            name=f"sync.{channel}",
            priority=PRIORITY_CONTROL,
            timeout_s=timeout_s,
        )
        if not jid:
            raise RuntimeError("device I/O rejected (shutting down or queue saturated)")
        if not done.wait(timeout=timeout_s + 1.0):
            raise TimeoutError(f"device I/O timed out after {timeout_s:g}s")
        if not box.get("ok"):
            raise RuntimeError(str(box.get("error") or "device I/O failed"))
        return box.get("result")

    def _watch_timeouts(self) -> None:
        if self._shutting_down:
            return
        now = time.monotonic()
        for channel, worker in (("serial", self._serial), ("analyzer", self._analyzer)):
            if worker is None:
                continue
            snap = worker.active_snapshot()
            if not snap:
                continue
            job_id, name, t0, timeout_s = snap
            if t0 <= 0 or timeout_s <= 0:
                continue
            if now - t0 < timeout_s:
                continue
            reason = (
                f"I/O timeout after {timeout_s:g}s · job={name} · "
                f"isolating {channel} worker"
            )
            log.error(reason)
            self._isolate_channel(channel, job_id, reason)

    def _isolate_channel(self, channel: str, job_id: str, reason: str) -> None:
        old = self._analyzer if channel == "analyzer" else self._serial
        if old is None:
            return
        # 先失败挂死任务的回调
        self._fail_job(job_id, reason)
        old.request_stop()
        self._abandoned.append(old)
        try:
            old.finished_ok.disconnect(self._on_ok)
            old.finished_err.disconnect(self._on_err)
        except Exception:
            pass
        if channel == "analyzer":
            self._analyzer_gen += 1
            self._analyzer_ready.clear()
            self._spawn("analyzer")
            self.submit_analyzer(
                lambda: None,
                on_ok=lambda _r: self._analyzer_ready.set(),
                name="sta.ready",
                priority=PRIORITY_ESTOP,
                timeout_s=5.0,
            )
        else:
            self._serial_gen += 1
            self._spawn("serial")
        self.worker_isolated.emit(channel, reason)
        log.error(
            "isolated %s worker — new generation running; orphan thread may linger",
            channel,
        )

    def _fail_job(self, job_id: str, message: str) -> None:
        on_ok, on_err, _channel = self._pop(job_id)
        if on_err is not None:
            try:
                on_err(message)
            except Exception:
                log.exception("on_err after isolate")
        elif on_ok is None:
            log.warning("unhandled I/O timeout [%s]: %s", job_id, message)

    def _on_ok(self, job_id: str, result: object, generation: int) -> None:
        self._last_ok_mono = time.monotonic()
        on_ok, _on_err, _channel = self._pop(job_id)
        if on_ok is None and _on_err is None:
            return  # 已被隔离或合并去重处理
        if on_ok is not None:
            try:
                on_ok(result)
            except Exception:
                log.exception("on_ok handler")

    def _on_err(self, job_id: str, message: str, generation: int) -> None:
        _on_ok, on_err, _channel = self._pop(job_id)
        if _on_ok is None and on_err is None:
            return
        if on_err is not None:
            try:
                on_err(message)
            except Exception:
                log.exception("on_err handler")
        else:
            log.warning("unhandled I/O error [%s]: %s", job_id, message)

    def _pop(self, job_id: str) -> tuple[Optional[OnOk], Optional[OnErr], str]:
        with self._lock:
            key = self._job_coalesce.pop(job_id, "")
            if key:
                self._queued_keys.discard(key)
            return self._callbacks.pop(job_id, (None, None, ""))

    def clear_coalesce(self, key: str) -> None:
        with self._lock:
            self._queued_keys.discard(key)
