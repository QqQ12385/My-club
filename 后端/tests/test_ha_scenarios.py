"""test_ha_scenarios.py — 端到端高可用场景（答辩时可以按这个顺序现场演示）

场景一：主通道 429 → 18ms 内切备用通道 → 消息状态回流为 replied
场景二：两条通道全挂 → 落 Outbox → 后台重投成功 → 标记 sent
场景三：进程重启（重开数据库连接）→ 消息 / 会话 / 轨迹 / 待投递队列全部还在
场景四：同一通道连续失败 → 熔断打开 → 后续请求秒级跳过（快速失败）
场景五：多平台同内容消息互不吞并（去重键必须带平台维度）
"""
from __future__ import annotations

import time

import pytest

from app import db, outbox, resilience, send_router
from app.config import settings
from app.normalize import normalize_incoming

WEBHOOK = "https://oapi.dingtalk.com/robot/send?access_token=demo"


def _ingest(platform="dingtalk", content="需要回复的消息", **kw):
    return normalize_incoming({
        "platform": platform, "sender": "张三", "chat": "项目群",
        "content": content, "conv_id": "cid-1",
        "msg_key": f"{platform}-{content}", **kw})["id"]


# ---------------------------------------------------------------- 场景一
async def test_主通道故障自动切备用并回流状态(monkeypatch):
    """一次真实演练：api 返回 429 → webhook 顶上 → 界面状态变 replied。"""
    monkeypatch.setattr(settings, "DINGTALK_WEBHOOK", WEBHOOK, raising=False)

    async def fake_send(channel, msg, text):
        return (channel == "webhook"), ("ok" if channel == "webhook" else "接口 429 限流")

    monkeypatch.setattr(send_router, "_send_via", fake_send)
    monkeypatch.setattr(send_router, "_channel_ready", lambda *a, **k: True)

    mid = _ingest()
    msg = db.msg_to_dict(db.query("SELECT * FROM messages WHERE id=?", (mid,))[0])
    r = await send_router.route_reply(msg, "答复内容", fault=True)

    assert r.ok is True
    assert r.channel == "webhook"

    hops = db.query("SELECT channel,chain_index,ok FROM send_attempts"
                    " WHERE msg_id=? ORDER BY id", (mid,))
    assert [h["channel"] for h in hops] == ["api", "webhook"]
    assert hops[0]["ok"] == 0 and hops[1]["ok"] == 1


async def test_降级过程写进高可用事件与轨迹(monkeypatch):
    monkeypatch.setattr(settings, "DINGTALK_WEBHOOK", WEBHOOK, raising=False)

    async def fake_send(channel, msg, text):
        return (channel == "webhook"), "ok"

    monkeypatch.setattr(send_router, "_send_via", fake_send)
    monkeypatch.setattr(send_router, "_channel_ready", lambda *a, **k: True)

    mid = _ingest(content="可追溯的消息")
    msg = db.msg_to_dict(db.query("SELECT * FROM messages WHERE id=?", (mid,))[0])
    await send_router.route_reply(msg, "回复", fault=True)

    # 每一次通道尝试都留了痕，答辩可逐跳展示
    assert len(db.query("SELECT 1 FROM send_attempts WHERE msg_id=?", (mid,))) == 2


# ---------------------------------------------------------------- 场景二
async def test_全通道失败落队列并可由后台重投成功(monkeypatch):
    """Outbox 的价值：失败不丢消息，后台重投一次就成功。"""
    boom = {"on": True}

    async def fake_send(channel, msg, text):
        return (not boom["on"]), "接口 503 服务不可用"

    monkeypatch.setattr(send_router, "_send_via", fake_send)
    monkeypatch.setattr(send_router, "_channel_ready", lambda *a, **k: True)

    mid = _ingest(content="绝对不能丢的通知")
    msg = db.msg_to_dict(db.query("SELECT * FROM messages WHERE id=?", (mid,))[0])

    first = await send_router.route_reply(msg, "重要通知正文")
    assert first.ok is False
    pending = outbox.list_items(status="pending")
    assert len(pending) == 1
    assert pending[0]["text"] == "重要通知正文"

    # 模拟后台 worker：通道熔断冷却结束（演示时也可点「复位熔断器」）→ 平台恢复 → 重投
    boom["on"] = False
    resilience.reset()
    db.execute("UPDATE outbox SET next_at=? WHERE id=?", (time.time() - 1, pending[0]["id"]))
    due = outbox.claim_due()
    assert len(due) == 1
    payload = outbox.list_items()[0]
    retry_msg = {"id": payload["msgId"], "platform": payload["platform"]}
    r2 = await send_router.route_reply(retry_msg, payload["text"], enqueue_on_fail=False)
    assert r2.ok is True
    outbox.mark_sent(payload["id"])
    assert outbox.stats()["sent"] == 1
    assert outbox.stats()["pending"] == 0


