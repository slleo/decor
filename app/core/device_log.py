"""Device API call logging (device-api.log)."""

from __future__ import annotations

import logging
import time
from contextlib import contextmanager
from typing import Any, Iterator, Optional

_api = logging.getLogger("decor.device_api")

# 健康探测成功日志降采样；失败始终记录
_health_ok_counter: dict[str, int] = {}
_HEALTH_OK_EVERY = 5


def _fmt_params(params: Optional[dict[str, Any]]) -> str:
    if not params:
        return "{}"
    parts = []
    for k, v in params.items():
        s = str(v)
        if len(s) > 48:
            s = s[:45] + "…"
        parts.append(f"{k}={s}")
    return " ".join(parts) if parts else "{}"


# 写入一条结构化 API 日志
def log_api(
    device: str,
    api: str,
    *,
    params: Optional[dict[str, Any]] = None,
    latency_ms: Optional[float] = None,
    status: str = "OK",
    detail: str = "",
) -> None:
    lat = f"{latency_ms:.1f}ms" if latency_ms is not None else "-"
    det = (detail or "").replace("\n", " ").strip()
    if len(det) > 160:
        det = det[:157] + "…"
    line = f"{device} | {api} | {_fmt_params(params)} | {lat} | {status} | {det}"
    _api.info("%s", line)


# 将 UI 总线 TX/RX/SYS 镜像到 device-api.log
def log_bus_line(device: str, direction: str, summary: str) -> None:
    log_api(device, direction, params=None, latency_ms=None, status="OK", detail=summary)


# 记录健康检查结果（成功降采样）
def log_health(
    device: str,
    *,
    ok: bool,
    latency_ms: Optional[float],
    detail: str = "",
) -> None:
    key = device.upper()
    if ok:
        n = _health_ok_counter.get(key, 0) + 1
        _health_ok_counter[key] = n
        if n % _HEALTH_OK_EVERY != 0:
            return
        status = "OK"
    else:
        status = "FAIL"
    log_api(device, "health_check", latency_ms=latency_ms, status=status, detail=detail)


class _ApiResult:
    detail: str = ""
    status: str = "OK"

    def set_detail(self, text: str) -> None:
        self.detail = text

    def set_status(self, status: str) -> None:
        self.status = status


# 上下文管理器：记录设备 API 调用耗时与状态
@contextmanager
def api_call(device: str, api: str, **params: Any) -> Iterator[_ApiResult]:
    result = _ApiResult()
    t0 = time.perf_counter()
    try:
        yield result
    except Exception as e:
        ms = (time.perf_counter() - t0) * 1000
        log_api(
            device,
            api,
            params=params,
            latency_ms=ms,
            status="FAIL",
            detail=result.detail or str(e),
        )
        raise
    else:
        ms = (time.perf_counter() - t0) * 1000
        log_api(
            device,
            api,
            params=params,
            latency_ms=ms,
            status=result.status,
            detail=result.detail,
        )
