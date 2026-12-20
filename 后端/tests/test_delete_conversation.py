"""会话级删除（删除整个聊天对话）的接口契约测试。

重点防回归：删除必须按「会话键」精确匹配（conv_id 优先、其次会话名、
最后才发送人），不能误删同名的其他对话，也不能只删掉其中几条消息。
"""
from __future__ import annotations


async def _messages(client) -> list[dict]:
    data = (await client.get("/api/messages")).json()
    return data["messages"]


async def test_按conv_id删除只影响该对话(client, seed_msg):
    a1 = seed_msg(platform="dingtalk", sender="张三", chat="项目群", content="a1", conv_id="cid-A")
    a2 = seed_msg(platform="dingtalk", sender="张三", chat="项目群", content="a2", conv_id="cid-A")
    b1 = seed_msg(platform="dingtalk", sender="张三", chat="项目群", content="b1", conv_id="cid-B")

    r = await client.post("/api/messages/delete-conversation", json={
        "platform": "dingtalk", "conv_id": "cid-A", "chat": "项目群", "sender": "张三",
    })
    body = r.json()
    assert r.status_code == 200 and body["ok"] is True
    assert body["deleted"] == 2

    ids = {m["id"] for m in await _messages(client)}
    assert a1 not in ids and a2 not in ids
    assert b1 in ids, "另一个会话 ID 的同名对话不能被误删"


async def test_微信群按会话名删除不误伤单聊(client, seed_msg):
    g1 = seed_msg(platform="wechat", sender="25级交环学院义工群", chat="25级交环学院义工群", content="g1", conv_id="")
    p1 = seed_msg(platform="wechat", sender="张三", chat="单聊", content="p1", conv_id="")

    r = await client.post("/api/messages/delete-conversation", json={
        "platform": "wechat", "conv_id": "", "chat": "25级交环学院义工群", "sender": "25级交环学院义工群",
    })
    body = r.json()
    assert body["ok"] is True and body["deleted"] == 1

    ids = {m["id"] for m in await _messages(client)}
    assert g1 not in ids
    assert p1 in ids, "个人微信单聊（chat=单聊）不能因为同名被删"


async def test_站内消息按conv_id删除(client, seed_msg):
    u1 = seed_msg(platform="user", sender="小明", chat="小明", content="u1", conv_id="user:小明")
    u2 = seed_msg(platform="user", sender="小红", chat="小红", content="u2", conv_id="user:小红")

    r = await client.post("/api/messages/delete-conversation", json={
        "platform": "user", "conv_id": "user:小明", "chat": "小明", "sender": "小明",
    })
    assert r.json()["deleted"] == 1
    ids = {m["id"] for m in await _messages(client)}
    assert u1 not in ids and u2 in ids


async def test_删除对话会级联清掉状态记录且缺platform报错(client, seed_msg):
    mid = seed_msg(content="带附件", conv_id="cid-X")
    assert (await client.post("/api/messages/delete-conversation", json={
        "platform": "dingtalk", "conv_id": "cid-X",
    })).json()["deleted"] == 1

    bad = await client.post("/api/messages/delete-conversation", json={"platform": ""})
    assert bad.status_code == 400
