"""wechat_text.py — 微信消息正文清洗与结构化。

微信 PC 端（wechatauto / UIA / 数据库读取）拿到的原始内容并不总是纯文本，
常见三种形态会直接污染统一消息列表：

1. 带发送者前缀：``49631479340@chatroom: 正文``、``wxid_abc123: 正文``
2. 系统消息 XML：``<sysmsg type="revokemsg">...撤回了一条消息...</sysmsg>``
3. 应用消息 XML：``<msg><appmsg><title>…</title><type>5</type></appmsg></msg>``
   对应链接、文件、图片、小程序、聊天记录、位置等卡片

做法是「先剥前缀，再按 XML 类型映射成人能读的文字」。
未知类型退化为 ``[卡片消息] 标题``，绝不把裸 XML 塞进消息列表。
"""
from __future__ import annotations

import html
import re

# 发送者前缀：wxid_xxx: / 123456@chatroom: / 昵称@chatroom:
_PREFIX_RE = re.compile(r"^\s*(?:wxid_[0-9A-Za-z_\-]+|\d+@chatroom|[0-9A-Za-z_\-]+@chatroom)\s*:\s*")

# appmsg 的 type → 中文标签（微信客户端内部编号）
_APPMSG_LABEL = {
    "3": "图片",
    "4": "视频",
    "5": "链接",
    "6": "文件",
    "8": "表情",
    "17": "位置",
    "19": "聊天记录",
    "33": "小程序",
    "36": "小程序",
    "40": "聊天记录",
    "47": "表情",
    "48": "位置",
    "49": "文件",
    "50": "语音通话",
    "51": "视频号",
    "57": "引用消息",
    "62": "视频号",
    "63": "直播",
    "2000": "转账",
    "2001": "红包",
}

# sysmsg 的 type → 中文说明
_SYSMSG_LABEL = {
    "revokemsg": "对方撤回了一条消息",
    "delchatroommember": "有成员被移出群聊",
    "pat": "有人拍了拍你",
    "voip": "语音通话",
    "video": "视频通话",
}

_XML_START = ("<msg", "<?xml", "<sysmsg", "<img", "<emoji", "<voip", "<appmsg")


def _strip_prefix(text: str) -> str:
    return _PREFIX_RE.sub("", text, count=1)


def _tag(block: str, name: str) -> str:
    """取第一个 <name>…</name> 的内部文本（去 CDATA / 实体）。"""
    m = re.search(rf"<{name}[^>]*>(.*?)</{name}>", block, re.S)
    if not m:
        return ""
    v = m.group(1).strip()
    v = re.sub(r"^<!\[CDATA\[(.*?)\]\]>$", r"\1", v, flags=re.S)
    return html.unescape(v).strip()


def _first_type(block: str) -> str:
    t = _tag(block, "type") or _tag(block, "appmsg_type")
    return t.strip()


def _parse_sysmsg(text: str) -> str:
    m = re.search(r'<sysmsg[^>]*type="([^"]+)"', text)
    kind = m.group(1) if m else ""
    if kind == "sysmsgtemplate":
        return _parse_sysmsgtemplate(text)
    # 撤回消息体内自带 replacemsg，优先级最高（能带上是谁撤回的）
    replace = _tag(text, "replacemsg")
    if replace:
        return _squash(replace, 60)
    label = _SYSMSG_LABEL.get(kind)
    if label:
        return f"[系统消息] {label}"
    if kind:
        return f"[系统消息] {kind}"
    return "[系统消息]"


def _squash(text: str, limit: int = 80) -> str:
    """压缩空白并截断，长卡片标题不会把消息列表撑开。"""
    v = re.sub(r"\s+", " ", text or "").strip()
    return v if len(v) <= limit else v[: limit - 1] + "…"


