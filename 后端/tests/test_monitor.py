"""运行监控 / 投递留痕 的接口契约测试。

老师给别的同学的评语里有一条：「状态回流以平台返回码或真实键鼠注入结果判定，不伪造回执」。
这组用例锁住的就是这件事——界面上的每一行投递记录，都必须来自一次真实调用留下的数据，
而不是页面自己拼一句「已发送」。
"""
from __future__ import annotations


async def test_运行监控接口给出熔断与队列(client):
    r = await client.get("/api/ha/status")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    for k in ("uptimeSeconds", "openBreakers", "degraded", "channels", "outbox", "params"):
        assert k in body, f"监控页依赖字段缺失：{k}"
    assert set(body["outbox"]) >= {"pending", "sent", "dead"}


async def test_监控页能复位熔断器(client):
    r = await client.post("/api/ha/reset")
    assert r.status_code == 200
    assert r.json()["ok"] is True


async def test_最近投递留痕结构完整(client):
    r = await client.get("/api/attempts/recent?limit=5")
    assert r.status_code == 200
    d = r.json()
    assert "items" in d and "summary" in d
    assert d["summary"]["total"] == len(d["items"])
    for it in d["items"]:
        # 逐跳展示需要的字段一个都不能少
        for k in ("msg_id", "platform", "channel", "chain_index", "ok", "skipped",
                  "latency_ms", "reason", "ts"):
            assert k in it, f"留痕字段缺失：{k}"


async def test_发送成功后留痕可逐跳查询(client, seed_msg, no_send):
    """真发一次（打桩，不出网）→ 该消息的投递链路必须查得到，且带真实通道名。"""
    mid = seed_msg(platform="dingtalk", content="投递留痕")
    r = await client.post(f"/api/messages/{mid}/reply", json={"text": "收到"})
    assert r.status_code == 200
    assert r.json().get("ok") is True

    a = await client.get(f"/api/messages/{mid}/attempts")
    assert a.status_code == 200
    rows = a.json()["attempts"]
    assert rows, "发送成功后必须留下投递记录"
    assert any(x["channel"] for x in rows)
    assert any(x["ok"] for x in rows)

    recent = (await client.get("/api/attempts/recent?limit=20")).json()
    assert any(x["msg_id"] == mid for x in recent["items"]), "监控页的留痕流应包含这条"


async def test_未配置通道被标为跳过而不是失败(client, seed_msg, monkeypatch):
    """没配置的通道要记「跳过」，不能记「失败」——否则健康评分被凭空拉低，属于伪造数据。"""
    from app import send_router

    monkeypatch.setattr(send_router, "_channel_ready", lambda p, c, m: False)
    mid = seed_msg(platform="feishu", content="跳过留痕")
    await client.post(f"/api/messages/{mid}/reply", json={"text": "在"})

    rows = (await client.get(f"/api/messages/{mid}/attempts")).json()["attempts"]
    assert rows
    assert all(x["skipped"] for x in rows)
    assert all(not x["ok"] for x in rows)


async def test_成功率按真实留痕计算而不是写死100(client):
    """应用卡片的成功率曾经是 DB 里写死的 100%。现在必须来自近 24 小时的 send_attempts。"""
    from app import db
    from app.main import _real_success_rate

    assert _real_success_rate("dingtalk") == ("—", 0), "一次都没调用过时必须显示无数据"

    db.add_attempt("m-x", "dingtalk", "api", 1, 0, True, 120, "processQueryKey=abc")
    db.add_attempt("m-x", "dingtalk", "api", 1, 0, False, 90, "超时")
    assert _real_success_rate("dingtalk") == ("50.0%", 2)

    # 被熔断/未配置跳过的样本不进分母，否则成功率被凭空拉低
    db.add_attempt("m-y", "dingtalk", "webhook", 0, 1, False, 0, "未配置", skipped=True)
    assert _real_success_rate("dingtalk") == ("50.0%", 2)


async def test_成功率只看最近24小时(client):
    """昨天的失败不该背到今天：24 小时窗口外的记录不计入。"""
    import time

    from app import db
    from app.main import _real_success_rate

    old_ts = time.time() - 25 * 3600
    db.execute(
        "INSERT INTO send_attempts(msg_id,platform,channel,attempt,chain_index,ok,skipped,"
        "latency_ms,reason,ts) VALUES(?,?,?,?,?,?,?,?,?,?)",
        ("m-old", "feishu", "api", 1, 0, 0, 0, 80, "昨天的失败", old_ts))
    assert _real_success_rate("feishu") == ("—", 0), "24 小时外的记录不应计入"

    db.add_attempt("m-new", "feishu", "api", 1, 0, True, 70, "message_id=om_1")
    assert _real_success_rate("feishu") == ("100.0%", 1)


async def test_发送留痕不会被一键清空记录连带删掉(client, seed_msg, no_send):
    """send_attempts 是只增不减的审计表：清空聊天记录不能顺手把发送证据也删了。"""
    mid = seed_msg(platform="dingtalk", content="清空后仍可查")
    await client.post(f"/api/messages/{mid}/reply", json={"text": "好"})
    before = len((await client.get("/api/attempts/recent?limit=50")).json()["items"])
    assert before > 0

    await client.post("/api/messages/clear")
    after = (await client.get("/api/attempts/recent?limit=50")).json()["items"]
    assert len(after) == before, "清空聊天记录不应删除投递留痕"
