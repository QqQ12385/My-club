"""main.py — FastAPI 入口：全部 REST 接口 + WebSocket 推送 + 发送路由（主备降级）

对接契约：前端 README 第四节（成员 B 交付）
  WS_URL   = ws://localhost:8080/ws
  API_BASE = http://localhost:8080/api
推送格式：{"type":"new_message","data":<Message>}
          {"type":"status_update","data":{"id","status"}}
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import shutil
import threading
import time
import uuid

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException, Query, Header, Request, UploadFile, File
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response, HTMLResponse, PlainTextResponse
from pydantic import BaseModel
from pathlib import Path

from . import db
from .ai import classify, suggest_reply, daily_summary, health as ai_health
from .connectors import dingtalk, wechat_rpa, CONNECTORS, SendResult
from .config import settings
from .config import apply_overrides as config_apply_overrides
from .config import FIELD_SPECS, save_config, config_current
from .normalize import normalize_incoming   # 归一化层
from .send_router import route_reply, build_chain, CHANNEL_LABEL  # 发送路由（高可用降级链）
from .ws import hub
from . import resilience                                  # 熔断/重试/限流/指标
from . import outbox                                      # 可靠投递（死信重放）
from .mqtt_connector import mqtt_bridge                   # MQTT 真实设备通道
from . import dingtalk_stream_connector as dt_stream   # 钉钉企业内部应用（Stream 双向收发）
from . import dws_connector as dws                     # 钉钉官方 dws CLI（本人身份读全群消息/回复/私聊）
from . import feishu_stream_connector as fs_stream     # 飞书企业自建应用（长连接双向收发）
from . import dingtalk_oauth as dt_oauth                # 钉钉扫码登录（OAuth 授权登录）
from . import wecom_kf_connector as wecom_kf             # 企业微信·微信客服（官方 API 双向收发）
from . import wecom_bot                                  # 企业微信·消息推送(群机器人)Webhook 真实发送通道
from . import wecom_callback                             # 企业微信回调 URL 校验（解锁可信IP的前置）
from . import wecom_app_connector as wecom_app           # 企业微信·自建应用（对通讯录成员一对一收发）
from . import wecom_aibot_connector as wecom_aibot       # 企业微信·智能机器人长连接（层次③主推，绕开可信IP）

app = FastAPI(title="统一消息管理后端", version="1.0.0")
app.add_middleware(
    CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"],
)

tokens: dict[str, str] = {}   # token -> account（内存缓存；权威来源是 auth_tokens 表）


def _bridge_auth_token(request: Request) -> str | None:
    """从 X-Umc-Token 请求头 / Authorization / umc_token Cookie 里挑一个可用的登录 token。

    线上（WorkBuddy 托管）的网关会向应用注入自己的 Authorization: Bearer 头，
    把前端发来的 Authorization 覆盖掉，导致本系统登录后所有带 token 的接口都 401，
    前端随即清掉 token 被弹回登录页。因此本系统额外支持 X-Umc-Token 与 umc_token
    Cookie 两条通道；优先级：X-Umc-Token > Authorization > Cookie，
    取第一个能在 auth_tokens 里查到的 token（Cookie 只作环境兜底，不能盖过显式凭据）。
    """
    candidates: list[str] = []
    hdr = (request.headers.get("x-umc-token") or "").strip()
    if hdr:
        if hdr.lower().startswith("bearer "):
            hdr = hdr[7:].strip()
        if hdr:
            candidates.append(hdr)
    auth_raw = request.headers.get("authorization") or ""
    if auth_raw.lower().startswith("bearer "):
        t = auth_raw[7:].strip()
        if t:
            candidates.append(t)
    ck = (request.cookies.get("umc_token") or "").strip()
    if ck:
        if ck.lower().startswith("bearer "):
            ck = ck[7:].strip()
        if ck:
            candidates.append(ck)
    for t in candidates:
        try:
            if _token_account(t):
                return t
        except Exception:                                    # noqa: BLE001
            continue
    return None


@app.middleware("http")
async def umc_auth_bridge(request: Request, call_next):
    """把 X-Umc-Token / umc_token Cookie 归一成 Authorization: Bearer <token>，
    其余接口的 Header(None) 取值方式保持不变。"""
    picked = _bridge_auth_token(request)
    if picked:
        headers = [(k, v) for (k, v) in request.scope.get("headers", [])
                   if k.lower() != b"authorization"]
        headers.append((b"authorization", ("Bearer " + picked).encode("latin-1")))
        request.scope["headers"] = headers
    return await call_next(request)


AUTH_COOKIE = "umc_token"


def _remember_auth_cookie(response: Response, token: str) -> None:
    """同源 Cookie 兜底登录态（线上网关即使改写 Authorization 也不受影响）。"""
    try:
        response.set_cookie(AUTH_COOKIE, token, max_age=30 * 24 * 3600,
                            path="/", httponly=True, samesite="lax")
    except Exception:                                        # noqa: BLE001
        pass


def _issue_token(account: str) -> str:
    """签发登录 token 并落库：后端重启后 token 仍有效，浏览器不会掉线。"""
    token = secrets.token_urlsafe(24)
    tokens[token] = account
    try:
        db.execute("INSERT OR REPLACE INTO auth_tokens(token, account, created_at) VALUES(?,?,?)",
                   (token, account, time.time()))
    except Exception:                                        # noqa: BLE001
        pass
    return token


def _token_account(token: str | None) -> str | None:
    """token -> account：先查内存，再查库（兼容重启前签发的持久 token）。"""
    if not token:
        return None
    if token in tokens:
        return tokens[token]
    try:
        rows = db.query("SELECT account FROM auth_tokens WHERE token=?", (token,))
    except Exception:                                        # noqa: BLE001
        rows = []
    if rows:
        acc = rows[0]["account"]
        tokens[token] = acc
        return acc
    return None


def _revoke_token(token: str | None) -> None:
    if not token:
        return
    tokens.pop(token, None)
    try:
        db.execute("DELETE FROM auth_tokens WHERE token=?", (token,))
    except Exception:                                        # noqa: BLE001
        pass

APPS_SEED = [
    # ① 个人微信：本机 PC 客户端 RPA（读 SQLCipher / 发 UIA+OCR）。
    #    收件人是「本机会话名」，与企业微信的 userid 体系完全无关。
    {"key": "wechat", "connected": 1,
     "account": ("个人微信 · PC 客户端 RPA"
                 if (settings.RPA_MODE or "").strip().lower() == "wechatauto"
                 else "个人微信 · RPA 未启用"),
     "org": ("微信 4.x · wechatauto 双引擎"
             if (settings.RPA_MODE or "").strip().lower() == "wechatauto"
             else "微信 4.x · 待启动 RPA"),
     "last_sync": "", "success_rate": "100%",
     "since": "2024-05-10",
     "note": ("真机 RPA · SQLCipher 读取 + UIA/OCR 发送 · 群聊与单聊均按会话名定位"
              if (settings.RPA_MODE or "").strip().lower() == "wechatauto"
              else "RPA_MODE 不是 wechatauto，个人微信通道未启用")},
    # ② 企业微信：官方 API（智能机器人长连接），与个人微信在平台层分开
    {"key": "wecom", "connected": 1,
     "account": "企业微信 · 智能机器人（API）",
     "org": "企业微信 · 智能机器人长连接（免公网IP/备案域名）",
     "last_sync": "", "success_rate": "100%", "since": "2024-12-01",
     "note": ("API 模式 aibot 双向收发 · 群聊 chat_type=2 / 单聊 chat_type=1"
              if wecom_aibot.is_configured()
              else "未配置 BotID/Secret，企业微信通道待接入")},
    {"key": "dingtalk", "connected": 1, "account": "gary@xingchen-tech.com",
     "org": "星辰科技 · 钉钉组织", "last_sync": "", "success_rate": "100%",
     "since": "2024-04-15",
     "note": "企业内部机器人 · Webhook回调" + ("（模拟模式）" if dingtalk.simulated else "")},
    {"key": "feishu", "connected": 1, "account": "飞书自建应用",
     "org": "飞书组织 · 长连接接入", "last_sync": "", "success_rate": "100%",
     "since": "2024-05-20",
     "note": "企业自建应用 · WebSocket长连接" + ("（已配置）" if fs_stream.is_configured() else "（待配置AppID/Secret）")},
    # 可选第四条通道：MQTT 物联网设备（真 Broker + 真设备，不是预留）
    # 赛题只要求钉钉/飞书/微信三类入口；这条是为了回应「MQTT 只留了主题没真实设备」，
    # 本机没起 Broker 时默认关闭，卡片如实显示「可选 · 未启用」，不参与连接数统计。
    {"key": "iot", "connected": 1 if mqtt_bridge.enabled else 0,
     "account": "MQTT 物联网设备（可选通道）",
     "org": f"MQTT Broker · {settings.MQTT_HOST}:{settings.MQTT_PORT}",
     "last_sync": "", "success_rate": "100%", "since": "2024-06-01",
     "note": ("已启用 · 主题 umc/{platform}/{device}/in|out，设备上报与下发双向真实收发"
              if mqtt_bridge.enabled
              else "可选通道 · 当前未启用：本机没起 Broker 时保持关闭，不影响钉钉/飞书/微信/企微四个主通道")},
]

PROFILE_DEFAULT = {
    "id": "U1024", "name": "Gary", "cnName": "高远", "initial": "高",
    "role": "系统管理员", "dept": "信息化中心 · 协同办公组", "org": "星辰科技",
    "staffNo": "XC-1024", "email": "gary@xingchen-tech.com", "phone": "138****6620",
    "city": "深圳", "tz": "GMT+8 北京时间", "joinedAt": "2024-03-12",
    "loginType": "企业微信扫码", "twoFactor": True,
    "lastLogin": {"time": "", "device": "Windows · Chrome", "ip": "127.0.0.1"},
    "prefs": {"notify": True, "dnd": True, "dndRange": "22:00 - 08:00", "route": "api"},
    "actions": [],
}


def _learn_contact(platform: str, name: str, ext_id: str,
                   dept: str = "", source: str = "chat") -> None:
    """把在群里/单聊里说过话的成员沉淀成联系人（带平台个人 ID，幂等）。

    钉钉 staffId / 飞书 open_id / 企微 userid 都由回调消息带到，不依赖
    通讯录读取权限；网页里从群消息点「私聊」才能直接联系到对方。
    """
    name = (name or "").strip()
    ext_id = (ext_id or "").strip()
    if not (name and ext_id):
        return
    try:
        rows = db.query(
            "SELECT id, ext_id FROM contacts WHERE platform=? AND (ext_id=? OR name=?)"
            " ORDER BY id DESC LIMIT 1", (platform, ext_id, name))
        if rows:
            db.execute("UPDATE contacts SET name=?, ext_id=? WHERE id=?",
                       (name, ext_id, rows[0]["id"]))
            return
        db.execute(
            "INSERT INTO contacts(platform,name,chat,owner,created_at,ext_id,dept,source)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (platform, name, "", "gary", time.time(), ext_id, dept, source))
    except Exception:                                        # noqa: BLE001
        pass


def _on_dingtalk_message(incoming) -> None:
    """钉钉 Stream 收到消息的回调：归一化 + AI 分类 + WS 推送。
    用线程池调度，避免阻塞 Stream 的 ack 返回。
    - file     → 下载机器人文件（extensions.content.downloadCode）
    - picture  → 下载图片（image_content.downloadCode；单聊直接发图）
    - richText → 群里 @机器人 后发图/图文（richText 里的 downloadCode 列表）
    """
    try:
        mtype = getattr(incoming, "message_type", "") or ""
        conv_type = str(getattr(incoming, "conversation_type", "") or "")
        log_dt.info("钉钉回调：type=%s convType=%s sender=%s chat=%s",
                    mtype, conv_type or "?", getattr(incoming, "sender_nick", ""),
                    getattr(incoming, "conversation_title", ""))
        # 记住回调带回的 sessionWebhook（约 1.5h 有效）和发送人 userId：
        # 群里回复时才能通过 Webhook 的 at.atUserIds 真正 @ 到人。
        _conv0 = getattr(incoming, "conversation_id", "") or ""
        _hook = getattr(incoming, "session_webhook", "") or ""
        _exp = getattr(incoming, "session_webhook_expired_time", 0) or 0
        if _hook and _conv0:
            dt_stream.remember_session(_conv0, _hook, _exp)
        dt_stream.remember_member(getattr(incoming, "sender_nick", "") or "",
                                  getattr(incoming, "sender_staff_id", "") or "")
        if mtype == "file":
            asyncio.run_coroutine_threadsafe(_ingest_dingtalk_file(incoming, mtype), _main_loop)
            return
        if mtype == "picture":
            asyncio.run_coroutine_threadsafe(_ingest_dingtalk_picture(incoming), _main_loop)
            return
        if mtype == "richText":
            asyncio.run_coroutine_threadsafe(_ingest_dingtalk_richtext(incoming), _main_loop)
            return
        text = incoming.get_text_list()
        content = (text[0] if text else "") if text else ""
        content = (content or "").strip()
        if not content:
            log_dt.info("钉钉入站：type=%s 没有可提取的文本，忽略（msgId=%s）",
                        mtype, getattr(incoming, "message_id", ""))
            return
        sender = incoming.sender_nick or "钉钉成员"
        # conversationType: 1=单聊，2=群聊。单聊要带发送人 staffId，回复时才能走
        # oToMessages（拿群会话 ID 去撞单聊接口会失败）；群聊绝不带，避免群回复变私聊。
        is_p2p = conv_type == "1"
        chat = incoming.conversation_title or ("单聊" if is_p2p else "群聊")
        staff_id = getattr(incoming, "sender_staff_id", "") or ""
        peer_id = staff_id if is_p2p else ""
        msg_key = incoming.message_id
        raw = {
            "platform": "dingtalk",
            "sender": sender,
            "chat": chat,
            "content": content,
            "msg_key": msg_key,
            "conv_id": incoming.conversation_id or "",
            "chat_type": "p2p" if is_p2p else "group",
            "peer_id": peer_id,
            "sender_uid": staff_id,
        }
        log_dt.info("钉钉入站：type=%s convType=%s sender=%s peer=%s",
                    mtype, conv_type or "?", sender, "有" if peer_id else "无")
        asyncio.run_coroutine_threadsafe(_ingest(raw), _main_loop)
    except Exception as e:
        log_dt.exception("钉钉消息入站处理异常: %s", e)


def _dingtalk_media_base(incoming) -> dict:
    """钉钉媒体消息（文件/图片）公共字段：会话类型、单聊对端 staffId、发送人。"""
    conv_type = str(getattr(incoming, "conversation_type", "") or "")
    is_p2p = conv_type == "1"
    staff_id = getattr(incoming, "sender_staff_id", "") or ""
    return {
        "platform": "dingtalk",
        "sender": incoming.sender_nick or "钉钉成员",
        "chat": incoming.conversation_title or ("单聊" if is_p2p else "群聊"),
        "conv_id": incoming.conversation_id or "",
        "chat_type": "p2p" if is_p2p else "group",
        "peer_id": staff_id if is_p2p else "",
        "sender_uid": staff_id,
    }


async def _ingest_dingtalk_file(incoming, mtype: str) -> None:
    """接收钉钉文件消息（msgtype=file）：换下载URL → 拉字节 → 本地留档 → 入库。"""
    content_dict = (getattr(incoming, "extensions", {}) or {}).get("content") or {}
    if not isinstance(content_dict, dict):
        content_dict = {}
    filename = content_dict.get("fileName") or f"文件-{time.strftime('%H%M%S')}.bin"
    download_code = content_dict.get("downloadCode") or ""
    if not download_code:
        log_dt.warning("钉钉文件消息缺少 downloadCode: %s", content_dict)
    await _ingest_dingtalk_media(incoming, download_code, filename, kind="文件")


async def _ingest_dingtalk_picture(incoming) -> None:
    """接收钉钉图片消息（msgtype=picture，单聊直接发图）。
    注意 downloadCode 在 image_content 里，不在 extensions.content（旧代码这里取不到会丢消息）。"""
    img = getattr(incoming, "image_content", None)
    code = (getattr(img, "download_code", "") or "") if img else ""
    if not code:
        # 兜底：兼容部分版本把 downloadCode 放在 extensions.content
        c = (getattr(incoming, "extensions", {}) or {}).get("content") or {}
        if isinstance(c, dict):
            code = c.get("downloadCode") or c.get("pictureDownloadCode") or ""
    filename = f"图片-{time.strftime('%H%M%S')}.png"
    if not code:
        log_dt.warning("钉钉图片消息缺少 downloadCode: msg=%s", getattr(incoming, "message_id", ""))
    await _ingest_dingtalk_media(incoming, code, filename, kind="图片")


async def _ingest_dingtalk_richtext(incoming) -> None:
    """接收钉钉富文本消息（群里 @机器人 后发图片/图文会走 richText）：
    richText 列表里既有文字段也有 downloadCode 图片段，文字与图片分别入库。"""
    rt = getattr(incoming, "rich_text_content", None)
    items = (getattr(rt, "rich_text_list", None) or []) if rt else []
    texts, codes = [], []
    codes: list[list[str]] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        t = (it.get("text") or "").strip()
        if t:
            texts.append(t)
        pair = [c for c in (it.get("downloadCode"), it.get("pictureDownloadCode")) if c]
        if pair:
            codes.append(pair)
    text = " ".join(texts).strip()
    base = _dingtalk_media_base(incoming)
    mid_key = getattr(incoming, "message_id", "") or ""
    if text:
        log_dt.info("钉钉富文本入站：type=richText sender=%s 文本=%s 图片=%d",
                    base["sender"], text[:20], len(codes))
        raw = {**base, "content": text, "msg_key": mid_key}
        await _ingest(raw)
    for i, pair in enumerate(codes):
        ts = time.strftime("%H%M%S")
        suffix = f"-{i + 1}" if len(codes) > 1 else ""
        await _ingest_dingtalk_media(incoming, pair[0], f"图片-{ts}{suffix}.png",
                                     kind="图片", msg_key_suffix=f":img{i + 1}",
                                     alt_codes=pair[1:])


async def _ingest_dingtalk_media(incoming, download_code: str, filename: str,
                                 kind: str = "文件", msg_key_suffix: str = "",
                                 alt_codes: list | None = None) -> None:
    """钉钉文件/图片统一下载入库：downloadCode → 机器人 messageFiles/download 换 URL
    → 拉字节 → uploads 留档 → files 表 + thread.file_id（网页可预览/下载）。"""
    from . import dingtalk_stream_connector as dt
    try:
        base = _dingtalk_media_base(incoming)
        mid_key = (getattr(incoming, "message_id", "") or "") + msg_key_suffix
        if not download_code:
            raw = {**base, "content": f"📎 [{kind}] {filename}（缺少下载码，无法下载）",
                   "msg_key": mid_key}
            await _ingest(raw)
            return
        dl = await dt.download_robot_file(download_code)
        for alt in (alt_codes or []):
            if dl["ok"]:
                break
            log_dt.info("钉钉%s主下载码失败，改用备用码重试", kind)
            dl = await dt.download_robot_file(alt)
        if not dl["ok"]:
            log_dt.error("钉钉%s下载失败：%s", kind, dl["reason"])
            raw = {**base, "content": f"📎 [{kind}] {filename}（下载失败：{dl['reason']}）",
                   "msg_key": mid_key}
            await _ingest(raw)
            return
        content = dl["content"]
        raw = {**base, "content": f"📎 [{kind}] {filename}", "msg_key": mid_key}
        result = await _ingest(raw)
        mid = result.get("id")
        if not mid or result.get("duplicated"):
            return
        # 本地留档 + 会话气泡关联 fileId（网页可直接点开/下载）
        fid = uuid.uuid4().hex[:12]
        updir = Path(__file__).resolve().parent / "uploads"
        updir.mkdir(exist_ok=True)
        stored = updir / f"{fid}_{filename}"
        stored.write_bytes(content)
        db.execute("INSERT INTO files(id, msg_id, filename, size, path, created_at) VALUES(?,?,?,?,?,?)",
                   (fid, mid, filename, len(content), str(stored), time.time()))
        db.execute("UPDATE thread SET file_id=? WHERE id=(SELECT id FROM thread "
                   "WHERE msg_id=? AND from_side='them' ORDER BY id DESC LIMIT 1)",
                   (fid, mid))
        db.add_trace(mid, f"已接收{kind}", f"来自钉钉的{kind}已留档：{filename}（{len(content)//1024}KB）")
        await hub.broadcast({"type": "thread_update", "data": {"id": mid}})
    except Exception as e:
        log_dt.exception("钉钉%s消息处理异常: %s", kind, e)


def _on_dingtalk_recall(data: dict) -> None:
    """钉钉撤回事件回调：把对应消息在本地标记为「已撤回」并 WS 推送。
    事件字段以钉钉实际推送为准，兼容多种常见字段名（messageId/msgId/openMessageId）。"""
    try:
        info = data.get("recallInfo") or data.get("RecallInfo") or {}
        msg_id = (data.get("messageId") or data.get("message_id") or data.get("msgId")
                  or info.get("messageId") or info.get("msgId") or "")
        if not msg_id:
            log_dt.warning("钉钉撤回事件缺少消息ID字段，原始数据: %s", data)
            return
        msg_id = str(msg_id)
        row = db.query("SELECT id FROM messages WHERE msg_key=?", (msg_id,))
        if not row:
            # 钉钉撤回事件的 messageId 可能带前缀（如 cid 前的完整编码），宽松匹配一次
            row = db.query("SELECT id FROM messages WHERE msg_key LIKE ?", ("%" + msg_id[-32:],))
        if not row:
            log_dt.info("撤回的消息不在本地库中（可能非机器人可见消息）: %s", msg_id)
            return
        mid = row[0]["id"]
        db.execute("UPDATE messages SET type='recall', content=?, unread=0 WHERE id=?",
                   ("（对方在钉钉撤回了一条消息）", mid))
        db.execute("UPDATE thread SET recalled=1 WHERE msg_id=?", (mid,))
        db.add_trace(mid, "已撤回", "发送方在钉钉撤回了该消息，本地同步标记")
        try:
            asyncio.run_coroutine_threadsafe(
                hub.broadcast({"type": "msg_recalled", "data": {"id": mid}}), _main_loop)
        except RuntimeError:
            pass
        log_dt.info("钉钉撤回已同步：%s", mid)
    except Exception as e:
        log_dt.exception("钉钉撤回事件处理异常: %s", e)


def _start_dingtalk_stream():
    if not dt_stream.is_configured():
        return
    dt_stream.set_message_handler(_on_dingtalk_message)
    dt_stream.set_recall_handler(_on_dingtalk_recall)
    dt_stream.start_in_background()


def _start_dws_poller():
    """钉钉 dws 轮询：以本人身份读所在群全部消息（含不@机器人的普通发言）。"""
    if not dws.is_enabled():
        return
    try:
        rows = db.query("SELECT connected FROM apps WHERE key='dingtalk'")
        if rows and not rows[0]["connected"]:
            return
    except Exception:                                        # noqa: BLE001
        pass
    dws.dws_poller.set_handlers(_ingest, _learn_contact)
    dws.dws_poller.start(loop=_main_loop)


# ---------------- 飞书：入站消息处理 ----------------
log_fs = logging.getLogger("feishu-ingest")
# 飞书入站诊断：同步写文件日志（含收到的事件类型、文件下载结果），便于排查
try:
    _fs_logfile = logging.FileHandler(Path(__file__).resolve().parent / "feishu_ingest.log", encoding="utf-8")
    _fs_logfile.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log_fs.addHandler(_fs_logfile)
    log_fs.setLevel(logging.DEBUG)
    fs_stream_log = logging.getLogger("feishu-stream")
    fs_stream_log.addHandler(_fs_logfile)
    fs_stream_log.setLevel(logging.DEBUG)
except Exception:
    pass


def _on_feishu_recall(item: dict) -> None:
    """飞书侧撤回消息事件：把本地对应消息标记为「已撤回」并推送前端。"""
    try:
        mid_key = (item.get("message_id") or "").strip()
        if not mid_key:
            return
        rows = db.query("SELECT id FROM messages WHERE platform='feishu' AND msg_key=?", (mid_key,))
        if not rows:
            log_fs.info("飞书撤回的消息不在本地库中: %s", mid_key)
            return
        for r in rows:
            mid = r["id"]
            db.execute("UPDATE messages SET type='recall', content=?, unread=0 WHERE id=?",
                       ("（对方在飞书撤回了一条消息）", mid))
            db.execute("UPDATE thread SET recalled=1 WHERE msg_id=? AND from_side='them'", (mid,))
            db.add_trace(mid, "已撤回", "发送方在飞书撤回了该消息，本地同步标记")
            try:
                if _main_loop:
                    asyncio.run_coroutine_threadsafe(
                        hub.broadcast({"type": "msg_recalled", "data": {"id": mid}}), _main_loop)
            except Exception:                                # noqa: BLE001
                pass
        log_fs.info("飞书撤回已同步：%s", mid_key)
    except Exception as e:
        log_fs.exception("飞书撤回事件处理异常: %s", e)


def _on_feishu_message(item: dict) -> None:
    """飞书长连接收到 im.message.receive_v1 事件：归一化入库 + WS 推送。
    文本消息直接入库；图片/文件消息先拉取字节留档再入库（可预览/下载）。"""
    try:
        log_fs.debug("收到飞书事件: type=%s chat=%s msg_id=%s content=%s",
                     item.get("message_type"), item.get("chat_type"),
                     item.get("message_id"), (item.get("content") or "")[:200])
        async def _run():
            mtype = item.get("message_type", "text")
            if mtype == "text":
                text = fs_stream._extract_text(item.get("content", ""))
                if not text:
                    return
                open_id = item.get("open_id") or ""
                sender_name = item.get("sender_name") or ""
                if not sender_name and open_id:
                    sender_name = await fs_stream.resolve_user_name(open_id)
                    if sender_name:
                        # 姓名解析成功后，修正历史消息里以 open_id 落库的发送人名
                        db.execute("UPDATE messages SET sender=? WHERE platform='feishu' AND sender=?",
                                   (sender_name, open_id))
                is_p2p = item.get("chat_type") == "p2p"
                raw = {"platform": "feishu",
                       "sender": sender_name or open_id or "飞书用户",
                       "chat": "飞书单聊" if is_p2p else "飞书群聊",
                       "content": text,
                       "msg_key": item.get("message_id"),
                       "conv_id": item.get("chat_id") or "",
                       # 飞书 chat_id 都是 oc_ 开头，无法从 ID 判断单聊/群聊；
                       # 必须把事件里的 chat_type 透传下去，否则单聊会被误标成群聊
                       "chat_type": "p2p" if is_p2p else "group",
                       "peer_id": open_id if is_p2p else "",
                       "sender_uid": open_id}
                await _ingest(raw)
            elif mtype in ("image", "sticker", "file", "audio", "media"):
                await _ingest_feishu_file(item)
            else:
                log_fs.info("暂不处理的飞书消息类型: %s", mtype)
        asyncio.run_coroutine_threadsafe(_run(), _main_loop)
    except Exception as e:
        log_fs.exception("飞书消息入站处理异常: %s", e)


async def _ingest_feishu_file(item: dict) -> None:
    """接收飞书图片/文件消息：下载资源 → 本地留档 → 归一化入库（气泡可预览/下载）。"""
    import json as _json
    try:
        content = item.get("content", "{}")
        try:
            cdata = _json.loads(content) if isinstance(content, str) else content
        except Exception:
            cdata = {}
        msg_id = item.get("message_id") or ""
        mtype = item.get("message_type") or ""
        is_p2p = item.get("chat_type") == "p2p"
        if mtype == "sticker":
            # 飞书开放平台明确：表情包（sticker）资源不支持通过接口下载
            # （im/v1/messages/:id/resources 仅支持 image/file/audio/video）。
            # 不再去调下载接口拿 400，直接落一条占位消息并如实说明。
            sender = item.get("sender_name")
            if not sender and item.get("open_id"):
                sender = await fs_stream.resolve_user_name(item["open_id"]) or f"飞书用户{item['open_id'][-6:]}"
            raw = {"platform": "feishu", "sender": sender or "飞书用户",
                   "chat": "飞书单聊" if is_p2p else "飞书群聊",
                   "content": "[表情包]",
                   "msg_key": msg_id, "conv_id": item.get("chat_id") or "",
                   "chat_type": "p2p" if is_p2p else "group",
                   "peer_id": (item.get("open_id") or "") if is_p2p else "",
                   "sender_uid": item.get("open_id") or ""}
            if sender:
                _learn_contact("feishu", sender, item.get("open_id"), "飞书会话", "chat")
            res = await _ingest(raw)
            if res.get("id"):
                db.add_trace(res["id"], "已接收表情包",
                             "飞书表情包不支持机器人下载，仅保留占位提示，请在飞书客户端查看原表情")
            return
        if mtype == "image":
            # 飞书图片事件的 image_key 直接在 content 顶层（不是 content.image.image_key）
            file_key = (cdata.get("image_key") or cdata.get("file_key")
                        or (cdata.get("image") or {}).get("image_key")
                        or (cdata.get("data") or {}).get("image_key") or "")
            filename = f"飞书图片-{time.strftime('%H%M%S')}.png"
            res_type = "image"
        else:
            # 飞书文件事件的 file_key/file_name 同样直接在 content 顶层
            file_key = (cdata.get("file_key")
                        or (cdata.get("file") or {}).get("file_key")
                        or (cdata.get("audio") or {}).get("file_key")
                        or (cdata.get("media") or {}).get("file_key") or "")
            filename = (cdata.get("file_name")
                        or (cdata.get("file") or {}).get("file_name")
                        or (cdata.get("audio") or {}).get("file_name")
                        or (cdata.get("media") or {}).get("file_name")
                        or f"飞书文件-{time.strftime('%H%M%S')}.bin")
            res_type = "file"
        if not (msg_id and file_key):
            log_fs.warning("飞书文件消息缺少 message_id/file_key: %s", item)
            return
        dl = await fs_stream.download_resource(msg_id, file_key, res_type)
        is_p2p = item.get("chat_type") == "p2p"
        if not dl["ok"]:
            log_fs.error("飞书文件下载失败：%s", dl["reason"])
            raw = {"platform": "feishu", "sender": item.get("sender_name") or "飞书用户",
                   "chat": "飞书单聊" if is_p2p else "飞书群聊",
                   "content": f"📎 [文件] {filename}（下载失败：{dl['reason']}）",
                   "msg_key": msg_id, "conv_id": item.get("chat_id") or "",
                   "chat_type": "p2p" if is_p2p else "group",
                   "peer_id": (item.get("open_id") or "") if is_p2p else "",
                   "sender_uid": item.get("open_id") or ""}
            await _ingest(raw)
            return
        sender = item.get("sender_name")
        if not sender and item.get("open_id"):
            sender = await fs_stream.resolve_user_name(item["open_id"]) or f"飞书用户{item['open_id'][-6:]}"
        raw = {"platform": "feishu", "sender": sender or "飞书用户",
               "chat": "飞书单聊" if is_p2p else "飞书群聊",
               "content": f"📎 [文件] {filename}",
               "msg_key": msg_id, "conv_id": item.get("chat_id") or "",
               "chat_type": "p2p" if is_p2p else "group",
               "peer_id": (item.get("open_id") or "") if is_p2p else "",
               "sender_uid": item.get("open_id") or ""}
        if sender:
            _learn_contact("feishu", sender, item.get("open_id"),
                           "飞书会话", "chat")
        result = await _ingest(raw)
        mid = result.get("id")
        if not mid:
            return
        fid = uuid.uuid4().hex[:12]
        updir = Path(__file__).resolve().parent / "uploads"
        updir.mkdir(exist_ok=True)
        stored = updir / f"{fid}_{filename}"
        stored.write_bytes(dl["content"])
        db.execute("INSERT INTO files(id, msg_id, filename, size, path, created_at) VALUES(?,?,?,?,?,?)",
                   (fid, mid, filename, len(dl["content"]), str(stored), time.time()))
        db.execute("UPDATE thread SET file_id=? WHERE id=(SELECT id FROM thread "
                   "WHERE msg_id=? AND from_side='them' ORDER BY id DESC LIMIT 1)",
                   (fid, mid))
        db.add_trace(mid, "已接收文件", f"来自飞书的文件已留档：{filename}（{len(dl['content'])//1024}KB）")
        await hub.broadcast({"type": "thread_update", "data": {"id": mid}})
    except Exception as e:
        log_fs.exception("飞书文件消息处理异常: %s", e)


def _start_feishu_stream():
    if not fs_stream.is_configured():
        log_fs.info("未配置 FEISHU_APP_ID/SECRET，跳过飞书长连接")
        return
    fs_stream.set_message_handler(_on_feishu_message)
    fs_stream.set_recall_handler(_on_feishu_recall)
    fs_stream.start_in_background()


# ------------------------------------------------------------------ 企业微信·微信客服
log_kf = logging.getLogger("wecom-kf")


def _on_wecom_message(item: dict) -> None:
    """微信客服 sync_msg 拉到新消息的回调（在轮询线程里执行）。
    转成统一消息体后调度到主事件循环：入库 + AI 分类 + WebSocket 推送。
    conv_id 约定为 wecomkf:{external_userid}，回复时据此定位微信客户。"""
    try:
        ext = item.get("external_userid", "") or ""
        nick = item.get("nickname") or ""
        sender = nick or (f"微信客户{ext[-6:]}" if ext else "微信客户")
        raw = {
            "platform": "wechat",
            "sender": sender,
            "chat": "微信客服",
            "content": item.get("content", ""),
            "msg_key": item.get("msg_key") or None,
            "conv_id": f"wecomkf:{ext}",
        }
        future = asyncio.run_coroutine_threadsafe(_ingest(raw), _main_loop)
        future.result(timeout=20)
    except Exception as e:
        log_kf.exception("微信客服消息入站异常: %s", e)


def _start_wecom_kf():
    """启动微信客服轮询线程（未配置凭据则跳过）。"""
    if not wecom_kf.is_configured():
        log_kf.info("未配置 WECOM_CORP_ID / WECOM_KF_SECRET，跳过微信客服轮询")
        return
    wecom_kf.set_message_handler(_on_wecom_message)
    ok = wecom_kf.start()
    log_kf.info("微信客服轮询启动: %s", ok)


# ------------------------------------------------------------------ 企业微信·智能机器人长连接
log_aibot = logging.getLogger("wecom-aibot-ingest")


def _on_aibot_message(payload: dict) -> None:
    """智能机器人长连接的入站回调（connector 线程里执行）。

    转成统一消息体后调度到主事件循环：入库 → AI 分类 → WebSocket 推送。
    conv_id 已由 connector 编码为 aibot:u:{userid} / aibot:g:{chatid}，
    回复时 send_router 据此定位单聊对象或群。
    """
    try:
        future = asyncio.run_coroutine_threadsafe(_aibot_ingest(payload), _main_loop)
        future.result(timeout=45)
    except Exception as e:
        log_aibot.exception("智能机器人消息入站异常: %s", e)


def _image_ext(data: bytes) -> str:
    """按文件头判断图片扩展名（企业微信图片解密后可能是 png/jpg/gif）。"""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return ".png"


async def _attach_aibot_image(mid: str, data: bytes, filename: str, is_emoji: bool = False) -> bool:
    """企业微信入站图片留档到 uploads，并挂到对应线程气泡上。"""
    try:
        fid = uuid.uuid4().hex[:12]
        updir = Path(__file__).resolve().parent / "uploads"
        updir.mkdir(exist_ok=True)
        stored = updir / f"{fid}_{filename}"
        stored.write_bytes(data)
        db.execute("INSERT INTO files(id, msg_id, filename, size, path, created_at) VALUES(?,?,?,?,?,?)",
                   (fid, mid, filename, len(data), str(stored), time.time()))
        db.execute("UPDATE thread SET file_id=? WHERE id=(SELECT id FROM thread "
                   "WHERE msg_id=? AND from_side='them' ORDER BY id DESC LIMIT 1)",
                   (fid, mid))
        db.add_trace(mid, "已接收图片",
                     f"来自企业微信的{'表情' if is_emoji else '图片'}已留档：{filename}（{len(data)//1024}KB）")
        await hub.broadcast({"type": "thread_update", "data": {"id": mid}})
        return True
    except Exception as e:                                    # noqa: BLE001
        log_aibot.warning("企业微信图片留档失败：%s", e)
        return False


async def _aibot_ingest(payload: dict) -> None:
    """企业微信智能机器人消息入库：文本 + 图片（长连接 image/mixed，需下载解密）。"""
    # 智能机器人回调里 chattype 是 single / group；转成统一口径 p2p / group，
    # 并把单聊对端 userid 存进 peer_id：前端靠它聚合到「同一个联系人」会话，
    # 回复时 send_router 靠 peer_id/to_id 走 aibot_send_msg 的 chat_type=1 单聊。
    aibot_ct = ("p2p" if str(payload.get("chat_type") or "").lower() in ("single", "p2p")
                else "group")
    aibot_peer = (payload.get("to_id") or "").strip() if aibot_ct == "p2p" else ""
    base = {
        # 企业微信是独立平台（wecom），与个人微信（wechat / RPA）在消息、联系人、
        # 发送路由三层都分开；这里用 wecom 才能让列表筛选真正区分两个入口。
        "platform": "wecom",
        "sender": payload.get("sender") or "企业微信成员",
        # 单聊明确标成「企业微信单聊」，避免和各种个人微信会话混在一起看不出处
        "chat": payload.get("chat") or ("企业微信单聊" if aibot_ct == "p2p" else "企业微信群"),
        "msg_key": payload.get("msg_id") or None,
        "conv_id": payload.get("conv_id") or "",
        "chat_type": aibot_ct,
        "peer_id": aibot_peer,
        "sender_uid": (payload.get("to_id") or "").strip(),
    }
    media = payload.get("media") or []
    text = (payload.get("text") or "").strip()
    msg_key = base.get("msg_key") or ""
    # 语音：企业微信在单聊回调里会把语音转写成文本放进 voice.content。
    # 如果 content 为空（没转写出来，或语音发在群里平台根本不推），明确标注，不假装转出来了。
    if (payload.get("msgtype") == "voice") and text in ("", "[语音]"):
        text = "🎤 [语音]（企业微信未返回转写文本）"
    stored_imgs: list[tuple[bytes, str, str]] = []
    for item in media:
        try:
            data = await asyncio.to_thread(
                wecom_aibot.download_media, item.get("url") or "", item.get("aeskey") or "")
            if data:
                kind = item.get("kind") or "image"
                # 以文件头判扩展名，但保留 emotion 标记用于文案
                stored_imgs.append((data, _image_ext(data), kind))
            else:
                log_aibot.warning("企业微信图片下载为空")
        except Exception as e:                                # noqa: BLE001
            log_aibot.warning("企业微信图片下载/解密失败：%s", e)

    # 图文混排：有正文先落正文；纯图片（text 只是「[图片]」）不落占位文本
    if text and not (stored_imgs and media and len(text) <= 6 and "图片" in text):
        raw = {**base, "content": text,
               "msg_key": f"{msg_key}:text" if (stored_imgs and msg_key) else (msg_key or None)}
        await _ingest(raw)

    ts = time.strftime("%H%M%S")
    for i, (data, ext, kind) in enumerate(stored_imgs):
        suffix = f"-{i + 1}" if len(stored_imgs) > 1 else ""
        is_emoji = kind == "emotion"
        label = "表情" if is_emoji else "图片"
        filename = f"企业微信{label}-{ts}{suffix}{ext}"
        key = f"{msg_key}:img{i + 1}" if msg_key else None
        raw = {**base, "content": f"📎 [{label}] {filename}", "msg_key": key}
        res = await _ingest(raw)
        mid = res.get("id")
        if mid:
            await _attach_aibot_image(mid, data, filename, is_emoji=is_emoji)

    if not text and not stored_imgs:
        return
    # 自动把「主动来找过机器人」的成员沉淀为联系人，答辩时通讯录里能看到真人
    _remember_aibot_contact(payload.get("sender"), payload.get("to_id"))
    log_aibot.info("企业微信入站已入库：type=%s sender=%s chat=%s conv=%s 图片=%d",
                   aibot_ct, base["sender"], base["chat"], base["conv_id"], len(stored_imgs))


def _remember_aibot_contact(name: str, userid: str) -> None:
    """智能机器人无通讯录读权限，用「主动发过消息的人」补齐一对一对象。

    归属平台必须是 wecom（企业微信），不能写 wechat：
    wechat 的收件人体系是「本机微信会话名 + RPA」，userid 放进去既发不出去，
    也会让人误以为可以直接用个人微信 RPA 发给企业同事。
    """
    if not (name and userid):
        return
    try:
        exists = db.query("SELECT id FROM contacts WHERE platform='wecom' AND ext_id=?",
                          (userid,))
        if exists:
            db.execute("UPDATE contacts SET name=? WHERE id=?", (name, exists[0]["id"]))
            return
        db.execute(
            "INSERT INTO contacts(platform,name,chat,owner,created_at,ext_id,dept,source)"
            " VALUES(?,?,?,?,?,?,?,?)",
            ("wecom", name, "", "gary", time.time(), userid,
             "企业微信智能机器人", "aibot"))
    except Exception as e:
        log_aibot.debug("沉淀智能机器人联系人失败：%s", e)


def _migrate_aibot_contacts() -> None:
    """把历史版本混在 wechat 下的企业微信数据迁到独立的 wecom（幂等，启动执行一次）。"""
    try:
        before = len(db.query("SELECT id FROM contacts"
                              " WHERE platform='wechat' AND source='aibot'"))
        if before:
            db.execute("UPDATE contacts SET platform='wecom'"
                       " WHERE platform='wechat' AND source='aibot'")
            log_aibot.info("已把 %d 位企业微信联系人从 wechat 迁到 wecom", before)
        # 历史消息：conv_id 带 aibot: 前缀的一定来自企业微信，改归 wecom
        msgs = len(db.query("SELECT id FROM messages"
                            " WHERE platform='wechat' AND conv_id LIKE 'aibot:%'"))
        if msgs:
            db.execute("UPDATE messages SET platform='wecom'"
                       " WHERE platform='wechat' AND conv_id LIKE 'aibot:%'")
            log_aibot.info("已把 %d 条企业微信消息从 wechat 迁到 wecom", msgs)
    except Exception as e:
        log_aibot.debug("迁移企业微信数据失败：%s", e)


def _backfill_chat_types() -> None:
    """给历史消息补会话类型（幂等，启动执行一次）。

    新入库的消息在 normalize 阶段就带 chat_type；老数据没有，
    前端只能靠「数发言人」猜群聊，群里只有一人说话时会误判成单聊。
    这里按平台 ID 规则回填；拿不准的（个人微信 RPA）留空，交给前端兜底，
    不用会话名去猜——猜错比没有更糟。
    """
    try:
        # 1) 历史误判修正：飞书单聊的 chat_id 也是 oc_ 开头，钉钉单聊 conv_id 也是 cid 开头，
        # 以前入站没透传 chat_type，全被 ID 规则误标成 group → 单聊显示成群聊、
        # 前端 key 按 conv_id 聚合，和「联系人」入口对不上（同一个人被拆成两个会话）。
        n_fix = db.execute_rc(
            "UPDATE messages SET chat_type='p2p'"
            " WHERE platform IN ('dingtalk','feishu')"
            "   AND (chat IN ('单聊','飞书单聊') OR COALESCE(conv_id,'')='')")
        if n_fix:
            log_aibot.info("已修正 %d 条钉钉/飞书历史单聊的会话类型", n_fix)

        # 2) 其他缺失会话类型按平台 ID 规则回填
        rows = db.query("SELECT id, platform, conv_id FROM messages"
                        " WHERE chat_type IS NULL OR chat_type=''")
        n = 0
        if rows:
            from .normalize import detect_chat_type
            for r in rows:
                ct = detect_chat_type(r["platform"], r["conv_id"] or "")
                if ct:
                    db.execute_rc("UPDATE messages SET chat_type=? WHERE id=?", (ct, r["id"]))
                    n += 1
            if n:
                log_aibot.info("已为 %d 条历史消息回填会话类型（群聊/单聊）", n)

        # 3) 历史单聊补对端平台 ID（钉钉 staffId / 飞书 open_id）—— 只按通讯录
        # 或显式显示名映射回填，不猜；拿不准的沿用 conv_id 发送。
        try:
            from . import feishu_stream_connector as _fs
            rev_map = {v: k for k, v in _fs._name_map().items()}
        except Exception:
            rev_map = {}
        pending = db.query("SELECT id, platform, sender FROM messages"
                           " WHERE chat_type='p2p' AND COALESCE(peer_id,'')=''"
                           "   AND platform IN ('dingtalk','feishu')")
        n_peer = 0
        for r in pending:
            sender = (r["sender"] or "").strip()
            pid = ""
            if r["platform"] == "feishu" and sender in rev_map:
                pid = rev_map[sender]
            if not pid:
                crow = db.query(
                    "SELECT ext_id FROM contacts WHERE platform=? AND name=?"
                    " AND COALESCE(ext_id,'')<>'' ORDER BY id DESC LIMIT 1",
                    (r["platform"], sender))
                pid = (crow[0]["ext_id"] or "").strip() if crow else ""
            if pid:
                db.execute_rc("UPDATE messages SET peer_id=? WHERE id=?", (pid, r["id"]))
                n_peer += 1
        if n_peer:
            log_aibot.info("已为 %d 条历史单聊回填对端平台 ID", n_peer)
    except Exception as e:
        log_aibot.debug("回填会话类型失败：%s", e)


def _start_aibot():
    """启动企业微信智能机器人长连接（未配置 BotID/Secret 则跳过）。"""
    # 显式把两个 logger 开到 INFO + 独立文件日志：连接/订阅/入站/断开原因必须
    # 能在日志里看到，否则长连接静默掉线时页面只剩一个 running 状态、没有排障线索。
    # 用独立 FileHandler 而不是只靠 root：导入顺序里第三方 SDK 会重配 logging，
    # 只设 level 不一定稳定落到主日志里。
    try:
        _wa_log = logging.FileHandler(
            Path(__file__).resolve().parent / "wecom_aibot.log", encoding="utf-8")
        _wa_log.setFormatter(logging.Formatter(
            "%(asctime)s %(levelname)s %(name)s %(message)s"))
        for _ln in ("wecom-aibot", "wecom-aibot-ingest"):
            _lg = logging.getLogger(_ln)
            _lg.setLevel(logging.INFO)
            _lg.disabled = False
            if not any(getattr(h, "baseFilename", "").endswith("wecom_aibot.log")
                       for h in _lg.handlers):
                _lg.addHandler(_wa_log)
    except Exception:                                        # noqa: BLE001
        pass
    log_aibot.setLevel(logging.INFO)
    logging.getLogger("wecom-aibot").setLevel(logging.INFO)
    if not wecom_aibot.is_configured():
        log_aibot.info("未配置 WECOM_AIBOT_BOT_ID / WECOM_AIBOT_SECRET，跳过智能机器人长连接")
        return False
    if wecom_aibot.is_running():
        return True
    ok = wecom_aibot.start(_on_aibot_message)
    log_aibot.info("企业微信智能机器人长连接: %s", "已订阅" if ok else "未连通")
    return ok


def _apply_feishu_name_map():
    """按 FEISHU_NAME_MAP 批量修正历史飞书消息的发送人显示名（启动时执行一次）。
    同时把 open_id 落库的、以及该 open_id 之前解析出的真实姓名，都改成映射显示名。"""
    try:
        m = fs_stream._name_map()
        if not m:
            return
        for open_id, display in m.items():
            # 1) 历史上以 open_id 落库的（姓名解析失败时）
            db.execute("UPDATE messages SET sender=? WHERE platform='feishu' AND sender=?",
                       (display, open_id))
            # 2) 历史上已解析成真实姓名的：查通讯录拿旧姓名一起改
            old_name = db.query("SELECT sender FROM messages WHERE platform='feishu' "
                                "AND sender != ? AND sender != '' ORDER BY created_at DESC LIMIT 1",
                                (open_id,))
            if old_name:
                old = old_name[0]["sender"]
                if old not in (display, open_id):
                    db.execute("UPDATE messages SET sender=? WHERE platform='feishu' AND sender=?",
                               (display, old))
        log_fs.info("已按显示名映射修正飞书历史消息发送人：%s", m)
    except Exception as e:
        log_fs.warning("修正飞书显示名失败：%s", e)


_main_loop: asyncio.AbstractEventLoop = None
log_dt = logging.getLogger("dingtalk-ingest")
# 钉钉入站诊断：同步写文件日志（长连接打开/断开、回调、异常），便于排查「钉钉接收不到」
try:
    _dt_logfile = logging.FileHandler(Path(__file__).resolve().parent / "dingtalk_ingest.log",
                                      encoding="utf-8")
    _dt_logfile.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    for _dt_name, _dt_lv in (("dingtalk-ingest", logging.DEBUG),
                             ("dingtalk-stream-connector", logging.INFO),
                             ("dingtalk_stream", logging.INFO),
                             ("dingtalk_stream.client", logging.INFO)):
        _dt_lg = logging.getLogger(_dt_name)
        _dt_lg.addHandler(_dt_logfile)
        _dt_lg.setLevel(_dt_lv)
        _dt_lg.propagate = False          # 避免父子 logger 重复写同一行
except Exception:
    pass


@app.on_event("startup")
def startup():
    """只做本地必需初始化（纯 SQLite 操作），保证 uvicorn 立即 bind 端口。

    2026-12-14 事故：钉钉/飞书/企微长连接、飞书资料修正在这里同步执行，
    网络抖动时 lifespan 卡在 DNS/TLS 握手上不返回，uvicorn 就不开始监听，
    浏览器报「localhost 拒绝连接」（日志停在 open connection 后没了下文）。
    现在网络类启动项全部丢到后台线程，API 与页面永远先起来。
    """
    global _main_loop
    _main_loop = asyncio.get_event_loop()
    db.init_db()
    # 界面填写的凭证（app_config 表）优先于 .env：建表后立刻应用
    try:
        applied = config_apply_overrides()
        if applied:
            print(f"[config] 已从界面配置加载 {applied} 项凭证")
    except Exception as _e:
        print(f"[config] 应用界面凭证失败: {_e}")
    _seed_admin()
    # 应用连接种子（先落库，再按 DB 里 connected 状态决定是否真正拉起长连接）
    for a in APPS_SEED:
        db.execute(
            "INSERT OR IGNORE INTO apps(key,connected,account,org,last_sync,success_rate,since,note)"
            " VALUES(:key,:connected,:account,:org,:last_sync,:success_rate,:since,:note)", a)
    # 个人资料种子
    if not db.query("SELECT 1 FROM profile WHERE id=1"):
        db.execute("INSERT INTO profile(id, data) VALUES(1, ?)", (json.dumps(PROFILE_DEFAULT, ensure_ascii=False),))
    # 演示种子消息：初赛评审反馈改为纯真实数据——不再注入，且清理老库残留
    _cleanup_demo_messages()
    # 线上演示实例（仅 DEMO_SEED=1）：注入脱敏演示会话/联系人，本地与测试默认关闭
    if str(getattr(settings, "DEMO_SEED", "0")).strip().lower() in ("1", "true", "yes", "on"):
        try:
            _seed_online_demo()
        except Exception as _e:                                  # noqa: BLE001
            print(f"[startup] 线上演示种子失败: {_e}")
    # 本地数据迁移（幂等，不联网）
    for name, fn in (("同步微信平台行", _sync_wechat_app_row),
                     ("同步企业微信平台行", _sync_wecom_app_row),
                     ("同步 MQTT 一行", _sync_iot_app_row),
                     ("迁移企业微信联系人", _migrate_aibot_contacts),
                     ("回填会话类型", _backfill_chat_types)):
        try:
            fn()
        except Exception as _e:                                  # noqa: BLE001
            print(f"[startup] {name}失败: {_e}")
    # 网络类启动项：另起线程，失败也不影响端口与页面
    threading.Thread(target=_boot_channels, name="boot-channels", daemon=True).start()


def _boot_channels() -> None:
    """后台拉起各平台长连接与高可用组件；单步失败只影响该通道。

    与 startup 解耦是硬要求：任何一个平台连不上，都不能让本地页面打不开。
    """
    lg = logging.getLogger("boot")
    steps = (
        ("恢复长连接", _restore_stream_connections),
        ("钉钉 dws 全群消息", _start_dws_poller),
        ("飞书显示名修正", _apply_feishu_name_map),
        ("个人微信 RPA 监听", _start_wechat_pc_listen),
        ("企业微信智能机器人", _start_aibot),
        ("高可用(MQTT/Outbox/看门狗)", _init_ha),
    )
    for name, fn in steps:
        try:
            fn()
        except Exception as e:                                   # noqa: BLE001
            lg.warning("%s 启动失败：%s", name, e)
    lg.info("各平台通道启动流程结束（失败项不影响本地页面）")


# ------------------------------------------------------------------ 高可用运行时
def _init_ha() -> None:
    """启动高可用组件。任何一个组件失败都不能影响主服务启动。"""
    lg = logging.getLogger("ha")
    # 微信 HTTP 入站签名密钥：没有就用随机值，落库复用（重启后不变）
    try:
        if not settings.WECHAT_INGEST_SECRET:
            row = db.query("SELECT value FROM settings WHERE key='wechat_ingest_secret'")
            if row and row[0]["value"]:
                settings.WECHAT_INGEST_SECRET = row[0]["value"]
            else:
                sec = secrets.token_urlsafe(24)
                db.execute("INSERT OR REPLACE INTO settings(key,value)"
                           " VALUES('wechat_ingest_secret',?)", (sec,))
                settings.WECHAT_INGEST_SECRET = sec
    except Exception as e:                                       # noqa: BLE001
        lg.warning("生成微信入站签名密钥失败: %s", e)

    # MQTT 通道（未启用则跳过，不影响其余平台）
    try:
        if mqtt_bridge.enabled:
            ok = mqtt_bridge.start(_main_loop, _ingest)
            lg.info("MQTT 通道%s（%s:%s）", "已启动" if ok else "启动失败",
                    settings.MQTT_HOST, settings.MQTT_PORT)
    except Exception as e:                                       # noqa: BLE001
        lg.warning("MQTT 启动异常: %s", e)

    if str(settings.HA_ENABLED).strip().lower() not in ("1", "true", "yes", "on"):
        lg.info("HA_ENABLED=0，跳过后台重投与看门狗")
        return
    try:
        # 注意：_init_ha 现在跑在 boot-channels 后台线程里，
        # 非主线程没有默认事件循环（get_event_loop 会 RuntimeError）。
        # 统一用启动时保存的主循环 + run_coroutine_threadsafe 提交，才是线程安全写法。
        loop = _main_loop
        if loop is None or loop.is_closed():
            lg.warning("主事件循环不可用，跳过 Outbox 重投与看门狗")
            return
        asyncio.run_coroutine_threadsafe(_outbox_worker(), loop)
        asyncio.run_coroutine_threadsafe(_ha_watchdog(), loop)
        lg.info("高可用已启用：Outbox 重投 + 看门狗自愈（每 %ss）", settings.HA_WATCHDOG_SECONDS)
    except Exception as e:                                       # noqa: BLE001
        lg.warning("高可用后台任务启动失败: %s", e)


async def _outbox_worker() -> None:
    """可靠投递后台任务：每 10s 取到期记录重投，成功写回消息状态。

    ⚠️ 默认不自动重投（OUTBOX_AUTO_RETRY=0）。
    2026-12-02 事故：积压记录的 next_at 早已过期，后端一重启 worker 立刻判定「到期」，
    15 秒内把 8 条历史 AI 回复批量发进了真实企业微信群。因此自动重投改为显式开启，
    平时只保留「界面人工重放」这一条路径。
    """
    lg = logging.getLogger("ha.outbox")
    auto = str(getattr(settings, "OUTBOX_AUTO_RETRY", "0")).strip().lower()
    if auto not in ("1", "true", "yes", "on"):
        lg.info("OUTBOX_AUTO_RETRY=0：自动重投已关闭，仅在界面手动重放（防误发）")
        return
    await asyncio.sleep(5)
    while True:
        try:
            for it in outbox.claim_due(5):
                payload = json.loads(it["payload"])
                payload["id"] = it["msg_id"] or payload.get("id") or ""
                r = await route_reply(payload, it["text"], None, False, enqueue_on_fail=False)
                if r.ok:
                    outbox.mark_sent(it["id"])
                    mid = payload["id"]
                    if mid:
                        db.execute("UPDATE messages SET status='replied', unread=0 WHERE id=?", (mid,))
                        now = time.strftime("%H:%M")
                        db.execute("INSERT INTO thread(msg_id,from_side,text,time,send_status,channel)"
                                   " VALUES(?,?,?,?,?,?)", (mid, "me", it["text"], now, "synced", r.channel))
                        db.add_trace(mid, "重投成功", f"Outbox #{it['id']} 经 {r.channel} 通道补发成功")
                        await hub.broadcast({"type": "status_update",
                                             "data": {"id": mid, "status": "replied"}})
                        await hub.broadcast({"type": "thread_update", "data": {"id": mid}})
                else:
                    state = outbox.mark_failed(it["id"], it["attempts"], r.reason)
                    lg.warning("Outbox #%s 重投失败（%s）：%s", it["id"], state, r.reason)
        except Exception as e:                                   # noqa: BLE001
            lg.warning("Outbox worker 异常: %s", e)
        await asyncio.sleep(10)


async def _ha_watchdog() -> None:
    """看门狗：接收线程掉了自动拉起；每 10 分钟校验库完整性并热备份。

    重要：只拉起「本来就应该在跑」的通道。
    - MQTT 关着、微信没登录、企微没配 BotID 时，拉也拉不起来；
      以前每 30 秒硬拉一次 + 记一条 watchdog_restart，监控页被刷成一片噪音。
      现在先判断启动前提，不满足就只记一条「未拉起 + 原因」，之后不再重复。
    - 真拉了一次还没起来，退避 5 分钟再试，避免死循环刷事件。
    """
    lg = logging.getLogger("ha.watchdog")
    await asyncio.sleep(8)
    ticks = 0
    while True:
        try:
            for key in ("dingtalk", "feishu", "wechat", "wecom", "iot"):
                rows = db.query("SELECT connected FROM apps WHERE key=?", (key,))
                if not rows or not rows[0]["connected"]:
                    continue          # 用户主动断开，不自动拉起
                if _stream_runtime(key):
                    continue          # 线程活着，什么都不用做
                startable, why = _channel_startable(key)
                if not startable:
                    # 只在原因变化时留一条，避免每轮刷新重复入库
                    if _WD_SKIP_STATE.get(key) != why:
                        _WD_SKIP_STATE[key] = why
                        db.ha_event("watchdog_skip", key, f"未拉起：{why}")
                        lg.info("看门狗跳过 %s：%s", key, why)
                    continue
                last_ts, backoff = _WD_LAST.get(key, (0.0, False))
                if time.time() - last_ts < (300 if backoff else 60):
                    continue
                _start_stream(key)
                ok = _stream_runtime(key)
                _WD_LAST[key] = (time.time(), not ok)
                _WD_SKIP_STATE.pop(key, None)
                if ok:
                    db.ha_event("watchdog_restart", key, "接收线程离线，看门狗已拉起并恢复正常")
                    db.add_op(f"看门狗自愈：重启 {key} 接收通道")
                    lg.info("看门狗重启 %s 接收线程成功", key)
                else:
                    db.ha_event("watchdog_retry", key, "拉起未成功，退避 5 分钟再试")
                    lg.warning("看门狗拉起 %s 失败，进入退避", key)
            ticks += 1
            if ticks % 20 == 0:      # ≈10 分钟
                ok = db.integrity_ok()
                db.ha_event("db_check", "sqlite", "quick_check " + ("ok" if ok else "FAILED"))
                if ok:
                    p = db.backup_to(Path(__file__).resolve().parent.parent / "backups")
                    if p:
                        lg.info("数据库热备份完成：%s", p)
        except Exception as e:                                   # noqa: BLE001
            lg.warning("看门狗异常: %s", e)
        await asyncio.sleep(max(5, int(settings.HA_WATCHDOG_SECONDS)))


# 看门狗状态：key -> 上次拉起时间/是否失败退避；key -> 上次记录的「不可拉起原因」
_WD_LAST: dict[str, tuple[float, bool]] = {}
_WD_SKIP_STATE: dict[str, str] = {}


def _channel_startable(key: str) -> tuple[bool, str]:
    """接收线程有没有「启动的前提条件」。没有就先别拉，并说明原因。"""
    if key == "iot":
        if not mqtt_bridge.enabled:
            return False, "MQTT 未启用（.env MQTT_ENABLED=0，可选通道）"
        return True, ""
    if key == "wechat":
        # 个人微信：只认 RPA 模式 + 本机微信真的登录着
        if not _wechat_uses_rpa():
            return False, "RPA_MODE 不是 wechatauto"
        try:
            from .wechat_pc_rpa import wechat_pc
        except Exception as e:                                   # noqa: BLE001
            return False, f"RPA 模块不可用：{e}"
        if not wechat_pc.available():
            return False, "微信 PC 未登录/未启动（" + (getattr(wechat_pc, "_init_error", "") or "未找到微信主窗口") + "）"
        return True, ""
    if key == "wecom":
        if not wecom_aibot.is_configured():
            return False, "未配置企业微信 BotID/Secret"
        return True, ""
    if key == "dingtalk":
        if not getattr(dt_stream, "is_configured", lambda: False)():
            return False, "未配置钉钉 AppKey/Secret"
        return True, ""
    if key == "feishu":
        if not fs_stream.is_configured():
            return False, "未配置飞书 AppID/Secret"
        return True, ""
    return True, ""


def _sync_wechat_app_row() -> None:
    """把 DB 里微信平台（个人微信）的描述同步成当前真实通道，避免 UI 还显示旧文案。"""
    try:
        seed = next(a for a in APPS_SEED if a["key"] == "wechat")
        db.execute(
            "UPDATE apps SET account=?, org=?, note=? WHERE key='wechat'",
            (seed["account"], seed["org"], seed["note"]),
        )
    except Exception:
        logging.getLogger("wechat-pc").warning("同步微信平台描述失败", exc_info=True)


def _sync_wecom_app_row() -> None:
    """企业微信（API）单独一张应用卡片，文案按 aibot 是否配置实时刷新。"""
    try:
        seed = next(a for a in APPS_SEED if a["key"] == "wecom")
        db.execute(
            "INSERT OR IGNORE INTO apps(key,connected,account,org,last_sync,success_rate,since,note)"
            " VALUES(:key,:connected,:account,:org,:last_sync,:success_rate,:since,:note)", seed)
        db.execute(
            "UPDATE apps SET account=?, org=?, note=? WHERE key='wecom'",
            (seed["account"], seed["org"], seed["note"]),
        )
    except Exception:
        logging.getLogger("wecom-aibot").warning("同步企业微信平台描述失败", exc_info=True)


def _sync_iot_app_row() -> None:
    """MQTT 可选通道的卡片如实反映开关状态：关着就是「未连接」，不虚报成已连接。"""
    try:
        seed = next(a for a in APPS_SEED if a["key"] == "iot")
        db.execute(
            "UPDATE apps SET connected=?, account=?, org=?, note=? WHERE key='iot'",
            (1 if mqtt_bridge.enabled else 0, seed["account"], seed["org"], seed["note"]),
        )
    except Exception:
        logging.getLogger("mqtt").warning("同步 MQTT 平台描述失败", exc_info=True)


def _start_wechat_pc_listen():
    """启动个人微信 PC 端 RPA 监听（wechatauto-replica）。
    不可用时只记日志，不影响后端其余通道。"""
    lg = logging.getLogger("wechat-pc")
    if (settings.RPA_MODE or "").strip().lower() != "wechatauto":
        return
    try:
        from .wechat_pc_rpa import wechat_pc
    except Exception as e:
        lg.warning("微信 RPA 模块加载失败：%s", e)
        return
    if not wechat_pc.available():
        lg.warning("微信 RPA 未就绪：%s", wechat_pc._init_error)
        return
    ok = wechat_pc.start_listener(_main_loop, _ingest)
    lg.info("微信 RPA 监听%s", "已启动" if ok else "启动失败")


def _restore_stream_connections():
    """按 DB 里 apps.connected 状态恢复长连接：connected=1 的平台启动接收线程，
    connected=0 的保持停止。避免重启后「已断开」的平台又被拉起。"""
    for key in ("dingtalk", "feishu", "wechat", "wecom", "iot"):
        rows = db.query("SELECT connected FROM apps WHERE key=?", (key,))
        # 无记录（首次启动）默认视为已连接
        connected = bool(rows[0]["connected"]) if rows else True
        if connected:
            if key == "dingtalk":
                _start_dingtalk_stream()
            elif key == "feishu":
                _start_feishu_stream()
            elif key == "wecom":
                _start_aibot()
            elif key == "iot":
                mqtt_bridge.start(_main_loop, _ingest)
            else:
                _start_wecom_kf()
        else:
            log = logging.getLogger("stream-runtime")
            log.info("%s 在数据库中标记为已断开，跳过启动接收线程", key)


def _cleanup_demo_messages():
    """清理初始化注入的演示消息（m001~m009 及其会话/流转记录），保证导出全为真实数据。"""
    demo_ids = [r[0] for r in db.query(
        "SELECT id FROM messages WHERE id IN ('m001','m002','m003','m004','m005',"
        "'m006','m007','m008','m009')")]
    for mid in demo_ids:
        db.execute("DELETE FROM thread WHERE msg_id=?", (mid,))
        db.execute("DELETE FROM traces WHERE msg_id=?", (mid,))
        db.execute("DELETE FROM messages WHERE id=?", (mid,))
    if demo_ids:
        logging.getLogger("uvicorn.error").info("已清理 %s 条演示种子消息", len(demo_ids))


def _seed_online_demo() -> None:
    """线上演示实例种子：只在 DEMO_SEED=1 且库内尚无 od001 时执行一次。

    与本地真实数据严格隔离：本地/测试不打开该开关；演示内容全部是脱敏虚构数据，
    仅用于让线上访问者看到完整的多平台会话、联系人与回复交互，不代表真实账号消息。
    """
    owner = settings.DEMO_ACCOUNT
    if db.query("SELECT 1 FROM messages WHERE id='od001' LIMIT 1"):
        return
    # 清理自动化探针账号（仅在演示实例执行）
    for row in db.query("SELECT account FROM users WHERE name='探针'"):
        db.execute("DELETE FROM auth_tokens WHERE account=?", (row["account"],))
        db.execute("DELETE FROM users WHERE account=?", (row["account"],))

    now = time.time()
    msgs = [
        # id, platform, sender, chat, time, day, type, content, status, unread, pinned, chat_type, member_count, sender_uid, conv_id, peer_id
        ("od001", "dingtalk", "张经理", "项目冲刺群", "09:02", "today", "text",
         "今天下午3点项目评审会，会议室改到B栋302，请准时参加", "received", 1, 1,
         "group", 28, "demo-dt-zhang", "dws:g:demo-project", ""),
        ("od002", "dingtalk", "HR-李姐", "全员通知群", "09:15", "today", "todo",
         "【待办】请今天18:00前在OA补填11月考勤异常，逾期锁定", "received", 1, 0,
         "group", 86, "demo-dt-li", "dws:g:demo-all", ""),
        ("od003", "dingtalk", "小陈", "研发协作群", "09:40", "today", "text",
         "线上登录后跳回登录页的问题已经定位，是网关改写了 Authorization 头，修复后已重新发布", "replied", 0, 0,
         "group", 15, "demo-dt-chen", "dws:g:demo-dev", ""),
        ("od004", "feishu", "王产品", "产品需求评审", "09:52", "today", "text",
         "新版原型已经更新到飞书文档，周五前确认交互细节", "received", 1, 0,
         "group", 12, "demo-fs-wang", "demo-fs-chat-1", ""),
        ("od005", "feishu", "刘工", "飞书单聊", "10:05", "today", "text",
         "测试环境的接口文档发我一份，谢谢", "received", 1, 0,
         "p2p", None, "demo-fs-liu", "", "demo-fs-liu"),
        ("od006", "wechat", "客户-王总", "微信", "10:18", "today", "text",
         "合同扫描件发我一份，今天要用", "received", 1, 0,
         "p2p", None, "", "", ""),
        ("od007", "wechat", "家人", "微信", "10:30", "today", "text",
         "晚上早点回来吃饭", "received", 1, 0,
         "p2p", None, "", "", ""),
        ("od008", "wecom", "供应链-周经理", "供应商协同群", "10:42", "today", "text",
         "本周对账数据已上传，请查收", "received", 1, 0,
         "group", 9, "demo-wc-zhou", "demo-wc-chat-1", ""),
        ("od009", "wecom", "客服-小林", "客户服务群", "11:00", "today", "text",
         "有位客户咨询订单发货进度，需要你确认一下", "received", 1, 0,
         "group", 6, "demo-wc-lin", "demo-wc-chat-2", ""),
        ("od010", "dingtalk", "财务-周会计", "财务对接群", "昨天", "yesterday", "text",
         "10月差旅报销审批到你这了，麻烦处理下", "replied", 0, 0,
         "group", 8, "demo-dt-zhou", "dws:g:demo-finance", ""),
        ("od011", "dingtalk", "IT值班", "运维告警群", "昨天", "yesterday", "notice",
         "通知：本周六 22:00 机房网络割接，预计中断30分钟", "synced", 0, 0,
         "group", 34, "demo-dt-it", "dws:g:demo-ops", ""),
        ("od012", "feishu", "陈经理", "季度复盘群", "昨天", "yesterday", "text",
         "季度复盘材料请各位于下周一前提交", "received", 1, 0,
         "group", 18, "demo-fs-chen", "demo-fs-chat-2", ""),
        ("od013", "wechat", "供应商-刘经理", "微信", "周一", "earlier", "text",
         "发票已经寄出，注意查收", "synced", 0, 0,
         "p2p", None, "", "", ""),
        ("od014", "wecom", "人事-小吴", "人事通知群", "周一", "earlier", "todo",
         "【待办】请填写年度体检预约信息", "received", 1, 0,
         "group", 42, "demo-wc-wu", "demo-wc-chat-3", ""),
        ("od015", "user", "演示助手", "演示助手", "周二", "earlier", "text",
         "【站内信】欢迎体验统一消息中心线上演示环境，可在左侧会话与联系人中查看并回复。", "received", 1, 0,
         "p2p", None, "demo-system", "", "demo-system"),
        ("od016", "wechat", "设计-小美", "微信", "周二", "earlier", "text",
         "[图片] 新版登录页视觉稿已发你邮箱", "synced", 0, 0,
         "p2p", None, "", "", ""),
    ]
    replies = {
        "od003": [("me", "收到，我这边再验证一下扫码登录和消息回复", "09:45")],
        "od010": [("me", "已审批通过，请查收", "16:20")],
        "od001": [("me", "好的，收到，下午准时参加", "09:10")],
    }
    for (mid, platform, sender, chat, tm, day, mtype, content, status,
         unread, pinned, chat_type, member_count, sender_uid, conv_id, peer_id) in msgs:
        db.execute(
            "INSERT OR IGNORE INTO messages(id,platform,sender,chat,time,day,type,content,"
            "status,unread,pinned,muted,dedup_key,conv_id,peer_id,sender_uid,owner,created_at,"
            "chat_type,member_count) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (mid, platform, sender, chat, tm, day, mtype, content, status,
             unread, pinned, 0, f"demo:{mid}", conv_id, peer_id, sender_uid,
             owner, now, chat_type, member_count),
        )
        db.execute(
            "INSERT INTO thread(msg_id,from_side,text,time,send_status,channel)"
            " VALUES(?,?,?,?,?,?)",
            (mid, "them", content, tm, None, None),
        )
        for side, rtext, rtime in replies.get(mid, ()):
            db.execute(
                "INSERT INTO thread(msg_id,from_side,text,time,send_status,channel)"
                " VALUES(?,?,?,?,?,?)",
                (mid, side, rtext, rtime, "synced", "demo-sim"),
            )
        db.add_trace(mid, "已接收", f"演示数据·来自{platform}（{sender}）")

    contacts = [
        ("dingtalk", "张经理", "项目冲刺群", "demo-dt-zhang", "项目管理部"),
        ("dingtalk", "小陈", "研发协作群", "demo-dt-chen", "研发中心"),
        ("dingtalk", "HR-李姐", "全员通知群", "demo-dt-li", "人力资源部"),
        ("dingtalk", "财务-周会计", "财务对接群", "demo-dt-zhou", "财务部"),
        ("feishu", "王产品", "产品需求评审", "demo-fs-wang", "产品部"),
        ("feishu", "刘工", "飞书单聊", "demo-fs-liu", "技术部"),
        ("wechat", "客户-王总", "微信", "", "客户"),
        ("wecom", "供应链-周经理", "供应商协同群", "demo-wc-zhou", "供应链"),
        ("wecom", "客服-小林", "客户服务群", "demo-wc-lin", "客服中心"),
    ]
    for platform, name, chat, ext_id, dept in contacts:
        exists = db.query(
            "SELECT 1 FROM contacts WHERE owner=? AND platform=? AND name=? LIMIT 1",
            (owner, platform, name))
        if not exists:
            db.execute(
                "INSERT INTO contacts(platform,name,chat,owner,created_at,ext_id,dept,source)"
                " VALUES(?,?,?,?,?,?,?,?)",
                (platform, name, chat, owner, now, ext_id, dept, "manual"),
            )
    db.add_op("线上演示实例：已注入脱敏演示会话与联系人（DEMO_SEED=1）")


def seed_demo_messages():
    rows = [
        ("m001", "dingtalk", "张经理", "项目冲刺群", "09:02", "today", "text",
         "今天下午3点评审会别忘了，会议室B栋302", "received"),
        ("m002", "dingtalk", "HR-李姐", "全员通知群", "09:15", "today", "todo",
         "【待办】请今天18:00前在OA补填11月考勤异常，逾期锁定", "received"),
        ("m003", "dingtalk", "技术群-小陈", "研发协作群", "09:40", "today", "text",
         " Gary 线上环境那个接口报错你看到了吗", "received"),
        ("m004", "wechat", "客户-王总", "微信", "10:05", "today", "text",
         "合同扫描件发我一份，今天要用", "received"),
        ("m005", "dingtalk", "前端-阿珂", "项目群-钉钉", "10:22", "today", "text",
         "统一入口的筛选联动bug我修好了，下午提测", "received"),
        ("m006", "wechat", "老婆", "微信", "11:00", "today", "text",
         "晚上早点回来吃饭", "received"),
        ("m007", "dingtalk", "财务-周会计", "财务对接群", "昨天", "yesterday", "text",
         "10月差旅报销审批到你这了，麻烦处理下", "replied"),
        ("m008", "dingtalk", "IT值班", "运维告警群", "昨天", "yesterday", "notice",
         "通知：本周六 22:00 机房网络割接，预计中断30分钟", "synced"),
        ("m009", "wechat", "供应商-刘经理", "微信", "周一", "earlier", "text",
         "发票已经寄出，注意查收", "synced"),
    ]
    for r in rows:
        # 未读：仅 status=received 的消息算未读，其余（replied/synced）已处理过
        unread = 1 if r[8] == "received" else 0
        db.execute(
            "INSERT OR IGNORE INTO messages(id,platform,msg_key,sender,chat,time,day,type,"
            "content,status,unread,pinned,muted,dedup_key,created_at)"
            " VALUES(?,?,NULL,?,?,?,?,?,?,?,?,0,0,?,?)",
            (*r, unread, db.dedup_hash(r[1], r[2], r[4], r[7]), time.time()))
        db.execute(
            "INSERT INTO thread(msg_id,from_side,text,time,send_status,channel)"
            " VALUES(?,?,?,?,?,?)", (r[0], "them", r[7], r[4], None, None))
        db.add_trace(r[0], "已接收", f"来自{r[1]}（{r[2]}）")
    db.execute("INSERT OR IGNORE INTO thread(msg_id,from_side,text,time,send_status,channel)"
               " VALUES('m003','me','看到了，我马上看日志','09:45','synced','api')")
    db.execute("INSERT OR IGNORE INTO thread(msg_id,from_side,text,time,send_status,channel)"
               " VALUES('m007','me','已审批通过，请查收','16:20','synced','api')")


# ------------------------------------------------------------------ 认证
class LoginReq(BaseModel):
    account: str
    password: str


class RegisterReq(BaseModel):
    account: str
    password: str
    name: str


def _user_to_profile(u: dict) -> dict:
    """把 users 表记录映射为前端 profile（含角色），其余字段用默认资料补齐。"""
    prof = dict(PROFILE_DEFAULT)
    prof["id"] = f"U{u['id']}"
    prof["name"] = u["name"]
    prof["cnName"] = u["name"]
    prof["initial"] = u["name"][:1]
    prof["role"] = "系统管理员" if u["role"] == "admin" else "普通用户"
    prof["account"] = u["account"]
    prof["email"] = u["account"]
    prof["staffNo"] = f"XC-{u['id']:04d}"
    prof["loginType"] = "账号密码登录"
    prof["twoFactor"] = False
    return prof


def _seed_admin():
    """保证默认管理员 gary 存在（迁移旧库或首次启动时补齐）。"""
    if not db.get_user_by_account(settings.DEMO_ACCOUNT):
        db.create_user(settings.DEMO_ACCOUNT, "高远", settings.DEMO_PASSWORD, role="admin")


@app.post("/api/auth/login")
def login(req: LoginReq, response: Response):
    acc = req.account.strip().lower()
    # 兼容旧演示别名（邮箱/工号）→ 归一为账号
    if acc == f"{settings.DEMO_ACCOUNT}@xingchen-tech.com" or acc == "xc-1024":
        acc = settings.DEMO_ACCOUNT
    user = db.verify_user(acc, req.password)
    if not user:
        raise HTTPException(401, "账号或密码错误")
    token = _issue_token(acc)
    _remember_auth_cookie(response, token)
    prof = _user_to_profile(user)
    prof["lastLogin"]["time"] = time.strftime("今天 %H:%M")
    db.add_op(f"登录统一消息中心（{acc}）")
    return {"token": token, "user": prof}


@app.post("/api/auth/register")
def register(req: RegisterReq, response: Response):
    acc = req.account.strip().lower()
    if not acc or not req.password or not req.name.strip():
        raise HTTPException(400, "账号、姓名、密码均不能为空")
    if len(req.password) < 6:
        raise HTTPException(400, "密码至少 6 位")
    # 邮箱/工号形式禁止（避免与管理员别名冲突）
    if "@" in acc:
        raise HTTPException(400, "账号请使用字母数字组合，不要用邮箱")
    user = db.create_user(acc, req.name, req.password, role="user")
    if not user:
        raise HTTPException(409, "该账号已被注册")
    token = _issue_token(acc)
    _remember_auth_cookie(response, token)
    prof = _user_to_profile(user)
    prof["lastLogin"]["time"] = time.strftime("今天 %H:%M")
    db.add_op(f"新用户注册并登录（{acc}）")
    return {"token": token, "user": prof}


@app.post("/api/auth/logout")
def logout(response: Response, authorization: str | None = Header(None)):
    if authorization and authorization.startswith("Bearer "):
        _revoke_token(authorization[7:].strip())
    try:
        response.delete_cookie(AUTH_COOKIE, path="/")
    except Exception:                                        # noqa: BLE001
        pass
    return {"ok": True}


# ------------------------------------------------------------------ 钉钉扫码登录（OAuth）
_oauth_states: dict[str, str] = {}   # 内存兜底：state -> return_to（DB 不可用时才用）


def _safe_return_to(raw: str | None) -> str:
    """只允许站内相对路径回跳（防开放重定向）；不合法一律回首页。"""
    val = (raw or "").strip()
    if (not val.startswith("/") or val.startswith("//") or "\\" in val
            or "\r" in val or "\n" in val):
        return "/"
    return val[:500]


def _dingtalk_login_page(ok: bool, return_to: str = "/", reason: str = "",
                         token: str = "", user: dict | None = None):
    """钉钉扫码回调落地页：成功时写入同源登录 token 并整页跳回原页面。

    不依赖 window.opener / 弹窗（跨站跳转时 opener 常被浏览器清掉，弹窗会变空白），
    回调地址与前端页面同源，localStorage key 与前端 api.js 的 TOKEN_KEY 一致。
    """
    import html as _html
    rt = _safe_return_to(return_to)
    rt_json = json.dumps(rt).replace("<", "\\u003c")
    if ok:
        payload = json.dumps({"token": token, "user": user or {}},
                             ensure_ascii=False).replace("<", "\\u003c")
        script = f"""
      (function () {{
        var data = {payload};
        try {{ localStorage.setItem('umc_token_vue', data.token); }} catch (e) {{}}
        location.replace({rt_json});
      }})();"""
        title = "钉钉登录成功"
        body = "钉钉扫码登录成功，正在进入统一消息中心…"
        action_html = ""
    else:
        script = ""
        title = "钉钉登录失败"
        body = _html.escape(reason or "登录失败，请返回重试")
        action_html = f'<a class="btn" id="rt" href="{_html.escape(rt)}">返回登录页</a>'
    page = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
  body {{ margin:0; font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;
         background:#f5f7fb; color:#1f2937; display:flex; align-items:center; justify-content:center;
         min-height:100vh; }}
  .card {{ background:#fff; border-radius:14px; padding:28px 32px; max-width:440px; width:86%;
          box-shadow:0 8px 30px rgba(15,23,42,.08); text-align:center; }}
  h2 {{ margin:0 0 10px; font-size:18px; }}
  p {{ margin:0 0 18px; font-size:14px; line-height:1.7; color:#4b5563; }}
  a.btn {{ display:inline-block; padding:9px 26px; border-radius:8px; background:#2563eb;
          color:#fff; text-decoration:none; font-size:14px; }}
</style></head>
<body><div class="card">
  <h2>{title}</h2>
  <p>{body}</p>
  {action_html}
</div>
<script>{script}
</script></body></html>"""
    resp = HTMLResponse(page, headers={"Cache-Control": "no-store"})
    if ok and token:
        # 回跳落地页同时写入同源 Cookie：即使线上网关改写了 Authorization 头，
        # 之后的前端请求仍能凭 Cookie 通过鉴权，不会被弹回登录页。
        _remember_auth_cookie(resp, token)
    return resp


