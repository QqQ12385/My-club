"""test_api.py — HTTP 接口层：对外契约、探针、高可用面板、入站签名

这一组用例直接产出「接口可调用证据」：根路径数量 + 每个关键接口的状态码与结构。
"""
from __future__ import annotations

import pytest

from app import db, outbox, send_router


# ---------------------------------------------------------------- 探针
async def test_存活探针(client):
    r = await client.get("/api/health/live")
    assert r.status_code == 200
    assert r.json()["ok"] is True


async def test_就绪探针(client):
    r = await client.get("/api/health/ready")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["checks"]["db"] is True
    assert body["checks"]["db_write"] is True


async def test_总健康接口(client):
    r = await client.get("/api/health")
    assert r.status_code == 200
    assert "time" in r.json()


# ---------------------------------------------------------------- 高可用面板
async def test_高可用状态结构完整(client):
    r = await client.get("/api/ha/status")
    assert r.status_code == 200
    b = r.json()
    for k in ("ok", "uptimeSeconds", "openBreakers", "degraded",
              "channels", "outbox", "mqtt", "db", "events", "params"):
        assert k in b, f"高可用面板缺少字段 {k}"
    assert b["ok"] is True


async def test_高可用面板暴露调参项(client):
    b = (await client.get("/api/ha/status")).json()
    for k in ("failThreshold", "openSeconds", "retries", "timeout",
              "concurrency", "rate"):
        assert k in b["params"]


async def test_数据库完整性检查通过(client):
    b = (await client.get("/api/ha/status")).json()
    assert b["db"]["integrity"] is True
    assert b["db"]["wal"] is True


async def test_复位熔断器(client):
    r = await client.post("/api/ha/reset")
    assert r.status_code == 200
    assert r.json()["ok"] is True


async def test_指标接口是Prometheus格式(client):
    r = await client.get("/api/metrics")
    assert r.status_code == 200
    assert "umc_breaker_state" in r.text
    assert "umc_uptime_seconds" in r.text


# ---------------------------------------------------------------- 消息接口
async def test_空库返回空列表(client):
    b = (await client.get("/api/messages")).json()
    assert b["messages"] == []
    assert b["total"] == 0


async def test_能读到落库消息(client, seed_msg):
    seed_msg(content="测试正文")
    b = (await client.get("/api/messages")).json()
    assert b["total"] == 1
    assert b["messages"][0]["content"] == "测试正文"
    assert b["messages"][0]["platform"] == "dingtalk"


async def test_按平台过滤(client, seed_msg):
    seed_msg(platform="dingtalk", content="钉钉消息")
    seed_msg(platform="feishu", content="飞书消息")
    b = (await client.get("/api/messages?platform=feishu")).json()
    assert b["total"] == 1
    assert b["messages"][0]["platform"] == "feishu"


async def test_关键字搜索(client, seed_msg):
    seed_msg(content="会议室改到三楼")
    seed_msg(content="今天天气不错")
    b = (await client.get("/api/messages?keyword=会议室")).json()
    assert b["total"] == 1


async def test_未读过滤(client, seed_msg):
    seed_msg(content="未读消息")
    b = (await client.get("/api/messages?status=unread")).json()
    assert b["total"] == 1


async def test_会话详情(client, seed_msg):
    mid = seed_msg(content="上下文")
    r = await client.get(f"/api/messages/{mid}/thread")
    assert r.status_code == 200
    rows = r.json()
    assert len(rows) == 1
    assert rows[0]["from"] == "them"


# ---------------------------------------------------------------- 撤回 / 删除
async def test_撤回保留记录并改类型(client, seed_msg):
    mid = seed_msg(content="这句话要撤回")
    r = await client.post(f"/api/messages/{mid}/recall")
    assert r.status_code == 200 and r.json()["ok"] is True
    row = db.query("SELECT type,content FROM messages WHERE id=?", (mid,))[0]
    assert row["type"] == "recall"
    assert "已撤回" in row["content"]


async def test_重复撤回幂等(client, seed_msg):
    mid = seed_msg()
    await client.post(f"/api/messages/{mid}/recall")
    r = await client.post(f"/api/messages/{mid}/recall")
    assert r.json().get("already") is True


async def test_撤回不存在的消息返回404(client):
    r = await client.post("/api/messages/m-not-exist/recall")
    assert r.status_code == 404


async def test_删除消息级联清理(client, seed_msg):
    mid = seed_msg()
    r = await client.delete(f"/api/messages/{mid}")
    assert r.status_code == 200
    assert db.query("SELECT 1 FROM messages WHERE id=?", (mid,)) == []
    assert db.query("SELECT 1 FROM thread WHERE msg_id=?", (mid,)) == []
    assert db.query("SELECT 1 FROM traces WHERE msg_id=?", (mid,)) == []


