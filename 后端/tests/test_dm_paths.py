"""test_dm_paths.py — 钉钉 / 飞书个人单聊：入站类型、对端 ID、联系人主动发起

覆盖 2026-12-16 修复：
- 飞书 chat_id 都是 oc_、钉钉单聊 conv_id 也是 cid：不能靠 ID 猜类型，必须透传 chat_type
- 单聊对端 ID（钉钉 staffId / 飞书 open_id）只在 p2p 保存，群消息绝不保存
- 联系人主动发起成功后落的记录也带 chat_type=p2p + peer_id，回复和会话聚合才对得上
"""
from __future__ import annotations

from app import db
from app.normalize import normalize_incoming


def test_钉钉单聊入站透传类型与对端staffId():
    res = normalize_incoming({
        "platform": "dingtalk", "sender": "123", "chat": "单聊",
        "content": "你好", "msg_key": "dt-p2p-1",
        "conv_id": "cid_single_chat", "chat_type": "p2p",
        "peer_id": "staff-123",
    })
    row = db.query("SELECT * FROM messages WHERE id=?", (res["id"],))[0]
    assert row["chat_type"] == "p2p"
    assert row["peer_id"] == "staff-123"
    d = db.msg_to_dict(row)
    assert d["toId"] == "staff-123"
    assert d["chatType"] == "p2p"


def test_飞书单聊入站透传类型与open_id():
    res = normalize_incoming({
        "platform": "feishu", "sender": "来来来", "chat": "飞书单聊",
        "content": "在吗", "msg_key": "fs-p2p-1",
        "conv_id": "oc_p2p_chat", "chat_type": "p2p",
        "peer_id": "ou_b2172b045216447e66909b783d4d6e70",
    })
    row = db.query("SELECT * FROM messages WHERE id=?", (res["id"],))[0]
    assert row["chat_type"] == "p2p"
    assert db.msg_to_dict(row)["toId"] == "ou_b2172b045216447e66909b783d4d6e70"


def test_群消息不保存对端ID防止群回复变私聊():
    res = normalize_incoming({
        "platform": "feishu", "sender": "来来来", "chat": "飞书群聊",
        "content": "群消息", "msg_key": "fs-group-1",
        "conv_id": "oc_group_chat", "chat_type": "group",
        "peer_id": "ou_should_not_store",
    })
    row = db.query("SELECT * FROM messages WHERE id=?", (res["id"],))[0]
    assert row["chat_type"] == "group"
    assert (row["peer_id"] or "") == ""
    assert db.msg_to_dict(row)["toId"] == ""


async def test_联系人发起飞书单聊落库带p2p与对端ID(client, no_send):
    r = await client.post("/api/contacts/send", json={
        "platform": "feishu", "sender": "来来来", "chat": "来来来",
        "conv_id": "", "to_id": "ou_b2172b045216447e66909b783d4d6e70",
        "text": "你好，来自统一消息中心",
    })
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True
    assert no_send[0][1]["to_id"] == "ou_b2172b045216447e66909b783d4d6e70"
    rows = db.query("SELECT * FROM messages WHERE platform='feishu' AND sender='来来来'")
    assert rows and rows[0]["chat_type"] == "p2p"
    assert rows[0]["peer_id"] == "ou_b2172b045216447e66909b783d4d6e70"
    # 列表接口给前端的 toId 必须在 p2p 时带上，前端/回复才知道发给谁
    listed = (await client.get("/api/messages?platform=feishu")).json()["messages"]
    assert listed[0]["toId"] == "ou_b2172b045216447e66909b783d4d6e70"


async def test_联系人发起钉钉单聊走个人接口(client, no_send):
    r = await client.post("/api/contacts/send", json={
        "platform": "dingtalk", "sender": "123", "chat": "123",
        "conv_id": "", "to_id": "01426047334048690",
        "text": "钉钉单聊测试",
    })
    assert r.status_code == 200 and r.json()["ok"] is True
    assert no_send[0][1]["to_id"] == "01426047334048690"
    rows = db.query("SELECT * FROM messages WHERE platform='dingtalk' AND sender='123'")
    assert rows and rows[0]["chat_type"] == "p2p"
    assert rows[0]["peer_id"] == "01426047334048690"