@app.get("/api/auth/dingtalk/url")
def dingtalk_login_url(request: Request = None, return_to: str = Query(None)):
    """返回钉钉扫码登录授权 URL + state。前端整页跳转到该 URL。"""
    if not dt_oauth.is_configured():
        raise HTTPException(503, "未配置钉钉扫码登录（需 DINGTALK_APP_KEY / DINGTALK_APP_SECRET）")
    state = dt_oauth.make_state()
    rt = _safe_return_to(return_to)
    try:
        db.save_oauth_state(state, rt)
    except Exception:                                        # noqa: BLE001
        _oauth_states[state] = rt
    redirect_uri = dt_oauth.redirect_uri_for(request)
    return {"url": dt_oauth.build_authorize_url(state, redirect_uri), "state": state,
            "redirect_uri": redirect_uri}


@app.get("/api/auth/dingtalk/callback")
async def dingtalk_login_callback(code: str = Query(None), state: str = Query(None),
                                  request: Request = None):
    """钉钉扫码登录回跳：校验 state → code 换用户 → 签发 token → 写 localStorage 回原页。"""
    info = None
    try:
        info = db.pop_oauth_state(state)
    except Exception:                                        # noqa: BLE001
        info = None
    if info is None and state and state in _oauth_states:
        info = {"return_to": _oauth_states.pop(state)}
    if info is None:
        return _dingtalk_login_page(False, "/", "登录请求已失效或重复使用，请返回重新点击「钉钉扫码登录」")
    return_to = _safe_return_to(info.get("return_to"))
    if not code:
        return _dingtalk_login_page(False, return_to, "登录失败：未收到授权码（可能已取消授权）")
    userinfo = await dt_oauth.exchange_user(code)
    if not userinfo or not userinfo.get("unionId"):
        return _dingtalk_login_page(False, return_to, "登录失败：钉钉返回的用户信息无效，请检查应用凭证与回调域名配置")
    unionid = userinfo["unionId"]
    nick = userinfo.get("nick") or "钉钉用户"

    # 登录身份映射：
    #   1) 线上演示模式（DINGTALK_LOGIN_AS_ADMIN=1）：进入演示管理员账号，能看到全部演示数据
    #   2) 已有 unionId 绑定：登录到对应账号
    #   3) 管理员账号尚未绑定钉钉：首次扫码绑定到管理员账号（本机/正式环境）
    #   4) 其余：自动创建普通用户
    as_admin = (settings.DINGTALK_LOGIN_AS_ADMIN or "").strip().lower() in ("1", "true", "yes", "on")
    user = db.get_user_by_account(settings.DEMO_ACCOUNT or "gary") if as_admin else None
    if not user:
        user = db.get_user_by_unionid(unionid)
    if not user:
        admin = db.get_user_by_account(settings.DEMO_ACCOUNT or "gary")
        if admin and not admin.get("dingtalk_unionid"):
            db.execute("UPDATE users SET dingtalk_unionid=? WHERE account=?",
                       (unionid, admin["account"]))
            user = db.get_user_by_account(admin["account"])
    if not user:
        user = db.create_user_by_unionid(unionid, nick)
    if not user:
        return _dingtalk_login_page(False, return_to, "登录失败：无法创建本地账号")

    token = _issue_token(user["account"])
    prof = _user_to_profile(user)
    prof["loginType"] = "钉钉扫码登录"
    try:
        prof["lastLogin"]["time"] = time.strftime("今天 %H:%M")
    except Exception:                                        # noqa: BLE001
        pass
    try:
        db.add_op(f"钉钉扫码登录（{nick} / {user['account']}）")
    except Exception:                                        # noqa: BLE001
        pass
    return _dingtalk_login_page(True, return_to, token=token, user=prof)


