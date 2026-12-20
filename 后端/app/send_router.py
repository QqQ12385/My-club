"""send_router.py — 发送路由（高可用版）

一条回复的完整路径：

    组装降级链 → 逐通道尝试（熔断/重试/限流/舱壁）→ 成功即回 → 全失败入 Outbox 重投

与旧版的区别：
  · 降级链不再只是「主+备」两段，而是按平台实际能力展开（微信最多 4 段：
    RPA → 企业微信客服 → 企业微信群机器人 → 死信队列），且每个子通道有独立熔断器；
  · 每次尝试写 send_attempts 表，答辩可现场展示「主通道 429 → 18ms 内切到备用通道」；
  · 幂等保护：同一 (msg_id, 文本) 60s 内重复提交直接返回，避免用户连点造成重复发送；
  · 全通道失败不再只是一句失败，消息进 Outbox，由后台按 10s/20s/40s… 退避重投。
"""
from __future__ import annotations

import asyncio
import re
import time

from . import db, outbox, resilience
from .config import settings
from .connectors import dingtalk, wechat_rpa, SendResult
from .format_adapter import to_platform_format

# 通道中文名（前端/日志/答辩都用得上）
CHANNEL_LABEL = {
    "api": "官方 API",
    "webhook": "群机器人 Webhook",
    "dws": "钉钉 dws（本人身份）",
    "rpa": "个人微信 RPA",
    "wecom_aibot": "企业微信智能机器人",
    "wecom_app": "企业微信自建应用",
    "wecom_kf": "企业微信客服",
    "wecom_bot": "企业微信群机器人",
    "mqtt": "MQTT 设备通道",
    "demo-sim": "演示模拟通道",
}

# 幂等键：(msg_id, text) -> 成功发送时间戳
_RECENT: dict[tuple, float] = {}
_INFLIGHT: set[tuple] = set()
# 只拦「连点/并发」的短窗口：60s 会把「同一句话隔一会儿再发一次」误判成重复，
# 页面提示已发送但平台其实没发（发『1』『测试』时最容易中招）。
_IDEMPOTENT_WINDOW = 5.0
_NEW_SEND_WINDOW = 3.0


def _wechat_rpa_mode() -> bool:
    return (settings.RPA_MODE or "").strip().lower() == "wechatauto"


def _rpa_send_enabled() -> bool:
    """个人微信 RPA 发送总闸（WECHAT_RPA_SEND_ENABLED）。

    与 wechat_pc_rpa.send() 里的硬闸门保持同一判定：闸门关着时这条通道
    根本不该进入降级链，否则每次都会「尝试一次→失败→入 Outbox」，
    在面板上制造假的待重投积压。
    """
    gate = str(getattr(settings, "WECHAT_RPA_SEND_ENABLED", "0")).strip().lower()
    return gate in ("1", "true", "yes", "on")


_PLATFORM_CHANNELS = {
    "dingtalk": {"api", "webhook", "dws"},
    "feishu": {"api"},
    "wechat": {"rpa", "wecom_kf"},
    "wecom": {"wecom_aibot", "wecom_app"},
    "mqtt": {"mqtt"},
    "iot": {"mqtt"},
}


