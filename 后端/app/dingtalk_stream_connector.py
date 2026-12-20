"""dingtalk_stream_connector.py — 钉钉企业内部应用（Stream 长连接，双向收发）

与 connectors/__init__.py 里的 DingTalkConnector（自定义机器人 Webhook，只能发）互补：
  - 本连接器基于钉钉官方 dingtalk-stream SDK，建立长连接（无需公网回调）
  - 群/单聊里 @机器人 → 收到消息 → 回调 on_message → 归一化 + AI 分类 + WS 推送
  - 页面回复钉钉消息 → 主动调机器人发消息 OpenAPI → 真发回群里

凭据：DINGTALK_APP_KEY / DINGTALK_APP_SECRET（企业内部应用 Client ID / Secret）
"""
from __future__ import annotations

import asyncio
import json
import logging
import platform
import threading
import time

import httpx

from .config import settings
from . import db

log = logging.getLogger("dingtalk-stream-connector")

_APP_KEY = ""
_APP_SECRET = ""

# 懒加载 dingtalk_stream（装了 SDK 才 import，避免模拟/无凭据时崩）
_stream_client = None
_client_ready = False

# 运行状态：线程引用 + 停止标志，供"应用连接"页真正启停长连接
_stream_thread: threading.Thread | None = None
_stop_event = threading.Event()
_running = False
# 真实的 WebSocket 连接态（排障用：线程活着 ≠ 长连接真通着）
_ws_connected = False
_ws_connected_at = 0.0
_last_message_at = 0.0


def _ws_alive(client) -> bool:
    """检查 SDK client 底层的 WebSocket 是否处于打开状态（兼容新旧 websockets）。"""
    try:
        ws = getattr(client, "websocket", None)
        if ws is None:
            return False
        closed = getattr(ws, "closed", None)
        if isinstance(closed, bool):
            return not closed
        state = getattr(ws, "state", None)
        if state is not None:
            # websockets>=14: State.OPEN 是 IntEnum，str() 出来是 "1"，必须取 .name
            return str(getattr(state, "name", state)).upper() == "OPEN"
        return True
    except Exception:                                        # noqa: BLE001
        return False


def status() -> dict:
    """钉钉长连接运行态：线程、WebSocket、最后收到回调时间。"""
    return {
        "running": is_running(),
        "configured": is_configured(),
        "ws_connected": bool(_ws_connected),
        "ws_connected_at": _ws_connected_at,
        "last_message_at": _last_message_at,
    }


def _ensure_credentials() -> None:
    """确保模块级凭据已从 settings 载入。

    _APP_KEY/_APP_SECRET 原本只在建立长连接时赋值，导致「通讯录/主动发消息」
    在不启动长连接的场景下拿到空值。这里按需补齐（settings 已含界面覆盖值）。
    """
    global _APP_KEY, _APP_SECRET
    if not _APP_KEY:
        _APP_KEY = settings.DINGTALK_APP_KEY
    if not _APP_SECRET:
        _APP_SECRET = settings.DINGTALK_APP_SECRET


def reload_credentials() -> None:
    """界面改完 Client ID/Secret 后调用：刷新模块变量并清空 token 缓存。
    长连接本身需要重新 start 才生效，这里只保证 OpenAPI（通讯录/发消息）立即可用。"""
    global _APP_KEY, _APP_SECRET, _client_ready, _stream_client
    _APP_KEY = settings.DINGTALK_APP_KEY
    _APP_SECRET = settings.DINGTALK_APP_SECRET
    _client_ready = False
    _stream_client = None
    _token_cache["token"] = ""
    _token_cache["expire"] = 0.0
    _oapi_token_cache["token"] = ""
    _oapi_token_cache["expire"] = 0.0
    log.info("钉钉凭据已热重载：appKey=%s",
             (_APP_KEY[:6] + "…") if _APP_KEY else "(空)")