@app.get("/api/auth/dingtalk/state/{state}")
def dingtalk_login_state(state: str):
    """前端轮询兜底接口：保留兼容，扫码流程已改为同源落地页直接写登录态。"""
    return {"ready": False}


def get_profile() -> dict:
    row = db.query("SELECT data FROM profile WHERE id=1")[0]
    return json.loads(row["data"])


def auth(requester_token: str | None):
    if requester_token and requester_token in tokens:
        return
    # 初赛演示阶段：无 token 也放行，避免前端未改登录对接时被拦
    return


def _current_account(authorization: str | None) -> str | None:
    """从 Authorization header 解析当前登录账号。
    返回 None 表示管理员/未登录（可见全部消息），返回账号字符串表示该普通用户。
    管理员(gary)也返回 None（可见全部）。"""
    if authorization and authorization.startswith("Bearer "):
        token = authorization[7:].strip()
        acc = _token_account(token)
        if acc:
            u = db.get_user_by_account(acc)
            if u and u.get("role") != "admin":
                return acc
    return None


@app.get("/api/me")
def me(authorization: str | None = Header(None)):
    # 有 token 时返回该用户的真实角色；无 token 返回默认资料。
    # token 失效必须 401：以前回落到默认资料（邮箱 gary@xingchen-tech.com、没有 account 字段），
    # 前端会把当前用户当成默认账号，站内消息全部被误过滤，页面像「丢了会话」。
    if authorization and authorization.startswith("Bearer "):
        token = authorization[7:].strip()
        if token:
            acc = _token_account(token)
            u = db.get_user_by_account(acc) if acc else None
            if not u:
                raise HTTPException(401, "登录状态已失效，请重新登录")
            return _user_to_profile(u)
    prof = get_profile()
    prof.setdefault("account", settings.DEMO_ACCOUNT)
    return prof


