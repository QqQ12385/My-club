"""demo_reset.py — 演示前清场（默认只预览，不删任何东西）。

只动两张「留痕表」，不碰消息、会话、联系人、应用配置：
  send_attempts  投递留痕（决定应用卡片成功率的分子分母）
  outbox         可靠投递队列里的 dead（死信）记录

用法：
    python tools/demo_reset.py              # 只打印将删除多少条，不删
    python tools/demo_reset.py --yes        # 真删
    python tools/demo_reset.py --keep 20    # 只保留最近 20 条留痕（成功率仍基于这 20 条）

注意：清空之后成功率会显示「—」（无数据），而不是 100%。
想要 100%，正确做法是清场后现场真发几条——那才是真实值。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--yes", action="store_true", help="确认执行删除（不加只预览）")
    ap.add_argument("--keep", type=int, default=0, help="保留最近 N 条投递留痕")
    args = ap.parse_args()

    total = db.query("SELECT COUNT(*) n FROM send_attempts")[0]["n"]
    dead = db.query("SELECT COUNT(*) n FROM outbox WHERE status='dead'")[0]["n"]
    keep = max(0, args.keep)
    will_del = max(0, total - keep)

    print(f"投递留痕 send_attempts : 共 {total} 条，将删除 {will_del} 条，保留 {min(keep, total)} 条")
    print(f"死信 outbox(dead)      : 共 {dead} 条，将删除 {dead} 条")
    print("不涉及：messages / thread / contacts / apps / users —— 消息和联系人一条不动")

    if not args.yes:
        print("\n[预览模式] 没有删除任何数据。确认无误后加 --yes 执行。")
        return 0

    if will_del:
        if keep:
            db.execute(
                "DELETE FROM send_attempts WHERE id NOT IN"
                " (SELECT id FROM send_attempts ORDER BY id DESC LIMIT ?)", (keep,))
        else:
            db.execute("DELETE FROM send_attempts")
    db.execute("DELETE FROM outbox WHERE status='dead'")
    print(f"\n[已执行] 删除留痕 {will_del} 条、死信 {dead} 条。")
    print("提示：演示前先真发几条消息，成功率才会是当天的真实值。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
