"""wecom_app_connector.py — 企业微信「自建应用」通道（层次③：对通讯录成员一对一收发）

与 wecom_kf_connector 的分工：
  · wecom_kf_connector  微信客服 API  → 对外部「个人微信用户」收发（客户场景）
  · wecom_app_connector 自建应用 API  → 对本企业「通讯录成员」收发（同事场景，层次③）

三个能力：
  1. 通讯录：department/list + user/list → 拿到 userid（发送时的必需参数）
  2. 发送：  message/send（agentid + touser=userid）→ 发到成员的企业微信「统一消息中心」应用
  3. 接收：  「接收消息服务器URL」回调推来的成员回复，解析后入统一消息中心

前置条件（企业微信后台）：
  · 企业可信IP：把本机公网出口 IP 加进去，否则通讯录/发送全部返回 60020
  · 接收消息服务器URL：需公网可达地址（本机可用内网穿透），配好才能接收成员回复
"""
from __future__ import annotations

import logging
import threading
import time
import xml.etree.ElementTree as ET

import httpx

from .config import settings

log = logging.getLogger("wecom-app")

_BASE = "https://qyapi.weixin.qq.com/cgi-bin"

# access_token 缓存（应用 Secret 换的 token，与客服 Secret 的 token 不通用）
_token_cache: dict = {"value": "", "expire_at": 0.0}
_token_lock = threading.Lock()

# 通讯录缓存（企业微信有调用频率限制，缓存 5 分钟）
_contact_cache: dict = {"at": 0.0, "items": []}
_CACHE_TTL = 300.0

# 最近一次调用失败的原因（给前端展示：例如 60020 时带上本机出口 IP）
_last_error = ""


def last_error() -> str:
    return _last_error


def _set_error(msg: str) -> None:
    global _last_error
    _last_error = msg


def _record_api_error(api: str, data: dict) -> None:
    """把企微接口错误转成可执行提示，60020 时提取「from ip」方便直接加可信 IP。"""
    code = data.get("errcode")
    errmsg = data.get("errmsg") or ""
    if code == 60020:
        import re
        m = re.search(r"from ip:\s*([0-9.]+)", errmsg)
        ip = m.group(1) if m else ""
        _set_error(
            "企业微信拒绝访问（errcode 60020）：本机出口 IP "
            + (ip or "未知")
            + " 不在「企业可信IP」列表。\n"
              "去 企业微信管理后台 → 应用管理 → 自建应用（AgentId="
            + str(_agent_id())
            + "）→ 企业可信IP → 填入 "
            + (ip or "本机公网IP")
            + " 并保存后再点刷新。"
        )
    elif code == 60011:
        _set_error("企业微信无权限查看该成员（errcode 60011）：去自建应用「可见范围」把对应部门/成员加进去")
    else:
        _set_error(f"企业微信 {api} 失败：errcode={code} {errmsg}")


def _app_secret() -> str:
    """应用 Secret 优先，历史上有人把应用 Secret 填到了 WECOM_KF_SECRET，兜底兼容。"""
    return (getattr(settings, "WECOM_APP_SECRET", "") or "").strip()


def _agent_id() -> int:
    try:
        return int(str(getattr(settings, "WECOM_AGENT_ID", "") or "0").strip() or 0)
    except Exception:
        return 0


def is_configured() -> bool:
    return bool(settings.WECOM_CORP_ID and _app_secret() and _agent_id())


def reload_credentials() -> None:
    """界面改了 Secret/AgentId 后清缓存，下一次调用立即生效。"""
    with _token_lock:
        _token_cache["value"] = ""
        _token_cache["expire_at"] = 0.0
    _contact_cache["at"] = 0.0
    _contact_cache["items"] = []
    log.info("企业微信自建应用凭据已重载（agentid=%s）", _agent_id())


# ------------------------------------------------------------------ token
async def _get_token(force: bool = False) -> str:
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
                "corpsecret": _app_secret(),
            })
            data = r.json()
    except Exception as e:
        log.warning("获取应用 access_token 异常: %s", e)
        return ""
    if data.get("errcode") != 0:
        log.warning("获取应用 access_token 失败: %s", data)
        return ""
    with _token_lock:
        _token_cache["value"] = data["access_token"]
        _token_cache["expire_at"] = now + max(int(data.get("expires_in", 7200)) - 300, 60)
    return data["access_token"]


def _hint(code: int, errmsg: str) -> str:
    return {
        60020: "调用方 IP 不在「企业可信IP」列表，去后台把我的公网 IP 加上",
        60011: "应用没有该成员的可见权限，去后台把发送人加进「可见范围」",
        81013: "userid 全部无效（成员不在应用可见范围，或 userid 写错）",
        40056: "AgentId 无效",
        40014: "access_token 无效，请检查企业ID/应用Secret",
        301002: "无权限操作该成员",
        45009: "接口调用超过频率限制",
    }.get(code, "") or errmsg


