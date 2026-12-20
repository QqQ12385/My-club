"""config.py — 读取 .env 配置"""
import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")


class Settings:
    DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "")
    DEEPSEEK_BASE_URL = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
    DEEPSEEK_MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")

    DINGTALK_WEBHOOK = os.getenv("DINGTALK_WEBHOOK", "")
    DINGTALK_SECRET = os.getenv("DINGTALK_SECRET", "")

    # 钉钉企业内部应用（Stream 模式，可收可发）
    DINGTALK_APP_KEY = os.getenv("DINGTALK_APP_KEY", "")
    DINGTALK_APP_SECRET = os.getenv("DINGTALK_APP_SECRET", "")
    # 钉钉真实外发总闸：0=禁用真实 API/Webhook/dws 发送（线上演示仅用凭据做扫码登录），默认 1
    DINGTALK_SEND_ENABLED = os.getenv("DINGTALK_SEND_ENABLED", "1")

    # 钉钉扫码登录（OAuth 授权登录）：corpId 在开放平台「首页-组织信息」查看
    DINGTALK_CORP_ID = os.getenv("DINGTALK_CORP_ID", "")
    DINGTALK_LOGIN_REDIRECT = os.getenv("DINGTALK_LOGIN_REDIRECT",
                                        "http://localhost:8080/api/auth/dingtalk/callback")
    # 线上演示模式：1=钉钉扫码成功后统一进入演示管理员账号（能看全部演示数据），
    # 0=按 unionId 映射/自动建普通用户。线上 .env 设为 1，本地/正式环境保持 0。
    DINGTALK_LOGIN_AS_ADMIN = os.getenv("DINGTALK_LOGIN_AS_ADMIN", "0")

    # 线上演示实例开关（仅 _deploy_online/.env 打开；本地/测试默认 0，保持纯真实数据）：
    # DEMO_SEED=1 首次启动注入脱敏演示会话/联系人（仅在库内无数据时执行一次）；
    # DEMO_SIMULATE_SEND=1 演示环境发送走模拟通道，明确标记「未真实外发」，不触碰任何真实平台。
    DEMO_SEED = os.getenv("DEMO_SEED", "0")
    DEMO_SIMULATE_SEND = os.getenv("DEMO_SIMULATE_SEND", "0")

    # 钉钉官方 dws CLI（本人 OAuth 身份）：
    # 机器人 Stream 只能收到 @机器人 的群消息；dws 以本人身份读所在群全部消息、
    # 列群成员、以本人身份回复群消息 / 私聊群成员 / 撤回本人消息。
    DWS_ENABLED = os.getenv("DWS_ENABLED", "1")
    DWS_CLI_JS = os.getenv("DWS_CLI_JS",
                           r"D:\dws\node_modules\dingtalk-workspace-cli\bin\dws.js")
    DWS_NODE = os.getenv("DWS_NODE", "")
    DWS_POLL_SECONDS = int(os.getenv("DWS_POLL_SECONDS", "6"))
    # 首次启动回看窗口（小时）：重启后游标从头算，但已入库消息按 msg_key 去重；
    # 48h 能覆盖「昨天群里聊过、今天打开网页演示」的场景
    DWS_BOOT_HOURS = float(os.getenv("DWS_BOOT_HOURS", "48"))
    DWS_GROUP_REFRESH_SECONDS = int(os.getenv("DWS_GROUP_REFRESH_SECONDS", "300"))
    DWS_MEMBER_REFRESH_SECONDS = int(os.getenv("DWS_MEMBER_REFRESH_SECONDS", "1800"))

    # 飞书企业自建应用（长连接模式，可收可发）
    FEISHU_APP_ID = os.getenv("FEISHU_APP_ID", "")
    FEISHU_APP_SECRET = os.getenv("FEISHU_APP_SECRET", "")

    # 飞书显示名映射：open_id -> 显示名（逗号分隔多组，冒号分隔键值）
    # 例：ou_xxx=张三,ou_yyy=李四 —— 飞书通讯录接口只返回注册姓名，无昵称字段，
    # 用此映射把发送人在统一消息中心显示成自定义名字（可随改随生效）
    FEISHU_NAME_MAP = os.getenv("FEISHU_NAME_MAP", "")

    # 企业微信「微信客服」API（官方通道，能对外部个人微信用户收发）
    # corpId：我的企业 → 企业信息 → 企业ID
    # kf secret：应用管理 → 微信客服 → API → Secret
    # kf id：微信客服 → 账号管理 → 客服账号ID（wk 开头，留空则自动取第一个）
    WECOM_CORP_ID = os.getenv("WECOM_CORP_ID", "")
    WECOM_KF_SECRET = os.getenv("WECOM_KF_SECRET", "")
    WECOM_KF_ID = os.getenv("WECOM_KF_ID", "")

    # 企业微信「自建应用」通道（层次③：对通讯录成员一对一收发）
    # agentid + secret 在 应用管理 → 自建应用 → 统一消息中心 里查看
    # 发送前必须把本机公网出口 IP 加进「企业可信IP」，否则报 60020
    WECOM_AGENT_ID = os.getenv("WECOM_AGENT_ID", "")
    WECOM_APP_SECRET = os.getenv("WECOM_APP_SECRET", "")

    # 企业微信「接收消息服务器URL」回调（用于通过回调地址校验，从而解锁可信IP配置）
    # Token / EncodingAESKey 由我们自定义，企业微信后台填一样的即可
    WECOM_CALLBACK_TOKEN = os.getenv("WECOM_CALLBACK_TOKEN", "")
    WECOM_CALLBACK_AES_KEY = os.getenv("WECOM_CALLBACK_AES_KEY", "")

    # 企业微信群机器人 Webhook（零门槛的真实发送通道，不需要认证/域名/可信IP）
    # 获取：企业微信客户端 → 任意群 → 右上角「…」→ 群机器人 → 添加 → 复制 Webhook 地址
    WECOM_BOT_WEBHOOK = os.getenv("WECOM_BOT_WEBHOOK", "")

    # 企业微信「智能机器人 · API 模式 · 长连接」（层次③的主推通道）
    # 获取：企业微信后台 → 智能专区 → 智能机器人 → 创建 → API 模式 → 使用长连接
    # 优势：不需要公网 IP / 备案域名 / 消息加解密，绕开自建应用的 60020 可信IP拦截
    WECOM_AIBOT_BOT_ID = os.getenv("WECOM_AIBOT_BOT_ID", "")
    WECOM_AIBOT_SECRET = os.getenv("WECOM_AIBOT_SECRET", "")

    RPA_MODE = os.getenv("RPA_MODE", "simulated")
    # 个人微信 RPA 发送总闸：0=禁止（默认），1=允许。
    # 默认关闭，避免任何测试、后台重投、AI 自动回复把消息发到真实联系人或群。
    # 需要现场演示真机发送时，显式改成 1 并重启后端。
    WECHAT_RPA_SEND_ENABLED = os.getenv("WECHAT_RPA_SEND_ENABLED", "0")
    RPA_FLOW_URL = os.getenv("RPA_FLOW_URL", "")

    # ================= 高可用（HA）参数 =================
    HA_ENABLED = os.getenv("HA_ENABLED", "1")              # 1=启用熔断/看门狗/Outbox 重投
    # Outbox 自动重投开关。默认 0：只允许界面人工重放。
    # 原因见 2026-12-02 事故：历史积压的 next_at 早已过期，后端一重启 worker 就判定「到期」，
    # 批量外发到真实群/人。自动重投必须在确认收件人无误后再手动打开。
    OUTBOX_AUTO_RETRY = os.getenv("OUTBOX_AUTO_RETRY", "0")
    HA_FAIL_THRESHOLD = int(os.getenv("HA_FAIL_THRESHOLD", "3"))   # 连续失败几次打开熔断
    HA_OPEN_SECONDS = float(os.getenv("HA_OPEN_SECONDS", "15"))    # 熔断冷却秒数（失败翻倍，上限60）
    HA_RETRIES = int(os.getenv("HA_RETRIES", "2"))         # 单通道瞬时故障重试次数
    HA_TIMEOUT = float(os.getenv("HA_TIMEOUT", "20"))      # 单次发送超时（秒）
    HA_CONCURRENCY = int(os.getenv("HA_CONCURRENCY", "6")) # 每通道最大并发（舱壁）
    HA_RATE = float(os.getenv("HA_RATE", "20"))            # 每通道 QPS
    HA_BURST = float(os.getenv("HA_BURST", "40"))          # 每通道突发容量
    HA_WATCHDOG_SECONDS = int(os.getenv("HA_WATCHDOG_SECONDS", "30"))  # 看门狗巡检间隔

    # 成功率统计窗口（小时）。默认 24：只算当天，昨天调试的失败不背到今天。
    # 演示前若想只体现刚发的几条，可临时改成 0.5（30 分钟）——数字仍然全部来自真实调用。
    SUCCESS_RATE_WINDOW_HOURS = float(os.getenv("SUCCESS_RATE_WINDOW_HOURS", "24"))

    # ================= MQTT 物联网通道（真实设备接入）=================
    MQTT_ENABLED = os.getenv("MQTT_ENABLED", "0")
    MQTT_HOST = os.getenv("MQTT_HOST", "127.0.0.1")
    MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))
    MQTT_USERNAME = os.getenv("MQTT_USERNAME", "")
    MQTT_PASSWORD = os.getenv("MQTT_PASSWORD", "")
    MQTT_TLS = os.getenv("MQTT_TLS", "0")
    MQTT_PREFIX = os.getenv("MQTT_PREFIX", "umc")
    MQTT_CLIENT_ID = os.getenv("MQTT_CLIENT_ID", "umc-server")

    # 微信 HTTP 入站签名密钥：RPA 采集器/手机转发端用同一个密钥做 HMAC 签名
    # 留空则自动生成并写入数据库 settings 表（首次启动后可在高可用面板查看掩码）
    WECHAT_INGEST_SECRET = os.getenv("WECHAT_INGEST_SECRET", "")

    HOST = os.getenv("HOST", "0.0.0.0")
    PORT = int(os.getenv("PORT", "8080"))
    DEMO_ACCOUNT = os.getenv("DEMO_ACCOUNT", "gary")
    DEMO_PASSWORD = os.getenv("DEMO_PASSWORD", "demo123")