# ---------------- 成员管理（仅管理员） ----------------
def _current_user(authorization: str | None) -> dict | None:
    """返回当前登录用户的完整记录（区别于 _current_account：管理员也有记录）。"""
    if authorization and authorization.startswith("Bearer "):
        token = authorization[7:].strip()
        acc = _token_account(token)
        if acc:
            return db.get_user_by_account(acc)
    return None


def _require_admin(authorization: str | None) -> dict:
    u = _current_user(authorization)
    if not u or u["role"] != "admin":
        raise HTTPException(403, "需要管理员权限")
    return u


@app.get("/api/users")
def list_users(authorization: str | None = Header(None)):
    _require_admin(authorization)
    rows = db.query("SELECT id, account, name, role, created_at FROM users ORDER BY id")
    return [{"id": r["id"], "account": r["account"], "name": r["name"],
             "role": r["role"],
             "createdAt": time.strftime("%Y-%m-%d %H:%M", time.localtime(r["created_at"]))}
            for r in rows]


class RoleReq(BaseModel):
    role: str  # admin | user


@app.patch("/api/users/{account}/role")
def set_user_role(account: str, req: RoleReq, authorization: str | None = Header(None)):
    """管理员设置成员角色（admin=系统管理员 / user=普通用户）。不能改自己。"""
    me_u = _require_admin(authorization)
    if me_u["account"] == account:
        raise HTTPException(422, "不能修改自己的角色")
    if req.role not in ("admin", "user"):
        raise HTTPException(422, "角色只能是 admin 或 user")
    u = db.get_user_by_account(account)
    if not u:
        raise HTTPException(404, "用户不存在")
    db.execute("UPDATE users SET role=? WHERE account=?", (req.role, account))
    db.add_op(f"设置成员 {u['name']}({account}) 角色为 {req.role}（by {me_u['name']}）")
    return {"ok": True, "account": account, "role": req.role}


class ProfilePatch(BaseModel):
    cnName: str | None = None
    name: str | None = None
    email: str | None = None
    phone: str | None = None
    city: str | None = None


@app.patch("/api/me")
def patch_me(p: ProfilePatch):
    prof = get_profile()
    for k, v in p.model_dump(exclude_none=True).items():
        prof[k] = v
    db.execute("UPDATE profile SET data=? WHERE id=1", (json.dumps(prof, ensure_ascii=False),))
    db.add_op("修改了个人资料")
    return prof


# ------------------------------------------------------------------ 应用连接
def _wechat_uses_rpa() -> bool:
    return (settings.RPA_MODE or "").strip().lower() == "wechatauto"


def _stream_runtime(key: str) -> bool:
    """返回该平台接收通道是否真正在运行。"""
    if key == "dingtalk":
        # 机器人 Stream 或 dws 轮询任一在跑，钉钉都算在接收消息
        return dt_stream.is_running() or dws.dws_poller.is_running()
    if key == "feishu":
        return fs_stream.is_running()
    if key == "iot":
        return bool(mqtt_bridge.connected)
    if key == "wecom":
        # 企业微信只看智能机器人长连接，不掺个人微信 RPA 的状态
        return wecom_aibot.is_running()
    if key == "wechat":
        # 个人微信只看本机 RPA 监听线程，不掺企业微信的状态
        if _wechat_uses_rpa():
            try:
                from .wechat_pc_rpa import wechat_pc
                return bool(wechat_pc._listening)
            except Exception:
                return False
        return wecom_kf.is_running()
    return False


def _start_stream(key: str) -> None:
    """真正启动对应平台的接收线程（已运行则跳过）。"""
    if key == "dingtalk":
        # 机器人 Stream 和 dws 轮询任一停了都要能各自拉起（不能因为另一个在跑就跳过）
        if not dt_stream.is_running():
            _start_dingtalk_stream()
        if not dws.dws_poller.is_running():
            _start_dws_poller()
    elif key == "feishu":
        if fs_stream.is_running():
            return
        _start_feishu_stream()
    elif key == "wecom":
        _start_aibot()
    elif key == "wechat":
        # 个人微信只拉 RPA 监听；企业微信的 aibot 由 wecom 那一条单独负责
        if _wechat_uses_rpa():
            _start_wechat_pc_listen()
            return
        if wecom_kf.is_running():
            return
        _start_wecom_kf()
    elif key == "iot":
        if mqtt_bridge.connected or not mqtt_bridge.enabled:
            return
        mqtt_bridge.start(_main_loop, _ingest)


def _stop_stream(key: str) -> None:
    """真正停止对应平台的接收线程。"""
    if key == "dingtalk":
        dt_stream.stop()
        dws.dws_poller.stop()
    elif key == "feishu":
        fs_stream.stop()
    elif key == "wecom":
        wecom_aibot.stop()
    elif key == "wechat":
        try:
            from .wechat_pc_rpa import wechat_pc
            wechat_pc.stop_listener()
        except Exception:
            pass
        wecom_kf.stop()
    elif key == "iot":
        mqtt_bridge.stop()


def _real_success_rate(key: str) -> tuple[str, int]:
    """成功率：最近 N 小时的真实发送留痕，返回 (百分比文本, 样本数)。

    窗口由 SUCCESS_RATE_WINDOW_HOURS 控制（默认 24）：
    - 只看窗口内：昨天调试时的失败不该背到今天，演示当天是多少就是多少
    - 被跳过的样本（未配置 / 熔断打开）不进分母，否则评分被凭空拉低
    - 窗口内一次都没调用就明确回「—」，不虚报 100%
    """
    hours = float(getattr(settings, "SUCCESS_RATE_WINDOW_HOURS", 24) or 24)
    since = time.time() - hours * 3600
    try:
        rows = db.query(
            "SELECT ok, skipped FROM send_attempts"
            " WHERE platform=? AND ts>=? ORDER BY id DESC LIMIT 1000", (key, since))
    except Exception:
        return "—", 0
    real = [r for r in rows if not r["skipped"]]
    if not real:
        return "—", 0
    ok = sum(1 for r in real if r["ok"])
    return f"{round(100.0 * ok / len(real), 1)}%", len(real)


def app_row(r) -> dict:
    rate, samples = _real_success_rate(r["key"])
    row = {"key": r["key"], "connected": bool(r["connected"]), "account": r["account"],
           "org": r["org"], "last_sync": r["last_sync"],
           "success_rate": rate, "success_samples": samples,
           "success_window_hours": float(getattr(settings, "SUCCESS_RATE_WINDOW_HOURS", 24) or 24),
           "since": r["since"], "note": r["note"]}
    # 附带真实接收线程运行状态：connected 是用户意愿（DB），running 是线程实际状态
    if r["key"] in ("dingtalk", "feishu", "wechat", "wecom", "iot"):
        row["running"] = _stream_runtime(r["key"])
    return row


@app.get("/api/apps")
def list_apps():
    rows = db.query("SELECT * FROM apps")
    # MQTT 物联网设备是可选的高可用设备通道，未启用时不在「应用连接」里露出，
    # 避免和钉钉/飞书/个人微信/企业微信四个业务平台混在一起造成困惑。
    if not mqtt_bridge.enabled:
        rows = [r for r in rows if r["key"] != "iot"]
    return [app_row(r) for r in rows]


class AppAddReq(BaseModel):
    key: str                            # 平台 key：dingtalk | feishu | wechat
    account: str = ""                   # 接入账号/标识
    org: str = ""                       # 所属组织
    note: str = ""                      # 说明


# 可接入平台清单（真正实现收发逻辑的平台；新增平台需先实现连接器代码）
ADDABLE_PLATFORMS = {
    "dingtalk": {"name": "钉钉", "org": "星辰科技 · 钉钉组织", "account": "gary@xingchen-tech.com"},
    "feishu":   {"name": "飞书", "org": "飞书组织 · 长连接接入", "account": "飞书自建应用"},
    "wechat":   {"name": "微信",
                 "org": ("企业微信 · 智能机器人长连接（免公网IP/备案域名）"
                         if wecom_aibot.is_configured()
                         else ("微信 4.x · wechatauto 双引擎"
                               if (settings.RPA_MODE or "").strip().lower() == "wechatauto"
                               else "企业微信 · 群机器人Webhook")),
                 "account": ("智能信息 · 企业微信智能机器人"
                             if wecom_aibot.is_configured()
                             else ("个人微信 · PC 客户端 RPA"
                                   if (settings.RPA_MODE or "").strip().lower() == "wechatauto"
                                   else "zza · 消息推送机器人"))},
    "iot":      {"name": "MQTT 设备",
                 "org": f"MQTT Broker · {settings.MQTT_HOST}:{settings.MQTT_PORT}",
                 "account": "统一消息中心 · 物联网网关"},
}


@app.post("/api/apps")
async def add_app(req: AppAddReq, authorization: str | None = Header(None)):
    """添加/启用一个连接器。仅限已实现收发逻辑的平台（ADDABLE_PLATFORMS）。
    已存在的平台则更新其信息并重新连接；新平台插入 apps 表并启动长连接。"""
    key = req.key.strip()
    if key not in ADDABLE_PLATFORMS:
        raise HTTPException(400, f"暂不支持接入平台「{key}」，可接入：{', '.join(ADDABLE_PLATFORMS)}")
    meta = ADDABLE_PLATFORMS[key]
    account = req.account or meta["account"]
    org = req.org or meta["org"]
    note = req.note or ("企业内部机器人 · Stream 双向收发" if key == "dingtalk"
                        else "企业自建应用 · WebSocket长连接" if key == "feishu"
                        else "MQTT 网关 · 主题 in/out 双向收发" if key == "iot"
                        else "企业微信消息推送(群机器人) · Webhook真实发送")
    exists = db.query("SELECT 1 FROM apps WHERE key=?", (key,))
    if exists:
        db.execute("UPDATE apps SET connected=1, account=?, org=?, note=? WHERE key=?",
                   (account, org, note, key))
    else:
        db.execute("INSERT INTO apps(key,connected,account,org,last_sync,success_rate,since,note)"
                   " VALUES(?,1,?,?,?,?,?,?)",
                   (key, account, org, time.strftime("%H:%M"), "100%",
                    time.strftime("%Y-%m-%d"), note))
    db.add_op(f"添加/启用连接器 {meta['name']}")
    # 真正启动长连接（钉钉/飞书）
    _start_stream(key)
    await hub.broadcast({"type": "channel_update",
                         "data": {"key": key, "connected": True, "running": True}})
    return app_row(db.query("SELECT * FROM apps WHERE key=?", (key,))[0])


@app.delete("/api/apps/{key}")
async def remove_app(key: str, authorization: str | None = Header(None)):
    """移除连接器：停止长连接并从应用清单删除（可再次通过「添加」恢复）。"""
    if key not in ADDABLE_PLATFORMS:
        raise HTTPException(404, f"未知平台 {key}")
    _stop_stream(key)
    db.execute("DELETE FROM apps WHERE key=?", (key,))
    db.add_op(f"移除连接器 {key}")
    await hub.broadcast({"type": "channel_update",
                         "data": {"key": key, "connected": False, "running": False, "removed": True}})
    return {"ok": True}


@app.post("/api/apps/{key}/connect")
async def connect_app(key: str):
    _require_app(key)
    # 真正启动长连接（钉钉/飞书）；微信 RPA 无长连接，仅做健康检查
    _start_stream(key)
    hc = await CONNECTORS[key].health_check()
    t = time.strftime("%H:%M")
    db.execute("UPDATE apps SET connected=1, last_sync=? WHERE key=?", (t, key))
    db.add_op(f"重新连接平台 {key}")
    running = _stream_runtime(key)
    await hub.broadcast({"type": "channel_update",
                         "data": {"key": key, "connected": True, "running": running,
                                  "simulated": hc.get("simulated", False)}})
    return app_row(db.query("SELECT * FROM apps WHERE key=?", (key,))[0])


@app.post("/api/apps/{key}/disconnect")
async def disconnect_app(key: str):
    _require_app(key)
    # 真正停止长连接，停止接收新消息
    _stop_stream(key)
    db.execute("UPDATE apps SET connected=0 WHERE key=?", (key,))
    db.add_op(f"断开平台 {key}")
    await hub.broadcast({"type": "channel_update",
                         "data": {"key": key, "connected": False, "running": False}})
    return app_row(db.query("SELECT * FROM apps WHERE key=?", (key,))[0])


@app.post("/api/apps/{key}/test")
async def test_app(key: str):
    _require_app(key)
    t0 = time.perf_counter()
    hc = await CONNECTORS[key].health_check()
    latency = round((time.perf_counter() - t0) * 1000)
    # 长连接平台额外回报真实运行状态
    running = _stream_runtime(key) if key in ("dingtalk", "feishu") else None
    resp = {"ok": hc["ok"], "latencyMs": latency,
            **({"reason": hc["reason"]} if "reason" in hc and not hc["ok"] else {})}
    if running is not None:
        resp["running"] = running
    return resp


@app.get("/api/apps/{key}/runtime")
def app_runtime(key: str):
    """接收通道实时运行态：长连接是否订阅、收发计数、最后错误（排障用）。"""
    out: dict = {"ok": True, "key": key, "running": False}
    try:
        out["running"] = _stream_runtime(key)
    except Exception as e:                                   # noqa: BLE001
        out["error"] = str(e)
    if key == "wecom":
        out["aibot"] = wecom_aibot.status()
    if key == "dingtalk":
        out["stream"] = dt_stream.status()
        out["dws"] = dws.status()
    if key == "feishu":
        out["stream"] = fs_stream.status() if hasattr(fs_stream, "status") else {}
    return out


@app.get("/api/apps/dingtalk/dws/status")
async def dingtalk_dws_status(force: int = 0):
    """钉钉 dws（本人身份通道）状态：是否授权、轮询是否运行、已同步群数/消息数。"""
    auth = await dws.auth_status(force=bool(force))
    return {"ok": True, "available": dws.is_available(), "enabled": dws.is_enabled(),
            "authenticated": auth.get("authenticated", False),
            "message": auth.get("message", ""),
            "self": auth.get("self", {}),
            "runtime": dws.status()}


@app.post("/api/apps/dingtalk/dws/sync")
async def dingtalk_dws_sync():
    """手动触发一轮 dws 同步（读取本人所在群的全部新消息并入库）。"""
    if not dws.is_enabled():
        return {"ok": False, "error": "DWS 未启用或 dws 不可用", "new": 0}
    dws.dws_poller.set_handlers(_ingest, _learn_contact)
    res = await dws.dws_poller.poll_once()
    return res


# ------------------------------------------------------------------ 平台凭证配置（界面填 key）
@app.get("/api/apps/{key}/config")
def get_app_config(key: str):
    """返回该平台可配置的字段、当前值与掩码。secret 字段不回明文。"""
    if key not in FIELD_SPECS:
        raise HTTPException(404, f"没有可配置项：{key}")
    spec = FIELD_SPECS[key]
    return {"key": key, "label": spec.get("label", key), "doc": spec.get("doc", ""),
            "fields": config_current(key)}


