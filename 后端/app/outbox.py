"""outbox.py — 可靠投递（Transactional Outbox 思路的轻量实现）

为什么需要它：
    主备通道都失败时，如果只返回一句 {"ok": false}，这条回复就永久丢了。
    Outbox 把「要发的内容」先落库，再由后台按指数退避重投；
    重投到上限仍失败才进 dead（死信），可在界面上人工重放或丢弃。

状态机：
    pending --claim--> sending --成功--> sent
                             --失败--> pending(下次重试时间后移) / dead(超过上限)

设计取舍：
    本项目是 SQLite 单机部署，没有引入 Kafka/RabbitMQ，用一张 outbox 表 + 后台 worker
    就得到了「至少一次」投递语义；发送侧用 (msg_id, text) 幂等键去重，避免重复推送。
"""
from __future__ import annotations

import json
import time

from . import db

MAX_ATTEMPTS = 6
BASE_BACKOFF = 10.0      # 10s → 20 → 40 → 80 → 160 → 300（封顶）


def enqueue(msg: dict, text: str, error: str = "") -> int:
    """把发送失败的回复落库，等待后台重投。返回 outbox 行 id。"""
    payload = {
        "id": msg.get("id") or "",
        "platform": msg.get("platform") or "",
        "sender": msg.get("sender") or "",
        "chat": msg.get("chat") or "",
        "conv_id": msg.get("convId") or msg.get("conv_id") or "",
        "to_id": msg.get("to_id") or msg.get("toId") or "",
        "owner": msg.get("owner") or "gary",
    }
    now = time.time()
    db.execute(
        "INSERT INTO outbox(msg_id,platform,payload,text,status,attempts,next_at,last_error,"
        "created_at,updated_at) VALUES(?,?,?,?, 'pending',0,?,?,?,?)",
        (payload["id"], payload["platform"], json.dumps(payload, ensure_ascii=False),
         text, now, (error or "")[:500], now, now))
    rows = db.query("SELECT id FROM outbox ORDER BY id DESC LIMIT 1")
    oid = rows[0]["id"] if rows else 0
    db.ha_event("outbox_enqueue", f"outbox:{oid}",
                f"全部通道失败，已入可靠投递队列：{error[:120]}")
    _count()
    return oid


def _count() -> None:
    try:
        from . import resilience
        n = db.query("SELECT COUNT(*) AS n FROM outbox WHERE status IN ('pending','sending')")[0]["n"]
        resilience.incr("outbox_pending", str(n))
    except Exception:
        pass


def claim_due(limit: int = 5) -> list[dict]:
    """取到期且未投递的记录并标记为 sending（单实例下无需分布式锁）。"""
    now = time.time()
    rows = db.query(
        "SELECT * FROM outbox WHERE status='pending' AND next_at<=? ORDER BY next_at LIMIT ?",
        (now, limit))
    out = []
    for r in rows:
        db.execute("UPDATE outbox SET status='sending', updated_at=? WHERE id=?", (now, r["id"]))
        out.append(dict(r))
    return out


def mark_sent(oid: int) -> None:
    db.execute("UPDATE outbox SET status='sent', updated_at=? WHERE id=?",
               (time.time(), oid))
    db.ha_event("outbox_sent", f"outbox:{oid}", "重投成功")


def mark_failed(oid: int, attempts: int, error: str) -> str:
    attempts += 1
    if attempts >= MAX_ATTEMPTS:
        db.execute("UPDATE outbox SET status='dead', attempts=?, last_error=?, updated_at=?"
                   " WHERE id=?", (attempts, (error or "")[:500], time.time(), oid))
        db.ha_event("outbox_dead", f"outbox:{oid}",
                    f"重投 {attempts} 次仍失败，转死信：{error[:120]}")
        return "dead"
    delay = min(BASE_BACKOFF * (2 ** (attempts - 1)), 300.0)
    db.execute("UPDATE outbox SET status='pending', attempts=?, last_error=?, next_at=?,"
               " updated_at=? WHERE id=?",
               (attempts, (error or "")[:500], time.time() + delay, time.time(), oid))
    return "pending"


def list_items(status: str = "", limit: int = 50) -> list[dict]:
    if status:
        rows = db.query("SELECT * FROM outbox WHERE status=? ORDER BY id DESC LIMIT ?",
                        (status, limit))
    else:
        rows = db.query("SELECT * FROM outbox ORDER BY id DESC LIMIT ?", (limit,))
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["payload"] = json.loads(d["payload"])
        except Exception:
            pass
        # 只回展示需要的字段，避免把整段上下文塞给前端
        out.append({
            "id": d["id"], "msgId": d["msg_id"], "platform": d["platform"],
            "text": d["text"], "status": d["status"], "attempts": d["attempts"],
            "nextAt": d["next_at"], "lastError": d["last_error"],
            "createdAt": d["created_at"],
        })
    return out


def retry(oid: int) -> bool:
    rows = db.query("SELECT id FROM outbox WHERE id=?", (oid,))
    if not rows:
        return False
    db.execute("UPDATE outbox SET status='pending', attempts=0, next_at=?, last_error=NULL,"
               " updated_at=? WHERE id=?", (time.time(), time.time(), oid))
    db.ha_event("outbox_retry", f"outbox:{oid}", "人工重放")
    return True


def drop(oid: int) -> bool:
    rows = db.query("SELECT id FROM outbox WHERE id=?", (oid,))
    if not rows:
        return False
    db.execute("UPDATE outbox SET status='dead', updated_at=? WHERE id=?", (time.time(), oid))
    db.ha_event("outbox_drop", f"outbox:{oid}", "人工标记死信")
    return True


def stats() -> dict:
    rows = db.query("SELECT status, COUNT(*) AS n FROM outbox GROUP BY status")
    d = {r["status"]: r["n"] for r in rows}
    return {
        "pending": d.get("pending", 0),
        "sending": d.get("sending", 0),
        "sent": d.get("sent", 0),
        "dead": d.get("dead", 0),
        "total": sum(d.values()),
    }
