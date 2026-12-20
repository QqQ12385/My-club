"""wecom_bot.py — 企业微信「群机器人」Webhook（真实发送通道）

为什么用它：
  企业微信要求回调域名必须是「企业主体域名」（自有域名 + 备案），
  未认证企业 / 没有域名时无法配置「接收消息服务器URL」，也就无法解锁
  「企业可信IP → 可调用接口的应用 → 微信客服 API」这条链。
  群机器人 Webhook 是唯一零门槛的官方发送通道：不需要认证、不需要域名、
  不需要可信IP，直接把消息推到企业微信群里。

能力边界（如实说明）：
  ✅ 能发：文本 / markdown / 图片 / 文件，真实出现在企业微信群
  ❌ 不能收：群机器人是单向的，微信侧的入站消息仍走采集通道

配置：WECOM_BOT_WEBHOOK=https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=xxx
"""
from __future__ import annotations

import logging

import httpx

from .config import settings

log = logging.getLogger("wecom-bot")


def is_configured() -> bool:
    return bool(settings.WECOM_BOT_WEBHOOK)


async def send_text(content: str, mentioned: list[str] | None = None) -> tuple[bool, str]:
    """向群机器人推送文本。返回 (是否成功, 失败原因)。"""
    if not is_configured():
        return False, "未配置 WECOM_BOT_WEBHOOK（企业微信群机器人地址）"
    body: dict = {"msgtype": "text", "text": {"content": (content or "")[:2048]}}
    if mentioned:
        body["text"]["mentioned_list"] = mentioned
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.post(settings.WECOM_BOT_WEBHOOK, json=body)
            data = r.json()
    except Exception as e:
        return False, f"群机器人推送异常: {e}"
    if data.get("errcode") != 0:
        hint = {
            93000: "Webhook 地址无效（key 错误或机器人已删除）",
            45009: "该机器人发送频率超限（20 条/分钟）",
        }.get(data.get("errcode"), "")
        return False, f"errcode={data.get('errcode')} {data.get('errmsg', '')} {hint}".strip()
    return True, ""


async def health_check() -> dict:
    if not is_configured():
        return {"ok": False, "reason": "未配置群机器人 Webhook"}
    # 群机器人没有查询接口，配置了即视为可用（发送时会真实校验）
    return {"ok": True, "mode": "webhook"}
