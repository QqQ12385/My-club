"""真 @ 群成员、平台回执保存、网页撤回同步 & 平台撤回事件反向同步（全程离网）

覆盖 2026-12-16 晚修复：
- 钉钉群回复解析发送人 userId，走 sessionWebhook 的 at.atUserIds 真 @ 成员；
- 飞书/钉钉发送成功把 message_id / processQueryKey 解析进 SendResult.platform_msg_id；
- POST /api/thread/{tid}/recall：先调平台撤回 API，成功后才标记本机 recalled=1；
- 平台拒绝（对方消息 / 无回执 / 超时）时 ok=false 且不改本机状态；
- 飞书 im.message.recalled_v1 撤回事件把本地会话气泡同步标记为已撤回。
"""
from __future__ import annotations

from pathlib import Path

from app import db, main, send_router
from app.normalize import normalize_incoming


def _seed(platform="dingtalk", content="消息", msg_key="k-1", conv_id="cid-group",
          chat="星辰科技", sender="张三", chat_type="group", peer_id=""):
    res = normalize_incoming({
        "platform": platform, "sender": sender, "chat": chat, "content": content,
        "msg_key": msg_key, "conv_id": conv_id, "chat_type": chat_type,
        "peer_id": peer_id, "owner": "gary",
    })
    return res["id"]


def _thread(mid, from_side="me", text="回复", pm_id=""):
    db.execute(
        "INSERT INTO thread(msg_id,from_side,text,time,send_status,channel,platform_msg_id)"
        " VALUES(?,?,?,?,?,?,?)",
        (mid, from_side, text, "12:00", "synced", "api", pm_id))
    return db.query("SELECT id FROM thread WHERE msg_id=? ORDER BY id DESC LIMIT 1",
                    (mid,))[0]["id"]


# ---------------------------------------------------------------- 真 @ 与回执
async def test_钉钉群回复解析userId并走sessionWebhook真at(monkeypatch):
    captured = {}

    async def fake_resolve(name):
        captured["name"] = name
        return "staff-42"

    async def fake_send(conv, text, at_user_id=""):
        captured.update(conv=conv, text=text, at_user_id=at_user_id)
        return {"ok": True, "at": True, "processQueryKey": "pqk-abc123"}

    monkeypatch.setattr(send_router, "_channel_ready", lambda *a, **k: True)
    monkeypatch.setattr("app.dingtalk_stream_connector.resolve_user_id", fake_resolve)
    monkeypatch.setattr("app.dingtalk_stream_connector.send_message", fake_send)
    msg = {"id": "m-at-1", "platform": "dingtalk", "sender": "张三", "chat": "星辰科技",
           "convId": "cid-group-1", "chatType": "group"}
    r = await send_router.route_reply(msg, "收到，马上处理")
    assert r.ok is True
    assert captured["name"] == "张三"
    assert captured["at_user_id"] == "staff-42"
    assert captured["conv"] == "cid-group-1"
    # 真 @ 时正文不带“@张三（群名）”文字前缀，避免重复 @
    assert captured["text"] == "收到，马上处理"
    assert r.platform_msg_id == "pqk-abc123"
    assert "真@成员" in r.reason


async def test_钉钉单聊回复不解析群at(monkeypatch):
    captured = {}

    async def fake_send_user(uid, text):
        captured.update(uid=uid, text=text)
        return {"ok": True, "processQueryKey": "pqk-p2p-1"}

    monkeypatch.setattr(send_router, "_channel_ready", lambda *a, **k: True)
    monkeypatch.setattr("app.dingtalk_stream_connector.send_to_user", fake_send_user)
    msg = {"id": "m-p2p-1", "platform": "dingtalk", "sender": "123", "chat": "单聊",
           "convId": "cid-single", "chatType": "p2p", "toId": "staff-123"}
    r = await send_router.route_reply(msg, "私聊内容")
    assert r.ok is True
    assert captured == {"uid": "staff-123", "text": "私聊内容"}
    assert r.platform_msg_id == "pqk-p2p-1"