def build_chain(msg: dict, channel_hint: str | None = None) -> list[str]:
    """按平台真实能力展开降级链（去重、保序）。"""
    if channel_hint:
        # 手工指定的通道也必须在平台允许集合内：
        # 否则「企业微信消息点 RPA 重发」这类组合会跨过平台边界
        platform = (msg.get("platform") or "").lower()
        if channel_hint in _PLATFORM_CHANNELS.get(platform, set()):
            return [channel_hint]
    platform = (msg.get("platform") or "").lower()
    to_id = (msg.get("to_id") or msg.get("toId") or "").strip()
    conv = (msg.get("convId") or msg.get("conv_id") or "")

    if platform == "dingtalk":
        # dws 全群消息会话（dws:g:/dws:u:）只能以本人身份发：走 dws 通道，
        # 不能落到机器人 API/Webhook，否则会发错身份甚至发错群。
        if conv.startswith(("dws:g:", "dws:u:")):
            return ["dws"]
        chain = ["api"]
        if settings.DINGTALK_WEBHOOK:
            chain.append("webhook")
        return chain

    if platform == "feishu":
        return ["api"]

    if platform in ("iot", "mqtt"):
        return ["mqtt"]

    if platform == "wecom":
        # 企业微信（API 通道）——与个人微信彻底分离的独立平台。
        # 收件人 identity 全部来自企业微信自身：to_id = 通讯录 userid，
        # conv_id = aibot:g:{chatid}（群）/ aibot:u:{userid}（单聊）。
        # 链条里绝不出现 rpa / wecom_bot：前者的收件人是本机微信会话名，
        # 后者固定在某个群，跨过去就是发给完全无关的人。
        from . import wecom_aibot_connector as aibot
        from . import wecom_app_connector as wapp
        if conv.startswith("aibot:g:"):
            return ["wecom_aibot"]
        if conv.startswith("aibot:") or to_id:
            chain = ["wecom_aibot"] if aibot.is_configured() else []
            if wapp.is_configured():
                chain.append("wecom_app")     # 同受众（企业成员）内的备选
            return chain or ["wecom_aibot"]
        if wapp.is_configured():
            return ["wecom_app"]
        return ["wecom_aibot"]

    if platform == "wechat":
        from . import wecom_aibot_connector as aibot
        from . import wecom_app_connector as wapp
        # 个人微信（RPA）只有一条真通道：本机微信的会话名。
        # 曾经这里写成「to_id 非空 → 先走企业微信 aibot」，后果是个人微信通讯录里
        # 的「老婆」「家人群」被当成企业微信 userid 发出去 —— 既发不到人，
        # 又可能在同名成员存在时骚扰到企业同事。个人微信一律不碰企业微信通道。
        if conv.startswith("aibot:"):
            return ["wecom_aibot"]
        if conv.startswith("wecomapp:"):
            return ["wecom_app"]
        if conv.startswith("wecomkf:"):
            return ["wecom_kf"]
        if _wechat_rpa_mode():
            return ["rpa"]
        return ["wecom_kf"]

    return ["api"]


def _resolve_contact_to_id(msg: dict) -> None:
    """从联系人表补全个人 ID（钉钉 userId / 飞书 open_id）。

    从「联系人」点开的新会话没有历史消息，前端/旧草稿可能只带姓名，
    缺 to_id 就会报「无飞书 chat_id」。只在既无 to_id 也无 conv_id 时兜底，
    已有会话 ID 时绝不改写，避免把群聊误路由成私聊。
    """
    platform = (msg.get("platform") or "").lower()
    if platform not in ("feishu", "dingtalk"):
        return
    if (msg.get("to_id") or msg.get("toId") or "").strip():
        return
    is_p2p = (msg.get("chatType") or msg.get("chat_type") or "") == "p2p"
    # 群聊已有会话 ID 时绝不改写成个人 ID（防群消息变私聊）；
    # 单聊即使带 chat_id / conv_id，也补个人 ID 走单聊接口（钉钉群发接口不能用于单聊）
    if (msg.get("convId") or msg.get("conv_id") or "").strip() and not is_p2p:
        return
    name = (msg.get("sender") or msg.get("chat") or "").strip()
    if not name:
        return
    try:
        rows = db.query(
            "SELECT ext_id FROM contacts WHERE platform=? AND name=?"
            " AND COALESCE(ext_id,'')<>'' ORDER BY id DESC LIMIT 1", (platform, name))
    except Exception:
        rows = []
    if rows:
        ext_id = (rows[0]["ext_id"] or "").strip()
        if ext_id:
            msg["to_id"] = ext_id
            msg["toId"] = ext_id


