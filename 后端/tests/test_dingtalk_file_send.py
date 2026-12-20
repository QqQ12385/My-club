"""test_dingtalk_file_send.py — 钉钉单聊「网页发图片/文件」

回归 2026-12-16 问题：网页发照片到钉钉单聊（机器人），钉钉收不到。
根因：/api/messages/{mid}/send-file 只认 conv_id 并调 groupMessages/send，
单聊降级 oToMessages/batchSend 时没带 userIds → 400 "userIds is mandatory"。
"""
from __future__ import annotations

import json

from app import db
from app import dingtalk_stream_connector as dt
from app.normalize import normalize_incoming


def _seed_p2p(content="图片消息", peer="staff-123", conv_id="cid_single"):
    res = normalize_incoming({
        "platform": "dingtalk", "sender": "123", "chat": "单聊",
        "content": content, "msg_key": f"dt-file-{content}-{conv_id}",
        "conv_id": conv_id, "chat_type": "p2p", "peer_id": peer,
    })
    return res["id"]


async def test_单聊发图片走sampleImageMsg且带userId(client, monkeypatch):
    calls = []

    async def fake_upload(filename, content, media_type="file"):
        calls.append(("upload", media_type, filename))
        return {"ok": True, "mediaId": f"mid-{media_type}"}

    async def fake_send_image_user(user_id, media_id):
        calls.append(("send_image_to_user", user_id, media_id))
        return {"ok": True}

    async def fake_send_file_group(*a, **k):
        calls.append(("send_file_group", a))
        return {"ok": True}

    async def fake_send_file_user(*a, **k):
        calls.append(("send_file_to_user", a))
        return {"ok": True}

    monkeypatch.setattr(dt, "upload_media", fake_upload)
    monkeypatch.setattr(dt, "send_image_to_user", fake_send_image_user)
    monkeypatch.setattr(dt, "send_file", fake_send_file_group)
    monkeypatch.setattr(dt, "send_file_to_user", fake_send_file_user)

    mid = _seed_p2p()
    r = await client.post(
        f"/api/messages/{mid}/send-file",
        files={"file": ("照片.png", b"\x89PNG fake", "image/png")},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body.get("fid")
    assert ("upload", "image", "照片.png") in calls
    assert ("send_image_to_user", "staff-123", "mid-image") in calls
    assert not any(c[0] in ("send_file_group", "send_file_to_user") for c in calls)


async def test_单聊发图片消息失败时降级为文件消息(client, monkeypatch):
    calls = []

    async def fake_upload(filename, content, media_type="file"):
        calls.append(("upload", media_type))
        return {"ok": True, "mediaId": f"mid-{media_type}"}

    async def fake_send_image_user(user_id, media_id):
        return {"ok": False, "reason": "sampleImageMsg 不支持"}

    async def fake_send_file_user(user_id, media_id, filename):
        calls.append(("send_file_to_user", user_id, media_id, filename))
        return {"ok": True}

    monkeypatch.setattr(dt, "upload_media", fake_upload)
    monkeypatch.setattr(dt, "send_image_to_user", fake_send_image_user)
    monkeypatch.setattr(dt, "send_file_to_user", fake_send_file_user)

    mid = _seed_p2p("降级图片")
    r = await client.post(
        f"/api/messages/{mid}/send-file",
        files={"file": ("照片.jpg", b"jpg", "image/jpeg")},
    )
    assert r.json()["ok"] is True
    assert ("upload", "file") in calls
    assert ("send_file_to_user", "staff-123", "mid-file", "照片.jpg") in calls


async def test_单聊发普通文件走sampleFile单聊接口(client, monkeypatch):
    calls = []

    async def fake_upload(filename, content, media_type="file"):
        calls.append(("upload", media_type))
        return {"ok": True, "mediaId": "mid-file"}

    async def fake_send_file_user(user_id, media_id, filename):
        calls.append(("send_file_to_user", user_id, media_id, filename))
        return {"ok": True}

    monkeypatch.setattr(dt, "upload_media", fake_upload)
    monkeypatch.setattr(dt, "send_file_to_user", fake_send_file_user)

    mid = _seed_p2p("普通文件")
    r = await client.post(
        f"/api/messages/{mid}/send-file",
        files={"file": ("报告.pdf", b"%PDF", "application/pdf")},
    )
    assert r.json()["ok"] is True
    assert ("upload", "file") in calls
    assert ("send_file_to_user", "staff-123", "mid-file", "报告.pdf") in calls


async def test_群聊发文件仍走群接口不带userIds(client, monkeypatch):
    calls = []

    async def fake_upload(filename, content, media_type="file"):
        return {"ok": True, "mediaId": "mid-file"}

    async def fake_send_file(conv_id, media_id, filename):
        calls.append(("send_file", conv_id, media_id, filename))
        return {"ok": True}

    monkeypatch.setattr(dt, "upload_media", fake_upload)
    monkeypatch.setattr(dt, "send_file", fake_send_file)

    res = normalize_incoming({
        "platform": "dingtalk", "sender": "小陈", "chat": "星辰科技",
        "content": "群文件", "msg_key": "dt-group-file-1",
        "conv_id": "cid_group", "chat_type": "group", "peer_id": "",
    })
    r = await client.post(
        f"/api/messages/{res['id']}/send-file",
        files={"file": ("方案.pdf", b"%PDF", "application/pdf")},
    )
    assert r.json()["ok"] is True
    assert calls == [("send_file", "cid_group", "mid-file", "方案.pdf")]


async def test_单聊缺对端userId时给出明确失败原因(client, monkeypatch):
    async def fake_upload(*a, **k):  # pragma: no cover - 不应被调用
        return {"ok": True, "mediaId": "x"}

    monkeypatch.setattr(dt, "upload_media", fake_upload)
    mid = _seed_p2p("缺对端", peer="")
    r = await client.post(
        f"/api/messages/{mid}/send-file",
        files={"file": ("照片.png", b"png", "image/png")},
    )
    body = r.json()
    assert body["ok"] is False and "userId" in body["reason"]


async def test_单聊文件发送请求体必须带userIds(monkeypatch):
    captured = {}

    class FakeResp:
        status_code = 200

        def json(self):
            return {"processQueryKey": "pqk"}

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers=None, json=None):
            captured["url"] = url
            captured["body"] = json
            return FakeResp()

    async def fake_token():
        return "tok"

    monkeypatch.setattr(dt, "_get_token", fake_token)
    monkeypatch.setattr(dt, "_APP_KEY", "ak")
    monkeypatch.setattr(dt, "_APP_SECRET", "sk")
    monkeypatch.setattr(dt, "httpx", type("H", (), {"AsyncClient": FakeClient}))

    sent = await dt.send_file_to_user("staff-123", "media-1", "照片.png")
    assert sent["ok"] is True
    assert captured["url"].endswith("/v1.0/robot/oToMessages/batchSend")
    assert captured["body"]["userIds"] == ["staff-123"]
    assert captured["body"]["msgKey"] == "sampleFile"
    assert json.loads(captured["body"]["msgParam"])["fileName"] == "照片.png"
