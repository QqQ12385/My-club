"""test_feishu_image_send.py — 飞书网页发图片/表情包

表情包在前端是 canvas 画的 PNG，走 /api/messages/{mid}/send-file。
以前飞书分支只会 upload_file + msg_type=file，对方收到的是 .png 文件卡片；
现在图片优先上传 im/v1/images 并以 msg_type=image 发送，失败再降级文件。
"""
from __future__ import annotations

from app import feishu_stream_connector as fs
from app.normalize import normalize_incoming


def _seed():
    res = normalize_incoming({
        "platform": "feishu", "sender": "来来来", "chat": "飞书单聊",
        "content": "hi", "msg_key": "feishu-img-seed",
        "conv_id": "oc_test_chat", "chat_type": "group",
    })
    return res["id"]


async def test_飞书图片优先走image消息(client, monkeypatch):
    calls = []

    async def fake_upload_image(filename, content):
        calls.append(("upload_image", filename))
        return {"ok": True, "imageKey": "img_v2_key"}

    async def fake_send_image(chat_id, image_key):
        calls.append(("send_image", chat_id, image_key))
        return {"ok": True}

    async def boom_file(*a, **k):
        raise AssertionError("图片上传成功时不应降级为文件消息")

    monkeypatch.setattr(fs, "upload_image", fake_upload_image)
    monkeypatch.setattr(fs, "send_image", fake_send_image)
    monkeypatch.setattr(fs, "upload_file", boom_file)

    mid = _seed()
    r = await client.post(
        f"/api/messages/{mid}/send-file",
        files={"file": ("sticker-b1.png", b"\x89PNG fake", "image/png")},
    )
    body = r.json()
    assert body["ok"] is True and body["channel"] == "api"
    assert calls == [("upload_image", "sticker-b1.png"), ("send_image", "oc_test_chat", "img_v2_key")]


async def test_飞书图片发送失败降级文件消息(client, monkeypatch):
    calls = []

    async def fake_upload_image(filename, content):
        return {"ok": True, "imageKey": "img_key"}

    async def fake_send_image(chat_id, image_key):
        return {"ok": False, "reason": "飞书图片发送失败: no permission"}

    async def fake_upload_file(filename, content):
        calls.append(("upload_file", filename))
        return {"ok": True, "fileKey": "file_key"}

    async def fake_send_file(chat_id, file_key):
        calls.append(("send_file", chat_id, file_key))
        return {"ok": True}

    monkeypatch.setattr(fs, "upload_image", fake_upload_image)
    monkeypatch.setattr(fs, "send_image", fake_send_image)
    monkeypatch.setattr(fs, "upload_file", fake_upload_file)
    monkeypatch.setattr(fs, "send_file", fake_send_file)

    mid = _seed()
    r = await client.post(
        f"/api/messages/{mid}/send-file",
        files={"file": ("sticker-b2.png", b"\x89PNG fake", "image/png")},
    )
    body = r.json()
    assert body["ok"] is True
    assert calls == [("upload_file", "sticker-b2.png"), ("send_file", "oc_test_chat", "file_key")]