async def route_reply(msg: dict, text: str, channel_hint: str | None = None,
                      fault: bool = False, enqueue_on_fail: bool = True) -> SendResult:
    """发送一条回复。

    channel_hint 非空：用户手工指定重试通道（前端「换通道重发」）。
    fault=True：故障演练，让主通道按真实错误返回，用来演示熔断与降级。
    enqueue_on_fail=False：Outbox 重投时调用，避免失败再次入队造成死循环。
    """
    msg_id = msg.get("id") or ""
    platform = (msg.get("platform") or "").lower()
    _resolve_contact_to_id(msg)
    demo_sim = str(getattr(settings, "DEMO_SIMULATE_SEND", "0")).strip().lower() in (
        "1", "true", "yes", "on")

    # 个人微信发送总闸关闭（WECHAT_RPA_SEND_ENABLED=0）：直接失败关闭。
    # 这是长期策略而不是临时故障，绝不能入 Outbox「稍后重投」——否则页面上
    # 会出现假的待重投积压和反复的失败提示。企业微信历史会话（aibot:/wecomapp:/
    # wecomkf:）不走个人微信，不受此限制。
    _wx_conv = str(msg.get("convId") or msg.get("conv_id") or "")
    if (not demo_sim and platform == "wechat" and not _rpa_send_enabled()
            and not _wx_conv.startswith(("aibot:", "wecomapp:", "wecomkf:"))):
        return SendResult(
            False,
            "个人微信仅支持 RPA 采集，网页发送已关闭（WECHAT_RPA_SEND_ENABLED=0），未向个人微信发送任何内容",
            channel="rpa")

    # ---- 幂等：已成功发过的同一 (消息, 文本) 60s 内不重复发；并发重复提交只放行一个 ----
    # 主动发起的新会话没有 msg_id：用「平台 + 接收目标」合成幂等作用域，
    # 避免退化成 ('', 文本) 导致 60s 内给不同联系人发同一句话被误判为重复。
    scope = msg_id
    if not scope:
        peer = (msg.get("to_id") or msg.get("toId") or "").strip()
        conv = (msg.get("convId") or msg.get("conv_id") or "").strip()
        who = (msg.get("sender") or msg.get("chat") or "").strip()
        scope = f"{platform}|{peer or conv}|{who}"
    key = (scope, (text or "").strip())
    now = time.monotonic()
    last = _RECENT.get(key)
    if last and now - last < _IDEMPOTENT_WINDOW:
        return SendResult(True, "重复提交已拦截（60s 幂等窗口）", channel="idempotent")
    if key in _INFLIGHT:
        return SendResult(True, "该消息正在发送中，已忽略重复请求", channel="inflight")
    _INFLIGHT.add(key)
    if len(_RECENT) > 500:
        for k, ts in list(_RECENT.items()):
            if time.monotonic() - ts > _IDEMPOTENT_WINDOW:
                _RECENT.pop(k, None)

    chain = build_chain(msg, channel_hint)
    errors: list[str] = []
    used = ""
    try:
        # 线上演示实例：明确走模拟通道，只写入演示会话与流转记录，不调用任何真实平台接口。
        if demo_sim:
            _RECENT[key] = time.monotonic()
            return SendResult(
                True,
                "演示环境：模拟发送成功（未向真实平台外发）",
                channel="demo-sim",
            )
        for idx, ch in enumerate(chain):
            if not _channel_ready(platform, ch, msg):
                errors.append(f"{CHANNEL_LABEL.get(ch, ch)}：未配置或不可用")
                db.add_attempt(msg_id, platform, ch, 0, idx, False, 0,
                               "未配置/不可用，跳过", skipped=True)
                continue

            # 故障演练：主通道直接按真实错误返回（不真正调用平台）
            if fault and idx == 0:
                reason = "平台接口返回 429，调用频率超限" if ch in ("api", "wecom_kf", "wecom_bot", "webhook") \
                    else "RPA 页面元素定位超时，未找到输入框"
                db.add_attempt(msg_id, platform, ch, 1, idx, False, 120, reason)
                errors.append(f"{CHANNEL_LABEL.get(ch, ch)}：{reason}")
                continue

            att = await resilience.call(
                platform, ch, lambda ch=ch: _send_via(ch, msg, text),
                reason_hint=f"{CHANNEL_LABEL.get(ch, ch)}发送失败")
            db.add_attempt(msg_id, platform, ch, att.attempts or 1, idx,
                           att.ok, att.latency_ms, att.reason, skipped=att.skipped)
            used = ch
            if att.ok:
                # 从发送回执里提取平台消息ID（飞书 message_id / 钉钉 processQueryKey），
                # 写入气泡 platform_msg_id，网页撤回时才能调平台 API 同步撤回。
                m = re.search(
                    # 钉钉 processQueryKey 是 base64，含 / + =，不能只匹配字母数字，
                    # 否则回执被截断，撤回时报 invalid processQueryKey。
                    r"(?:message_id|processQueryKey)[=:：\s\"']+([A-Za-z0-9_+/=.-]+)",
                    att.reason or "")
                platform_msg_id = m.group(1) if m else ""
                # 占位符 "-" / 空串不是真实回执：不能存进库让撤回接口拿它去调平台
                if platform_msg_id in ("-", "None", "null"):
                    platform_msg_id = ""
                _RECENT[key] = time.monotonic()
                return SendResult(True, att.reason, channel=ch,
                                  platform_msg_id=platform_msg_id)
            errors.append(f"{CHANNEL_LABEL.get(ch, ch)}：{att.reason}")

        detail = "；".join(errors) or "无可用通道"
        if enqueue_on_fail:
            oid = outbox.enqueue(msg, text, detail)
            auto = str(getattr(settings, "OUTBOX_AUTO_RETRY", "0")).strip().lower()
            if auto in ("1", "true", "yes", "on"):
                detail = f"{detail}（已入可靠投递队列 #{oid}，后台按退避策略重投）"
            else:
                detail = f"{detail}（已记录到可靠投递队列 #{oid}，自动重投已关闭，可在监控页人工处理）"
        if msg_id:
            db.add_trace(msg_id, "发送失败", detail)
        return SendResult(False, detail, channel=used or (chain[0] if chain else ""))
    finally:
        _INFLIGHT.discard(key)


