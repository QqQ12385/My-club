"""connectors/ — 各平台连接器（接收 / 发送 / 健康检查 三方法，新增平台照此实现）

通道设计（每平台一条真实发送通道，由平台能力决定，不做跨平台主备切换）：
  API 通道：钉钉机器人 Webhook —— 有真实凭据时调真实接口，
            无凭据时自动进入模拟模式（simulated=True，闭环照样跑通）
  RPA 通道：仅个人微信使用——simulated 模式模拟采集与发送；wechatauto 模式
            驱动本机微信客户端；power_automate 模式通过 HTTP 触发本机 Power Automate 流
"""
from __future__ import annotations

import hmac
import hashlib
import base64
import time
import urllib.parse
import json
import os
import httpx

from ..config import settings


class SendResult:
    def __init__(self, ok: bool, reason: str = "", channel: str = "",
                 platform_msg_id: str = ""):
        self.ok = ok
        self.reason = reason
        self.channel = channel
        # 平台回执 ID：飞书 message_id / 钉钉 processQueryKey，撤回时要用
        self.platform_msg_id = platform_msg_id


# ---------------------------------------------------------------- 钉钉 API（机器人 Webhook）
class DingTalkConnector:
    key = "dingtalk"

    @property
    def simulated(self) -> bool:
        return not settings.DINGTALK_WEBHOOK

    @staticmethod
    def _sign(secret: str) -> tuple[str, str]:
        ts = str(round(time.time() * 1000))
        string_to_sign = f"{ts}\n{secret}"
        sign = base64.b64encode(
            hmac.new(secret.encode(), string_to_sign.encode(), hashlib.sha256).digest()
        )
        return ts, urllib.parse.quote_plus(sign)

    async def health_check(self) -> dict:
        if self.simulated:
            return {"ok": True, "simulated": True, "reason": "未配置Webhook，模拟模式"}
        return {"ok": True, "simulated": False}

    async def send(self, content: str, reply_to: str = "", chat: str = "") -> SendResult:
        if self.simulated:
            return SendResult(True, "simulated")
        # 钉钉 Webhook 纯文本：把“回给谁”拼进消息体，让群里也能看清回复对象
        text = content
        if reply_to:
            text = f"@{reply_to}（{chat}） {content}" if chat else f"@{reply_to} {content}"
        url = settings.DINGTALK_WEBHOOK
        if settings.DINGTALK_SECRET:
            ts, sign = self._sign(settings.DINGTALK_SECRET)
            url += f"&timestamp={ts}&sign={sign}"
        try:
            async with httpx.AsyncClient(timeout=10) as c:
                r = await c.post(url, json={"msgtype": "text", "text": {"content": text}})
                data = r.json()
                if data.get("errcode") != 0:
                    return SendResult(False, f"钉钉Webhook错误: {data.get('errmsg')}")
                return SendResult(True)
        except Exception as e:
            return SendResult(False, f"钉钉发送异常: {e}")


# ---------------------------------------------------------------- 微信 RPA 通道
class WeChatRPAConnector:
    """个人微信 RPA 通道，三种模式（settings.RPA_MODE）：

    wechatauto      → 真 RPA：wechatauto-replica 驱动本机微信（推荐）
                      读 = SQLCipher 本地库解密，发 = UIA 热激活 + 坐标/OCR 兜底
    power_automate  → HTTP 触发 Power Automate 流，由流完成桌面端复制粘贴
    simulated       → 延迟 0.3s 返回成功，仅用于无客户端环境的闭环演示
    """
    key = "wechat"

    @property
    def mode(self) -> str:
        return (settings.RPA_MODE or "simulated").strip().lower()

    @property
    def simulated(self) -> bool:
        if self.mode == "wechatauto":
            from ..wechat_pc_rpa import wechat_pc
            return not wechat_pc.available()
        return self.mode != "power_automate" or not settings.RPA_FLOW_URL

    async def health_check(self) -> dict:
        if self.mode == "wechatauto":
            from ..wechat_pc_rpa import wechat_pc
            return wechat_pc.health()
        if self.simulated:
            return {"ok": True, "simulated": True, "reason": "RPA模拟模式"}
        try:
            async with httpx.AsyncClient(timeout=15) as c:
                r = await c.post(settings.RPA_FLOW_URL, json={"action": "health"})
                r.raise_for_status()
                return {"ok": True, "simulated": False}
        except Exception as e:
            return {"ok": False, "reason": str(e)}

    async def send_file(self, contact: str, filepath: str) -> SendResult:
        """个人微信 RPA 发送本机文件/图片（受同一道发送总闸约束）。"""
        if self.mode != "wechatauto":
            return SendResult(False, "仅 wechatauto 模式支持真实发送文件")
        from ..wechat_pc_rpa import wechat_pc
        return await wechat_pc.send_file(contact, filepath)

    async def send(self, contact: str, content: str) -> SendResult:
        if self.mode == "wechatauto":
            from ..wechat_pc_rpa import wechat_pc
            return await wechat_pc.send(contact, content)
        if self.simulated:
            import asyncio
            await asyncio.sleep(0.3)
            return SendResult(True, "simulated")
        try:
            async with httpx.AsyncClient(timeout=30) as c:
                r = await c.post(settings.RPA_FLOW_URL, json={
                    "action": "send", "contact": contact, "content": content,
                })
                data = r.json()
                if not data.get("ok", False):
                    return SendResult(False, data.get("reason", "RPA执行失败"))
                return SendResult(True)
        except httpx.TimeoutException:
            return SendResult(False, "RPA 页面元素定位超时，未找到输入框")
        except Exception as e:
            return SendResult(False, f"RPA发送异常: {e}")


