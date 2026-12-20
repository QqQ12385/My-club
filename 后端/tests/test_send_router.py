"""test_send_router.py — 发送路由：降级链 / 熔断降级 / 幂等 / 失败入队

赛题「主备降级」的核心证据。所有用例都把 _send_via 打桩，不会外发。
"""
from __future__ import annotations

import pytest

from app import db, outbox, resilience, send_router
from app.config import settings

build_chain = send_router.build_chain
route_reply = send_router.route_reply


def _msg(platform="dingtalk", **kw):
    base = {"id": "m-chain01", "platform": platform, "sender": "张三",
            "chat": "项目群", "convId": "", "to_id": "", "owner": "gary"}
    base.update(kw)
    return base


# ---------------------------------------------------------------- 降级链组装
def test_钉钉无webhook时只有官方API(monkeypatch):
    monkeypatch.setattr(settings, "DINGTALK_WEBHOOK", "", raising=False)
    assert build_chain(_msg("dingtalk")) == ["api"]


def test_钉钉配了webhook则多一段备用(monkeypatch):
    monkeypatch.setattr(settings, "DINGTALK_WEBHOOK", "https://oapi.dingtalk.com/robot/send?access_token=x",
                        raising=False)
    assert build_chain(_msg("dingtalk")) == ["api", "webhook"]


def test_飞书只有官方API():
    assert build_chain(_msg("feishu")) == ["api"]


@pytest.mark.parametrize("platform", ["mqtt", "iot"])
def test_设备通道走MQTT(platform):
    assert build_chain(_msg(platform)) == ["mqtt"]


def test_企业微信指定成员优先智能机器人(monkeypatch):
    """层次③主通道：企业微信平台配了 aibot 就走 aibot，自建应用只作同受众备选。"""
    monkeypatch.setattr("app.wecom_aibot_connector.is_configured", lambda: True)
    monkeypatch.setattr("app.wecom_app_connector.is_configured", lambda: True)
    assert build_chain(_msg("wecom", to_id="zhangsan")) == ["wecom_aibot", "wecom_app"]


def test_未配智能机器人时企业微信成员走自建应用(monkeypatch):
    monkeypatch.setattr("app.wecom_aibot_connector.is_configured", lambda: False)
    monkeypatch.setattr("app.wecom_app_connector.is_configured", lambda: True)
    assert build_chain(_msg("wecom", to_id="zhangsan")) == ["wecom_app"]


def test_个人微信绝不落到企业微信通道(monkeypatch):
    """回归：个人微信通讯录里的「会话名」曾被当成企业微信 userid 发出去。

    个人微信的 to_id 是昵称/群名（如「老婆」），与 wecom 的成员 userid 是两套体系。
    无论 to_id 有没有值，个人微信都只能走 RPA。
    """
    monkeypatch.setattr("app.wecom_aibot_connector.is_configured", lambda: True)
    monkeypatch.setattr("app.wecom_app_connector.is_configured", lambda: True)
    monkeypatch.setattr(settings, "RPA_MODE", "wechatauto", raising=False)
    for m in (_msg("wechat", to_id="老婆"),
              _msg("wechat", to_id="家人群"),
              _msg("wechat", chat="老婆", to_id="老婆")):
        assert build_chain(m) == ["rpa"], f"个人微信被路由到企业微信通道：{m}"


def test_企业微信不看个人微信的RPA模式(monkeypatch):
    """企业微信是 API 通道：即使 RPA_MODE=wechatauto 也不能走到 rpa。"""
    monkeypatch.setattr(settings, "RPA_MODE", "wechatauto", raising=False)
    monkeypatch.setattr("app.wecom_aibot_connector.is_configured", lambda: True)
    chain = build_chain(_msg("wecom", to_id="zhangsan"))
    assert "rpa" not in chain and chain[0] == "wecom_aibot"


def test_智能机器人会话走aibot():
    assert build_chain(_msg("wechat", convId="aibot:u:zhangsan")) == ["wecom_aibot"]


def test_企业微信客服会话不再跨受众降级():
    """客服会话的收件人是外部微信客户，失败绝不能改发到企业微信群。"""
    assert build_chain(_msg("wechat", convId="wecomkf:ext-1")) == ["wecom_kf"]


