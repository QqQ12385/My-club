# -*- coding: utf-8 -*-
"""企业微信连通性探测：公网出口IP / token / 通讯录 / 应用消息"""
import json, sys, io
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import httpx

env = {}
for line in (Path(__file__).resolve().parent / ".env").read_text(encoding="utf-8").splitlines():
    line = line.strip()
    if not line or line.startswith("#") or "=" not in line:
        continue
    k, v = line.split("=", 1)
    env[k.strip()] = v.split("#")[0].strip()

CORP = env.get("WECOM_CORP_ID", "")
SEC = env.get("WECOM_APP_SECRET") or env.get("WECOM_KF_SECRET", "")
AGENT = env.get("WECOM_AGENT_ID", "")
KF_SEC = env.get("WECOM_KF_SECRET", "")

out = {"corp": CORP, "agent": AGENT, "secret_len": len(SEC), "kf_secret_len": len(KF_SEC)}

with httpx.Client(timeout=15) as c:
    for url in ("https://api.ipify.org?format=json", "https://myip.ipip.net/json"):
        try:
            out["public_ip_" + url.split("/")[2]] = c.get(url).text[:200]
        except Exception as e:
            out["public_ip_" + url.split("/")[2]] = f"ERR {e}"

    B = "https://qyapi.weixin.qq.com/cgi-bin"
    # 1. token（应用 secret）
    r = c.get(f"{B}/gettoken", params={"corpid": CORP, "corpsecret": SEC})
    out["gettoken"] = r.json()
    tok = r.json().get("access_token", "")

    if tok:
        # 2. 通讯录：部门列表
        r = c.get(f"{B}/department/list", params={"access_token": tok})
        out["department_list"] = {"errcode": r.json().get("errcode"),
                                  "errmsg": r.json().get("errmsg"),
                                  "n": len(r.json().get("department", []) or [])}
        depts = r.json().get("department", []) or []
        # 3. 部门成员
        if depts:
            d = depts[0].get("id")
            r = c.get(f"{B}/user/simplelist",
                      params={"access_token": tok, "department_id": d})
            out["user_simplelist"] = r.json() if len(json.dumps(r.json())) < 3000 else {
                "errcode": r.json().get("errcode"), "errmsg": r.json().get("errmsg")}
        # 4. 应用消息发送（to self corp user list）
        users = []
        try:
            users = [u.get("userid") for u in (out.get("user_simplelist", {}) or {}).get("userlist", [])]
        except Exception:
            pass
        out["candidates"] = users
        if users:
            r = c.post(f"{B}/message/send", params={"access_token": tok},
                       json={"touser": users[0], "msgtype": "text",
                             "agentid": int(AGENT or 0),
                             "text": {"content": "统一消息中心 · 企业微信通道连通性测试"}})
            out["message_send"] = r.json()
        # 5. 整份通讯录（user/list 带 detail）
        r = c.get(f"{B}/user/list", params={"access_token": tok, "department_id": 1})
        out["user_list"] = {"errcode": r.json().get("errcode"), "errmsg": r.json().get("errmsg")}

    # 6. 客服 secret 单独试（可能与应用 secret 相同）
    if KF_SEC and KF_SEC != SEC:
        r = c.get(f"{B}/gettoken", params={"corpid": CORP, "corpsecret": KF_SEC})
        out["gettoken_kf"] = {"errcode": r.json().get("errcode"), "errmsg": r.json().get("errmsg")}

Path(__file__).resolve().parent.joinpath("_wecom_probe.txt").write_text(
    json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
print("done")
