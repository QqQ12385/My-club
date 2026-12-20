# -*- coding: utf-8 -*-
"""查询当前公网出口 IP（企业微信「企业可信IP」需要登记这个地址）
用法：双击运行或在项目根目录执行
    .venv\\Scripts\\python.exe 后端\\tools_查公网IP.py
"""
import json
import sys

import httpx

SOURCES = [
    ("企业微信接口回显", None),   # 用一次无参数调用让企微告诉我们 IP，最准
    ("ipify", "https://api.ipify.org?format=json"),
    ("ipinfo", "https://ipinfo.io/json"),
]

ip = ""

# 最可靠：企业微信自己在报错里回显 from ip
try:
    from pathlib import Path
    env = Path(__file__).resolve().parent / ".env"
    kv = {}
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                kv[k.strip()] = v.strip()
    cid = kv.get("WECOM_CORP_ID", "")
    sec = kv.get("WECOM_KF_SECRET", "")
    if cid and sec:
        r = httpx.get("https://qyapi.weixin.qq.com/cgi-bin/gettoken",
                      params={"corpid": cid, "corpsecret": sec + "x"}, timeout=10)
        msg = r.json().get("errmsg", "")
        if "from ip:" in msg:
            ip = msg.split("from ip:")[1].split(",")[0].strip()
            print(f"企业微信看到的来源 IP：{ip}")
except Exception as e:
    print(f"企微回显失败：{e}")

if not ip:
    for name, url in SOURCES[1:]:
        try:
            r = httpx.get(url, timeout=8)
            data = r.json()
            ip = data.get("ip") or data.get("query") or ""
            if ip:
                print(f"来源 {name}：{ip}")
                break
        except Exception:
            continue

if ip:
    print()
    print("请把这个 IP 填到：企业微信管理后台 → 应用管理 → 统一消息中心 → 企业可信IP")
    print(f"  {ip}")
else:
    print("未能获取公网 IP，请手动打开 https://api.ipify.org 查看")
