"""gen_api_report.py — 从 FastAPI 路由表自动生成接口清单（Markdown + 独立 HTML）

为什么要有这个脚本：
    答辩材料里「接口清单」是最容易被质疑的一块——手写容易过期、数量对不上、
    改了接口忘了改文档。这里直接读 `app.main:app` 的真实路由表，一次生成两份：
      · 文档/接口清单.md    —— 贴进 Word / 提交仓库
      · 文档/接口清单.html  —— 单文件、无外链，双击即可当答辩展板

用法（在 后端 目录下）：
    .venv\\Scripts\\python.exe tools\\gen_api_report.py
"""
from __future__ import annotations

import html
import pathlib
import re
import sys
import time

BACKEND = pathlib.Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.main import app  # noqa: E402

OUT_DIR = BACKEND.parent / "文档"
XML_PATH = BACKEND / "_test_report.xml"

# 模块 → 中文名（按 /api/ 后第一段归类）
MODULE_CN = {
    "auth": "账号与登录",
    "me": "当前用户",
    "users": "用户与角色",
    "apps": "应用连接与凭证",
    "messages": "消息与会话",
    "thread": "会话明细",
    "files": "文件收发",
    "contacts": "通讯录与一对一发送",
    "ai": "AI 分类与自动回复",
    "ha": "高可用面板",
    "outbox": "可靠投递队列",
    "metrics": "监控指标",
    "health": "健康探针",
    "ingest": "微信入站（带签名）",
    "collector": "采集器（演示）",
    "wecom": "企业微信回调",
    "openapi": "API 文档",
    "docs": "Swagger UI",
    "redoc": "ReDoc",
    "": "首页与静态资源",
}

# 关键能力标注（答辩重点讲这些）
KEY_APIS = {
    ("POST", "/api/contacts/send"): "层次③：向通讯录成员一对一发送",
    ("GET", "/api/contacts/directory"): "层次③：读取平台通讯录",
    ("POST", "/api/contacts/import"): "层次③：通讯录导入本地联系人",
    ("POST", "/api/messages/{mid}/reply"): "闭环：回复 + 主备降级 + 状态回流",
    ("GET", "/api/ha/status"): "高可用：熔断器/评分/积压/自愈事件",
    ("GET", "/api/outbox"): "高可用：失败消息不丢（可靠投递）",
    ("POST", "/api/outbox/{oid}/retry"): "高可用：人工重放死信",
    ("GET", "/api/messages/{mid}/attempts"): "高可用：逐跳发送留痕",
    ("GET", "/api/metrics"): "Prometheus 指标导出",
    ("POST", "/api/ingest/wechat"): "微信 HTTP 入站（HMAC 签名）",
    ("GET", "/api/health/ready"): "就绪探针（容器编排用）",
    ("POST", "/api/auth/login"): "多用户登录与数据隔离",
}

HTTP_METHODS = ("get", "post", "put", "patch", "delete")

# 少数接口没写 docstring，OpenAPI 里只会显示函数名（list_apps 这种）。
# 这里补一份中文标签；只补「显示名」，接口结构仍然完全由路由表自动读出。
LABELS = {
    "/api/auth/login": "账号密码登录，签发 token",
    "/api/auth/logout": "退出登录，吊销 token",
    "/api/auth/register": "注册普通用户",
    "/api/me": "读取当前登录用户资料",
    "/api/users": "用户列表（管理员）",
    "/api/apps": "应用连接状态列表（含接收线程真实运行态）",
    "/api/apps/{key}/connect": "连接应用并启动接收线程",
    "/api/apps/{key}/channel": "切换该应用的发送通道（主/备）",
    "/api/apps/{key}/disconnect": "断开应用并停止接收线程",
    "/api/apps/{key}/test": "测试凭证连通性（不发送消息）",
    "/api/messages": "消息列表（平台/状态/关键字过滤）",
    "/api/messages/{mid}/thread": "某条消息的完整会话上下文",
    "/api/messages/{mid}/reply": "回复消息：走主备降级路由并回流状态",
    "/api/contacts/{cid}": "删除联系人",
    "/api/ai/autoreply": "读取 AI 自动回复开关",
    "/api/ai/classify": "对文本做分类（咨询/待办/告警等）",
    "/api/ai/suggest/{mid}": "为某条消息生成建议回复",
    "/api/ai/summary": "生成当日消息摘要",
    "/api/outbox/{oid}/retry": "人工重放假死信",
    "/api/outbox/{oid}/drop": "人工把队列记录标记为死信",
    "/": "Web 前端入口",
    "/docs": "Swagger UI 在线调试页",
    "/docs/oauth2-redirect": "Swagger OAuth 回调页",
    "/openapi.json": "OpenAPI 3.0 规范（机器可读）",
    "/redoc": "ReDoc 文档页",
    "/{file_path:path}": "前端静态资源（SPA 回退）",
}