# ---------------------------------------------------------------- 回复闭环
async def test_回复不存在的消息返回404(client):
    r = await client.post("/api/messages/m-it-does-not-exist/reply",
                          json={"text": "hi"})
    assert r.status_code == 404


async def test_回复成功状态回流为replied(client, seed_msg, monkeypatch):
    async def fake_send(channel, msg, text):
        return True, "ok"

    monkeypatch.setattr(send_router, "_send_via", fake_send)
    monkeypatch.setattr(send_router, "_channel_ready", lambda *a, **k: True)

    mid = seed_msg(content="请回复我")
    r = await client.post(f"/api/messages/{mid}/reply", json={"text": "收到"})
    assert r.status_code == 200
    b = r.json()
    assert b["ok"] is True
    assert b["status"] == "replied"
    row = db.query("SELECT status FROM messages WHERE id=?", (mid,))[0]
    assert row["status"] == "replied"


async def test_回复失败状态标为failed(client, seed_msg, monkeypatch):
    async def fake_send(channel, msg, text):
        return False, "接口 401 无权限"

    monkeypatch.setattr(send_router, "_send_via", fake_send)
    monkeypatch.setattr(send_router, "_channel_ready", lambda *a, **k: True)

    mid = seed_msg()
    b = (await client.post(f"/api/messages/{mid}/reply", json={"text": "x"})).json()
    assert b["ok"] is False
    row = db.query("SELECT status FROM messages WHERE id=?", (mid,))[0]
    assert row["status"] == "failed"


async def test_回复后会话里多一条me气泡(client, seed_msg, monkeypatch):
    async def fake_send(channel, msg, text):
        return True, "ok"

    monkeypatch.setattr(send_router, "_send_via", fake_send)
    monkeypatch.setattr(send_router, "_channel_ready", lambda *a, **k: True)

    mid = seed_msg()
    await client.post(f"/api/messages/{mid}/reply", json={"text": "回一句"})
    rows = db.query("SELECT from_side,text FROM thread WHERE msg_id=? ORDER BY id", (mid,))
    assert len(rows) == 2
    assert rows[1]["from_side"] == "me"
    assert rows[1]["text"] == "回一句"


# ---------------------------------------------------------------- Outbox 接口
async def test_队列接口返回统计与条目(client):
    outbox.enqueue({"id": "m-q1", "platform": "dingtalk", "sender": "张三"}, "内容", "err")
    b = (await client.get("/api/outbox")).json()
    assert b["stats"]["pending"] == 1
    assert len(b["items"]) == 1


async def test_重放队列记录(client):
    oid = outbox.enqueue({"id": "m-q2", "platform": "dingtalk"}, "内容", "err")
    r = await client.post(f"/api/outbox/{oid}/retry")
    assert r.status_code == 200 and r.json()["ok"] is True


async def test_重放不存在记录返回404(client):
    r = await client.post("/api/outbox/999999/retry")
    assert r.status_code == 404


async def test_丢弃队列记录(client):
    oid = outbox.enqueue({"id": "m-q3", "platform": "dingtalk"}, "内容", "err")
    r = await client.post(f"/api/outbox/{oid}/drop")
    assert r.status_code == 200


# ---------------------------------------------------------------- 入站签名
async def test_入站缺签名被拒(client):
    r = await client.post("/api/ingest/wechat", json={"content": "hi"})
    assert r.status_code == 401
    assert "签名" in r.text


async def test_入站密钥接口只回掩码(client):
    b = (await client.get("/api/ingest/wechat/secret")).json()
    assert "masked" in b
    assert "algorithm" in b


# ---------------------------------------------------------------- 应用与路由清单
async def test_应用列表可读(client, monkeypatch):
    import app.main as m
    monkeypatch.setattr(m, "_stream_runtime", lambda k: False)
    r = await client.get("/api/apps")
    assert r.status_code == 200


async def test_接口数量可作为证据(client):
    """赛题材料里「接口清单数量」的直接证据：OpenAPI 里的路径数与操作数。"""
    b = (await client.get("/openapi.json")).json()
    paths = b["paths"]
    ops = sum(1 for p in paths.values()
              for m in p if m in ("get", "post", "put", "patch", "delete"))
    assert len(paths) >= 55, f"路径只有 {len(paths)} 条"
    assert ops >= 60, f"操作只有 {ops} 个"
    print(f"\n[接口证据] {len(paths)} 条路径 / {ops} 个操作")


async def test_关键能力都在OpenAPI里(client):
    paths = (await client.get("/openapi.json")).json()["paths"]
    for must in ("/api/messages", "/api/contacts/send", "/api/ha/status",
                 "/api/outbox", "/api/metrics", "/api/ingest/wechat"):
        assert must in paths, f"OpenAPI 缺少 {must}"