def test_企业微信自建应用会话不再跨受众降级():
    assert build_chain(_msg("wechat", convId="wecomapp:zhangsan")) == ["wecom_app"]


def test_微信RPA模式主通道是RPA(monkeypatch):
    monkeypatch.setattr(settings, "RPA_MODE", "wechatauto", raising=False)
    assert build_chain(_msg("wechat")) == ["rpa"]


def test_微信非RPA模式默认客服(monkeypatch):
    monkeypatch.setattr(settings, "RPA_MODE", "api", raising=False)
    assert build_chain(_msg("wechat")) == ["wecom_kf"]


def test_任何微信降级链都不含群机器人():
    """回归 2026-12-02 事故：主通道失败后把私人回复转投到企业微信群。

    wecom_bot 会把消息发进它绑定的那个群，受众与原本的收件人完全不同。
    降级只能在同一受众内发生，群机器人只能由用户手工显式指定。
    """
    cases = [
        _msg("wechat", convId=""),
        _msg("wechat", convId="wecomkf:ext-1"),
        _msg("wechat", convId="wecomapp:zhangsan"),
        _msg("wechat", convId="aibot:u:zhangsan"),
        _msg("wechat", to_id="zhangsan"),
    ]
    for m in cases:
        assert "wecom_bot" not in build_chain(m), f"降级链出现了跨受众通道：{m}"


def test_手工指定通道优先级最高():
    assert build_chain(_msg("dingtalk"), channel_hint="webhook") == ["webhook"]


def test_未知平台回落到api():
    assert build_chain(_msg("unknown")) == ["api"]


# ---------------------------------------------------------------- 成功路径
async def test_发送成功写入尝试记录(no_send):
    msg = _msg()
    r = await route_reply(msg, "好的")
    assert r.ok is True
    assert r.channel == "api"
    rows = db.query("SELECT * FROM send_attempts WHERE msg_id=?", ("m-chain01",))
    assert len(rows) == 1
    assert rows[0]["ok"] == 1
    assert rows[0]["chain_index"] == 0


async def test_发送成功不会入队(no_send):
    await route_reply(_msg(), "好的")
    assert outbox.stats()["total"] == 0


async def test_成功只真发一次(no_send):
    await route_reply(_msg(), "好的")
    assert len(no_send) == 1


# ---------------------------------------------------------------- 幂等
async def test_60秒内重复提交被拦截(no_send):
    msg = _msg()
    first = await route_reply(msg, "同一句话")
    second = await route_reply(msg, "同一句话")
    assert first.ok is True and second.ok is True
    assert second.channel == "idempotent"
    assert len(no_send) == 1          # 只真发了一次


async def test_内容不同则不视为重复(no_send):
    msg = _msg()
    await route_reply(msg, "第一句")
    await route_reply(msg, "第二句")
    assert len(no_send) == 2


async def test_正在发送中的消息被忽略(no_send):
    key = ("m-chain01", "并发内容")
    send_router._INFLIGHT.add(key)
    r = await route_reply(_msg(), "并发内容")
    assert r.channel == "inflight"
    assert len(no_send) == 0


# ---------------------------------------------------------------- 故障降级
async def test_故障演练切到备用通道(no_send, monkeypatch):
    monkeypatch.setattr(settings, "DINGTALK_WEBHOOK",
                        "https://oapi.dingtalk.com/robot/send?access_token=x", raising=False)
    msg = _msg()
    r = await route_reply(msg, "演练", fault=True)
    assert r.ok is True
    assert r.channel == "webhook"          # 主通道 api 被演练打挂，自动切备用
    rows = db.query("SELECT chain_index,ok,channel FROM send_attempts"
                    " WHERE msg_id=? ORDER BY id", ("m-chain01",))
    assert [x["chain_index"] for x in rows] == [0, 1]
    assert rows[0]["ok"] == 0 and rows[1]["ok"] == 1


async def test_故障演练记录真实错误码(no_send, monkeypatch):
    monkeypatch.setattr(settings, "DINGTALK_WEBHOOK",
                        "https://oapi.dingtalk.com/robot/send?access_token=x", raising=False)
    await route_reply(_msg(), "演练", fault=True)
    rows = db.query("SELECT reason FROM send_attempts WHERE msg_id=? ORDER BY id",
                    ("m-chain01",))
    assert "429" in rows[0]["reason"]