def _module_of(path: str) -> str:
    if not path.startswith("/api/"):
        return ""
    seg = path[len("/api/"):].split("/", 1)[0]
    return seg


def _summary(route) -> str:
    path = getattr(route, "path", "")
    doc = (getattr(route.endpoint, "__doc__", "") or "").strip()
    if doc:
        first = doc.splitlines()[0].strip()
        # 没写 docstring 时 FastAPI 会把函数名当摘要，统一替换成中文标签
        if not re.match(r"^[a-z_][a-z0-9_]*$", first):
            return first
    return LABELS.get(path) or getattr(route, "summary", "") or getattr(route, "name", "")


def collect() -> list[dict]:
    rows = []
    for r in app.routes:
        methods = [m.upper() for m in (getattr(r, "methods", None) or set())
                   if m.lower() in HTTP_METHODS]
        if not methods:
            continue
        path = getattr(r, "path", "")
        for m in sorted(methods):
            rows.append({
                "method": m,
                "path": path,
                "summary": _summary(r),
                "module": _module_of(path),
                "key": KEY_APIS.get((m, path), ""),
            })
    rows.sort(key=lambda x: (list(MODULE_CN).index(x["module"])
                             if x["module"] in MODULE_CN else 99,
                             x["path"], x["method"]))
    return rows


def guess_test_stats() -> dict | None:
    """读取 pytest 生成的junit xml，拿到真实通过数（没有就返回 None）。"""
    if not XML_PATH.exists():
        return None
    try:
        import xml.etree.ElementTree as ET
        root = ET.parse(XML_PATH).getroot()
        suites = [root] if root.tag == "testsuite" else list(root)
        total = fails = errs = skip = dur = 0.0
        for s in suites:
            total += int(s.get("tests", 0))
            fails += int(s.get("failures", 0))
            errs += int(s.get("errors", 0))
            skip += int(s.get("skipped", 0))
            dur += float(s.get("time", 0) or 0)
        return {"total": int(total), "failed": int(fails), "error": int(errs),
                "skipped": int(skip), "passed": int(total - fails - errs - skip),
                "duration": round(dur, 2)}
    except Exception:
        return None


def build_markdown(rows: list[dict], stats: dict | None) -> str:
    now = time.strftime("%Y-%m-%d %H:%M")
    paths = len({r["path"] for r in rows})
    L = []
    L.append("# 统一消息管理平台 · 接口清单")
    L.append("")
    L.append(f"> 生成时间：{now}　|　自动生成，来源 `app.main:app` 真实路由表，非手工维护")
    L.append("")
    L.append("## 一、总览")
    L.append("")
    L.append("| 指标 | 数值 |")
    L.append("|---|---|")
    L.append(f"| 接口路径数 | **{paths}** |")
    L.append(f"| 接口操作数（方法+路径） | **{len(rows)}** |")
    L.append(f"| 覆盖业务模块 | **{len({r['module'] for r in rows})}** |")
    if stats:
        L.append(f"| 自动化测试 | **{stats['passed']}/{stats['total']} 通过**"
                 f"（失败 {stats['failed']}，错误 {stats['error']}，耗时 {stats['duration']}s） |")
    L.append("")
    L.append("## 二、按模块统计")
    L.append("")
    L.append("| 模块 | 中文名 | 操作数 |")
    L.append("|---|---|---|")
    counter: dict[str, int] = {}
    for r in rows:
        counter[r["module"]] = counter.get(r["module"], 0) + 1
    for mod, n in sorted(counter.items(),
                         key=lambda kv: list(MODULE_CN).index(kv[0])
                         if kv[0] in MODULE_CN else 99):
        L.append(f"| `{mod or '/'}` | {MODULE_CN.get(mod, mod)} | {n} |")
    L.append("")
    L.append("## 三、逐条清单")
    L.append("")

    current = object()
    for r in rows:
        if r["module"] != current:
            current = r["module"]
            L.append("")
            L.append(f"### {MODULE_CN.get(current, current or '其他')}"
                     f"（`{current or '/'}`）")
            L.append("")
            L.append("| 方法 | 路径 | 功能说明 | 备注 |")
            L.append("|---|---|---|---|")
        note = r["key"]
        L.append(f"| `{r['method']}` | `{r['path']}` | {r['summary']} | {note} |")
    L.append("")
    L.append("## 四、答辩重点接口")
    L.append("")
    L.append("| 方法 | 路径 | 说明 |")
    L.append("|---|---|---|")
    for r in rows:
        if r["key"]:
            L.append(f"| `{r['method']}` | `{r['path']}` | {r['key']} |")
    L.append("")
    return "\n".join(L)


