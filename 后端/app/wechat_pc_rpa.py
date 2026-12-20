# -*- coding: utf-8 -*-
"""wechat_pc_rpa.py — 个人微信 PC 客户端 RPA 通道（wechatauto-replica 驱动）

为什么不用 wxauto4：
    微信 4.1.12+ 的聊天区改为自绘渲染，主窗口 UIA 树只剩
    `Qt51514QWindowIcon → MMUIRenderSubWindowHW` 两个节点，
    基于控件树的 wxauto4 在 4.1.9 之后集体失效。

本模块走 wechatauto-replica 的双引擎：
    读 = SQLCipher4 本地数据库解密（WeChatDB），对版本不敏感
    发 = UIA 优先（热激活 Weixin.dll 的 accessibility gate byte）+ 坐标/OCR 兜底

运行前置（2026-12-01 在微信 4.2.1.9 上实测通过）：
    1) 微信已登录，主窗口不要最小化；**窗口宽度需 ≥1000px**（窄窗算不出侧栏比例）
    2) 依赖：pip install wechatauto-replica
       —— Windows「智能应用控制」开着也能跑：新装的 .pyd 首次会被拦，
          等微软云端信誉评估完成后即自动放行，无需关闭 SAC。
    3) 发送依赖 OCR + 坐标点击，**微信窗口必须真实可见在最前**
       （被 WPS 等全屏程序压住时会截到别人的画面，校准和发送都会失败）

对外接口（与 connectors 里其它连接器保持一致）：
    available()        -> bool        依赖是否就绪
    health()           -> dict        健康状态（含 gate 物化情况）
    send(contact, txt) -> SendResult  真实发送
    start_listener()   -> bool        启动入站监听（后台线程）
    stop_listener()    -> None
"""
from __future__ import annotations

import asyncio
import os
import shutil
import threading
import time
import traceback
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

from .config import settings

try:  # 项目内统一日志；没有就退回 print
    from .logger import log  # type: ignore
except Exception:
    def log(msg: str) -> None:
        print(msg, flush=True)

try:  # 连接器返回结构复用
    from .connectors import SendResult
except Exception:  # 兜底：避免循环导入时炸掉
    class SendResult:  # type: ignore
        def __init__(self, ok: bool, reason: str = "", channel: str = ""):
            self.ok = ok
            self.reason = reason
            self.channel = channel


_INSTALL_HINT = "未安装 wechatauto-replica，执行：pip install wechatauto-replica"


