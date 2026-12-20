"""个人微信 RPA：发言人识别 + 发送总闸关闭时失败关闭（不入 Outbox）

回归 2026-12-16：
1) 群里每条消息 sender 都被写成了群名，网页看起来像只有一个人发言；
2) 发送总闸 WECHAT_RPA_SEND_ENABLED=0 时仍把消息塞进 Outbox 并提示
   「后台按退避策略重投」，页面上反复报错。
"""
from __future__ import annotations

from app import db, send_router
from app.config import settings
from app.wechat_pc_rpa import WeChatPCRPA


class _FakeChat:
    def __init__(self, who: str, nickname: str):
        self.who = who
        self.nickname = nickname

    def GetGroupMembers(self):
        return []


class _FakeMsg:
    def __init__(self, content="你好", sender="英子", sender_wxid="wxid_yingzi", attr="friend"):
        self.content = content
        self.sender = sender
        self.sender_remark = sender
        self.sender_wxid = sender_wxid
        self.attr = attr


def test_群聊payload的sender是发言人昵称而chat是群名():
    p = WeChatPCRPA()
    chat = _FakeChat("43961625424@chatroom", "脱单进度0-")
    payload = p._build_payload(_FakeMsg("你干嘛！", "英子"), chat, "你干嘛！")
    assert payload["platform"] == "wechat"
    assert payload["chat"] == "脱单进度0-"
    assert payload["sender"] == "英子"
    assert payload["chat_type"] == "group"


def test_自己发出的消息不丢弃而是带is_self标记():
    p = WeChatPCRPA()
    p._on_wx_message(_FakeMsg("1", "我", "wxid_self", attr="self"),
                     _FakeChat("43961625424@chatroom", "脱单进度0-"))
    # 不再被当成「对方消息」丢弃，而是进入处理流程（is_self=True），
    # 由主程序追加到该会话右侧「我」气泡，网页才能同步自己在微信里发的消息。
    assert p.received == 1


async def test_个人微信发送关闭时直接失败不入队(client):
    before = db.query("SELECT COUNT(*) AS n FROM outbox")[0]["n"]
    msg = {
        "id": "m-wx-gate-1", "platform": "wechat", "sender": "英子",
        "chat": "脱单进度0-", "convId": "", "to_id": "", "owner": "gary",
    }
    r = await send_router.route_reply(msg, "1")
    assert r.ok is False
    assert "个人微信仅支持" in r.reason
    assert "可靠投递队列" not in r.reason
    after = db.query("SELECT COUNT(*) AS n FROM outbox")[0]["n"]
    assert after == before


async def test_企业微信历史会话不受个人微信总闸影响(client, monkeypatch):
    from app import wecom_aibot_connector as aibot
    monkeypatch.setattr(settings, "WECHAT_RPA_SEND_ENABLED", "0", raising=False)

    def fake_send_to_chat(chatid, text):
        return aibot.SendResult(True, f"ok {chatid}:{text}")

    monkeypatch.setattr(aibot, "send_to_chat", fake_send_to_chat)
    msg = {
        "id": "m-wx-aibot-1", "platform": "wechat", "sender": "bhi",
        "chat": "企业微信群", "convId": "aibot:g:wrGROUP", "to_id": "", "owner": "gary",
    }
    monkeypatch.setattr(aibot, "is_running", lambda: True)
    r = await send_router.route_reply(msg, "hi")
    assert r.ok is True and r.channel == "wecom_aibot"
