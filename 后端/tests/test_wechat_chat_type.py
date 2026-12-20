"""个人微信 RPA 会话类型（群聊 / 单聊）的回归测试。

踩过的坑：RPA 入站回调只写了 sender=chat=会话显示名，丢掉了 wechatauto
回调里的 chat.who（会话 username）；后端 normalize 拿不到类型信号，
messages.chat_type 空着，前端把全部微信会话都兜底显示成「单聊」。
"""
from __future__ import annotations

from app.normalize import detect_chat_type
from app.wechat_pc_rpa import WeChatPCRPA


class _FakeChat:
    def __init__(self, who: str, nickname: str, members=None):
        self.who = who
        self.nickname = nickname
        self._members = members or []

    def GetGroupMembers(self):
        return self._members


def test_群聊带上chat_type和真实人数():
    p = WeChatPCRPA()
    chat = _FakeChat("12345@chatroom", "25软件技术3-2班聊天群",
                     [{"username": "a"}, {"username": "b"}, {"username": "c"}])
    payload = p._build_payload(chat, "大家好")
    assert payload["chat_type"] == "group"
    assert payload["member_count"] == 3
    # 会话显示名仍留在 sender/chat，前端一键会话聚合与联系人匹配不能被破坏
    assert payload["sender"] == "25软件技术3-2班聊天群"
    assert payload["chat"] == "25软件技术3-2班聊天群"


def test_单聊标p2p且不带人数():
    p = WeChatPCRPA()
    payload = p._build_payload(_FakeChat("wxid_abc123", "连静雯"), "在吗")
    assert payload["chat_type"] == "p2p"
    assert "member_count" not in payload
    assert payload["chat"] == "连静雯"


def test_拿不到会话username时不猜类型():
    p = WeChatPCRPA()
    payload = p._build_payload(_FakeChat("", "未知会话"), "hi")
    assert "chat_type" not in payload
    assert "member_count" not in payload


def test_群成员数取不到不编数字():
    p = WeChatPCRPA()

    class _Broken(_FakeChat):
        def GetGroupMembers(self):
            raise RuntimeError("db locked")

    payload = p._build_payload(_Broken("999@chatroom", "某群"), "hi")
    assert payload["chat_type"] == "group"
    assert "member_count" not in payload


def test_normalize能认wechat类型hint与chatroom_id():
    assert detect_chat_type("wechat", "", "group") == "group"
    assert detect_chat_type("wechat", "", "p2p") == "p2p"
    assert detect_chat_type("wechat", "123@chatroom") == "group"
    assert detect_chat_type("wechat", "") == ""