async def test_钉钉单聊回执processQueryKey含base64字符不被截断(monkeypatch):
    """processQueryKey 是 base64（含 / + =），解析时不能被截断，否则撤回报 invalid。"""
    full_key = "wQjWJW7by8GHtBPTc/ZyGyRwF+IWW7rJWRJqGGoWGLo="

    async def fake_send_user(uid, text):
        return {"ok": True, "processQueryKey": full_key}

    monkeypatch.setattr(send_router, "_channel_ready", lambda *a, **k: True)
    monkeypatch.setattr("app.dingtalk_stream_connector.send_to_user", fake_send_user)
    msg = {"id": "m-p2p-b64", "platform": "dingtalk", "sender": "123", "chat": "单聊",
           "convId": "cid-single", "chatType": "p2p", "toId": "staff-123"}
    r = await send_router.route_reply(msg, "私聊内容")
    assert r.ok is True
    assert r.platform_msg_id == full_key


async def test_飞书发送回执messageid写入SendResult(monkeypatch):
    async def fake_send(conv, text):
        return {"ok": True, "message_id": "om_123456"}

    monkeypatch.setattr(send_router, "_channel_ready", lambda *a, **k: True)
    monkeypatch.setattr("app.feishu_stream_connector.send_message", fake_send)
    msg = {"id": "m-fs-1", "platform": "feishu", "sender": "来来来", "chat": "飞书群",
           "convId": "oc_group_1", "chatType": "group"}
    r = await send_router.route_reply(msg, "飞书回复")
    assert r.ok is True
    assert r.platform_msg_id == "om_123456"


# ---------------------------------------------------------------- 网页撤回 -> 平台
async def test_钉钉群气泡撤回调用平台接口并标记本机(client, monkeypatch):
    mid = _seed(platform="dingtalk", msg_key="dt-msg-1", conv_id="cid-g-9")
    tid = _thread(mid, from_side="me", text="我要撤回", pm_id="pqk-xyz")
    calls = []

    async def fake_recall_group(conv, keys):
        calls.append((conv, keys))
        return {"ok": True}

    monkeypatch.setattr("app.dingtalk_stream_connector.recall_group", fake_recall_group)
    r = await client.post(f"/api/thread/{tid}/recall")
    data = r.json()
    assert data["ok"] is True and data["platformSynced"] is True
    assert calls == [("cid-g-9", ["pqk-xyz"])]
    row = db.query("SELECT recalled FROM thread WHERE id=?", (tid,))[0]
    assert row["recalled"] == 1


async def test_钉钉单聊气泡撤回走batchRecall(client, monkeypatch):
    mid = _seed(platform="dingtalk", msg_key="dt-p2p-msg", conv_id="cid-single",
                chat="单聊", chat_type="p2p", peer_id="staff-1")
    tid = _thread(mid, from_side="me", pm_id="pqk-single")
    calls = []

    async def fake_recall_p2p(keys):
        calls.append(keys)
        return {"ok": True}

    async def boom(*a, **k):
        raise AssertionError("单聊不应走群撤回接口")

    monkeypatch.setattr("app.dingtalk_stream_connector.recall_p2p", fake_recall_p2p)
    monkeypatch.setattr("app.dingtalk_stream_connector.recall_group", boom)
    data = (await client.post(f"/api/thread/{tid}/recall")).json()
    assert data["ok"] is True and data["platformSynced"] is True
    assert calls == [["pqk-single"]]


async def test_飞书撤回失败不改本机状态(client, monkeypatch):
    mid = _seed(platform="feishu", msg_key="fs-msg-1", conv_id="oc_group_1")
    tid = _thread(mid, from_side="me", pm_id="om_denied")

    async def fake_recall(mid_):
        return {"ok": False, "reason": "飞书返回：消息已超过可撤回时限"}

    monkeypatch.setattr("app.feishu_stream_connector.recall_message", fake_recall)
    data = (await client.post(f"/api/thread/{tid}/recall")).json()
    assert data["ok"] is False
    assert "撤回时限" in data["reason"]
    row = db.query("SELECT recalled FROM thread WHERE id=?", (tid,))[0]
    assert (row["recalled"] or 0) == 0