# ---------------------------------------------------------------- 全失败入队
async def test_全部通道失败进入可靠投递队列(fail_send):
    r = await route_reply(_msg(), "发不出去的内容")
    assert r.ok is False
    assert "可靠投递队列" in r.reason
    assert outbox.stats()["pending"] == 1


async def test_失败内容被完整保留(fail_send):
    await route_reply(_msg(), "重要通知正文")
    items = outbox.list_items()
    assert items[0]["text"] == "重要通知正文"


async def test_重投时不重复入队(fail_send):
    r = await route_reply(_msg(), "内容", enqueue_on_fail=False)
    assert r.ok is False
    assert outbox.stats()["total"] == 0


async def test_失败写状态轨迹(fail_send):
    await route_reply(_msg(), "内容")
    rows = db.query("SELECT * FROM traces WHERE msg_id=? AND action='发送失败'",
                    ("m-chain01",))
    assert len(rows) == 1


async def test_每个通道失败都有留痕(fail_send, monkeypatch):
    monkeypatch.setattr(settings, "DINGTALK_WEBHOOK",
                        "https://oapi.dingtalk.com/robot/send?access_token=x", raising=False)
    await route_reply(_msg(), "内容")
    rows = db.query("SELECT channel FROM send_attempts WHERE msg_id=?", ("m-chain01",))
    assert {x["channel"] for x in rows} == {"api", "webhook"}


# ---------------------------------------------------------------- 回复前缀
def test_群聊回复带艾特前缀():
    out = send_router._prefix_reply_to("收到", "张三", "项目群")
    assert out.startswith("@张三")
    assert "项目群" in out


def test_单聊不加前缀():
    assert send_router._prefix_reply_to("收到", "张三", "") == "收到"
    assert send_router._prefix_reply_to("收到", "张三", "单聊") == "收到"


def test_没有发送人时原样返回():
    assert send_router._prefix_reply_to("收到", "", "项目群") == "收到"


# ---------------------------------------------------------------- 通道就绪判定
def test_飞书未配置则跳过(monkeypatch):
    monkeypatch.setattr("app.feishu_stream_connector.is_configured", lambda: False)
    assert send_router._channel_ready("feishu", "api", {}) is False


def test_MQTT未启用则跳过(monkeypatch):
    from app.mqtt_connector import MqttBridge
    monkeypatch.setattr(MqttBridge, "enabled", property(lambda self: False))
    assert send_router._channel_ready("mqtt", "mqtt", {}) is False


def test_未配置客服会话时webhook不适用(monkeypatch):
    monkeypatch.setattr(settings, "DINGTALK_WEBHOOK", "", raising=False)
    assert send_router._channel_ready("dingtalk", "webhook", {}) is False


async def test_未就绪通道被跳过而不是打熔断(monkeypatch):
    """没配置凭证的通道应直接跳过，不能算作一次失败把熔断器打开。"""
    async def _boom(*a, **k):
        raise AssertionError("未就绪通道不该被调用")

    monkeypatch.setattr(send_router, "_channel_ready", lambda *a, **k: False)
    monkeypatch.setattr(send_router, "_send_via", _boom)
    r = await route_reply(_msg("feishu"), "内容", enqueue_on_fail=False)
    assert r.ok is False
    rows = db.query("SELECT skipped FROM send_attempts WHERE msg_id=?", ("m-chain01",))
    assert rows and rows[0]["skipped"] == 1


# ---------------------------------------------------------------- 联系人新会话补全个人ID
@pytest.mark.parametrize("platform,ext_id", [
    ("feishu", "ou_b2172b045216447e66909b783d4d6e70"),
    ("dingtalk", "01426047334048690"),
])
async def test_新会话缺个人ID时按联系人补全(no_send, platform, ext_id):
    """从联系人点开的新会话没有历史消息，只带姓名；发送时按 contacts.ext_id 补 to_id。"""
    db.execute(
        "INSERT INTO contacts(platform,name,chat,owner,created_at,ext_id,source)"
        " VALUES(?,?,?,?,?,?,?)",
        (platform, "来来来", "", "gary", 0, ext_id, "directory"))
    msg = {"id": "", "platform": platform, "sender": "来来来", "chat": "来来来",
           "convId": "", "to_id": "", "owner": "gary"}
    r = await route_reply(msg, "测试补全")
    assert r.ok is True
    assert no_send[0][1].get("to_id") == ext_id