def _init_sdk():
    """首次调用时 import SDK 并返回可用状态。未装 SDK 或未配凭据返回 None。"""
    global _stream_client, _client_ready, _APP_KEY, _APP_SECRET
    if _client_ready:
        return _stream_client
    _APP_KEY = settings.DINGTALK_APP_KEY
    _APP_SECRET = settings.DINGTALK_APP_SECRET
    if not (_APP_KEY and _APP_SECRET):
        _client_ready = True
        return None
    try:
        from dingtalk_stream import ChatbotHandler, ChatbotMessage
        from dingtalk_stream.credential import Credential
        from dingtalk_stream.stream import DingTalkStreamClient
        from dingtalk_stream.frames import AckMessage
    except Exception as e:  # SDK 未安装
        log.warning("dingtalk-stream SDK 未安装：%s", e)
        _client_ready = True
        return None

    handler = _build_handler(ChatbotHandler, ChatbotMessage, AckMessage)
    credential = Credential(_APP_KEY, _APP_SECRET)
    client = DingTalkStreamClient(credential)
    client.register_callback_handler('/v1.0/im/bot/messages/get', handler)
    # 撤回事件订阅（群聊撤回机器人可见消息时推送；部分企业应用需在开放平台
    # 「事件订阅」里勾选「群聊消息撤回」后才会推送）
    try:
        recall_handler = _build_recall_handler(AckMessage)
        client.register_callback_handler('/v1.0/im/bot/messages/recall', recall_handler)
    except Exception as e:
        log.warning("注册撤回事件处理器失败（不影响收发）: %s", e)
    _stream_client = client
    _client_ready = True
    return client


def _build_handler(ChatbotHandler, ChatbotMessage, AckMessage):
    """构造回调 handler。on_message 接收原始 dict，交给外部注入的处理函数。"""
    class _Handler(ChatbotHandler):
        async def process(self, message):
            try:
                data = message.data
                if isinstance(data, dict):
                    incoming = ChatbotMessage.from_dict(data)
                else:
                    incoming = data
                # 外部注入的业务处理（main.py 里设置）
                global _last_message_at
                _last_message_at = time.time()
                log.info("收到钉钉回调：type=%s sender=%s",
                         getattr(incoming, "message_type", ""),
                         getattr(incoming, "sender_nick", ""))
                if _on_message:
                    _on_message(incoming)
            except Exception as e:
                log.exception("处理钉钉消息异常: %s", e)
            return AckMessage.STATUS_OK, 'OK'

    return _Handler()


def _build_recall_handler(AckMessage):
    """撤回事件回调 handler（事件订阅，裸 dict，不是 ChatbotMessage）。
    必须继承 SDK 的 CallbackHandler（pre_start/post_start 生命周期钩子）。"""
    from dingtalk_stream import CallbackHandler

    class _RecallHandler(CallbackHandler):
        async def process(self, callback_message):
            try:
                data = getattr(callback_message, "data", None)
                if isinstance(data, str):
                    data = json.loads(data)
                log.info("收到钉钉撤回事件: %s", data)
                if _on_recall and isinstance(data, dict):
                    _on_recall(data)
            except Exception as e:
                log.exception("处理钉钉撤回事件异常: %s", e)
            return AckMessage.STATUS_OK, 'OK'

    return _RecallHandler()


# 外部注入：收到钉钉消息时的处理函数（main.py 在启动时设置）
_on_message = None
_on_recall = None


def set_message_handler(fn):
    global _on_message
    _on_message = fn


def set_recall_handler(fn):
    global _on_recall
    _on_recall = fn


def start_stream_forever():
    """在后台线程里跑 Stream 长连接（阻塞式）。无凭据时直接返回。"""
    global _running
    client = _init_sdk()
    if not client:
        log.info("未配置钉钉企业应用凭据，跳过 Stream 接收")
        _running = False
        return
    log.info("钉钉 Stream 长连接启动中（clientId=%s）...", _APP_KEY)
    _running = True
    try:
        # 在独立线程里跑，主线程轮询 stop_event，停止时关闭 client 触发退出
        def _run():
            try:
                client.start_forever()
            except Exception as e:
                log.info("钉钉 Stream 连接结束: %s", e)
        worker = threading.Thread(target=_run, daemon=True, name="dingtalk-stream-worker")
        worker.start()
        global _ws_connected, _ws_connected_at
        while not _stop_event.is_set():
            # 记录真实 WebSocket 连接态：断开时 SDK 自己会重连，日志留痕便于排查
            try:
                alive = _ws_alive(client)
            except Exception:                                # noqa: BLE001
                alive = False
            if alive != _ws_connected:
                _ws_connected = alive
                if alive:
                    _ws_connected_at = time.time()
                    log.info("钉钉 Stream WebSocket 已连接（可接收 @机器人 / 单聊消息）")
                else:
                    log.warning("钉钉 Stream WebSocket 已断开，等待 SDK 自动重连")
            if not worker.is_alive():
                # 连接意外断开：尝试自动重连（未要求停止时）
                if not _stop_event.is_set():
                    log.info("钉钉 Stream 意外断开，1.5s 后重连")
                    _stop_event.wait(1.5)
                    worker = threading.Thread(target=_run, daemon=True, name="dingtalk-stream-worker")
                    worker.start()
                else:
                    break
            else:
                _stop_event.wait(0.5)
    finally:
        _running = False
        globals()["_ws_connected"] = False
        log.info("钉钉 Stream 长连接已停止")


