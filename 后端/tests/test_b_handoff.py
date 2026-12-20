"""B 交接包的契约测试（P0-2 消息加入待办、P1-1 会话类型与群人数）。

对应交接文档：
  07_现在轮到A的事.md  P0-2 / P1-1
  06_给A的新需求_消息加待办.md
要点：
  - is_todo 与原有 type='todo' / 【待办】判定**并存**，老数据不能丢
  - chatType 只认平台真实信号，拿不准就给空串；memberCount 未知必须 None，不许编
"""
from __future__ import annotations

import pytest

from app.normalize import detect_chat_type, normalize_incoming


# ---------------- P0-2：单条加入待办 ----------------

async def test_加入待办再取消(client, seed_msg):
    mid = seed_msg(platform="dingtalk", content="测试环境已经部署好了，接口文档更新在群里了")
    r = await client.patch(f"/api/messages/{mid}/todo", json={"todo": True})
    assert r.status_code == 200
    assert r.json() == {"ok": True, "id": mid, "is_todo": True}

    # 落库：GET /api/messages 里能读到 is_todo
    msgs = (await client.get("/api/messages")).json()
    row = next(m for m in msgs["messages"] if m["id"] == mid)
    assert row["is_todo"] is True

    # 取消
    r2 = await client.patch(f"/api/messages/{mid}/todo", json={"todo": False})
    assert r2.json()["is_todo"] is False
    msgs2 = (await client.get("/api/messages")).json()
    row2 = next(m for m in msgs2["messages"] if m["id"] == mid)
    assert row2["is_todo"] is False


async def test_加入待办不改变原有类型判定(client, seed_msg):
    """老规则靠 type='todo' 或正文带【待办】，新字段不能把它们改掉。"""
    mid_todo = seed_msg(platform="feishu", content="【待办】本月报销单截止本周五")
    mid_plain = seed_msg(platform="feishu", content="普通消息", conv_id="oc_x")

    msgs = (await client.get("/api/messages")).json()["messages"]
    a = next(m for m in msgs if m["id"] == mid_todo)
    b = next(m for m in msgs if m["id"] == mid_plain)
    assert a["type"] == "todo", "带【待办】的老消息仍然是 todo 类型"
    assert b["is_todo"] is False, "普通消息默认不进待办"

    await client.patch(f"/api/messages/{mid_plain}/todo", json={"todo": True})
    msgs2 = (await client.get("/api/messages")).json()["messages"]
    b2 = next(m for m in msgs2 if m["id"] == mid_plain)
    assert b2["is_todo"] is True
    # 加入待办不改 type，前端用「或」判断，不需要后端把 type 改成 todo
    assert b2["type"] == "text"


async def test_对不存在的消息加入待办返回404(client):
    r = await client.patch("/api/messages/m-not-exist/todo", json={"todo": True})
    assert r.status_code == 404


# ---------------- P1-1：会话类型 ----------------

@pytest.mark.parametrize("platform,conv_id,expect", [
    ("dingtalk", "cidABC==", "group"),
    ("dingtalk", "", "p2p"),
    ("feishu", "oc_abc123", "group"),
    ("feishu", "ou_abc123", "p2p"),
    ("wecom", "aibot:g:wr123", "group"),
    ("wecom", "aibot:u:zhangsan", "p2p"),
    ("user", "user:gary", "p2p"),
    # 个人微信 RPA：平台没给类型，必须返回空串交给前端兜底
    ("wechat", "", ""),
])
def test_会话类型只认平台信号(platform, conv_id, expect):
    assert detect_chat_type(platform, conv_id) == expect


def test_显式hint优先于ID推断():
    assert detect_chat_type("wechat", "", "group") == "group"
    # 微信群消息清洗前正文带 @chatroom，由 _ingest 传 hint
    assert detect_chat_type("wechat", "", "p2p") == "p2p"


def test_群消息入库带chatType与memberCount(seed_msg):
    from app import db as _db
    mid = seed_msg(platform="dingtalk", conv_id="cidGROUP==")
    r = _db.query("SELECT chat_type, member_count FROM messages WHERE id=?", (mid,))[0]
    assert r["chat_type"] == "group"
    # 平台没给人数时必须是 NULL，界面据此不显示「（N 人）」
    assert r["member_count"] is None


async def test_接口返回chatType与memberCount(client, seed_msg):
    mid = seed_msg(platform="feishu", conv_id="oc_chat1")
    msgs = (await client.get("/api/messages")).json()["messages"]
    row = next(m for m in msgs if m["id"] == mid)
    assert row["chatType"] == "group"
    assert "memberCount" in row
    assert row["memberCount"] is None


def test_人数未知不瞎编():
    """平台没给 memberCount 时不能填 0 或 1 —— 前端会当成真人数显示出去。"""
    r = normalize_incoming({"platform": "dingtalk", "sender": "张三", "chat": "项目群",
                            "content": "hi", "conv_id": "cidX==", "msg_key": "k-nc"})
    assert r["message"]["memberCount"] is None
    # 给了非法值也不采信
    r2 = normalize_incoming({"platform": "dingtalk", "sender": "张三", "chat": "项目群",
                             "content": "hi2", "conv_id": "cidY==", "msg_key": "k-nc2",
                             "member_count": 0})
    assert r2["message"]["memberCount"] is None
    # 合法值才落
    r3 = normalize_incoming({"platform": "dingtalk", "sender": "张三", "chat": "项目群",
                             "content": "hi3", "conv_id": "cidZ==", "msg_key": "k-nc3",
                             "member_count": 12})
    assert r3["message"]["memberCount"] == 12
