"""站内信回复修复 + 一键回复多人（/api/contacts/send-multi）

覆盖：
1. 高远(gary) 发给账号 1 的站内消息，收件人视角 conv_id 必须是 user:gary（对端=发件人），
   这样账号 1 才能回复；以前被写成 user:1，收件人回复时报「未能确定站内好友账号」。
2. 历史数据里已经写成 user:自己 的站内消息，账号 1 仍能凭发送人姓名找到对端并回复。
3. 账号 1 给高远发站内文件同样能定位对端。
4. 一键回复多人：同一条内容发到多个站内好友，逐个返回结果，单个失败不影响其他人。
"""
from __future__ import annotations

import pytest

from app import db


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


async def _login(client, account: str, password: str = "pass123456") -> str:
    r = await client.post("/api/auth/login", json={"account": account, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["token"]


@pytest.fixture
def people():
    db.create_user("gary", "高远", "pass123456", role="admin")
    db.create_user("1", "1", "pass123456", role="user")
    db.create_user("2", "小王", "pass123456", role="user")


# ---------------------------------------------------------------- 站内信回复
async def test_收件人视角conv_id指向发件人(client, people):
    """gary 发给 1：1 这边收到的消息 conv_id 应为 user:gary。"""
    tg = await _login(client, "gary")
    r = await client.post("/api/contacts/send", headers=_auth(tg),
                          json={"platform": "user", "sender": "1", "chat": "1", "text": "你好1"})
    assert r.status_code == 200 and r.json()["ok"] is True
    rows = db.query("SELECT * FROM messages WHERE platform='user' AND owner='1'")
    assert len(rows) == 1
    assert rows[0]["conv_id"] == "user:gary"
    assert rows[0]["sender"] == "高远"


async def test_账号1能回复高远的站内消息(client, people):
    tg = await _login(client, "gary")
    sent = await client.post("/api/contacts/send", headers=_auth(tg),
                             json={"platform": "user", "sender": "1", "chat": "1", "text": "在吗"})
    assert sent.status_code == 200

    t1 = await _login(client, "1")
    inbox = (await client.get("/api/messages", headers=_auth(t1))).json()["messages"]
    assert len(inbox) == 1
    mid = inbox[0]["id"]

    rep = await client.post(f"/api/messages/{mid}/reply", headers=_auth(t1), json={"text": "在的"})
    assert rep.status_code == 200, rep.text
    body = rep.json()
    assert body["ok"] is True and body["channel"] == "internal"

    # 高远侧收到一条来自「1」的新消息，conv_id = user:1（对端是 1）
    got = db.query("SELECT * FROM messages WHERE platform='user' AND owner='gary'"
                   " AND sender='1' AND content='在的'")
    assert len(got) == 1
    assert got[0]["conv_id"] == "user:1"
    # 1 侧当前会话追加了一条 me 气泡
    mine = db.query("SELECT * FROM thread WHERE msg_id=? AND from_side='me'"
                    " ORDER BY id DESC LIMIT 1", (mid,))
    assert mine and mine[0]["text"] == "在的" and mine[0]["send_status"] == "synced"


async def test_历史自指conv_id的站内消息仍可回复(client, people):
    """旧数据：收件人 1 收到的消息被写成 conv_id=user:1；靠发送人姓名仍能找到对端 gary。"""
    db.execute(
        "INSERT INTO messages(id,platform,msg_key,sender,chat,time,day,type,content,"
        "status,unread,pinned,muted,dedup_key,conv_id,owner,created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("legacy01", "user", None, "高远", "站内消息", "13:50", "today", "text", "1",
         "received", 0, 0, 0, "dk-legacy", "user:1", "1", 1700000000.0))
    db.execute("INSERT INTO thread(msg_id,from_side,text,time) VALUES(?,?,?,?)",
               ("legacy01", "them", "1", "13:50"))

    t1 = await _login(client, "1")
    rep = await client.post("/api/messages/legacy01/reply", headers=_auth(t1), json={"text": "收到"})
    assert rep.status_code == 200, rep.text
    assert rep.json()["ok"] is True
    got = db.query("SELECT * FROM messages WHERE platform='user' AND owner='gary'"
                   " AND content='收到' AND conv_id='user:1'")
    assert len(got) == 1


async def test_账号1给高远发站内文件(client, people):
    db.execute(
        "INSERT INTO messages(id,platform,msg_key,sender,chat,time,day,type,content,"
        "status,unread,pinned,muted,dedup_key,conv_id,owner,created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("filemsg1", "user", None, "高远", "站内消息", "13:50", "today", "text", "看文件",
         "received", 0, 0, 0, "dk-file", "user:gary", "1", 1700000000.0))
    t1 = await _login(client, "1")
    r = await client.post("/api/messages/filemsg1/send-file", headers=_auth(t1),
                          files={"file": ("测试.txt", b"hello internal", "text/plain")})
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
    got = db.query("SELECT * FROM messages WHERE platform='user' AND owner='gary' AND type='file'")
    assert len(got) == 1
    assert got[0]["conv_id"] == "user:1"
    assert "测试.txt" in got[0]["content"]


