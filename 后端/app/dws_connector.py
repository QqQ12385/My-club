"""dws_connector.py — 钉钉官方 dws CLI 接入（以「本人 OAuth 身份」读全群消息 / 回复 / 私聊）

背景
----
钉钉企业内部应用机器人（Stream 模式）官方只推送「@机器人」的群消息和单聊消息，
群里不 @ 机器人的普通聊天机器人看不到，也没有权限开关能打开。

钉钉官方 `dws`（DingTalk Workspace CLI）以用户本人 OAuth 身份访问钉钉：
  · 可以读取本人所在群的全部消息（含不 @ 任何人的普通发言）
  · 可以列群成员、按成员私聊
  · 可以以本人身份在群里回复（引用 + 真 @ 成员）、私聊群成员
  · 可以撤回本人发出的消息

本模块职责
----------
1. 定位并调用本机 D:\\dws 下的 dws CLI（node bin/dws.js）
2. 只读：我的群列表、群成员、群消息（增量轮询）
3. 写入：以本人身份群聊引用回复、单聊成员、撤回本人消息
4. 后台轮询器：把本人所在群的全部新消息入库到统一消息中心

编码约定
--------
入站消息 conv_id 加前缀，和机器人 Stream 会话区分：
    dws:g:<openConversationId>   群聊（本人身份通道）
    dws:u:<openDingTalkId>       单聊（本人身份通道）
发送路由看到 dws: 前缀 → 走本模块本人身份发送；普通 conv_id 仍走机器人 API。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable

from .config import settings

log = logging.getLogger("dws")

PREFIX_GROUP = "dws:g:"
PREFIX_P2P = "dws:u:"

_DEFAULT_JS = r"D:\dws\node_modules\dingtalk-workspace-cli\bin\dws.js"
_NODE_CANDIDATES = (
    r"C:\Users\MyComputer\.workbuddy\binaries\node\versions\22.22.2-3\node.exe",
)
_UPLOAD_DIR = Path(__file__).resolve().parent / "uploads"


# ==================================================================== CLI 调用
def _node_exe() -> str:
    cand = (getattr(settings, "DWS_NODE", "") or "").strip()
    if cand and Path(cand).is_file():
        return cand
    w = shutil.which("node")
    if w:
        return w
    for p in _NODE_CANDIDATES:
        if Path(p).is_file():
            return p
    return "node"


def _cli_js() -> str:
    return (getattr(settings, "DWS_CLI_JS", "") or _DEFAULT_JS).strip()


def is_available() -> bool:
    """本机 dws CLI + node 是否可执行（只看文件存在，不联网）。"""
    js = Path(_cli_js())
    if not js.is_file():
        return False
    node = _node_exe()
    return Path(node).is_file() or bool(shutil.which(node))


def is_enabled() -> bool:
    flag = str(getattr(settings, "DWS_ENABLED", "1")).strip().lower()
    return flag in ("1", "true", "yes", "on") and is_available()


def _parse_json(text: str) -> dict | None:
    """CLI 输出可能夹带提示行，容错解析出 JSON 对象。"""
    text = (text or "").strip()
    if not text:
        return None
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else {"items": obj}
    except Exception:                                            # noqa: BLE001
        pass
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        try:
            obj = json.loads(text[start:end + 1])
            return obj if isinstance(obj, dict) else {"items": obj}
        except Exception:                                        # noqa: BLE001
            pass
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except Exception:                                    # noqa: BLE001
                continue
    return None


async def run_cli(args: list[str], timeout: float = 40.0) -> dict:
    """执行一次 dws 命令，返回 {ok, data, error, raw}；任何异常都不会外抛。"""
    if not is_available():
        return {"ok": False, "data": None,
                "error": f"dws 不可用：找不到 {_cli_js()} 或 node", "raw": ""}
    cmd = [_node_exe(), _cli_js(), *args]
    if "-f" not in args and "--format" not in args:
        cmd += ["-f", "json"]
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(Path(_cli_js()).parent.parent),   # 工作目录放在 dws 包内，避免污染项目
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except Exception:                                    # noqa: BLE001
                pass
            return {"ok": False, "data": None, "error": f"dws 命令超时（{timeout:.0f}s）", "raw": ""}
    except Exception as e:                                       # noqa: BLE001
        return {"ok": False, "data": None, "error": f"dws 启动失败：{e}", "raw": ""}

    stdout = (out or b"").decode("utf-8", "replace").strip()
    stderr = (err or b"").decode("utf-8", "replace").strip()
    data = _parse_json(stdout)
    rc = proc.returncode or 0
    if rc == 0 and data is not None:
        if data.get("success") is False or data.get("ok") is False:
            return {"ok": False, "data": data,
                    "error": _err_text(data) or stderr or "dws 返回失败", "raw": stdout}
        return {"ok": True, "data": data, "error": "", "raw": stdout}

    # 失败时 CLI 也可能把错误 JSON 打在 stdout 或 stderr
    err_obj = data or _parse_json(stderr)
    reason = _err_text(err_obj) if err_obj else ""
    if not reason:
        line = (stderr or stdout).strip().splitlines()[-1] if (stderr or stdout).strip() else ""
        reason = line or f"dws 退出码 {rc}"
    return {"ok": False, "data": data, "error": reason[:500], "raw": stdout or stderr}


def _err_text(obj: Any) -> str:
    if not isinstance(obj, dict):
        return str(obj or "")
    for key in ("message", "error", "reason", "msg"):
        v = obj.get(key)
        if isinstance(v, str) and v.strip():
            return v.strip()
        if isinstance(v, dict):
            inner = _err_text(v)
            if inner:
                return inner
    return ""


def _first(d: Any, *keys: str) -> Any:
    """按顺序取第一个非空字段（兼容 CLI 不同版本的字段名）。"""
    if not isinstance(d, dict):
        return None
    for k in keys:
        if k in d:
            v = d[k]
            if v not in (None, "", [], {}):
                return v
    return None


def _as_int(v: Any) -> int | None:
    try:
        n = int(float(v))
        return n if n > 0 else None
    except Exception:                                            # noqa: BLE001
        return None


# ==================================================================== 授权状态
_auth_cache: dict[str, Any] = {"ts": 0.0, "data": None}


async def auth_status(force: bool = False) -> dict:
    """查询 dws 是否已用本人钉钉授权（缓存 30s）。"""
    if (not force and _auth_cache["data"] is not None
            and time.time() - _auth_cache["ts"] < 30):
        return _auth_cache["data"]
    r = await run_cli(["auth", "status"], timeout=20)
    data = r.get("data") or {}
    authed = bool(data.get("authenticated"))
    self_info = _extract_self(data) if authed else {}
    if authed and not self_info.get("openDingTalkId"):
        # auth status 只给 userId/姓名；消息里的 senderId 是 openDingTalkId，
        # 补一次 get-self 拿到它，才能可靠识别「我自己发的消息」。
        try:
            prof = await fetch_self()
            for k in ("userId", "openDingTalkId", "name", "corpId"):
                if prof.get(k):
                    self_info[k] = prof[k]
        except Exception:                                        # noqa: BLE001
            pass
    res = {
        "ok": authed,
        "authenticated": authed,
        "message": (data.get("message") or r.get("error") or "").strip(),
        "self": self_info,
        "raw": data if authed else {},
    }
    _auth_cache.update(ts=time.time(), data=res)
    return res


async def fetch_self() -> dict:
    """读取本人资料：{userId, openDingTalkId, name, corpId}（dws contact user get-self）。"""
    r = await run_cli(["contact", "user", "get-self"], timeout=25)
    data = r.get("data") or {}
    out = {"userId": "", "openDingTalkId": "", "name": "", "corpId": ""}
    items = _first(data, "result", "items", "users")
    if isinstance(items, dict):
        items = [items]
    if not isinstance(items, list) or not items:
        return out
    u = items[0] if isinstance(items[0], dict) else {}
    emp = u.get("orgEmployeeModel") if isinstance(u.get("orgEmployeeModel"), dict) else u
    out["userId"] = str(_first(emp, "userId", "userid", "user_id") or "")
    out["openDingTalkId"] = str(_first(emp, "openDingTalkId", "openDingtalkId", "openId") or "")
    out["name"] = str(emp.get("orgUserName") or _first(emp, "name", "nick") or "")
    out["corpId"] = str(_first(emp, "corpId", "corp_id") or "")
    return out


def _extract_self(data: dict) -> dict:
    """从 auth status 返回里尽量提取本人的 ID / 姓名（字段名随版本兼容）。"""
    out = {"userId": "", "openDingTalkId": "", "name": "", "corpId": ""}
    blob = data
    for key in ("user", "profile", "account", "currentUser", "identity"):
        if isinstance(data.get(key), dict):
            blob = data[key]
            break
    out["userId"] = str(_first(blob, "userId", "userid", "user_id", "staffId",
                               "empId", "uid") or "")
    out["openDingTalkId"] = str(_first(blob, "openDingTalkId", "openDingtalkId",
                                       "openId", "openDingTalkID") or "")
    out["name"] = str(_first(blob, "name", "nick", "nickname", "displayName",
                             "userName", "user_name") or "")
    out["corpId"] = str(_first(blob, "corpId", "corp_id", "corpID", "orgId") or "")
    if not any(out[k] for k in ("userId", "openDingTalkId", "name")):
        # 兜底：在顶层找常见字段（auth status 实测字段为 user_id / user_name / corp_id）
        out["userId"] = str(_first(data, "userId", "userid", "user_id", "staffId") or "")
        out["openDingTalkId"] = str(_first(data, "openDingTalkId", "openDingtalkId", "openId") or "")
        out["name"] = str(_first(data, "userName", "user_name", "nick", "name") or "")
        out["corpId"] = str(_first(data, "corpId", "corp_id") or "")
    return out


# ==================================================================== 群 / 成员
_groups_cache: dict[str, Any] = {"ts": 0.0, "items": []}


async def list_groups(force: bool = False) -> dict:
    """我加入的群列表：{ok, items:[{id,name,memberCount}], error}（缓存 5 分钟）。"""
    ttl = int(getattr(settings, "DWS_GROUP_REFRESH_SECONDS", 300) or 300)
    if not force and _groups_cache["items"] and time.time() - _groups_cache["ts"] < ttl:
        return {"ok": True, "items": _groups_cache["items"], "error": ""}
    r = await run_cli(["chat", "+my-groups", "--page-all", "--page-limit", "100"], timeout=60)
    data = r.get("data") or {}
    raw_list = _first(data, "groups", "items", "conversations", "list")
    if raw_list is None and r.get("ok"):
        raw_list = []
    items: list[dict] = []
    for g in (raw_list or []):
        if not isinstance(g, dict):
            continue
        gtype = str(_first(g, "type", "groupType", "conversationType") or "").upper()
        # 「工作通知:xxx」这类系统会话（UNKNOWN_TYPE）的成员是钉钉内置服务号
        # （智能人事/考勤打卡/客户管理…），不是真人；同步进来会污染通讯录，
        # 这类会话也没有可回复的真人消息，直接跳过。
        if gtype == "UNKNOWN_TYPE":
            continue
        cid = _first(g, "openConversationId", "conversationId", "openConversationID",
                     "openConversationID", "chatId", "id", "cid")
        if not cid:
            continue
        name = str(_first(g, "title", "name", "groupName", "conversationTitle",
                          "nick", "groupTitle") or "钉钉群")
        cnt = _as_int(_first(g, "memberCount", "memberCounts", "userCount",
                             "member_count", "members"))
        items.append({"id": str(cid), "name": name, "memberCount": cnt, "type": gtype})
    if items:
        _groups_cache.update(ts=time.time(), items=items)
    return {"ok": bool(r.get("ok")), "items": items if r.get("ok") else _groups_cache["items"],
            "error": r.get("error", "")}


async def list_members(conv_id: str) -> dict:
    """群成员列表：{ok, items:[{name,userId,openDingTalkId}], error}"""
    r = await run_cli(["chat", "+chat-members-list", "--conversation-id", conv_id,
                       "--page-all", "--page-limit", "50"], timeout=60)
    data = r.get("data") or {}
    users = _first(data, "users", "items")
    if not users:
        users = ((data.get("buckets") or {}).get("users") or {}).get("items")
    out: list[dict] = []
    for u in (users or []):
        if not isinstance(u, dict):
            continue
        name = str(_first(u, "name", "nick", "nickname", "displayName", "userName",
                          "memberNick", "memberEmpName") or "")
        uid = str(_first(u, "userId", "userid", "staffId", "empId") or "")
        odid = str(_first(u, "openDingTalkId", "openDingtalkId", "openId",
                          "openDingTalkID") or "")
        if name and (uid or odid):
            out.append({"name": name, "userId": uid, "openDingTalkId": odid})
    return {"ok": bool(r.get("ok")), "items": out, "error": r.get("error", "")}


# ==================================================================== 消息读取
def _fmt_time(ts: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


def _to_ts(v: Any) -> float | None:
    """把消息时间转成秒级时间戳（兼容毫秒数字 / 秒数字 / 字符串）。"""
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        n = float(v)
        if n > 1e12:          # 毫秒
            n /= 1000.0
        return n if n > 1e9 else None
    s = str(v).strip()
    if s.isdigit():
        return _to_ts(int(s))
    try:
        from datetime import datetime
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except Exception:                                            # noqa: BLE001
        pass
    for fmt, cut in (("%Y-%m-%d %H:%M:%S", 19), ("%Y/%m/%d %H:%M:%S", 19),
                     ("%Y-%m-%d %H:%M", 16), ("%Y-%m-%d", 10)):
        try:
            return time.mktime(time.strptime(s[:cut], fmt))
        except Exception:                                        # noqa: BLE001
            continue
    return None


async def list_messages(conv_id: str, since_ts: float, max_items: int = 300) -> dict:
    """读取指定群从 since_ts 到现在的消息（按时间升序）：{ok, items, error}"""
    args = ["chat", "message", "list", "--conversation-id", conv_id,
            "--time", _fmt_time(since_ts), "--direction", "newer",
            "--page-all", "--page-limit", "20", "--max-items", str(max_items)]
    r = await run_cli(args, timeout=60)
    data = r.get("data") or {}
    msgs = _first(data, "messages", "items", "list")
    if msgs is None and r.get("ok"):
        msgs = []
    items: list[dict] = []
    for m in (msgs or []):
        if not isinstance(m, dict):
            continue
        item = _normalize_dws_message(m, conv_id)
        if item:
            items.append(item)
    items.sort(key=lambda x: x.get("ts") or 0)
    return {"ok": bool(r.get("ok")), "items": items if r.get("ok") else [],
            "error": r.get("error", ""), "raw": data}


def _msg_type(m: dict) -> str:
    v = _first(m, "msgType", "messageType", "type", "msgtype")
    if isinstance(v, (int, float)):
        # 钉钉开放平台 msgType 数字编码（1 文本 2 图片 3 语音 4 视频 5 文件 ...）
        return {1: "text", 2: "picture", 3: "audio", 4: "video", 5: "file"}.get(int(v), str(v))
    return str(v or "").strip().lower()


def _flatten_text(v: Any) -> str:
    """把 text/content 的任意结构（str / dict / list）压成可读文本。"""
    if v is None:
        return ""
    if isinstance(v, str):
        return v.strip()
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, list):
        parts = [_flatten_text(x) for x in v]
        return "\n".join(p for p in parts if p).strip()
    if isinstance(v, dict):
        for k in ("text", "content", "richText", "title", "value", "msg"):
            if k in v:
                t = _flatten_text(v.get(k))
                if t:
                    return t
        parts = [_flatten_text(x) for x in v.values() if isinstance(x, (str, dict, list))]
        return "\n".join(p for p in parts if p).strip()
    return ""


def _extract_media(m: dict) -> dict:
    """从消息里尽量提取媒体信息（mediaId / fileName）。"""
    blob = m
    for key in ("content", "msgContent", "body", "attachment", "file"):
        if isinstance(m.get(key), dict):
            blob = {**m, **m[key]}
            break
    media_id = _first(blob, "mediaId", "mediaID", "media_id", "downloadCode", "pictureDownloadCode")
    # dws chat message list 实测：resourceRefs[].download.arguments.resource-id
    refs = m.get("resourceRefs")
    if not media_id and isinstance(refs, list):
        for ref in refs:
            if not isinstance(ref, dict):
                continue
            dl = ref.get("download") if isinstance(ref.get("download"), dict) else {}
            args = dl.get("arguments") if isinstance(dl.get("arguments"), dict) else {}
            rid = _first(args, "resource-id", "resourceId") or _first(ref, "resourceId", "mediaId", "resource-id")
            if rid:
                media_id = rid
                break
    if not media_id:
        # 图片/富文本正文形如「[图片消息](mediaId=...)」
        content = m.get("content") or m.get("text") or ""
        if isinstance(content, str):
            mm = re.search(r"mediaId=([^)\s]+)", content)
            if mm:
                media_id = mm.group(1)
    filename = _first(blob, "fileName", "filename", "name", "title")
    return {"mediaId": str(media_id or ""), "fileName": str(filename or "")}


def _normalize_dws_message(m: dict, conv_id: str) -> dict | None:
    """dws 原始消息 → 内部结构（按 chat message list 实测字段解析）。"""
    mid = str(_first(m, "messageId", "openMessageId", "msgId", "id", "uuid") or "")
    if not mid:
        return None
    raw_sender = m.get("sender")
    if isinstance(raw_sender, dict):
        sender_name = str(_first(raw_sender, "name", "nick", "nickname", "displayName") or "")
        sender_id0 = str(_first(raw_sender, "userId", "openDingTalkId", "openDingtalkId",
                                "id", "staffId") or "")
    else:
        sender_name = str(raw_sender or "")
        sender_id0 = ""
    if not sender_name:
        sender_name = str(_first(m, "senderName", "senderNick", "sendNick", "nick") or "")
    sender_id = str(_first(m, "senderId", "senderUserId", "senderStaffId",
                           "senderOpenDingTalkId", "fromId", "sender_id") or sender_id0).strip()
    sender_type = str(_first(m, "senderType", "sendType") or "").strip().lower()
    if not sender_name and sender_id:
        sender_name = sender_id

    ts = _to_ts(_first(m, "createTime", "sentTime", "sendTime", "msgTime", "timestamp",
                       "createdAt", "gmtCreate", "time"))
    mtype = _msg_type(m)
    raw_content = _first(m, "text", "content", "msgContent", "body")
    text = _flatten_text(raw_content)
    media = _extract_media(m)

    is_bot = sender_type in ("robot", "bot")
    is_image = mtype in ("picture", "image", "emoji", "emotion", "sticker")
    is_file = mtype in ("file", "document", "attachment")
    if is_image:
        text = "[表情]" if m.get("isEmotion") else "[图片]"
    elif mtype in ("richtext", "rich_text"):
        # 富文本里可能带图片：「[图片消息](mediaId=xx) @某人」
        if media["mediaId"] and "mediaId=" in (text or ""):
            rest = re.sub(r"\[图片消息\]\(mediaId=[^\s)]+\)", "", text).strip()
            text = ("[图片] " + rest).strip()
    elif is_file:
        title = media["fileName"] or "文件"
        if not text or "mediaId=" in text or text.startswith("[文件"):
            text = f"[文件] {title}"
    elif mtype in ("audio", "voice") and not text:
        text = "[语音]"
    elif mtype == "video" and not text:
        text = "[视频]"
    elif mtype == "markdown":
        title = str(m.get("markdownTitle") or "").strip()
        body = text
        if len(body) > 600:
            body = body[:600] + "…"
        text = f"{title}\n{body}".strip() if title and not body.startswith(title) else body
    if not text:
        if media["mediaId"]:
            text = "[图片]" if is_image else f"[文件] {media['fileName'] or ''}".strip()
        else:
            return None
    if len(text) > 2000:
        text = text[:2000] + "…"

    return {
        "id": mid,
        "senderName": sender_name or "钉钉成员",
        "senderId": sender_id,
        "senderType": sender_type,
        "isBot": is_bot,
        "ts": ts or time.time(),
        "text": text,
        "msgType": mtype or "text",
        "mediaId": media["mediaId"],
        "fileName": media["fileName"],
        "isImage": is_image,
        "isEmotion": bool(m.get("isEmotion")),
        "raw": m,
    }


# ==================================================================== 发送 / 撤回
def _extract_message_id(data: dict) -> str:
    if not isinstance(data, dict):
        return ""
    mid = str(_first(data, "openMessageId", "messageId", "msgId") or "")
    if mid:
        return mid
    result = data.get("result") if isinstance(data.get("result"), dict) else {}
    mid = str(_first(result, "openMessageId", "messageId", "msgId") or "")
    if mid:
        return mid
    ref = data.get("messageRef") if isinstance(data.get("messageRef"), dict) else {}
    return str(_first(ref, "openMessageId", "messageId") or "")


def _extract_task_id(data: dict) -> str:
    """dws 发送/引用回复是异步任务：返回 openTaskId，需 query-send-status 换回执。"""
    if not isinstance(data, dict):
        return ""
    tid = str(data.get("openTaskId") or "")
    if not tid:
        result = data.get("result") if isinstance(data.get("result"), dict) else {}
        tid = str(result.get("openTaskId") or "")
    if not tid:
        meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
        op = meta.get("operation") if isinstance(meta.get("operation"), dict) else {}
        tid = str(op.get("id") or "")
    return tid


async def _resolve_send(r: dict) -> dict:
    """统一发送结果：{ok, messageId, error, raw}；pending 时轮询 query-send-status。"""
    data = r.get("data") or {}
    if not r.get("ok"):
        return {"ok": False, "messageId": "", "error": r.get("error") or "发送失败", "raw": data}
    mid = _extract_message_id(data)
    if mid:
        return {"ok": True, "messageId": mid, "error": "", "raw": data}
    tid = _extract_task_id(data)
    if tid:
        for _ in range(12):
            await asyncio.sleep(0.5)
            qr = await run_cli(["chat", "message", "query-send-status",
                                "--open-task-id", tid], timeout=30)
            qd = qr.get("data") or {}
            qres = qd.get("result") if isinstance(qd.get("result"), dict) else {}
            status = str(qres.get("sendStatus") or "").upper()
            mid = _extract_message_id(qd)
            if mid:
                return {"ok": True, "messageId": mid, "error": "", "raw": qd}
            if status in ("FAILED", "FAIL", "ERROR", "FAILURE"):
                return {"ok": False, "messageId": "",
                        "error": qd.get("errorMsg") or qres.get("friendlyHint") or "平台返回发送失败",
                        "raw": qd}
    # 有些命令成功时不下发 messageId；仍算发送成功，但撤回会缺回执
    return {"ok": True, "messageId": "", "error": "", "raw": data}


async def send_group(conv_id: str, text: str) -> dict:
    """以本人身份向群发送文本（不带引用）。"""
    r = await run_cli(["chat", "message", "send", "--conversation-id", conv_id,
                       "--content", text, "--ai-tag=false", "-y"], timeout=45)
    return await _resolve_send(r)


async def reply_group(conv_id: str, ref_msg_id: str, ref_sender: str,
                      text: str, at_open_id: str = "") -> dict:
    """以本人身份在群里引用回复某条消息，可真 @ 发送人。"""
    if not ref_msg_id or not ref_sender:
        return await send_group(conv_id, text)
    args = ["chat", "message", "reply", "--group", conv_id,
            "--ref-msg-id", ref_msg_id, "--ref-sender", ref_sender,
            "--content", text, "--ai-tag=false", "-y"]
    if at_open_id:
        args += ["--at-open-dingtalk-ids", at_open_id]
    r = await run_cli(args, timeout=45)
    res = await _resolve_send(r)
    if not res["ok"] and at_open_id:
        # @ 参数不被接受（例如传入的是 userId 不是 openDingTalkId）：去掉 @ 重试引用
        log.warning("dws 引用+@ 失败，去掉 @ 重试：%s", res["error"])
        r2 = await run_cli(["chat", "message", "reply", "--group", conv_id,
                            "--ref-msg-id", ref_msg_id, "--ref-sender", ref_sender,
                            "--content", text, "--ai-tag=false", "-y"], timeout=45)
        res = await _resolve_send(r2)
    if not res["ok"]:
        # 引用失败（例如源消息已撤回/ID 不匹配）时退回普通群消息，保证正文发出去
        log.warning("dws 引用回复失败，退回普通群消息：%s", res["error"])
        return await send_group(conv_id, text)
    return res


async def send_dm(user_id: str, text: str) -> dict:
    """以本人身份单聊某人：user_id 可以是 userId，或 'od:<openDingTalkId>'。"""
    args = ["chat", "message", "send", "--content", text, "--ai-tag=false", "-y"]
    if user_id.startswith("od:"):
        args += ["--open-dingtalk-id", user_id[3:]]
    else:
        args += ["--user", user_id]
    r = await run_cli(args, timeout=45)
    return await _resolve_send(r)


async def recall_group(conv_id: str, message_id: str) -> dict:
    """以本人身份撤回自己发出的群消息。"""
    r = await run_cli(["chat", "message", "recall", "--conversation-id", conv_id,
                       "--message-id", message_id, "-y"], timeout=30)
    return {"ok": bool(r.get("ok")), "error": r.get("error", ""), "raw": r.get("data") or {}}


async def download_media(conv_id: str, message_id: str, media_id: str, filename: str) -> dict:
    """下载消息里的图片/文件资源到 uploads 目录：{ok, path, error}"""
    if not (conv_id and message_id and media_id):
        return {"ok": False, "path": "", "error": "缺少 mediaId / messageId / convId"}
    _UPLOAD_DIR.mkdir(exist_ok=True)
    fid = uuid.uuid4().hex[:12]
    safe = "".join(ch for ch in (filename or f"media-{fid}.bin") if ch not in '\\/:*?"<>|')
    dest = _UPLOAD_DIR / f"{fid}_{safe}"
    r = await run_cli(["chat", "message", "download-media", "--type", "mediaId",
                       "--resource-id", media_id, "--message-id", message_id,
                       "--open-conversation-id", conv_id, "--output", str(dest)],
                      timeout=90)
    if r.get("ok") and dest.is_file() and dest.stat().st_size > 0:
        return {"ok": True, "path": str(dest), "error": ""}
    # 有些版本 --output 目录形式会落到目录里，找一下最新文件
    if dest.parent.is_dir() and not dest.is_file():
        cands = sorted(_UPLOAD_DIR.glob(f"{fid}_*"))
        if cands:
            return {"ok": True, "path": str(cands[0]), "error": ""}
    return {"ok": False, "path": "", "error": r.get("error") or "下载失败"}


# ==================================================================== 轮询器
class DwsPoller:
    """后台轮询：把本人所在群的全部新消息同步到统一消息中心。

    - 群列表 5 分钟刷新一次；群成员 30 分钟同步一次（沉淀联系人，供网页私聊）
    - 消息按群维护游标（最近一条时间戳），每次多回看 90 秒防漏，靠 msg_key 去重
    - 自己发出的消息不当作对方入站（避免和网页已发出的气泡双份）
    - 每条 CLI 调用之间留间隔，避免触发限频
    """

    def __init__(self) -> None:
        self._task: Any = None
        self._evloop: asyncio.AbstractEventLoop | None = None
        self._running = False
        self._ingest: Callable[[dict], Awaitable[dict]] | None = None
        self._learn: Callable[..., None] | None = None
        self._started_at = 0.0
        self._last_poll_at = 0.0
        self._last_ok_at = 0.0
        self._last_error = "未启动"
        self._polls = 0
        self._ingested_total = 0
        self._groups: list[dict] = []
        self._cursors: dict[str, float] = {}
        self._members_at: dict[str, float] = {}
        self._member_map: dict[str, dict] = {}   # userId / openDingTalkId -> member
        self._members_synced = 0
        self._self_ids: set[str] = set()
        self._self_name = ""
        self._seen_mids: dict[str, float] = {}
        self._last_raw_sample: dict[str, Any] = {}

    # ---------- 生命周期
    def set_handlers(self, ingest: Callable[[dict], Awaitable[dict]],
                     learn: Callable[..., None]) -> None:
        self._ingest = ingest
        self._learn = learn

    def start(self, loop: asyncio.AbstractEventLoop | None = None) -> bool:
        """启动后台轮询。loop 传 FastAPI 主事件循环（从启动线程调用时必须传）。"""
        if self.is_running():
            return True
        if not is_enabled():
            self._last_error = ("DWS 未启用" if not is_enabled() else "dws 不可用")
            log.info("dws 轮询未启动：%s", self._last_error)
            return False
        try:
            loop = loop or asyncio.get_running_loop()
        except RuntimeError:
            loop = asyncio.get_event_loop()
        self._evloop = loop
        self._running = True
        try:
            self._task = asyncio.run_coroutine_threadsafe(self._loop(), loop)
        except Exception as e:                                   # noqa: BLE001
            self._running = False
            self._last_error = f"dws 轮询启动失败：{e}"
            log.warning(self._last_error)
            return False
        log.info("dws 轮询已启动，间隔 %ss", self._poll_interval())
        return True

    def stop(self) -> None:
        self._running = False
        try:
            if self._task is not None and not self._task.done():
                self._task.cancel()
        except Exception:                                        # noqa: BLE001
            pass
        self._task = None

    def is_running(self) -> bool:
        return bool(self._running and self._task is not None and not self._task.done())

    def _poll_interval(self) -> int:
        try:
            return max(2, int(getattr(settings, "DWS_POLL_SECONDS", 6) or 6))
        except Exception:                                        # noqa: BLE001
            return 6

    def status(self) -> dict:
        return {
            "enabled": is_enabled(),
            "available": is_available(),
            "running": self.is_running(),
            "authenticated": bool(_auth_cache.get("data") and _auth_cache["data"].get("ok")),
            "self": (_auth_cache.get("data") or {}).get("self") or {},
            "groups": len(self._groups),
            "polls": self._polls,
            "ingestedTotal": self._ingested_total,
            "contactsSynced": self._members_synced,
            "lastPollAt": self._last_poll_at,
            "lastOkAt": self._last_ok_at,
            "lastError": self._last_error,
            "pollSeconds": self._poll_interval(),
        }

    # ---------- 主循环
    async def _loop(self) -> None:
        await asyncio.sleep(2)
        while self._running:
            started = time.time()
            try:
                await self.poll_once()
            except asyncio.CancelledError:                       # noqa: PERF203
                break
            except Exception as e:                               # noqa: BLE001
                self._last_error = f"轮询异常：{e}"
                log.exception("dws 轮询异常")
            # 固定周期：把本轮耗时算进间隔里。以前是「轮询耗时 + 睡满间隔」，
            # 3 个群串行约 5.5s 再睡 6s，实际每 ~11.6s 才转一圈，消息最多晚 11 秒上网页。
            await asyncio.sleep(max(0.5, self._poll_interval() - (time.time() - started)))

    async def poll_once(self) -> dict:
        """执行一轮同步（也供手动接口调用）。"""
        self._polls += 1
        self._last_poll_at = time.time()
        if not is_enabled():
            self._last_error = "DWS 未启用或 dws 不可用"
            return {"ok": False, "error": self._last_error, "new": 0}
        auth = await auth_status()
        if not auth.get("ok"):
            self._last_error = "dws 未登录：请先在终端执行 dws auth login 完成本人钉钉授权"
            return {"ok": False, "error": self._last_error, "new": 0}
        me = auth.get("self") or {}
        self._self_ids = {v for v in (me.get("userId"), me.get("openDingTalkId")) if v}
        self._self_name = (me.get("name") or "").strip()

        gr = await list_groups()
        if not gr.get("ok") and not gr.get("items"):
            self._last_error = f"读取群列表失败：{gr.get('error') or '未知错误'}"
            return {"ok": False, "error": self._last_error, "new": 0}
        self._groups = gr.get("items") or self._groups

        new_count = 0
        boot_hours = float(getattr(settings, "DWS_BOOT_HOURS", 24) or 24)
        member_ttl = int(getattr(settings, "DWS_MEMBER_REFRESH_SECONDS", 1800) or 1800)

        # 各群并发拉取：dws 每次调用都要起一个 node 子进程（实测约 0.8~2 秒），
        # 多个群串行会把等待线性叠加（3 个群 ≈ 5 秒），整轮同步被拖慢；并发后
        # 一轮 ≈ 单个 CLI 的耗时。信号量限并发（最多 4 个）防止触发钉钉限频。
        async def _fetch(g: dict) -> dict:
            gid = g["id"]
            cursor = self._cursors.get(gid)
            if cursor is None:
                cursor = time.time() - boot_hours * 3600
                self._cursors[gid] = cursor
            since = max(cursor - 90.0, time.time() - 30 * 86400)
            return await list_messages(gid, since)

        sem = asyncio.Semaphore(4)

        async def _fetch_limited(g: dict) -> dict:
            async with sem:
                return await _fetch(g)

        fetched = await asyncio.gather(*[_fetch_limited(g) for g in self._groups],
                                       return_exceptions=True)

        for g, mr in zip(self._groups, fetched):
            gid = g["id"]
            cursor = self._cursors.get(gid)
            if cursor is None:                 # _fetch 未跑完就异常时，游标还没建
                cursor = time.time() - boot_hours * 3600
                self._cursors[gid] = cursor
            if not isinstance(mr, dict):
                self._last_error = f"读取群「{g['name']}」消息失败：{mr}"
                log.warning("dws %s", self._last_error)
                continue
            if not mr.get("ok"):
                self._last_error = f"读取群「{g['name']}」消息失败：{mr.get('error') or '未知错误'}"
                log.warning("dws %s", self._last_error)
                continue
            msgs = mr.get("items") or []
            if msgs and not self._last_raw_sample:
                self._last_raw_sample = msgs[0].get("raw") or {}
            # 从旧到新处理
            batch_ts = cursor
            for m in msgs:
                # 机器人消息不算「对方入站」，由机器人通道负责
                if m.get("isBot"):
                    batch_ts = max(batch_ts, m["ts"])
                    continue
                mid = m["id"]
                if self._is_self(m):
                    # 本人账号发出的消息不能一律跳过：用户在钉钉客户端亲自发的话
                    # 也要在网页右侧显示为「我」的气泡。只跳过网页以本人身份发过的
                    # （发送回执 platform_msg_id 已在库里，或 msg_key 已入库）。
                    batch_ts = max(batch_ts, m["ts"])
                    if mid in self._seen_mids or self._already_sent(mid):
                        continue
                    self._remember_seen(mid)
                    raw = self._to_raw(m, g, is_self=True)
                    if raw is None:
                        continue
                    try:
                        res = await self._ingest(raw) if self._ingest else {}
                    except Exception as e:                   # noqa: BLE001
                        log.exception("dws 本人消息入库异常 %s: %s", mid, e)
                        continue
                    if res and not res.get("duplicated"):
                        new_count += 1
                        self._ingested_total += 1
                    continue
                if mid in self._seen_mids:
                    continue
                self._remember_seen(mid)
                raw = self._to_raw(m, g)
                if raw is None:
                    continue
                try:
                    res = await self._ingest(raw) if self._ingest else {}
                except Exception as e:                           # noqa: BLE001
                    log.exception("dws 消息入库异常 %s: %s", mid, e)
                    continue
                if res and not res.get("duplicated"):
                    new_count += 1
                    self._ingested_total += 1
                    # 图片/文件：尝试下载并挂到气泡上
                    if m.get("mediaId") and (m.get("isImage") or m.get("msgType") == "file"):
                        await self._attach_media(raw["conv_id"][len(PREFIX_GROUP):], m,
                                                 res.get("id") or "")
                batch_ts = max(batch_ts, m["ts"])
                # 消息里发言的成员沉淀为联系人
                self._remember_member(m)
            self._cursors[gid] = max(cursor, batch_ts)

            # 群成员同步（沉淀联系人 + 私聊映射）
            if time.time() - (self._members_at.get(gid) or 0) > member_ttl:
                await self._sync_members(g)
                self._members_at[gid] = time.time()
            await asyncio.sleep(0.15)

        self._last_ok_at = time.time()
        self._last_error = ""
        if new_count:
            log.info("dws 本轮同步新增 %d 条消息", new_count)
        return {"ok": True, "new": new_count, "groups": len(self._groups)}

    def _remember_seen(self, mid: str) -> None:
        self._seen_mids[mid] = time.time()
        if len(self._seen_mids) > 5000:
            cutoff = time.time() - 86400
            self._seen_mids = {k: v for k, v in self._seen_mids.items() if v >= cutoff}

    def _is_self(self, m: dict) -> bool:
        sid = (m.get("senderId") or "").strip()
        if sid and sid in self._self_ids:
            return True
        name = (m.get("senderName") or "").strip()
        if name and getattr(self, "_self_name", "") and name == self._self_name:
            return True
        return False

    def _already_sent(self, mid: str) -> bool:
        """网页以本人身份发出去的消息已在库里（thread 回执 / messages.msg_key）→ 不重复入库。"""
        try:
            from . import db
            if db.query("SELECT 1 FROM thread WHERE platform_msg_id=? LIMIT 1", (mid,)):
                return True
            if db.query("SELECT 1 FROM messages WHERE msg_key=? LIMIT 1", (mid,)):
                return True
        except Exception:                                        # noqa: BLE001
            pass
        return False

    def _remember_member(self, m: dict) -> None:
        name = (m.get("senderName") or "").strip()
        sid = (m.get("senderId") or "").strip()
        if not (name and sid):
            return
        self._member_map.setdefault(sid, {"name": name, "userId": "", "openDingTalkId": ""})
        if self._learn and not name.startswith("钉钉成员"):
            try:
                self._learn("dingtalk", name, sid, "", "dws")
                self._members_synced += 1
            except Exception:                                    # noqa: BLE001
                pass

    def _to_raw(self, m: dict, g: dict, is_self: bool = False) -> dict | None:
        text = (m.get("text") or "").strip()
        if not text:
            return None
        raw = {
            "platform": "dingtalk",
            "sender": "我" if is_self else (m.get("senderName") or "钉钉成员"),
            "chat": g["name"],
            "content": text,
            "msg_key": m["id"],
            "conv_id": PREFIX_GROUP + g["id"],
            "chat_type": "group",
            "sender_uid": m.get("senderId") or "",
            "member_count": g.get("memberCount"),
            "msg_time": m.get("ts"),
            "dws": True,
        }
        if is_self:
            raw["is_self"] = True
        return raw

    async def _sync_members(self, g: dict) -> None:
        mr = await list_members(g["id"])
        if not mr.get("ok"):
            return
        for u in mr.get("items") or []:
            name = (u.get("name") or "").strip()
            if not name:
                continue
            uid = (u.get("userId") or "").strip()
            odid = (u.get("openDingTalkId") or "").strip()
            ext = uid or odid
            if not ext:
                continue
            for key in filter(None, (uid, odid)):
                self._member_map[key] = {"name": name, "userId": uid, "openDingTalkId": odid}
            if self._learn:
                try:
                    self._learn("dingtalk", name, ext, "", "dws")
                    self._members_synced += 1
                except Exception:                                # noqa: BLE001
                    pass
        await asyncio.sleep(0.15)

    async def _attach_media(self, conv_id: str, m: dict, mid: str) -> None:
        """下载 dws 消息里的图片/文件并挂到会话气泡（复用现有 files 表）。"""
        if not mid:
            return
        try:
            from . import db
            filename = m.get("fileName") or ("图片.png" if m.get("isImage") else "文件")
            if m.get("isImage") and "." not in filename:
                filename += ".png"
            dl = await download_media(conv_id, m["id"], m.get("mediaId") or "", filename)
            if not dl.get("ok"):
                log.info("dws 媒体下载失败（%s）：%s", m["id"], dl.get("error"))
                return
            stored = Path(dl["path"])
            data = stored.read_bytes()
            fid = uuid.uuid4().hex[:12]
            db.execute("INSERT INTO files(id, msg_id, filename, size, path, created_at)"
                       " VALUES(?,?,?,?,?,?)",
                       (fid, mid, filename, len(data), str(stored), time.time()))
            db.execute("UPDATE thread SET file_id=? WHERE id=(SELECT id FROM thread"
                       " WHERE msg_id=? AND from_side='them' ORDER BY id DESC LIMIT 1)",
                       (fid, mid))
            try:
                from .ws import hub
                await hub.broadcast({"type": "thread_update", "data": {"id": mid}})
            except Exception:                                    # noqa: BLE001
                pass
        except Exception as e:                                   # noqa: BLE001
            log.warning("dws 媒体挂载异常：%s", e)

    # ---------- 供发送路由使用
    def lookup_member(self, key: str) -> dict | None:
        return self._member_map.get(key)

    def conv_of(self, msg: dict) -> str:
        """取出 dws 会话 ID（不带前缀）。"""
        conv = str(msg.get("convId") or msg.get("conv_id") or "")
        if conv.startswith(PREFIX_GROUP):
            return conv[len(PREFIX_GROUP):]
        if conv.startswith(PREFIX_P2P):
            return conv[len(PREFIX_P2P):]
        return ""


dws_poller = DwsPoller()


def lookup_member(key: str) -> dict | None:
    """按 userId / openDingTalkId 查 dws 群成员缓存（发送路由私聊时用）。"""
    return dws_poller.lookup_member(key)


def status() -> dict:
    return dws_poller.status()