def _channel_ready(platform: str, channel: str, msg: dict) -> bool:
    """快速判断通道是否具备发送条件，避免把「没配置」当成故障打熔断。"""
    conv = (msg.get("convId") or msg.get("conv_id") or "")
    if platform == "dingtalk":
        if str(getattr(settings, "DINGTALK_SEND_ENABLED", "1")).strip().lower() in ("0", "false", "no", "off"):
            return False
        if channel == "dws":
            from . import dws_connector as dws
            return dws.is_enabled()
        if channel == "webhook":
            return bool(settings.DINGTALK_WEBHOOK)
        return True
    if platform == "feishu":
        from . import feishu_stream_connector as fs
        return fs.is_configured()
    if platform in ("iot", "mqtt"):
        from .mqtt_connector import mqtt_bridge
        return mqtt_bridge.enabled
    if platform in ("wechat", "wecom"):
        if channel == "wecom_aibot":
            from . import wecom_aibot_connector as aibot
            # 必须长连接已订阅才算就绪；只配置未连接时跳过，不打熔断
            return aibot.is_running()
        if channel == "wecom_app":
            from . import wecom_app_connector as wapp
            return wapp.is_configured()
        if channel == "wecom_kf":
            from . import wecom_kf_connector as kf
            return kf.is_configured() and conv.startswith("wecomkf:")
        if channel == "wecom_bot":
            from . import wecom_bot
            return wecom_bot.is_configured()
        if channel == "rpa":
            # 模式 + 发送闸门双条件：闸门关闭时这条链不该存在
            return _wechat_rpa_mode() and _rpa_send_enabled()
    return True