async def test_站内会话名用好友名_管理员不重复视角(client, people):
    """站内消息 chat 存对方名字（不是「站内消息」）；管理员列表只返回自己名下那份视角。"""
    tg = await _login(client, "gary")
    r = await client.post("/api/contacts/send", headers=_auth(tg),
                          json={"platform": "user", "sender": "1", "chat": "1", "text": "在吗"})
    assert r.status_code == 200
    t1 = await _login(client, "1")
    inbox1 = (await client.get("/api/messages", headers=_auth(t1))).json()["messages"]
    assert len(inbox1) == 1
    assert inbox1[0]["chat"] == "高远" and inbox1[0]["chatType"] == "p2p"
    rep = await client.post(f"/api/messages/{inbox1[0]['id']}/reply", headers=_auth(t1), json={"text": "在的"})
    assert rep.status_code == 200
    # 管理员 gary 拉列表：站内消息只有自己名下那份，chat=对方名字「1」，不会出现 1 视角那份
    gary_msgs = (await client.get("/api/messages", headers=_auth(tg))).json()["messages"]
    um = [m for m in gary_msgs if m["platform"] == "user"]
    assert len(um) == 2  # 1 发来的 + 自己发出的那份
    assert all(m["owner"] == "gary" and m["convId"] == "user:1" and m["chat"] == "1"
               and m["chatType"] == "p2p" for m in um)
    # 账号 1 再拉列表：仍然只有高远这一条站内会话
    inbox1b = (await client.get("/api/messages", headers=_auth(t1))).json()["messages"]
    assert all(m["chat"] == "高远" and m["convId"] == "user:gary" for m in inbox1b)


# ---------------------------------------------------------------- 一键回复多人
async def test_一键回复多人_全部成功(client, people):
    tg = await _login(client, "gary")
    payload = {
        "text": "下午三点开会",
        "quote_text": "会几点开？",
        "quote_from": "1",
        "targets": [
            {"platform": "user", "sender": "1", "chat": "1", "name": "1"},
            {"platform": "user", "sender": "小王", "chat": "2", "name": "小王"},
        ],
    }
    r = await client.post("/api/contacts/send-multi", headers=_auth(tg), json=payload)
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["ok"] is True and b["total"] == 2 and b["success"] == 2 and b["failed"] == 0
    assert [x["ok"] for x in b["results"]] == [True, True]
    # 两个收件人都收到了，且都带着引用快照
    for owner, sender in (("1", "高远"), ("2", "高远")):
        rows = db.query("SELECT * FROM messages WHERE platform='user' AND owner=? AND content=?",
                        (owner, "下午三点开会"))
        assert len(rows) == 1, f"{owner} 未收到"
        assert rows[0]["conv_id"] == "user:gary"
        th = db.query("SELECT * FROM thread WHERE msg_id=? AND from_side='them'", (rows[0]["id"],))
        assert th and th[0]["quote_text"] == "会几点开？" and th[0]["quote_from"] == "1"


async def test_一键回复多人_单个失败不影响其余(client, people):
    tg = await _login(client, "gary")
    payload = {
        "text": "通知内容",
        "targets": [
            {"platform": "user", "sender": "1", "chat": "1", "name": "1"},
            {"platform": "user", "sender": "不存在", "chat": "nobody", "name": "不存在"},
            {"platform": "user", "sender": "小王", "chat": "2", "name": "小王"},
        ],
    }
    r = await client.post("/api/contacts/send-multi", headers=_auth(tg), json=payload)
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["total"] == 3 and b["success"] == 2 and b["failed"] == 1
    assert b["ok"] is False
    failed = [x for x in b["results"] if not x["ok"]]
    assert len(failed) == 1 and failed[0]["name"] == "不存在"
    assert "不存在" in failed[0]["reason"]


async def test_一键回复多人_重复目标只发一次(client, people):
    tg = await _login(client, "gary")
    payload = {
        "text": "只发一次",
        "targets": [
            {"platform": "user", "sender": "1", "chat": "1", "name": "1"},
            {"platform": "user", "sender": "1", "chat": "1", "name": "1"},
        ],
    }
    r = await client.post("/api/contacts/send-multi", headers=_auth(tg), json=payload)
    b = r.json()
    assert b["total"] == 2 and b["success"] == 1 and b["failed"] == 1
    rows = db.query("SELECT * FROM messages WHERE platform='user' AND owner='1' AND content='只发一次'")
    assert len(rows) == 1


async def test_一键回复多人_空内容或空目标被拒(client, people):
    tg = await _login(client, "gary")
    r1 = await client.post("/api/contacts/send-multi", headers=_auth(tg),
                           json={"text": "  ", "targets": [{"platform": "user", "chat": "1"}]})
    assert r1.status_code == 400
    r2 = await client.post("/api/contacts/send-multi", headers=_auth(tg),
                           json={"text": "hi", "targets": []})
    assert r2.status_code == 400
