"""dws_connector 单元测试 —— 钉钉官方 dws CLI（本人身份）全群消息/成员/回复/撤回。

全程离网：所有 CLI 调用都用 monkeypatch 打桩成样例 JSON（结构与 2026-12-19
实测 dws v1.0.73 返回一致），不会真的执行 dws 或向钉钉发送任何内容。
"""
from __future__ import annotations

import asyncio

from app import dws_connector as dws
from app import send_router


# ------------------------------------------------------------ 消息归一化
def test_图片消息归一化并提取mediaId():
    raw = {
        "content": "[图片消息](mediaId=$iwElAqNwbmcDAQTRBGIF0QMjBrDeBoxBFEBNNQrz62E7HxEABwAIAAmgCgALAA) "
                   "注意：如需下载使用dws chat message download-media命令下载",
        "conversationId": "cidX", "createTime": "2026-12-18 20:50:49",
        "isEmotion": False, "messageId": "msg8vBDk3ZY4/Ez+Q68d+F0xQ==",
        "openMessageId": "msg8vBDk3ZY4/Ez+Q68d+F0xQ==", "messageType": "image",
        "sender": "统一消息助手", "senderId": "DZd2NWabzvSbZZ2lxSiP5ASiPk9YiSkJXiSiSz",
        "senderType": "robot",
        "resourceRefs": [{"download": {"arguments": {
            "message-id": "msg8vBDk3ZY4/Ez+Q68d+F0xQ==",
            "open-conversation-id": "cidX",
            "resource-id": "$iwElAqNwbmcDAQTRBGIF0QMjBrDeBoxBFEBNNQrz62E7HxEABwAIAAmgCgALAA",
            "type": "mediaId"}, "ready": True}}],
    }
    m = dws._normalize_dws_message(raw, "cidX")
    assert m["id"] == "msg8vBDk3ZY4/Ez+Q68d+F0xQ=="
    assert m["text"] == "[图片]"
    assert m["msgType"] == "image" and m["isImage"] is True
    assert m["mediaId"] == "$iwElAqNwbmcDAQTRBGIF0QMjBrDeBoxBFEBNNQrz62E7HxEABwAIAAmgCgALAA"
    assert m["isBot"] is True
    assert m["senderName"] == "统一消息助手"
    assert m["ts"] > 1_700_000_000


def test_图片正文里的mediaId也能兜底解析():
    raw = {
        "content": "[图片消息](mediaId=@lQLPJwy7ejcje0XNA0DNA8WwcjN1BY0wnfUK8NcGaKltAA)@统一消息助手",
        "createTime": "2026-12-16 11:26:27", "messageId": "msg9Z7Vg+wVA9XmmdqNevMI4w==",
        "messageType": "richText", "sender": "123", "senderId": "DZ-123",
        "senderType": "user", "atOpenDingTalkIds": ["BOT"],
    }
    m = dws._normalize_dws_message(raw, "cidX")
    assert m["mediaId"] == "@lQLPJwy7ejcje0XNA0DNA8WwcjN1BY0wnfUK8NcGaKltAA"
    assert m["isBot"] is False
    assert m["text"].startswith("[图片]")


def test_引用回复消息保留正文并识别发言人():
    raw = {
        "atOpenDingTalkIds": ["DZd2NWabzvSYAN6IwyrTM6T1UveNjjCFa"],
        "content": "@陈岱青(陈岱青) 哈哈哈哈哈", "createTime": "2026-12-18 11:22:43",
        "messageId": "msgs8GteNRACX5nKkAoECEl/A==", "messageType": "reply",
        "sender": "123", "senderId": "DZd2NWabzvSaM25TUVXRdRzPiicSCHjiPOc",
        "senderType": "user",
        "quotedMessage": {"content": "你好ヽ(^0^)ノ", "messageType": "text"},
    }
    m = dws._normalize_dws_message(raw, "cidX")
    assert m["text"] == "@陈岱青(陈岱青) 哈哈哈哈哈"
    assert m["senderId"] == "DZd2NWabzvSaM25TUVXRdRzPiicSCHjiPOc"
    assert m["msgType"] == "reply" and m["isBot"] is False


def test_提取登录身份兼容下划线字段():
    s = dws._extract_self({
        "authenticated": True, "corp_id": "ding1", "corp_name": "星辰科技",
        "user_id": "01426047334048690", "user_name": "123",
    })
    assert s["userId"] == "01426047334048690"
    assert s["name"] == "123"
    assert s["corpId"] == "ding1"


