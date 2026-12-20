"""conftest.py — 自动化测试的公共夹具（全程离网）

三条硬约束，答辩时可当着评委说：

1. **物理断网**：在 import 阶段就把 ``socket.socket.connect`` 换成抛异常的版本，
   任何 TCP/HTTP/WebSocket 外连都会立刻失败。所以本套测试**不可能**给真实的
   钉钉群、飞书群、微信联系人发出任何一条消息 —— 这不是靠自觉，是运行时阻断。

2. **独立数据库**：通过 ``UMC_DB_PATH`` 指向临时库，绝不污染 ``unified_msg.db``
   里的演示数据。

3. **每个用例前清库**：保证用例之间互不影响，可重复执行。
"""
from __future__ import annotations

import os
import pathlib
import socket
import sys
import tempfile

# ---------------------------------------------------------------- ① 先定库路径
# 必须在 import app.db 之前设置，因为 db.py 在模块级就绑定了 DB_PATH
_TMP_DB = pathlib.Path(tempfile.gettempdir()) / "umc_pytest.db"
for _suffix in ("", "-wal", "-shm"):
    _p = pathlib.Path(str(_TMP_DB) + _suffix)
    if _p.exists():
        try:
            _p.unlink()
        except OSError:
            pass
os.environ["UMC_DB_PATH"] = str(_TMP_DB)
os.environ["UMC_TEST_MODE"] = "1"

_BACKEND = pathlib.Path(__file__).resolve().parents[1]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

# ---------------------------------------------------------------- ② 物理断网
_ORIG_CONNECT = socket.socket.connect
_ORIG_CONNECT_EX = socket.socket.connect_ex

# 本机回环放行：Windows 上 asyncio 事件循环用 socketpair 自唤醒，必须允许 127.0.0.1，
# 否则连测试自己的事件循环都起不来。所有真实平台都在远端，因此拦截仍然彻底。
_LOOPBACK = {"127.0.0.1", "::1", "localhost", "0.0.0.0", ""}


def _is_loopback(address) -> bool:
    if isinstance(address, tuple) and address:
        return str(address[0]) in _LOOPBACK
    return str(address) in _LOOPBACK


def _blocked_connect(self, address, *args, **kwargs):
    if self.family in (socket.AF_INET, socket.AF_INET6) and not _is_loopback(address):
        raise RuntimeError(
            f"[测试网络隔离] 已阻断外部连接 -> {address}；"
            "自动化测试不允许向真实平台发送消息。")
    return _ORIG_CONNECT(self, address, *args, **kwargs)


def _blocked_connect_ex(self, address, *args, **kwargs):
    if self.family in (socket.AF_INET, socket.AF_INET6) and not _is_loopback(address):
        raise RuntimeError(f"[测试网络隔离] 已阻断外部连接 -> {address}")
    return _ORIG_CONNECT_EX(self, address, *args, **kwargs)


socket.socket.connect = _blocked_connect          # type: ignore[assignment]
socket.socket.connect_ex = _blocked_connect_ex    # type: ignore[assignment]

# ---------------------------------------------------------------- ③ 建库后导入应用
import pytest   # noqa: E402
import httpx    # noqa: E402

from app import db                    # noqa: E402
from app import outbox                # noqa: E402
from app import resilience            # noqa: E402
from app import send_router           # noqa: E402
from app.config import settings       # noqa: E402

db.init_db()

from app.main import app              # noqa: E402

TABLES = (
    "messages", "thread", "traces", "apps", "contacts", "app_config",
    "files", "users", "send_attempts", "outbox", "ha_events", "ops_log",
    "profile", "settings", "auth_tokens", "oauth_states",
)


def pytest_sessionstart(session):  # noqa: ARG001
    print(f"\n[conftest] 测试库 = {db.DB_PATH}")
    print("[conftest] 网络隔离已启用（socket.connect 被阻断）")


@pytest.fixture(autouse=True)
def clean_state(monkeypatch):
    """每个用例前清库 + 清运行时状态（幂等窗口、熔断器、指标）。

    安全兜底：测试默认把「个人微信 RPA 发送总闸」关掉，并把真机发送函数打桩，
    避免任何用例意外驱动真实微信窗口给联系人发消息。需要验证发送逻辑的用例
    自行 monkeypatch 设置开关和发送函数。
    """
    from app.wechat_pc_rpa import wechat_pc
    from app.connectors import SendResult
    monkeypatch.setattr(settings, "WECHAT_RPA_SEND_ENABLED", "0", raising=False)

    async def _blocked_send(*a, **k):
        raise RuntimeError("[测试隔离] 禁止在自动化测试中调用真实微信 RPA 发送")

    monkeypatch.setattr(wechat_pc, "send", _blocked_send)
    monkeypatch.setattr(wechat_pc, "send_file", _blocked_send)

    for t in TABLES:
        db.execute(f"DELETE FROM {t}")
    send_router._RECENT.clear()
    send_router._INFLIGHT.clear()
    from app import main as _main
    _main._SELF_SYNC_RECENT.clear()
    _main.tokens.clear()
    resilience._REGISTRY.clear()
    with resilience._M_LOCK:
        resilience._COUNTERS.clear()
        resilience._HISTS.clear()
    yield


@pytest.fixture
def client():
    """ASGI 直连客户端：不跑 lifespan，因此不会启动任何连接器线程。"""
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://testserver")


@pytest.fixture
def no_send(monkeypatch):
    """把发送函数全部打桩为「成功」，同时记录调用，绝不触达真实平台。"""
    calls: list[tuple[str, dict, str]] = []

    async def fake_send(channel, msg, text):
        calls.append((channel, dict(msg), text))
        return True, f"{channel}-ok"

    monkeypatch.setattr(send_router, "_send_via", fake_send)
    monkeypatch.setattr(send_router, "_channel_ready", lambda *a, **k: True)
    return calls


@pytest.fixture
def fail_send(monkeypatch):
    """把发送函数全部打桩为「失败」，用于验证降级链与 Outbox。"""
    async def fake_send(channel, msg, text):
        return False, f"{channel} 返回 503 服务不可用"

    monkeypatch.setattr(send_router, "_send_via", fake_send)
    monkeypatch.setattr(send_router, "_channel_ready", lambda *a, **k: True)


@pytest.fixture
def seed_msg():
    """插入一条入站消息，返回它的 msg_id（用于接口级用例）。"""
    def _make(platform="dingtalk", sender="张三", chat="项目群",
              content="你好", conv_id="cid-test", owner="gary"):
        from app.normalize import normalize_incoming
        res = normalize_incoming({
            "platform": platform, "sender": sender, "chat": chat,
            "content": content, "conv_id": conv_id, "owner": owner,
            "msg_key": f"k-{platform}-{content}",
        })
        return res["id"]
    return _make


# 让测试可以直接用 outbox / settings 而不必重复 import
__all__ = ["outbox", "resilience", "send_router", "settings", "db"]