def start_in_background():
    """非阻塞：起一个守护线程跑 Stream。"""
    global _stream_thread, _stop_event, _running
    _stop_event.clear()
    _stream_thread = threading.Thread(target=start_stream_forever, daemon=True, name="dingtalk-stream")
    _stream_thread.start()
    return _stream_thread


def stop():
    """真正停止钉钉长连接：置停止标志 + 关 client，线程自然退出。
    下次 start_in_background 会重建 client 并重新拉起。"""
    global _stream_thread, _client_ready, _stream_client, _running
    _stop_event.set()
    # 触发 client 底层连接关闭，让 start_forever 尽快返回
    try:
        c = _stream_client
        if c is not None:
            close = getattr(c, "stop", None) or getattr(c, "close", None)
            if close:
                close()
    except Exception as e:
        log.warning("关闭钉钉 client 异常: %s", e)
    _client_ready = False
    _stream_client = None
    _running = False
    log.info("已请求停止钉钉 Stream 长连接")


def is_running() -> bool:
    return _running and (_stream_thread is not None and _stream_thread.is_alive())


async def upload_media(filename: str, content: bytes, media_type: str = "file") -> dict:
    """上传媒体文件到钉钉，返回 {"ok": bool, "mediaId": str, "reason": str}。
    media_type：file（文件≤20MB）或 image（图片，sampleImageMsg 用）。"""
    if not (_APP_KEY and _APP_SECRET):
        return {"ok": False, "mediaId": "", "reason": "未配置钉钉企业应用凭据"}
    token = await _get_token()
    if not token:
        return {"ok": False, "mediaId": "", "reason": "获取钉钉 access_token 失败"}
    url = "https://oapi.dingtalk.com/media/upload"
    try:
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post(url,
                             params={"access_token": token, "type": media_type or "file"},
                             files={"media": (filename, content)})
            data = r.json()
            media_id = data.get("media_id") or data.get("mediaId")
            if r.status_code != 200 or not media_id or data.get("errcode") not in (0, None):
                return {"ok": False, "mediaId": "",
                        "reason": f"钉钉媒体上传失败: {data.get('errmsg') or data}"}
            return {"ok": True, "mediaId": media_id}
    except Exception as e:
        return {"ok": False, "mediaId": "", "reason": f"钉钉媒体上传异常: {e}"}


async def _robot_send(url: str, body: dict, tag: str) -> dict:
    """统一调用机器人发送接口（群 groupMessages/send 或单聊 oToMessages/batchSend）。"""
    _ensure_credentials()
    if not (_APP_KEY and _APP_SECRET):
        return {"ok": False, "reason": "未配置钉钉企业应用凭据"}
    token = await _get_token()
    if not token:
        return {"ok": False, "reason": "获取钉钉 access_token 失败"}
    headers = {
        "Content-Type": "application/json",
        "x-acs-dingtalk-access-token": token,
    }
    try:
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.post(url, headers=headers, json=body)
            data = r.json()
            if r.status_code == 200 and data.get("processQueryKey") is not None:
                return {"ok": True}
            reason = f"钉钉{tag}发送失败: {data.get('message') or data}"
            log.warning("%s", reason)
            return {"ok": False, "reason": reason}
    except Exception as e:
        return {"ok": False, "reason": f"钉钉{tag}发送异常: {e}"}