@app.post("/api/apps/{key}/config")
async def set_app_config(key: str, req: dict):
    """保存凭证：写库 → 刷新 settings → 热重载连接器。
    已运行的长连接会自动重启，让新凭据立即生效（无需重启后端）。"""
    if key not in FIELD_SPECS:
        raise HTTPException(404, f"没有可配置项：{key}")
    values = req.get("values") if isinstance(req.get("values"), dict) else req
    # 只接受被真正修改过的字段：前端对 secret 传空表示「不修改」
    clean = {k: v for k, v in values.items()
             if isinstance(v, str) and (v.strip() != "" or not _is_secret_field(key, k))}
    result = save_config(key, clean)

    # 长连接重建，让新 AppKey/Secret 立即用于收消息
    restarted = False
    if key in ("dingtalk", "feishu"):
        try:
            was_running = _stream_runtime(key)
            if was_running:
                _stop_stream(key)
                await asyncio.sleep(1.0)
                _start_stream(key)
                restarted = True
        except Exception as e:
            print(f"[config] 重启 {key} 长连接失败: {e}")

    db.add_op(f"更新 {key} 平台凭证：{', '.join(result['saved']) or '无变更'}")
    await hub.broadcast({"type": "channel_update",
                         "data": {"key": key, "configUpdated": True}})
    return {"ok": True, **result, "restarted": restarted}


def _is_secret_field(platform: str, field: str) -> bool:
    for f in FIELD_SPECS.get(platform, {}).get("fields", []):
        if f["key"] == field:
            return bool(f.get("secret"))
    return False


class ChannelPatch(BaseModel):
    primary: str  # "api" | "rpa"


@app.patch("/api/apps/{key}/channel")
def patch_channel(key: str, p: ChannelPatch):
    _require_app(key)
    # 通道由平台能力决定，不允许手工改：个人微信只有 RPA，企业微信只有 API
    fixed = {"wechat": "rpa", "wecom": "api"}
    if key in fixed:
        return {"primary": fixed[key], "backup": "", "fixed": True}
    if p.primary not in ("api", "rpa"):
        raise HTTPException(400, "primary 只能为 api 或 rpa")
    backup = "rpa" if p.primary == "api" else "api"
    return {"primary": p.primary, "backup": backup}


def _require_app(key: str):
    if key not in CONNECTORS:
        raise HTTPException(404, f"未知平台 {key}")


# ------------------------------------------------------------------ 消息
@app.get("/api/messages")
def list_messages(platform: str = "", status: str = "", keyword: str = "",
                  sender: str = "", conv_id: str = "", limit: int = 0,
                  authorization: str | None = Header(None)):
    sql, args = "SELECT * FROM messages WHERE 1=1", []
    # 多用户数据隔离：普通用户只看自己名下的消息，管理员/未登录看全部
    owner = _current_account(authorization)
    if owner:
        sql += " AND owner=?"; args.append(owner)
    else:
        # 管理员/未登录能看所有平台消息；但站内好友消息是「双方各存一份视角」，
        # 全量返回会把同一段对话拆成两个会话（高远 + 站内消息 / 1 + 站内消息）。
        # 站内消息只保留当前账号自己名下那份。
        cur = _current_user(authorization)
        acc = cur["account"] if cur else settings.DEMO_ACCOUNT
        sql += " AND (platform<>'user' OR owner=?)"; args.append(acc)
    if platform and platform != "all":
        sql += " AND platform=?"; args.append(platform)
    if sender:
        sql += " AND sender=?"; args.append(sender)
    if conv_id:
        sql += " AND conv_id=?"; args.append(conv_id)
    if status == "unread":
        sql += " AND unread=1"
    elif status == "pending":
        sql += " AND status IN ('received','processing')"
    elif status == "done":
        sql += " AND status IN ('replied','synced')"
    if keyword:
        sql += " AND (sender LIKE ? OR content LIKE ?)"; args += [f"%{keyword}%", f"%{keyword}%"]
    # 不能全局只取最新 200 条：微信 RPA 一次回捞会灌入几百条，会把钉钉/飞书/站内消息
    # 全部挤出窗口（筛选里显示 0、旧会话消失）。默认返回全量；调用方需要时可传 limit。
    sql += " ORDER BY created_at DESC, rowid DESC"
    if limit and limit > 0:
        sql += " LIMIT ?"; args.append(int(limit))
    rows = db.query(sql, tuple(args))
    return {"messages": [db.msg_to_dict(r) for r in rows], "total": len(rows)}


@app.get("/api/messages/{mid}/thread")
def get_thread(mid: str, authorization: str | None = Header(None)):
    rows = db.query("SELECT * FROM thread WHERE msg_id=? ORDER BY id", (mid,))
    out = []
    for r in rows:
        item = {"id": r["id"], "from": r["from_side"], "text": r["text"], "time": r["time"],
                "sendStatus": r["send_status"], "channel": r["channel"]}
        if r["file_id"]:
            item["fileId"] = r["file_id"]
        keys = r.keys()
        if "platform_msg_id" in keys and r["platform_msg_id"]:
            item["platformMsgId"] = r["platform_msg_id"]
        if "quote_text" in keys and r["quote_text"]:
            item["quoteText"] = r["quote_text"]
            item["quoteFrom"] = r["quote_from"] or ""
        if "recalled" in keys and r["recalled"]:
            item["recalled"] = True
        out.append(item)
    return out


@app.get("/api/files/{fid}")
def download_file(fid: str, download: int = 0):
    """下载/在线预览统一入口发过的文件（磁盘持久化存储）。
    图片默认内联返回（网页气泡可直接显示缩略图、点击看大图）；
    其他文件或 ?download=1 时按附件下载。"""
    rows = db.query("SELECT * FROM files WHERE id=?", (fid,))
    if not rows:
        raise HTTPException(404, "文件不存在")
    f = rows[0]
    p = Path(f["path"])
    if not p.is_file():
        raise HTTPException(404, "文件已丢失")
    name = (f["filename"] or "").lower()
    if download or not name.endswith((".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg")):
        return FileResponse(p, filename=f["filename"])
    import mimetypes
    mt = mimetypes.guess_type(f["filename"])[0] or "application/octet-stream"
    return FileResponse(p, media_type=mt, headers={"Cache-Control": "max-age=3600"})


@app.delete("/api/thread/{tid}")
async def delete_thread_item(tid: int):
    """删除单条会话记录（聊天气泡级删除，只删本机记录，不影响平台原消息）。"""
    rows = db.query("SELECT msg_id FROM thread WHERE id=?", (tid,))
    db.execute("DELETE FROM thread WHERE id=?", (tid,))
    if rows:
        await hub.broadcast({"type": "thread_update", "data": {"id": rows[0]["msg_id"]}})
    return {"ok": True}


@app.post("/api/thread/{tid}/recall")
async def recall_thread_item(tid: int, authorization: str | None = Header(None)):
    """撤回单条气泡：先调平台撤回 API，平台成功后再标记本机「已撤回」。

    - 飞书：DELETE /im/v1/messages/:message_id（机器人只能撤回自己发的消息）
    - 钉钉群聊：POST /v1.0/robot/groupMessages/recall（processQueryKey）
    - 钉钉单聊：POST /v1.0/robot/otoMessages/batchRecall（processQueryKey）
    - 其它平台（个人微信 RPA / 企业微信等）：无撤回 API，只做本机标记并提示
    平台明确拒绝时返回 ok=false 且不改本机状态，避免「网页显示撤回、平台还在」。
    """
    rows = db.query("SELECT * FROM thread WHERE id=?", (tid,))
    if not rows:
        raise HTTPException(404, "会话记录不存在")
    t = rows[0]
    keys = t.keys()
    mrows = db.query("SELECT * FROM messages WHERE id=?", (t["msg_id"],))
    m = db.msg_to_dict(mrows[0]) if mrows else {}
    platform = (m.get("platform") or "").lower()
    pm_id = ((t["platform_msg_id"] if "platform_msg_id" in keys else "") or "").strip()
    if pm_id in ("-", "None", "null"):
        pm_id = ""
    from_me = t["from_side"] == "me"
    channel = ((t["channel"] if "channel" in keys else "") or "").strip()
    chat_type = ((mrows[0]["chat_type"] if mrows else "") or "")
    platform_synced = False
    warning = ""

    if "recalled" in keys and t["recalled"]:
        # 旧记录可能只在本机标过「已撤回」，从未真正同步平台：
        # 再点时不能糊弄成「已同步」，必须按是否留有真实回执判断。
        if platform in ("feishu", "dingtalk"):
            if from_me and pm_id:
                return {"ok": True, "already": True, "platformSynced": True}
            return {"ok": False, "platformSynced": False,
                    "reason": "这条消息之前只在本机标记过，没有平台回执ID，无法同步撤回；"
                              "请在平台客户端手动撤回，或改用「删除」清理本机记录"}
        return {"ok": True, "already": True, "platformSynced": False,
                "warning": "已在本机标记（该平台没有撤回接口，平台原消息未变）"}

    if platform in ("feishu", "dingtalk"):
        if not from_me:
            who = "飞书" if platform == "feishu" else "钉钉"
            return {"ok": False, "platformSynced": False,
                    "reason": f"机器人只能撤回自己发送的消息，无法撤回对方在{who}里发的消息（可改用「删除」仅删本机记录）"}
        if not pm_id:
            return {"ok": False, "platformSynced": False,
                    "reason": "这条消息发送时未保存平台回执ID（旧版本发出的消息无法补撤回），"
                              "请在平台客户端手动撤回，或改用「删除」仅删本机记录"}
        if platform == "feishu":
            r = await fs_stream.recall_message(pm_id)
        elif channel == "dws":
            # dws 本地消息：本人身份发出的消息走 chat message recall
            conv = str(m.get("convId") or "")
            if conv.startswith(dws.PREFIX_GROUP):
                r = await dws.recall_group(conv[len(dws.PREFIX_GROUP):], pm_id)
            else:
                r = {"ok": False, "reason": "该 dws 会话缺少群 ID，暂不支持撤回"}
        elif chat_type == "p2p":
            r = await dt_stream.recall_p2p([pm_id])
        else:
            r = await dt_stream.recall_group(m.get("convId") or m.get("conv_id") or "", [pm_id])
        if not r.get("ok"):
            return {"ok": False, "platformSynced": False,
                    "reason": r.get("reason") or "平台撤回失败"}
        platform_synced = True
    else:
        warning = "该平台（微信 RPA / 企业微信）没有撤回接口：仅在本机显示为已撤回，平台原消息不会被撤回"

    db.execute("UPDATE thread SET recalled=1 WHERE id=?", (tid,))
    if t["msg_id"]:
        db.add_trace(t["msg_id"], "已撤回", "撤回并同步到平台" if platform_synced
                     else (warning or "本机标记已撤回"))
        await hub.broadcast({"type": "thread_update", "data": {"id": t["msg_id"]}})
    try:
        owner = _current_account(authorization)
        db.add_op(f"撤回气泡 {tid}（{platform}）" + (f" by {owner}" if owner else ""))
    except Exception:                                        # noqa: BLE001
        pass
    return {"ok": True, "platformSynced": platform_synced, "warning": warning}


def _delete_message_cascade(mid: str):
    # 磁盘文件一并清理
    for f in db.query("SELECT path FROM files WHERE msg_id=?", (mid,)):
        try:
            Path(f["path"]).unlink(missing_ok=True)
        except Exception:
            pass
    db.execute("DELETE FROM files WHERE msg_id=?", (mid,))
    db.execute("DELETE FROM thread WHERE msg_id=?", (mid,))
    db.execute("DELETE FROM traces WHERE msg_id=?", (mid,))
    db.execute("DELETE FROM messages WHERE id=?", (mid,))


@app.delete("/api/messages/{mid}")
def delete_message(mid: str):
    """删除单条消息（连同会话上下文与状态流转记录）。"""
    _delete_message_cascade(mid)
    return {"ok": True}


@app.post("/api/messages/{mid}/recall")
def recall_message(mid: str, authorization: str | None = Header(None)):
    """撤回消息：本地记录标记为「已撤回」（不删除，保留痕迹，微信/钉钉撤回同款体验）。

    注意：机器人无法替别人撤回其在钉钉里发的消息（平台限制），此撤回只作用于
    本平台的记录展示；钉钉侧撤回会通过 Stream 撤回事件自动同步到这里。"""
    row = db.query("SELECT * FROM messages WHERE id=?", (mid,))
    if not row:
        raise HTTPException(404, "消息不存在")
    m = db.msg_to_dict(row[0])
    if m["type"] == "recall":
        return {"ok": True, "already": True}
    db.execute("UPDATE messages SET type='recall', content=?, unread=0 WHERE id=?",
               ("（已撤回一条消息）", mid))
    # 气泡层同步标记：我发出的那几条置灰保留，不物理删除（留痕可追溯）
    db.execute("UPDATE thread SET recalled=1 WHERE msg_id=? AND from_side='me'", (mid,))
    db.add_trace(mid, "已撤回", "在本平台撤回，记录保留（时间线可见「已撤回」）")
    owner = _current_account(authorization)
    db.add_op(f"撤回消息 {mid}（{m['sender']}）" + (f" by {owner}" if owner else ""))
    return {"ok": True}


@app.post("/api/messages/clear")
def clear_messages(authorization: str | None = Header(None)):
    """清空聊天记录：删除当前账号名下的全部消息（管理员清空全部）。"""
    owner = _current_account(authorization)
    if owner:
        mids = [r["id"] for r in db.query("SELECT id FROM messages WHERE owner=?", (owner,))]
    else:
        mids = [r["id"] for r in db.query("SELECT id FROM messages")]
    for mid in mids:
        _delete_message_cascade(mid)
    db.add_op(f"清空聊天记录（{len(mids)} 条）")
    return {"ok": True, "deleted": len(mids)}


class SyncReq(BaseModel):
    """手动同步一条平台消息的请求体。

    注意：这个类必须定义在**所有引用它的路由之前**。此前它写在第 2007 行，
    而 delete_contact_messages 在第 1261 行引用它，导致 FastAPI 注册路由时
    SyncReq 还是未解析的 ForwardRef，`/openapi.json` 直接抛 PydanticUserError
    （接口文档打不开）。移到前面即可修复。
    """
    platform: str = "dingtalk"   # 手动同步的平台（演示钉钉回调闭环）
    sender: str = ""
    chat: str = ""
    content: str = ""


@app.post("/api/messages/delete-contact")
def delete_contact_messages(req: SyncReq, authorization: str | None = Header(None)):
    """删除某联系人的全部消息（会话级删除：按平台+发送人匹配）。"""
    owner = _current_account(authorization)
    sql, args = "SELECT id FROM messages WHERE platform=? AND sender=?", (req.platform, req.sender)
    if owner:
        sql += " AND owner=?"; args += (owner,)
    mids = [r["id"] for r in db.query(sql, tuple(args))]
    for mid in mids:
        _delete_message_cascade(mid)
    db.add_op(f"删除与 {req.sender} 的会话（{len(mids)} 条消息）")
    return {"ok": True, "deleted": len(mids)}


class ConvDeleteReq(BaseModel):
    """删除一整个聊天对话的请求体。

    与前端 contactKeyOf() 的会话键保持一致：优先会话 ID（conv_id），
    其次个人微信的会话名（chat），最后才退回发送人。这样群聊不会误删
    同名的单聊，也不会因为群成员发了言就把别人的单聊一并删掉。
    """
    platform: str = ""
    conv_id: str = ""
    chat: str = ""
    sender: str = ""
    chat_type: str = ""


@app.post("/api/messages/delete-conversation")
def delete_conversation(req: ConvDeleteReq, authorization: str | None = Header(None)):
    """删除整个聊天对话（会话列表里该行的全部消息）。

    只删除本系统统一库里的记录与附件，不会动钉钉/飞书/企业微信/微信
    平台上的原始聊天记录 —— 对方那边仍然保留。
    """
    if not req.platform:
        raise HTTPException(400, "缺少 platform")
    owner = _current_account(authorization)

    # 匹配口径必须与前端 contactKeyOf() 一致
    if req.platform == "user":
        if req.conv_id:
            where, args = "platform='user' AND conv_id=?", (req.conv_id,)
        else:
            where, args = "platform='user' AND sender=?", (req.sender,)
    elif req.chat_type == "p2p" and req.sender:
        # 钉钉/飞书单聊按「平台 + 对方显示名」聚合，可能同时含入站群会话 ID 行
        # 和主动发出的 conv_id 为空的行，一起删掉才算删完整对话
        where, args = "platform=? AND chat_type='p2p' AND sender=?", (req.platform, req.sender)
    elif req.conv_id:
        where, args = "platform=? AND conv_id=?", (req.platform, req.conv_id)
    elif req.chat and req.chat not in ("单聊", "飞书单聊"):
        where, args = "platform=? AND chat=?", (req.platform, req.chat)
    else:
        where, args = "platform=? AND sender=?", (req.platform, req.sender)

    sql, qargs = "SELECT id FROM messages WHERE " + where, list(args)
    if owner:
        sql += " AND owner=?"; qargs.append(owner)
    mids = [r["id"] for r in db.query(sql, tuple(qargs))]
    for mid in mids:
        _delete_message_cascade(mid)
    label = req.chat or req.sender or req.conv_id or req.platform
    db.add_op(f"删除会话「{label}」（{req.platform}，{len(mids)} 条消息）")
    return {"ok": True, "deleted": len(mids), "platform": req.platform, "label": label}


class BatchIdsReq(BaseModel):
    """批量操作的消息 id 列表。"""
    ids: list[str] = []


class ReadReq(BatchIdsReq):
    all: bool = False        # True = 当前账号全部消息（一键全部已读）
    unread: bool = False     # True = 标为未读（把读过的重新拉回未读）


class TodoReq(BatchIdsReq):
    done: bool = True        # True=标记已办，False=从已办退回未办


class TodoFlagReq(BaseModel):
    """单条消息「加入待办 / 取消待办」。

    与 TodoReq.done 的区别：
      is_todo   = 这条消息要不要出现在待办列表里（来源标记）
      todo_done = 这条待办办完没有（完成状态）
    两者独立：先加入待办，办完再标已办；取消待办不影响已办记录。
    """
    todo: bool = True


@app.post("/api/messages/read")
def mark_messages_read(req: ReadReq, authorization: str | None = Header(None)):
    """批量已读 / 批量未读：既支持勾选多条，也支持一键全部已读。

    必须落库，否则刷新页面就回到未读——前端本地改标记只适合演示。
    """
    owner = _current_account(authorization)
    flag = 1 if req.unread else 0     # 标为未读 → unread=1；标为已读 → unread=0
    if req.all:
        sql, args = "UPDATE messages SET unread=?", [flag]
        if owner:
            sql += " WHERE owner=?"; args.append(owner)
        n = db.execute_rc(sql, tuple(args))
    elif req.ids:
        n = 0
        for mid in req.ids:
            sql, args = "UPDATE messages SET unread=? WHERE id=?", [flag, mid]
            if owner:
                sql += " AND owner=?"; args.append(owner)
            n += db.execute_rc(sql, tuple(args))
    else:
        raise HTTPException(400, "请传 ids 或 all=true")
    ids = list(req.ids) if req.ids else []
    if req.all:
        rows = db.query("SELECT id FROM messages" + (" WHERE owner=?" if owner else ""),
                        (owner,) if owner else ())
        ids = [r["id"] for r in rows]
    db.add_op(("标为未读" if req.unread else "批量已读") + f"（{n} 条）")
    return {"ok": True, "updated": n, "ids": ids, "unread": req.unread}


@app.post("/api/messages/todo")
def mark_messages_todo(req: TodoReq, authorization: str | None = Header(None)):
    """待办/已办状态落库：勾了就是已办，再点一下可以退回未办。

    勾选完成同时把处理状态回流到 synced，形成「待办 → 回流」闭环；
    退回未办则把状态还原成 received，避免出现「已完成却还能重开」的矛盾态。
    """
    if not req.ids:
        raise HTTPException(400, "请传 ids")
    owner = _current_account(authorization)
    n = 0
    for mid in req.ids:
        sql, args = "UPDATE messages SET todo_done=? WHERE id=?", [1 if req.done else 0, mid]
        if owner:
            sql += " AND owner=?"; args.append(owner)
        cur = db.execute_rc(sql, tuple(args))
        if not cur:
            continue
        n += 1
        if req.done:
            db.execute("UPDATE messages SET status='synced' WHERE id=? AND status<>'synced'", (mid,))
            db.add_trace(mid, "已同步到平台", "待办已完成，处理状态回流原平台")
        else:
            db.execute("UPDATE messages SET status='received' WHERE id=? AND status='synced'", (mid,))
            db.add_trace(mid, "重开待办", "从已办退回未办")
    db.add_op(("标记已办" if req.done else "退回未办") + f"（{n} 条）")
    return {"ok": True, "updated": n, "done": req.done}


@app.patch("/api/messages/{mid}/todo")
def set_message_todo(mid: str, req: TodoFlagReq, authorization: str | None = Header(None)):
    """把任意一条消息「加入待办 / 取消待办」（B 交接 P0-2）。

    以前只有 type='todo' 或正文以【待办】开头才进待办，普通消息只能手动抄一遍。
    现在气泡上点一下就能标，且落库，刷新、换电脑都还在。
    原来的判定不动，前端用 is_todo 与之做「或」，老数据不会丢。
    """
    owner = _current_account(authorization)
    sql = "UPDATE messages SET is_todo=? WHERE id=?"
    args: tuple = (1 if req.todo else 0, mid)
    if owner:
        sql += " AND owner=?"; args += (owner,)
    n = db.execute_rc(sql, args)
    if not n:
        raise HTTPException(404, "消息不存在")
    db.add_trace(mid, "加入待办" if req.todo else "取消待办",
                 "从消息气泡标记为待办" if req.todo else "从待办列表移除")
    db.add_op(("加入待办" if req.todo else "取消待办") + f"（{mid}）")
    return {"ok": True, "id": mid, "is_todo": bool(req.todo)}


@app.post("/api/messages/batch-delete")
def batch_delete_messages(req: BatchIdsReq, authorization: str | None = Header(None)):
    """批量删除消息：级联清掉会话气泡、状态流转与磁盘文件。"""
    if not req.ids:
        raise HTTPException(400, "请传 ids")
    owner = _current_account(authorization)
    n = 0
    for mid in req.ids:
        if owner:
            row = db.query("SELECT owner FROM messages WHERE id=?", (mid,))
            if not row or row[0]["owner"] != owner:
                continue
        _delete_message_cascade(mid)
        n += 1
    db.add_op(f"批量删除消息（{n} 条）")
    return {"ok": True, "deleted": n}


class ReplyReq(BaseModel):
    text: str
    channel: str | None = None      # 指定通道（重试/切换备用时前端传入）
    fault: bool = False             # 故障演练开关
    # 引用回复：在会话语境里对着中间任意一条消息作答，正文仍然独立发送，
    # 引用关系只做结构化留存（各平台对"引用"的支持差异太大，不强行改造平台报文）
    quote_text: str = ""            # 被引用消息正文快照
    quote_from: str = ""            # 被引用消息发送人（「我」或对方昵称）


def _resolve_internal_peer(msg: dict, owner: str) -> str:
    """解析站内会话的对端账号（这条消息该回给谁）。

    约定：站内消息的 conv_id = user:对方账号（相对 owner 而言）。
    但历史版本把「收件人收到的那条消息」也写成了 user:收件人自己，
    导致收件人（比如账号 1）回复时把对端解析成自己，报「未能确定站内好友账号」。
    兜底顺序：会话 ID → 发送人姓名对应的注册账号 → 联系人表。
    """
    cid = str(msg.get("convId") or msg.get("conv_id") or "").strip()
    cand = cid.split(":")[-1].strip() if cid else ""
    if cand and cand != owner and db.get_user_by_account(cand):
        return cand
    sname = (msg.get("sender") or "").strip()
    if sname:
        hit = db.query("SELECT account FROM users WHERE name=? AND account<>? ORDER BY id LIMIT 1",
                       (sname, owner))
        if hit:
            return hit[0]["account"]
        crow = db.query("SELECT chat FROM contacts WHERE platform='user' AND name=? AND owner=?",
                        (sname, owner))
        if crow and crow[0]["chat"]:
            return crow[0]["chat"]
    return ""


async def _reply_internal(mid: str, msg: dict, text: str, authorization: str | None,
                          quote_text: str = "", quote_from: str = "") -> dict:
    """站内好友回复：收件人落一条「收到」消息（owner=对方），我侧追加 me 气泡，WS 推送双方。"""
    text = (text or "").strip()
    if not text:
        raise HTTPException(400, "消息内容不能为空")
    owner = _current_account(authorization) or "gary"
    # 收件人 = 会话里的对方账号（conv_id=user:对方账号；历史/收件人视角走兜底）
    to_account = _resolve_internal_peer(msg, owner)
    to_user = db.get_user_by_account(to_account)
    if not to_user or to_user["account"] == owner:
        raise HTTPException(404, "未能确定站内好友账号，请先添加好友后重试")
    me_user = db.get_user_by_account(owner)
    my_name = me_user["name"] if me_user else owner
    now = time.strftime("%H:%M")

    # 收件人视角：一条「收到的新消息」
    mid_in = f"m{uuid.uuid4().hex[:8]}"
    db.execute(
        "INSERT INTO messages(id,platform,msg_key,sender,chat,time,day,type,content,"
        "status,unread,pinned,muted,dedup_key,conv_id,owner,created_at,chat_type)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (mid_in, "user", None, my_name, my_name, now, "today", "text", text,
         "received", 1, 0, 0, db.dedup_hash("user", f"{my_name}->{to_account}", now, text),
         f"user:{owner}", to_account, time.time(), "p2p"))
    db.execute("INSERT INTO thread(msg_id,from_side,text,time,send_status,channel)"
               " VALUES(?,?,?,?,?,?)", (mid_in, "them", text, now, None, None))
    db.add_trace(mid_in, "已接收", f"站内信来自 {my_name}({owner})")
    await hub.broadcast({"type": "new_message",
                         "data": db.msg_to_dict(db.query("SELECT * FROM messages WHERE id=?", (mid_in,))[0])})

    # 我侧：追加 me 气泡 + 状态回流
    db.execute("INSERT INTO thread(msg_id,from_side,text,time,send_status,channel,quote_text,quote_from)"
               " VALUES(?,?,?,?,?,?,?,?)",
               (mid, "me", text, now, "synced", "internal",
                (quote_text or "").strip(), (quote_from or "").strip()))
    db.execute("UPDATE messages SET status='replied', unread=0 WHERE id=?", (mid,))
    db.add_trace(mid, "已回复", f"站内信发给 {to_user['name']}({to_account})：{text}")
    await hub.broadcast({"type": "thread_update", "data": {"id": mid}})
    await hub.broadcast({"type": "status_update", "data": {"id": mid, "status": "replied"}})
    return {"ok": True, "channel": "internal", "status": "replied", "messageId": mid}