HTML_TPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>统一消息管理平台 · 接口清单</title>
<style>
:root{{--ink:#1b2330;--sub:#5d6b7e;--line:#e3e8ef;--bg:#f6f8fb;--acc:#1f6feb;--key:#0a7d4f}}
*{{box-sizing:border-box}}
body{{margin:0;padding:36px 40px 60px;font:14px/1.7 "Segoe UI","Microsoft YaHei",sans-serif;color:var(--ink);background:#fff}}
h1{{font-size:26px;margin:0 0 6px}}
.sub{{color:var(--sub);font-size:13px;margin-bottom:26px}}
.cards{{display:flex;gap:16px;flex-wrap:wrap;margin-bottom:28px}}
.card{{flex:1 1 150px;background:var(--bg);border:1px solid var(--line);border-radius:10px;padding:14px 18px}}
.card b{{display:block;font-size:26px;color:var(--acc);line-height:1.2}}
.card span{{color:var(--sub);font-size:12px}}
h2{{font-size:17px;margin:34px 0 12px;padding-left:10px;border-left:4px solid var(--acc)}}
table{{width:100%;border-collapse:collapse;font-size:13px}}
th{{background:var(--bg);text-align:left;padding:9px 10px;border-bottom:2px solid var(--line);font-weight:600;color:var(--sub)}}
td{{padding:8px 10px;border-bottom:1px solid var(--line);vertical-align:top}}
tr:hover td{{background:#fafcff}}
code{{font-family:Consolas,monospace;font-size:12.5px}}
.m{{display:inline-block;min-width:52px;text-align:center;border-radius:5px;padding:1px 7px;font-size:11.5px;font-weight:600;color:#fff}}
.get{{background:#1f6feb}}.post{{background:#0a7d4f}}.patch{{background:#b26a00}}.delete{{background:#b4232c}}.put{{background:#6f42c1}}
.key{{color:var(--key);font-weight:600}}
footer{{margin-top:40px;color:var(--sub);font-size:12px}}
@media print{{body{{padding:12px}} .card{{break-inside:avoid}} tr{{break-inside:avoid}}}}
</style></head><body>
<h1>统一消息管理平台 · 接口清单</h1>
<div class="sub">生成时间 {now}　|　自动读取 FastAPI 路由表生成，非手工维护</div>
<div class="cards">
  <div class="card"><b>{paths}</b><span>接口路径</span></div>
  <div class="card"><b>{ops}</b><span>接口操作（方法+路径）</span></div>
  <div class="card"><b>{modules}</b><span>业务模块</span></div>
  <div class="card"><b>{passed}</b><span>自动化测试通过</span></div>
</div>
{body}
<footer>由 tools/gen_api_report.py 生成　·　数据来源 app.main:app</footer>
</body></html>
"""


def build_html(rows: list[dict], stats: dict | None) -> str:
    now = time.strftime("%Y-%m-%d %H:%M")
    paths = len({r["path"] for r in rows})
    modules = len({r["module"] for r in rows})
    chunks = []
    current = None
    first = True
    for r in rows:
        if first or r["module"] != current:
            if not first:
                chunks.append("</table>")
            first = False
            current = r["module"]
            chunks.append(f"<h2>{html.escape(MODULE_CN.get(current, current or '其他'))}"
                          f"　<code>{html.escape(current or '/')}</code></h2>")
            chunks.append("<table><tr><th style='width:80px'>方法</th>"
                          "<th style='width:38%'>路径</th><th>功能说明</th><th>备注</th></tr>")
        m = r["method"].lower()
        note = f"<span class='key'>{html.escape(r['key'])}</span>" if r["key"] else ""
        chunks.append(
            f"<tr><td><span class='m {m}'>{r['method']}</span></td>"
            f"<td><code>{html.escape(r['path'])}</code></td>"
            f"<td>{html.escape(r['summary'])}</td><td>{note}</td></tr>")
    chunks.append("</table>")
    return HTML_TPL.format(
        now=now, paths=paths, ops=len(rows), modules=modules,
        passed=(f"{stats['passed']}/{stats['total']}" if stats else "—"),
        body="\n".join(chunks))


def main() -> None:
    rows = collect()
    stats = guess_test_stats()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    md = OUT_DIR / "接口清单.md"
    ht = OUT_DIR / "接口清单.html"
    md.write_text(build_markdown(rows, stats), encoding="utf-8")
    ht.write_text(build_html(rows, stats), encoding="utf-8")

    paths = len({r["path"] for r in rows})
    print(f"[OK] 接口路径 {paths} 条 / 操作 {len(rows)} 个 / 模块 {len({r['module'] for r in rows})} 个")
    print(f"[OK] 测试统计：{stats}" if stats else "[--] 未找到 _test_report.xml，跳过测试统计")
    print(f"[OK] {md}")
    print(f"[OK] {ht}")


if __name__ == "__main__":
    main()
