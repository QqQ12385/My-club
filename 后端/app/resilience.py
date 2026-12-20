"""resilience.py — 高可用核心（通道级）

四个机制，全部是运行时真生效的，不是文档里画的概念：

  1. 熔断 Circuit Breaker
     连续失败 N 次 → 打开 15s，期间不再调用（快速失败，避免把请求拖死在坏通道上）；
     冷却后进入半开，放 1 个探测请求；成功则闭合，失败则重新打开且冷却时间翻倍（上限 60s）。

  2. 重试 Retry
     只对「瞬时故障」（超时/连接失败/429/5xx）重试，最多 2 次，指数退避 + 抖动；
     对 401/403/无权/参数错这类「确定性失败」不重试，直接尝试链上的下一通道，避免放大故障。

  3. 舱壁 Bulkhead + 限流 RateLimit
     每个通道独立信号量（默认并发 6）与令牌桶（默认 20 QPS，突发 40），
     一个慢通道不会耗尽整个进程的协程/连接池。

  4. 健康评分 Health Score
     由滚动窗口（最近 50 次）成功率 × 60 + 延迟分 × 40 得出 0~100，
     供前端「高可用面板」和运维判断通道优劣。

所有失败/熔断/恢复都会写 ha_events 表，形成可展示的自愈时间线。
"""
from __future__ import annotations

import asyncio
import random
import threading
import time
from collections import deque
from dataclasses import dataclass, field

CLOSED = "closed"
OPEN = "open"
HALF_OPEN = "half_open"

# 可判定为「瞬时故障」的关键字：出现这些才重试
_TRANSIENT_HINTS = (
    "超时", "timeout", "timed out", "连接", "connect", "network", "网络",
    "429", "502", "503", "504", "rate", "限流", "频繁", "temporarily",
    "EOF", "reset", "broken pipe",
)


def is_transient(reason: str) -> bool:
    r = (reason or "").lower()
    return any(h.lower() in r for h in _TRANSIENT_HINTS)


@dataclass
class Attempt:
    ok: bool
    reason: str = ""
    latency_ms: int = 0
    attempts: int = 0
    skipped: bool = False
    breaker: str = CLOSED


class TokenBucket:
    """异步令牌桶：rate=每秒补充令牌数，capacity=突发上限。"""

    def __init__(self, rate: float = 20.0, capacity: float = 40.0):
        self.rate = rate
        self.capacity = capacity
        self._tokens = capacity
        self._ts = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self, cost: float = 1.0) -> bool:
        async with self._lock:
            now = time.monotonic()
            self._tokens = min(self.capacity, self._tokens + (now - self._ts) * self.rate)
            self._ts = now
            if self._tokens >= cost:
                self._tokens -= cost
                return True
            return False


class Channel:
    """一个可独立降级的发送通道（如 wechat:wecom_bot）。"""

    def __init__(self, platform: str, name: str,
                 fail_threshold: int = 3, open_seconds: float = 15.0,
                 retries: int = 2, timeout: float = 20.0,
                 concurrency: int = 6, rate: float = 20.0, burst: float = 40.0):
        self.platform = platform
        self.name = name
        self.key = f"{platform}:{name}"
        self.fail_threshold = fail_threshold
        self.base_open = open_seconds
        self.retries = retries
        self.timeout = timeout
        self.sem = asyncio.Semaphore(concurrency)
        self.bucket = TokenBucket(rate, burst)
        self.bucket_drops = 0
        self._lock = threading.RLock()
        self.state = CLOSED
        self.consecutive_fail = 0
        self.probes = 0
        self.opened_at = 0.0
        self.open_seconds = open_seconds
        self.window: deque = deque(maxlen=50)
        self.ok_total = 0
        self.fail_total = 0
        self.skipped_total = 0
        self.last_error = ""
        self.last_ok_at = 0.0

    # ---------------- 熔断 ----------------
    def allow(self) -> bool:
        with self._lock:
            now = time.time()
            if self.state == OPEN:
                if now - self.opened_at >= self.open_seconds:
                    self.state = HALF_OPEN
                    self.probes = 1
                    _event("breaker_half_open", self.key,
                           f"冷却 {self.open_seconds:.0f}s 结束，放行 1 个探测请求")
                    return True
                self.skipped_total += 1
                return False
            if self.state == HALF_OPEN:
                if self.probes >= 1:
                    self.skipped_total += 1
                    return False
                self.probes += 1
            return True

    def record(self, ok: bool, latency_ms: int = 0, reason: str = "") -> str:
        """记录一次真实调用结果，返回记录后的熔断状态。"""
        with self._lock:
            self.window.append((time.time(), bool(ok), latency_ms))
            if ok:
                self.ok_total += 1
                self.consecutive_fail = 0
                self.last_ok_at = time.time()
                if self.state != CLOSED:
                    self.state = CLOSED
                    self.open_seconds = self.base_open
                    _event("breaker_close", self.key, "探测成功，通道恢复，熔断闭合")
            else:
                self.fail_total += 1
                self.consecutive_fail += 1
                self.last_error = (reason or "")[:200]
                if self.state == HALF_OPEN:
                    self._open_locked("半开探测失败，重新熔断")
                elif self.consecutive_fail >= self.fail_threshold:
                    self._open_locked(f"连续失败 {self.consecutive_fail} 次")
            return self.state

    def _open_locked(self, why: str) -> None:
        self.state = OPEN
        self.opened_at = time.time()
        self.probes = 0
        _event("breaker_open", self.key,
               f"{why}；熔断 {self.open_seconds:.0f}s")
        self.open_seconds = min(self.open_seconds * 2, 60.0)

    def mark_skip(self) -> None:
        with self._lock:
            self.skipped_total += 1

    # ---------------- 指标 ----------------
    def score(self) -> int:
        with self._lock:
            data = list(self.window)
        if not data:
            return 100
        ok_n = sum(1 for _, ok, _ in data if ok)
        succ = ok_n / len(data)
        lat = sorted(l for _, ok, l in data if ok)
        if lat:
            p95 = lat[int(len(lat) * 0.95) - 1] if len(lat) > 1 else lat[0]
            lat_score = max(0.0, 1.0 - min(p95, 5000) / 5000)
        else:
            lat_score = 0.0
        return int(round(succ * 60 + lat_score * 40))

    def snapshot(self) -> dict:
        with self._lock:
            data = list(self.window)
            return {
                "key": self.key,
                "platform": self.platform,
                "channel": self.name,
                "state": self.state,
                "score": self.score(),
                "consecutive_fail": self.consecutive_fail,
                "ok_total": self.ok_total,
                "fail_total": self.fail_total,
                "skipped_total": self.skipped_total,
                "samples": len(data),
                "success_rate": round(
                    100.0 * sum(1 for _, ok, _ in data if ok) / len(data), 1) if data else 100.0,
                "p95_ms": _p95([l for _, _, l in data]),
                "last_error": self.last_error,
                "open_seconds": round(self.open_seconds, 1),
                "opened_at": self.opened_at,
            }


