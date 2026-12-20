"""验证「已读 / 未读」双向落库：只改本地 unread 标志，不发送任何消息。

用站内消息（platform=user）做样本，最后恢复成原值。
"""
import json
import urllib.request


def call(path, body):
    req = urllib.request.Request(
        "http://127.0.0.1:8080" + path,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req) as r:
        return json.loads(r.read().decode())


msgs = json.load(urllib.request.urlopen("http://127.0.0.1:8080/api/messages?limit=500"))["messages"]
sample = [m for m in msgs if m.get("platform") == "user"][:1]
if not sample:
    # 首页 200 条被微信刷屏，直接查库拿一条站内消息（只读）
    import sqlite3
    c = sqlite3.connect("file:app/unified_msg.db?mode=ro", uri=True)
    row = c.execute("SELECT id, unread FROM messages WHERE platform='user' LIMIT 1").fetchone()
    if not row:
        print("没有站内消息样本，跳过")
        raise SystemExit
    sample = [{"id": row[0], "unread": bool(row[1])}]
mid = sample[0]["id"]
before = sample[0]["unread"]
print("样本:", mid, "原始 unread =", before)

r1 = call("/api/messages/read", {"ids": [mid], "unread": True})
print("标为未读 ->", r1)
r2 = call("/api/messages/read", {"ids": [mid], "unread": False})
print("标为已读 ->", r2)
r3 = call("/api/messages/read", {"ids": [mid], "unread": bool(before)})
print("恢复原状 ->", r3)

after = [m for m in json.load(urllib.request.urlopen("http://127.0.0.1:8080/api/messages?limit=500"))["messages"]
         if m["id"] == mid]
print("最终 unread =", after[0]["unread"] if after else "?")
print("字段名 updated 是否存在:", "updated" in r1)