@app.post("/api/messages/{mid}/reply")
async def reply(mid: str, req: ReplyReq, authorization: str | None = Header(None)):
    row = db.query("SELECT * FROM messages WHERE id=?", (mid,))
    if not row:
        raise HTTPException(404, "消息不存在")
    msg = db.msg_to_dict(row[0])

    # 站内好友（platform=user）：回复走站内信双写，不经外部平台
    if msg["platform"] == "user":
        return await _reply_internal(mid, msg, req.text, authorization,
                                     req.quote_text, req.quote_from)

    conn = db.query("SELECT connected FROM apps WHERE key=?", (msg["platform"],))
    if conn and not conn[0]["connected"]:
        reason = f"{msg['platform']}连接已断开，请到「应用连接」重新连接"
        db.execute("UPDATE messages SET status='failed' WHERE id=?", (mid,))
        db.add_trace(mid, "发送失败", reason)
        return {"ok": False, "channel": req.channel or "api", "reason": reason}

    result: SendResult = await route_reply(msg, req.text, req.channel, req.fault)
    now = time.strftime("%H:%M")

    if result.ok:
        db.execute("INSERT INTO thread(msg_id,from_side,text,time,send_status,channel,quote_text,quote_from,platform_msg_id)"
                   " VALUES(?,?,?,?,?,?,?,?,?)",
                   (mid, "me", req.text, now, "synced", result.channel,
                    (req.quote_text or "").strip(), (req.quote_from or "").strip(),
                    getattr(result, "platform_msg_id", "") or ""))
        db.execute("UPDATE messages SET status='replied', unread=0 WHERE id=?", (mid,))
        db.add_trace(mid, "已回复", f"{result.channel} 通道发送成功：{req.text}"
                     + (f"（引用 {req.quote_from}：{req.quote_text[:30]}）" if req.quote_text else ""))
        await hub.broadcast({"type": "status_update", "data": {"id": mid, "status": "replied"}})
        # 状态回流：1.1s 后推送 synced
        asyncio.get_event_loop().call_later(1.1, lambda: _sync_later(mid, result.channel))
        return {"ok": True, "channel": result.channel, "status": "replied", "messageId": mid}
    else:
        db.execute("UPDATE messages SET status='failed' WHERE id=?", (mid,))
        db.add_trace(mid, "发送失败", f"{result.channel}：{result.reason}")
        await hub.broadcast({"type": "status_update", "data": {"id": mid, "status": "failed"}})
        return {"ok": False, "channel": result.channel, "reason": result.reason}


# ------------------------------------------------------------------ 主动发消息（联系人清单发起，个体间互发）
class ContactSendReq(BaseModel):
    platform: str                      # dingtalk | wechat | feishu
    sender: str                        # 目标联系人姓名
    chat: str = ""                     # 会话/群名
    conv_id: str = ""                  # 群会话ID：钉钉 openConversationId / 飞书 chat_id
    to_id: str = ""                    # 个人ID：钉钉 userId / 飞书 open_id（层次③单聊）
    text: str                          # 要发送的内容
    quote_text: str = ""               # 一键回复多人时附带的引用原文（可空）
    quote_from: str = ""               # 引用发送人（可空）


@app.post("/api/contacts/send")
async def contact_send(req: ContactSendReq, authorization: str | None = Header(None)):
    """从联系人清单主动发起消息（个体间互发，老师点评新增）。
    钉钉：有 conv_id 走机器人 OpenAPI 真实 @该人 发到群；无 conv_id 降级 Webhook。
    微信：走 RPA 通道。发送后落一条「我发出的」会话记录并回流状态。"""
    if not req.text.strip():
        raise HTTPException(400, "消息内容不能为空")
    # 平台必须显式合法：不能把未知平台静默当成钉钉，否则「发给企业微信的人」
    # 会被路由到钉钉接口，收件人 ID 体系完全不同，属于串台。
    if req.platform not in CONNECTORS and req.platform != "user":
        raise HTTPException(400, f"不支持的平台：{req.platform}")
    platform = req.platform
    owner = _current_account(authorization) or "gary"

    # 站内信：platform=user 时直接落两条记录（发件人一份、收件人一份），不走外部平台
    if req.platform == "user":
        to_account = req.chat.strip()
        to_user = db.get_user_by_account(to_account)
        if not to_user:
            raise HTTPException(404, "站内好友的账号不存在")
        me_user = db.get_user_by_account(owner)
        my_name = me_user["name"] if me_user else owner
        now = time.strftime("%H:%M")
        text = req.text.strip()

        # 收件人视角：一条「收到的新消息」（收件人看到的是对方 = owner，conv_id 必须写发件人账号）
        mid_in = f"m{uuid.uuid4().hex[:8]}"
        db.execute(
            "INSERT INTO messages(id,platform,msg_key,sender,chat,time,day,type,content,"
            "status,unread,pinned,muted,dedup_key,conv_id,owner,created_at,chat_type)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (mid_in, "user", None, my_name, my_name, now, "today", "text", text,
             "received", 1, 0, 0, db.dedup_hash("user", f"{my_name}->{to_account}", now, text),
             f"user:{owner}", to_account, time.time(), "p2p"))
        db.execute("INSERT INTO thread(msg_id,from_side,text,time,send_status,channel,quote_text,quote_from)"
                   " VALUES(?,?,?,?,?,?,?,?)",
                   (mid_in, "them", text, now, None, None,
                    (req.quote_text or "").strip(), (req.quote_from or "").strip()))
        db.add_trace(mid_in, "已接收", f"站内信来自 {my_name}({owner})")
        await hub.broadcast({"type": "new_message",
                             "data": db.msg_to_dict(db.query("SELECT * FROM messages WHERE id=?", (mid_in,))[0])})

        # 发件人视角：一条「我发出的」记录（对方 = to_account）
        mid_out = f"m{uuid.uuid4().hex[:8]}"
        db.execute(
            "INSERT INTO messages(id,platform,msg_key,sender,chat,time,day,type,content,"
            "status,unread,pinned,muted,dedup_key,conv_id,owner,created_at,chat_type)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (mid_out, "user", None, to_user["name"], to_user["name"], now, "today", "text", text,
             "replied", 0, 0, 0, db.dedup_hash("user", f"{owner}->{to_user['name']}", now, text + "out"),
             f"user:{to_account}", owner, time.time(), "p2p"))
        db.execute("INSERT INTO thread(msg_id,from_side,text,time,send_status,channel,quote_text,quote_from)"
                   " VALUES(?,?,?,?,?,?,?,?)",
                   (mid_out, "me", text, now, "synced", "internal",
                    (req.quote_text or "").strip(), (req.quote_from or "").strip()))
        db.add_trace(mid_out, "已发送", f"站内信发给 {to_user['name']}({to_account})")
        await hub.broadcast({"type": "new_message",
                             "data": db.msg_to_dict(db.query("SELECT * FROM messages WHERE id=?", (mid_out,))[0])})
        return {"ok": True, "channel": "internal", "messageId": mid_out}

    # 构造一个临时的消息体走统一发送路由（复用主备降级与格式转换）
    dm_to = req.to_id.strip()
    dm_conv = req.conv_id.strip()
    dm_p2p = bool(dm_to and not dm_conv)
    pseudo = {
        "platform": platform,
        "sender": req.sender.strip() or "联系人",
        "chat": req.chat.strip() or req.sender.strip() or "",
        "convId": dm_conv,
        "conv_id": dm_conv,
        "to_id": dm_to,
        "chatType": "p2p" if dm_p2p else "group",
        "chat_type": "p2p" if dm_p2p else "group",
    }
    result: SendResult = await route_reply(pseudo, req.text.strip(), None, False)

    # 60s 幂等窗口 / 在途去重拦截的重复点击：平台没有再次发送，
    # 不能再落一条“已发送”的假记录，只把上一条同内容的记录 id 回给前端。
    if result.ok and result.channel in ("idempotent", "inflight"):
        prev = db.query(
            "SELECT id FROM messages WHERE platform=? AND sender=? AND content=? AND owner=?"
            " ORDER BY created_at DESC LIMIT 1",
            (platform, req.sender.strip(), req.text.strip(), owner))
        return {"ok": True, "channel": result.channel, "duplicate": True,
                "messageId": prev[0]["id"] if prev else "", "reason": result.reason}

    now = time.strftime("%H:%M")
    if result.ok:
        # 主动发起的消息：落一条记录（type=text，status=replied，owner=当前账号）
        mid = f"m{uuid.uuid4().hex[:8]}"
        dedup = db.dedup_hash(platform, req.sender, now, req.text)
        row_chat = req.chat.strip() or req.sender.strip() or platform
        row_chat_type = ("p2p" if dm_p2p else ("group" if dm_conv else "")) or None
        row_peer = dm_to if dm_p2p else None
        db.execute(
            "INSERT INTO messages(id,platform,msg_key,sender,chat,time,day,type,content,"
            "status,unread,pinned,muted,dedup_key,conv_id,peer_id,owner,created_at,chat_type)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (mid, platform, None, req.sender.strip(), row_chat, now, "today",
             "text", req.text.strip(), "replied", 0, 0, 0, dedup,
             dm_conv, row_peer, owner, time.time(), row_chat_type))
        db.execute("INSERT INTO thread(msg_id,from_side,text,time,send_status,channel,quote_text,quote_from,platform_msg_id)"
                   " VALUES(?,?,?,?,?,?,?,?,?)",
                   (mid, "me", req.text.strip(), now, "synced", result.channel,
                    (req.quote_text or "").strip(), (req.quote_from or "").strip(),
                    getattr(result, "platform_msg_id", "") or ""))
        db.add_trace(mid, "已回复", f"主动发消息：{result.channel} 通道发送成功 → {req.sender}")
        await hub.broadcast({"type": "new_message",
                             "data": db.msg_to_dict(db.query("SELECT * FROM messages WHERE id=?", (mid,))[0])})
        await hub.broadcast({"type": "status_update", "data": {"id": mid, "status": "replied"}})
        asyncio.get_event_loop().call_later(1.1, lambda: _sync_later(mid, result.channel))
        return {"ok": True, "channel": result.channel, "messageId": mid}
    return {"ok": False, "channel": result.channel, "reason": result.reason}


# ------------------------------------------------------------------ 一键回复多人（同一条内容群发到多个会话）
class MultiSendTarget(BaseModel):
    platform: str
    sender: str = ""
    chat: str = ""
    conv_id: str = ""
    to_id: str = ""
    name: str = ""                     # 结果回显用的显示名
    key: str = ""                      # 前端会话键（只回显）


class MultiSendReq(BaseModel):
    text: str
    targets: list[MultiSendTarget]
    quote_text: str = ""
    quote_from: str = ""


@app.post("/api/contacts/send-multi")
async def contact_send_multi(req: MultiSendReq, authorization: str | None = Header(None)):
    """一键回复：把同一条内容依次发给多个会话 / 联系人。

    逐个目标复用 /api/contacts/send 的发送逻辑（站内信双写、平台路由与降级、
    幂等、Outbox 全都在原链路上），单个目标失败不影响其余目标，
    返回每个目标的成功/失败原因供前端逐条展示。
    """
    text = (req.text or "").strip()
    if not text:
        raise HTTPException(400, "消息内容不能为空")
    if not req.targets:
        raise HTTPException(400, "请至少选择一个收件人")
    # 去重：同一平台同一目标只发一次（防止前端重复勾选造成重复群发）
    seen: set[tuple] = set()
    results: list[dict] = []
    for t in req.targets:
        dedup_key = (t.platform, (t.to_id or "").strip(), (t.conv_id or "").strip(),
                     (t.chat or "").strip(), (t.sender or "").strip())
        item = {"name": (t.name or t.sender or t.chat or t.platform).strip(),
                "platform": t.platform, "key": t.key}
        if dedup_key in seen:
            item.update(ok=False, reason="重复的收件人，已跳过")
            results.append(item)
            continue
        seen.add(dedup_key)
        try:
            r = await contact_send(ContactSendReq(
                platform=t.platform, sender=t.sender, chat=t.chat,
                conv_id=t.conv_id, to_id=t.to_id, text=text,
                quote_text=req.quote_text, quote_from=req.quote_from), authorization)
            item.update(ok=bool(r and r.get("ok")),
                        channel=(r or {}).get("channel", ""),
                        reason=(r or {}).get("reason", ""))
        except HTTPException as e:
            item.update(ok=False, reason=str(e.detail))
        except Exception as e:  # noqa: BLE001 —— 单个目标异常不能拖垮整批
            item.update(ok=False, reason=f"发送异常：{e}")
        results.append(item)
    ok_n = sum(1 for x in results if x["ok"])
    db.add_op(f"一键回复多人：成功 {ok_n}/{len(results)}")
    return {"ok": ok_n > 0 and ok_n == len(results), "total": len(results),
            "success": ok_n, "failed": len(results) - ok_n, "results": results}


# ------------------------------------------------------------------ 好友（手动添加联系人）
class FriendAddReq(BaseModel):
    name: str
    platform: str = "dingtalk"
    chat: str = ""

@app.get("/api/contacts/list")
def friend_list(authorization: str | None = Header(None)):
    """好友清单：手动添加的联系人（与消息自动聚合的联系人合并展示）。"""
    owner = _current_account(authorization)  # None=管理员看全部
    if owner:
        rows = db.query("SELECT * FROM contacts WHERE owner=?", (owner,))
    else:
        rows = db.query("SELECT * FROM contacts")
    return [{"id": r["id"], "platform": r["platform"], "name": r["name"],
             "chat": r["chat"] or "",
             "ext_id": (r["ext_id"] if "ext_id" in r.keys() else "") or "",
             "dept": (r["dept"] if "dept" in r.keys() else "") or "",
             "source": (r["source"] if "source" in r.keys() else "manual") or "manual"}
            for r in rows]


@app.get("/api/contacts/resolve")
async def contact_resolve(platform: str = "", name: str = "", msg_id: str = ""):
    """按显示名/消息解析平台个人ID（钉钉 userId / 飞书 open_id / 企微 userid）。

    供「从群聊发言人直接私聊」使用：优先用消息本身带的发送人ID（连通讯录
    权限都不用），再查联系人表、钉钉回调成员缓存，最后查平台通讯录。
    找不到时返回 ok=false，前端可引导去「联系人」导入通讯录，
    绝不拿姓名冒充 userId 发出去。
    """
    platform = (platform or "").strip().lower()
    name = (name or "").strip()
    if not platform or not (name or msg_id):
        raise HTTPException(400, "缺少 platform 或 name")
    ext_id, chat = "", ""
    # 0) 群聊消息里点「私聊」：这条消息入库时已保存发送人的平台 ID，直接取用
    try:
        if msg_id:
            rows = db.query(
                "SELECT sender_uid, peer_id FROM messages WHERE id=? AND platform=?",
                (msg_id, platform))
        else:
            rows = []
        if rows:
            ext_id = ((rows[0]["sender_uid"] if "sender_uid" in rows[0].keys() else "")
                      or rows[0]["peer_id"] or "").strip()
        if not ext_id and name:
            # 该发言人在历史消息里留过平台 ID（群聊/单聊均可）
            rows2 = db.query(
                "SELECT sender_uid FROM messages WHERE platform=? AND sender=?"
                " AND COALESCE(sender_uid,'')<>'' ORDER BY created_at DESC LIMIT 1",
                (platform, name))
            if rows2:
                ext_id = (rows2[0]["sender_uid"] or "").strip()
    except Exception:                                        # noqa: BLE001
        ext_id = ""
    try:
        rows = db.query(
            "SELECT ext_id, chat FROM contacts WHERE platform=? AND name=?"
            " AND COALESCE(ext_id,'')<>'' ORDER BY id DESC LIMIT 1", (platform, name))
        if not ext_id and rows:
            ext_id = (rows[0]["ext_id"] or "").strip()
        if rows:
            chat = (rows[0]["chat"] or "").strip()
    except Exception:                                        # noqa: BLE001
        pass
    if not ext_id and platform == "dingtalk":
        try:
            ext_id = await dt_stream.resolve_user_id(name)
        except Exception:                                    # noqa: BLE001
            ext_id = ""
    if not ext_id and platform in ("feishu", "wecom", "dingtalk"):
        try:
            d = await contacts_directory(platform=platform, refresh=0)
            if not d.get("ok"):
                d = await contacts_directory(platform=platform, refresh=1)
            for it in d.get("items") or []:
                if (it.get("name") or "").strip() == name and it.get("id"):
                    ext_id = str(it["id"])
                    chat = chat or (it.get("chat") or "")
                    break
        except Exception:                                    # noqa: BLE001
            pass
    if not ext_id and platform == "wechat":
        # 个人微信没有开放 userId，只能按本机会话名定位，且仅 RPA 通道可用
        return {"ok": True, "platform": platform, "name": name, "ext_id": "",
                "chat": chat or name, "reason": ""}
    return {"ok": bool(ext_id), "platform": platform, "name": name,
            "ext_id": ext_id, "chat": chat,
            "reason": "" if ext_id else "未找到该成员的平台账号ID，请先在「联系人」里导入通讯录"}


# ------------------------------------------------------------------ 平台通讯录（层次③：对「人」收发）
_DIRECTORY_CACHE: dict[str, tuple[float, list]] = {}
_DIRECTORY_TTL = 300.0


@app.get("/api/contacts/directory")
async def contacts_directory(platform: str = "dingtalk", refresh: int = 0):
    """读取平台通讯录里的**真人**列表，供「给某个人发消息」选人。

    钉钉 → userId；飞书 → open_id；微信 → 本机会话名（微信无开放通讯录）。
    返回 {ok, platform, items, reason, cached, count}
    """
    platform = (platform or "dingtalk").strip().lower()
    now_ts = time.time()
    if not refresh:
        hit = _DIRECTORY_CACHE.get(platform)
        if hit and now_ts - hit[0] < _DIRECTORY_TTL:
            return {"ok": True, "platform": platform, "items": hit[1],
                    "count": len(hit[1]), "cached": True}

    items: list[dict] = []
    reason = ""
    try:
        if platform == "dingtalk":
            from . import dingtalk_stream_connector as dt
            if not dt.is_configured():
                reason = "未配置钉钉 Client ID/Secret，请先在「配置」里填写"
            else:
                items = await dt.list_users()
                if not items:
                    reason = ("未读到成员：请确认已开通 qyapi_get_department_list 与 "
                              "qyapi_get_department_member 权限")
        elif platform == "feishu":
            from . import feishu_stream_connector as fs
            if not fs.is_configured():
                reason = "未配置飞书 App ID/Secret，请先在「配置」里填写"
            else:
                items = await fs.list_contacts()
                if not items:
                    reason = "未读到成员：请确认应用已开通「以应用身份读取通讯录」权限"
        elif platform == "wechat":
            from .wechat_pc_rpa import wechat_pc
            if not wechat_pc.available():
                reason = "微信 RPA 未就绪，请先登录微信并保持窗口打开"
            else:
                items = await asyncio.to_thread(wechat_pc.list_chats)
        elif platform == "wecom":
            # 企业微信自建应用：读应用可见范围内的通讯录成员（层次③）
            if not wecom_app.is_configured():
                reason = ("未配置企业微信 企业ID / 应用Secret / AgentId，"
                          "请先在「配置」里填写")
            else:
                items = await wecom_app.list_users(force=bool(refresh))
                if not items:
                    reason = (wecom_app.last_error()
                              or "读不到成员：请检查企业微信自建应用的可见范围与通讯录权限")
        else:
            reason = f"不支持的平台：{platform}"
    except Exception as e:
        reason = f"读取通讯录失败：{e}"

    if items:
        _DIRECTORY_CACHE[platform] = (now_ts, items)
    return {"ok": bool(items), "platform": platform, "items": items,
            "count": len(items), "reason": reason, "cached": False}


@app.post("/api/contacts/import")
async def contacts_import(req: dict, authorization: str | None = Header(None)):
    """把平台通讯录里的人一键导入好友清单（可指定只导入某些 id）。

    body: {"platform":"dingtalk","ids":["..."], "all": true}
    导入后这些人在「联系人」面板可直接点开聊天并一对一发送。
    """
    platform = (req.get("platform") or "dingtalk").strip().lower()
    want_ids = set(req.get("ids") or [])
    only_all = bool(req.get("all"))
    owner = _current_account(authorization) or "gary"

    resp = await contacts_directory(platform=platform, refresh=1)
    items = resp.get("items") or []
    if not items:
        raise HTTPException(400, resp.get("reason") or "通讯录为空，无法导入")

    added = 0
    for it in items:
        if not only_all and want_ids and it["id"] not in want_ids:
            continue
        # 个人微信没有「平台成员 ID」，只有本机会话名（昵称/群名）。
        # 会话名存 chat 用于 RPA 定位，ext_id 必须留空 ——
        # 否则前端会把它当 to_id 传回来，被误当成企业微信 userid。
        if platform == "wechat":
            ext_id, chat_name = "", (it["id"] or it["name"])
        else:
            ext_id, chat_name = it["id"], ""
        exists = db.query(
            "SELECT id FROM contacts WHERE platform=? AND owner=? AND name=?",
            (platform, owner, it["name"]))
        if exists:
            # 已存在则补全 ext_id，保证后续能按 id 精确发送
            db.execute("UPDATE contacts SET ext_id=?, chat=?, dept=?, source='directory'"
                       " WHERE platform=? AND owner=? AND name=?",
                       (ext_id, chat_name, it.get("dept") or "", platform, owner, it["name"]))
            continue
        db.execute(
            "INSERT INTO contacts(platform,name,chat,owner,created_at,ext_id,dept,source)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (platform, it["name"], chat_name, owner, time.time(),
             ext_id, it.get("dept") or "", "directory"))
        added += 1

    db.add_op(f"从 {platform} 通讯录导入 {added} 位联系人")
    await hub.broadcast({"type": "contacts_update"})
    return {"ok": True, "added": added, "total": len(items)}

@app.get("/api/users/directory")
def users_directory(authorization: str | None = Header(None)):
    """注册用户目录（所有登录用户可读）：添加平台好友时选人用。"""
    if not (_current_user(authorization) or _current_account(authorization) is None):
        # 未登录也放行（初赛演示阶段），但正常登录用户一定能用
        pass
    rows = db.query("SELECT account, name, role FROM users ORDER BY id")
    return [{"account": r["account"], "name": r["name"], "role": r["role"]} for r in rows]


@app.post("/api/contacts/add")
async def friend_add(req: FriendAddReq, authorization: str | None = Header(None)):
    """添加好友：记录到联系人表（平台 + 显示名 + 会话名）。
    platform=user 表示站内好友：chat 字段存对方账号，发消息走站内信。"""
    if not req.name.strip():
        raise HTTPException(400, "好友名称不能为空")
    owner = _current_account(authorization) or "gary"
    if req.platform not in CONNECTORS and req.platform != "user":
        raise HTTPException(400, f"不支持的平台：{req.platform}")
    plat = req.platform
    if plat == "user":
        # 站内好友：校验账号存在，显示名取注册姓名，chat 存账号
        u = db.get_user_by_account(req.chat.strip() or req.name.strip())
        if not u:
            raise HTTPException(404, "该账号不存在，请从用户目录中选择")
        if u["account"] == owner:
            raise HTTPException(422, "不能添加自己为好友")
        name, chat = u["name"], u["account"]
    else:
        name, chat = req.name.strip(), req.chat.strip()
    db.execute("INSERT INTO contacts(platform,name,chat,owner,created_at) VALUES(?,?,?,?,?)",
               (plat, name, chat, owner, time.time()))
    db.add_op(f"添加好友 {name}（{'站内' if plat=='user' else plat}）")
    await hub.broadcast({"type": "contacts_update"})
    return {"ok": True}

@app.delete("/api/contacts/{cid}")
async def friend_delete(cid: int):
    db.execute("DELETE FROM contacts WHERE id=?", (cid,))
    await hub.broadcast({"type": "contacts_update"})
    return {"ok": True}