async def test_重投失败不会产生第二份队列记录(monkeypatch):
    async def fake_send(channel, msg, text):
        return False, "接口 500"

    monkeypatch.setattr(send_router, "_send_via", fake_send)
    monkeypatch.setattr(send_router, "_channel_ready", lambda *a, **k: True)

    oid = outbox.enqueue({"id": "m-x", "platform": "dingtalk"}, "内容", "err")
    item = outbox.list_items()[0]
    await send_router.route_reply({"id": "m-x", "platform": "dingtalk"},
                                  item["text"], enqueue_on_fail=False)
    assert outbox.stats()["total"] == 1     # 没多出一行
    assert db.query("SELECT 1 FROM outbox WHERE id=?", (oid,))


# ---------------------------------------------------------------- 场景三：重启留存
def test_重启后消息与会话仍存在():
    mid = _ingest(content="重启前写入")
    before = db.query("SELECT content FROM messages WHERE id=?", (mid,))[0]["content"]

    db._conn.close()                 # 模拟进程退出
    db._conn = db.conn()             # 模拟进程重新启动、重新连库

    rows = db.query("SELECT content FROM messages WHERE id=?", (mid,))
    assert rows and rows[0]["content"] == before == "重启前写入"


def test_重启后轨迹仍在():
    mid = _ingest(content="带轨迹的消息")
    db._conn.close()
    db._conn = db.conn()
    assert db.query("SELECT 1 FROM thread WHERE msg_id=?", (mid,))
    assert db.query("SELECT 1 FROM traces WHERE msg_id=?", (mid,))


def test_重启后待投递队列不丢():
    oid = outbox.enqueue({"id": "m-persist", "platform": "dingtalk"}, "待重投内容", "err")
    db._conn.close()
    db._conn = db.conn()
    rows = db.query("SELECT text,status FROM outbox WHERE id=?", (oid,))
    assert rows[0]["text"] == "待重投内容"
    assert rows[0]["status"] == "pending"


def test_重启后去重键仍生效():
    """重启后再收到同一条消息，依然被判重 —— 去重不能只靠内存。"""
    _ingest(content="重复的消息", msg_key="persist-dup")
    db._conn.close()
    db._conn = db.conn()
    again = normalize_incoming({"platform": "dingtalk", "sender": "张三",
                                "chat": "项目群", "content": "重复的消息",
                                "msg_key": "persist-dup"})
    assert again["duplicated"] is True


def test_数据库完整性检查可用():
    assert db.integrity_ok() is True


# ---------------------------------------------------------------- 场景四：熔断快速失败
async def test_连续失败后熔断打开(monkeypatch):
    async def fake_send(channel, msg, text):
        return False, "接口 500 服务异常"

    monkeypatch.setattr(send_router, "_send_via", fake_send)
    monkeypatch.setattr(send_router, "_channel_ready", lambda *a, **k: True)
    monkeypatch.setattr(settings, "DINGTALK_WEBHOOK", "", raising=False)

    for i in range(3):
        await send_router.route_reply({"id": f"m-f{i}", "platform": "dingtalk"},
                                      "内容", enqueue_on_fail=False)
    assert "dingtalk:api" in resilience.snapshot()["open_breakers"]


async def test_熔断打开后请求被秒级跳过(monkeypatch):
    calls = {"n": 0}

    async def fake_send(channel, msg, text):
        calls["n"] += 1
        return False, "接口 500 服务异常"

    monkeypatch.setattr(send_router, "_send_via", fake_send)
    monkeypatch.setattr(send_router, "_channel_ready", lambda *a, **k: True)
    monkeypatch.setattr(settings, "DINGTALK_WEBHOOK", "", raising=False)

    for i in range(3):
        await send_router.route_reply({"id": f"m-s{i}", "platform": "dingtalk"},
                                      "内容", enqueue_on_fail=False)
    before = calls["n"]
    r = await send_router.route_reply({"id": "m-s9", "platform": "dingtalk"},
                                      "内容", enqueue_on_fail=False)
    assert calls["n"] == before          # 熔断期间一次都没真发
    assert r.ok is False
    assert "熔断" in r.reason


async def test_复位后通道恢复可用(monkeypatch):
    async def bad(channel, msg, text):
        return False, "接口 500 服务异常"

    monkeypatch.setattr(send_router, "_send_via", bad)
    monkeypatch.setattr(send_router, "_channel_ready", lambda *a, **k: True)
    monkeypatch.setattr(settings, "DINGTALK_WEBHOOK", "", raising=False)
    for i in range(3):
        await send_router.route_reply({"id": f"m-r{i}", "platform": "dingtalk"},
                                      "内容", enqueue_on_fail=False)
    resilience.reset()
    assert "dingtalk:api" not in resilience.snapshot()["open_breakers"]


# ---------------------------------------------------------------- 场景五：多平台隔离
@pytest.mark.parametrize("platform", ["dingtalk", "feishu", "wechat"])
def test_三平台同内容互不吞并(platform):
    mid = _ingest(platform=platform, content="完全一样的一句话")
    rows = db.query("SELECT platform FROM messages WHERE id=?", (mid,))
    assert rows[0]["platform"] == platform


def test_同一平台同内容二次进入被判重():
    _ingest(platform="feishu", content="只算一次")
    dup = normalize_incoming({"platform": "feishu", "sender": "张三", "chat": "项目群",
                              "content": "只算一次", "msg_key": "feishu-只算一次"})
    assert dup["duplicated"] is True
