"""wecom_aibot_connector.py — 企业微信「智能机器人 · API 模式 · 长连接」

这是层次③（对通讯录成员一对一收发）在企业微信上的正解。
此前试过的三条路都被企业微信的安全机制挡住：

  · 自建应用 message/send   → 60020，要求「企业可信IP」
  · 可信IP 输入框           → 被锁死，要求先有「企业主体备案域名」
  · 接收消息服务器 URL      → cpolar 域名主体为第三方，被拒

智能机器人走的是另一套入口，上述三条限制一条都不涉及：
  · 连接：wss://openws.work.weixin.qq.com
  · 凭证：BotID + Secret（长连接专用，与自建应用/客服的 Secret 不通用）
  · 无需公网 IP、无需备案域名、无需消息加解密

协议（企业微信开发者中心 60904 / 62155 / 62158）：
  订阅   {"cmd":"aibot_subscribe","headers":{"req_id":...},"body":{"bot_id":...,"secret":...}}
  收消息 {"cmd":"aibot_msg_callback","headers":{"req_id":...},"body":{
            msgid, aibotid, chatid, chattype(single|group),
            from:{userid}, msgtype, text:{content}}}
  发消息 {"cmd":"aibot_send_msg","headers":{"req_id":...},"body":{
            chatid, chat_type(1单聊/2群聊), msgtype:"markdown",
            markdown:{content}}}
  回执   {"headers":{"req_id":...},"errcode":0,"errmsg":"ok"}   （无 cmd 字段）

约束（写进代码也写进材料）：
  · 同一机器人同时只允许 1 条长连接，新连接会踢掉旧连接 → 只做主备不并发
  · 心跳 30s，否则被服务端回收
  · 单会话 30 条/分钟、1000 条/小时
  · 主动推送的前提是「用户先在会话里给机器人发过消息」，纯冷启动推不出去
"""
from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import hashlib
import json
import logging
import threading
import time
import uuid

import websockets

from .config import settings
from .connectors import SendResult

log = logging.getLogger("wecom-aibot")

WSS_URL = "wss://openws.work.weixin.qq.com"
HEARTBEAT_SECONDS = 30.0      # 官方建议值，低于它会被回收
SEND_TIMEOUT = 12.0
CONNECT_TIMEOUT = 15.0
MAX_BACKOFF = 60.0

# ---- 运行态 ----
_state_lock = threading.Lock()
_loop: asyncio.AbstractEventLoop | None = None
_ws = None
_thread: threading.Thread | None = None
_running = False
_subscribed = False
_pending: dict[str, asyncio.Future] = {}
_on_message = None

_stats = {
    "connected_at": 0.0,
    "last_in_at": 0.0,
    "last_out_at": 0.0,
    "in_count": 0,
    "out_count": 0,
    "reconnects": 0,
    "last_error": "",
    "last_pong_at": 0.0,
    # 最近收到的原始帧摘要（cmd/chattype/时间），排障时用来判断「平台到底推没推」
    "recent_frames": [],
}
_ping_waiters: dict[str, asyncio.Future] = {}


# ------------------------------------------------------------------ 凭证
def _bot_id() -> str:
    return (getattr(settings, "WECOM_AIBOT_BOT_ID", "") or "").strip()


def _secret() -> str:
    return (getattr(settings, "WECOM_AIBOT_SECRET", "") or "").strip()


def is_configured() -> bool:
    return bool(_bot_id() and _secret())


def is_running() -> bool:
    """订阅成功才算真正可用；仅线程活着不算。"""
    return bool(_running and _subscribed)


def status() -> dict:
    return {
        "configured": is_configured(),
        "running": is_running(),
        "thread_alive": bool(_thread and _thread.is_alive()),
        "connected_at": _stats["connected_at"],
        "last_in_at": _stats["last_in_at"],
        "last_out_at": _stats["last_out_at"],
        "in_count": _stats["in_count"],
        "out_count": _stats["out_count"],
        "reconnects": _stats["reconnects"],
        "last_error": _stats["last_error"],
        "last_pong_at": _stats["last_pong_at"],
        "recent_frames": list(_stats["recent_frames"][-8:]),
    }


