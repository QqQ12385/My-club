"""线上网关鉴权兼容测试：X-Umc-Token / umc_token Cookie 通道

线上 WorkBuddy 托管网关会给应用注入自己的 Authorization: Bearer，
把前端发来的 Authorization 覆盖掉，导致登录后 /api/me 等接口全部 401、
前端清 token 被弹回登录页。后端因此支持 X-Umc-Token 请求头与 umc_token
Cookie 两条通道，统一归一成 Authorization 后交给原有接口逻辑。
"""
from __future__ import annotations

from app import db
from app import main as m


def _seed_admin():
    db.create_user("gary", "高远", "demo123", role="admin")


async def test_登录写入umc_token_cookie且X_Umc_Token可鉴权(client):
    _seed_admin()
    r = await client.post("/api/auth/login", json={"account": "gary", "password": "demo123"})
    assert r.status_code == 200
    token = r.json()["token"]
    assert "umc_token=" in (r.headers.get("set-cookie") or "")
    # 模拟线上网关：Authorization 被替换为网关自己的 Bearer，本系统 token 只放在 X-Umc-Token
    client.cookies.clear()
    r2 = await client.get("/api/me", headers={
        "Authorization": "Bearer gateway-own-token", "X-Umc-Token": token})
    assert r2.status_code == 200 and r2.json()["account"] == "gary"
    # 管理员接口同样识别
    r3 = await client.get("/api/users", headers={
        "Authorization": "Bearer gateway-own-token", "X-Umc-Token": token})
    assert r3.status_code == 200


async def test_仅凭umc_token_cookie也能通过鉴权(client):
    _seed_admin()
    r = await client.post("/api/auth/login", json={"account": "gary", "password": "demo123"})
    assert r.status_code == 200
    # 清掉 X-Umc-Token，只保留 Cookie；Authorization 仍是网关的假 token
    r2 = await client.get("/api/me", headers={"Authorization": "Bearer gateway-own-token"})
    assert r2.status_code == 200 and r2.json()["account"] == "gary"


async def test_只有网关token且无本系统token时仍返回401(client):
    _seed_admin()
    r = await client.post("/api/auth/login", json={"account": "gary", "password": "demo123"})
    assert r.status_code == 200
    client.cookies.clear()
    r2 = await client.get("/api/me", headers={"Authorization": "Bearer gateway-own-token"})
    assert r2.status_code == 401


async def test_退出登录清除cookie并吊销token(client):
    _seed_admin()
    r = await client.post("/api/auth/login", json={"account": "gary", "password": "demo123"})
    token = r.json()["token"]
    r2 = await client.post("/api/auth/logout", headers={"X-Umc-Token": token})
    assert r2.status_code == 200
    sc = (r2.headers.get("set-cookie") or "").lower()
    assert "umc_token=" in sc and "max-age=0" in sc
    client.cookies.clear()
    r3 = await client.get("/api/me", headers={
        "Authorization": "Bearer gateway-own-token", "X-Umc-Token": token})
    assert r3.status_code == 401


def test_钉钉回调成功页写入umc_token_cookie():
    resp = m._dingtalk_login_page(True, "/", token="ding-token-xyz")
    sc = resp.headers.get("set-cookie") or ""
    assert "umc_token=ding-token-xyz" in sc