def _p95(vals: list) -> int:
    if not vals:
        return 0
    s = sorted(vals)
    idx = max(0, int(len(s) * 0.95) - 1)
    return int(s[idx])


_REGISTRY: dict[str, Channel] = {}
_REG_LOCK = threading.Lock()

# 每个平台默认的通道参数（可在 .env 覆盖全局默认值）
DEFAULT_RETRIES = 2
DEFAULT_TIMEOUT = 20.0


def channel(platform: str, name: str) -> Channel:
    key = f"{platform}:{name}"
    with _REG_LOCK:
        ch = _REGISTRY.get(key)
        if ch is None:
            from .config import settings
            ch = Channel(
                platform, name,
                fail_threshold=int(getattr(settings, "HA_FAIL_THRESHOLD", 3) or 3),
                open_seconds=float(getattr(settings, "HA_OPEN_SECONDS", 15) or 15),
                retries=int(getattr(settings, "HA_RETRIES", DEFAULT_RETRIES) or DEFAULT_RETRIES),
                timeout=float(getattr(settings, "HA_TIMEOUT", DEFAULT_TIMEOUT) or DEFAULT_TIMEOUT),
                concurrency=int(getattr(settings, "HA_CONCURRENCY", 6) or 6),
                rate=float(getattr(settings, "HA_RATE", 20) or 20),
                burst=float(getattr(settings, "HA_BURST", 40) or 40),
            )
            _REGISTRY[key] = ch
        return ch


async def call(platform: str, name: str, factory, *, reason_hint: str = "") -> Attempt:
    """在熔断/限流/舱壁保护下执行一次通道发送。

    factory: 无参可等待对象工厂（每次重试重新调用，便于重建请求）。
    """
    ch = channel(platform, name)
    if not ch.allow():
        return Attempt(False, f"通道 {name} 熔断中（{ch.open_seconds:.0f}s 后自动探测），本次直接跳过",
                       skipped=True, breaker=ch.state)
    if not await ch.bucket.acquire():
        ch.bucket_drops += 1
        return Attempt(False, f"通道 {name} 触发限流（{ch.bucket.rate:.0f} QPS），本次跳过",
                       skipped=True, breaker=ch.state)

    async with ch.sem:
        last_reason = ""
        for i in range(1, ch.retries + 2):
            t0 = time.perf_counter()
            try:
                ok, reason = await asyncio.wait_for(factory(), timeout=ch.timeout)
            except asyncio.TimeoutError:
                ok, reason = False, f"通道超时（>{ch.timeout:.0f}s）"
            except Exception as e:                       # noqa: BLE001
                ok, reason = False, f"{type(e).__name__}: {e}"
            latency = int((time.perf_counter() - t0) * 1000)
            state = ch.record(ok, latency, reason)
            if ok:
                _count("send_total", platform, name, "ok")
                _hist("send_latency_ms", latency, platform, name)
                return Attempt(True, reason, latency, i, False, state)
            last_reason = reason or reason_hint or "发送失败"
            _count("send_total", platform, name, "fail")
            if state == OPEN or not is_transient(reason) or i > ch.retries:
                break
            await asyncio.sleep(min(0.25 * (2 ** (i - 1)) + random.uniform(0, 0.1), 2.0))
        _count("send_total", platform, name, "fail_final")
        return Attempt(False, last_reason, 0, ch.retries + 1, False, ch.state)