settings = Settings()


# ==================================================================== 凭证字段规格
# 前端「配置」抽屉按这份规格渲染表单；改完写入 app_config 表并热重载，
# 不需要改 .env、也不需要重启后端。
FIELD_SPECS = {
    "dingtalk": {
        "label": "钉钉 · 企业内部应用",
        "doc": "开放平台 → 应用 → 凭证与基础信息；通讯录权限：qyapi_get_department_list / qyapi_get_department_member",
        "fields": [
            {"key": "DINGTALK_APP_KEY", "label": "Client ID (AppKey)", "secret": False,
             "required": True, "placeholder": "dingxxxxxxxxxxxx",
             "help": "企业内部应用 → 凭证与基础信息 → Client ID"},
            {"key": "DINGTALK_APP_SECRET", "label": "Client Secret (AppSecret)", "secret": True,
             "required": True, "placeholder": "粘贴 AppSecret",
             "help": "与 Client ID 同页；用于换 access_token"},
            {"key": "DINGTALK_CORP_ID", "label": "企业 CorpId（扫码登录用）", "secret": False,
             "required": False, "placeholder": "dingxxxxxxxx",
             "help": "可选。开放平台首页-组织信息，用于钉钉扫码登录"},
            {"key": "DINGTALK_AGENT_ID", "label": "AgentId（工作通知用）", "secret": False,
             "required": False, "placeholder": "如 3256789012",
             "help": "可选。给个人发「工作通知」时需要"},
            {"key": "DINGTALK_WEBHOOK", "label": "群机器人 Webhook（兜底通道）", "secret": False,
             "required": False, "placeholder": "https://oapi.dingtalk.com/robot/send?access_token=...",
             "help": "可选。群消息兜底，不填也能用企业应用发"},
            {"key": "DINGTALK_SECRET", "label": "群机器人加签密钥", "secret": True,
             "required": False, "placeholder": "SEC 开头",
             "help": "可选。仅当群机器人勾选「加签」时填"},
        ],
    },
    "feishu": {
        "label": "飞书 · 企业自建应用",
        "doc": "开放平台 → 凭证与基础信息；通讯录权限：contact:user.base:readonly",
        "fields": [
            {"key": "FEISHU_APP_ID", "label": "App ID", "secret": False,
             "required": True, "placeholder": "cli_xxxxxxxxxxxx",
             "help": "开放平台 → 凭证与基础信息 → App ID"},
            {"key": "FEISHU_APP_SECRET", "label": "App Secret", "secret": True,
             "required": True, "placeholder": "粘贴 App Secret",
             "help": "与 App ID 同页；用于换 tenant_access_token"},
            {"key": "FEISHU_NAME_MAP", "label": "显示名映射（可选）", "secret": False,
             "required": False, "placeholder": "ou_xxx=张三,ou_yyy=李四",
             "help": "把 open_id 映射成你习惯的称呼"},
        ],
    },
    "wechat": {
        "label": "个人微信 · 本机 RPA",
        "doc": "个人微信没有开放 API，只能驱动本机微信客户端：读=SQLCipher 本地库，发=UIA/OCR",
        "fields": [
            {"key": "RPA_MODE", "label": "个人微信发送通道", "secret": False,
             "required": False, "placeholder": "wechatauto",
             "help": "wechatauto=本机微信 RPA；simulated=模拟（不驱动窗口）"},
            {"key": "WECHAT_RPA_SEND_ENABLED", "label": "RPA 发送总闸", "secret": False,
             "required": False, "placeholder": "0",
             "help": "0=禁止真实发送（默认）；1=允许。仅在确认收件人无误后打开"},
        ],
    },
    "wecom": {
        "label": "企业微信 · 官方 API",
        "doc": "主通道=智能机器人长连接（免公网IP/备案域名）；自建应用与客服接口作同受众备选",
        "fields": [
            {"key": "WECOM_AIBOT_BOT_ID", "label": "智能机器人 Bot ID", "secret": False,
             "required": False, "placeholder": "aib...",
             "help": "企业微信后台 → 智能专区 → 智能机器人 → API 模式 → 长连接"},
            {"key": "WECOM_AIBOT_SECRET", "label": "智能机器人 Secret", "secret": True,
             "required": False, "placeholder": "粘贴长连接专用 Secret",
             "help": "与自建应用、微信客服的 Secret 均不通用，单独填这一项"},
            {"key": "WECOM_CORP_ID", "label": "企业微信 企业ID", "secret": False,
             "required": False, "placeholder": "ww 或 wwxxxxxxxx",
             "help": "企业微信后台 → 我的企业 → 企业信息"},
            {"key": "WECOM_AGENT_ID", "label": "自建应用 AgentId", "secret": False,
             "required": False, "placeholder": "1000002",
             "help": "备选通道：给企业成员发应用消息（需企业可信IP）"},
            {"key": "WECOM_APP_SECRET", "label": "自建应用 Secret", "secret": True,
             "required": False, "placeholder": "粘贴应用 Secret",
             "help": "与客服 Secret 不同；受 60020 可信IP限制"},
            {"key": "WECOM_KF_SECRET", "label": "微信客服 Secret", "secret": True,
             "required": False, "placeholder": "粘贴 Secret",
             "help": "应用管理 → 微信客服 → API → Secret"},
            {"key": "WECOM_BOT_WEBHOOK", "label": "群机器人 Webhook（仅群公告用）", "secret": False,
             "required": False, "placeholder": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=...",
             "help": "只发到它绑定的那个群，不参与一对一/群聊回复的降级"},
        ],
    },
    "iot": {
        "label": "MQTT · 物联网设备通道",
        "doc": "MQTT 3.1.1/5.0 Broker；主题 umc/{platform}/{device}/in|out|status；改完热重连",
        "fields": [
            {"key": "MQTT_ENABLED", "label": "启用 MQTT", "secret": False,
             "required": False, "placeholder": "1", "help": "1=启用；0=关闭（默认关闭）"},
            {"key": "MQTT_HOST", "label": "Broker 地址", "secret": False,
             "required": True, "placeholder": "127.0.0.1",
             "help": "本机演示可用内置 Broker（tools/mqtt_broker.py）"},
            {"key": "MQTT_PORT", "label": "端口", "secret": False,
             "required": False, "placeholder": "1883"},
            {"key": "MQTT_USERNAME", "label": "用户名", "secret": False,
             "required": False, "placeholder": "可空"},
            {"key": "MQTT_PASSWORD", "label": "密码", "secret": True,
             "required": False, "placeholder": "可空"},
            {"key": "MQTT_PREFIX", "label": "主题前缀", "secret": False,
             "required": False, "placeholder": "umc"},
        ],
    },
    "ai": {
        "label": "AI 自动回复（DeepSeek）",
        "doc": "不填则 AI 建议与自动回复不可用，其余功能不受影响",
        "fields": [
            {"key": "DEEPSEEK_API_KEY", "label": "API Key", "secret": True,
             "required": False, "placeholder": "sk-...",
             "help": "用于 AI 建议、自动回复、消息分类"},
            {"key": "DEEPSEEK_BASE_URL", "label": "接口地址", "secret": False,
             "required": False, "placeholder": "https://api.deepseek.com"},
            {"key": "DEEPSEEK_MODEL", "label": "模型名", "secret": False,
             "required": False, "placeholder": "deepseek-chat"},
        ],
    },
}

