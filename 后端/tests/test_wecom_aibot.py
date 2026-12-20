"""test_wecom_aibot.py — 企业微信智能机器人（wecom）单聊 / 群聊全链路

覆盖 2026-12-16 修复：
- 智能机器人回调里的 chattype(single/group) 必须转成统一口径 p2p/group 落库
- 单聊必须保存对端 userid 到 peer_id（消息接口 toId 才有值，回复才能走 chat_type=1）
- 单聊回复走 aibot.send_to_user(userid)，群聊回复走 aibot.send_to_chat(chatid)
- /api/apps/wecom/runtime 能查到 aibot 长连接实时状态，排障不用猜
"""
from __future__ import annotations

import asyncio

from app import db, send_router
from app.connectors import SendResult


def _payload(**kw):
    base = {
        "platform": "wechat",
        "source": "wecom_aibot",
        "sender": "zhangsan",
        "text": "你好",
        "msg_id": "aibot-test-msg-1",
        "chat": "",
        "conv_id": "aibot:u:zhangsan",
        "to_id": "zhangsan",
        "chat_type": "single",
    }
    base.update(kw)
    return base


async def test_企业微信单聊入站保存p2p与userid():
    import app.main as m
    m._main_loop = asyncio.get_running_loop()
    await asyncio.to_thread(m._on_aibot_message, _payload(msg_id="aibot-single-1"))

    rows = db.query("SELECT * FROM messages WHERE platform='wecom' AND msg_key='aibot-single-1'")
    assert rows, "单聊入站消息必须落到 platform=wecom"
    row = rows[0]
    assert row["chat_type"] == "p2p"
    assert row["peer_id"] == "zhangsan"
    assert row["chat"] == "企业微信单聊"
    assert db.msg_to_dict(row)["toId"] == "zhangsan"
    assert db.msg_to_dict(row)["chatType"] == "p2p"

    # 主动发过消息的成员自动沉淀为 wecom 联系人（ext_id = userid）
    c = db.query("SELECT * FROM contacts WHERE platform='wecom' AND ext_id='zhangsan'")
    assert c


async def test_企业微信群聊入站保存group且不写对端ID():
    import app.main as m
    m._main_loop = asyncio.get_running_loop()
    await asyncio.to_thread(m._on_aibot_message, _payload(
        msg_id="aibot-group-1", text="群里好",
        conv_id="aibot:g:wrGROUP001", chat="企业微信群 wrGROUP001",
        chat_type="group",
    ))

    rows = db.query("SELECT * FROM messages WHERE platform='wecom' AND msg_key='aibot-group-1'")
    assert rows
    row = rows[0]
    assert row["chat_type"] == "group"
    assert (row["peer_id"] or "") == ""
    assert db.msg_to_dict(row)["toId"] == ""
    assert row["chat"] == "企业微信群 wrGROUP001"


async def test_企业微信单聊回复走aibot个人发送(monkeypatch):
    from app import wecom_aibot_connector as aibot
    calls = []

    def fake_user(uid, text):
        calls.append(("u", uid, text))
        return SendResult(True, "ok")

    def fake_chat(cid, text):
        calls.append(("g", cid, text))
        return SendResult(True, "ok")

    monkeypatch.setattr(aibot, "send_to_user", fake_user)
    monkeypatch.setattr(aibot, "send_to_chat", fake_chat)
    monkeypatch.setattr(send_router, "_channel_ready", lambda *a, **k: True)

    res = await send_router.route_reply({
        "platform": "wecom", "id": "m-wecom-p2p", "sender": "zhangsan",
        "chat": "企业微信单聊", "convId": "aibot:u:zhangsan",
        "to_id": "zhangsan", "chatType": "p2p",
    }, "收到")
    assert res.ok
    # 单聊必须走个人发送接口，且内容不加群聊 @ 前缀
    assert calls == [("u", "zhangsan", "收到")]

    res2 = await send_router.route_reply({
        "platform": "wecom", "id": "m-wecom-group", "sender": "zhangsan",
        "chat": "企业微信群 wrGROUP001", "convId": "aibot:g:wrGROUP001",
        "chatType": "group",
    }, "群里收到")
    assert res2.ok
    assert calls[1][0] == "g"
    assert calls[1][1] == "wrGROUP001"
    assert "群里收到" in calls[1][2]


async def test_企业微信群回复真At发送人userid(monkeypatch):
    """企微 markdown 支持 <@userid> 真 @ 群成员；sender 在回调里就是 userid。"""
    from app import wecom_aibot_connector as aibot
    calls = []

    def fake_user(uid, text):
        calls.append(("u", uid, text))
        return SendResult(True, "ok")

    def fake_chat(cid, text):
        calls.append(("g", cid, text))
        return SendResult(True, "ok")

    monkeypatch.setattr(aibot, "send_to_user", fake_user)
    monkeypatch.setattr(aibot, "send_to_chat", fake_chat)
    monkeypatch.setattr(send_router, "_channel_ready", lambda *a, **k: True)

    res = await send_router.route_reply({
        "platform": "wecom", "id": "m-wecom-group-at", "sender": "bhi",
        "chat": "企业微信群 wrGROUP001", "convId": "aibot:g:wrGROUP001",
        "chatType": "group",
    }, "收到")
    assert res.ok
    assert calls[0][0] == "g" and calls[0][1] == "wrGROUP001"
    assert "<@bhi>" in calls[0][2] and "收到" in calls[0][2]

    # 单聊绝不能带 <@userid>（会破坏单聊纯文本，且不该出现 @ 语法）
    await send_router.route_reply({
        "platform": "wecom", "id": "m-wecom-p2p-at", "sender": "bhi",
        "chat": "企业微信单聊", "convId": "aibot:u:bhi",
        "to_id": "bhi", "chatType": "p2p",
    }, "私聊收到")
    assert calls[1][0] == "u" and "<@" not in calls[1][2]


async def test_企业微信运行时诊断接口(client):
    r = await client.get("/api/apps/wecom/runtime")
    assert r.status_code == 200
    j = r.json()
    assert j["ok"] is True and j["key"] == "wecom"
    assert "aibot" in j
    assert "configured" in j["aibot"]
    assert "in_count" in j["aibot"] and "out_count" in j["aibot"]