async def test_已有群会话ID时不改写收件人(no_send):
    """回归：群里发言的人也有 open_id，但群消息必须继续发到群，不能变成私聊。"""
    db.execute(
        "INSERT INTO contacts(platform,name,chat,owner,created_at,ext_id,source)"
        " VALUES(?,?,?,?,?,?,?)",
        ("feishu", "来来来", "", "gary", 0, "ou_should_not_use", "directory"))
    msg = {"id": "", "platform": "feishu", "sender": "来来来", "chat": "飞书群聊",
           "convId": "oc_group_1", "to_id": "", "owner": "gary"}
    r = await route_reply(msg, "群消息")
    assert r.ok is True
    assert no_send[0][1].get("to_id") == ""
    assert no_send[0][1].get("convId") == "oc_group_1"


async def test_单聊即使带会话ID也补全个人ID(no_send):
    """钉钉单聊必须走 oToMessages + staffId；飞书单聊同样优先 open_id。"""
    db.execute(
        "INSERT INTO contacts(platform,name,chat,owner,created_at,ext_id,source)"
        " VALUES(?,?,?,?,?,?,?)",
        ("dingtalk", "123", "", "gary", 0, "staff-123", "directory"))
    msg = {"id": "", "platform": "dingtalk", "sender": "123", "chat": "单聊",
           "convId": "cid_single_1", "chatType": "p2p", "to_id": "", "owner": "gary"}
    r = await route_reply(msg, "单聊回复")
    assert r.ok is True
    assert no_send[0][1].get("to_id") == "staff-123"


async def test_单聊回复不加艾特前缀(monkeypatch):
    """单聊是一对一，正文原样发，不能带“@对方（会话名）”群前缀。"""
    captured = {}

    async def fake_open(oid, text):
        captured.update(oid=oid, text=text)
        return {"ok": True, "message_id": "om_x"}

    monkeypatch.setattr("app.feishu_stream_connector.send_to_open_id", fake_open)
    ok, _ = await send_router._send_via(
        "api", {"platform": "feishu", "sender": "来来来", "chat": "来来来",
                "to_id": "ou_x", "chatType": "p2p"}, "收到")
    assert ok is True and captured["text"] == "收到" and captured["oid"] == "ou_x"


async def test_钉钉单聊走个人发送接口(monkeypatch):
    captured = {}

    async def fake_user(uid, text):
        captured.update(uid=uid, text=text)
        return {"ok": True, "processQueryKey": "pqk"}

    monkeypatch.setattr("app.dingtalk_stream_connector.send_to_user", fake_user)
    ok, _ = await send_router._send_via(
        "api", {"platform": "dingtalk", "sender": "123", "chat": "单聊",
                "to_id": "staff-123", "convId": "cid_single", "chatType": "p2p"}, "收到")
    assert ok is True and captured["uid"] == "staff-123" and captured["text"] == "收到"


async def test_无消息ID时不同联系人发相同文本不误判幂等(no_send):
    """回归：主动发起的新会话没有 msg_id，幂等键不能退化成 ('', 文本)，
    否则 60s 内给 A 发过「好的」后，给 B 发「好的」会被当成重复而不发。"""
    send_router._RECENT.clear()
    a = {"id": "", "platform": "feishu", "sender": "来来来", "chat": "来来来",
         "to_id": "ou_a", "owner": "gary"}
    b = {"id": "", "platform": "feishu", "sender": "张三", "chat": "张三",
         "to_id": "ou_b", "owner": "gary"}
    r1 = await route_reply(a, "好的")
    r2 = await route_reply(b, "好的")
    assert r1.ok and r1.channel == "api"
    assert r2.ok and r2.channel == "api"


async def test_无消息ID时同一联系人重复提交仍幂等(no_send):
    send_router._RECENT.clear()
    a = {"id": "", "platform": "feishu", "sender": "来来来", "chat": "来来来",
         "to_id": "ou_a", "owner": "gary"}
    r1 = await route_reply(a, "收到")
    r2 = await route_reply(a, "收到")
    assert r1.channel == "api"
    assert r2.channel == "idempotent"