async def test_飞书撤回成功标记已撤回(client, monkeypatch):
    mid = _seed(platform="feishu", msg_key="fs-msg-2", conv_id="oc_group_2")
    tid = _thread(mid, from_side="me", pm_id="om_ok")
    seen = []

    async def fake_recall(message_id):
        seen.append(message_id)
        return {"ok": True}

    monkeypatch.setattr("app.feishu_stream_connector.recall_message", fake_recall)
    data = (await client.post(f"/api/thread/{tid}/recall")).json()
    assert data["ok"] is True and data["platformSynced"] is True
    assert seen == ["om_ok"]
    assert db.query("SELECT recalled FROM thread WHERE id=?", (tid,))[0]["recalled"] == 1
    # 刷新会话接口要带出 recalled + platformMsgId（入站会自动生成一条 them 气泡，按 from 定位）
    th = (await client.get(f"/api/messages/{mid}/thread")).json()
    mine = [b for b in th if b["from"] == "me"][0]
    assert mine["recalled"] is True
    assert mine["platformMsgId"] == "om_ok"


async def test_对方消息或无回执时拒绝平台撤回(client):
    mid = _seed(platform="dingtalk", msg_key="dt-peer-1", sender="张三")
    tid_them = _thread(mid, from_side="them", text="对方发来的", pm_id="")
    data = (await client.post(f"/api/thread/{tid_them}/recall")).json()
    assert data["ok"] is False
    assert "只能撤回自己" in data["reason"]

    mid2 = _seed(platform="feishu", msg_key="fs-nopm-1", sender="我")
    tid_nopm = _thread(mid2, from_side="me", text="历史消息", pm_id="")
    data2 = (await client.post(f"/api/thread/{tid_nopm}/recall")).json()
    assert data2["ok"] is False
    assert "回执" in data2["reason"]


async def test_删除气泡仅删本机记录(client):
    mid = _seed(platform="feishu", msg_key="fs-del-1")
    tid = _thread(mid, from_side="me", text="要删除")
    data = (await client.delete(f"/api/thread/{tid}")).json()
    assert data["ok"] is True
    assert not db.query("SELECT id FROM thread WHERE id=?", (tid,))


# ---------------------------------------------------------------- 平台撤回事件 -> 网页
def test_飞书撤回事件同步本地消息和气泡():
    mid = _seed(platform="feishu", msg_key="om_event_1", sender="来来来")
    _thread(mid, from_side="them", text="对方发的")
    main._on_feishu_recall({"message_id": "om_event_1"})
    m = db.query("SELECT type, content FROM messages WHERE id=?", (mid,))[0]
    assert m["type"] == "recall" and "撤回" in m["content"]
    t = db.query("SELECT recalled FROM thread WHERE msg_id=? AND from_side='them'", (mid,))[0]
    assert t["recalled"] == 1


# ---------------------------------------------------------------- sessionWebhook / 成员缓存
def test_钉钉sessionWebhook缓存与过期判断():
    from app import dingtalk_stream_connector as dt
    db.execute("DELETE FROM dingtalk_sessions")
    hook = "https://oapi.dingtalk.com/robot/sendBySession?session=abc"
    dt.remember_session("cid-cache-1", hook, int((__import__("time").time() + 3600) * 1000))
    assert dt.get_session_webhook("cid-cache-1") == hook
    # 已过期返回空串
    dt.remember_session("cid-cache-2", hook, 1000)
    assert dt.get_session_webhook("cid-cache-2") == ""


async def test_钉钉成员姓名到userId缓存():
    from app import dingtalk_stream_connector as dt
    db.execute("DELETE FROM dingtalk_members")
    dt.remember_member("张三", "staff-777")
    assert await dt.resolve_user_id("张三") == "staff-777"
    assert await dt.resolve_user_id("查无此人") == ""