def _parse_sysmsgtemplate(text: str) -> str:
    """群系统消息模板：把 "$username$"邀请"$names$"加入了群聊 还原成人话。

    原始结构里模板是占位符，真实昵称在后面的 link_list 中，
    直接丢模板会剩下 $username$ 这种鬼东西，所以必须回填。
    """
    tmpl = _tag(text, "template")
    if not tmpl:
        return "[系统消息] 群内系统提示"
    vars_: dict[str, str] = {}
    for m in re.finditer(r'<link\s+name="([^"]+)"[^>]*>(.*?)</link>', text, re.S):
        name, block = m.group(1), m.group(2)
        nicks = [
            html.unescape(n.strip())
            for n in re.findall(r"<nickname>\s*(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?\s*</nickname>",
                                block, re.S)
            if n.strip()
        ]
        sep_m = re.search(
            r"<separator>\s*(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?\s*</separator>", block, re.S)
        sep = sep_m.group(1).strip() if sep_m else "、"
        vars_[name] = sep.join(nicks)
    out = tmpl
    for k, v in vars_.items():
        out = out.replace(f"${k}$", v)
    out = re.sub(r"\$[A-Za-z_]+\$", "", out)      # 未解析的占位符直接去掉
    return f"[系统消息] {_squash(out, 60)}" if out.strip() else "[系统消息] 群内系统提示"


def _parse_appmsg(text: str) -> str:
    title = _tag(text, "title")
    des = _tag(text, "des")
    mtype = _first_type(text)
    label = _APPMSG_LABEL.get(mtype, "卡片消息")
    ext = _tag(text, "fileext")
    if mtype == "6" and ext and title and not title.lower().endswith("." + ext.lower()):
        title = f"{title}.{ext}"
    body = _squash(title or des)
    if not body:
        return f"[{label}]"
    # 文件类带上体积，便于判断能不能预览
    if mtype == "6":
        size = _tag(text, "totallen")
        if size.isdigit():
            kb = int(size) / 1024
            body = f"{body}（{'%.0f KB' % kb if kb < 1024 else '%.1f MB' % (kb / 1024)}）"
    return f"[{label}] {body}"


def _parse_emoji(text: str) -> str:
    return "[表情]"


def _parse_img(text: str) -> str:
    return "[图片]"


def _parse_voip(text: str) -> str:
    return "[语音通话]"


def clean(text: str) -> str:
    """把一条原始微信正文清洗成可读文本。纯文本原样返回（仅剥前缀）。"""
    if not text:
        return ""
    s = text.strip()
    if not s:
        return ""

    s = _strip_prefix(s).strip()
    if not s:
        return ""

    low = s.lower()
    # 只有确实是 XML 形态才解析，避免误伤「a < b」这类正常文本
    if low.startswith("<msg") or "<?xml" in low[:40] or low.startswith("<sysmsg"):
        if "<sysmsg" in low:
            out = _parse_sysmsg(s)
        elif "<appmsg" in low:
            out = _parse_appmsg(s)
        elif "<emoji" in low:
            out = _parse_emoji(s)
        elif "<voip" in low or "<voipmsg" in low:
            out = _parse_voip(s)
        elif "<img" in low:
            out = _parse_img(s)
        else:
            # 其他结构未知的 XML：至少不要暴露原始标签
            plain = re.sub(r"<[^>]+>", " ", s)
            plain = _squash(html.unescape(plain))
            out = f"[卡片消息] {plain}" if plain else "[卡片消息]"
        # 二次剥前缀：部分 XML 内部又带了一遍发送者
        return _strip_prefix(out).strip() or out

    # 非 XML，但可能仍是裸标签（如 <img src="..."/> 单独出现）
    if s.startswith("<") and s.endswith(">"):
        if "<img" in low:
            return "[图片]"
        if "<emoji" in low:
            return "[表情]"
        plain = re.sub(r"<[^>]+>", " ", s)
        plain = _squash(html.unescape(plain))
        return plain or "[卡片消息]"

    return s


def needs_clean(text: str) -> bool:
    """是否为需要处理的脏形态（供批量清洗脚本快速筛选）。"""
    if not text:
        return False
    s = text.strip()
    if _PREFIX_RE.match(s):
        return True
    low = s.lower()
    return any(low.startswith(k) for k in _XML_START)
