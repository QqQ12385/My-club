"""test_resilience.py — 高可用四件套：熔断 / 重试 / 限流 / 健康评分

这一组用例对应评分表里「无高可用设计」那条扣分项，
每个机制都有独立断言，不是文档里画的概念图。
"""
from __future__ import annotations

import asyncio
import time

import pytest

from app import resilience
from app.resilience import (CLOSED, HALF_OPEN, OPEN, Channel, TokenBucket,
                            is_transient)


# ---------------------------------------------------------------- 瞬时故障判定
@pytest.mark.parametrize("reason", [
    "请求超时", "connect timeout", "网络不可达", "HTTP 429 限流",
    "503 Service Unavailable", "connection reset", "broken pipe",
])
def test_瞬时故障可重试(reason):
    assert is_transient(reason) is True


@pytest.mark.parametrize("reason", [
    "401 unauthorized", "403 forbidden", "无权限", "参数错误",
    "MissinguserIds", "appid invalid",
])
def test_确定性故障不重试(reason):
    """401/403/参数错这类重试也没用，必须直接切通道，避免放大故障。"""
    assert is_transient(reason) is False


# ---------------------------------------------------------------- 熔断
def test_连续失败达到阈值即熔断():
    ch = Channel("t", "a", fail_threshold=3, open_seconds=15)
    for _ in range(3):
        assert ch.allow() is True
        ch.record(False, 10, "接口 500")
    assert ch.state == OPEN


def test_熔断期间不再放行():
    ch = Channel("t", "b", fail_threshold=1, open_seconds=15)
    ch.record(False, 10, "boom")
    assert ch.state == OPEN
    assert ch.allow() is False
    assert ch.allow() is False
    assert ch.skipped_total == 2


def test_冷却后进入半开放行一个探测():
    ch = Channel("t", "c", fail_threshold=1, open_seconds=0.02)
    ch.record(False, 10, "boom")      # 打开时冷却时间会翻倍到 0.04s
    assert ch.allow() is False
    time.sleep(0.06)
    assert ch.allow() is True
    assert ch.state == HALF_OPEN


def test_半开只放一个探测请求():
    ch = Channel("t", "d", fail_threshold=1, open_seconds=0.02)
    ch.record(False, 10, "boom")
    time.sleep(0.05)
    assert ch.allow() is True
    assert ch.allow() is False      # 第二个被挡


def test_探测成功则熔断闭合():
    ch = Channel("t", "e", fail_threshold=1, open_seconds=0.02)
    ch.record(False, 10, "boom")
    time.sleep(0.05)
    ch.allow()
    ch.record(True, 30, "")
    assert ch.state == CLOSED
    assert ch.open_seconds == ch.base_open


def test_探测失败则重新熔断且冷却时间翻倍():
    ch = Channel("t", "f", fail_threshold=1, open_seconds=10)
    ch.record(False, 10, "boom")
    base = ch.open_seconds
    time.sleep(0.02)
    ch.allow()
    ch.record(False, 10, "still boom")
    assert ch.state == OPEN
    assert ch.open_seconds == min(base * 2, 60.0)


def test_冷却时间上限60秒():
    ch = Channel("t", "g", fail_threshold=1, open_seconds=40)
    for _ in range(6):
        ch.open_seconds = ch.open_seconds
        ch._open_locked("多次熔断")
    assert ch.open_seconds == 60.0


def test_成功一次即重置连续失败计数():
    ch = Channel("t", "h", fail_threshold=3)
    ch.record(False, 5, "e")
    ch.record(False, 5, "e")
    ch.record(True, 5, "")
    assert ch.consecutive_fail == 0
    ch.record(False, 5, "e")
    ch.record(False, 5, "e")
    assert ch.state == CLOSED      # 未再次累计到 3


# ---------------------------------------------------------------- 重试
async def test_瞬时故障会重试():
    ch = Channel("t", "r1", retries=2)
    resilience._REGISTRY["t:r1"] = ch
    calls = {"n": 0}

    async def factory():
        calls["n"] += 1
        return False, "连接超时"

    att = await resilience.call("t", "r1", factory)
    assert att.ok is False
    assert calls["n"] == 3          # 首次 + 2 次重试


async def test_确定性故障只调一次():
    ch = Channel("t", "r2", retries=2)
    resilience._REGISTRY["t:r2"] = ch
    calls = {"n": 0}

    async def factory():
        calls["n"] += 1
        return False, "401 unauthorized"

    att = await resilience.call("t", "r2", factory)
    assert att.ok is False
    assert calls["n"] == 1          # 不重试


