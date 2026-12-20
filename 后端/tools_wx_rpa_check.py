# -*- coding: utf-8 -*-
"""
微信 PC 端 RPA 可行性体检（基于 wechatauto-replica）
=====================================================
关闭 Smart App Control 并重启后运行本脚本，逐项确认：
  1) 原生依赖能否加载（SAC 是否真的放行）
  2) wechatauto 能否连上本机微信（版本 4.1.12+）
  3) UIA gate 能否热激活（控件树是否物化）
  4) 能否解密本地数据库并读到会话 / 消息
  5) （可选）能否真实发送一条消息

用法：
    python tools_wx_rpa_check.py
    python tools_wx_rpa_check.py --send 文件传输助手 "来自统一消息中心的测试"
"""
from __future__ import annotations

import sys
import io
import argparse
import traceback
from datetime import datetime
from pathlib import Path

OUT = Path(__file__).with_name("_wx_rpa_check.txt")

_lines: list[str] = []


def log(msg: str = "") -> None:
    print(msg)
    _lines.append(str(msg))


def flush() -> None:
    OUT.write_text("\n".join(_lines), encoding="utf-8")


def section(title: str) -> None:
    log("")
    log("=" * 62)
    log(title)
    log("=" * 62)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--send", nargs=2, metavar=("联系人", "内容"), help="真实发送一条消息")
    args = ap.parse_args()

    log(f"体检时间: {datetime.now():%Y-%m-%d %H:%M:%S}")
    log(f"Python  : {sys.version.split()[0]}  ({sys.executable})")
    log(f"位数    : {'64-bit' if sys.maxsize > 2**32 else '32-bit（需换 64 位 Python）'}")

    # ------------------------------------------------ 1 原生依赖
    section("1. 原生依赖加载检查（Smart App Control 是否已放行）")
    deps = [
        ("pywin32 (win32gui)", "win32gui"),
        ("pywin32 (win32api)", "win32api"),
        ("comtypes", "comtypes"),
        ("uiautomation", "uiautomation"),
        ("cryptography", "cryptography"),
        ("opencv (cv2)", "cv2"),
        ("Pillow (PIL)", "PIL.Image"),
        ("zstandard", "zstandard"),
        ("pyautogui", "pyautogui"),
        ("pyperclip", "pyperclip"),
        ("psutil", "psutil"),
    ]
    failed = []
    for label, mod in deps:
        try:
            __import__(mod)
            log(f"  [OK]   {label}")
        except Exception as e:
            log(f"  [FAIL] {label}: {type(e).__name__}: {e}")
            failed.append(label)
    if failed:
        log("")
        log("!! 仍有依赖被拦截。若报「应用程序控制策略已阻止此文件」，说明 SAC 未真正关闭")
        log("   或尚未重启。请确认：安全中心 → 应用和浏览器控制 → 智能应用控制 = 关闭。")

    # ------------------------------------------------ 2 wechatauto
    section("2. wechatauto 导入")
    try:
        import wechatauto  # noqa: F401
        from wechatauto import WeChat, WeChatDB
        ver = getattr(wechatauto, "__version__", "unknown")
        log(f"  [OK] wechatauto {ver}")
    except Exception:
        log("  [FAIL] 导入失败：")
        log(traceback.format_exc())
        flush()
        return 1

    # ------------------------------------------------ 3 微信进程
    section("3. 微信客户端状态")
    wx_ok = False
    try:
        wx = WeChat()
        wx_ok = True
        nick = getattr(wx, "nickname", "?")
        log(f"  [OK] 已连接微信，当前账号: {nick}")
    except Exception:
        log("  [FAIL] 连接微信失败（请确认微信已登录、窗口未最小化）：")
        log(traceback.format_exc())

    # ------------------------------------------------ 4 UIA gate
    section("4. UIA 控件树 / gate 热激活")
    if wx_ok:
        try:
            uia = getattr(wx, "_uia", None) or getattr(wx, "uia", None)
            if uia is None:
                try:
                    uia = wx._get_uia()  # type: ignore[attr-defined]
                except Exception:
                    uia = None
            if uia is None:
                log("  [WARN] 未取到 UIA 引擎对象，发送将走坐标/OCR 兜底")
            else:
                mat = None
                try:
                    mat = uia.is_materialized()
                except Exception as e:
                    log(f"  is_materialized() 异常: {e}")
                log(f"  UIA 已物化(materialized) = {mat}")
                if mat is False:
                    log("  尝试热激活 ensure_materialized(timeout=6) ...")
                    try:
                        ok = uia.ensure_materialized(timeout=6.0)
                        log(f"  热激活结果 = {ok}")
                    except Exception as e:
                        log(f"  热激活异常: {e}")
        except Exception:
            log("  [WARN] gate 检测异常（不影响后续，发送会自动降级 OCR）：")
            log(traceback.format_exc())

    # ------------------------------------------------ 5 数据库读取
    section("5. 本地数据库解密 / 会话列表")
    chats = []
    try:
        db = WeChatDB()
        chats = db.list_message_chats()
        log(f"  [OK] 解密成功，可读会话数: {len(chats)}")
        for c in chats[:8]:
            log(f"       {c}")
    except Exception:
        log("  [FAIL] 数据库读取失败：")
        log(traceback.format_exc())

    # ------------------------------------------------ 6 最近消息
    section("6. 读取最近消息")
    if chats:
        try:
            first = chats[0]
            uname = None
            for attr in ("username", "wxid", "name", "nickname"):
                v = getattr(first, attr, None)
                if isinstance(v, str) and v:
                    uname = v
                    break
            if uname is None and isinstance(first, dict):
                uname = first.get("username") or first.get("name")
            log(f"  以会话 {uname!r} 读取最近 5 条：")
            msgs = db.get_messages(uname, limit=5)
            for m in msgs:
                log(f"       {m}")
        except Exception:
            log("  [FAIL] 读取消息失败：")
            log(traceback.format_exc())

    # ------------------------------------------------ 7 发送
    if args.send:
        section("7. 真实发送测试")
        contact, content = args.send
        try:
            wx.SendMsg(content, contact)
            log(f"  [OK] 已发送 → {contact}: {content}")
            log("  请到微信里确认是否真的发出（这是判断 RPA 是否可用的最终标准）")
        except Exception:
            log("  [FAIL] 发送失败：")
            log(traceback.format_exc())
    else:
        section("7. 真实发送测试（未执行）")
        log("  如需测试发送，追加参数：--send 文件传输助手 \"测试消息\"")

    section("结论")
    if failed:
        log("× 有原生依赖仍被拦截 —— SAC 没关干净或未重启，先解决这个")
    elif not wx_ok:
        log("× 依赖已通，但连不上微信 —— 检查微信是否已登录、主窗口是否可见")
    elif not chats:
        log("○ 依赖与微信均通，但数据库读不到 —— 发送仍可能可用，需实机试 --send")
    else:
        log("√ 读写链路都通，可以接入统一消息中心")

    flush()
    log("")
    log(f"完整日志已写入: {OUT}")
    return 0


if __name__ == "__main__":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")
    raise SystemExit(main())
