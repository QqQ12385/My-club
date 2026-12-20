"""backfill_wechat_types.py — 回填个人微信消息的会话类型（群聊/单聊）。

背景：个人微信走 RPA（wechatauto-replica）采集。旧版入站回调只把会话显示名
写进 sender/chat，把回调里的 chat.who（会话 username：群聊是 xxx@chatroom，
单聊是 wxid_xxx / 微信号）丢掉了；normalize 拿不到任何类型信号，messages.chat_type
大面积为空，前端兜底逻辑于是把全部微信会话显示成「单聊」。

依据（只认平台/本地库信号，不按名字猜）：
  1. 首选微信本地库 WeChatDB.list_message_chats() 的「会话名 → username」：
     username 含 @chatroom 的是群聊，其余是单聊；
  2. 群聊另外从 WeChatDB.get_group_members() 回填真实群成员数（拿不到不写）；
  3. 本地库读不到或会话名对不上时保持原值 —— 宁可不标，也不编造。

用法：
    python tools/backfill_wechat_types.py          # 预演，只读
    python tools/backfill_wechat_types.py --yes    # 备份后写库
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db  # noqa: E402

BACKUP_DIR = Path(__file__).resolve().parent.parent / "备份"


def _wechat_name_map() -> dict[str, dict]:
    """{会话显示名: {username, is_group}} —— 来自微信本地库（只读）。"""
    try:
        from wechatauto import WeChatDB
        chats = WeChatDB().list_message_chats() or []
    except Exception as e:                                       # noqa: BLE001
        print(f"[warn] 读取微信本地会话失败：{e}")
        return {}
    out: dict[str, dict] = {}
    for c in chats:
        name = (c.get("name") or "").strip()
        un = (c.get("username") or "").strip()
        if name and un:
            out[name] = {"username": un, "is_group": "@chatroom" in un}
    return out


def _group_member_counts(name_map: dict[str, dict], names: list[str]) -> dict[str, int]:
    """群名 -> 真实群成员数（只读本地库；拿不到就不放进结果，不编数字）。"""
    out: dict[str, int] = {}
    try:
        from wechatauto import WeChatDB
        wdb = WeChatDB()
    except Exception:                                            # noqa: BLE001
        return out
    for name in names:
        info = name_map.get(name)
        if not info or not info["is_group"]:
            continue
        try:
            n = len(wdb.get_group_members(info["username"]) or [])
            if n > 0:
                out[name] = n
        except Exception:                                        # noqa: BLE001
            continue
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--yes", action="store_true", help="确认写库（不加只预览）")
    ap.add_argument("--show", type=int, default=80, help="预览最多列出的会话数")
    args = ap.parse_args()

    name_map = _wechat_name_map()
    print(f"微信本地会话映射：{len(name_map)} 个")

    rows = db.query(
        "SELECT chat, COALESCE(chat_type,'') AS ct, COUNT(*) AS n"
        " FROM messages WHERE platform='wechat' GROUP BY chat, COALESCE(chat_type,'')")
    stats: dict[str, dict] = {}
    for r in rows:
        chat = r["chat"] or ""
        st = stats.setdefault(chat, {"n": 0, "types": set()})
        st["n"] += r["n"]
        st["types"].add(r["ct"])

    plan: list[tuple[str, str, str, int]] = []
    unknown = 0
    for chat, st in sorted(stats.items(), key=lambda kv: -kv[1]["n"]):
        info = name_map.get(chat)
        if not info:
            unknown += st["n"]
            plan.append((chat, "", "本地库无此会话，保持原值", st["n"]))
            continue
        target = "group" if info["is_group"] else "p2p"
        if st["types"] == {target}:
            continue
        plan.append((chat, target, info["username"], st["n"]))

    changed = [p for p in plan if p[1]]
    n_group = sum(p[3] for p in changed if p[1] == "group")
    n_p2p = sum(p[3] for p in changed if p[1] == "p2p")
    print(f"微信会话 {len(stats)} 个：待改群聊 {n_group} 条 / 单聊 {n_p2p} 条；"
          f"未匹配 {unknown} 条保持原值")
    for chat, target, why, n in plan[: args.show]:
        print(f"  {'✓' if target else '·'} {chat[:24]:<24} → {target or '不变':<5} "
              f"({n} 条) {why}")

    if not args.yes:
        print("\n[预览模式] 没有写库。确认无误后加 --yes 执行。")
        return 0

    if not changed:
        print("无需修改")
        return 0

    bak = db.backup_to(BACKUP_DIR)
    print(f"[备份] {bak}")

    g_names = [p[0] for p in changed if p[1] == "group"]
    counts = _group_member_counts(name_map, g_names)

    total = 0
    for chat, target, _why, _n in changed:
        total += db.execute_rc(
            "UPDATE messages SET chat_type=?"
            " WHERE platform='wechat' AND chat=? AND COALESCE(chat_type,'')!=?",
            (target, chat, target))
        if target == "group" and chat in counts:
            db.execute_rc(
                "UPDATE messages SET member_count=?"
                " WHERE platform='wechat' AND chat=? AND member_count IS NULL",
                (counts[chat], chat))
    print(f"\n[已执行] 更新会话类型 {total} 条；回填群人数 {len(counts)} 个群")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
