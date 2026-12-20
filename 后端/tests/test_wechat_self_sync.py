"""个人微信「自己发出的消息」同步到网页右侧气泡。

背景 2026-12-16：用户在微信群里发消息，网页收不到；旧版 _on_wx_message 直接丢弃
attr == 'self' 的消息。现在带 is_self 标记传给后端，_ingest 追加到该会话 me 气泡。
"""
from __future__ import annotations

import time

from app import db, main


async def test_自己在微信发消息同步到已有会话(client):
    # 先有一条对方入站消息
    r1 = await main._ingest({
        "platform": "wechat", "sender": "英子", "chat": "脱单进度0-",
        "content": "你干嘛！", "chat_type": "group", "conv_id": "43961625424@chatroom",
    })
    mid = r1["id"]
    # 然后在微信里自己发了一条：新建载体消息，会话列表预览/时间/排序才能同步更新
    r2 = await main._ingest({
        "platform": "wechat", "sender": "我", "chat": "脱单进度0-",
        "content": "1", "chat_type": "group", "conv_id": "43961625424@chatroom",
        "is_self": True,
    })
    assert r2["ok"] is True and r2["id"] != mid
    row = db.query("SELECT * FROM messages WHERE id=?", (r2["id"],))[0]
    assert row["sender"] == "我" and row["content"] == "1" and row["unread"] == 0
    assert row["chat"] == "脱单进度0-"
    old = db.query("SELECT from_side, text FROM thread WHERE msg_id=? ORDER BY id", (mid,))
    assert [(x["from_side"], x["text"]) for x in old] == [("them", "你干嘛！")]
    new = db.query("SELECT from_side, text FROM thread WHERE msg_id=? ORDER BY id", (r2["id"],))
    assert [(x["from_side"], x["text"]) for x in new] == [("me", "1")]
    # 同一条回放不重复插入
    r3 = await main._ingest({
        "platform": "wechat", "sender": "我", "chat": "脱单进度0-",
        "content": "1", "chat_type": "group", "is_self": True,
    })
    assert r3.get("duplicated") is True and r3["id"] == r2["id"]
    assert db.query("SELECT COUNT(*) AS n FROM messages WHERE chat='脱单进度0-'")[0]["n"] == 2
    assert db.query("SELECT COUNT(*) AS n FROM thread WHERE msg_id=?", (r2["id"],))[0]["n"] == 1


async def test_自己单聊发消息也新建载体且会话名取对方(client):
    r1 = await main._ingest({
        "platform": "wechat", "sender": "连静雯", "chat": "连静雯",
        "content": "在吗", "chat_type": "p2p", "is_self": False,
    })
    r2 = await main._ingest({
        "platform": "wechat", "sender": "我", "chat": "连静雯",
        "content": "1", "chat_type": "p2p", "is_self": True,
    })
    assert r2["id"] != r1["id"]
    row = db.query("SELECT * FROM messages WHERE id=?", (r2["id"],))[0]
    assert row["sender"] == "我" and row["chat"] == "连静雯" and row["chat_type"] == "p2p"


async def test_自己在微信发消息且会话尚无入站消息(client):
    r = await main._ingest({
        "platform": "wechat", "sender": "我", "chat": "新群聊",
        "content": "先说话", "chat_type": "group", "conv_id": "123@chatroom",
        "is_self": True,
    })
    assert r["ok"] is True and r["id"]
    m = db.query("SELECT * FROM messages WHERE id=?", (r["id"],))[0]
    assert m["sender"] == "我" and m["unread"] == 0
    t = db.query("SELECT from_side, text FROM thread WHERE msg_id=?", (r["id"],))
    assert [(x["from_side"], x["text"]) for x in t] == [("me", "先说话")]


async def test_隔一段时间再发相同表情不被当重复吞掉(client):
    """真实问题：用户连发两次 [大哭]（13:22 与 13:24），旧逻辑只看
    「和 thread 最后一条相同」就丢，导致 13:24、13:28 的表情网页收不到。"""
    base = {
        "platform": "wechat", "sender": "我", "chat": "1120",
        "content": "[大哭]", "chat_type": "group", "conv_id": "45175460202@chatroom",
        "is_self": True,
    }
    r1 = await main._ingest({**base, "msg_time": time.time()})
    mid = r1["id"]
    # 模拟隔了 2 分钟（超过 5 秒重复回调窗口）在微信里又发同一个表情
    main._SELF_SYNC_RECENT[("1120", "[大哭]")] = time.time() - 120
    r2 = await main._ingest({**base, "msg_time": time.time()})
    assert r2["ok"] is True and r2.get("duplicated") is not True
    assert r2["id"] != mid  # 新建第二条载体，会话预览更新为最新表情
    rows1 = db.query("SELECT from_side, text FROM thread WHERE msg_id=? ORDER BY id", (mid,))
    rows2 = db.query("SELECT from_side, text FROM thread WHERE msg_id=? ORDER BY id", (r2["id"],))
    assert [(x["from_side"], x["text"]) for x in rows1] == [("me", "[大哭]")]
    assert [(x["from_side"], x["text"]) for x in rows2] == [("me", "[大哭]")]


async def test_监听回放的历史自己消息仍然去重(client):
    base = {
        "platform": "wechat", "sender": "我", "chat": "1120",
        "content": "[大哭]", "chat_type": "group", "is_self": True,
    }
    r1 = await main._ingest({**base, "msg_time": time.time() - 3600})
    r2 = await main._ingest({**base, "msg_time": time.time() - 3600})
    assert r1.get("duplicated") is not True
    assert r2.get("duplicated") is True
    rows = db.query("SELECT from_side, text FROM thread WHERE msg_id=?", (r1["id"],))
    assert len(rows) == 1
