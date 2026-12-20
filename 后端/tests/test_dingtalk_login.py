"""钉钉扫码登录（OAuth）回归测试

覆盖线上登录故障修复：
1. 线上公网域名访问时 redirect_uri 自动取当前域名（不再回跳 localhost）；
2. state 落库、一次性、带过期时间，重复/伪造 state 被拒；
3. 回调成功页把 token 写入同源 localStorage（key 与前端 api.js 一致）并整页跳回原页；
4. 演示模式扫码进入管理员账号；普通模式按 unionId 创建/复用账号；
5. DINGTALK_SEND_ENABLED=0 时线上禁止用登录凭据外发钉钉消息。
"""
from __future__ import annotations

import re
import urllib.parse

from app import db
from app import dingtalk_oauth as dt_oauth
from app import send_router
from app.config import settings


def _fake_request(host="unified-msg-center.app.workbuddy.host", proto="https"):
    class _URL:
        scheme = proto

    class _Req:
        headers = {"x-forwarded-host": host, "x-forwarded-proto": proto, "host": host}
        url = _URL()

    return _Req()


def test_线上域名访问时回调地址用线上域名(monkeypatch):
    monkeypatch.setattr(settings, "DINGTALK_LOGIN_REDIRECT",
                        "http://localhost:8080/api/auth/dingtalk/callback")
    assert dt_oauth.redirect_uri_for(_fake_request()) == (
        "https://unified-msg-center.app.workbuddy.host/api/auth/dingtalk/callback")


def test_本地访问保持本机回调(monkeypatch):
    monkeypatch.setattr(settings, "DINGTALK_LOGIN_REDIRECT",
                        "http://localhost:8080/api/auth/dingtalk/callback")
    req = _fake_request(host="localhost:8080", proto="http")
    assert dt_oauth.redirect_uri_for(req) == "http://localhost:8080/api/auth/dingtalk/callback"


async def test_授权url接口返回线上回调与state(client, monkeypatch):
    monkeypatch.setattr(settings, "DINGTALK_APP_KEY", "ding-test-key")
    monkeypatch.setattr(settings, "DINGTALK_APP_SECRET", "test-secret")
    monkeypatch.setattr(settings, "DINGTALK_LOGIN_REDIRECT",
                        "http://localhost:8080/api/auth/dingtalk/callback")
    r = await client.get(
        "/api/auth/dingtalk/url?return_to=/?sharecode=CP2G33PWVJ",
        headers={"x-forwarded-host": "unified-msg-center.app.workbuddy.host",
                 "x-forwarded-proto": "https", "host": "unified-msg-center.app.workbuddy.host"})
    assert r.status_code == 200, r.text
    data = r.json()
    q = urllib.parse.parse_qs(urllib.parse.urlparse(data["url"]).query)
    assert q["redirect_uri"][0] == (
        "https://unified-msg-center.app.workbuddy.host/api/auth/dingtalk/callback")
    assert q["client_id"][0] == "ding-test-key"
    assert q["state"][0] == data["state"]
    saved = db.pop_oauth_state(data["state"])
    assert saved and saved["return_to"] == "/?sharecode=CP2G33PWVJ"


async def test_不安全回跳地址回落到首页(client, monkeypatch):
    monkeypatch.setattr(settings, "DINGTALK_APP_KEY", "k")
    monkeypatch.setattr(settings, "DINGTALK_APP_SECRET", "s")
    for bad in ("https://evil.com/x", "//evil.com/x", "/\\evil.com", ""):
        r = await client.get("/api/auth/dingtalk/url", params={"return_to": bad})
        assert r.status_code == 200, r.text
        saved = db.pop_oauth_state(r.json()["state"])
        assert saved and saved["return_to"] == "/", bad


