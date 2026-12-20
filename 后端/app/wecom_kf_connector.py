"""wecom_kf_connector.py — 企业微信「微信客服」连接器（双向收发）

为什么走微信客服而不是桌面 RPA：
  1. 企业微信 5.x 界面全自绘，UIA 控件树为空，控件级 RPA 读不到消息；
  2. 键鼠模拟会触发企业微信「设备环境异常」安全验证（实测已复现），答辩有中断风险；
  3. 微信客服 API 支持 kf/sync_msg **主动拉取**，不需要公网回调、不需要内网穿透，
     且是官方唯一能对「外部个人微信用户」收发的通道。

收发模型：
  - 收：后台线程按固定间隔调 kf/sync_msg（cursor 增量），新消息 → 归一化 → 入库 → WS 推送
  - 发：kf/send_msg，需 external_userid + open_kfid
  - 官方限制：客户主动发消息后 48 小时内最多回 5 条；sync_msg 只能取最近 3 天

凭据（管理后台获取）：
  WECOM_CORP_ID     我的企业 → 企业信息 → 企业ID
  WECOM_KF_SECRET   应用管理 → 微信客服 → API → Secret
  WECOM_KF_ID       微信客服 → 账号管理 → 客服账号ID（wk 开头）；留空则自动取第一个
"""
from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path

import httpx

from .config import settings

log = logging.getLogger("wecom-kf-connector")

_BASE = "https://qyapi.weixin.qq.com/cgi-bin"

# 外部注入：收到客户消息时的处理函数（main.py 启动时设置）
_on_message = None

# 运行状态
_thread: threading.Thread | None = None
_stop_event = threading.Event()
_running = False

# access_token 缓存（官方有效期 7200s，提前 5 分钟刷新）
_token_cache: dict = {"value": "", "expire_at": 0.0}
_token_lock = threading.Lock()

# cursor 持久化（进程重启后继续增量拉取，避免重复入库）
_STATE_FILE = Path(__file__).resolve().parent.parent / ".wecom_kf_state.json"

POLL_INTERVAL = 8.0     # 秒；sync_msg 不带 token 时有严格频率限制，不宜过快


def is_configured() -> bool:
    return bool(settings.WECOM_CORP_ID and settings.WECOM_KF_SECRET)


def set_message_handler(fn) -> None:
    global _on_message
    _on_message = fn


# ------------------------------------------------------------------ token
async def _get_token(force: bool = False) -> str:
    """获取并缓存企业微信 access_token。"""
    now = time.time()
    with _token_lock:
        if not force and _token_cache["value"] and now < _token_cache["expire_at"]:
            return _token_cache["value"]
    if not is_configured():
        return ""
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(f"{_BASE}/gettoken", params={
                "corpid": settings.WECOM_CORP_ID,
                "corpsecret": settings.WECOM_KF_SECRET,
            })
            data = r.json()
    except Exception as e:
        log.warning("获取 access_token 异常: %s", e)
        return ""
    if data.get("errcode") != 0:
        log.warning("获取 access_token 失败: %s", data)
        return ""
    with _token_lock:
        _token_cache["value"] = data["access_token"]
        _token_cache["expire_at"] = now + max(int(data.get("expires_in", 7200)) - 300, 60)
    return data["access_token"]


# ------------------------------------------------------------------ 客服账号
async def list_accounts() -> list[dict]:
    """列出可用的微信客服账号（kf/account/list）。"""
    token = await _get_token()
    if not token:
        return []
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.post(f"{_BASE}/kf/account/list",
                             params={"access_token": token},
                             json={"offset": 0, "limit": 100})
            data = r.json()
    except Exception as e:
        log.warning("拉取客服账号异常: %s", e)
        return []
    if data.get("errcode") != 0:
        log.warning("拉取客服账号失败: %s", data)
        return []
    return data.get("account_list", []) or []


async def resolve_kfid() -> str:
    """确定要使用的客服账号 ID：配置优先，否则取第一个。"""
    if settings.WECOM_KF_ID:
        return settings.WECOM_KF_ID
    accounts = await list_accounts()
    for a in accounts:
        kfid = a.get("open_kfid") or a.get("open_kf_id")
        if kfid:
            return kfid
    return ""


# ------------------------------------------------------------------ cursor 持久化
def _load_cursor() -> str:
    try:
        if _STATE_FILE.exists():
            data = json.loads(_STATE_FILE.read_text(encoding="utf-8"))
            return data.get("cursor", "") or ""
    except Exception:
        pass
    return ""


def _save_cursor(cursor: str) -> None:
    try:
        _STATE_FILE.write_text(json.dumps({"cursor": cursor}, ensure_ascii=False),
                               encoding="utf-8")
    except Exception as e:
        log.warning("写入 cursor 失败: %s", e)


# ------------------------------------------------------------------ 拉取消息
def _extract_content(msg: dict) -> tuple[str, str]:
    """把 sync_msg 的消息体转成 (文本内容, 统一类型)。"""
    mt = msg.get("msgtype", "text")
    if mt == "text":
        return (msg.get("text", {}) or {}).get("content", ""), "text"
    if mt == "image":
        return "[图片]", "image"
    if mt == "voice":
        return "[语音]", "voice"
    if mt == "video":
        return "[视频]", "video"
    if mt == "file":
        return "[文件]", "file"
    if mt == "location":
        loc = msg.get("location", {}) or {}
        return f"[位置] {loc.get('name', '')} {loc.get('address', '')}".strip(), "text"
    if mt == "link":
        lk = msg.get("link", {}) or {}
        return f"[链接] {lk.get('title', '')} {lk.get('url', '')}".strip(), "link"
    if mt == "event":
        ev = msg.get("event", {}) or {}
        return f"[事件] {ev.get('event_type', '')}".strip(), "event"
    return f"[{mt}]", mt


