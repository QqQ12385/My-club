"""test_wecom_file_send.py — 企业微信智能机器人「网页发图片/文件」

回归 2026-12-16 问题：在企业微信群会话里从网页发文件/图片，被
/api/messages/{mid}/send-file 的 else 兜底当成个人微信 RPA 发送，报
「个人微信 RPA 发送已禁用（WECHAT_RPA_SEND_ENABLED=0）」。

修复：
- send-file 增加 platform=wecom 分支：上传临时素材(init→chunk→finish)后
  用 aibot_send_msg(image/file) 发到群 chatid 或单聊 userid；
- 未知平台失败关闭，绝不兜底给个人微信 RPA。
"""
from __future__ import annotations

import base64

from app import db
from app import wecom_aibot_connector as aibot
from app.normalize import normalize_incoming


def _seed(chat_type="group", conv_id="aibot:g:wrGROUP001", peer=""):
    res = normalize_incoming({
        "platform": "wecom", "sender": "bhi",
        "chat": "企业微信群 wrGROUP001" if chat_type == "group" else "企业微信单聊",
        "content": "@智能信息 1", "msg_key": f"wecom-file-{chat_type}-{peer}",
        "conv_id": conv_id, "chat_type": chat_type, "peer_id": peer,
    })
    return res["id"]


async def test_企业微信群发图片走aibot媒体发送(client, monkeypatch):
    calls = []

    def fake_media(chatid, chat_type, media_type, filename, content):
        calls.append((chatid, chat_type, media_type, filename, len(content)))
        return aibot.SendResult(True, "ok")

    monkeypatch.setattr(aibot, "send_media_to_chat", fake_media)
    mid = _seed()
    r = await client.post(
        f"/api/messages/{mid}/send-file",
        files={"file": ("照片.png", b"\x89PNG fake", "image/png")},
    )
    body = r.json()
    assert body["ok"] is True and body["channel"] == "wecom_aibot"
    assert calls == [("wrGROUP001", 2, "image", "照片.png", 9)]


async def test_企业微信单聊发文件走aibot单聊(client, monkeypatch):
    calls = []

    def fake_media(chatid, chat_type, media_type, filename, content):
        calls.append((chatid, chat_type, media_type, filename))
        return aibot.SendResult(True, "ok")

    monkeypatch.setattr(aibot, "send_media_to_chat", fake_media)
    mid = _seed("p2p", conv_id="aibot:u:bhi", peer="bhi")
    r = await client.post(
        f"/api/messages/{mid}/send-file",
        files={"file": ("报告.pdf", b"%PDF", "application/pdf")},
    )
    assert r.json()["ok"] is True
    assert calls == [("bhi", 1, "file", "报告.pdf")]


async def test_企业微信发文件失败绝不落到个人微信RPA(client, monkeypatch):
    rpa_called = []

    async def fake_rpa(*a, **k):
        rpa_called.append(a)
        raise AssertionError("wecom 会话不允许走个人微信 RPA")

    def fake_media(*a, **k):
        return aibot.SendResult(False, "企业微信智能机器人发送媒体失败：errcode=40007")

    monkeypatch.setattr(aibot, "send_media_to_chat", fake_media)
    from app.connectors import wechat_rpa
    monkeypatch.setattr(wechat_rpa, "send", fake_rpa)

    mid = _seed()
    r = await client.post(
        f"/api/messages/{mid}/send-file",
        files={"file": ("方案.pdf", b"%PDF", "application/pdf")},
    )
    body = r.json()
    assert body["ok"] is False and body["channel"] == "wecom_aibot"
    assert "40007" in body["reason"]
    assert rpa_called == []


def test_上传临时素材三步分片(monkeypatch):
    reqs = []

    def fake_request(cmd, body, timeout=20.0):
        reqs.append((cmd, body))
        if cmd == "aibot_upload_media_init":
            return {"errcode": 0, "body": {"upload_id": "UP1"}}
        if cmd == "aibot_upload_media_finish":
            return {"errcode": 0, "body": {"media_id": "MEDIA1", "type": "file"}}
        return {"errcode": 0, "errmsg": "ok"}

    monkeypatch.setattr(aibot, "_request_sync", fake_request)
    payload = b"x" * (aibot._MEDIA_CHUNK + 10)
    media_id = aibot.upload_media("大文件.pdf", payload, "file")

    assert media_id == "MEDIA1"
    assert [c for c, _ in reqs] == [
        "aibot_upload_media_init", "aibot_upload_media_chunk",
        "aibot_upload_media_chunk", "aibot_upload_media_finish"]
    init = reqs[0][1]
    assert init["total_chunks"] == 2 and init["total_size"] == len(payload)
    assert init["type"] == "file" and init["filename"] == "大文件.pdf"
    chunks = [reqs[1][1], reqs[2][1]]
    assert chunks[0]["chunk_index"] == 0 and chunks[1]["chunk_index"] == 1
    merged = base64.b64decode(chunks[0]["base64_data"]) + base64.b64decode(chunks[1]["base64_data"])
    assert merged == payload


async def test_企业微信发文件成功后消息状态转为已回复(client, monkeypatch):
    monkeypatch.setattr(aibot, "send_media_to_chat",
                        lambda *a, **k: aibot.SendResult(True, "ok"))
    mid = _seed("p2p", conv_id="aibot:u:bhi", peer="bhi")
    r = await client.post(
        f"/api/messages/{mid}/send-file",
        files={"file": ("a.png", b"png", "image/png")},
    )
    assert r.json()["ok"] is True
    row = db.query("SELECT status FROM messages WHERE id=?", (mid,))[0]
    assert row["status"] == "replied"
