# -*- coding: utf-8 -*-
"""微信 4.2.1.9 真机 RPA 发送验证（一次跑完：置前 → 校准 → 读会话 → 发送 → 回读确认）

用法：
    python tools_wx_send_real.py                      # 发到「文件传输助手」
    python tools_wx_send_real.py 张三 "你好"           # 发到指定联系人/群

前提：微信已登录；运行后 10 秒内不要动鼠标键盘（RPA 需要微信窗口在前台）。
"""
import ctypes
import io
import sys
import time
import traceback
from ctypes import wintypes

BASE = r"C:\Users\MyComputer\Desktop\新建文件夹\比赛\赛题A-统一消息管理\后端"
OUT = BASE + r"\_wx_send_real.txt"
u32 = ctypes.windll.user32
EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_buf = []


def log(s=""):
    _buf.append(str(s))
    print(s)
    sys.stdout.flush()


def flush():
    with open(OUT, "w", encoding="utf-8") as f:
        f.write("\n".join(_buf))


def find_main():
    res = []

    def cb(h, _):
        if u32.IsWindowVisible(h):
            n = u32.GetWindowTextLengthW(h)
            b = ctypes.create_unicode_buffer(n + 2)
            u32.GetWindowTextW(h, b, n + 2)
            cls = ctypes.create_unicode_buffer(256)
            u32.GetClassNameW(h, cls, 256)
            if cls.value.startswith("Qt") and b.value == "微信":
                res.append(h)
        return True

    u32.EnumWindows(EnumWindowsProc(cb), 0)
    return res[0] if res else None


def pin_front(hwnd, need_seconds=2.0, timeout=8.0):
    """抢前台并确认能稳定保持 need_seconds 秒；期间被抢回就重试。"""
    t0 = time.time()
    while time.time() - t0 < timeout:
        u32.SwitchToThisWindow(hwnd, True)
        held, ok = 0.0, True
        while held < need_seconds:
            time.sleep(0.2)
            if u32.GetForegroundWindow() != hwnd:
                ok = False
                break
            held += 0.2
        if ok:
            return True
    return False


def main():
    u32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    contact = sys.argv[1] if len(sys.argv) > 1 else "文件传输助手"
    content = sys.argv[2] if len(sys.argv) > 2 else \
        "统一消息中心 RPA 测试 %s" % time.strftime("%H:%M:%S")

    log("=" * 62)
    log("微信真机 RPA 发送验证")
    log("  目标: %s" % contact)
    log("  内容: %s" % content)
    log("=" * 62)

    hwnd = find_main()
    if not hwnd:
        log("[!] 找不到微信主窗口，请确认微信已启动并登录")
        flush()
        return 2
    log("[1] 主窗口 hwnd=%d" % hwnd)

    u32.ShowWindow(hwnd, 5)                      # SW_SHOW
    u32.SetWindowPos(hwnd, 0, 150, 80, 1200, 860, 0x0040)
    time.sleep(0.4)

    log("[2] 把微信切到前台…（这 10 秒请勿操作鼠标键盘）")
    if not pin_front(hwnd):
        log("[!] 微信没能稳定停在前台 2 秒。")
        log("    通常是仍有其他窗口/输入法在抢焦点，或运行期间动了鼠标。")
        log("    请直接点一下微信窗口让它在前台，然后立刻重新运行本脚本。")
        flush()
        return 3
    log("    OK，微信已在前台")

    try:
        from wechatauto.guia import WeChatGUI
        from wechatauto import WeChat
    except Exception:
        log("[!] wechatauto 导入失败")
        log(traceback.format_exc())
        flush()
        return 4

    log("[3] 初始化 GUI + 布局校准")
    try:
        gui = WeChatGUI()
        log("    render=%r" % (getattr(gui, "render_rect", None),))
        ok = gui.calibrate_layout(save=True)
        ratio = getattr(gui, "_sidebar_ratio", None)
        log("    calibrate=%r sidebar_ratio=%r" % (ok, ratio))
        if ratio is None:
            log("    [!] 锚点识别失败（窗口太窄或截图不含微信画面）")
            log("        请把微信窗口拉宽到 1000px 以上再试")
    except Exception:
        log(traceback.format_exc())

    log("")
    log("[4] OCR 读会话列表")
    try:
        s = gui.get_sessions()
        log("    识别到 %d 条" % len(s))
        for it in s[:8]:
            log("      %r" % (it,))
    except Exception:
        log(traceback.format_exc())

    log("")
    log("[5] 真实发送")
    t0 = time.time()
    try:
        wx = WeChat()
        r = wx.SendMsg(content, contact)
        log("    SendMsg -> %r  (%.1fs)" % (r, time.time() - t0))
    except Exception:
        log(traceback.format_exc())

    log("")
    log("[6] 回读数据库确认")
    time.sleep(2.5)
    try:
        from wechatauto import WeChatDB
        db = WeChatDB()
        chats = db.list_message_chats()
        hit = [c for c in chats if c.get("name") == contact]
        if hit:
            for m in db.get_messages(hit[0]["username"], limit=3):
                log("    [%s] %s" % (m.get("type"), (m.get("content") or "")[:70].replace("\n", " ")))
        else:
            log("    数据库里没匹配到会话名 %r" % contact)
    except Exception:
        log(traceback.format_exc())

    log("")
    log("日志: " + OUT)
    flush()
    return 0


if __name__ == "__main__":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")
    raise SystemExit(main())