async def test_从群成员解析平台个人ID(client):
    """群聊发言人点「私聊」：按姓名解析出钉钉 userId / 飞书 open_id 才能发单聊。"""
    db.execute(
        "INSERT INTO contacts(platform,name,chat,owner,created_at,ext_id,source)"
        " VALUES(?,?,?,?,?,?,?)",
        ("feishu", "来来来", "", "gary", 0, "ou_abc123", "directory"))
    r = (await client.get("/api/contacts/resolve",
                          params={"platform": "feishu", "name": "来来来"})).json()
    assert r["ok"] is True and r["ext_id"] == "ou_abc123"

    # 钉钉：联系人里没有时，从回调记录的成员缓存解析
    from app import dingtalk_stream_connector as dt
    db.execute("DELETE FROM dingtalk_members")
    dt.remember_member("张三", "staff-888")
    r2 = (await client.get("/api/contacts/resolve",
                           params={"platform": "dingtalk", "name": "张三"})).json()
    assert r2["ok"] is True and r2["ext_id"] == "staff-888"

    r3 = (await client.get("/api/contacts/resolve",
                           params={"platform": "feishu", "name": "不存在的人"})).json()
    assert r3["ok"] is False and "未找到" in r3["reason"]


# ---------------------------------------------------------------- 2026-12-18 追加：回执落库/图片
async def test_联系人主动发送保存平台回执并可同步撤回(client, monkeypatch):
    """联系人入口（新会话/单聊）以前没把 platform_msg_id 落库，导致撤回假成功。"""
    from app.connectors import SendResult

    async def fake_route(msg, text, channel=None, fault=False):
        return SendResult(True, "飞书已受理 · message_id=om_contact_1", channel="api",
                          platform_msg_id="om_contact_1")

    monkeypatch.setattr(main, "route_reply", fake_route)
    r = await client.post("/api/contacts/send", json={
        "platform": "feishu", "sender": "8", "chat": "飞书单聊",
        "conv_id": "oc_contact_1", "to_id": "", "text": "联系人入口发送",
    })
    data = r.json()
    assert data["ok"] is True
    mid = data["messageId"]
    trow = db.query("SELECT id, platform_msg_id FROM thread WHERE msg_id=? ORDER BY id DESC LIMIT 1",
                    (mid,))[0]
    assert trow["platform_msg_id"] == "om_contact_1"

    seen = []

    async def fake_recall(message_id):
        seen.append(message_id)
        return {"ok": True}

    monkeypatch.setattr("app.feishu_stream_connector.recall_message", fake_recall)
    data2 = (await client.post(f"/api/thread/{trow['id']}/recall")).json()
    assert data2["ok"] is True and data2["platformSynced"] is True
    assert seen == ["om_contact_1"]


async def test_旧记录已撤回但无回执不能假同步(client):
    mid = _seed(platform="feishu", msg_key="fs-old-recalled-1")
    tid = _thread(mid, from_side="me", text="旧消息", pm_id="")
    db.execute("UPDATE thread SET recalled=1 WHERE id=?", (tid,))
    data = (await client.post(f"/api/thread/{tid}/recall")).json()
    assert data["ok"] is False
    assert "回执" in data["reason"]


async def test_微信图片带本地文件入库并挂fileId(client, tmp_path):
    src = tmp_path / "wx_img.png"
    src.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    res = await main._ingest({
        "platform": "wechat", "sender": "张三", "chat": "测试图片群",
        "content": "[图片]", "msg_key": "wx-img-1", "chat_type": "group",
        "conv_id": "123@chatroom", "local_file": str(src), "owner": "gary",
    })
    assert res["ok"] is True
    mid = res["id"]
    t = db.query("SELECT file_id FROM thread WHERE msg_id=? AND from_side='them'", (mid,))[0]
    assert t["file_id"]
    f = db.query("SELECT filename, path FROM files WHERE msg_id=?", (mid,))[0]
    assert f["filename"].endswith(".png")
    # 清理测试写入 uploads 的文件
    try:
        Path(f["path"]).unlink(missing_ok=True)
    except Exception:
        pass