# ------------------------------------------------------------ 群 / 成员
async def test_群列表过滤工作通知系统会话(monkeypatch):
    async def fake_run(args, timeout=40.0):
        return {"ok": True, "error": "", "raw": "", "data": {"groups": [
            {"conversationId": "cid1", "name": "星辰科技", "memberCount": 3,
             "type": "INTERNAL_GROUP"},
            {"conversationId": "cid2", "name": "工作通知:星辰科技", "memberCount": 5,
             "type": "UNKNOWN_TYPE"},
        ]}}

    monkeypatch.setattr(dws, "run_cli", fake_run)
    r = await dws.list_groups(force=True)
    assert r["ok"] is True
    assert [g["id"] for g in r["items"]] == ["cid1"]


async def test_群成员解析openDingtalkId字段(monkeypatch):
    async def fake_run(args, timeout=40.0):
        return {"ok": True, "error": "", "raw": "", "data": {"users": [
            {"name": "陈岱青", "nick": "陈岱青", "openDingtalkId": "U-CHEN",
             "role": "普通成员"},
            {"name": "", "memberNick": "", "openDingtalkId": "U-EMPTY"},
        ]}}

    monkeypatch.setattr(dws, "run_cli", fake_run)
    r = await dws.list_members("cidG")
    assert r["ok"] is True
    assert r["items"] == [{"name": "陈岱青", "userId": "", "openDingTalkId": "U-CHEN"}]


# ------------------------------------------------------------ 轮询同步
async def test_轮询只同步人类消息并跳过自己与机器人(monkeypatch):
    async def fake_auth(force=False):
        return {"ok": True, "self": {"openDingTalkId": "SELF", "name": "123"}}

    async def fake_groups(force=False):
        return {"ok": True, "items": [{"id": "cidG", "name": "星辰科技",
                                       "memberCount": 3}]}

    async def fake_members(cid):
        return {"ok": True, "items": [{"name": "陈岱青", "userId": "",
                                       "openDingTalkId": "U-CHEN"}]}

    async def fake_msgs(cid, since, max_items=300):
        return {"ok": True, "items": [
            {"id": "m-self", "senderName": "123", "senderId": "SELF",
             "senderType": "user", "isBot": False, "ts": 100.0, "text": "我自己",
             "msgType": "text", "mediaId": "", "isImage": False},
            {"id": "m-bot", "senderName": "统一消息助手", "senderId": "B1",
             "senderType": "robot", "isBot": True, "ts": 101.0, "text": "@123 hi",
             "msgType": "text", "mediaId": "", "isImage": False},
            {"id": "m-human", "senderName": "陈岱青", "senderId": "U-CHEN",
             "senderType": "user", "isBot": False, "ts": 102.0, "text": "你好",
             "msgType": "text", "mediaId": "", "isImage": False},
        ]}

    monkeypatch.setattr(dws, "auth_status", fake_auth)
    monkeypatch.setattr(dws, "list_groups", fake_groups)
    monkeypatch.setattr(dws, "list_members", fake_members)
    monkeypatch.setattr(dws, "list_messages", fake_msgs)

    captured: list[dict] = []

    async def fake_ingest(raw):
        captured.append(raw)
        return {"ok": True, "duplicated": False, "id": f"m{len(captured)}"}

    learned: list[tuple] = []
    p = dws.DwsPoller()
    p.set_handlers(fake_ingest, lambda *a, **k: learned.append(a))

    res = await p.poll_once()
    assert res["ok"] is True and res["new"] == 2
    assert len(captured) == 2
    # 本人账号发的消息 → 标 is_self，由 _ingest_self_sent 落成右侧「我」气泡
    me = next(r for r in captured if r.get("is_self"))
    assert me["sender"] == "我" and me["msg_key"] == "m-self" and me["content"] == "我自己"
    raw = next(r for r in captured if not r.get("is_self"))
    assert raw["platform"] == "dingtalk"
    assert raw["conv_id"] == "dws:g:cidG"
    assert raw["chat_type"] == "group"
    assert raw["sender"] == "陈岱青" and raw["sender_uid"] == "U-CHEN"
    assert raw["msg_key"] == "m-human"
    assert ("dingtalk", "陈岱青", "U-CHEN") in [x[:3] for x in learned]
    # 机器人消息仍不入库
    assert all(r["msg_key"] != "m-bot" for r in captured)

    # 第二轮：同一条消息已在 _seen_mids 中，不重复入库
    res2 = await p.poll_once()
    assert res2["new"] == 0 and len(captured) == 2


