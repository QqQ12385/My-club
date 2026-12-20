"""test_dingtalk_media.py — 钉钉图片 / 富文本图片入站。

覆盖 2026-12-16 修复点：
  · picture 消息的 downloadCode 在 image_content 里（不在 extensions.content），
    旧代码取不到会直接丢消息；
  · 群里 @机器人 后发图片/图文走 richText，richText 列表里既有文字也有 downloadCode；
  · 单聊/群聊的 chat_type、peer_id 正确；下载失败也要留一条可读记录。
全程把下载函数打桩，不会触达真实钉钉。
"""
from __future__ import annotations

import pytest

from app import db
from app import main
from dingtalk_stream import ChatbotMessage


@pytest.fixture
def offline(monkeypatch):
    async def fake_cls(_content):
        return {"type": "text"}

    monkeypatch.setattr(main, "classify", fake_cls)
    return monkeypatch


def _cleanup_uploads():
    rows = db.query("SELECT path FROM files")
    for r in rows:
        try:
            import os
            os.unlink(r["path"])
        except OSError:
            pass


async def test_钉钉单聊图片消息能入库并落附件(offline):
    """picture 消息：downloadCode 在 image_content；extensions 里没有 content。"""
    msg = ChatbotMessage.from_dict({
        "msgtype": "picture",
        "content": {"downloadCode": "dc-pic-1", "pictureDownloadCode": "pdc-1"},
        "conversationType": "1",
        "conversationId": "cid-single-1",
        "conversationTitle": "",
        "senderNick": "123",
        "senderStaffId": "staff-123",
        "msgId": "msg-pic-1",
    })
    assert msg.message_type == "picture"
    assert msg.image_content.download_code == "dc-pic-1"

    called = {}

    async def fake_dl(code):
        called["code"] = code
        return {"ok": True, "content": b"\x89PNG-fake-bytes", "reason": ""}

    offline.setattr("app.dingtalk_stream_connector.download_robot_file", fake_dl)
    await main._ingest_dingtalk_picture(msg)

    assert called["code"] == "dc-pic-1"
    rows = db.query("SELECT * FROM messages WHERE platform='dingtalk'")
    assert len(rows) == 1
    m = rows[0]
    assert "📎 [图片]" in m["content"]
    assert m["chat_type"] == "p2p"
    assert m["peer_id"] == "staff-123"
    assert m["conv_id"] == "cid-single-1"

    files = db.query("SELECT * FROM files WHERE msg_id=?", (m["id"],))
    assert len(files) == 1
    assert files[0]["filename"].startswith("图片-")
    assert files[0]["size"] == len(b"\x89PNG-fake-bytes")
    th = db.query("SELECT file_id FROM thread WHERE msg_id=?", (m["id"],))
    assert th and th[0]["file_id"] == files[0]["id"]
    _cleanup_uploads()


async def test_钉钉群富文本艾特机器人两张图分别入库(offline):
    """群里 @机器人 发图 → richText：文字段 + 多个 downloadCode 都要保留。"""
    msg = ChatbotMessage.from_dict({
        "msgtype": "richText",
        "content": {"richText": [
            {"text": "@统一消息助手 "},
            {"downloadCode": "dc-r1", "type": "picture"},
            {"downloadCode": "dc-r2", "type": "picture"},
        ]},
        "conversationType": "2",
        "conversationId": "cid-group-1",
        "conversationTitle": "星辰科技",
        "senderNick": "123",
        "senderStaffId": "staff-123",
        "msgId": "msg-rich-1",
    })
    assert msg.message_type == "richText"
    assert msg.rich_text_content.rich_text_list

    async def fake_dl(code):
        return {"ok": True, "content": f"img-{code}".encode(), "reason": ""}

    offline.setattr("app.dingtalk_stream_connector.download_robot_file", fake_dl)
    await main._ingest_dingtalk_richtext(msg)

    rows = db.query("SELECT * FROM messages WHERE platform='dingtalk' ORDER BY created_at")
    assert len(rows) == 3
    assert "@统一消息助手" in rows[0]["content"]
    pics = [r for r in rows if "📎 [图片]" in r["content"]]
    assert len(pics) == 2
    for r in rows:
        assert r["chat_type"] == "group"
        assert not (r["peer_id"] or ""), "群消息绝不能存单聊对端 ID"
        assert r["conv_id"] == "cid-group-1"
    assert "图片-" in pics[0]["content"] and pics[0]["content"] != pics[1]["content"]
    files = db.query("SELECT * FROM files")
    assert len(files) == 2
    assert {f["msg_id"] for f in files} == {p["id"] for p in pics}
    _cleanup_uploads()


async def test_钉钉图片下载失败也留可读记录(offline):
    msg = ChatbotMessage.from_dict({
        "msgtype": "picture",
        "content": {"downloadCode": "dc-bad"},
        "conversationType": "2",
        "conversationId": "cid-group-2",
        "conversationTitle": "星辰科技",
        "senderNick": "123",
        "msgId": "msg-pic-bad",
    })

    async def fake_dl(_code):
        return {"ok": False, "content": b"", "reason": "HTTP 403"}

    offline.setattr("app.dingtalk_stream_connector.download_robot_file", fake_dl)
    await main._ingest_dingtalk_picture(msg)

    rows = db.query("SELECT * FROM messages WHERE platform='dingtalk'")
    assert len(rows) == 1
    assert "📎 [图片]" in rows[0]["content"]
    assert "下载失败" in rows[0]["content"]
    assert rows[0]["chat_type"] == "group"
    assert not db.query("SELECT * FROM files")