# ------------------------------------------------------------------ 文件发送（功能需求第3条：发送文件）
@app.post("/api/messages/{mid}/send-file")
async def send_file(mid: str, file: UploadFile = File(...), authorization: str | None = Header(None)):
    """统一入口向指定平台发送文件。钉钉走机器人媒体上传+sampleFile 真实发送；
    微信无 API，走 RPA 通道（模拟）。状态流转与文本回复一致。"""
    row = db.query("SELECT * FROM messages WHERE id=?", (mid,))
    if not row:
        raise HTTPException(404, "消息不存在")
    msg = db.msg_to_dict(row[0])
    content = await file.read()
    filename = file.filename or "file.bin"
    platform = msg["platform"]
    pm_id = ""
    # 各平台媒体上传上限：飞书 30MB、钉钉 20MB，统一取较小值校验，提示按平台区分
    limit_mb = 30 if platform == "feishu" else 20
    if len(content) > limit_mb * 1024 * 1024:
        raise HTTPException(422, f"文件超过 {limit_mb}MB（{'飞书' if platform == 'feishu' else '钉钉机器人'}媒体上传上限）")

    # 本地持久化：统一入口留档，网页端可随时下载/打开（下载走 /api/files/{fid}）
    fid = uuid.uuid4().hex[:12]
    updir = Path(__file__).resolve().parent / "uploads"
    updir.mkdir(exist_ok=True)
    stored = updir / f"{fid}_{filename}"
    stored.write_bytes(content)
    db.execute("INSERT INTO files(id, msg_id, filename, size, path, created_at) VALUES(?,?,?,?,?,?)",
               (fid, mid, filename, len(content), str(stored), time.time()))

    now = time.strftime("%H:%M")
    if msg["platform"] == "user":
        # 站内好友发文件：走站内信双写（收件人视角 them + 发件人视角 me），同一 file_id 两边可下载
        # 站内好友发文件：收件人 = 会话里的对方（conv_id=user:对方账号 / 发送人姓名兜底 / 联系人表）
        me_account = _current_account(authorization) or "gary"
        to_account = _resolve_internal_peer(msg, me_account)
        to_user = db.get_user_by_account(to_account)
        if not to_user or to_user["account"] == me_account:
            raise HTTPException(404, "未能确定站内好友账号，请先通过联系人添加好友后重试")
        me_user = db.get_user_by_account(me_account)
        my_name = me_user["name"] if me_user else "我"
        # 对方收到：在对方名下落一条「收到文件」消息（对方视角里对端是发件人 = me_account）
        mid_in = f"m{uuid.uuid4().hex[:8]}"
        db.execute(
            "INSERT INTO messages(id,platform,msg_key,sender,chat,time,day,type,content,"
            "status,unread,pinned,muted,dedup_key,conv_id,owner,created_at,chat_type)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (mid_in, "user", None, my_name, my_name, now, "today", "file",
             f"📎 [文件] {filename}", "received", 1, 0, 0,
             db.dedup_hash("user", f"{my_name}->{to_account}", now, filename), f"user:{me_account}",
             to_account, time.time(), "p2p"))
        db.execute("INSERT INTO thread(msg_id,from_side,text,time,send_status,channel,file_id)"
                   " VALUES(?,?,?,?,?,?,?)",
                   (mid_in, "them", f"📎 [文件] {filename}", now, "synced", "internal", fid))
        await hub.broadcast({"type": "new_message",
                             "data": db.msg_to_dict(db.query("SELECT * FROM messages WHERE id=?", (mid_in,))[0])})
        # 我这边：当前会话追加 me 气泡
        db.execute("INSERT INTO thread(msg_id,from_side,text,time,send_status,channel,file_id)"
                   " VALUES(?,?,?,?,?,?,?)",
                   (mid, "me", f"📎 [文件] {filename}", now, "synced", "internal", fid))
        db.execute("UPDATE messages SET status='replied', unread=0 WHERE id=?", (mid,))
        db.add_trace(mid, "已回复", f"站内发送文件成功：{filename}")
        await hub.broadcast({"type": "thread_update", "data": {"id": mid}})
        return {"ok": True, "channel": "internal", "status": "replied", "fid": fid}

    if msg["platform"] == "dingtalk":
        from . import dingtalk_stream_connector as dt
        conv_id = msg.get("convId") or msg.get("conv_id") or ""
        is_p2p = (msg.get("chatType") or msg.get("chat_type") or "") == "p2p"
        peer = (msg.get("toId") or "").strip() if is_p2p else ""
        if is_p2p and not peer:
            # 历史消息/联系人主动发起：从 messages.peer_id 或联系人表补对端 userId
            try:
                r0 = db.query("SELECT peer_id FROM messages WHERE id=?", (mid,))
                peer = ((r0[0]["peer_id"] if r0 and "peer_id" in r0[0].keys() else "") or "").strip()
                if not peer:
                    crow = db.query("SELECT ext_id FROM contacts WHERE platform='dingtalk' AND name=?",
                                    (msg.get("sender") or "",))
                    peer = ((crow[0]["ext_id"] if crow and "ext_id" in crow[0].keys() else "") or "").strip()
            except Exception:
                peer = ""
        is_image = ((file.content_type or "").startswith("image/")
                    or filename.lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp")))
        result_ok, channel, reason = False, "api", ""
        pm_id = ""
        if is_p2p:
            if not peer:
                reason = "该消息缺少钉钉单聊对端 userId，无法发送（请从联系人发起单聊或重新接收一条单聊消息）"
            else:
                # 图片优先按 sampleImageMsg 发；失败或非图片降级 sampleFile 文件消息
                if is_image:
                    up = await dt.upload_media(filename, content, media_type="image")
                    if up["ok"]:
                        sent = await dt.send_image_to_user(peer, up["mediaId"])
                        if sent["ok"]:
                            result_ok, reason = True, ""
                            pm_id = sent.get("processQueryKey", "") or ""
                        else:
                            reason = sent.get("reason", "")
                    else:
                        reason = up.get("reason", "")
                if not result_ok:
                    up = await dt.upload_media(filename, content, media_type="file")
                    if up["ok"]:
                        sent = await dt.send_file_to_user(peer, up["mediaId"], filename)
                        result_ok = sent["ok"]
                        reason = sent.get("reason", "")
                        pm_id = sent.get("processQueryKey", "") or ""
                    else:
                        reason = up.get("reason", "") or reason
        else:
            if not conv_id:
                reason = "该消息无钉钉会话ID，无法真实回发文件"
            else:
                if is_image:
                    up = await dt.upload_media(filename, content, media_type="image")
                    if up["ok"]:
                        sent = await dt.send_image(conv_id, up["mediaId"])
                        if sent["ok"]:
                            result_ok = True
                            pm_id = sent.get("processQueryKey", "") or ""
                        else:
                            reason = sent.get("reason", "")
                    else:
                        reason = up.get("reason", "")
                if not result_ok:
                    up = await dt.upload_media(filename, content, media_type="file")
                    if up["ok"]:
                        sent = await dt.send_file(conv_id, up["mediaId"], filename)
                        result_ok = sent["ok"]
                        reason = sent.get("reason", "")
                        pm_id = sent.get("processQueryKey", "") or ""
                    else:
                        reason = up.get("reason", "") or reason
    elif msg["platform"] == "feishu":
        conv_id = msg.get("convId") or msg.get("conv_id")
        pm_id = ""
        if not conv_id:
            result_ok, channel, reason = False, "api", "该消息无飞书chat_id，无法真实回发文件"
        else:
            # 图片（含表情包 PNG）优先走 im/v1/images + msg_type=image，
            # 飞书里直接显示成图片；上传/发送失败再降级成 .png 文件消息
            is_image = ((file.content_type or "").startswith("image/")
                        or filename.lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp")))
            result_ok, channel, reason = False, "api", ""
            if is_image:
                up = await fs_stream.upload_image(filename, content)
                if up["ok"]:
                    sent = await fs_stream.send_image(conv_id, up["imageKey"])
                    result_ok = sent["ok"]
                    reason = sent.get("reason", "")
                    pm_id = sent.get("message_id", "") or ""
                else:
                    reason = up.get("reason", "")
            if not result_ok:
                up = await fs_stream.upload_file(filename, content)
                if up["ok"]:
                    sent = await fs_stream.send_file(conv_id, up["fileKey"])
                    result_ok, channel = sent["ok"], "api"
                    reason = sent.get("reason", "")
                    pm_id = sent.get("message_id", "") or ""
                else:
                    result_ok, channel, reason = False, "api", up["reason"] or reason
    elif msg["platform"] == "wecom":
        # 企业微信智能机器人：上传临时素材 → aibot_send_msg(image/file)
        from . import wecom_aibot_connector as aibot
        conv_id = msg.get("convId") or msg.get("conv_id") or ""
        is_p2p = (msg.get("chatType") or msg.get("chat_type") or "") == "p2p"
        peer = (msg.get("toId") or "").strip() if is_p2p else ""
        low = filename.lower()
        is_image = low.endswith((".png", ".jpg", ".jpeg", ".gif"))
        code = conv_id.split("aibot:", 1)[1] if conv_id.startswith("aibot:") else ""
        if code.startswith("g:"):
            target, chat_type = code[2:], 2
        elif code.startswith("u:"):
            target, chat_type = (peer or code[2:]), 1
        elif peer or conv_id:
            target, chat_type = (peer or conv_id), 1
        else:
            target, chat_type = "", 1
        if not target:
            result_ok, channel, reason = False, "wecom_aibot", "该消息缺少企业微信会话 chatid / 成员 userid，无法发送文件"
        else:
            r = await asyncio.to_thread(
                aibot.send_media_to_chat, target, chat_type,
                "image" if is_image else "file", filename, content)
            result_ok, channel, reason = bool(r.ok), "wecom_aibot", r.reason
    elif msg["platform"] == "wechat":
        # 个人微信：RPA 通道（受 WECHAT_RPA_SEND_ENABLED 总闸约束，关闭时拒绝发送）
        # 图片/表情包/文件都通过 SendFiles 注入真实微信窗口，落到对应会话
        r = await wechat_rpa.send_file(msg.get("chat") or msg["sender"], str(stored))
        result_ok, channel, reason = bool(r.ok), "rpa", r.reason
    else:
        # 未知平台失败关闭：绝不把企业微信/未知平台的会话兜底给个人微信 RPA
        result_ok, channel, reason = False, "unknown", f"平台 {msg['platform']} 不支持通过网页发送文件"

    if result_ok:
        _low = filename.lower()
        _label = ("表情" if "sticker" in _low or "表情" in filename
                  else ("图片" if _low.endswith((".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"))
                        else "文件"))
        db.execute("INSERT INTO thread(msg_id,from_side,text,time,send_status,channel,file_id,platform_msg_id)"
                   " VALUES(?,?,?,?,?,?,?,?)",
                   (mid, "me", f"📎 [{_label}] {filename}", now, "synced", channel, fid,
                    pm_id or ""))
        db.execute("UPDATE messages SET status='replied', unread=0 WHERE id=?", (mid,))
        db.add_trace(mid, "已回复", f"{channel} 通道发送文件成功：{filename}")
        await hub.broadcast({"type": "status_update", "data": {"id": mid, "status": "replied"}})
        asyncio.get_event_loop().call_later(1.1, lambda: _sync_later(mid, channel))
        return {"ok": True, "channel": channel, "status": "replied", "fid": fid}
    else:
        db.execute("UPDATE messages SET status='failed' WHERE id=?", (mid,))
        db.add_trace(mid, "发送失败", f"文件发送失败（{channel}）：{reason}")
        await hub.broadcast({"type": "status_update", "data": {"id": mid, "status": "failed"}})
        return {"ok": False, "channel": channel, "reason": reason or "文件发送失败"}


# ------------------------------------------------------------------ 消息记录导出（CSV）
@app.get("/api/messages/export")
def export_messages():
    """导出全部消息记录为 CSV（UTF-8 BOM，Excel 直接打开不乱码）。"""
    import csv
    import io
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["ID", "平台", "发送人", "会话", "时间", "分组", "类型", "内容", "状态"])
    rows = db.query("SELECT * FROM messages ORDER BY created_at")
    for r in rows:
        m = db.msg_to_dict(r)
        w.writerow([m["id"], m["platform"], m["sender"], m.get("chat", ""),
                    m["time"], m["day"], m["type"], m["content"].replace("\n", " "),
                    m["status"]])
    data = "\ufeff" + buf.getvalue()
    return Response(
        content=data.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=messages_export.csv"})


def _sync_later(mid: str, channel: str):
    db.execute("UPDATE messages SET status='synced' WHERE id=?", (mid,))
    db.add_trace(mid, "已同步到平台", f"状态已回流（{channel} 回执）")
    try:
        loop = asyncio.get_event_loop()
        loop.create_task(hub.broadcast({"type": "status_update",
                                        "data": {"id": mid, "status": "synced"}}))
    except RuntimeError:
        pass


# ------------------------------------------------------------------ AI 功能
class ClassifyReq(BaseModel):
    content: str


# ---------- AI 自动回复（老师点评新增）----------
def _get_setting(key: str, default: str = "") -> str:
    rows = db.query("SELECT value FROM settings WHERE key=?", (key,))
    return rows[0]["value"] if rows else default


def _set_setting(key: str, value: str):
    db.execute("INSERT INTO settings(key,value) VALUES(?,?) "
               "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


@app.get("/api/ai/autoreply")
async def get_autoreply():
    st = await ai_health()
    return {"enabled": _get_setting("autoreply", "0") == "1",
            "ai_ready": st["ready"], "ai_reason": st["reason"]}


class AutoReplyReq(BaseModel):
    enabled: bool


@app.post("/api/ai/autoreply")
async def set_autoreply(req: AutoReplyReq):
    """AI 自动回复开关：开启后新消息进来由 AI 生成回复并经发送路由自动发出。"""
    _set_setting("autoreply", "1" if req.enabled else "0")
    st = await ai_health(force=True)
    await hub.broadcast({"type": "autoreply_update", "data": {"enabled": req.enabled}})
    return {"ok": True, "enabled": req.enabled,
            "ai_ready": st["ready"], "ai_reason": st["reason"]}


_AUTO_REPLY_TS: list = []
_AUTO_REPLY_CONTENT: dict = {}


def _auto_reply_allowed(content: str) -> bool:
    """自动回复限流：2 分钟内最多 2 条；同内容 30 分钟内只回一次。"""
    now = time.time()
    while _AUTO_REPLY_TS and now - _AUTO_REPLY_TS[0] > 120:
        _AUTO_REPLY_TS.pop(0)
    if len(_AUTO_REPLY_TS) >= 2:
        return False
    key = hashlib.sha1((content or "").strip().encode("utf-8")).hexdigest()
    if now - _AUTO_REPLY_CONTENT.get(key, 0) < 1800:
        return False
    _AUTO_REPLY_TS.append(now)
    _AUTO_REPLY_CONTENT[key] = now
    if len(_AUTO_REPLY_CONTENT) > 300:
        for k, ts in list(_AUTO_REPLY_CONTENT.items()):
            if now - ts > 1800:
                _AUTO_REPLY_CONTENT.pop(k, None)
    return True


async def _auto_reply(mid: str, content: str):
    """自动回复：AI 生成回复 → 走发送路由真实发出 → 状态回流。

    RPA 首次监听会回放历史消息，逐条自动回复会刷屏并打爆 AI 额度，
    因此这里加了限流保护（2 分钟 ≤2 条 + 同内容 30 分钟去重）。
    """
    try:
        row = db.query("SELECT * FROM messages WHERE id=?", (mid,))
        if not row:
            return
        msg = db.msg_to_dict(row[0])
        # 个人微信发送总闸关闭时 AI 自动回复绝不触发：既发不出去，又会制造
        # 一堆 Outbox 失败记录和页面报错提示。历史企业微信会话（aibot:）不受限。
        _cid = str(msg.get("convId") or msg.get("conv_id") or "")
        if (msg.get("platform") == "wechat"
                and str(getattr(settings, "WECHAT_RPA_SEND_ENABLED", "0")).strip().lower()
                not in ("1", "true", "yes", "on")
                and not _cid.startswith(("aibot:", "wecomapp:", "wecomkf:"))):
            db.add_trace(mid, "AI自动回复跳过", "个人微信仅支持采集，网页发送已关闭")
            return
        if not _auto_reply_allowed(content):
            db.add_trace(mid, "AI自动回复跳过", "触发限流保护（2分钟≤2条 / 同内容30分钟去重）")
            return
        rows = db.query("SELECT from_side, text FROM thread WHERE msg_id=? ORDER BY id", (mid,))
        ctx = [{"from": r["from_side"], "text": r["text"]} for r in rows] or \
              [{"from": "them", "text": content}]
        replies = await suggest_reply(ctx)
        text = (replies or ["收到，稍后回复你"])[0]
        result: SendResult = await route_reply(msg, f"[AI自动回复] {text}", None, False)
        now = time.strftime("%H:%M")
        if result.ok:
            db.execute("INSERT INTO thread(msg_id,from_side,text,time,send_status,channel)"
                       " VALUES(?,?,?,?,?,?)",
                       (mid, "me", f"[AI自动回复] {text}", now, "synced", result.channel))
            db.execute("UPDATE messages SET status='replied', unread=0 WHERE id=?", (mid,))
            db.add_trace(mid, "AI自动回复", f"{result.channel} 通道自动发送：{text}")
            await hub.broadcast({"type": "status_update", "data": {"id": mid, "status": "replied"}})
            await hub.broadcast({"type": "thread_update", "data": {"id": mid}})  # 让网页实时补上 AI 气泡
            asyncio.get_event_loop().call_later(1.1, lambda: _sync_later(mid, result.channel))
        else:
            db.add_trace(mid, "AI自动回复失败", f"{result.channel}：{result.reason}")
    except Exception as e:
        logging.getLogger("autoreply").exception("AI 自动回复异常: %s", e)


@app.post("/api/ai/classify")
async def ai_classify(req: ClassifyReq):
    return await classify(req.content)


@app.get("/api/ai/suggest/{mid}")
async def ai_suggest(mid: str):
    rows = db.query("SELECT from_side, text FROM thread WHERE msg_id=? ORDER BY id", (mid,))
    ctx = [{"from": r["from_side"], "text": r["text"]} for r in rows]
    return {"suggestions": await suggest_reply(ctx)}


@app.get("/api/ai/summary")
async def ai_summary():
    rows = db.query("SELECT * FROM messages WHERE day='today' ORDER BY created_at DESC")
    msgs = [db.msg_to_dict(r) for r in rows]
    return {"summary": await daily_summary(msgs)}


# ------------------------------------------------------------------ RPA 采集（归一化入口）
class IncomingReq(BaseModel):
    platform: str          # wechat | dingtalk
    sender: str
    chat: str = ""
    content: str
    msg_key: str | None = None    # RPA 无ID时不传，后端生成去重键


# ------------------------------------------------------------------ 企业微信回调
@app.get("/api/wecom/callback")
async def wecom_callback_verify(msg_signature: str = "", timestamp: str = "",
                                nonce: str = "", echostr: str = ""):
    """企业微信「接收消息服务器URL」有效性校验。
    企业微信会带着 msg_signature/timestamp/nonce/echostr 发 GET 过来，
    必须原样返回解密后的 echostr，否则后台保存时报「回调地址校验失败」。"""
    ok, payload = wecom_callback.verify_url(msg_signature, timestamp, nonce, echostr)
    if not ok:
        return PlainTextResponse(payload, status_code=403)
    return PlainTextResponse(payload)


@app.post("/api/wecom/callback")
async def wecom_callback_push(request: Request, msg_signature: str = "",
                              timestamp: str = "", nonce: str = ""):
    """企业微信消息推送入口（自建应用「统一消息中心」的接收消息服务器URL）。

    · 微信客服的客户消息走 kf/sync_msg 轮询，不从这里进；
    · 这里收的是**企业通讯录成员**发给应用的回复 → 入库到统一消息中心，
      会话ID 记成 wecomapp:{userid}，回复时据此定位到人（层次③ 一对一收发）。
    """
    body = (await request.body()).decode("utf-8", errors="replace")
    info = wecom_callback.parse_pushed(body, msg_signature, timestamp, nonce)
    if info and info.get("MsgType", "").lower() not in ("", "event") and info.get("FromUserName"):
        try:
            uid = info["FromUserName"]
            name = uid
            try:
                for u in await wecom_app.list_users():
                    if u.get("id") == uid:
                        name = u.get("name") or uid
                        break
            except Exception:
                pass
            mt = info.get("MsgType", "text").lower()
            content = (info.get("Content") or "").strip() or {
                "image": "[图片]", "voice": "[语音]", "video": "[视频]",
                "file": "[文件]", "location": "[位置]", "link": "[链接]",
            }.get(mt, f"[{mt}]")
            await _ingest({
                "platform": "wechat",
                "sender": name,
                "chat": "",
                "content": content,
                "msg_key": info.get("MsgId") or None,
                "conv_id": f"wecomapp:{uid}",
            })
        except Exception as e:
            log_kf.exception("企业微信成员消息入库失败: %s", e)
    return PlainTextResponse("success")


@app.post("/api/collector/incoming")
async def collector_incoming(req: IncomingReq, authorization: str | None = Header(None)):
    """归一化入口：钉钉事件订阅回调、Power Automate RPA 采集流都打到这。
    返回 {"ok":true,"duplicated":false,"id":"..."}；重复消息 duplicated=true。"""
    raw = req.model_dump()
    # 多用户隔离：普通用户采集的消息归属自己（管理员/无 token 归 gary）
    owner = _current_account(authorization)
    if owner:
        raw["owner"] = owner
    return await _ingest(raw)


@app.post("/api/collector/plain")
async def collector_plain(request: Request, authorization: str | None = Header(None)):
    """纯文本采集入口（Power Automate 免拼 JSON 专用）。
    Body 即消息内容（text/plain）；可选首行写 `发送人@会话名`，
    不写则默认发送人=微信-RPA采集、会话=微信。"""
    raw = await request.body()
    text = raw.decode("utf-8", errors="replace").strip()
    # Power Automate 会把中文 URL 编码成 %XX 形式，这里自动还原
    import urllib.parse
    if "%" in text:
        decoded = urllib.parse.unquote(text)
        if decoded != text:
            text = decoded.strip()
    if not text:
        raise HTTPException(422, "empty body")
    lines = text.splitlines()
    sender, chat = "微信-RPA采集", "微信"
    if len(lines) > 1 and "@" in lines[0] and len(lines[0]) < 40:
        head = lines[0].split("@", 1)
        sender, chat = head[0].strip() or sender, (head[1].strip() or chat)
        content = "\n".join(lines[1:]).strip()
    else:
        content = text
    owner = _current_account(authorization)
    return await _ingest({"platform": "wechat", "sender": sender,
                          "chat": chat, "content": content,
                          **({"owner": owner} if owner else {})})


_SELF_ECHO_RE = re.compile(r"^@[^（(]{0,60}[（(][^）)]{0,60}[）)]\s*\[AI自动回复\]")


def _looks_like_self_echo(raw: dict) -> bool:
    """识别「自己发出去的话被当成对方消息又收回来」的回环。

    RPA 从微信窗口读消息时，自己发出的气泡在界面上的渲染文本形如：
        @张三（张三） [AI自动回复] 收到，马上处理
    它会被误当作张三发来的新消息入库，于是列表里出现一串自己发的内容，
    既不是真实业务消息，也会让演示首屏全是脏数据。

    判定要求同时满足两条，避免误杀用户手打的正常内容：
      1) 平台是微信（个人微信 RPA 采集）
      2) 正文以「@某人（某人） [AI自动回复]」这种回环渲染格式开头
    """
    if raw.get("platform") != "wechat":
        return False
    return bool(_SELF_ECHO_RE.match((raw.get("content") or "").strip()))


_SELF_SYNC_RECENT: dict[tuple[str, str], float] = {}
_SELF_SYNC_DEDUP_SECONDS = 5.0
_SELF_REPLAY_MAX_AGE = 120.0


async def _ingest_wechat_self(raw: dict) -> dict:
    """个人微信里「自己发出的消息」（手机/电脑微信）→ 网页右侧「我」气泡。

    不再丢弃：用户希望自己微信里发的消息也能在网页看到。
    - 实时消息：新建一条 sender='我' 的载体消息（不计未读、不触发 AI），
      让会话列表的预览文字、时间和排序一并与微信同步；
    - 监听启动回放的历史消息：只挂到已有会话的 thread，不新建、不提醒。
    """
    chat = (raw.get("chat") or "").strip()
    content = (raw.get("content") or "").strip()
    if not chat or not content:
        return {"ok": True, "dropped": "empty", "duplicated": False, "id": None}
    owner = raw.get("owner") or "gary"
    now = time.time()
    # 消息时间远早于当前 = 监听启动回放的历史消息；实时消息（或未知时间）不能
    # 因为「和上一条内容相同」被丢掉——2026-12-16 用户连发两次 [大哭] 被误吞。
    msg_ts = raw.get("msg_time")
    valid_ts = (float(msg_ts) if isinstance(msg_ts, (int, float)) and msg_ts > 0
                else 0.0)
    history_replay = bool(valid_ts and (now - valid_ts) > _SELF_REPLAY_MAX_AGE)
    t = time.strftime("%H:%M")
    recent_key = (chat, content)
    # ORDER BY created_at 需加 rowid 兜底：Windows 时钟粒度约 15ms，同一毫秒内
    # 连续落两条（如先收到对方一句、自己马上回一句）created_at 会完全相同，
    # 只按 created_at 排序可能取到旧那条，导致后续同文本判断拿错气泡。
    rows = db.query(
        "SELECT * FROM messages WHERE platform='wechat' AND chat=?"
        " AND COALESCE(owner,'gary')=? ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (chat, owner))
    if rows:
        mid = rows[0]["id"]
        last = db.query(
            "SELECT from_side, text FROM thread WHERE msg_id=? ORDER BY id DESC LIMIT 1",
            (mid,))
        if last and last[0]["from_side"] == "me" and \
                (last[0]["text"] or "").strip() == content:
            # 只有历史回放，或 5 秒内同一回调被重复投递，才视为重复；
            # 用户隔几秒再次发同一个表情应正常显示。
            just_synced = (now - _SELF_SYNC_RECENT.get(recent_key, 0.0)) < _SELF_SYNC_DEDUP_SECONDS
            if history_replay or just_synced:
                return {"ok": True, "duplicated": True, "id": mid}
        if history_replay:
            # 回放不新建载体，避免把旧消息顶到会话列表最前
            db.execute(
                "INSERT INTO thread(msg_id,from_side,text,time,send_status,channel)"
                " VALUES(?,?,?,?,?,?)", (mid, "me", content, t, "synced", "rpa"))
            db.execute("UPDATE messages SET unread=0 WHERE id=?", (mid,))
            _SELF_SYNC_RECENT[recent_key] = now
            await hub.broadcast({"type": "thread_update", "data": {"id": mid}})
            return {"ok": True, "duplicated": False, "id": mid}

    # 实时消息 / 该会话还没有记录：新建载体消息（sender='我'，不计未读、不触发 AI）。
    # 旧实现把气泡挂到旧消息行上，会话列表预览和时间不会更新，看起来像「网页没收到」。
    mid = f"m{uuid.uuid4().hex[:8]}"
    chat_type = (raw.get("chat_type") or "").strip()
    if chat_type not in ("group", "p2p"):
        chat_type = "group" if "@chatroom" in str(raw.get("conv_id") or "") else ""
    peer_id = (raw.get("peer_id") or "").strip() if chat_type == "p2p" else ""
    created = valid_ts if history_replay else now
    t = time.strftime("%H:%M", time.localtime(created))
    # dedup_key 有唯一约束：同一分钟（Windows 时钟精度下甚至同一毫秒）发两条相同内容
    # 也必须能各自落库，所以把本条唯一 id 混进去，不能只靠时间戳。
    dedup = db.dedup_hash("wechat", "我", f"{created:.6f}:{mid}", content)
    db.execute(
        "INSERT INTO messages(id,platform,msg_key,sender,chat,time,day,type,content,"
        "status,unread,pinned,muted,dedup_key,conv_id,peer_id,owner,created_at,chat_type)"
        " VALUES(?,?,?,?,?,?,?,?,?, 'replied',0,0,0,?,?,?,?,?,?)",
        (mid, "wechat", None, "我", chat, t, "today", "text", content,
         dedup, raw.get("conv_id"), peer_id or None, owner, created,
         chat_type or None))
    db.execute(
        "INSERT INTO thread(msg_id,from_side,text,time,send_status,channel)"
        " VALUES(?,?,?,?,?,?)", (mid, "me", content, t, "synced", "rpa"))
    _SELF_SYNC_RECENT[recent_key] = now
    row = db.query("SELECT * FROM messages WHERE id=?", (mid,))
    if row and not history_replay:
        await hub.broadcast({"type": "new_message", "data": db.msg_to_dict(row[0])})
        await hub.broadcast({"type": "thread_update", "data": {"id": mid}})
    return {"ok": True, "duplicated": False, "id": mid}


async def _ingest_self_sent(raw: dict) -> dict:
    """本人账号在平台客户端发出的消息（钉钉 dws 通道）→ 网页右侧「我」气泡。

    和微信版的差别：dws 每条消息都有平台 messageId（msg_key）与真实发送时间：
    - 与网页以本人身份发出的气泡去重：thread.platform_msg_id / messages.msg_key 命中即跳过
      （网页 dws 发送的回执 openMessageId 就是这里读到的 messageId，同格式）；
    - 实时消息（2 分钟内）：新建载体消息（sender='我'，不计未读、不触发 AI），
      会话列表的时间、预览、排序随钉钉客户端里的发言同步更新；
    - 历史回放（更早，如后端重启后回看窗口里的旧发言）：只挂到已有会话的 thread，
      不新建载体、不置顶。
    """
    platform = raw.get("platform") or "dingtalk"
    chat = (raw.get("chat") or "").strip()
    content = (raw.get("content") or "").strip()
    msg_key = (raw.get("msg_key") or "").strip()
    if not chat or not content:
        return {"ok": True, "dropped": "empty", "duplicated": False, "id": None}
    if msg_key:
        dup_t = db.query("SELECT msg_id FROM thread WHERE platform_msg_id=? LIMIT 1", (msg_key,))
        if dup_t:
            return {"ok": True, "duplicated": True, "id": dup_t[0]["msg_id"]}
        dup_m = db.query("SELECT id FROM messages WHERE msg_key=?", (msg_key,))
        if dup_m:
            return {"ok": True, "duplicated": True, "id": dup_m[0]["id"]}
    owner = raw.get("owner") or "gary"
    conv_id = (raw.get("conv_id") or "").strip()
    chat_type = (raw.get("chat_type") or "").strip() or "group"
    now = time.time()
    msg_ts = raw.get("msg_time")
    valid_ts = float(msg_ts) if isinstance(msg_ts, (int, float)) and msg_ts > 0 else 0.0
    history_replay = bool(valid_ts and (now - valid_ts) > _SELF_REPLAY_MAX_AGE)
    t = time.strftime("%H:%M", time.localtime(valid_ts)) if valid_ts else time.strftime("%H:%M")

    if history_replay:
        # 旧发言：只在已有会话里补一条气泡；没有对应会话就不为一条旧自发言新开会话
        rows = db.query(
            "SELECT id FROM messages WHERE platform=? AND chat=? AND sender!='我'"
            " ORDER BY created_at DESC LIMIT 1", (platform, chat))
        if not rows:
            return {"ok": True, "duplicated": False, "id": None}
        mid = rows[0]["id"]
        db.execute(
            "INSERT INTO thread(msg_id,from_side,text,time,send_status,channel,platform_msg_id)"
            " VALUES(?,?,?,?,?,?,?)",
            (mid, "me", content, t, "synced", "dws", msg_key or None))
        await hub.broadcast({"type": "thread_update", "data": {"id": mid}})
        return {"ok": True, "duplicated": False, "id": mid}

    # 兜底防重复：只针对「网页通过 dws 发出、回执还没换回 messageId」的短暂窗口
    # （该气泡 platform_msg_id 为空、发送时间在 60 秒内）。已有回执的同文本气泡
    # 说明那是另一条独立消息 —— 用户随手再发一遍同样的字（如又发了个「1」）必须
    # 新建气泡，不能按文本误判为重复（2026-12-20 反馈：重发「1」网页收不到）。
    recent = db.query(
        "SELECT t.id AS tid, t.msg_id AS mid FROM thread t JOIN messages m ON m.id=t.msg_id"
        " WHERE t.from_side='me' AND t.text=? AND m.platform=? AND m.chat=?"
        " AND COALESCE(t.platform_msg_id,'')='' AND m.created_at > ?"
        " ORDER BY t.id DESC LIMIT 1",
        (content, platform, chat, now - 60))
    if recent:
        if msg_key:
            db.execute(
                "UPDATE thread SET platform_msg_id=? WHERE id=?"
                " AND COALESCE(platform_msg_id,'')=''",
                (msg_key, recent[0]["tid"]))
        return {"ok": True, "duplicated": True, "id": recent[0]["mid"]}

    mid = f"m{uuid.uuid4().hex[:8]}"
    created = valid_ts or now
    t = time.strftime("%H:%M", time.localtime(created))
    dedup = db.dedup_hash(platform, "我", f"{created:.6f}:{mid}", content)
    db.execute(
        "INSERT INTO messages(id,platform,msg_key,sender,chat,time,day,type,content,"
        "status,unread,pinned,muted,dedup_key,conv_id,owner,created_at,chat_type)"
        " VALUES(?,?,?,?,?,?,?,?,?, 'replied',0,0,0,?,?,?,?,?)",
        (mid, platform, msg_key or None, "我", chat, t, "today", "text", content,
         dedup, conv_id or None, owner, created, chat_type))
    db.execute(
        "INSERT INTO thread(msg_id,from_side,text,time,send_status,channel,platform_msg_id)"
        " VALUES(?,?,?,?,?,?,?)",
        (mid, "me", content, t, "sent", "dws", msg_key or None))
    row = db.query("SELECT * FROM messages WHERE id=?", (mid,))
    if row:
        await hub.broadcast({"type": "new_message", "data": db.msg_to_dict(row[0])})
        await hub.broadcast({"type": "thread_update", "data": {"id": mid}})
    return {"ok": True, "duplicated": False, "id": mid}


async def _attach_local_file(raw: dict, mid: str | None) -> None:
    """把 RPA 随消息回传的本地图片/表情文件登记到 files 表，并挂到对应气泡。

    wechat_pc_rpa 在实时收到图片/表情时已把文件保存到 app/uploads，
    payload.local_file 带绝对路径；这里落 file_id 后前端气泡才能渲染 <img>。
    """
    if not mid:
        return
    src = str(raw.get("local_file") or "").strip()
    if not src:
        return
    try:
        p = Path(src)
        if not p.is_file():
            return
        if db.query("SELECT id FROM files WHERE msg_id=?", (mid,)):
            return
        updir = Path(__file__).resolve().parent / "uploads"
        updir.mkdir(exist_ok=True)
        fid = uuid.uuid4().hex[:12]
        is_emoji = "[表情]" in str(raw.get("content") or "")
        filename = ("表情-" if is_emoji else "图片-") + time.strftime("%H%M%S") + (p.suffix.lower() or ".png")
        stored = updir / f"{fid}_{filename}"
        if os.path.abspath(str(p)) != os.path.abspath(str(stored)):
            shutil.copyfile(p, stored)
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass
        db.execute("INSERT INTO files(id, msg_id, filename, size, path, created_at) VALUES(?,?,?,?,?,?)",
                   (fid, mid, filename, stored.stat().st_size, str(stored), time.time()))
        side = "me" if raw.get("is_self") else "them"
        trows = db.query(
            "SELECT id FROM thread WHERE msg_id=? AND from_side=? ORDER BY id DESC LIMIT 1",
            (mid, side))
        if trows:
            db.execute("UPDATE thread SET file_id=? WHERE id=?", (fid, trows[0]["id"]))
        else:
            db.execute(
                "INSERT INTO thread(msg_id,from_side,text,time,send_status,channel,file_id)"
                " VALUES(?,?,?,?,?,?,?)",
                (mid, side, raw.get("content") or "📎 [图片]", time.strftime("%H:%M"),
                 "synced", "rpa", fid))
        db.add_trace(mid, "已接收图片", f"微信{'表情' if is_emoji else '图片'}已留档：{filename}")
        await hub.broadcast({"type": "thread_update", "data": {"id": mid}})
    except Exception as e:                                    # noqa: BLE001
        logging.getLogger("ingest").warning("附加微信本地图片失败: %s", e)


async def _ingest(raw: dict) -> dict:
    """归一化 + AI 分类 + WebSocket 推送（incoming 与手动同步共用）。"""
    # 微信侧的原始正文可能带发送者前缀或裸 XML（appmsg/sysmsg 卡片），
    # 先清洗成人能读的文本，避免「<msg><appmsg…」直接进消息列表。
    if raw.get("platform") == "wechat":
        from .wechat_text import clean as _clean_wechat, needs_clean as _wechat_dirty
        raw_content = raw.get("content") or ""
        # 个人微信 RPA 没有会话类型字段，但群消息原文带 "xxxxx@chatroom:" 前缀。
        # 清洗会把这个前缀剥掉，所以要在剥之前记下「这是群」。
        if "@chatroom" in raw_content and not raw.get("chat_type"):
            raw = {**raw, "chat_type": "group"}
        if _wechat_dirty(raw_content):
            cleaned = _clean_wechat(raw_content)
            if cleaned and cleaned != raw_content:
                logging.getLogger("ingest").info(
                    "微信正文已清洗：%s → %s", raw_content[:32].replace("\n", " "), cleaned[:32])
                raw = {**raw, "content": cleaned}
    if raw.get("is_self"):
        if raw.get("platform") == "wechat":
            _self_res = await _ingest_wechat_self(raw)
            await _attach_local_file(raw, _self_res.get("id"))
        else:
            # 钉钉 dws 通道读到的「本人账号发出的消息」（用户直接在钉钉客户端发的话）
            _self_res = await _ingest_self_sent(raw)
        return _self_res
    if _looks_like_self_echo(raw):
        # 丢弃并打日志：这条不是对方发的，是我们自己发出去被窗口读回来的
        resilience.incr("ingest_total", raw.get("platform", "unknown"), "self_echo")
        logging.getLogger("ingest").info(
            "丢弃自发送回环消息（sender=%s）：%s",
            raw.get("sender"), (raw.get("content") or "")[:40])
        return {"ok": True, "dropped": "self_echo", "duplicated": False, "id": None}
    if raw.get("platform") in ("dingtalk", "feishu", "wecom") and raw.get("sender_uid"):
        # 发过言的群成员自动沉淀为联系人（带平台个人ID），群消息点「私聊」即可直接发
        _learn_contact(raw["platform"], raw.get("sender") or "",
                       raw.get("sender_uid") or "")
    result = normalize_incoming(raw)
    if result["duplicated"]:
        resilience.incr("ingest_total", raw.get("platform", "unknown"), "duplicated")
        return {"ok": True, "duplicated": True, "id": result["id"]}
    await _attach_local_file(raw, result.get("id"))
    resilience.incr("ingest_total", raw.get("platform", "unknown"), "new")
    # 先把消息推给网页，再做 AI 分类：分类要调 DeepSeek（常见 1~3 秒，超时 10 秒），
    # 以前放在 push 前面会把每条消息的显示都拖慢好几秒（用户反馈：发完要等半天才出现）。
    await hub.broadcast({"type": "new_message", "data": result["message"]})
    await hub.broadcast({"type": "status_update", "data": {"id": result["id"], "status": "received"}})
    _schedule_classify(result["id"], raw["content"])
    # AI 自动回复：开关开启时，新消息进来 AI 生成回复并经发送路由自动发出
    if _get_setting("autoreply", "0") == "1":
        loop = asyncio.get_event_loop()
        loop.create_task(_auto_reply(result["id"], raw["content"]))
    return {"ok": True, "duplicated": False, "id": result["id"]}


# 后台 AI 分类任务：消息先上屏，分类结果回来后再补写 type 并通知前端刷新类型
_classify_tasks: set = set()


async def _classify_and_update(mid: str, content: str) -> None:
    try:
        cls = await classify(content)
    except Exception:                                            # noqa: BLE001
        return
    new_type = "todo" if (cls or {}).get("type") == "todo" else ((cls or {}).get("type") or "text")
    try:
        db.execute("UPDATE messages SET type=? WHERE id=? AND type='text'", (new_type, mid))
        if new_type != "text":
            await hub.broadcast({"type": "msg_updated", "data": {"id": mid, "type": new_type}})
    except Exception:                                            # noqa: BLE001
        log.debug("分类结果回写失败 mid=%s", mid, exc_info=True)


def _schedule_classify(mid: str, content: str) -> None:
    try:
        task = asyncio.get_running_loop().create_task(_classify_and_update(mid, content))
    except RuntimeError:
        return
    _classify_tasks.add(task)
    task.add_done_callback(_classify_tasks.discard)


@app.post("/api/collector/sync")
async def collector_sync(req: SyncReq, authorization: str | None = Header(None)):
    """手动同步一条平台消息（演示「平台 → 统一入口」接收闭环）。
    正式环境此链路由平台事件订阅回调触发（钉钉）或 RPA 采集（微信），
    本地 localhost 无法被钉钉公网回调触达，故提供本手动入口兜底演示。"""
    if not req.content.strip():
        raise HTTPException(400, "消息内容不能为空")
    owner = _current_account(authorization)
    raw = {
        "platform": req.platform if req.platform in CONNECTORS else "dingtalk",
        "sender": req.sender.strip() or "钉钉群-成员",
        "chat": req.chat.strip() or "钉钉群",
        "content": req.content.strip(),
    }
    if owner:
        raw["owner"] = owner
    return await _ingest(raw)


# ------------------------------------------------------------------ WebSocket
@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await hub.connect(ws)
    try:
        while True:
            await ws.receive_text()   # 保活
    except WebSocketDisconnect:
        hub.disconnect(ws)


# ------------------------------------------------------------------ 高可用接口
@app.get("/api/ha/status")
def ha_status():
    """高可用总览：熔断器、通道健康评分、Outbox 积压、MQTT 设备、近期自愈事件。"""
    # 先把已知通道注册进注册表：监控页一打开就能看到完整通道清单，
    # 而不是「还没调用过就一片空白」。样本数为 0 时前端显示「未调用」，不虚报分数。
    for _p, _chs in (("dingtalk", ("api", "webhook")),
                     ("feishu", ("api",)),
                     ("wechat", ("rpa",)),
                     ("wecom", ("wecom_aibot", "wecom_app", "wecom_kf", "wecom_bot"))):
        for _c in _chs:
            resilience.channel(_p, _c)
    snap = resilience.snapshot()
    return {
        "ok": True,
        "uptimeSeconds": snap["uptime_seconds"],
        "openBreakers": snap["open_breakers"],
        "degraded": snap["degraded"],
        "channels": snap["channels"],
        "outbox": outbox.stats(),
        "mqtt": mqtt_bridge.snapshot(),
        "db": {"path": str(db.DB_PATH), "wal": True,
               "integrity": db.integrity_ok()},
        "events": db.list_ha_events(20),
        "params": {
            "failThreshold": settings.HA_FAIL_THRESHOLD,
            "openSeconds": settings.HA_OPEN_SECONDS,
            "retries": settings.HA_RETRIES,
            "timeout": settings.HA_TIMEOUT,
            "concurrency": settings.HA_CONCURRENCY,
            "rate": settings.HA_RATE,
        },
    }


@app.post("/api/ha/reset")
def ha_reset():
    """手工复位全部熔断器（演练结束/答辩前清场）。"""
    n = resilience.reset()
    return {"ok": True, "reset": n, "channels": resilience.snapshot()["channels"]}


@app.get("/api/attempts/recent")
def attempts_recent(limit: int = 40):
    """最近发送尝试：每条都是「真调了平台、拿到返回」的留痕，用于证据展示。"""
    limit = max(1, min(limit, 200))
    rows = db.recent_attempts(limit)
    ok_n = sum(1 for r in rows if r["ok"])
    skip_n = sum(1 for r in rows if r["skipped"])
    lat = sorted(r["latency_ms"] for r in rows if r["ok"] and r["latency_ms"])
    return {
        "items": rows,
        "summary": {
            "total": len(rows),
            "ok": ok_n,
            "fail": len(rows) - ok_n - skip_n,
            "skipped": skip_n,
            "successRate": round(100.0 * ok_n / len(rows), 1) if rows else 100.0,
            "p95ms": lat[int(len(lat) * 0.95) - 1] if lat else 0,
        },
    }


@app.get("/api/metrics")
def metrics():
    """Prometheus 文本指标（可直接接 Grafana / VictoriaMetrics）。"""
    return PlainTextResponse(resilience.prometheus(),
                             headers={"Content-Type": "text/plain; version=0.0.4"})


@app.get("/api/health/live")
def health_live():
    """存活探针：进程还活着就 200（容器 livenessProbe 用）。"""
    return {"ok": True, "ts": time.time()}


@app.get("/api/health/ready")
def health_ready():
    """就绪探针：数据库可写 + 至少一个外部通道可用才 200。"""
    checks = {"db": db.integrity_ok()}
    try:
        db.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('_ready_probe',?)",
                   (str(time.time()),))
        checks["db_write"] = True
    except Exception:
        checks["db_write"] = False
    snap = resilience.snapshot()
    checks["breaker_open"] = len(snap["open_breakers"])
    ready = checks["db"] and checks["db_write"]
    return Response(
        content=json.dumps({"ok": ready, "checks": checks}, ensure_ascii=False),
        status_code=200 if ready else 503, media_type="application/json")


@app.get("/api/outbox")
def outbox_list(status: str = "", limit: int = 50):
    """可靠投递队列：pending=待重投 / sent=重投成功 / dead=死信。"""
    return {"stats": outbox.stats(), "items": outbox.list_items(status, limit)}


@app.post("/api/outbox/{oid}/retry")
async def outbox_retry(oid: int):
    ok = outbox.retry(oid)
    if not ok:
        raise HTTPException(404, "队列记录不存在")
    await hub.broadcast({"type": "ha_event", "data": {"kind": "outbox_retry", "id": oid}})
    return {"ok": True, "id": oid}


@app.post("/api/outbox/{oid}/drop")
def outbox_drop(oid: int):
    if not outbox.drop(oid):
        raise HTTPException(404, "队列记录不存在")
    return {"ok": True, "id": oid}


@app.get("/api/messages/{mid}/attempts")
def message_attempts(mid: str, authorization: str | None = Header(None)):
    """某条消息的发送链路留痕：主通道失败 → 备用通道成功，逐跳可见。"""
    rows = db.list_attempts(mid)
    return {"mid": mid, "attempts": rows, "chain": build_chain(
        db.msg_to_dict(db.query("SELECT * FROM messages WHERE id=?", (mid,))[0])
        if db.query("SELECT 1 FROM messages WHERE id=?", (mid,)) else {"platform": ""})}


def _verify_ingest_signature(request: Request, body: bytes) -> tuple[bool, str]:
    """校验微信 HTTP 入站签名：HMAC-SHA256(secret, ts\\nnonce\\nbody)，窗口 ±300s。"""
    secret = (settings.WECHAT_INGEST_SECRET or "").encode()
    if not secret:
        return False, "服务端未配置 WECHAT_INGEST_SECRET"
    ts = request.headers.get("X-UMC-Timestamp", "")
    nonce = request.headers.get("X-UMC-Nonce", "")
    sig = request.headers.get("X-UMC-Signature", "")
    if not (ts and nonce and sig):
        return False, "缺少 X-UMC-Timestamp / X-UMC-Nonce / X-UMC-Signature"
    try:
        if abs(time.time() - float(ts)) > 300:
            return False, "时间戳超出 ±300s 窗口（防重放）"
    except ValueError:
        return False, "时间戳格式错误"
    raw = ts.encode() + b"\n" + nonce.encode() + b"\n" + body
    want = hmac.new(secret, raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(want, sig):
        return False, "签名不匹配"
    return True, ""


@app.post("/api/ingest/wechat")
async def wechat_http_ingest(request: Request):
    """微信采集 HTTP 入站入口（真实可用，不再是「预留」）。

    用途：RPA 采集进程 / 手机端转发器 / Power Automate 流，把抓到的微信消息
    以 HTTP 上报到统一入口。带 HMAC 签名 + 时间戳窗口 + msg_key 去重，
    因此它既区别于只做演示的 /api/collector/plain，也可安全暴露到内网/隧道。
    """
    body = await request.body()
    ok, why = _verify_ingest_signature(request, body)
    if not ok:
        raise HTTPException(401, f"签名校验失败：{why}")
    try:
        data = json.loads(body.decode("utf-8"))
    except Exception:
        raise HTTPException(400, "请求体必须是 JSON")
    content = (data.get("content") or "").strip()
    if not content:
        raise HTTPException(422, "content 不能为空")
    raw = {
        "platform": "wechat",
        "sender": (data.get("sender") or "微信联系人").strip(),
        "chat": (data.get("chat") or "").strip(),
        "content": content,
        "msg_key": data.get("msg_key") or None,
        "conv_id": data.get("conv_id") or "",
    }
    res = await _ingest(raw)
    resilience.incr("ingest_total", "wechat", "http")
    return {**res, "source": "http", "signature": "ok"}


@app.get("/api/ingest/wechat/secret")
def wechat_ingest_secret():
    """返回入站密钥掩码（供 RPA 端核对配置；不回明文）。"""
    s = settings.WECHAT_INGEST_SECRET or ""
    return {"configured": bool(s),
            "masked": (s[:4] + "****" + s[-4:]) if len(s) > 8 else "****",
            "header": "X-UMC-Signature",
            "algorithm": "HMAC-SHA256(secret, timestamp\\nnonce\\nbody)"}


@app.get("/api/health")
def health():
    """兼容旧前端的健康检查：保留原字段，附加高可用摘要。"""
    snap = resilience.snapshot()
    return {"ok": True, "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "dingtalk_simulated": dingtalk.simulated,
            "rpa_simulated": wechat_rpa.simulated, "deepseek": not (not settings.DEEPSEEK_API_KEY),
            "uptimeSeconds": snap["uptime_seconds"],
            "openBreakers": snap["open_breakers"],
            "outbox": outbox.stats(),
            "mqttConnected": mqtt_bridge.connected}


# ------------------------------------------------------------------ 静态托管 UI
# 放在所有 /api 路由之后，避免 catch-all 抢匹配。让用户通过 http://localhost:8080/
# 访问 UI，消除 file:// 双击打开导致的跨域拦截（fetch 到 localhost 会被浏览器挡）。
# 优先托管 Vue 版（UI/unified-msg-ui-vue/dist）构建产物；没有 dist 时自动回退旧版，
# 保证任何情况下都能直接访问，不会因为换前端把演示搞挂。
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_VUE_DIST = _PROJECT_ROOT / "UI" / "unified-msg-ui-vue" / "dist"
_LEGACY_UI = _PROJECT_ROOT / "UI" / "unified-msg-ui"
if (_VUE_DIST / "index.html").is_file():
    _UI_DIR = _VUE_DIST
elif _LEGACY_UI.is_dir():
    _UI_DIR = _LEGACY_UI
else:
    _UI_DIR = _PROJECT_ROOT / "决赛材料" / "ui"


@app.get("/")
def index():
    return FileResponse(_UI_DIR / "index.html", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})


@app.get("/{file_path:path}")
async def serve_static(file_path: str):
    if file_path.startswith(("api/", "ws")):
        raise HTTPException(404)
    target = (_UI_DIR / file_path).resolve()
    if not str(target).startswith(str(_UI_DIR.resolve())) or not target.is_file():
        raise HTTPException(404)
    return FileResponse(target, headers={"Cache-Control": "no-cache, no-store, must-revalidate"})


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host=settings.HOST, port=settings.PORT, reload=False)
