"""test_outbox.py — 可靠投递：入队 / 退避重投 / 死信 / 人工重放

对应「全通道失败也不丢消息」这条高可用承诺。
状态机：pending → sending → sent ／ pending(退避) ／ dead(超过上限)
"""
from __future__ import annotations

import time

import pytest

from app import db, outbox


def _msg(**kw):
    base = {"id": "m-test01", "platform": "dingtalk", "sender": "张三",
            "chat": "项目群", "convId": "cid-1", "to_id": "", "owner": "gary"}
    base.update(kw)
    return base


# ---------------------------------------------------------------- 入队
def test_入队返回自增ID():
    oid = outbox.enqueue(_msg(), "补发内容", "接口 503")
    assert oid > 0


def test_入队后状态为pending():
    oid = outbox.enqueue(_msg(), "内容", "err")
    row = db.query("SELECT * FROM outbox WHERE id=?", (oid,))[0]
    assert row["status"] == "pending"
    assert row["attempts"] == 0


def test_入队保留完整发送上下文():
    oid = outbox.enqueue(_msg(to_id="user-9"), "内容", "err")
    row = db.query("SELECT * FROM outbox WHERE id=?", (oid,))[0]
    import json
    payload = json.loads(row["payload"])
    assert payload["to_id"] == "user-9"
    assert payload["conv_id"] == "cid-1"
    assert payload["platform"] == "dingtalk"


def test_入队写一条高可用事件():
    outbox.enqueue(_msg(), "内容", "全部通道失败")
    rows = db.query("SELECT * FROM ha_events WHERE kind='outbox_enqueue'")
    assert len(rows) == 1


def test_错误信息被截断到500字以内():
    oid = outbox.enqueue(_msg(), "内容", "错" * 2000)
    row = db.query("SELECT last_error FROM outbox WHERE id=?", (oid,))[0]
    assert len(row["last_error"]) <= 500


# ---------------------------------------------------------------- 取到期任务
def test_取到期的待投递记录():
    oid = outbox.enqueue(_msg(), "内容", "err")
    db.execute("UPDATE outbox SET next_at=? WHERE id=?", (time.time() - 1, oid))
    got = outbox.claim_due()
    assert len(got) == 1
    assert got[0]["id"] == oid


def test_取出后状态置为sending():
    oid = outbox.enqueue(_msg(), "内容", "err")
    db.execute("UPDATE outbox SET next_at=? WHERE id=?", (time.time() - 1, oid))
    outbox.claim_due()
    row = db.query("SELECT status FROM outbox WHERE id=?", (oid,))[0]
    assert row["status"] == "sending"


def test_未到期的记录不会被取走():
    oid = outbox.enqueue(_msg(), "内容", "err")
    db.execute("UPDATE outbox SET next_at=? WHERE id=?", (time.time() + 3600, oid))
    assert outbox.claim_due() == []


def test_批量取受limit限制():
    for i in range(5):
        oid = outbox.enqueue(_msg(id=f"m-{i}"), f"内容{i}", "err")
        db.execute("UPDATE outbox SET next_at=? WHERE id=?", (time.time() - 1, oid))
    assert len(outbox.claim_due(limit=2)) == 2


# ---------------------------------------------------------------- 成功 / 失败退避
def test_重投成功后标记sent():
    oid = outbox.enqueue(_msg(), "内容", "err")
    outbox.mark_sent(oid)
    row = db.query("SELECT status FROM outbox WHERE id=?", (oid,))[0]
    assert row["status"] == "sent"


def test_首次失败按10秒退避():
    oid = outbox.enqueue(_msg(), "内容", "err")
    before = time.time()
    status = outbox.mark_failed(oid, 0, "仍然 503")
    row = db.query("SELECT * FROM outbox WHERE id=?", (oid,))[0]
    assert status == "pending"
    assert row["status"] == "pending"
    assert row["attempts"] == 1
    assert row["next_at"] >= before + outbox.BASE_BACKOFF - 1


def test_退避时间指数增长():
    oid = outbox.enqueue(_msg(), "内容", "err")
    outbox.mark_failed(oid, 0, "e")           # attempts=1 → 10s
    r1 = db.query("SELECT next_at FROM outbox WHERE id=?", (oid,))[0]["next_at"]
    outbox.mark_failed(oid, 1, "e")           # attempts=2 → 20s
    r2 = db.query("SELECT next_at FROM outbox WHERE id=?", (oid,))[0]["next_at"]
    assert r2 - r1 > 8


def test_退避封顶300秒():
    oid = outbox.enqueue(_msg(), "内容", "err")
    now = time.time()
    outbox.mark_failed(oid, 4, "e")           # attempts=5 → 10*2^4=160
    r = db.query("SELECT next_at FROM outbox WHERE id=?", (oid,))[0]["next_at"]
    assert r - now <= 301


def test_超过上限转死信():
    oid = outbox.enqueue(_msg(), "内容", "err")
    status = outbox.mark_failed(oid, outbox.MAX_ATTEMPTS - 1, "还是失败")
    row = db.query("SELECT status FROM outbox WHERE id=?", (oid,))[0]
    assert status == "dead"
    assert row["status"] == "dead"


def test_转死信写一条事件():
    oid = outbox.enqueue(_msg(), "内容", "err")
    outbox.mark_failed(oid, outbox.MAX_ATTEMPTS - 1, "失败")
    rows = db.query("SELECT * FROM ha_events WHERE kind='outbox_dead'")
    assert len(rows) == 1


# ---------------------------------------------------------------- 人工干预
def test_人工重放重置为pending():
    oid = outbox.enqueue(_msg(), "内容", "err")
    outbox.mark_failed(oid, 5, "e")           # 已 dead
    assert outbox.retry(oid) is True
    row = db.query("SELECT status,attempts FROM outbox WHERE id=?", (oid,))[0]
    assert row["status"] == "pending"
    assert row["attempts"] == 0


def test_重放不存在的记录返回False():
    assert outbox.retry(999999) is False


def test_人工标记死信():
    oid = outbox.enqueue(_msg(), "内容", "err")
    assert outbox.drop(oid) is True
    row = db.query("SELECT status FROM outbox WHERE id=?", (oid,))[0]
    assert row["status"] == "dead"


def test_标记不存在的记录返回False():
    assert outbox.drop(999999) is False


# ---------------------------------------------------------------- 统计与列表
def test_统计各状态数量():
    a = outbox.enqueue(_msg(id="m-a"), "a", "e")
    b = outbox.enqueue(_msg(id="m-b"), "b", "e")
    outbox.mark_sent(a)
    outbox.mark_failed(b, outbox.MAX_ATTEMPTS - 1, "e")
    s = outbox.stats()
    assert s["sent"] == 1
    assert s["dead"] == 1
    assert s["total"] == 2


def test_列表只暴露展示字段():
    outbox.enqueue(_msg(), "内容", "err")
    items = outbox.list_items()
    assert len(items) == 1
    assert set(items[0].keys()) == {
        "id", "msgId", "platform", "text", "status", "attempts",
        "nextAt", "lastError", "createdAt"}


def test_按状态过滤():
    a = outbox.enqueue(_msg(id="m-a"), "a", "e")
    outbox.enqueue(_msg(id="m-b"), "b", "e")
    outbox.mark_sent(a)
    assert len(outbox.list_items(status="sent")) == 1
    assert len(outbox.list_items(status="pending")) == 1
