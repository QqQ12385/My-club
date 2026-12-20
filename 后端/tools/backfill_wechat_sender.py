# -*- coding: utf-8 -*-
"""backfill_wechat_sender.py — 回填历史个人微信消息的真实发言人

背景：旧版 RPA 入站把 sender 写成了会话名（群名），群里所有消息看起来
都是同一个人发的。本机微信数据库里每条消息都带 sender_username，可以按
「消息类型 + 正文 + 时间」与入站记录匹配，把历史消息补回真实发言人：
  - 对方发的：messages.sender = 发言人昵称（群聊气泡按人显示昵称与头像）
  - 自己发的：thread.from_side = 'me'（显示为右侧自己气泡），不再当成别人发来的

只读微信本地库，只改本系统 unified_msg.db；只处理最近 days 天的个人微信消息。
用法：python tools/backfill_wechat_sender.py [--days 2] [--apply]
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import time

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_DIR)
APP_DB = os.path.join(BACKEND_DIR, "app", "unified_msg.db")


def _db_kind(content: str) -> str:
    c = (content or "").strip()
    if c.startswith("[图片]"):
        return "image"
    if c.startswith("[表情]"):
        return "emoji"
    if c.startswith("[引用消息]"):
        return "quote"
    if c.startswith("[文件]") or c.startswith("[链接]"):
        return "file"
    if c.startswith("[卡片消息]") or c.startswith("[小程序]") or c.startswith("[视频号]") or c.startswith("[名片]"):
        return "card"
    return "text"


def _local_kind(lr: dict) -> str:
    t = str(lr.get("type") or "")
    raw = str(lr.get("content") or "")
    if t == "图片" or "<img" in raw[:400]:
        return "image"
    if t == "动画表情":
        return "emoji"
    if "<refermsg>" in raw[:3000] or "[引用消息]" in raw[:200]:
        return "quote"
    if t == "文件/链接/卡片":
        return "card"
    return "text"


def _local_text(lr: dict) -> str:
    raw = str(lr.get("content") or "")
    try:
        from app.wechat_text import clean as _clean
        return (_clean(raw) or raw).strip()
    except Exception:
        return raw.strip()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=float, default=2.0)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--window", type=float, default=180.0, help="按时间匹配窗口（秒）")
    args = ap.parse_args()

    from wechatauto import WeChatDB  # type: ignore
    wdb = WeChatDB()
    self_wxid = (wdb.get_self_info() or {}).get("username") or ""

    conn = sqlite3.connect(APP_DB)
    conn.row_factory = sqlite3.Row

    since = time.time() - args.days * 86400
    rows = conn.execute(
        "SELECT id, sender, chat, created_at, content, chat_type FROM messages "
        "WHERE platform='wechat' AND created_at>=? ORDER BY created_at", (since,)
    ).fetchall()
    print(f"待处理个人微信消息 {len(rows)} 条（最近 {args.days} 天），self={self_wxid}")

    chats = sorted({(r["chat"] or "").strip() for r in rows if (r["chat"] or "").strip()})
    local_by_chat: dict[str, list[dict]] = {}
    for name in chats:
        hits = wdb.search_contact(name) or []
        uname = ""
        for h in hits:
            if name in (h.get("nick_name"), h.get("remark")):
                uname = h.get("username") or ""
                break
        if not uname:
            print(f"[跳过] 微信库里找不到会话：{name}")
            continue
        try:
            lrows = wdb.get_messages(uname, limit=3000) or []
        except Exception as e:
            print(f"[跳过] 读取会话失败 {name}: {e}")
            continue
        entries = []
        for lr in lrows:
            ct = float(lr.get("create_time") or 0)
            if ct < since - 3 * 86400:
                continue
            su = (lr.get("sender_username") or "").strip()
            is_self = bool(su and su == self_wxid)
            if is_self:
                speaker = "我"
            else:
                speaker = ""
                if su:
                    try:
                        speaker = wdb.get_nickname(su) or su
                    except Exception:
                        speaker = su
                if not speaker:
                    speaker = name
            entries.append({
                "ts": ct, "speaker": speaker, "is_self": is_self,
                "kind": _local_kind(lr), "text": _local_text(lr),
                "used": False,
            })
        local_by_chat[name] = entries

    # 按会话逐条匹配：先「类型 + 时间 + 正文代价」最小，未命中的再做唯一正文兜底
    matches: dict[str, dict] = {}     # msg_id -> entry
    unmatched_ids: list[str] = []
    for r in rows:
        chat = (r["chat"] or "").strip()
        entries = local_by_chat.get(chat)
        mid = r["id"]
        if not entries:
            unmatched_ids.append(mid)
            continue
        dkind = _db_kind(r["content"])
        dtext = (r["content"] or "").strip()
        ts = float(r["created_at"] or 0)
        best = None
        for e in entries:
            if e["used"]:
                continue
            if e["kind"] != dkind:
                continue
            diff = abs(e["ts"] - ts)
            if diff > args.window:
                continue
            cost = diff
            if dkind == "text":
                lt = e["text"]
                if lt != dtext and not (dtext and dtext in lt) and not (lt and lt in dtext):
                    continue
            elif dkind == "quote":
                # 「[引用消息] 原文」：原文尾巴应能在本地原始内容里找到
                tail = dtext.replace("[引用消息]", "").strip()[:12]
                if tail and tail not in (e["text"] or "") and tail not in dtext:
                    pass  # 本地引用正文格式差异较大，只按类型+时间匹配
            if best is None or cost < best[0]:
                best = (cost, e)
        if best:
            best[1]["used"] = True
            matches[mid] = best[1]
        else:
            unmatched_ids.append(mid)

    # 兜底：RPA 重放批量入库的历史消息（created_at 是入库时间，不是原始时间），
    # 用「纯文本完全相同且本地只有唯一一条」来配对。
    row_by_id = {r["id"]: r for r in rows}
    for mid in list(unmatched_ids):
        r = row_by_id.get(mid)
        if r is None:
            continue
        chat = (r["chat"] or "").strip()
        entries = local_by_chat.get(chat) or []
        dtext = (r["content"] or "").strip()
        if _db_kind(dtext) != "text" or len(dtext) < 2:
            continue
        cands = [e for e in entries if not e["used"] and e["kind"] == "text" and e["text"] == dtext]
        if len(cands) == 1:
            cands[0]["used"] = True
            matches[mid] = cands[0]
            unmatched_ids.remove(mid)

    updates_sender = []
    updates_self = []
    for r in rows:
        e = matches.get(r["id"])
        if not e:
            continue
        chat = (r["chat"] or "").strip()
        is_group = (r["chat_type"] or "") == "group" or chat.endswith("群")
        if e["is_self"]:
            updates_self.append(r["id"])
        elif is_group and e["speaker"] and e["speaker"] != chat:
            updates_sender.append((e["speaker"], r["id"]))

    print(f"匹配到：改发言人 {len(updates_sender)} 条，转为自己发送 {len(updates_self)} 条，"
          f"仍无法匹配 {len(unmatched_ids)} 条")

    if args.apply:
        with conn:
            for sp, mid in updates_sender:
                conn.execute("UPDATE messages SET sender=? WHERE id=?", (sp, mid))
            for mid in updates_self:
                conn.execute(
                    "UPDATE thread SET from_side='me', send_status='synced', "
                    "channel=COALESCE(channel,'rpa') WHERE msg_id=? AND from_side='them'",
                    (mid,))
                conn.execute("UPDATE messages SET sender='我' WHERE id=? AND chat_type='group'", (mid,))
        print("已写入 unified_msg.db")
    else:
        for sp, mid in updates_sender[:15]:
            print("  sender:", mid, "->", sp)
        print("  self:", updates_self[:15])
        print("dry-run：未写入（加 --apply 生效）")


if __name__ == "__main__":
    main()