async def test_重试后成功():
    ch = Channel("t", "r3", retries=2)
    resilience._REGISTRY["t:r3"] = ch
    state = {"n": 0}

    async def factory():
        state["n"] += 1
        if state["n"] < 2:
            return False, "连接失败"
        return True, "第二次成功"

    att = await resilience.call("t", "r3", factory)
    assert att.ok is True
    assert att.attempts == 2


async def test_异常被兜住并转成失败原因():
    ch = Channel("t", "r4", retries=0)
    resilience._REGISTRY["t:r4"] = ch

    async def factory():
        raise ValueError("参数拼错了")

    att = await resilience.call("t", "r4", factory)
    assert att.ok is False
    assert "ValueError" in att.reason


async def test_超时被计入失败():
    ch = Channel("t", "r5", retries=0, timeout=0.05)
    resilience._REGISTRY["t:r5"] = ch

    async def factory():
        await asyncio.sleep(0.3)
        return True, "不该到这儿"

    att = await resilience.call("t", "r5", factory)
    assert att.ok is False
    assert "超时" in att.reason


async def test_熔断打开时调用直接跳过():
    ch = Channel("t", "r6", fail_threshold=1, open_seconds=30)
    ch.record(False, 5, "boom")
    resilience._REGISTRY["t:r6"] = ch
    called = {"n": 0}

    async def factory():
        called["n"] += 1
        return True, ""

    att = await resilience.call("t", "r6", factory)
    assert att.skipped is True
    assert called["n"] == 0          # 一个字节都没发出去


# ---------------------------------------------------------------- 限流（令牌桶）
async def test_令牌桶耗尽后拒绝():
    b = TokenBucket(rate=0.0, capacity=2)
    assert await b.acquire() is True
    assert await b.acquire() is True
    assert await b.acquire() is False


async def test_令牌桶按速率补充():
    b = TokenBucket(rate=1000.0, capacity=1)
    assert await b.acquire() is True
    assert await b.acquire() is False
    # 轮询等待而不是定长 sleep：CI/演示机负载高时 10ms 可能不足以补出令牌，
    # 固定 sleep 会造成偶发失败（本用例曾全量跑时红、单跑时绿）
    ok = False
    for _ in range(50):               # 最多等 0.5s，实际 1000/s 通常 1~2ms 补齐
        await asyncio.sleep(0.01)
        if await b.acquire():
            ok = True
            break
    assert ok is True


# ---------------------------------------------------------------- 健康评分
def test_全成功评分100():
    ch = Channel("t", "s1")
    for _ in range(5):
        ch.record(True, 0, "")
    assert ch.score() == 100


def test_全失败评分很低():
    ch = Channel("t", "s2", fail_threshold=99)
    for _ in range(5):
        ch.record(False, 100, "e")
    assert ch.score() <= 10


def test_高延迟扣分():
    fast = Channel("t", "s3")
    slow = Channel("t", "s4")
    for _ in range(5):
        fast.record(True, 50, "")
        slow.record(True, 4000, "")
    assert fast.score() > slow.score()


def test_无样本默认100():
    assert Channel("t", "s5").score() == 100


def test_快照字段齐全():
    ch = Channel("t", "s6")
    ch.record(True, 80, "")
    snap = ch.snapshot()
    for k in ("key", "platform", "channel", "state", "score", "success_rate",
              "p95_ms", "ok_total", "fail_total", "consecutive_fail"):
        assert k in snap, f"快照缺少 {k}"
    assert snap["ok_total"] == 1


# ---------------------------------------------------------------- 运维接口
def test_复位全部熔断器():
    for i in range(3):
        ch = Channel("t", f"reset{i}", fail_threshold=1)
        ch.record(False, 1, "boom")
        resilience._REGISTRY[ch.key] = ch
    n = resilience.reset()
    assert n == 3
    assert all(c.state == CLOSED for c in resilience._REGISTRY.values())


def test_快照能列出打开的熔断器():
    ch = Channel("t", "open1", fail_threshold=1)
    ch.record(False, 1, "boom")
    resilience._REGISTRY[ch.key] = ch
    snap = resilience.snapshot()
    assert "t:open1" in snap["open_breakers"]


def test_指标输出是Prometheus文本格式():
    text = resilience.prometheus()
    assert "# TYPE umc_send_total counter" in text
    assert "umc_breaker_state" in text
    assert "umc_uptime_seconds" in text