# ------------------------------------------------------------ 发送 / 回执
async def test_发送pending轮询回执拿到messageId(monkeypatch):
    calls: list[list[str]] = []

    async def fake_run(args, timeout=40.0):
        calls.append(args)
        if args[:3] == ["chat", "message", "send"]:
            return {"ok": True, "error": "", "raw": "", "data": {
                "ok": True, "outcome": "pending",
                "data": {"success": True, "result": {"openTaskId": "TASK-1"}},
                "meta": {"operation": {"id": "TASK-1"}},
            }}
        if args[:3] == ["chat", "message", "query-send-status"]:
            return {"ok": True, "error": "", "raw": "", "data": {
                "success": True,
                "result": {"openMessageId": "msgABC+/==", "sendStatus": "SUCCESS"},
            }}
        raise AssertionError(f"未预期的 dws 调用：{args}")

    monkeypatch.setattr(dws, "run_cli", fake_run)
    monkeypatch.setattr(asyncio, "sleep", _fast_sleep)
    r = await dws.send_group("cidG", "hi")
    assert r["ok"] is True and r["messageId"] == "msgABC+/=="
    assert calls[0][:3] == ["chat", "message", "send"]
    assert calls[1][:3] == ["chat", "message", "query-send-status"]


async def test_发送任务失败时返回明确错误(monkeypatch):
    async def fake_run(args, timeout=40.0):
        if args[:3] == ["chat", "message", "send"]:
            return {"ok": True, "error": "", "raw": "", "data": {
                "result": {"openTaskId": "TASK-9"}}}
        return {"ok": True, "error": "", "raw": "", "data": {
            "errorMsg": "已在群里被禁言",
            "result": {"sendStatus": "FAILED"}}}

    monkeypatch.setattr(dws, "run_cli", fake_run)
    monkeypatch.setattr(asyncio, "sleep", _fast_sleep)
    r = await dws.send_dm("od:U-CHEN", "hi")
    assert r["ok"] is False
    assert "禁言" in r["error"]


async def _fast_sleep(*_a, **_k):
    return None


# ------------------------------------------------------------ 发送路由
def test_dws会话发送链走dws通道():
    assert send_router.build_chain({"platform": "dingtalk", "convId": "dws:g:cidG"}) == ["dws"]
    assert send_router.build_chain({"platform": "dingtalk", "convId": "dws:u:U-CHEN"}) == ["dws"]
    chain = send_router.build_chain({"platform": "dingtalk", "convId": "cidG"})
    assert chain[0] == "api" and "dws" not in chain


# ------------------------------------------------------------ 本人消息同步
# 2026-12-19 用户反馈：自己在钉钉群里发了一句，网页收不到——轮询器原先把所有
# 「本人账号发出的消息」一律跳过。修复后：只跳过网页以本人身份发过的（有回执），
# 用户在钉钉客户端亲自发的话要作为右侧「我」气泡同步到网页。
async def test_钉钉客户端本人消息落成me气泡且同一messageId不重复():
    import time
    from app import db
    from app import main as app_main
    from app import normalize

    carrier = normalize.normalize_incoming({
        "platform": "dingtalk", "sender": "陈岱青", "chat": "星辰科技",
        "content": "你好", "msg_key": "msgTHEM1==", "conv_id": "dws:g:cidG",
        "chat_type": "group", "sender_uid": "U-CHEN",
    })
    raw = {
        "platform": "dingtalk", "sender": "我", "chat": "星辰科技",
        "content": "我在钉钉客户端发的", "msg_key": "msgSELF1==",
        "conv_id": "dws:g:cidG", "chat_type": "group",
        "msg_time": time.time(), "is_self": True,
    }
    res = await app_main._ingest_self_sent(raw)
    assert res["ok"] and not res["duplicated"] and res["id"]
    row = db.query("SELECT * FROM messages WHERE id=?", (res["id"],))[0]
    assert row["sender"] == "我" and row["unread"] == 0 and row["status"] == "replied"
    t = db.query("SELECT * FROM thread WHERE msg_id=?", (res["id"],))
    assert len(t) == 1 and t[0]["from_side"] == "me"
    assert t[0]["platform_msg_id"] == "msgSELF1==" and t[0]["channel"] == "dws"
    assert carrier["id"] != res["id"]

    # 下一轮轮询又读到同一条 messageId → 去重，不新建
    res2 = await app_main._ingest_self_sent(raw)
    assert res2["duplicated"] and res2["id"] == res["id"]