def set_message_handler(fn) -> None:
    """fn(payload: dict) —— 同步回调，由 main.py 包装成入库 + WebSocket 推送。"""
    global _on_message
    _on_message = fn


def reload_credentials() -> None:
    """界面改完 BotID/Secret 后调用：重启长连接让新凭证立即生效。"""
    if _running:
        stop()
        start()


# ------------------------------------------------------------------ 发送
async def _do_send_frame(chatid: str, chat_type: int, msgtype: str, content: dict) -> dict:
    """通用 aibot_send_msg：msgtype = markdown / image / file，content 为对应内容体。"""
    ws = _ws
    if ws is None or not _subscribed:
        raise RuntimeError("企业微信智能机器人长连接未就绪")

    req_id = uuid.uuid4().hex
    fut: asyncio.Future = asyncio.get_running_loop().create_future()
    _pending[req_id] = fut
    frame = {
        "cmd": "aibot_send_msg",
        "headers": {"req_id": req_id},
        "body": {
            "chatid": chatid,
            "chat_type": chat_type,
            "msgtype": msgtype,
            msgtype: content,
        },
    }
    try:
        await ws.send(json.dumps(frame, ensure_ascii=False))
        resp = await asyncio.wait_for(fut, timeout=SEND_TIMEOUT)
    finally:
        _pending.pop(req_id, None)

    code = resp.get("errcode", 0)
    if code not in (0, None):
        raise RuntimeError(f"errcode={code} {resp.get('errmsg', '')}".strip())
    return resp


def _do_send(chatid: str, chat_type: int, text: str) -> dict:
    return _do_send_frame(chatid, chat_type, "markdown", {"content": text})


def _request_sync(cmd: str, body: dict, timeout: float = 20.0) -> dict:
    """同步发一条带 body 的长连接命令并等待回执（上传素材等场景用）。"""
    if not is_configured():
        raise RuntimeError("未配置智能机器人 Bot ID / Secret")
    loop = _loop
    if loop is None or not is_running():
        raise RuntimeError("智能机器人长连接未建立，请先在应用页点「连接」")

    async def _call() -> dict:
        ws = _ws
        if ws is None or not _subscribed:
            raise RuntimeError("企业微信智能机器人长连接未就绪")
        req_id = uuid.uuid4().hex
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        _pending[req_id] = fut
        try:
            await ws.send(json.dumps(
                {"cmd": cmd, "headers": {"req_id": req_id}, "body": body},
                ensure_ascii=False))
            return await asyncio.wait_for(fut, timeout=timeout)
        finally:
            _pending.pop(req_id, None)

    try:
        task = asyncio.run_coroutine_threadsafe(_call(), loop)
        resp = task.result(timeout=timeout + 5)
    except concurrent.futures.TimeoutError:
        raise RuntimeError("企业微信智能机器人响应超时")
    code = (resp or {}).get("errcode", 0)
    if code not in (0, None):
        raise RuntimeError(f"errcode={code} {resp.get('errmsg', '')}".strip())
    return resp or {}


# 长连接上传临时素材：单分片 ≤512KB（Base64 前），最多 100 片；这里留余量取 480KB
_MEDIA_CHUNK = 480 * 1024
_MEDIA_LIMIT_MB = {"image": 10, "voice": 2, "video": 10, "file": 20}