class WeChatPCRPA:
    """个人微信 RPA 单例。所有 wechatauto 调用都包在 try 里，
    依赖缺失或微信未登录时自动降级为 unavailable，不影响后端启动。"""

    def __init__(self) -> None:
        self._wx: Any = None
        self._db: Any = None
        self._init_error: str = ""
        self._last_try: float = 0.0

        self._listener_thread: Optional[threading.Thread] = None
        self._listening: bool = False
        self._stop_flag = threading.Event()

        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._on_message: Optional[Callable[[dict], Any]] = None

        self.received: int = 0
        self.sent: int = 0
        self.last_error: str = ""
        self.last_message_at: float = 0.0
        self.gate_materialized: Optional[bool] = None
        # 自环防护：记录本程序刚发出去的文本，入站回调里遇到同样内容直接丢弃，
        # 避免「AI 自动回复 → 被自己监听 → 再回复」的无限循环
        self._self_sent: list[tuple[str, float]] = []
        self._self_sent_lock = threading.Lock()
        # 群成员数缓存：username -> (人数, 读取时间戳)。只读本地库，10 分钟刷新一次
        self._group_count_cache: dict[str, tuple[int, float]] = {}
        # 图片/表情保存串行化：界面保存会打开预览窗口，不能并发操作
        self._media_lock = threading.Lock()
        self._media_dl: Any = None      # MediaDownloader 复用（图片密钥只扫一次）

    def _remember_sent(self, text: str) -> None:
        now = time.time()
        with self._self_sent_lock:
            self._self_sent.append((text.strip(), now))
            # 只保留最近 5 分钟内的记录
            self._self_sent = [(t, ts) for t, ts in self._self_sent if now - ts < 300]
            if len(self._self_sent) > 60:
                self._self_sent = self._self_sent[-60:]

    def _is_self_sent(self, text: str) -> bool:
        t = (text or "").strip()
        if not t:
            return False
        now = time.time()
        with self._self_sent_lock:
            for old, ts in self._self_sent:
                if now - ts > 300:
                    continue
                if old == t or (len(t) > 6 and t.endswith(old)):
                    return True
        return False

    # ------------------------------------------------------------------ 初始化
    RETRY_INTERVAL = 20.0  # 秒：初始化失败后允许重连的间隔（微信后开也能接上）

    def _ensure(self) -> bool:
        if self._wx is not None:
            return True
        now = time.time()
        if self._init_error and (now - self._last_try) < self.RETRY_INTERVAL:
            return False
        self._last_try = now
        self._init_error = ""
        try:
            from wechatauto import WeChat  # type: ignore
        except ImportError as e:
            self._init_error = f"{_INSTALL_HINT}（{e}）"
            return False
        except Exception as e:  # 原生扩展被系统拦
            self._init_error = f"wechatauto 加载失败：{e}"
            return False
        try:
            self._wx = WeChat()
            log(f"[wechat-pc] 已连接微信：{getattr(self._wx, 'nickname', '?')}")
            self._probe_gate()
            return True
        except Exception as e:
            self._init_error = f"连接微信失败：{e}"
            self._wx = None
            return False

    def _probe_gate(self) -> None:
        """检查 UIA gate 是否已物化；未物化则触发一次热激活。"""
        try:
            uia = getattr(self._wx, "_uia", None) or getattr(self._wx, "uia", None)
            if uia is None and hasattr(self._wx, "_get_uia"):
                uia = self._wx._get_uia()
            if uia is None:
                self.gate_materialized = None
                return
            mat = uia.is_materialized()
            if not mat:
                mat = uia.ensure_materialized(timeout=4.0)
            self.gate_materialized = bool(mat)
            log(f"[wechat-pc] UIA gate 物化 = {self.gate_materialized}")
        except Exception as e:
            self.gate_materialized = None
            log(f"[wechat-pc] gate 探测失败（发送将走 OCR 兜底）：{e}")

    # ------------------------------------------------------------------ 可用性
    def available(self) -> bool:
        if not self._ensure():
            return False
        return True

    # ------------------------------------------------------------- 窗口置前
    def _pin_front(self, wait: float = 2.0) -> bool:
        """把微信主窗口抢到最前并确认稳定保持。

        微信 4.x 聊天区是 DirectComposition 自绘，截图/点击必须窗口真实在
        最前面；SetForegroundWindow 常被系统前台锁拒绝，用
        SwitchToThisWindow 才稳。被别的窗口抢回时重试，最多等 8 秒。
        """
        try:
            import time as _t

            import win32gui

            hwnd = getattr(self, "_hwnd", 0)
            if not hwnd:
                hwnd = win32gui.FindWindow(None, "微信")
                self._hwnd = hwnd
            if not hwnd:
                return False
            entry = 0.0
            while entry < 8.0:
                win32gui.ShowWindow(hwnd, 5)
                win32gui.SwitchToThisWindow(hwnd, True)
                held = 0.0
                while held < wait:
                    _t.sleep(0.2)
                    if win32gui.GetForegroundWindow() != hwnd:
                        break
                    held += 0.2
                if held >= wait:
                    return True
                entry += wait
            self.last_error = "微信窗口无法保持在前台（有其他窗口抢占焦点）"
            log("[wechat-pc] 置前失败：微信窗口被反复抢走焦点")
            return False
        except Exception as e:
            self.last_error = f"置前异常: {e}"
            return False

    def foreground(self) -> bool:
        try:
            import win32gui

            hwnd = getattr(self, "_hwnd", 0) or win32gui.FindWindow(None, "微信")
            return bool(hwnd) and win32gui.GetForegroundWindow() == hwnd
        except Exception:
            return False

    # ------------------------------------------------------------------ 通讯录
    def list_chats(self, limit: int = 120) -> list[dict]:
        """读取本机微信近期会话（联系人 + 群），供「通讯录选人」使用。

        微信没有开放通讯录接口，只能读本机 SQLCipher 库里的会话表：
        有历史消息的联系人/群才会出现。个人微信实际可发的对象也正好是这些。
        """
        if not self.available():
            return []
        try:
            from wechatauto import WeChatDB  # type: ignore
            wdb = WeChatDB()
            chats = wdb.list_message_chats() or []
        except Exception as e:
            self.last_error = f"读取微信会话失败：{e}"
            log(f"[wechat-pc] {self.last_error}")
            return []

        out: list[dict] = []
        seen: set[str] = set()
        for c in chats:
            name = (c.get("name") or "").strip()
            username = (c.get("username") or "").strip()
            if not name or name in seen:
                continue
            seen.add(name)
            is_group = ("@chatroom" in username) or name.endswith("群")
            out.append({
                "id": name,                     # 微信按「会话名」发送，id 就是名字
                "name": name,
                "dept": "群聊" if is_group else "个人",
                "title": "",
                "is_group": is_group,
            })
            if len(out) >= limit:
                break
        return out

    def health(self) -> dict:
        if not self.available():
            return {
                "ok": False,
                "simulated": False,
                "mode": "rpa",
                "reason": self._init_error or "微信未就绪",
                "hint": _INSTALL_HINT,
            }
        return {
            "ok": True,
            "simulated": False,
            "mode": "rpa",
            "nickname": getattr(self._wx, "nickname", ""),
            "uia_materialized": self.gate_materialized,
            "foreground": self.foreground(),
            "listening": self._listening,
            "received": self.received,
            "sent": self.sent,
            "last_error": self.last_error,
        }

    # ------------------------------------------------------------------ 发送
    async def send(self, contact: str, text: str) -> SendResult:
        # 硬闸门：WECHAT_RPA_SEND_ENABLED=0 时直接返回，连窗口都不碰。
        # 这道拦截放在最前面，任何调用方（页面手动发送、outbox 重投、AI 自动回复）
        # 都无法绕过它把消息发到真实联系人或群。
        gate = str(getattr(settings, "WECHAT_RPA_SEND_ENABLED", "0")).strip().lower()
        if gate not in ("1", "true", "yes", "on"):
            return SendResult(
                False,
                "个人微信 RPA 发送已禁用（WECHAT_RPA_SEND_ENABLED=0）：本次未执行任何窗口操作，未向任何人发送")
        if not self.available():
            return SendResult(False, self._init_error or "微信 PCA 不可用")
        contact = (contact or "").strip()
        if not contact:
            return SendResult(False, "缺少接收人")
        try:
            # 发消息会驱动真实窗口（可能抢焦点），放线程池避免阻塞事件循环
            await asyncio.to_thread(self._pin_front)
            await asyncio.to_thread(self._wx.SendMsg, text, contact)
            self._remember_sent(text)
            self.sent += 1
            log(f"[wechat-pc] 已发送 → {contact}")
            # 只陈述可核验的事实：SendMsg 已执行且客户端未抛异常。
            # 不写「对方已收到」——RPA 拿不到已读回执，不能替对方确认。
            return SendResult(True, f"RPA SendMsg 已注入 → {contact}（客户端未抛异常）", "rpa")
        except Exception as e:
            self.last_error = str(e)
            log(f"[wechat-pc] 发送失败 → {contact}: {e}")
            return SendResult(False, f"微信 RPA 发送失败：{e}")

    # ------------------------------------------------------------------ 发送文件/图片
    async def send_file(self, contact: str, filepath: str) -> SendResult:
        """通过 RPA 向指定会话发送本机文件/图片（表情包转出的 PNG 也走这里）。

        与 send() 共用同一道 WECHAT_RPA_SEND_ENABLED 硬闸门。
        """
        gate = str(getattr(settings, "WECHAT_RPA_SEND_ENABLED", "0")).strip().lower()
        if gate not in ("1", "true", "yes", "on"):
            return SendResult(
                False,
                "个人微信 RPA 发送已禁用（WECHAT_RPA_SEND_ENABLED=0）：本次未执行任何窗口操作，未向任何人发送")
        if not self.available():
            return SendResult(False, self._init_error or "微信 PCA 不可用")
        contact = (contact or "").strip()
        filepath = (filepath or "").strip()
        if not contact:
            return SendResult(False, "缺少接收人")
        if not filepath or not os.path.exists(filepath):
            return SendResult(False, "待发送文件不存在")
        try:
            await asyncio.to_thread(self._pin_front)
            r = await asyncio.to_thread(self._wx.SendFiles, filepath, contact)
            if getattr(r, "ok", True) is False:
                return SendResult(False, f"微信 RPA 发送文件失败：{getattr(r, 'message', '') or '客户端返回失败'}")
            self.sent += 1
            log(f"[wechat-pc] 已发送文件 → {contact}: {os.path.basename(filepath)}")
            return SendResult(True, f"RPA SendFiles 已注入 → {contact}（客户端未抛异常）", "rpa")
        except Exception as e:
            self.last_error = str(e)
            log(f"[wechat-pc] 发送文件失败 → {contact}: {e}")
            return SendResult(False, f"微信 RPA 发送文件失败：{e}")

    # ------------------------------------------------------------------ 入站监听
    def start_listener(self, loop: asyncio.AbstractEventLoop,
                       on_message: Callable[[dict], Any]) -> bool:
        """启动后台监听线程。on_message 是协程函数，会在 loop 上被调度。"""
        if self._listening:
            return True
        if not self.available():
            log(f"[wechat-pc] 监听未启动：{self._init_error}")
            return False

        self._loop = loop
        self._on_message = on_message
        self._stop_flag.clear()

        def _worker() -> None:
            try:
                from wechatauto import WeChat  # noqa: F401
            except Exception:
                pass
            try:
                self._wx.AddListenAll(callback=self._on_wx_message)
                self._listening = True
                log("[wechat-pc] 入站监听已启动")
                self._wx.StartListening()
            except Exception as e:
                self._listening = False
                self.last_error = str(e)
                log(f"[wechat-pc] 监听异常：{e}\n{traceback.format_exc()}")

        self._listener_thread = threading.Thread(
            target=_worker, name="wechat-pc-listener", daemon=True)
        self._listener_thread.start()
        # AddListenAll/StartListening 内部要建 UIA 订阅，耗时不定（实测 3~8s），
        # 轮询等待而不是固定 sleep，避免误报「启动失败」
        deadline = time.time() + 8.0
        while time.time() < deadline:
            if self._listening:
                return True
            time.sleep(0.2)
        return self._listening

    def _on_wx_message(self, msg: Any, chat: Any = None) -> None:
        """wechatauto 回调（监听线程内）→ 投递回事件循环。"""
        try:
            content = self._extract_content(msg)
            if not content:
                return
            # 自己手机/电脑里发出的消息也会被全局监听读回来（msg.attr == 'self'）。
            # 2026-12-16：之前直接丢弃，导致「我在微信群里发消息，网页看不到」。
            # 现在改为带上 is_self 标记交给后端，由后端追加到该会话的右侧「我」气泡；
            # 若是网页刚通过 RPA 发出的（_is_self_sent 命中），仍然跳过避免重复。
            is_self = str(getattr(msg, "attr", "") or "").lower() == "self"
            # 剥发送者前缀 + 把 appmsg/sysmsg 等 XML 卡片转成 [图片]/[链接] 这类可读文本
            try:
                from .wechat_text import clean as _clean_wx
                content = _clean_wx(content)
            except Exception:
                pass
            if not content:
                return
            if self._is_self_sent(content):
                log(f"[wechat-pc] 跳过网页刚发出的消息回读：{content[:30]}")
                return
            payload = self._build_payload(msg, chat, content)
            # 实时图片/表情：把微信里的图保存到本地 uploads，随消息一起回传后端，
            # 网页气泡才能直接显示图片而不是只剩「[图片]」「[表情]」占位文字。
            # 只处理实时消息（启动回放的历史图片不去逐个点开预览，避免界面被刷屏）。
            try:
                mtype = str(getattr(msg, "type", "") or "").lower()
                txt = (content or "").strip()
                kind = ""
                if mtype == "image" or txt in ("[图片]", "图片"):
                    kind = "image"
                elif mtype in ("emotion", "emoji", "sticker") or txt in ("[表情]", "表情"):
                    kind = "emoji"
                if kind:
                    mt = getattr(msg, "create_time", None)
                    if isinstance(mt, (int, float)) and mt > 1e12:   # 兼容毫秒时间戳
                        mt = mt / 1000.0
                    fresh = (not isinstance(mt, (int, float)) or mt <= 0
                             or abs(time.time() - float(mt)) < 180)
                    if fresh:
                        chat_username = self._extract_attr(chat, ("who", "username"))
                        local_file = self._save_wx_media(msg, kind, chat_username)
                        if local_file:
                            payload["local_file"] = local_file
            except Exception as e:
                log(f"[wechat-pc] 保存微信图片/表情失败（不影响消息接收）：{e}")
            if is_self:
                payload["is_self"] = True
            self.received += 1
            self.last_message_at = time.time()
            if self._loop and self._on_message:
                asyncio.run_coroutine_threadsafe(self._on_message(payload), self._loop)
        except Exception as e:
            self.last_error = str(e)
            log(f"[wechat-pc] 处理入站消息失败：{e}")

    def _save_wx_media(self, msg: Any, kind: str, chat_username: str = "") -> str:
        """把微信图片/表情保存到 app/uploads，返回本地绝对路径（失败返回空串）。

        监听走的是 DB 消息，不能点击控件（msg.save() 会报「DB 消息不支持点击操作」）：
        - 图片：用 wechatauto.media.MediaDownloader 直接解密本地 .dat 文件；
        - 动画表情：优先从消息 XML 的 cdnurl 下载原图（实测返回明文 PNG/GIF），
          失败再退回界面截图 capture()。
        """
        updir = Path(__file__).resolve().parent / "uploads"
        try:
            updir.mkdir(parents=True, exist_ok=True)
        except Exception:
            return ""
        with self._media_lock:
            saved = ""
            if kind == "image":
                saved = self._download_wx_image(msg, chat_username, updir)
            else:
                saved = self._download_wx_emoji(msg, updir)
            if not saved:
                try:
                    if kind == "image":
                        saver = getattr(msg, "save", None)
                        if callable(saver):
                            r = saver(str(updir), timeout=8)
                            if isinstance(r, (str, Path)) and os.path.isfile(str(r)):
                                saved = str(r)
                            elif isinstance(r, dict) and r.get("status") == "成功":
                                d = r.get("data") or {}
                                p = (d.get("path") or d.get("filepath") or "") if isinstance(d, dict) else ""
                                if p and os.path.isfile(p):
                                    saved = p
                    else:
                        capturer = getattr(msg, "capture", None)
                        if callable(capturer):
                            p = capturer(str(updir))
                            if p and os.path.isfile(str(p)):
                                saved = str(p)
                except Exception as e:
                    log(f"[wechat-pc] wechatauto 保存媒体异常：{e}")
            if not saved:
                return ""
            try:
                ext = os.path.splitext(saved)[1].lower() or ".png"
                dst = updir / f"wx_{kind}_{int(time.time() * 1000)}_{uuid.uuid4().hex[:4]}{ext}"
                if os.path.abspath(saved) != os.path.abspath(str(dst)):
                    shutil.copyfile(saved, dst)
                    try:
                        os.remove(saved)
                    except Exception:
                        pass
                return str(dst)
            except Exception as e:
                log(f"[wechat-pc] 微信媒体落盘失败：{e}")
                return ""

    def _download_wx_image(self, msg: Any, chat_username: str, updir: Path) -> str:
        """图片：直接解密微信本地 .dat（只读本地库，不点界面、不抢焦点）。"""
        try:
            lid = getattr(msg, "local_id", None)
            db = getattr(self._wx, "_db", None)
            if lid is None or db is None or not chat_username:
                return ""
            from wechatauto.media import MediaDownloader  # type: ignore

            dl = self._media_dl
            if dl is None or getattr(dl, "db", None) is not db:
                # 首次需要提取图片密钥；拿不到就最多等 8 秒，不拖死监听线程
                dl = MediaDownloader(db, save_dir=str(updir), image_key_scan_timeout=8.0)
                self._media_dl = dl
            p = dl.download_image(chat_username, int(lid), save_dir=str(updir), tier="best")
            if p and os.path.isfile(str(p)):
                return str(p)
        except Exception as e:                                # noqa: BLE001
            log(f"[wechat-pc] 本地库解密图片失败，改走界面保存：{e}")
        return ""

    def _download_wx_emoji(self, msg: Any, updir: Path) -> str:
        """动画表情：XML 里带 cdnurl，CDN 上就是明文 PNG/GIF，直接下载留档。"""
        import re as _re
        import urllib.request
        try:
            raw = getattr(msg, "content", "") or ""
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8", "ignore")
            attrs = dict(_re.findall(r'(\w+)="([^"]*)"', str(raw)))
            url = (attrs.get("cdnurl") or attrs.get("externurl") or "").replace("&amp;", "&")
            if not url:
                return ""
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            data = urllib.request.urlopen(req, timeout=10).read()
            if data[:8] == b"\x89PNG\r\n\x1a\n" or data[:6] in (b"GIF87a", b"GIF89a"):
                ext = ".gif" if data[:3] == b"GIF" else ".png"
            elif data[:3] == b"\xff\xd8\xff":
                ext = ".jpg"
            elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
                ext = ".webp"
            else:
                return ""
            p = updir / f"wx_emoji_dl_{int(time.time() * 1000)}_{uuid.uuid4().hex[:4]}{ext}"
            p.write_bytes(data)
            return str(p)
        except Exception as e:                                # noqa: BLE001
            log(f"[wechat-pc] 表情 CDN 下载失败，改走界面截图：{e}")
            return ""

    def _build_payload(self, msg: Any, chat: Any = None, content: str = "") -> dict:
        """构造入站 payload。

        chat = 会话显示名（群名或对方昵称），前端按它聚合同一个对话；
        sender = 这条消息真正的发言人（群聊时是成员昵称，单聊时就是对方）。
        旧版把 sender 也写成会话名，导致群里所有人看起来都叫同一个名字。
        会话类型从 wechatauto 回调的 chat.who 取 —— 它是会话 username：
        群聊以 @chatroom 结尾，单聊是 wxid_xxx / 微信号。
        """
        # 兼容旧调用 _build_payload(chat, content)
        if chat is None or (content == "" and not hasattr(chat, "nickname")
                            and not hasattr(chat, "who")):
            if isinstance(chat, str):
                msg, chat, content = None, msg, chat
        chat_name = (self._extract_attr(chat, ("nickname", "name")) or "微信联系人")
        speaker = ""
        for attr in ("sender", "sender_remark"):
            v = getattr(msg, attr, None)
            if isinstance(v, str) and v.strip():
                speaker = v.strip()
                break
        if not speaker:
            speaker = chat_name
        payload = {
            "platform": "wechat",
            "sender": speaker,
            "chat": chat_name,
            "content": content,
        }
        # 微信本地消息时间（秒级）：后端用它区分「实时消息」与「监听启动回放的历史」，
        # 避免把用户连续发送的相同内容（例如两次 [大哭]）当成回放重复丢掉。
        msg_time = getattr(msg, "create_time", None)
        if isinstance(msg_time, (int, float)) and msg_time > 0:
            payload["msg_time"] = float(msg_time)
        sender_wxid = str(getattr(msg, "sender_wxid", "") or "").strip()
        chat_username = self._extract_attr(chat, ("who", "username"))
        if chat_username:
            is_group = "@chatroom" in chat_username
            payload["chat_type"] = "group" if is_group else "p2p"
            if is_group:
                n = self._group_member_count(chat_username, chat)
                if n:
                    payload["member_count"] = n
            elif sender_wxid:
                payload["peer_id"] = sender_wxid
        return payload

    _GROUP_COUNT_TTL = 600.0  # 秒：群人数缓存有效期

    def _group_member_count(self, username: str, chat: Any) -> Optional[int]:
        """群成员数（wechatauto 的 GetGroupMembers 只读本地库，实测 ~10ms）。

        带缓存避免每个群的每条消息都读一次库；读不到就返回 None，
        宁可不显示人数也不编数字。
        """
        now = time.time()
        hit = self._group_count_cache.get(username)
        if hit and now - hit[1] < self._GROUP_COUNT_TTL:
            return hit[0] or None
        n = 0
        try:
            getter = getattr(chat, "GetGroupMembers", None)
            if callable(getter):
                n = len(getter() or [])
        except Exception:
            n = 0
        self._group_count_cache[username] = (n, now)
        return n or None

    @staticmethod
    def _extract_attr(obj: Any, names: tuple[str, ...]) -> str:
        for n in names:
            v = getattr(obj, n, None)
            if isinstance(v, str) and v.strip():
                return v.strip()
        if isinstance(obj, dict):
            for n in names:
                v = obj.get(n)
                if isinstance(v, str) and v.strip():
                    return v.strip()
        return ""

    @classmethod
    def _extract_content(cls, msg: Any) -> str:
        """兼容 str / dict / 对象 三种消息形态。"""
        if isinstance(msg, str):
            return msg.strip()
        if isinstance(msg, dict):
            for k in ("content", "text", "msg", "message"):
                v = msg.get(k)
                if isinstance(v, str) and v.strip():
                    return v.strip()
            return ""
        for n in ("content", "text", "msg"):
            v = getattr(msg, n, None)
            if isinstance(v, str) and v.strip():
                return v.strip()
        s = str(msg)
        return "" if s.startswith("<") else s.strip()

    def stop_listener(self) -> None:
        self._stop_flag.set()
        self._listening = False
        try:
            if self._wx and hasattr(self._wx, "RemoveListenAll"):
                self._wx.RemoveListenAll()
        except Exception:
            pass
        log("[wechat-pc] 入站监听已停止")


wechat_pc = WeChatPCRPA()
