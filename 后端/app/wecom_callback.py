"""wecom_callback.py — 企业微信「接收消息服务器URL」回调处理

用途只有一个但很关键：企业微信要求自建应用在能配置「企业可信IP」之前，
必须先把「可信域名」或「接收消息服务器URL」配好。可信域名需要域名归属验证，
所以这里走 URL 方式。

配置时企业微信会发一个 GET 请求过来验证，必须原样回出解密后的 echostr，
否则保存会报「回调地址校验失败」。

配置项（.env）：
  WECOM_CALLBACK_TOKEN     自定义 Token（可随意填，要与后台填的一致）
  WECOM_CALLBACK_AES_KEY   43 位 EncodingAESKey（要与后台填的一致）
"""
from __future__ import annotations

import logging
import xml.etree.ElementTree as ET

from . import wecom_crypto
from .config import settings

log = logging.getLogger("wecom-callback")


def is_configured() -> bool:
    return bool(settings.WECOM_CALLBACK_TOKEN and settings.WECOM_CALLBACK_AES_KEY)


def verify_url(msg_signature: str, timestamp: str, nonce: str, echostr: str) -> tuple[bool, str]:
    """校验 URL 有效性。返回 (是否通过, 应当返回给企业微信的内容)。"""
    if not is_configured():
        return False, "未配置 WECOM_CALLBACK_TOKEN / WECOM_CALLBACK_AES_KEY"
    expect = wecom_crypto.signature(settings.WECOM_CALLBACK_TOKEN, timestamp, nonce, echostr)
    if msg_signature != expect:
        log.warning("回调签名不匹配：收到 %s 期望 %s", msg_signature, expect)
        return False, "signature mismatch"
    try:
        plain = wecom_crypto.decrypt_message(
            echostr, settings.WECOM_CALLBACK_AES_KEY, settings.WECOM_CORP_ID)
    except Exception as e:
        log.warning("echostr 解密失败: %s", e)
        return False, f"decrypt failed: {e}"
    log.info("接收消息服务器 URL 验证通过，echostr=%s", plain)
    return True, plain


def parse_pushed(body: str, msg_signature: str, timestamp: str, nonce: str) -> dict | None:
    """解析企业微信推送的消息（加密 XML）。本项目用 sync_msg 轮询收消息，
    这里只做解密记录，避免和轮询重复入库。"""
    try:
        root = ET.fromstring(body)
    except Exception as e:
        log.warning("回调 XML 解析失败: %s", e)
        return None
    encrypt = root.findtext("Encrypt") or ""
    if not encrypt:
        return None
    expect = wecom_crypto.signature(settings.WECOM_CALLBACK_TOKEN, timestamp, nonce, encrypt)
    if msg_signature != expect:
        log.warning("推送签名不匹配，丢弃")
        return None
    try:
        plain = wecom_crypto.decrypt_message(
            encrypt, settings.WECOM_CALLBACK_AES_KEY, settings.WECOM_CORP_ID)
    except Exception as e:
        log.warning("推送解密失败: %s", e)
        return None
    try:
        inner = ET.fromstring(plain)
        info = {tag: (inner.findtext(tag) or "") for tag in
                ("MsgType", "Event", "FromUserName", "Content", "CreateTime", "MsgId")}
        info["raw"] = plain
        log.info("收到回调推送: %s", info)
        return info
    except Exception:
        return {"raw": plain}