def _file_param(media_id: str, filename: str) -> str:
    return json.dumps({"mediaId": media_id, "fileName": filename}, ensure_ascii=False)


def _image_param(media_id: str) -> str:
    return json.dumps({"photoURL": media_id}, ensure_ascii=False)


async def send_file(open_conversation_id: str, media_id: str, filename: str) -> dict:
    """通过机器人发送文件消息到**群会话**（msgKey=sampleFile，groupMessages/send）。
    单聊请用 send_file_to_user(user_id, ...)。"""
    if not open_conversation_id:
        return {"ok": False, "reason": "缺少群会话 openConversationId"}
    body = {
        "robotCode": _APP_KEY,
        "openConversationId": open_conversation_id,
        "msgKey": "sampleFile",
        "msgParam": _file_param(media_id, filename),
    }
    return await _robot_send("https://api.dingtalk.com/v1.0/robot/groupMessages/send", body, "群文件")


async def send_file_to_user(user_id: str, media_id: str, filename: str) -> dict:
    """通过机器人给通讯录成员发**单聊文件**（oToMessages/batchSend，必须带 userIds）。"""
    if not user_id:
        return {"ok": False, "reason": "缺少收件人 userId（单聊对端身份缺失）"}
    body = {
        "robotCode": _APP_KEY,
        "userIds": [user_id],
        "msgKey": "sampleFile",
        "msgParam": _file_param(media_id, filename),
    }
    return await _robot_send("https://api.dingtalk.com/v1.0/robot/oToMessages/batchSend", body, "单聊文件")


async def send_image(open_conversation_id: str, media_id: str) -> dict:
    """发送图片消息到**群会话**（msgKey=sampleImageMsg）。"""
    if not open_conversation_id:
        return {"ok": False, "reason": "缺少群会话 openConversationId"}
    body = {
        "robotCode": _APP_KEY,
        "openConversationId": open_conversation_id,
        "msgKey": "sampleImageMsg",
        "msgParam": _image_param(media_id),
    }
    return await _robot_send("https://api.dingtalk.com/v1.0/robot/groupMessages/send", body, "群图片")


async def send_image_to_user(user_id: str, media_id: str) -> dict:
    """发送图片消息到**单聊**（oToMessages/batchSend + sampleImageMsg）。"""
    if not user_id:
        return {"ok": False, "reason": "缺少收件人 userId（单聊对端身份缺失）"}
    body = {
        "robotCode": _APP_KEY,
        "userIds": [user_id],
        "msgKey": "sampleImageMsg",
        "msgParam": _image_param(media_id),
    }
    return await _robot_send("https://api.dingtalk.com/v1.0/robot/oToMessages/batchSend", body, "单聊图片")





