"""登录态持久化 & 失效 token 处理

覆盖：
1. 后端重启（内存 tokens 清空）后，浏览器手里的旧 token 仍能通过 auth_tokens 表识别；
   /api/me 返回带 account 的资料（前端靠它判断消息归属）。
2. 无效 token 必须返回 401，不能回落成默认资料（以前会变成 gary@xingchen-tech.com，
   没有 account 字段，前端把当前用户当默认账号，站内会话被误过滤、发完消息面板消失）。
3. 登出后 token 立即失效。
"""
from __future__ import annotations

from app import db
from app import main as app_main


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


async def _login(client, account: str, password: str = "pass123456") -> str:
    r = await client.post("/api/auth/login", json={"account": account, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["token"]


async def test_后端重启后旧token仍有效(client):
    db.create_user("gary", "高远", "pass123456", role="admin")
    token = await _login(client, "gary")
    # 模拟后端重启：内存里的 tokens 缓存清空，只剩库里的 auth_tokens
    app_main.tokens.clear()
    r = await client.get("/api/me", headers=_auth(token))
    assert r.status_code == 200, r.text
    prof = r.json()
    assert prof["account"] == "gary" and prof["role"] == "系统管理员"


async def test_无效token返回401而不是默认资料(client):
    r = await client.get("/api/me", headers=_auth("not-a-real-token"))
    assert r.status_code == 401


async def test_登出后token失效(client):
    db.create_user("gary", "高远", "pass123456", role="admin")
    token = await _login(client, "gary")
    await client.post("/api/auth/logout", headers=_auth(token))
    r = await client.get("/api/me", headers=_auth(token))
    assert r.status_code == 401
