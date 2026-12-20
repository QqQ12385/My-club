"""clean_ha_noise.py —— 清理「看门狗空转」产生的自愈事件噪音

背景：
    以前看门狗每 30 秒就去拉一次 iot / wechat 接收线程：
      - MQTT 关着（或 Broker 没起）→ 拉不起来
      - 微信 PC 没登录 → 拉不起来
    但每次都往 ha_events 写一条 watchdog_restart，监控页「自愈事件」被刷成一整屏
    同一句话，真正有价值的熔断/重投事件反而被挤下去。

本工具只删这类「同一目标、同一原因、反复刷」的记录，并先做数据库热备份。
不发消息、不动消息表、不动业务配置。

用法：
    python tools/clean_ha_noise.py            # 只统计，不删
    python tools/clean_ha_noise.py --yes      # 备份后真删
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
DB = BACKEND / "app" / "unified_msg.db"
BACKUP_DIR = BACKEND / "备份"

# 只清这两个目标：MQTT 可选通道 + 个人微信 RPA（本机没登录时必然拉不起）
NOISY_TARGETS = ("iot", "wechat")
NOISY_KINDS = ("watchdog_restart", "watchdog_retry", "watchdog_skip")


def backup() -> Path:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    import time as _t
    dst = BACKUP_DIR / f"unified_msg_清自愈噪音前_{_t.strftime('%Y%m%d_%H%M%S')}.db"
    src = sqlite3.connect(DB)
    out = sqlite3.connect(dst)
    with out:
        src.backup(out)
    out.close()
    src.close()
    return dst


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--yes", action="store_true", help="确认执行删除（默认只看统计）")
    args = ap.parse_args()

    if not DB.exists():
        print(f"数据库不存在：{DB}")
        return 1

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    kinds = ",".join("?" * len(NOISY_KINDS))
    targets = ",".join("?" * len(NOISY_TARGETS))
    where = f"kind IN ({kinds}) AND target IN ({targets})"
    params = (*NOISY_KINDS, *NOISY_TARGETS)

    rows = conn.execute(
        f"SELECT target, kind, COUNT(*) n FROM ha_events WHERE {where} GROUP BY target, kind "
        "ORDER BY n DESC", params).fetchall()
    total = sum(r["n"] for r in rows)
    alln = conn.execute("SELECT COUNT(*) FROM ha_events").fetchone()[0]

    print(f"当前自愈事件总数：{alln}")
    for r in rows:
        print(f"  待清理 {r['target']:8s} {r['kind']:18s} {r['n']} 条")
    print(f"合计待清理：{total} 条（保留熔断/重投/数据库校验等真实事件 {alln - total} 条）")

    if not args.yes:
        print("\n这是预演，没有改动任何数据。确认无误后加 --yes 执行。")
        return 0
    if not total:
        print("\n没有需要清理的记录。")
        return 0

    dst = backup()
    print(f"\n已备份到：{dst}")
    with conn:
        n = conn.execute(f"DELETE FROM ha_events WHERE {where}", params).rowcount
    left = conn.execute("SELECT COUNT(*) FROM ha_events").fetchone()[0]
    print(f"已删除 {n} 条看门狗空转事件，剩余 {left} 条。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
