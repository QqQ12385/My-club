"""个人微信 RPA 发送总闸打开后：文本 / 文件都走真实 RPA 通道（测试中全部打桩）。

背景 2026-12-16：用户确认「全部开启」个人微信网页发送。
- 文本：route_reply → channel=rpa → wechat_pc.send(contact=会话名, text)
- 图片/表情包/文件：send_file 接口 → wechat_rpa.send_file(contact, 本机路径)
- 发送函数在测试里必须打桩，绝不驱动真实微信窗口。
"""
from __future__ import annotations

from app import send_router
from app.config import settings
from app.connectors import SendResult
from app.wechat_pc_rpa import wechat_pc


async def test_总闸打开时文本走RPA发送(monkeypatch):
    calls = []

    async def fake_send(contact, text):
        calls.append((contact, text))
        return SendResult(True, "stub-ok", "rpa")

    monkeypatch.setattr(settings, "WECHAT_RPA_SEND_ENABLED", "1", raising=False)
    monkeypatch.setattr(wechat_pc, "send", fake_send)

    msg = {
        "id": "m-wx-open-1", "platform": "wechat", "sender": "英子",
        "chat": "脱单进度0-", "convId": "", "to_id": "", "owner": "gary",
        "chatType": "group",
    }
    r = await send_router.route_reply(msg, "网页发出的文本")
    assert r.ok is True and r.channel == "rpa"
    assert calls == [("脱单进度0-", "网页发出的文本")]


async def test_总闸打开时文件走RPA_SendFiles(monkeypatch, tmp_path):
    calls = []
    fp = tmp_path / "sticker.png"
    fp.write_bytes(b"\x89PNG\r\n\x1a\n")

    async def fake_send_file(contact, filepath):
        calls.append((contact, filepath))
        return SendResult(True, "stub-ok", "rpa")

    monkeypatch.setattr(wechat_pc, "send_file", fake_send_file)

    from app.connectors import wechat_rpa
    r = await wechat_rpa.send_file("脱单进度0-", str(fp))
    assert r.ok is True and r.channel == "rpa"
    assert calls == [("脱单进度0-", str(fp))]


async def test_总闸关闭时send_file不碰窗口(monkeypatch, tmp_path):
    fp = tmp_path / "a.txt"
    fp.write_text("x", encoding="utf-8")
    monkeypatch.setattr(settings, "WECHAT_RPA_SEND_ENABLED", "0", raising=False)
    # 用类方法直接测总闸：实例上的 send_file 已被 conftest 全局打桩为禁止调用
    from app.wechat_pc_rpa import WeChatPCRPA
    raw = object.__new__(WeChatPCRPA)
    r = await WeChatPCRPA.send_file(raw, "脱单进度0-", str(fp))
    assert r.ok is False
    assert "WECHAT_RPA_SEND_ENABLED=0" in r.reason