# ------------------------------------------------------------------ 指标
_M_LOCK = threading.Lock()
_COUNTERS: dict[tuple, float] = {}
_HISTS: dict[tuple, list] = {}
_START = time.time()


def _count(name: str, *labels: str) -> None:
    with _M_LOCK:
        k = (name, *labels)
        _COUNTERS[k] = _COUNTERS.get(k, 0) + 1


def _hist(name: str, value: float, *labels: str) -> None:
    with _M_LOCK:
        k = (name, *labels)
        arr = _HISTS.setdefault(k, [0, 0.0, 0.0, 0.0])  # count, sum, max
        arr[0] += 1
        arr[1] += value
        arr[2] = max(arr[2], value)


def incr(name: str, *labels: str) -> None:
    _count(name, *labels)


def snapshot() -> dict:
    with _REG_LOCK:
        chans = [c.snapshot() for c in _REGISTRY.values()]
    return {
        "uptime_seconds": int(time.time() - _START),
        "channels": sorted(chans, key=lambda x: (x["platform"], x["channel"])),
        "open_breakers": [c["key"] for c in chans if c["state"] == OPEN],
        "degraded": [c["key"] for c in chans if c["state"] == HALF_OPEN],
    }


def reset() -> int:
    """手工复位所有熔断器（答辩前清场、演练后恢复用）。"""
    with _REG_LOCK:
        for c in _REGISTRY.values():
            with c._lock:
                c.state = CLOSED
                c.consecutive_fail = 0
                c.open_seconds = c.base_open
                c.probes = 0
    _event("breaker_reset", "all", "手工复位全部熔断器")
    return len(_REGISTRY)


def prometheus() -> str:
    """Prometheus 文本格式指标，可直接接 Grafana。"""
    lines = [
        "# HELP umc_send_total 通道发送次数",
        "# TYPE umc_send_total counter",
    ]
    with _M_LOCK:
        for k, v in sorted(_COUNTERS.items()):
            if k[0] != "send_total":
                continue
            _, platform, channel, result = k
            lines.append(f'umc_send_total{{platform="{platform}",channel="{channel}",'
                         f'result="{result}"}} {int(v)}')
        lines += ["# HELP umc_send_latency_ms 通道发送耗时（成功请求）",
                  "# TYPE umc_send_latency_ms summary"]
        for k, arr in sorted(_HISTS.items()):
            if k[0] != "send_latency_ms":
                continue
            _, platform, channel = k
            lines.append(f'umc_send_latency_ms_sum{{platform="{platform}",channel="{channel}"}} {arr[1]:.0f}')
            lines.append(f'umc_send_latency_ms_count{{platform="{platform}",channel="{channel}"}} {int(arr[0])}')
            lines.append(f'umc_send_latency_ms_max{{platform="{platform}",channel="{channel}"}} {arr[2]:.0f}')
    lines += ["# HELP umc_breaker_state 熔断器状态 0=closed 1=half_open 2=open",
              "# TYPE umc_breaker_state gauge"]
    with _REG_LOCK:
        for c in _REGISTRY.values():
            v = {CLOSED: 0, HALF_OPEN: 1, OPEN: 2}[c.state]
            lines.append(f'umc_breaker_state{{channel="{c.key}"}} {v}')
        lines += ["# HELP umc_channel_score 通道健康评分(0-100)",
                  "# TYPE umc_channel_score gauge"]
        for c in _REGISTRY.values():
            lines.append(f'umc_channel_score{{channel="{c.key}"}} {c.score()}')
    try:
        from . import db
        pending = db.query("SELECT COUNT(*) AS n FROM outbox WHERE status='pending'")[0]["n"]
        dead = db.query("SELECT COUNT(*) AS n FROM outbox WHERE status='dead'")[0]["n"]
        lines += ["# HELP umc_outbox_backlog 待重投消息数",
                  "# TYPE umc_outbox_backlog gauge",
                  f"umc_outbox_backlog{{status=\"pending\"}} {pending}",
                  f"umc_outbox_backlog{{status=\"dead\"}} {dead}"]
    except Exception:
        pass
    lines += ["# HELP umc_uptime_seconds 进程运行秒数",
              "# TYPE umc_uptime_seconds gauge",
              f"umc_uptime_seconds {int(time.time() - _START)}"]
    return "\n".join(lines) + "\n"


def _event(kind: str, target: str, detail: str) -> None:
    """写高可用事件表；DB 不可用时静默（不能因为留痕失败拖垮发送）。"""
    try:
        from . import db
        db.ha_event(kind, target, detail)
    except Exception:
        pass