async def _send_via(channel: str, msg: dict, text: str) -> tuple[bool, str]:
    """真正执行一次通道发送，返回 (ok, reason)。异常交给 resilience 统一兜住。"""
    platform = (msg.get("platform") or "").lower()
    payload = to_platform_format(platform, text)
    to_id = (msg.get("to_id") or msg.get("toId") or "").strip()
    conv = (msg.get("convId") or msg.get("conv_id") or "")
    is_p2p = (msg.get("chatType") or msg.get("chat_type") or "") == "p2p"
    # 单聊是一对一，不再加「@对方（会话）」前缀；群聊仍加前缀点明回复对象
    if to_id or is_p2p:
        body = text
    else:
        body = _prefix_reply_to(text, msg.get("sender"), msg.get("chat"))

    # ---------------- 钉钉 ----------------
    if platform == "dingtalk":
        from . import dingtalk_stream_connector as dt
        from . import dws_connector as dws
        conv_str = str(conv or "")
        # dws 入站会话（dws:g:/dws:u:）或手工指定 dws 通道 → 以本人身份发送
        if channel == "dws" or conv_str.startswith((dws.PREFIX_GROUP, dws.PREFIX_P2P)):
            if conv_str.startswith(dws.PREFIX_GROUP):
                gid = conv_str[len(dws.PREFIX_GROUP):]
                ref_id = str(msg.get("msgKey") or msg.get("platformMsgId") or "").strip()
                ref_sender = (msg.get("senderUid") or msg.get("sender_uid") or "").strip()
                if ref_id and ref_sender:
                    # ref_sender 是 dws 消息里的 senderId（= openDingTalkId），
                    # 引用回复时带 --at-open-dingtalk-ids 可真 @ 到发言人
                    r = await dws.reply_group(gid, ref_id, ref_sender, text,
                                              at_open_id=ref_sender)
                else:
                    r = await dws.send_group(gid, text)
                if not r.get("ok"):
                    return False, r.get("error") or "dws 群消息发送失败"
                return True, f"钉钉 dws 群消息已发送（本人身份） · message_id={r.get('messageId') or '-'}"
            if conv_str.startswith(dws.PREFIX_P2P):
                odid = conv_str[len(dws.PREFIX_P2P):]
                r = await dws.send_dm("od:" + odid, text)
                if not r.get("ok"):
                    return False, r.get("error") or "dws 单聊发送失败"
                return True, f"钉钉 dws 单聊已发送（本人身份） · message_id={r.get('messageId') or '-'}"
            if to_id:
                r = await dws.send_dm(to_id, body)
                if not r.get("ok"):
                    return False, r.get("error") or "dws 单聊发送失败"
                return True, f"钉钉 dws 单聊已发送（本人身份） · message_id={r.get('messageId') or '-'}"
            if conv_str:
                r = await dws.send_group(conv_str, text)
                if not r.get("ok"):
                    return False, r.get("error") or "dws 群消息发送失败"
                return True, f"钉钉 dws 群消息已发送（本人身份） · message_id={r.get('messageId') or '-'}"
            return False, "dws 发送缺少目标（群会话 ID 或成员 ID）"
        if channel == "webhook":
            r = await dingtalk.send(payload, reply_to=msg.get("sender"), chat=msg.get("chat"))
            return r.ok, r.reason
        if to_id:
            # 联系人由 dws 群成员同步而来时，优先以本人身份私聊（与钉钉客户端里
            # 「我」发出去的一致），失败再退回企业应用机器人单聊接口。
            member = dws.lookup_member(to_id) if dws.is_enabled() else None
            target = ""
            if member:
                target = (to_id if member.get("userId") == to_id
                          else "od:" + (member.get("openDingTalkId") or to_id))
            elif dws.is_enabled() and to_id.startswith("DZ"):
                # dws 成员同步来的联系人 ext_id 就是 openDingTalkId（DZ 开头），
                # 即使本轮成员缓存还没刷新也能直接走本人身份单聊
                target = "od:" + to_id
            if target:
                try:
                    r_dws = await dws.send_dm(target, body)
                except Exception:                            # noqa: BLE001
                    r_dws = {"ok": False}
                if r_dws.get("ok"):
                    return True, (f"钉钉 dws 单聊已发送（本人身份） · "
                                  f"message_id={r_dws.get('messageId') or '-'}")
            r = await dt.send_to_user(to_id, body)
            if not r.get("ok"):
                return False, r.get("reason", "")
            # 回执以平台返回的 processQueryKey 为准，而不是自己写死「已发送」
            return True, f"钉钉单聊已受理 · processQueryKey={r.get('processQueryKey') or '-'}"
        if conv:
            # 群聊回复：解析发送人钉钉 userId，优先走会话 sessionWebhook 真 @ 成员；
            # Webhook 过期/缺失时 send_message 自动降级 groupMessages/send（纯文本）。
            at_uid = ""
            if not is_p2p:
                try:
                    at_uid = await dt.resolve_user_id(msg.get("sender") or "")
                except Exception:                            # noqa: BLE001
                    at_uid = ""
            r = await dt.send_message(conv, text if at_uid else body, at_user_id=at_uid)
            if not r.get("ok"):
                return False, r.get("reason", "")
            tag = "（已真@成员）" if r.get("at") else ""
            return True, f"钉钉群消息已受理{tag} · processQueryKey={r.get('processQueryKey') or '-'}"
        raise RuntimeError("该消息缺少会话ID（openConversationId），无法定位发送目标")

    # ---------------- 飞书 ----------------
    if platform == "feishu":
        from . import feishu_stream_connector as fs
        if to_id:
            r = await fs.send_to_open_id(to_id, body)
        elif conv:
            r = await fs.send_message(conv, body)
        else:
            raise RuntimeError("该消息无飞书会话ID（chat_id），无法真实回发")
        if not r.get("ok"):
            return False, r.get("reason", "")
        # 飞书返回 code=0 + message_id，用 message_id 作为唯一回执键
        return True, f"飞书已受理 · message_id={r.get('message_id') or '-'}"

    # ---------------- 企业微信（API 通道，独立平台）----------------
    if platform == "wecom":
        return await _send_wecom(channel, msg, text, to_id, conv)

    # ---------------- 微信（个人微信 RPA + 历史企业微信会话）----------------
    if platform == "wechat":
        if channel == "rpa":
            # 个人微信只有一个「会话名」维度定位收件人：单聊=联系人备注/昵称，
            # 群聊=群名。两者都用 SendMsg 搜会话打开后发送，所以单聊和群聊
            # 走的是同一条代码路径，靠 contact 值区分。
            contact = (msg.get("chat") or msg.get("sender") or "").strip()
            if not contact:
                raise RuntimeError("缺少个人微信收件人（联系人昵称或群名）")
            # 单聊不加「@某某」前缀：微信单聊本来就一对一，加了反而奇怪
            plain = text if not msg.get("is_group") else body
            r = await wechat_rpa.send(contact, plain)
            return r.ok, r.reason
        if channel in ("wecom_aibot", "wecom_app", "wecom_kf"):
            return await _send_wecom(channel, msg, text, to_id, conv)
        if channel == "wecom_bot":
            from . import wecom_bot
            ok, reason = await wecom_bot.send_text(body)
            return ok, reason
        raise RuntimeError(f"未知微信子通道 {channel}")

    # ---------------- MQTT 设备 ----------------
    if platform in ("iot", "mqtt"):
        from .mqtt_connector import mqtt_bridge
        device = conv.split("mqtt:", 1)[1] if conv.startswith("mqtt:") else (msg.get("chat") or "")
        if not device:
            raise RuntimeError("缺少设备ID（device）")
        return mqtt_bridge.publish(device, text, msg_id=msg.get("id") or "")

    raise RuntimeError(f"未知平台 {platform}")


