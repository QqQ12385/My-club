"""clean_wechat_text.py — 清洗历史库里未解析的微信原始正文（默认只预览）。

背景：早期版本把微信的原始 XML（<msg><appmsg…、<sysmsg…）和发送者前缀
（wxid_xxx: / 123456@chatroom:）原样入库，消息列表里会出现整屏标签，
既不可读也不适合演示。本脚本把这些存量记录就地改成 [图片]/[链接]/[文件]
这类可读文本。

用法：
    python tools/clean_wechat_text.py           # 只统计与抽样，不写库
    python tools/clean_wechat_text.py --yes     # 真写库
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db  # noqa: E402
from app.wechat_text import clean, needs_clean  # noqa: E402

# (表, 正文字段, 主键字段)
TARGETS = [("messages", "content", "id"), ("thread", "text", "id")]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--yes", action="store_true", help="确认写库（不加只预览）")
    ap.add_argument("--show", type=int, default=5, help="预览时抽样展示几条")
    args = ap.parse_args()

    plans: list[tuple[str, str, list[tuple[str, str, str]]]] = []
    for table, col, pk in TARGETS:
        rows = db.query(f"SELECT {pk} AS k, {col} AS v FROM {table}")
        dirty = []
        for r in rows:
            raw = r["v"] or ""
            if not needs_clean(raw):
                continue
            new = clean(raw)
            if new and new != raw:
                dirty.append((str(r["k"]), raw, new))
        plans.append((table, col, dirty))
        print(f"{table}.{col}: 共 {len(rows)} 条，需清洗 {len(dirty)} 条")

    sample = next((d for _, _, d in plans if d), [])
    if sample and args.show:
        print(f"\n抽样（最多 {args.show} 条）：")
        for k, old, new in sample[: args.show]:
            print(f"  [{k}] {old[:60].replace(chr(10), ' ')}")
            print(f"        → {new[:60]}")

    if not args.yes:
        print("\n[预览模式] 没有写库。确认无误后加 --yes 执行。")
        return 0

    total = 0
    for table, col, dirty in plans:
        for k, _old, new in dirty:
            total += db.execute_rc(f"UPDATE {table} SET {col}=? WHERE id=?", (new, k))
    print(f"\n[已执行] 共更新 {total} 条正文。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