async def sync_once(open_kfid: str, cursor: str = "") -> tuple[list[dict], str]:
    """拉取一批新消息，返回 (归一化消息列表, 新的 cursor)。"""
    token = await _get_token()
    if not token:
        return [], cursor
    body: dict = {"limit": 1000, "open_kfid": open_kfid}
    if cursor:
        body["cursor"] = cursor
    try:
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.post(f"{_BASE}/kf/sync_msg",
                             params={"access_token": token}, json=body)
            data = r.json()
    except Exception as e:
        log.warning("sync_msg 异常: %s", e)
        return [], cursor
    if data.get("errcode") != 0:
        log.warning("sync_msg 失败: %s", data)
        return [], cursor

    out = []
    for m in data.get("msg_list", []) or []:
        # origin: 3=微信客户 4=系统事件 5=接待人员在企业微信客户端发出
        if m.get("origin") != 3:
            continue
        content, mtype = _extract_content(m)
        if not content:
            continue
        out.append({
            "msg_key": m.get("msgid", ""),
            "external_userid": m.get("external_userid", ""),
            "open_kfid": m.get("open_kfid", open_kfid),
            "send_time": m.get("send_time", 0),
            "content": content,
            "msg_type": mtype,
        })
    return out, data.get("next_cursor", cursor) or cursor


# ------------------------------------------------------------------ 发送消息
async def send_text(external_userid: str, content: str, open_kfid: str = "") -> tuple[bool, str]:
    """给微信客户发文本。返回 (是否成功, 失败原因)。"""
    token = await _get_token()
    if not token:
        return False, "未配置企业微信凭据或 access_token 获取失败"
    kfid = open_kfid or await resolve_kfid()
    if not kfid:
        return False, "未找到可用的微信客服账号（open_kfid）"
    if not external_userid:
        return False, "缺少 external_userid，无法定位微信客户"
    try:
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.post(f"{_BASE}/kf/send_msg",
                             params={"access_token": token},
                             json={
                                 "touser": external_userid,
                                 "open_kfid": kfid,
                                 "msgtype": "text",
                                 "text": {"content": content[:2048]},
                             })
            data = r.json()
    except Exception as e:
        return False, f"send_msg 异常: {e}"
    if data.get("errcode") != 0:
        code = data.get("errcode")
        hint = {
            95001: "会话已过期（客户 48 小时内未发消息）",
            45015: "超出 48 小时会话窗口或发送条数上限",
            40003: "external_userid 无效",
            60020: "调用方 IP 不在可信 IP 列表",
        }.get(code, "")
        return False, f"errcode={code} {data.get('errmsg', '')} {hint}".strip()
    return True, ""


# ------------------------------------------------------------------ 长驻轮询线程
def _poll_worker() -> None:
    """后台线程：定期 sync_msg，把新消息交给注入的 handler。"""
    global _running
    import asyncio

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    cursor = _load_cursor()
    kfid = ""
    log.info("微信客服连接器已启动，cursor=%s", cursor or "(空)")

    while not _stop_event.is_set():
        try:
            if not kfid:
                kfid = loop.run_until_complete(resolve_kfid())
                if not kfid:
                    log.warning("未获取到 open_kfid，10 秒后重试")
                    _stop_event.wait(10)
                    continue
                log.info("使用客服账号 open_kfid=%s", kfid)

            msgs, new_cursor = loop.run_until_complete(sync_once(kfid, cursor))
            if new_cursor and new_cursor != cursor:
                cursor = new_cursor
                _save_cursor(cursor)

            for m in msgs:
                try:
                    if _on_message:
                        _on_message(m)
                    log.info("收到微信客户消息 %s: %s", m["external_userid"][:8], m["content"][:30])
                except Exception as e:
                    log.exception("处理微信客服消息失败: %s", e)
        except Exception as e:
            log.exception("轮询异常: %s", e)

        _stop_event.wait(POLL_INTERVAL)

    loop.close()
    _running = False
    log.info("微信客服连接器已停止")


def start() -> bool:
    """启动轮询线程。返回是否成功启动。"""
    global _thread, _running
    if not is_configured():
        log.warning("未配置 WECOM_CORP_ID / WECOM_KF_SECRET，无法启动")
        return False
    if _running and _thread and _thread.is_alive():
        return True
    _stop_event.clear()
    _thread = threading.Thread(target=_poll_worker, name="wecom-kf-poll", daemon=True)
    _thread.start()
    _running = True
    return True


def stop() -> bool:
    """停止轮询线程。"""
    global _running
    if not _running:
        return True
    _stop_event.set()
    if _thread:
        _thread.join(timeout=5)
    _running = False
    return True


def is_running() -> bool:
    return bool(_running and _thread and _thread.is_alive())


# ------------------------------------------------------------------ 健康检查
async def health_check() -> dict:
    if not is_configured():
        return {"ok": True, "simulated": True,
                "reason": "未配置企业微信凭据（WECOM_CORP_ID / WECOM_KF_SECRET）"}
    token = await _get_token()
    if not token:
        return {"ok": False, "reason": "access_token 获取失败，请核对企业ID与微信客服Secret"}
    accounts = await list_accounts()
    if not accounts:
        return {"ok": False, "reason": "无法读取客服账号，请确认已开启「微信客服-API」并配置「通过API管理账号」"}
    kfid = settings.WECOM_KF_ID or (accounts[0].get("open_kfid") or "")
    return {"ok": True, "simulated": False, "kfid": kfid,
            "accounts": [{"open_kfid": a.get("open_kfid"), "name": a.get("name")} for a in accounts]}