# ------------------------------------------------------------------ 通讯录
async def list_users(force: bool = False) -> list[dict]:
    """读取应用可见范围内的成员：[{id, name, dept, platform, title}]"""
    if not is_configured():
        return []
    now = time.time()
    if not force and _contact_cache["items"] and now - _contact_cache["at"] < _CACHE_TTL:
        return _contact_cache["items"]

    token = await _get_token()
    if not token:
        _set_error("获取企业微信应用 access_token 失败，请核对「企业ID」与「应用Secret」")
        return []

    _set_error("")
    depts: list[dict] = []
    try:
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.get(f"{_BASE}/department/list", params={"access_token": token})
            data = r.json()
            if data.get("errcode") == 0:
                depts = data.get("department", []) or []
            else:
                log.warning("department/list 失败: %s", data)
                _record_api_error("department/list", data)
                # 没通讯录权限时退回「按根部门拉成员」试一次
                depts = [{"id": 1, "name": "企业成员"}]
    except Exception as e:
        log.warning("department/list 异常: %s", e)
        depts = [{"id": 1, "name": "企业成员"}]

    dept_name = {d.get("id"): d.get("name", "") for d in depts}
    items: dict[str, dict] = {}
    try:
        async with httpx.AsyncClient(timeout=20) as c:
            for d in depts or [{"id": 1, "name": "企业成员"}]:
                did = d.get("id")
                r = await c.get(f"{_BASE}/user/list",
                                params={"access_token": token, "department_id": did})
                data = r.json()
                if data.get("errcode") != 0:
                    log.warning("user/list dept=%s 失败: %s", did, data)
                    if not _last_error:
                        _record_api_error("user/list", data)
                    continue
                for u in data.get("user", []) or []:
                    uid = u.get("userid")
                    if not uid or uid in items:
                        continue
                    # 只保留真人与普通成员，跳过已禁用/机器人
                    if int(u.get("status", 1) or 1) != 1:
                        continue
                    items[uid] = {
                        "id": uid,
                        "name": u.get("name") or uid,
                        "dept": dept_name.get(did, "") or (u.get("department") and
                                                           dept_name.get((u.get("department") or [0])[0], "")) or "",
                        "title": u.get("position") or "",
                        "platform": "wecom",
                    }
    except Exception as e:
        log.warning("user/list 异常: %s", e)

    out = list(items.values())
    if out:
        _contact_cache["at"] = now
        _contact_cache["items"] = out
    return out


# ------------------------------------------------------------------ 发送
async def send_to_user(userid: str, text: str) -> dict:
    """给某个通讯录成员发应用消息（一对一）。"""
    if not is_configured():
        return {"ok": False, "reason": "未配置企业微信 企业ID/应用Secret/AgentId"}
    userid = (userid or "").strip()
    if not userid:
        return {"ok": False, "reason": "缺少 userid，无法定位企业微信成员"}
    token = await _get_token()
    if not token:
        return {"ok": False, "reason": "access_token 获取失败，请核对 企业ID 与 应用Secret"}
    body = {
        "touser": userid,
        "msgtype": "text",
        "agentid": _agent_id(),
        "text": {"content": (text or "")[:2000]},
        "safe": 0,
    }
    try:
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.post(f"{_BASE}/message/send",
                             params={"access_token": token}, json=body)
            data = r.json()
    except Exception as e:
        return {"ok": False, "reason": f"message/send 异常: {e}"}
    code = data.get("errcode")
    if code != 0:
        return {"ok": False, "reason": f"errcode={code} {_hint(code, data.get('errmsg', ''))}"}
    if (data.get("invaliduser") or "").strip():
        return {"ok": False, "reason": f"无效成员：{data.get('invaliduser')}"}
    return {"ok": True, "msgid": data.get("msgid", ""), "reason": ""}


# ------------------------------------------------------------------ 接收（回调明文）
def parse_push(plain_xml: str) -> dict | None:
    """把回调解密后的明文 XML 转成统一消息中心要的结构。

    只处理成员发来的文本/图片等普通消息；事件（关注、进入应用）忽略。
    """
    try:
        root = ET.fromstring(plain_xml)
    except Exception:
        return None
    msg_type = (root.findtext("MsgType") or "").lower()
    if msg_type in ("event", ""):
        return None
    from_user = root.findtext("FromUserName") or ""
    if not from_user:
        return None
    agent = root.findtext("AgentID") or str(_agent_id())
    content = (root.findtext("Content") or "").strip()
    if not content:
        content = {
            "image": "[图片]", "voice": "[语音]", "video": "[视频]",
            "file": "[文件]", "location": "[位置]", "link": "[链接]",
        }.get(msg_type, f"[{msg_type}]")
    return {
        "userid": from_user,
        "agentid": agent,
        "msg_type": "text" if msg_type == "text" else msg_type,
        "content": content,
        "create_time": int(root.findtext("CreateTime") or 0) or int(time.time()),
        "msg_id": root.findtext("MsgId") or "",
    }


# ------------------------------------------------------------------ 健康检查
async def health_check() -> dict:
    if not is_configured():
        return {"ok": False, "reason": "未配置 企业ID / 应用Secret / AgentId"}
    token = await _get_token()
    if not token:
        return {"ok": False, "reason": "access_token 获取失败，请核对 企业ID 与 应用Secret"}
    users = await list_users(force=True)
    if not users:
        return {"ok": False, "agentid": _agent_id(),
                "reason": "读不到通讯录成员：多为 IP 未加入「企业可信IP」（errcode 60020）"}
    return {"ok": True, "agentid": _agent_id(), "members": len(users),
            "sample": [u["name"] for u in users[:5]]}
