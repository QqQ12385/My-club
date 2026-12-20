"""test_normalize.py — 归一化层：平台原始消息 → 统一 Message → 去重 → 落库

这是赛题「消息格式统一转换与适配」那条需求的直接证据：
不同平台进来的消息，落库后字段结构完全一致。
"""
from __future__ import annotations

import pytest

from app import db
from app.normalize import normalize_incoming


def _raw(**kw):
    base = {"platform": "dingtalk", "sender": "张三", "chat": "项目群",
            "content": "你好", "msg_key": "k1"}
    base.update(kw)
    return base


# ---------------------------------------------------------------- 基本结构
def test_归一化后字段完整():
    r = normalize_incoming(_raw())
    assert r["duplicated"] is False
    m = r["message"]
    for field in ("id", "platform", "sender", "chat", "time", "day",
                  "type", "content", "status", "owner"):
        assert field in m, f"缺少标准字段 {field}"
    assert m["status"] == "received"
    assert m["unread"] if "unread" in m else True


def test_消息ID带m前缀且唯一():
    a = normalize_incoming(_raw(content="A", msg_key="k-a"))["message"]["id"]
    b = normalize_incoming(_raw(content="B", msg_key="k-b"))["message"]["id"]
    assert a.startswith("m") and b.startswith("m")
    assert a != b


def test_chat缺省回落到平台名():
    r = normalize_incoming(_raw(chat=""))
    assert r["message"]["chat"] == "dingtalk"


def test_owner缺省为gary():
    r = normalize_incoming(_raw())
    assert r["message"]["owner"] == "gary"


def test_owner可指定():
    r = normalize_incoming(_raw(owner="123"))
    assert r["message"]["owner"] == "123"


# ---------------------------------------------------------------- 待办识别
def test_待办前缀识别为todo():
    r = normalize_incoming(_raw(content="【待办】明天交初赛材料"))
    assert r["message"]["type"] == "todo"


def test_普通文本不是todo():
    r = normalize_incoming(_raw(content="明天交材料"))
    assert r["message"]["type"] == "text"


# ---------------------------------------------------------------- 去重键
def test_有msg_key时去重键含平台与原始ID():
    mid = normalize_incoming(_raw(msg_key="om_123"))["id"]
    row = db.query("SELECT dedup_key FROM messages WHERE id=?", (mid,))[0]
    assert row["dedup_key"] == "dingtalk:om_123"


def test_无msg_key时落到哈希键():
    mid = normalize_incoming(_raw(msg_key=None))["id"]
    row = db.query("SELECT dedup_key FROM messages WHERE id=?", (mid,))[0]
    assert row["dedup_key"].startswith("dingtalk:")
    assert len(row["dedup_key"]) > 20


def test_同一条消息二次进入被判重():
    first = normalize_incoming(_raw(msg_key="dup-1"))
    second = normalize_incoming(_raw(msg_key="dup-1"))
    assert first["duplicated"] is False
    assert second["duplicated"] is True
    assert second["id"] == first["id"]


def test_去重只落一条库():
    normalize_incoming(_raw(msg_key="dup-2"))
    normalize_incoming(_raw(msg_key="dup-2"))
    normalize_incoming(_raw(msg_key="dup-2"))
    n = db.query("SELECT COUNT(*) AS n FROM messages")[0]["n"]
    assert n == 1


def test_不同平台相同msg_key互不影响():
    """去重键必须带平台前缀，否则钉钉与飞书的同号消息会互相吞掉。"""
    a = normalize_incoming(_raw(platform="dingtalk", msg_key="same"))
    b = normalize_incoming(_raw(platform="feishu", msg_key="same"))
    assert a["duplicated"] is False
    assert b["duplicated"] is False
    assert a["id"] != b["id"]


# ---------------------------------------------------------------- 落库副作用
def test_同时写入一条them气泡():
    mid = normalize_incoming(_raw(content="正文内容"))["id"]
    rows = db.query("SELECT * FROM thread WHERE msg_id=?", (mid,))
    assert len(rows) == 1
    assert rows[0]["from_side"] == "them"
    assert rows[0]["text"] == "正文内容"


def test_同时写入已接收轨迹():
    mid = normalize_incoming(_raw())["id"]
    rows = db.query("SELECT * FROM traces WHERE msg_id=? AND action='已接收'", (mid,))
    assert len(rows) == 1


def test_conv_id被保存():
    mid = normalize_incoming(_raw(conv_id="cid-abc"))["id"]
    row = db.query("SELECT conv_id FROM messages WHERE id=?", (mid,))[0]
    assert row["conv_id"] == "cid-abc"


@pytest.mark.parametrize("platform", ["dingtalk", "feishu", "wechat", "user", "mqtt"])
def test_五个平台都能归一化到同一结构(platform):
    r = normalize_incoming(_raw(platform=platform, msg_key=f"{platform}-x"))
    assert r["duplicated"] is False
    assert r["message"]["platform"] == platform
    # 结构一致性：五个平台产出的键集合完全相同
    # （chatType / memberCount 是赛题三层次判定字段，所有平台都要有，
    #   没有类型信号时 chatType 为空串、memberCount 为 None，而不是缺键）
    # 结构一致性：五个平台产出的键集合完全相同，且与 /api/messages（db.msg_to_dict）
    # 同构 —— WS 实时推送直接复用这份 message，缺 convId 会让前端把同一个群拆成两行。
    assert set(r["message"].keys()) == {
        "id", "platform", "sender", "chat", "time", "day",
        "type", "content", "status", "unread", "pinned", "muted",
        "convId", "msgKey", "toId", "senderUid", "owner", "todoDone", "is_todo",
        "chatType", "memberCount"}