async def _send_wecom(channel: str, msg: dict, text: str, to_id: str, conv: str) -> tuple[bool, str]:
    """企业微信（API）发送：单聊发给 userid，群聊发给 chatid。

    conv_id 编码约定（由 wecom_aibot_connector 入站时写入）：
        aibot:u:{userid}  → 单聊，回本人
        aibot:g:{chatid}  → 群聊，回那群
    """
    if channel == "wecom_aibot":
        from . import wecom_aibot_connector as aibot
        code = conv.split("aibot:", 1)[1] if conv.startswith("aibot:") else ""
        if code.startswith("g:"):
            target = code[2:]
            if not target:
                raise RuntimeError("缺少企业微信群 chatid")
            # 群聊真 @ 发送人：企微 markdown 支持 <@userid> 扩展语法，
            # sender 在企微智能机器人回调里就是成员 userid（不是昵称）。
            sender = (msg.get("sender") or "").strip()
            content = text
            if re.match(r"^[A-Za-z0-9_.\-]+$", sender):
                content = f"<@{sender}> {text}"
            r = await asyncio.to_thread(aibot.send_to_chat, target, content)
        else:
            uid = to_id or (code[2:] if code.startswith("u:") else code)
            if not uid:
                raise RuntimeError("缺少企业微信成员 userId")
            r = await asyncio.to_thread(aibot.send_to_user, uid, text)
        return r.ok, r.reason

    if channel == "wecom_app":
        from . import wecom_app_connector as wapp
        uid = to_id or (conv.split("wecomapp:", 1)[1] if conv.startswith("wecomapp:") else "")
        if not uid:
            raise RuntimeError("缺少企业微信成员 userId")
        r = await wapp.send_to_user(uid, text)
        return bool(r.get("ok")), r.get("reason", "")

    if channel == "wecom_kf":
        from . import wecom_kf_connector as kf
        ext = conv.split("wecomkf:", 1)[1] if conv.startswith("wecomkf:") else ""
        if not ext:
            raise RuntimeError("该会话不是微信客服会话，无法用客服接口回复")
        return await kf.send_text(ext, text)

    raise RuntimeError(f"未知企业微信子通道 {channel}")


def _prefix_reply_to(text: str, sender: str, chat: str) -> str:
    """给回复文本加“回给谁”标注，让目标平台侧也能看清回复对象。
    注意：单聊（私聊）本身就是一对一，不需要 @ 对方，直接发原文；
    只有群聊才加“@发送人（群名）”前缀，用来在群里点明回复对象。"""
    if not sender:
        return text
    if not chat or "单聊" in chat:
        return text
    label = f"@{sender}（{chat}）"
    return f"{label} {text}"
