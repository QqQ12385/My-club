# -*- coding: utf-8 -*-
import json, socket
from pathlib import Path
import httpx

out = {}
s = socket.socket()
s.settimeout(2)
out["port8080_open"] = (s.connect_ex(("127.0.0.1", 8080)) == 0)
s.close()
for p in ("/api/health", "/api/apps", "/docs"):
    try:
        r = httpx.get("http://127.0.0.1:8080" + p, timeout=5)
        out[p] = {"status": r.status_code, "body": r.text[:300]}
    except Exception as e:
        out[p] = f"ERR {type(e).__name__}: {e}"
Path(__file__).with_name("_check8080.txt").write_text(
    json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
print("ok")
