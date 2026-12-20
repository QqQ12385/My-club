"""批量已读 / 待办回流 / 批量删除 / 引用回复 / 撤回留痕 的接口契约测试。

这些能力全是「页面上一眼能看到」的功能，最容易被评委当场点一遍，
所以必须有断言锁住：接口改了、字段名改了，测试先红。
"""
from __future__ import annotations

import pytest


async def _rows(client) -> dict:
    data = (await client.get("/api/messages")).json()
    return {m["id"]: m for m in data["messages"]}


async def test_批量已读只改动传入的id(client, seed_msg):
    a = seed_msg(content="甲")
    b = seed_msg(content="乙")
    r = await client.post("/api/messages/read", json={"ids": [a]})
    assert r.status_code == 200
    assert r.json()["updated"] == 1
    rows = await _rows(client)
    assert rows[a]["unread"] is False
    assert rows[b]["unread"] is True      # 没选中的不受影响


async def test_一键全部已读(client, seed_msg):
    seed_msg(content="甲")
    seed_msg(content="乙")
    r = await client.post("/api/messages/read", json={"all": True})
    assert r.json()["updated"] == 2
    assert all(not m["unread"] for m in (await _rows(client)).values())


async def test_已读可以重新标为未读(client, seed_msg):
    mid = seed_msg(content="丙")
    await client.post("/api/messages/read", json={"ids": [mid]})
    assert (await _rows(client))[mid]["unread"] is False
    r = await client.post("/api/messages/read", json={"ids": [mid], "unread": True})
    assert r.json()["unread"] is True
    assert (await _rows(client))[mid]["unread"] is True


async def test_待办完成后状态回流_且能退回未办(client, seed_msg):
    mid = seed_msg(content="丁")
    before = (await _rows(client))[mid]
    assert before["todoDone"] is False

    r = await client.post("/api/messages/todo", json={"ids": [mid], "done": True})
    assert r.json()["updated"] == 1
    after = (await _rows(client))[mid]
    assert after["todoDone"] is True
    assert after["status"] == "synced"          # 已办 → 状态回流到已同步

    r2 = await client.post("/api/messages/todo", json={"ids": [mid], "done": False})
    assert r2.json()["done"] is False
    back = (await _rows(client))[mid]
    assert back["todoDone"] is False
    assert back["status"] == "received"         # 重开 → 还原成待处理，不留矛盾态


async def test_批量删除级联带走会话与状态记录(client, seed_msg):
    mids = [seed_msg(content=f"删{i}") for i in range(3)]
    r = await client.post("/api/messages/batch-delete", json={"ids": mids[:2]})
    assert r.json()["deleted"] == 2
    left = await _rows(client)
    assert list(left.keys()) == [mids[2]]
    # 级联：被删消息的会话记录也应为空
    thread = (await client.get(f"/api/messages/{mids[0]}/thread")).json()
    assert thread == []


async def test_引用回复把被引用内容存成快照(client, seed_msg, no_send):
    mid = seed_msg(content="原始问题：合同第二页要改")
    r = await client.post(f"/api/messages/{mid}/reply", json={
        "text": "好的，我改完发你",
        "quote_text": "原始问题：合同第二页要改",
        "quote_from": "张三",
    })
    assert r.json()["ok"] is True
    thread = (await client.get(f"/api/messages/{mid}/thread")).json()
    mine = [x for x in thread if x["from"] == "me"]
    assert mine, "回复应写入一条 me 气泡"
    assert mine[-1]["quoteText"] == "原始问题：合同第二页要改"
    assert mine[-1]["quoteFrom"] == "张三"
    assert mine[-1]["text"] == "好的，我改完发你"   # 正文不被引用污染


async def test_不引用时不留空引用字段(client, seed_msg, no_send):
    mid = seed_msg(content="普通消息")
    await client.post(f"/api/messages/{mid}/reply", json={"text": "直接回"})
    thread = (await client.get(f"/api/messages/{mid}/thread")).json()
    mine = [x for x in thread if x["from"] == "me"][-1]
    assert "quoteText" not in mine


async def test_撤回后气泡置灰但内容不物理删除(client, seed_msg, no_send):
    mid = seed_msg(content="要撤回的")
    await client.post(f"/api/messages/{mid}/reply", json={"text": "我发出去的内容"})
    r = await client.post(f"/api/messages/{mid}/recall")
    assert r.json()["ok"] is True

    thread = (await client.get(f"/api/messages/{mid}/thread")).json()
    mine = [x for x in thread if x["from"] == "me"]
    assert mine[-1].get("recalled") is True
    assert mine[-1]["text"] == "我发出去的内容"    # 留痕可追溯，不是删库


async def test_空ids被拒绝而不是静默成功(client):
    r = await client.post("/api/messages/read", json={"ids": []})
    assert r.status_code == 400
    r2 = await client.post("/api/messages/batch-delete", json={"ids": []})
    assert r2.status_code == 400
    r3 = await client.post("/api/messages/todo", json={"ids": []})
    assert r3.status_code == 400


async def test_ai摘要接口可用(client, seed_msg):
    seed_msg(platform="dingtalk", content="【待办】周五交报销单")
    r = await client.get("/api/ai/summary")
    assert r.status_code == 200
    body = r.json()
    assert isinstance(body.get("summary"), str)
    assert body["summary"].strip()