dingtalk = DingTalkConnector()
wechat_rpa = WeChatRPAConnector()


# ---------------------------------------------------------------- 飞书（企业自建应用 · 长连接）
class FeishuConnector:
    """飞书企业自建应用连接器。收发走 feishu_stream_connector（长连接），
    此处只提供 key + 健康检查，供统一入口的 connect/test 接口调用。
    是否真实可用取决于 FEISHU_APP_ID/SECRET 是否已配置。"""
    key = "feishu"

    @property
    def simulated(self) -> bool:
        return not (settings.FEISHU_APP_ID and settings.FEISHU_APP_SECRET)

    async def health_check(self) -> dict:
        if self.simulated:
            return {"ok": True, "simulated": True, "reason": "未配置AppID/Secret，待配置模式"}
        try:
            from ..feishu_stream_connector import _get_token
            token = await _get_token()
            if not token:
                return {"ok": False, "reason": "获取飞书 tenant_access_token 失败，请核对 App ID/Secret"}
            return {"ok": True, "simulated": False}
        except Exception as e:
            return {"ok": False, "reason": f"飞书健康检查异常: {e}"}

    async def send(self, content: str, reply_to: str = "", chat: str = "") -> SendResult:
        return SendResult(False, "飞书发送请走 feishu_stream_connector.send_message")


feishu = FeishuConnector()


# ---------------------------------------------------------------- 微信
class WeChatConnector:
    """微信平台统一入口，按 settings.RPA_MODE 决定主通道：

    wechatauto → 个人微信 PC 客户端真机 RPA（wechat_pc_rpa）
                 读 = SQLCipher 本地库解密，发 = UIA 热激活 + 坐标/OCR
                 已在微信 4.2.1.9 上实测通过（发送回读确认）
    其它        → 企业微信「微信客服」官方 API（收到 kf/sync_msg，发走 kf/send_msg）
                 需要客服账号被授权，未授权时返回 48002，由 send_router 降级到群机器人
    """
    key = "wechat"

    @property
    def mode(self) -> str:
        from ..config import settings
        return (settings.RPA_MODE or "simulated").strip().lower()

    @property
    def rpa_active(self) -> bool:
        if self.mode != "wechatauto":
            return False
        from ..wechat_pc_rpa import wechat_pc
        return wechat_pc.available()

    @property
    def simulated(self) -> bool:
        if self.rpa_active:
            return False
        from .. import wecom_kf_connector as kf
        return not kf.is_configured()

    async def health_check(self) -> dict:
        # 企业微信智能机器人长连接优先级最高：不需要可信IP/备案域名，是层次③的主通道
        from .. import wecom_aibot_connector as aibot
        if aibot.is_configured():
            st = aibot.status()
            if st["running"]:
                return {"ok": True, "simulated": False, "channel": "wecom_aibot",
                        "reason": f"企业微信智能机器人长连接正常（已收 {st['in_count']} 条）"}
            alt_error = st.get("last_error") or "尚未建立连接"
            if self.mode == "wechatauto":
                from ..wechat_pc_rpa import wechat_pc
                hc = wechat_pc.health()
                if hc.get("ok"):
                    hc["channel"] = "rpa"
                    hc["aibot_error"] = alt_error
                    return hc
            from .. import wecom_kf_connector as kf
            alt = await kf.health_check()
            if alt.get("ok"):
                alt["channel"] = "kf"
                alt["aibot_error"] = alt_error
                return alt
            return {"ok": False, "channel": "wecom_aibot",
                    "reason": f"智能机器人未连通：{alt_error}"}
        if self.mode == "wechatauto":
            from ..wechat_pc_rpa import wechat_pc
            hc = wechat_pc.health()
            if hc.get("ok"):
                hc["channel"] = "rpa"
                return hc
            # RPA 不可用时不直接判死，继续试客服 API，让用户看到可用的那条
            from .. import wecom_kf_connector as kf
            alt = await kf.health_check()
            if alt.get("ok"):
                alt["channel"] = "kf"
                alt["rpa_error"] = hc.get("reason", "")
                return alt
            return hc
        from .. import wecom_kf_connector as kf
        return await kf.health_check()

    async def send(self, content: str, reply_to: str = "", chat: str = "",
                   external_userid: str = "") -> SendResult:
        if self.rpa_active:
            from ..wechat_pc_rpa import wechat_pc
            contact = (chat or reply_to or "").strip()
            return await wechat_pc.send(contact, content)
        from .. import wecom_kf_connector as kf
        if not kf.is_configured():
            return SendResult(True, "simulated")
        ok, reason = await kf.send_text(external_userid, content)
        return SendResult(ok, reason)