def upload_media(filename: str, content: bytes, media_type: str = "file") -> str:
    """三步上传临时素材（init → chunk → finish），返回 media_id（3 天有效）。"""
    limit = _MEDIA_LIMIT_MB.get(media_type, 20)
    if len(content) > limit * 1024 * 1024:
        raise RuntimeError(f"文件超过企业微信 {limit}MB 媒体上限")
    total_chunks = max(1, (len(content) + _MEDIA_CHUNK - 1) // _MEDIA_CHUNK)
    if total_chunks > 100:
        raise RuntimeError("文件分片数超过企业微信上限（100 片）")
    init = _request_sync("aibot_upload_media_init", {
        "type": media_type,
        "filename": filename,
        "total_size": len(content),
        "total_chunks": total_chunks,
        "md5": hashlib.md5(content).hexdigest(),
    })
    upload_id = ((init.get("body") or {}).get("upload_id") or "").strip()
    if not upload_id:
        raise RuntimeError("企业微信上传初始化未返回 upload_id")
    for i in range(total_chunks):
        chunk = content[i * _MEDIA_CHUNK:(i + 1) * _MEDIA_CHUNK]
        _request_sync("aibot_upload_media_chunk", {
            "upload_id": upload_id,
            "chunk_index": i,
            "base64_data": base64.b64encode(chunk).decode("ascii"),
        })
    fin = _request_sync("aibot_upload_media_finish", {"upload_id": upload_id})
    media_id = ((fin.get("body") or {}).get("media_id") or "").strip()
    if not media_id:
        raise RuntimeError("企业微信上传完成未返回 media_id")
    return media_id


def send_media_to_chat(chatid: str, chat_type: int, media_type: str,
                       filename: str, content: bytes) -> SendResult:
    """向群/单聊发送图片或文件：先上传临时素材，再 aibot_send_msg(image/file)。"""
    if not is_configured():
        return SendResult(False, "未配置智能机器人 Bot ID / Secret")
    if not is_running():
        return SendResult(False, "智能机器人长连接未建立，请先在应用页点「连接」")
    chatid = (chatid or "").strip()
    if not chatid:
        return SendResult(False, "缺少企业微信会话 chatid / 成员 userid")
    mt = media_type if media_type in ("image", "file") else "file"
    try:
        media_id = upload_media(filename, content, mt)
        body = ({"media_id": media_id} if mt == "image"
                else {"media_id": media_id})
        resp = _request_sync("aibot_send_msg", {
            "chatid": chatid,
            "chat_type": chat_type,
            "msgtype": mt,
            mt: body,
        }, timeout=SEND_TIMEOUT)
    except Exception as e:
        return SendResult(False, f"企业微信智能机器人发送媒体失败：{e}")
    _stats["out_count"] += 1
    _stats["last_out_at"] = time.time()
    code = (resp or {}).get("errcode", 0)
    kind = "图片" if mt == "image" else "文件"
    return SendResult(True, f"企业微信智能机器人已送达{kind}到 {chatid}（errcode={code}）")


def _send_sync(chatid: str, chat_type: int, text: str) -> SendResult:
    if not is_configured():
        return SendResult(False, "未配置智能机器人 Bot ID / Secret")
    loop = _loop
    if loop is None or not is_running():
        return SendResult(False, "智能机器人长连接未建立，请先在应用页点「连接」")
    try:
        task = asyncio.run_coroutine_threadsafe(_do_send(chatid, chat_type, text), loop)
        resp = task.result(timeout=SEND_TIMEOUT + 5)
    except concurrent.futures.TimeoutError:
        return SendResult(False, "企业微信智能机器人响应超时")
    except Exception as e:
        return SendResult(False, f"企业微信智能机器人发送失败：{e}")
    _stats["out_count"] += 1
    _stats["last_out_at"] = time.time()
    # 回执以平台返回码为准，不自己编「已送达」
    code = (resp or {}).get("errcode", 0)
    return SendResult(True, f"企业微信智能机器人已送达 {chatid}（errcode={code}）")


def send_to_user(userid: str, text: str) -> SendResult:
    """单聊：chatid 直接填成员 userid，chat_type=1。"""
    return _send_sync((userid or "").strip(), 1, text)


def send_to_chat(chatid: str, text: str) -> SendResult:
    """群聊：chatid 填回调里拿到的 chatid，chat_type=2。"""
    return _send_sync((chatid or "").strip(), 2, text)


# ------------------------------------------------------------------ 入站
def _extract_text(body: dict) -> str:
    mtype = (body.get("msgtype") or "text").lower()
    if mtype == "text":
        return (body.get("text") or {}).get("content", "") or ""
    if mtype == "voice":
        # 长连接模式下语音已由企业微信转成文本（voice.content）。
        # 注意：语音/图片回调仅支持单聊；群里发语音企业微信不会推送。
        # 若 voice.content 为空，说明企业微信侧没转写出文本（如未开启自动转文字/无声音），
        # 此时保留占位并记日志，绝不伪造文本。
        return ((body.get("voice") or {}).get("content") or "").strip() or "[语音]"
    if mtype == "mixed":
        parts = []
        for item in ((body.get("mixed") or {}).get("msg_item") or []):
            if item.get("msgtype") == "text":
                parts.append((item.get("text") or {}).get("content", ""))
            elif item.get("msgtype") == "voice":
                v = (item.get("voice") or {}).get("content", "")
                if v:
                    parts.append(v)
        return " ".join(p for p in parts if p) or "[图文混排]"
    if mtype == "image":
        return "[图片]"
    if mtype in ("emotion", "sticker"):
        return "[表情]"
    if mtype == "file":
        f = body.get("file") or {}
        return f"[文件] {f.get('filename', '')}".strip()
    if mtype == "video":
        return "[视频]"
    return f"[{mtype} 消息]"


def _collect_media(body: dict) -> list[dict]:
    """提取入站图片/表情等媒体（任何带 url + aeskey 的结构体都收）。

    官方支持的类型：image（单聊）、mixed（图文混排里的 image）；
    另外若企业微信把表情包/其他媒体以 url+aeskey 下发，也一并按图片处理。
    """
    out: list[dict] = []
    mtype = (body.get("msgtype") or "").lower()
    seen: set[str] = set()

    def _add(img: dict, kind: str = "image") -> None:
        if isinstance(img, dict) and img.get("url"):
            url = img.get("url") or ""
            if url in seen:
                return
            seen.add(url)
            out.append({"kind": kind, "url": url, "aeskey": img.get("aeskey") or ""})

    if mtype == "mixed":
        for item in ((body.get("mixed") or {}).get("msg_item") or []):
            if isinstance(item, dict) and item.get("msgtype") in ("image", "emotion", "sticker"):
                kind = "emotion" if item.get("msgtype") in ("emotion", "sticker") else "image"
                _add(item.get(item.get("msgtype") or "image") or {}, kind)
    else:
        # 单聊 image / 以及任何未知类型里带 url+aeskey 的字段（比如表情包）
        for key, val in body.items():
            if key in ("quote", "raw"):
                continue
            if isinstance(val, dict) and val.get("url") and val.get("aeskey"):
                kind = "emotion" if key in ("emotion", "sticker") or mtype in ("emotion", "sticker") else "image"
                _add(val, kind)
        # 引用消息里的图片也收（用户引用带图消息再发文字时，引用图一并留档）
        quote = body.get("quote")
        if isinstance(quote, dict) and quote.get("image"):
            _add(quote.get("image") or {}, "quote")
    return out


def _decrypt_media(data: bytes, aeskey: str) -> bytes:
    """按企业微信长连接文档解密多媒体资源：AES-256-CBC，key=base64(aeskey)，iv=key[:16]。

    不用 pycryptodome：本机应用控制策略会拦截它的原生 .pyd，且 feishu 连接器已注入
    Crypto 桩模块（一调用就抛 RuntimeError）。这里走纯 Python 的 app/pure_aes.py。
    """
    from .pure_aes import decrypt_cbc
    raw_key = (aeskey or "").strip()
    if not raw_key:
        return data
    key = b""
    try:
        key = base64.b64decode(raw_key + "=" * (-len(raw_key) % 4))
    except Exception:
        key = b""
    if len(key) != 32:
        try:
            key = bytes.fromhex(raw_key)
        except Exception:
            key = b""
    if len(key) not in (16, 32):
        raise ValueError(f"aeskey 长度不合法（{len(raw_key)}）")
    return decrypt_cbc(data, key, key[:16])


def download_media(url: str, aeskey: str = "") -> bytes:
    """下载企业微信智能机器人入站图片并解密（url 5 分钟内有效）。"""
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = resp.read()
    return _decrypt_media(data, aeskey) if aeskey else data


def _handle_inbound(frame: dict) -> None:
    body = frame.get("body") or {}
    userid = ((body.get("from") or {}).get("userid") or "").strip()
    chattype = (body.get("chattype") or "single").lower()
    chatid = (body.get("chatid") or "").strip()
    text = _extract_text(body)
    media = _collect_media(body)

    payload = {
        "platform": "wecom",
        "source": "wecom_aibot",
        "sender": userid or "企业微信成员",
        "text": text,
        "msgtype": (body.get("msgtype") or "").lower(),
        "msg_id": body.get("msgid", ""),
        "chat": (f"企业微信群 {chatid}" if chattype == "group" else ""),
        # conv_id 同时承载「回复目标 + 会话类型」，因为 messages 表只持久化 conv_id：
        #   aibot:u:{userid} → 单聊，回本人
        #   aibot:g:{chatid} → 群聊，回那群
        "conv_id": (f"aibot:g:{chatid}" if chattype == "group"
                    else f"aibot:u:{userid}"),
        "to_id": userid,
        "chat_type": chattype,
        "media": media,
        "raw": body,
    }
    _stats["in_count"] += 1
    _stats["last_in_at"] = time.time()
    mtype = payload["msgtype"]
    log.info("收到智能机器人消息 user=%s type=%s msgtype=%s len=%d 媒体=%d",
             userid, chattype, mtype or "?", len(text), len(media))
    # 语音 / 媒体 / 未知类型：把关键结构打进日志，便于核对企业微信实际下发字段
    # （语音只看 voice 对象，图片只看有几个 url，不打印完整签名 URL）
    if mtype == "voice":
        v = body.get("voice") or {}
        log.info("语音回调明细：voice字段=%s content长度=%d chattype=%s",
                 sorted(v.keys()) if isinstance(v, dict) else type(v).__name__,
                 len((v.get("content") or "") if isinstance(v, dict) else ""), chattype)
    elif mtype not in ("text", "mixed"):
        keys = sorted(k for k in body.keys() if k not in ("from", "aibotid"))
        log.info("非文本回调明细：msgtype=%s 字段=%s", mtype, keys)
    if _on_message:
        try:
            _on_message(payload)
        except Exception:
            log.exception("智能机器人入站处理失败")


def _resolve_pending(frame: dict) -> None:
    cmd = (frame.get("cmd") or "").lower()
    if cmd == "pong":
        for fut in list(_ping_waiters.values()):
            if not fut.done():
                fut.set_result(frame)
        return
    req_id = ((frame.get("headers") or {}).get("req_id") or "")
    fut = _pending.get(req_id) or _ping_waiters.get(req_id)
    if fut and not fut.done():
        fut.set_result(frame)


def _fail_pending(reason: str) -> None:
    for req_id, fut in list(_pending.items()):
        if not fut.done():
            fut.set_exception(RuntimeError(reason))
        _pending.pop(req_id, None)
    for req_id, fut in list(_ping_waiters.items()):
        if not fut.done():
            fut.set_exception(RuntimeError(reason))
        _ping_waiters.pop(req_id, None)


def _note_frame(frame: dict) -> None:
    """记录最近收到的原始帧摘要，方便判断「平台到底推没推」。"""
    body = frame.get("body") or {}
    item = {
        "t": time.strftime("%H:%M:%S"),
        "cmd": frame.get("cmd") or "",
        "chattype": body.get("chattype") or "",
        "msgtype": body.get("msgtype") or "",
        "errcode": frame.get("errcode"),
    }
    frames = _stats["recent_frames"]
    frames.append(item)
    if len(frames) > 8:
        del frames[:-8]


# ------------------------------------------------------------------ 连接
async def _heartbeat(ws) -> None:
    """应用层心跳：每 30s 发 {"cmd":"ping"}，服务端回 pong。

    企业微信长连接要求的是应用层 ping 帧；用 WebSocket 协议层 ws.ping()
    会因服务端不回协议层 pong 而 10s 超时，导致每 ~3 分钟被主动断开一次，
    断线窗口里的回调直接丢失。"""
    loop = asyncio.get_running_loop()
    while True:
        await asyncio.sleep(HEARTBEAT_SECONDS)
        req_id = uuid.uuid4().hex
        fut: asyncio.Future = loop.create_future()
        _ping_waiters[req_id] = fut
        try:
            await ws.send(json.dumps({
                "cmd": "ping",
                "headers": {"req_id": req_id},
            }))
            await asyncio.wait_for(fut, timeout=10)
            _stats["last_pong_at"] = time.time()
        except Exception as e:
            log.warning("智能机器人心跳失败，主动断开以触发重连：%s", e)
            try:
                await ws.close()
            except Exception:
                pass
            return
        finally:
            _ping_waiters.pop(req_id, None)


async def _session() -> None:
    """一次连接的完整生命周期：建连 → 订阅 → 收帧 → 心跳保活。"""
    global _ws, _subscribed

    async with websockets.connect(
        WSS_URL,
        ping_interval=None,          # 心跳自己按 30s 管，避免库与官方节奏打架
        open_timeout=CONNECT_TIMEOUT,
        close_timeout=5,
        max_size=16 * 1024 * 1024,
    ) as ws:
        _ws = ws
        _subscribed = False

        await ws.send(json.dumps({
            "cmd": "aibot_subscribe",
            "headers": {"req_id": uuid.uuid4().hex},
            "body": {"bot_id": _bot_id(), "secret": _secret()},
        }, ensure_ascii=False))

        raw = await asyncio.wait_for(ws.recv(), timeout=CONNECT_TIMEOUT)
        ack = json.loads(raw) if isinstance(raw, (str, bytes)) else {}
        if isinstance(ack, dict) and "errcode" in ack and ack.get("errcode") != 0:
            raise RuntimeError(
                f"订阅被拒 errcode={ack.get('errcode')} {ack.get('errmsg', '')}".strip())

        _subscribed = True
        _stats["connected_at"] = time.time()
        log.info("企业微信智能机器人长连接已订阅成功 bot=%s", _bot_id()[:12])

        hb = asyncio.create_task(_heartbeat(ws))
        try:
            async for raw in ws:
                try:
                    frame = json.loads(raw)
                except Exception:
                    continue
                cmd = frame.get("cmd") or ""
                rid = ((frame.get("headers") or {}).get("req_id") or "")
                is_ping_ack = bool(rid and rid in _ping_waiters)
                if cmd != "pong" and not is_ping_ack:
                    _note_frame(frame)
                if cmd == "aibot_msg_callback":
                    _handle_inbound(frame)
                elif cmd == "aibot_event_callback":
                    log.info("智能机器人事件：%s", frame.get("body"))
                elif cmd == "pong" or is_ping_ack:
                    _resolve_pending(frame)
                else:
                    log.info("智能机器人收到未识别帧：cmd=%s", cmd or frame)
                    _resolve_pending(frame)
        finally:
            hb.cancel()


async def _runner() -> None:
    global _ws, _subscribed
    backoff = 2.0
    while _running:
        try:
            await _session()
            backoff = 2.0
        except asyncio.CancelledError:
            raise
        except Exception as e:
            _stats["last_error"] = f"{type(e).__name__}: {e}"
            _stats["reconnects"] += 1
            log.warning("智能机器人长连接中断，%.0fs 后重连：%s", backoff, e)
        finally:
            _ws = None
            _subscribed = False
            _fail_pending("长连接已断开")
        if not _running:
            break
        await asyncio.sleep(backoff)
        backoff = min(backoff * 2, MAX_BACKOFF)


async def _shutdown() -> None:
    ws = _ws
    if ws is not None:
        try:
            await ws.close()
        except Exception:
            pass


# ------------------------------------------------------------------ 启停
def start(on_message=None, wait: float = 12.0) -> bool:
    global _on_message, _running, _thread
    if on_message is not None:
        _on_message = on_message
    if not is_configured():
        log.warning("智能机器人未配置 Bot ID / Secret，跳过启动")
        return False

    with _state_lock:
        if _running and _thread and _thread.is_alive():
            return is_running()
        _running = True

    def _boot():
        global _loop
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        _loop = loop
        try:
            loop.run_until_complete(_runner())
        except Exception:
            log.exception("智能机器人事件循环异常退出")
        finally:
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:
                pass
            loop.close()

    _thread = threading.Thread(target=_boot, name="wecom-aibot", daemon=True)
    _thread.start()

    deadline = time.time() + wait
    while time.time() < deadline:
        if _subscribed:
            return True
        if not _running:
            break
        time.sleep(0.1)
    return _subscribed


def stop() -> None:
    global _running, _thread, _loop
    with _state_lock:
        _running = False
        loop, thread = _loop, _thread
        _loop = None
        _thread = None
    if loop and thread and thread.is_alive():
        try:
            asyncio.run_coroutine_threadsafe(_shutdown(), loop).result(timeout=5)
        except Exception:
            pass
        thread.join(timeout=6)
    log.info("企业微信智能机器人长连接已停止")
