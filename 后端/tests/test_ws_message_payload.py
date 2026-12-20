"""WS 实时推送的 new_message 必须和 /api/messages 返回同构（含 convId/chatType）

背景：钉钉群新消息通过 WS 推送时，normalize_incoming 手写的 message 漏了 convId，
前端 contactKeyOf 对群聊退化成「平台|群名」，结果同一个「星辰科技」群被拆成两行会话
（一行是历史消息按 convId 聚合的，一行是实时推送的新消息）。
"""
from __future__ import annotations

from app import db
from app.normalize import normalize_incoming


def test_normalize_message_contains_conv_and_chat_type():
    res = normalize_incoming({
        "platform": "dingtalk", "sender": "123", "chat": "星辰科技",
        "content": "1", "msg_key": "ws-shape-1",
        "conv_id": "cid8wbFz7nwoyqn4mQMdqSzrw==", "chat_type": "group",
        "owner": "gary",
    })
    assert not res["duplicated"]
    msg = res["message"]
    assert msg["convId"] == "cid8wbFz7nwoyqn4mQMdqSzrw=="
    assert msg["chatType"] == "group"
    assert msg["unread"] is True
    # 与库里的行（GET /api/messages 的返回）字段一致
    row = db.query("SELECT * FROM messages WHERE id=?", (res["id"],))[0]
    assert msg == db.msg_to_dict(row)


def test_normalize_p2p_message_has_peer_id():
    res = normalize_incoming({
        "platform": "dingtalk", "sender": "张三", "chat": "单聊",
        "content": "在吗", "msg_key": "ws-shape-2",
        "conv_id": "", "chat_type": "p2p", "peer_id": "staff-001",
    })
    msg = res["message"]
    assert msg["chatType"] == "p2p"
    assert msg["toId"] == "staff-001"
    assert msg["convId"] == ""