wechat = WeChatConnector()


# ---------------------------------------------------------------- MQTT 物联网设备
class IotConnector:
    """MQTT 通道：真实 Broker + 真实设备（工具见 tools/mqtt_broker.py、tools/mqtt_device.py）。
    健康状态直接读 mqtt_bridge 的连接状态；是否启用由 MQTT_ENABLED 控制。"""
    key = "iot"

    @property
    def simulated(self) -> bool:
        from ..mqtt_connector import mqtt_bridge
        return not mqtt_bridge.connected

    async def health_check(self) -> dict:
        from ..mqtt_connector import mqtt_bridge
        return mqtt_bridge.health()

    async def send(self, content: str, reply_to: str = "", chat: str = "") -> SendResult:
        from ..mqtt_connector import mqtt_bridge
        device = chat or reply_to
        if not device:
            return SendResult(False, "缺少 MQTT 设备ID")
        ok, reason = mqtt_bridge.publish(device, content)
        return SendResult(ok, reason)


iot = IotConnector()


# ---------------------------------------------------------------- 企业微信（API 通道，与个人微信分开）
class WeComConnector:
    """企业微信 = 官方 API 通道，**不碰本机微信客户端**。

    主通道「智能机器人 · API 模式 · 长连接」（wecom_aibot_connector）：
    单聊 chat_type=1 发 userid，群聊 chat_type=2 发 chatid，无需可信 IP / 备案域名。
    备选「自建应用」（wecom_app_connector）：多数企业被 60020 可信 IP 挡住，仅作同受众兜底。
    与个人微信（wechat / RPA）在平台层就是两个 key，收件人体系完全不同：
        wecom  → 企业通讯录 userid / 群 chatid
        wechat → 本机微信会话名（昵称、群名）
    """
    key = "wecom"

    @property
    def simulated(self) -> bool:
        from .. import wecom_aibot_connector as aibot
        from .. import wecom_app_connector as wapp
        return not (aibot.is_configured() or wapp.is_configured())

    async def health_check(self) -> dict:
        from .. import wecom_aibot_connector as aibot
        if aibot.is_configured():
            st = aibot.status()
            return {
                "ok": bool(st["running"]),
                "simulated": False,
                "channel": "wecom_aibot",
                "reason": (f"智能机器人长连接正常（已收 {st['in_count']} / 已发 {st['out_count']}）"
                           if st["running"] else f"未连通：{st.get('last_error') or '尚未建立连接'}"),
                "status": st,
            }
        from .. import wecom_app_connector as wapp
        if wapp.is_configured():
            return {"ok": True, "simulated": False, "channel": "wecom_app",
                    "reason": "自建应用已配置（受企业可信IP限制，未验证可达）"}
        return {"ok": False, "simulated": True, "channel": "wecom_aibot",
                "reason": "未配置智能机器人 BotID/Secret"}

    async def send(self, content: str, reply_to: str = "", chat: str = "") -> SendResult:
        """reply_to = 企业成员 userid（单聊）。群聊请走 send_router 的 wecom 链。"""
        from .. import wecom_aibot_connector as aibot
        if not aibot.is_configured():
            return SendResult(False, "未配置企业微信智能机器人 BotID/Secret")
        return aibot.send_to_user(reply_to, content)


wecom = WeComConnector()

CONNECTORS = {c.key: c for c in (dingtalk, wechat, feishu, iot, wecom)}
