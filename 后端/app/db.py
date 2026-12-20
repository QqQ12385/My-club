"""db.py — SQLite 持久化（标准消息模型 / 会话 / 应用连接 / 状态流转 / 操作日志）"""
import json
import os
import sqlite3
import threading
import time
from pathlib import Path

# 允许用环境变量把库指向别处（自动化测试/接口实测时用独立库，避免污染演示数据）
DB_PATH = Path(os.getenv("UMC_DB_PATH") or (Path(__file__).resolve().parent / "unified_msg.db"))
_lock = threading.Lock()


def conn() -> sqlite3.Connection:
    c = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=10)
    c.row_factory = sqlite3.Row
    # WAL：读写不互斥，进程崩溃可用 WAL 恢复；busy_timeout 避免并发写直接报 database is locked
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA synchronous=NORMAL")
    c.execute("PRAGMA busy_timeout=5000")
    return c


_conn = conn()


def init_db():
    with _lock, _conn:
        _conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS messages (
                id TEXT PRIMARY KEY,
                platform TEXT NOT NULL,          -- wechat | dingtalk
                msg_key TEXT,                    -- 平台原始消息ID（去重键）
                sender TEXT NOT NULL,
                chat TEXT NOT NULL,              -- 会话/群名
                time TEXT NOT NULL,
                day TEXT NOT NULL,               -- today | yesterday | earlier
                type TEXT NOT NULL DEFAULT 'text',   -- text | todo
                content TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'received',
                unread INTEGER DEFAULT 1,
                pinned INTEGER DEFAULT 0,
                muted INTEGER DEFAULT 0,
                dedup_key TEXT UNIQUE,           -- RPA无ID时: sender+time+content哈希
                conv_id TEXT,                   -- 钉钉 openConversationId（回发消息用）
                peer_id TEXT,                   -- 单聊对端平台身份：钉钉 staffId / 飞书 open_id
                owner TEXT NOT NULL DEFAULT 'gary',  -- 消息归属账号（多用户数据隔离）
                created_at REAL
            );
            CREATE TABLE IF NOT EXISTS thread (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                msg_id TEXT NOT NULL,
                from_side TEXT NOT NULL,         -- them | me
                text TEXT NOT NULL,
                time TEXT NOT NULL,
                send_status TEXT,
                channel TEXT,
                platform_msg_id TEXT             -- 平台回执ID：飞书 message_id / 钉钉 processQueryKey（撤回用）
            );
            -- 钉钉会话级 sessionWebhook（回调里带回来，1.5h 有效）：用它发群消息才能真 @ 群成员
            CREATE TABLE IF NOT EXISTS dingtalk_sessions (
                conv_id TEXT PRIMARY KEY,
                webhook TEXT NOT NULL,
                expired_at REAL DEFAULT 0,
                updated_at REAL NOT NULL
            );
            -- 钉钉成员姓名 -> userId（回调 senderStaffId / 通讯录），群回复时解析 @ 对象
            CREATE TABLE IF NOT EXISTS dingtalk_members (
                name TEXT PRIMARY KEY,
                staff_id TEXT NOT NULL,
                updated_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS traces (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                msg_id TEXT NOT NULL,
                action TEXT NOT NULL,
                detail TEXT NOT NULL,
                ts REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT
            );
            CREATE TABLE IF NOT EXISTS apps (
                key TEXT PRIMARY KEY,
                connected INTEGER DEFAULT 0,
                account TEXT, org TEXT, last_sync TEXT,
                success_rate TEXT, since TEXT, note TEXT
            );
            CREATE TABLE IF NOT EXISTS profile (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                data TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS ops_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                time TEXT, text TEXT
            );
            CREATE TABLE IF NOT EXISTS contacts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                platform TEXT NOT NULL,            -- dingtalk | wechat | feishu
                name TEXT NOT NULL,                -- 好友显示名
                chat TEXT,                         -- 会话/群名
                owner TEXT NOT NULL DEFAULT 'gary',-- 归属账号
                created_at REAL NOT NULL,
                ext_id TEXT,                       -- 平台内唯一ID：钉钉userId / 飞书open_id / 微信可空
                dept TEXT,                         -- 所属部门（通讯录导入时带出）
                source TEXT DEFAULT 'manual'       -- manual=手工添加  directory=通讯录同步
            );
            -- 平台凭证覆盖表：界面填写的 key/secret 优先于 .env，改完即时生效
            CREATE TABLE IF NOT EXISTS app_config (
                platform TEXT NOT NULL,            -- dingtalk | feishu | wechat | ai
                field TEXT NOT NULL,               -- 配置字段名，如 DINGTALK_APP_KEY
                value TEXT,                        -- 明文保存（仅本机 SQLite，不外传）
                updated_at REAL NOT NULL,
                PRIMARY KEY (platform, field)
            );
            CREATE TABLE IF NOT EXISTS files (
                id TEXT PRIMARY KEY,               -- 文件ID（下载用）
                msg_id TEXT NOT NULL,              -- 归属消息
                filename TEXT NOT NULL,
                size INTEGER DEFAULT 0,
                path TEXT NOT NULL,                -- 磁盘存储路径
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account TEXT UNIQUE NOT NULL,      -- 登录账号（小写）
                name TEXT NOT NULL,                -- 显示姓名
                password_hash TEXT NOT NULL,       -- sha256 加盐哈希
                role TEXT NOT NULL DEFAULT 'user', -- admin | user
                dingtalk_unionid TEXT,             -- 钉钉扫码登录绑定的 unionId（可空）
                created_at REAL NOT NULL
            );
            -- 登录态持久化：token 落库，后端重启/热更新后浏览器不会无故掉线，
            -- 也避免旧 token 变成「无效但被当成未登录管理员」的隐患
            CREATE TABLE IF NOT EXISTS auth_tokens (
                token TEXT PRIMARY KEY,
                account TEXT NOT NULL,
                created_at REAL NOT NULL
            );
            -- 钉钉扫码登录的 OAuth state（一次性、带过期时间、记录登录后回跳地址）
            CREATE TABLE IF NOT EXISTS oauth_states (
                state TEXT PRIMARY KEY,
                return_to TEXT NOT NULL DEFAULT '/',
                created_at REAL NOT NULL
            );
            -- 高可用①：每一次通道尝试都留痕（首选通道失败→下一通道兜底，全程可追溯）
            CREATE TABLE IF NOT EXISTS send_attempts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                msg_id TEXT NOT NULL,
                platform TEXT NOT NULL,
                channel TEXT NOT NULL,             -- rpa | wecom_kf | wecom_bot | api | mqtt ...
                attempt INTEGER NOT NULL DEFAULT 1,-- 同一通道内的第几次重试
                chain_index INTEGER NOT NULL DEFAULT 0, -- 在降级链中的位置（0=主通道）
                ok INTEGER NOT NULL DEFAULT 0,
                skipped INTEGER NOT NULL DEFAULT 0, -- 熔断打开被跳过（未真正调用）
                latency_ms INTEGER DEFAULT 0,
                reason TEXT,
                ts REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_attempt_msg ON send_attempts(msg_id);
            -- 高可用②：可靠投递（Outbox）。所有通道都失败时不丢消息，落 pending 由后台重投
            CREATE TABLE IF NOT EXISTS outbox (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                msg_id TEXT NOT NULL,
                platform TEXT NOT NULL,
                payload TEXT NOT NULL,             -- 发送上下文 JSON（sender/chat/conv_id/to_id）
                text TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending', -- pending | sending | sent | dead
                attempts INTEGER NOT NULL DEFAULT 0,
                next_at REAL NOT NULL,
                last_error TEXT,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_outbox_status ON outbox(status, next_at);
            -- 高可用③：熔断/重连等状态变更事件（答辩时可直接展示故障自愈时间线）
            CREATE TABLE IF NOT EXISTS ha_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                kind TEXT NOT NULL,                -- breaker_open | breaker_close | reconnect | watchdog ...
                target TEXT NOT NULL,
                detail TEXT
            );
            """
        )
        # 迁移：老库补 conv_id 列（钉钉 openConversationId）
        cols = [r[1] for r in _conn.execute("PRAGMA table_info(messages)").fetchall()]
        if "conv_id" not in cols:
            _conn.execute("ALTER TABLE messages ADD COLUMN conv_id TEXT")
        # 迁移：单聊对端平台身份（钉钉 staffId / 飞书 open_id）：
        # 回复 DingTalk 单聊必须走 oToMessages + staffId，不能拿群接口去撞单聊 conv id
        if "peer_id" not in cols:
            _conn.execute("ALTER TABLE messages ADD COLUMN peer_id TEXT")
        # 迁移：发送人平台ID（群聊发言人的钉钉 staffId / 飞书 open_id / 企微 userid）：
        # 群消息里点「私聊」直接用它，不依赖先导入通讯录
        if "sender_uid" not in cols:
            _conn.execute("ALTER TABLE messages ADD COLUMN sender_uid TEXT")
        # 迁移：老库补 owner 列（多用户数据隔离）
        if "owner" not in cols:
            _conn.execute("ALTER TABLE messages ADD COLUMN owner TEXT NOT NULL DEFAULT 'gary'")
        # 迁移：users 补 dingtalk_unionid 列（钉钉扫码登录绑定）
        ucols = [r[1] for r in _conn.execute("PRAGMA table_info(users)").fetchall()]
        if "dingtalk_unionid" not in ucols:
            _conn.execute("ALTER TABLE users ADD COLUMN dingtalk_unionid TEXT")
        # 迁移：thread 补 file_id 列（文件消息可下载）
        tcols = [r[1] for r in _conn.execute("PRAGMA table_info(thread)").fetchall()]
        if "file_id" not in tcols:
            _conn.execute("ALTER TABLE thread ADD COLUMN file_id TEXT")
        # 迁移：thread 补引用回复字段（可在会话中间任意一条上引用作答）
        if "quote_text" not in tcols:
            _conn.execute("ALTER TABLE thread ADD COLUMN quote_text TEXT")
        if "quote_from" not in tcols:
            _conn.execute("ALTER TABLE thread ADD COLUMN quote_from TEXT")
        # 迁移：thread 补撤回标记（撤回后气泡保留但置灰，不删除痕迹）
        if "recalled" not in tcols:
            _conn.execute("ALTER TABLE thread ADD COLUMN recalled INTEGER DEFAULT 0")
        # 迁移：thread 补平台回执 ID（撤回时调平台接口用）
        if "platform_msg_id" not in tcols:
            _conn.execute("ALTER TABLE thread ADD COLUMN platform_msg_id TEXT")
        # 迁移：messages 补待办完成状态（已办/未办可持久化，也能从已办退回未办）
        if "todo_done" not in cols:
            _conn.execute("ALTER TABLE messages ADD COLUMN todo_done INTEGER DEFAULT 0")
        # 迁移：messages 补「这条被手动加入待办」标记（与 todo_done 不同：
        # is_todo=标记为待办，todo_done=待办已办完。前端做「或」判断兼容老数据）
        if "is_todo" not in cols:
            _conn.execute("ALTER TABLE messages ADD COLUMN is_todo INTEGER DEFAULT 0")
        # 迁移：messages 补会话类型与群成员总数（赛题三层次判定 / 「群聊(12)」显示）
        # chat_type: group | p2p | bot；member_count: 群成员总数，拿不到就留 NULL（不瞎编）
        if "chat_type" not in cols:
            _conn.execute("ALTER TABLE messages ADD COLUMN chat_type TEXT")
        if "member_count" not in cols:
            _conn.execute("ALTER TABLE messages ADD COLUMN member_count INTEGER")
        # 迁移：contacts 补 ext_id / dept / source（通讯录同步用）
        ccols = [r[1] for r in _conn.execute("PRAGMA table_info(contacts)").fetchall()]
        if "ext_id" not in ccols:
            _conn.execute("ALTER TABLE contacts ADD COLUMN ext_id TEXT")
        if "dept" not in ccols:
            _conn.execute("ALTER TABLE contacts ADD COLUMN dept TEXT")
        if "source" not in ccols:
            _conn.execute("ALTER TABLE contacts ADD COLUMN source TEXT DEFAULT 'manual'")


def query(sql: str, args: tuple = ()) -> list:
    with _lock:
        return _conn.execute(sql, args).fetchall()


def execute(sql: str, args: tuple = ()) -> None:
    with _lock, _conn:
        _conn.execute(sql, args)


def execute_rc(sql: str, args: tuple = ()) -> int:
    """执行写操作并返回受影响行数。批量/已读这类需要回显「改了几条」的接口用它，
    execute() 本身不返回游标，拿不到 rowcount。"""
    with _lock, _conn:
        cur = _conn.execute(sql, args)
        return cur.rowcount


def executemany(sql: str, rows: list) -> None:
    with _lock, _conn:
        _conn.executemany(sql, rows)


def msg_to_dict(r) -> dict:
    chat_type = (r["chat_type"] if "chat_type" in r.keys() else "") or ""
    peer_id = (r["peer_id"] if "peer_id" in r.keys() else "") or ""
    return {
        "id": r["id"],
        "platform": r["platform"],
        "sender": r["sender"],
        "chat": r["chat"],
        "time": r["time"],
        "day": r["day"],
        "type": r["type"],
        "content": r["content"],
        "status": r["status"],
        "unread": bool(r["unread"]),
        "pinned": bool(r["pinned"]),
        "muted": bool(r["muted"]),
        "convId": r["conv_id"] if "conv_id" in r.keys() else "",
        # 平台原始消息 ID（钉钉 dws 引用回复 / 撤回需要）
        "msgKey": (r["msg_key"] if "msg_key" in r.keys() else "") or "",
        # 单聊对端 ID 只在 p2p 时暴露；群回复绝不能把它当单聊目标
        "toId": peer_id if chat_type == "p2p" else "",
        # 发送人平台ID（群聊也有）：群聊里点「私聊」直接拿它当单聊收件人
        "senderUid": (r["sender_uid"] if "sender_uid" in r.keys() else "") or "",
        "owner": r["owner"] if "owner" in r.keys() else "gary",
        "todoDone": bool(r["todo_done"]) if "todo_done" in r.keys() else False,
        # 手动加入待办（与 type='todo' / 内容带【待办】是老规则，前端做「或」）
        "is_todo": bool(r["is_todo"]) if "is_todo" in r.keys() else False,
        # 会话类型：group / p2p / bot；memberCount 为群成员总数，未知则 None
        "chatType": chat_type,
        "memberCount": (r["member_count"]
                        if "member_count" in r.keys() and r["member_count"] is not None
                        else None),
    }


def add_trace(msg_id: str, action: str, detail: str):
    execute("INSERT INTO traces(msg_id, action, detail, ts) VALUES(?,?,?,?)",
            (msg_id, action, detail, time.time()))


def add_op(text: str):
    execute("INSERT INTO ops_log(time, text) VALUES(?,?)",
            (time.strftime("今天 %H:%M"), text))


def dedup_hash(platform: str, sender: str, t: str, content: str) -> str:
    import hashlib
    raw = f"{platform}|{sender}|{t}|{content.strip()}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


# ---------------- 钉钉扫码登录 state（一次性、防重放） ----------------
OAUTH_STATE_TTL = 900


def save_oauth_state(state: str, return_to: str = "/", ttl: int = OAUTH_STATE_TTL) -> None:
    """保存 OAuth state → 登录成功后回跳地址（顺带清理过期 state）。"""
    now = time.time()
    execute("DELETE FROM oauth_states WHERE created_at < ?", (now - ttl,))
    execute("INSERT OR REPLACE INTO oauth_states(state, return_to, created_at) VALUES(?,?,?)",
            (state, return_to, now))


def pop_oauth_state(state: str, ttl: int = OAUTH_STATE_TTL) -> dict | None:
    """取出并删除 state（一次性，防重放）；不存在或已过期返回 None。"""
    if not state:
        return None
    rows = query("SELECT state, return_to, created_at FROM oauth_states WHERE state=?", (state,))
    execute("DELETE FROM oauth_states WHERE state=?", (state,))
    if not rows:
        return None
    row = dict(rows[0])
    if time.time() - float(row.get("created_at") or 0) > ttl:
        return None
    return row


# ---------------- 用户认证辅助 ----------------
def hash_password(password: str, salt: str = "umc-salt-2026") -> str:
    """sha256(密码+盐) 十六进制哈希。演示级安全，真实环境建议 bcrypt。"""
    import hashlib
    return hashlib.sha256((salt + password).encode("utf-8")).hexdigest()


def create_user(account: str, name: str, password: str, role: str = "user") -> dict | None:
    """创建用户。账号已存在返回 None。返回用户字典。"""
    acc = account.strip().lower()
    exists = query("SELECT 1 FROM users WHERE account=?", (acc,))
    if exists:
        return None
    execute(
        "INSERT INTO users(account, name, password_hash, role, created_at) VALUES(?,?,?,?,?)",
        (acc, name.strip(), hash_password(password), role, time.time()))
    return get_user_by_account(acc)


def get_user_by_account(account: str) -> dict | None:
    rows = query("SELECT * FROM users WHERE account=?", (account.strip().lower(),))
    return dict(rows[0]) if rows else None


def get_user_by_unionid(unionid: str) -> dict | None:
    if not unionid:
        return None
    rows = query("SELECT * FROM users WHERE dingtalk_unionid=?", (unionid,))
    return dict(rows[0]) if rows else None


def create_user_by_unionid(unionid: str, name: str) -> dict | None:
    """钉钉扫码登录自动注册本地账号：账号取 ding_<unionid后8位>，绑定 unionId。"""
    acc = f"ding_{unionid[-8:]}" if len(unionid) >= 8 else f"ding_{unionid}"
    if get_user_by_unionid(unionid):
        return get_user_by_unionid(unionid)
    execute(
        "INSERT INTO users(account, name, password_hash, role, dingtalk_unionid, created_at)"
        " VALUES(?,?,?,?,?,?)",
        (acc, name.strip() or "钉钉用户", hash_password(secrets_token()), "user",
         unionid, time.time()))
    return get_user_by_unionid(unionid)


def secrets_token() -> str:
    import secrets as _s
    return _s.token_urlsafe(12)


def verify_user(account: str, password: str) -> dict | None:
    """校验账号密码，成功返回用户字典（不含哈希），失败返回 None。"""
    u = get_user_by_account(account)
    if not u:
        return None
    if u["password_hash"] != hash_password(password):
        return None
    return {k: v for k, v in u.items() if k != "password_hash"}


# ---------------- 高可用留痕 ----------------
def add_attempt(msg_id: str, platform: str, channel: str, attempt: int,
                chain_index: int, ok: bool, latency_ms: int = 0,
                reason: str = "", skipped: bool = False) -> None:
    execute(
        "INSERT INTO send_attempts(msg_id,platform,channel,attempt,chain_index,ok,skipped,"
        "latency_ms,reason,ts) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (msg_id, platform, channel, attempt, chain_index, 1 if ok else 0,
         1 if skipped else 0, latency_ms, (reason or "")[:500], time.time()))


def list_attempts(msg_id: str) -> list:
    return [dict(r) for r in query(
        "SELECT channel,attempt,chain_index,ok,skipped,latency_ms,reason,ts"
        " FROM send_attempts WHERE msg_id=? ORDER BY id", (msg_id,))]


def recent_attempts(limit: int = 40) -> list:
    """跨消息的最近发送尝试：逐跳投递证据流（主通道失败→备用成功一条不落）。"""
    rows = query(
        "SELECT a.msg_id, a.platform, a.channel, a.attempt, a.chain_index, a.ok,"
        "       a.skipped, a.latency_ms, a.reason, a.ts,"
        "       (SELECT m.sender FROM messages m WHERE m.id=a.msg_id) AS sender"
        " FROM send_attempts a ORDER BY a.id DESC LIMIT ?", (limit,))
    return [dict(r) for r in rows]


def ha_event(kind: str, target: str, detail: str = "") -> None:
    execute("INSERT INTO ha_events(ts,kind,target,detail) VALUES(?,?,?,?)",
            (time.time(), kind, target, (detail or "")[:500]))


def list_ha_events(limit: int = 60) -> list:
    return [dict(r) for r in query(
        "SELECT ts,kind,target,detail FROM ha_events ORDER BY id DESC LIMIT ?", (limit,))]


def backup_to(dirpath) -> str | None:
    """在线热备份（sqlite3 backup API，不阻塞写入），并只保留最近 5 份。"""
    try:
        d = Path(dirpath)
        d.mkdir(parents=True, exist_ok=True)
        dst = d / f"unified_msg_{time.strftime('%Y%m%d_%H%M%S')}.db"
        with _lock:
            bck = sqlite3.connect(dst)
            try:
                _conn.backup(bck)
            finally:
                bck.close()
        olds = sorted(d.glob("unified_msg_*.db"))
        for f in olds[:-5]:
            try:
                f.unlink()
            except OSError:
                pass
        return str(dst)
    except Exception:
        return None


def integrity_ok() -> bool:
    try:
        rows = query("PRAGMA quick_check")
        return bool(rows) and rows[0][0] == "ok"
    except Exception:
        return False
