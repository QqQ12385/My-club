"""normalize.py — 归一化层：各平台原始消息 → 内部统一 Message → 去重 → 落库"""
from __future__ import annotations

import time
import uuid

from . import db


def detect_chat_type(platform: str, conv_id: str = "", hint: str = "") -> str:
    """判定会话类型：group（群聊）/ p2p（单聊）/ bot（机器人）/ ""（平台没给，别猜）。

    赛题三层次要靠它区分「和群聊收发」与「和通讯录里的人一对一」，
    所以只在**平台真给了类型信号**时才下结论，拿不准就返回空串让前端兜底。
    """
    if hint in ("group", "p2p", "bot"):
        return hint
    cid = (conv_id or "").strip()
    if platform == "wecom":
        # 企业微信智能机器人：aibot:g:chatid 群聊，aibot:u:userid 单聊
        if cid.startswith("aibot:g:"):
            return "group"
        if cid.startswith(("aibot:u:", "wecomapp:", "wecomkf:")):
            return "p2p"
        return ""
    if platform == "wechat":
        # 个人微信 RPA：群聊 username 以 @chatroom 结尾（新入站经 chat_type hint 传入）
        if "@chatroom" in cid:
            return "group"
        return ""
    if platform == "dingtalk":
        # 钉钉 openConversationId 形如 cidXXXX==（群）；单聊无此 ID
        return "group" if cid.startswith("cid") else "p2p"
    if platform == "feishu":
        # 飞书 chat_id 以 oc_ 开头；open_id 以 ou_ 开头
        if cid.startswith("oc_"):
            return "group"
        if cid.startswith("ou_"):
            return "p2p"
        return ""
    if platform == "user":
        return "p2p"
    return ""


def normalize_incoming(raw: dict) -> dict:
    """
    raw: {platform, sender, chat, content, msg_key?}
    归一化为前端契约的 Message 结构并落库。
    去重规则：
      有 msg_key → 键 "platform:msg_key"
      RPA 无 ID  → 键 "platform:sender+time+content哈希"（README 第4.6节约定）
    """
    platform = raw["platform"]
    t = time.strftime("%H:%M")
    now_day = "today"
    dedup = (f"{platform}:{raw['msg_key']}" if raw.get("msg_key")
             else f"{platform}:{db.dedup_hash(platform, raw['sender'], t, raw['content'])}")

    dup = db.query("SELECT id FROM messages WHERE dedup_key=?", (dedup,))
    if dup:
        return {"duplicated": True, "id": dup[0]["id"]}

    mid = f"m{uuid.uuid4().hex[:8]}"
    content = raw["content"]
    mtype = "todo" if "【待办】" in content else "text"
    owner = raw.get("owner") or "gary"   # 消息归属账号（默认管理员 gary）
    chat = raw.get("chat") or platform
    chat_type = detect_chat_type(platform, raw.get("conv_id") or "", raw.get("chat_type") or "")
    # 单聊对端平台身份：钉钉 staffId / 飞书 open_id（群消息不存，避免被误走单聊接口）
    peer_id = (raw.get("peer_id") or raw.get("to_id") or "").strip()
    if chat_type != "p2p":
        peer_id = ""
    # 发送人平台ID：群聊发言人也存，网页里点「私聊」时直接作为单聊收件人
    sender_uid = (raw.get("sender_uid") or "").strip() or None
    # 群成员总数：平台明确给了才存，拿不到就 NULL —— 界面宁可不显示，也不编一个数字
    member_count = raw.get("member_count")
    if not isinstance(member_count, int) or member_count <= 0:
        member_count = None

    db.execute(
        "INSERT INTO messages(id,platform,msg_key,sender,chat,time,day,type,content,"
        "status,unread,pinned,muted,dedup_key,conv_id,peer_id,sender_uid,owner,created_at,chat_type,member_count)"
        " VALUES(?,?,?,?,?,?,?,?,?, 'received',1,0,0,?,?,?,?,?,?,?,?)",
        (mid, platform, raw.get("msg_key"), raw["sender"], chat,
         t, now_day, mtype, content, dedup, raw.get("conv_id"), peer_id or None,
         sender_uid, owner, time.time(), chat_type or None, member_count))
    db.execute("INSERT INTO thread(msg_id,from_side,text,time,send_status,channel)"
               " VALUES(?,?,?,?,?,?)", (mid, "them", content, t, None, None))
    db.add_trace(mid, "已接收", f"来自{platform}（{raw['sender']}）")

    # WS 实时推送必须和 GET /api/messages 返回同一种结构（convId/chatType/unread 都要有）。
    # 之前这里手写 message 漏了 convId，前端 contactKeyOf 对群聊退化成「平台|群名」，
    # 于是同一条新消息被当成第二个「星辰科技」会话（与历史按 convId 聚合的会话并存）。
    row = db.query("SELECT * FROM messages WHERE id=?", (mid,))
    message = db.msg_to_dict(row[0]) if row else {
        "id": mid, "platform": platform, "sender": raw["sender"],
        "chat": chat, "time": t, "day": now_day,
        "type": mtype, "content": content, "status": "received", "owner": owner,
        "convId": raw.get("conv_id") or "", "toId": peer_id if chat_type == "p2p" else "",
        "senderUid": sender_uid or "",
        "chatType": chat_type, "memberCount": member_count,
    }
    return {"duplicated": False, "id": mid, "message": message}
