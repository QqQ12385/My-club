# -*- coding: utf-8 -*-
"""桌面系统级置顶聊天小窗（Windows）

浏览器网页无法把自己的内容压在飞书 / 钉钉等其它软件窗口之上；
这里用 pywebview（WebView2）开一个真正的桌面窗口，并设置 TopMost（系统级置顶），
加载本机后端托管的同一套前端 `/?popup=1&key=...` 页面。

用法：
    python desktop_float.py                 # 打开最近会话，可在小窗顶部下拉切换
    python desktop_float.py --key "dingtalk|123"
    python desktop_float.py --account gary --password demo123
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import sys
import urllib.error
import urllib.request
import webbrowser

BASE_URL = os.getenv("UMC_BASE_URL", "http://127.0.0.1:8080").rstrip("/")
DEFAULT_ACCOUNT = os.getenv("UMC_FLOAT_ACCOUNT", os.getenv("DEMO_ACCOUNT", "gary"))
DEFAULT_PASSWORD = os.getenv("UMC_FLOAT_PASSWORD", os.getenv("DEMO_PASSWORD", "demo123"))


def _msgbox(text: str, title: str = "统一消息 · 置顶小窗") -> None:
    try:
        ctypes.windll.user32.MessageBoxW(0, text, title, 0x40)
    except Exception:
        print(text)


def _api(path: str, method: str = "GET", body: dict | None = None, token: str = "", timeout: float = 15.0):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE_URL + path, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def login(account: str, password: str, explicit_token: str = "") -> str:
    if explicit_token:
        return explicit_token
    try:
        r = _api("/api/auth/login", "POST", {"account": account, "password": password})
        tok = (r or {}).get("token") or ""
        if not tok:
            raise RuntimeError("登录接口没有返回 token")
        return tok
    except Exception as e:
        detail = ""
        if isinstance(e, urllib.error.HTTPError):
            try:
                detail = json.loads(e.read().decode("utf-8", "replace")).get("detail", "")
            except Exception:
                detail = str(e)
        else:
            detail = str(e)
        _msgbox(
            "无法连接本机后端或登录失败：\n"
            f"{detail}\n\n"
            f"请确认后端已在 {BASE_URL} 运行，并且账号密码正确。\n"
            f"可用参数：--account 账号 --password 密码（默认 {DEFAULT_ACCOUNT}）"
        )
        sys.exit(1)


def main() -> None:
    global BASE_URL
    ap = argparse.ArgumentParser(description="统一消息桌面置顶小窗")
    ap.add_argument("--key", default="", help="会话 key，例如 dingtalk|123；留空则打开最近会话")
    ap.add_argument("--account", default=DEFAULT_ACCOUNT)
    ap.add_argument("--password", default=DEFAULT_PASSWORD)
    ap.add_argument("--token", default="", help="直接复用已有登录 token（可省略账号密码）")
    ap.add_argument("--url", default=BASE_URL)
    ap.add_argument("--width", type=int, default=440)
    ap.add_argument("--height", type=int, default=720)
    args = ap.parse_args()

    BASE_URL = args.url.rstrip("/")

    try:
        import webview
    except Exception as e:
        _msgbox(
            "缺少桌面窗口依赖 pywebview：\n"
            f"{e}\n\n请在本机执行：\n"
            r"C:\Users\MyComputer\.workbuddy\binaries\python\envs\default\Scripts\python.exe -m pip install pywebview"
        )
        sys.exit(1)

    token = login(args.account, args.password, args.token)
    from urllib.parse import urlencode
    q = {"popup": "1", "token": token}
    if args.key:
        q["key"] = args.key
    url = f"{BASE_URL}/?{urlencode(q)}"

    class Api:
        def __init__(self):
            self.window = None

        def close(self):
            try:
                self.window.destroy()
            except Exception:
                pass

    api = Api()
    window = webview.create_window(
        "统一消息 · 桌面置顶小窗",
        url,
        width=args.width,
        height=args.height,
        min_size=(340, 420),
        on_top=True,          # 系统级置顶：压在飞书 / 钉钉 / 微信等窗口之上
        resizable=True,
        js_api=api,
    )
    api.window = window

    # WebView2 使用独立数据目录，避免每次首次启动都初始化
    try:
        storage = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "UnifiedMsgFloat", "webview")
        os.makedirs(storage, exist_ok=True)
    except Exception:
        storage = None

    try:
        webview.start(gui="edgechromium", debug=False, private_mode=False, storage_path=storage)
    except Exception as e:
        _msgbox(
            "桌面小窗启动失败：\n"
            f"{e}\n\n"
            "Windows 需要 WebView2 运行时（Win11 一般自带；Win10 可安装 Microsoft Edge WebView2 Runtime）。"
        )
        try:
            webbrowser.open(url)
        except Exception:
            pass
        sys.exit(1)


if __name__ == "__main__":
    main()