# 平台 → 需要热重载的连接器模块
_RELOAD_HINT = {
    "dingtalk": ["app.dingtalk_stream_connector"],
    "feishu": ["app.feishu_stream_connector"],
    "wecom": ["app.wecom_aibot_connector", "app.wecom_kf_connector",
              "app.wecom_bot", "app.wecom_app_connector"],
    # 个人微信 RPA 没有热重载接口：改 RPA_MODE / 发送闸门后需重启后端进程
    "wechat": [],
}


def load_overrides() -> dict:
    """从 app_config 表读出界面填写过的覆盖值。DB 不可用时静默返回空。"""
    try:
        from . import db
        rows = db.query("SELECT field, value FROM app_config")
        return {r["field"]: r["value"] for r in rows if r["value"]}
    except Exception:
        return {}


def apply_overrides() -> int:
    """把 DB 覆盖值写回 settings 实例属性，返回应用条数。"""
    overrides = load_overrides()
    for k, v in overrides.items():
        if hasattr(Settings, k):
            setattr(settings, k, v)
    return len(overrides)


def reload_connectors(platform: str) -> list[str]:
    """让指定平台的连接器重新读取模块级凭据变量（改 key 后立即生效）。"""
    import importlib

    done = []
    for mod_name in _RELOAD_HINT.get(platform, []):
        try:
            mod = importlib.import_module(mod_name)
            fn = getattr(mod, "reload_credentials", None)
            if fn:
                fn()
                done.append(mod_name)
        except Exception:
            pass
    return done