async def test_回调成功写入localStorage并跳回原页_重放被拒(client, monkeypatch):
    db.create_user("gary", "高远", "demo123", role="admin")
    monkeypatch.setattr(settings, "DINGTALK_APP_KEY", "k")
    monkeypatch.setattr(settings, "DINGTALK_APP_SECRET", "s")
    monkeypatch.setattr(settings, "DINGTALK_LOGIN_AS_ADMIN", "1")

    async def fake_exchange(code):
        assert code == "xyz"
        return {"unionId": "union-abc", "openId": "open-abc", "nick": "测试用户"}

    monkeypatch.setattr(dt_oauth, "exchange_user", fake_exchange)

    r = await client.get("/api/auth/dingtalk/url?return_to=/?sharecode=ABC")
    state = r.json()["state"]
    r2 = await client.get(f"/api/auth/dingtalk/callback?code=xyz&state={state}")
    assert r2.status_code == 200
    html = r2.text
    assert "umc_token_vue" in html
    assert 'location.replace("/?sharecode=ABC")' in html
    m = re.search(r'"token":\s*"([^"]+)"', html)
    assert m, html[:500]
    token = m.group(1)

    me = await client.get("/api/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200, me.text
    assert me.json()["account"] == "gary"

    # 同一个 state 重放：必须拒绝且不再签发
    r3 = await client.get(f"/api/auth/dingtalk/callback?code=xyz&state={state}")
    assert r3.status_code == 200
    assert "登录请求已失效" in r3.text


async def test_伪造state与缺少授权码的友好错误页(client, monkeypatch):
    monkeypatch.setattr(settings, "DINGTALK_APP_KEY", "k")
    monkeypatch.setattr(settings, "DINGTALK_APP_SECRET", "s")
    r = await client.get("/api/auth/dingtalk/callback?code=x&state=not-exist")
    assert r.status_code == 200 and "登录请求已失效" in r.text and "返回登录页" in r.text

    r = await client.get("/api/auth/dingtalk/url")
    state = r.json()["state"]
    r2 = await client.get(f"/api/auth/dingtalk/callback?state={state}")
    assert r2.status_code == 200 and "未收到授权码" in r2.text
    # 校验失败后 state 已消费，不能复用
    r3 = await client.get(f"/api/auth/dingtalk/callback?code=x&state={state}")
    assert "登录请求已失效" in r3.text


async def test_普通模式按unionid创建并复用账号(client, monkeypatch):
    db.create_user("gary", "高远", "demo123", role="admin")
    # 管理员账号已绑定其他 unionId，后来的新钉钉用户应创建普通账号并复用
    db.execute("UPDATE users SET dingtalk_unionid='union-other' WHERE account='gary'")
    monkeypatch.setattr(settings, "DINGTALK_APP_KEY", "k")
    monkeypatch.setattr(settings, "DINGTALK_APP_SECRET", "s")
    monkeypatch.setattr(settings, "DINGTALK_LOGIN_AS_ADMIN", "0")

    async def fake_exchange(code):
        return {"unionId": "union-new-12345678", "openId": "open-1", "nick": "张三"}

    monkeypatch.setattr(dt_oauth, "exchange_user", fake_exchange)

    for _ in range(2):
        st = (await client.get("/api/auth/dingtalk/url")).json()["state"]
        resp = await client.get(f"/api/auth/dingtalk/callback?code=c&state={st}")
        assert resp.status_code == 200 and "umc_token_vue" in resp.text
    users = db.query("SELECT account, name, role, dingtalk_unionid FROM users WHERE dingtalk_unionid=?",
                     ("union-new-12345678",))
    assert len(users) == 1 and users[0]["role"] == "user" and users[0]["name"] == "张三"


async def test_首次扫码绑定管理员账号(client, monkeypatch):
    db.create_user("gary", "高远", "demo123", role="admin")
    monkeypatch.setattr(settings, "DINGTALK_APP_KEY", "k")
    monkeypatch.setattr(settings, "DINGTALK_APP_SECRET", "s")
    monkeypatch.setattr(settings, "DINGTALK_LOGIN_AS_ADMIN", "0")

    async def fake_exchange(code):
        return {"unionId": "union-first", "openId": "o", "nick": "管理员本人"}

    monkeypatch.setattr(dt_oauth, "exchange_user", fake_exchange)
    st = (await client.get("/api/auth/dingtalk/url")).json()["state"]
    resp = await client.get(f"/api/auth/dingtalk/callback?code=c&state={st}")
    assert resp.status_code == 200 and "umc_token_vue" in resp.text
    gary = db.get_user_by_account("gary")
    assert gary["dingtalk_unionid"] == "union-first"


def test_外发总闸关闭时钉钉通道不可用(monkeypatch):
    monkeypatch.setattr(settings, "DINGTALK_SEND_ENABLED", "0")
    assert send_router._channel_ready("dingtalk", "api", {}) is False
    assert send_router._channel_ready("dingtalk", "webhook", {}) is False
    monkeypatch.setattr(settings, "DINGTALK_SEND_ENABLED", "1")
    assert send_router._channel_ready("dingtalk", "api", {}) is True