async def test_网页发出的气泡轮询回读不重复():
    import time
    from app import db
    from app import main as app_main
    from app import normalize

    carrier = normalize.normalize_incoming({
        "platform": "dingtalk", "sender": "陈岱青", "chat": "星辰科技",
        "content": "你好", "msg_key": "msgTHEM2==", "conv_id": "dws:g:cidG",
        "chat_type": "group",
    })
    # 模拟网页以本人身份发出去的一条：回执还没换回 messageId（platform_msg_id 为空）
    db.execute(
        "INSERT INTO thread(msg_id,from_side,text,time,send_status,channel,platform_msg_id)"
        " VALUES(?,?,?,?,?,?,?)",
        (carrier["id"], "me", "网页回复", "17:20", "sent", "dws", None))
    before = len(db.query("SELECT id FROM messages"))

    # ① 回执未返回的窗口内，轮询读回同文本（新 msg_key）→ 兜底判重并补记回执
    r1 = await app_main._ingest_self_sent({
        "platform": "dingtalk", "sender": "我", "chat": "星辰科技", "content": "网页回复",
        "msg_key": "msgREPLY==", "conv_id": "dws:g:cidG", "chat_type": "group",
        "msg_time": time.time(), "is_self": True,
    })
    assert r1["duplicated"] and r1["id"] == carrier["id"]
    assert len(db.query("SELECT id FROM messages")) == before
    t = db.query("SELECT platform_msg_id FROM thread WHERE msg_id=? AND from_side='me'", (carrier["id"],))
    assert t[0]["platform_msg_id"] == "msgREPLY=="

    # ② 同一个 messageId 再次读到 → 回执命中，直接判重
    r2 = await app_main._ingest_self_sent({
        "platform": "dingtalk", "sender": "我", "chat": "星辰科技", "content": "网页回复",
        "msg_key": "msgREPLY==", "conv_id": "dws:g:cidG", "chat_type": "group",
        "msg_time": time.time(), "is_self": True,
    })
    assert r2["duplicated"] and r2["id"] == carrier["id"]
    assert len(db.query("SELECT id FROM messages")) == before

    # ③ 2026-12-20 用户反馈「重发一个 1 网页没收到」：气泡已有回执后，用户又在钉钉
    #    客户端发了一遍相同的字（新 messageId）→ 是另一条新消息，必须新建「我」气泡，
    #    不能再按同文本误判成重复。
    r3 = await app_main._ingest_self_sent({
        "platform": "dingtalk", "sender": "我", "chat": "星辰科技", "content": "网页回复",
        "msg_key": "msgAGAIN==", "conv_id": "dws:g:cidG", "chat_type": "group",
        "msg_time": time.time(), "is_self": True,
    })
    assert r3["ok"] and not r3["duplicated"] and r3["id"] != carrier["id"]
    assert len(db.query("SELECT id FROM messages")) == before + 1
    again = db.query("SELECT * FROM messages WHERE id=?", (r3["id"],))[0]
    assert again["sender"] == "我" and again["content"] == "网页回复"
    bubbles = db.query(
        "SELECT text, platform_msg_id FROM thread WHERE msg_id=? AND from_side='me'", (r3["id"],))
    assert len(bubbles) == 1 and bubbles[0]["text"] == "网页回复"
    assert bubbles[0]["platform_msg_id"] == "msgAGAIN=="


async def test_历史旧自发言只挂到已有会话不当新消息置顶():
    import time
    from app import db
    from app import main as app_main
    from app import normalize

    carrier = normalize.normalize_incoming({
        "platform": "dingtalk", "sender": "陈岱青", "chat": "星辰科技",
        "content": "你好", "msg_key": "msgTHEM3==", "conv_id": "dws:g:cidG",
        "chat_type": "group",
    })
    before = len(db.query("SELECT id FROM messages"))
    res = await app_main._ingest_self_sent({
        "platform": "dingtalk", "sender": "我", "chat": "星辰科技", "content": "一小时前我说的话",
        "msg_key": "msgOLD==", "conv_id": "dws:g:cidG", "chat_type": "group",
        "msg_time": time.time() - 3600, "is_self": True,
    })
    assert res["ok"] and not res["duplicated"]
    assert len(db.query("SELECT id FROM messages")) == before  # 不新建载体消息
    t = db.query("SELECT * FROM thread WHERE msg_id=? AND from_side='me'", (carrier["id"],))
    assert len(t) == 1 and t[0]["text"] == "一小时前我说的话" and t[0]["send_status"] == "synced"