def save_config(platform: str, values: dict) -> dict:
    """保存某平台的凭证：写 DB → 刷新 settings → 热重载连接器。"""
    from . import db
    import time as _time

    specs = FIELD_SPECS.get(platform, {}).get("fields", [])
    allowed = {f["key"] for f in specs}
    saved, skipped = [], []
    for k, v in (values or {}).items():
        if k not in allowed:
            skipped.append(k)
            continue
        if v is None:
            continue
        db.execute(
            "INSERT INTO app_config(platform, field, value, updated_at) VALUES(?,?,?,?)"
            " ON CONFLICT(platform, field) DO UPDATE SET value=excluded.value,"
            " updated_at=excluded.updated_at",
            (platform, k, str(v).strip(), _time.time()),
        )
        saved.append(k)
    apply_overrides()
    reloaded = reload_connectors(platform)
    return {"saved": saved, "skipped": skipped, "reloaded": reloaded}


def config_current(platform: str) -> list[dict]:
    """返回该平台的字段规格 + 当前值（secret 只回掩码，不回明文）。"""
    specs = FIELD_SPECS.get(platform, {})
    out = []
    for f in specs.get("fields", []):
        val = getattr(settings, f["key"], "") or ""
        masked = ""
        if val:
            masked = (val[:4] + "****" + val[-3:]) if len(val) > 10 else "****"
        out.append({**f, "value": "" if f.get("secret") else val,
                    "masked": masked, "configured": bool(val)})
    return out


# 启动即应用 DB 覆盖（.env 作为兜底默认值）
try:
    apply_overrides()
except Exception:
    pass
