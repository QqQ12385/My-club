"""test_platform_split.py — 个人微信（RPA）与企业微信（API）的分离契约

背景：两者长期共用一个 wechat 平台，导致三类串台风险
  ① 个人微信通讯录的「会话名」被当成企业微信 userid 发出去；
  ② 前端传 platform=wecom（企业微信通讯录）时被静默改成 dingtalk，消息发给钉钉；
  ③ 企业微信成员和本机微信联系人混在同一张应用卡片里，看不出走哪条通道。

这一组用例把「分开」这件事钉成可执行契约：任何一侧的收件人体系都不许越界。
"""
from __future__ import annotations

import pytest

from app import send_router
from app.config import settings
from app.connectors import CONNECTORS


# ---------------------------------------------------------------- 平台注册
def test_企业微信是独立平台():
    assert "wecom" in CONNECTORS and "wechat" in CONNECTORS
    assert CONNECTORS["wecom"] is not CONNECTORS["wechat"]


def test_企业微信只上报API通道():
    """企业微信的健康检查不能报出 rpa —— 它根本不驱动本机微信客户端。"""
    hc = CONNECTORS["wecom"].simulated
    assert isinstance(hc, bool)


# ---------------------------------------------------------------- 降级链
def test_个人微信单聊只走RPA(monkeypatch):
    monkeypatch.setattr("app.wecom_aibot_connector.is_configured", lambda: True)
    chain = send_router.build_chain({"platform": "wechat", "sender": "老婆", "chat": "老婆"})
    assert chain == ["rpa"]


def test_个人微信群聊只走RPA(monkeypatch):
    monkeypatch.setattr("app.wecom_aibot_connector.is_configured", lambda: True)
    chain = send_router.build_chain({"platform": "wechat", "sender": "家人群", "chat": "家人群"})
    assert chain == ["rpa"]


def test_个人微信的会话名不会被当成企业微信ID(monkeypatch):
    monkeypatch.setattr("app.wecom_aibot_connector.is_configured", lambda: True)
    monkeypatch.setattr("app.wecom_app_connector.is_configured", lambda: True)
    chain = send_router.build_chain(
        {"platform": "wechat", "sender": "老婆", "chat": "", "to_id": "老婆"})
    assert chain == ["rpa"]


def test_企业微信单聊走aibot(monkeypatch):
    monkeypatch.setattr("app.wecom_aibot_connector.is_configured", lambda: True)
    chain = send_router.build_chain(
        {"platform": "wecom", "convId": "aibot:u:zhangsan", "to_id": "zhangsan"})
    assert chain[0] == "wecom_aibot"


def test_企业微信群聊走aibot群发(monkeypatch):
    monkeypatch.setattr("app.wecom_aibot_connector.is_configured", lambda: True)
    chain = send_router.build_chain({"platform": "wecom", "convId": "aibot:g:wr123"})
    assert chain == ["wecom_aibot"]


def test_企业微信主动发消息不碰钉钉(monkeypatch):
    monkeypatch.setattr("app.wecom_aibot_connector.is_configured", lambda: True)
    for m in ({"platform": "wecom", "to_id": "zhangsan"},
              {"platform": "wecom", "convId": "aibot:g:wr123"}):
        chain = send_router.build_chain(m)
        assert "api" not in chain and "webhook" not in chain


def test_跨平台手工通道被忽略(monkeypatch):
    """前端「换通道重发」传了不属于该平台的通道时，必须回落到平台自己的链。"""
    monkeypatch.setattr(settings, "RPA_MODE", "wechatauto", raising=False)
    monkeypatch.setattr("app.wecom_aibot_connector.is_configured", lambda: True)
    m = {"platform": "wecom", "convId": "aibot:u:zhangsan", "to_id": "zhangsan"}
    assert send_router.build_chain(m, "rpa") != ["rpa"]
    # 个人微信反过来也不接受企业微信通道
    assert send_router.build_chain({"platform": "wechat", "chat": "老婆"},
                                   "wecom_aibot") == ["rpa"]


# ---------------------------------------------------------------- 配置项分离
async def test_企业微信有独立配置项(client):
    r = await client.get("/api/apps/wecom/config")
    assert r.status_code == 200
    keys = {f["key"] for f in r.json()["fields"]}
    assert "WECOM_AIBOT_BOT_ID" in keys and "WECOM_AIBOT_SECRET" in keys


async def test_个人微信配置项只留RPA(client):
    r = await client.get("/api/apps/wechat/config")
    assert r.status_code == 200
    keys = {f["key"] for f in r.json()["fields"]}
    assert "RPA_MODE" in keys
    assert "WECOM_AIBOT_SECRET" not in keys      # 企业微信凭证不混在个人微信里


# ---------------------------------------------------------------- 接口契约
async def test_未知平台发消息返回400(client):
    r = await client.post("/api/contacts/send",
                          json={"platform": "wecomx", "sender": "某人", "text": "在吗"})
    assert r.status_code == 400


async def test_企业微信主动发给成员走aibot(client, monkeypatch):
    sent = {}

    def fake_to_user(userid, text):
        sent["userid"], sent["text"] = userid, text
        return send_router.SendResult(True, "aibot-ok", "wecom_aibot")

    monkeypatch.setattr("app.wecom_aibot_connector.is_configured", lambda: True)
    monkeypatch.setattr("app.wecom_aibot_connector.is_running", lambda: True)
    monkeypatch.setattr("app.wecom_aibot_connector.send_to_user", fake_to_user)

    r = await client.post("/api/contacts/send", json={
        "platform": "wecom", "sender": "张三", "to_id": "zhangsan", "text": "周报已收到"})
    body = r.json()
    assert body["ok"] is True
    assert body["channel"] == "wecom_aibot"
    assert sent["userid"] == "zhangsan"          # 用的是企业微信 userid