async def download_robot_file(download_code: str) -> dict:
    """下载机器人收到的文件消息。先换下载URL（/v1.0/robot/messageFiles/download），
    再拉取字节。返回 {"ok": bool, "content": bytes, "reason": str}。"""
    if not (_APP_KEY and _APP_SECRET):
        return {"ok": False, "content": b"", "reason": "未配置钉钉企业应用凭据"}
    token = await _get_token()
    if not token:
        return {"ok": False, "content": b"", "reason": "获取钉钉 access_token 失败"}
    headers = {"x-acs-dingtalk-access-token": token}
    last_reason = ""
    # 钉钉返回的 downloadUrl 是带签名的临时 OSS 链接（约 1 分钟内有效），
    # 偶发 403 时重新换一次链接再试；下载用原始 URL，不额外拼接/改编码。
    for attempt in range(3):
        try:
            async with httpx.AsyncClient(timeout=60, follow_redirects=True) as c:
                r = await c.post("https://api.dingtalk.com/v1.0/robot/messageFiles/download",
                                 headers=headers,
                                 json={"robotCode": _APP_KEY, "downloadCode": download_code})
                data = r.json()
                url = data.get("downloadUrl")
                if r.status_code != 200 or not url:
                    return {"ok": False, "content": b"",
                            "reason": f"获取文件下载URL失败: {data.get('message') or data}"}
                url = str(url).strip()
                f = await c.get(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
                if f.status_code == 200:
                    return {"ok": True, "content": f.content}
                last_reason = f"文件下载失败: HTTP {f.status_code}"
                log.warning("钉钉媒体下载 403/异常（第 %d 次）：status=%s url=%s body=%s",
                            attempt + 1, f.status_code, url[:160], (f.text or "")[:200])
        except Exception as e:
            last_reason = f"钉钉文件下载异常: {e}"
        await asyncio.sleep(0.8 * (attempt + 1))
    return {"ok": False, "content": b"", "reason": last_reason}


async def send_message(open_conversation_id: str, text: str, at_user_id: str = "") -> dict:
    """发消息到**群会话**（openConversationId）。给个人发单聊请用 send_to_user()。

    2026-12-02 修正：原实现调 oToMessages/batchSend（单聊接口，必须传 userIds）
    却传了 openConversationId，实测返回 400 MissinguserIds —— 群发一直在靠
    Webhook 兜底。群消息的正确接口是 groupMessages/send。

    2026-12-18 增强：带 at_user_id 时优先走「会话 sessionWebhook」发送，
    这种消息格式支持 at.atUserIds，群里能真正 @ 到成员并触发提醒；
    sessionWebhook 过期/缺失再退回 OpenAPI groupMessages/send（只能纯文本）。
    返回 {"ok": bool, "reason": str, "processQueryKey": str, "at": bool}
    """
    _ensure_credentials()
    if not (_APP_KEY and _APP_SECRET):
        return {"ok": False, "reason": "未配置钉钉企业应用凭据"}
    if not open_conversation_id:
        return {"ok": False, "reason": "缺少群会话 openConversationId"}
    # 优先：sessionWebhook + 真 @ 成员
    if at_user_id:
        hook = get_session_webhook(open_conversation_id)
        if hook:
            r = await send_via_webhook(hook, text, at_user_ids=[at_user_id])
            if r.get("ok"):
                return {"ok": True, "reason": "群 Webhook（已真 @ 成员）", "at": True,
                        "processQueryKey": r.get("processQueryKey", "")}
            log.warning("钉钉会话 Webhook @ 发送失败，降级 OpenAPI：%s", r.get("reason"))
    token = await _get_token()
    if not token:
        return {"ok": False, "reason": "获取钉钉 access_token 失败"}
    url = "https://api.dingtalk.com/v1.0/robot/groupMessages/send"
    headers = {
        "Content-Type": "application/json",
        "x-acs-dingtalk-access-token": token,
    }
    body = {
        "robotCode": _APP_KEY,
        "openConversationId": open_conversation_id,
        "msgKey": "sampleText",
        "msgParam": json.dumps({"content": text}, ensure_ascii=False),
    }
    try:
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.post(url, headers=headers, json=body)
            data = r.json()
            if r.status_code != 200 or data.get("processQueryKey") is None:
                return {"ok": False, "reason": f"钉钉群发失败: {data.get('message') or data}"}
            return {"ok": True, "processQueryKey": data.get("processQueryKey"),
                    "reason": "groupMessages/send"}
    except Exception as e:
        return {"ok": False, "reason": f"钉钉群发异常: {e}"}


# ---------------- 会话 sessionWebhook（真 @ 群成员） ----------------
def remember_session(conv_id: str, webhook: str, expired_ms: int | None = None) -> None:
    """保存钉钉回调带回的 sessionWebhook（每个会话一个，约 1.5h 有效）。"""
    if not conv_id or not webhook:
        return
    try:
        expired_at = float(expired_ms) / 1000.0 if expired_ms else (time.time() + 5400)
        db.execute(
            "INSERT OR REPLACE INTO dingtalk_sessions(conv_id, webhook, expired_at, updated_at)"
            " VALUES(?,?,?,?)", (conv_id, webhook, expired_at, time.time()))
    except Exception as e:                                    # noqa: BLE001
        log.warning("保存钉钉 sessionWebhook 失败: %s", e)


def get_session_webhook(conv_id: str) -> str:
    """取会话当前可用的 sessionWebhook；过期或不存在返回空串。"""
    if not conv_id:
        return ""
    try:
        rows = db.query("SELECT webhook, expired_at FROM dingtalk_sessions WHERE conv_id=?",
                        (conv_id,))
    except Exception:                                         # noqa: BLE001
        return ""
    if not rows:
        return ""
    webhook = (rows[0]["webhook"] or "").strip()
    expired_at = float(rows[0]["expired_at"] or 0)
    if webhook and (expired_at == 0 or time.time() < expired_at - 30):
        return webhook
    return ""


async def send_via_webhook(webhook: str, text: str, at_user_ids: list[str] | None = None,
                           at_mobiles: list[str] | None = None) -> dict:
    """调用钉钉会话 Webhook（sessionWebhook / 自定义机器人 Webhook）发送文本。

    群聊 @ 成员必须走 Webhook：OpenAPI groupMessages/send 的 sampleText 不支持 at。
    返回 {"ok": bool, "processQueryKey": str, "reason": str}
    """
    at_user_ids = [x for x in (at_user_ids or []) if x]
    at_mobiles = [x for x in (at_mobiles or []) if x]
    content = text
    if at_user_ids:
        # 钉钉要求 content 里带上 @userId，配合 atUserIds 才有 @ 高亮/提醒
        content = " ".join(f"@{u}" for u in at_user_ids) + " " + text
    elif at_mobiles:
        content = " ".join(f"@{m}" for m in at_mobiles) + " " + text
    payload = {
        "msgtype": "text",
        "text": {"content": content},
        "at": {"atUserIds": at_user_ids, "atMobiles": at_mobiles, "isAtAll": False},
    }
    try:
        async with httpx.AsyncClient(timeout=12) as c:
            r = await c.post(webhook, json=payload)
            data = r.json()
            if r.status_code != 200 or data.get("errcode") not in (0, None):
                return {"ok": False, "processQueryKey": "",
                        "reason": f"钉钉 Webhook 发送失败: {data.get('errmsg') or data}"}
            return {"ok": True, "processQueryKey": data.get("processQueryKey", "") or "",
                    "reason": "webhook"}
    except Exception as e:
        return {"ok": False, "processQueryKey": "", "reason": f"钉钉 Webhook 发送异常: {e}"}


def remember_member(name: str, staff_id: str) -> None:
    """记录钉钉成员 姓名 -> userId（回调里的 senderStaffId），用于群回复时解析 @ 对象。"""
    name = (name or "").strip()
    staff_id = (staff_id or "").strip()
    if not name or not staff_id:
        return
    try:
        db.execute("INSERT OR REPLACE INTO dingtalk_members(name, staff_id, updated_at) VALUES(?,?,?)",
                   (name, staff_id, time.time()))
    except Exception:                                         # noqa: BLE001
        pass


async def resolve_user_id(name: str) -> str:
    """按显示名解析钉钉 userId：先查回调记录，再查通讯录联系人表。"""
    name = (name or "").strip()
    if not name:
        return ""
    try:
        rows = db.query("SELECT staff_id FROM dingtalk_members WHERE name=?", (name,))
        if rows and rows[0]["staff_id"]:
            return rows[0]["staff_id"]
        rows = db.query(
            "SELECT ext_id FROM contacts WHERE platform='dingtalk' AND name=?"
            " AND COALESCE(ext_id,'')<>'' ORDER BY id DESC LIMIT 1", (name,))
        if rows and rows[0]["ext_id"]:
            return rows[0]["ext_id"]
    except Exception:                                         # noqa: BLE001
        pass
    # 最后尝试通讯录实时查询（不阻塞太久，失败即返回空）
    try:
        for u in await list_users(max_departments=10):
            if (u.get("name") or "") == name and u.get("id"):
                remember_member(name, u["id"])
                return u["id"]
    except Exception:                                         # noqa: BLE001
        pass
    return ""


async def recall_group(open_conversation_id: str, process_query_keys: list[str]) -> dict:
    """撤回机器人在群聊里发的消息：POST /v1.0/robot/groupMessages/recall。"""
    _ensure_credentials()
    if not (_APP_KEY and _APP_SECRET):
        return {"ok": False, "reason": "未配置钉钉企业应用凭据"}
    keys = [k for k in (process_query_keys or []) if k]
    if not open_conversation_id or not keys:
        return {"ok": False, "reason": "缺少 openConversationId 或消息回执ID，无法撤回"}
    token = await _get_token()
    if not token:
        return {"ok": False, "reason": "获取钉钉 access_token 失败"}
    try:
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.post(
                "https://api.dingtalk.com/v1.0/robot/groupMessages/recall",
                headers={"Content-Type": "application/json",
                         "x-acs-dingtalk-access-token": token},
                json={"openConversationId": open_conversation_id,
                      "robotCode": _APP_KEY, "processQueryKeys": keys})
            data = r.json()
            if r.status_code != 200:
                return {"ok": False, "reason": f"钉钉撤回失败: {data.get('message') or data}"}
            failed = data.get("failedResult") or {}
            if failed:
                return {"ok": False, "reason": f"钉钉撤回失败: {failed}"}
            return {"ok": True}
    except Exception as e:
        return {"ok": False, "reason": f"钉钉撤回异常: {e}"}


async def recall_p2p(process_query_keys: list[str]) -> dict:
    """撤回机器人单聊（人与机器人会话）消息：POST /v1.0/robot/otoMessages/batchRecall。"""
    _ensure_credentials()
    if not (_APP_KEY and _APP_SECRET):
        return {"ok": False, "reason": "未配置钉钉企业应用凭据"}
    keys = [k for k in (process_query_keys or []) if k]
    if not keys:
        return {"ok": False, "reason": "缺少消息回执ID，无法撤回"}
    token = await _get_token()
    if not token:
        return {"ok": False, "reason": "获取钉钉 access_token 失败"}
    try:
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.post(
                "https://api.dingtalk.com/v1.0/robot/otoMessages/batchRecall",
                headers={"Content-Type": "application/json",
                         "x-acs-dingtalk-access-token": token},
                json={"robotCode": _APP_KEY, "processQueryKeys": keys})
            data = r.json()
            if r.status_code != 200:
                return {"ok": False, "reason": f"钉钉撤回失败: {data.get('message') or data}"}
            failed = data.get("failedResult") or {}
            if failed:
                return {"ok": False, "reason": f"钉钉撤回失败: {failed}"}
            return {"ok": True}
    except Exception as e:
        return {"ok": False, "reason": f"钉钉撤回异常: {e}"}


async def send_to_user(user_id: str, text: str) -> dict:
    """给**单个通讯录成员**发机器人单聊消息（层次③：对「人」收发）。

    oToMessages/batchSend 是单聊接口，必须传 userIds（不是 openConversationId）。
    实测：参数正确时返回 processQueryKey；userId 不存在返回 staffId.notExisted。
    返回 {"ok": bool, "reason": str}
    """
    _ensure_credentials()
    if not (_APP_KEY and _APP_SECRET):
        return {"ok": False, "reason": "未配置钉钉企业应用凭据"}
    if not user_id:
        return {"ok": False, "reason": "缺少收件人 userId"}
    token = await _get_token()
    if not token:
        return {"ok": False, "reason": "获取钉钉 access_token 失败"}
    url = "https://api.dingtalk.com/v1.0/robot/oToMessages/batchSend"
    headers = {
        "Content-Type": "application/json",
        "x-acs-dingtalk-access-token": token,
    }
    body = {
        "robotCode": _APP_KEY,
        "userIds": [user_id],
        "msgKey": "sampleText",
        "msgParam": json.dumps({"content": text}, ensure_ascii=False),
    }
    try:
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.post(url, headers=headers, json=body)
            data = r.json()
            if r.status_code != 200:
                code = data.get("code") or ""
                if "notExisted" in code or "notFound" in code:
                    return {"ok": False, "reason": f"钉钉成员不存在（userId={user_id}）"}
                return {"ok": False, "reason": f"钉钉单聊发送失败: {data.get('message') or data}"}
            return {"ok": True, "processQueryKey": data.get("processQueryKey")}
    except Exception as e:
        return {"ok": False, "reason": f"钉钉单聊发送异常: {e}"}


# ------------------------------------------------------------------ 通讯录（层次③）
async def _get_oapi_token() -> str:
    """旧版 oapi 接口（topapi/* 通讯录）需要 oapi.dingtalk.com/gettoken 的 token，
    与新版 api.dingtalk.com 的 accessToken 不是同一个，别混用。"""
    import time
    _ensure_credentials()
    if _oapi_token_cache["token"] and time.time() < _oapi_token_cache["expire"]:
        return _oapi_token_cache["token"]
    url = f"https://oapi.dingtalk.com/gettoken?appkey={_APP_KEY}&appsecret={_APP_SECRET}"
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(url)
            data = r.json()
            if data.get("errcode") != 0:
                log.error("获取钉钉 oapi token 失败: %s", data)
                return ""
            _oapi_token_cache["token"] = data["access_token"]
            _oapi_token_cache["expire"] = time.time() + int(data.get("expires_in", 7200)) - 300
            return data["access_token"]
    except Exception as e:
        log.error("获取钉钉 oapi token 异常: %s", e)
        return ""


async def _topapi(path: str, body: dict) -> dict:
    tk = await _get_oapi_token()
    if not tk:
        return {"errcode": -1, "errmsg": "获取钉钉 oapi token 失败"}
    try:
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.post(f"https://oapi.dingtalk.com/topapi/{path}?access_token={tk}",
                             json=body)
            return r.json()
    except Exception as e:
        return {"errcode": -1, "errmsg": f"请求异常: {e}"}


async def list_users(max_departments: int = 40) -> list[dict]:
    """遍历部门树 + 拉成员，返回企业通讯录里的**真人**列表。

    每项：{"id": userId, "name": 姓名, "dept": 部门名, "title": 职位}
    需要权限：qyapi_get_department_list（部门）、qyapi_get_department_member（成员）
    """
    _ensure_credentials()
    if not (_APP_KEY and _APP_SECRET):
        return []
    seen_depts: set[int] = set()
    dept_names: dict[int, str] = {1: "根部门"}
    queue: list[int] = [1]
    users: dict[str, dict] = {}

    while queue and len(seen_depts) < max_departments:
        did = queue.pop(0)
        if did in seen_depts:
            continue
        seen_depts.add(did)

        # 1) 子部门
        sub = await _topapi("v2/department/listsub", {"dept_id": did})
        if sub.get("errcode") == 0:
            for d in sub.get("result") or []:
                nid = d.get("dept_id")
                if nid and nid not in seen_depts:
                    dept_names[nid] = d.get("name") or f"部门{nid}"
                    queue.append(nid)

        # 2) 该部门成员（分页）
        cursor = 0
        for _page in range(20):
            res = await _topapi("v2/user/list",
                                {"dept_id": did, "cursor": cursor, "size": 100})
            if res.get("errcode") != 0:
                log.warning("拉取部门 %s 成员失败: %s", did, res.get("errmsg"))
                break
            result = res.get("result") or {}
            for u in result.get("list") or []:
                uid = u.get("userid")
                if not uid:
                    continue
                users[uid] = {
                    "id": uid,
                    "name": u.get("name") or uid,
                    "dept": dept_names.get(did, ""),
                    "title": u.get("title") or "",
                }
            if not result.get("has_more"):
                break
            cursor = result.get("next_cursor") or 0

    log.info("钉钉通讯录：扫描 %d 个部门，读到 %d 人", len(seen_depts), len(users))
    return list(users.values())


_token_cache = {"token": "", "expire": 0.0}
# 旧版 oapi token（通讯录 topapi/* 专用，与新版 accessToken 不通用）
_oapi_token_cache = {"token": "", "expire": 0.0}


async def _get_token() -> str:
    import time
    _ensure_credentials()
    if _token_cache["token"] and time.time() < _token_cache["expire"]:
        return _token_cache["token"]
    url = "https://api.dingtalk.com/v1.0/oauth2/accessToken"
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.post(url, json={"appKey": _APP_KEY, "appSecret": _APP_SECRET})
            data = r.json()
            token = data.get("accessToken")
            if not token:
                log.error("获取钉钉 token 失败: %s", data)
                return ""
            _token_cache["token"] = token
            _token_cache["expire"] = time.time() + int(data.get("expireIn", 7200)) - 300
            return token
    except Exception as e:
        log.error("获取钉钉 token 异常: %s", e)
        return ""


def is_configured() -> bool:
    return bool(settings.DINGTALK_APP_KEY and settings.DINGTALK_APP_SECRET)