async def test_微信表情带本地文件标记为表情(client, tmp_path):
    src = tmp_path / "wx_emoji.png"
    src.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    res = await main._ingest({
        "platform": "wechat", "sender": "李四", "chat": "测试表情群",
        "content": "[表情]", "msg_key": "wx-emoji-1", "chat_type": "group",
        "conv_id": "456@chatroom", "local_file": str(src), "owner": "gary",
    })
    mid = res["id"]
    t = db.query("SELECT file_id FROM thread WHERE msg_id=? AND from_side='them'", (mid,))[0]
    assert t["file_id"]
    f = db.query("SELECT filename, path FROM files WHERE msg_id=?", (mid,))[0]
    assert "表情" in f["filename"]
    try:
        Path(f["path"]).unlink(missing_ok=True)
    except Exception:
        pass


# ---------------------------------------------------------------- 2026-12-18 追加：群成员直接私聊
async def test_飞书群消息保存发送人open_id并可直接私聊(client):
    """群消息入库要带发送人 open_id：群成员没导入通讯录也能点「私聊」发给他。"""
    from app import db, main
    res = await main._ingest({
        "platform": "feishu", "sender": "群成员甲", "chat": "飞书群聊",
        "content": "群里说句话", "msg_key": "fs-grp-uid-1",
        "conv_id": "oc_group_demo", "chat_type": "group",
        "sender_uid": "ou_member_jia",
    })
    mid = res["id"]
    row = db.query("SELECT sender_uid FROM messages WHERE id=?", (mid,))[0]
    assert row["sender_uid"] == "ou_member_jia"
    # 不漏到 toId（群消息不能被当成单聊目标）
    m = db.msg_to_dict(db.query("SELECT * FROM messages WHERE id=?", (mid,))[0])
    assert m["toId"] == "" and m["senderUid"] == "ou_member_jia"
    # 自动沉淀为联系人（带 open_id）
    c = db.query("SELECT ext_id FROM contacts WHERE platform='feishu' AND name='群成员甲'")
    assert c and c[0]["ext_id"] == "ou_member_jia"

    # 按消息 ID 解析：直接返回发送人 open_id，不依赖通讯录
    r = await client.get("/api/contacts/resolve",
                         params={"platform": "feishu", "name": "群成员甲", "msg_id": mid})
    data = r.json()
    assert data["ok"] is True and data["ext_id"] == "ou_member_jia"


async def test_按发言历史解析平台ID(client):
    """老消息没 msg_id 参数时，也能按发言人历史里保存的 sender_uid 解析。"""
    from app import db, main
    await main._ingest({
        "platform": "dingtalk", "sender": "群成员乙", "chat": "星辰科技",
        "content": "hi", "msg_key": "dt-grp-uid-1", "conv_id": "cid_group_demo",
        "chat_type": "group", "sender_uid": "staff_yi",
    })
    r = await client.get("/api/contacts/resolve",
                         params={"platform": "dingtalk", "name": "群成员乙"})
    data = r.json()
    assert data["ok"] is True and data["ext_id"] == "staff_yi"


async def test_群成员私聊发送走单聊接口(client, monkeypatch):
    """从群聊解析出的 open_id 走 contacts/send 时要调单聊接口（receive_id_type=open_id）。"""
    from app import main
    from app.connectors import SendResult
    called = {}

    async def fake_route(msg, text, channel=None, fault=False):
        called.update(msg)
        return SendResult(True, "飞书已受理 · message_id=om_p2p_1", channel="api",
                          platform_msg_id="om_p2p_1")

    monkeypatch.setattr(main, "route_reply", fake_route)
    r = await client.post("/api/contacts/send", json={
        "platform": "feishu", "sender": "群成员甲", "chat": "群成员甲",
        "to_id": "ou_member_jia", "text": "私聊你好",
    })
    assert r.json()["ok"] is True
    assert called["to_id"] == "ou_member_jia"
    assert called["chat_type"] == "p2p"
    assert called["conv_id"] == ""
