"""微信正文清洗与自发送回环过滤的契约测试。

这些用例锁住两件事，都是演示时真的踩过的坑：
1. 裸 XML（appmsg / sysmsg）不能进消息列表，必须变成 [图片] / [链接] / 「某某邀请某某入群」
2. 自己发出去又被 RPA 读回来的消息不能当新消息入库
"""
from __future__ import annotations

import pytest

from app.wechat_text import clean, needs_clean

# ---------------- 前缀剥离 ----------------

@pytest.mark.parametrize("raw,expect", [
    ("wxid_j2iird38u3r222: 你好", "你好"),
    ("49631479340@chatroom: 收到", "收到"),
    ("abc@chatroom: 群里的消息", "群里的消息"),
])
def test_剥掉发送者前缀(raw, expect):
    assert clean(raw) == expect


# ---------------- 纯文本原样保留 ----------------

@pytest.mark.parametrize("raw", [
    "你在想想前端有什么可以增加的",
    "👌",
    "1 < 2 这个表达式成立吗",
    "价格 a<b 的情况",
])
def test_纯文本不被误改(raw):
    assert clean(raw) == raw
    assert needs_clean(raw) is False


def test_空正文():
    assert clean("") == ""
    assert clean("   ") == ""


# ---------------- 图片 / 表情 ----------------

def test_图片XML变成图片标签():
    raw = 'wxid_x: <?xml version="1.0"?><msg><img aeskey="abc" encryver="1"/></msg>'
    assert clean(raw) == "[图片]"


def test_表情XML变成表情标签():
    raw = "<msg><emoji from=\"x\" text=\"哈哈\"/></msg>"
    assert clean(raw) == "[表情]"


# ---------------- appmsg 卡片 ----------------

def test_链接卡片带标题():
    raw = ("<msg><appmsg><title>OpenAI 发布新模型</title>"
           "<des>详情见链接</des><type>5</type></appmsg></msg>")
    assert clean(raw) == "[链接] OpenAI 发布新模型"


def test_文件卡片带扩展名与体积():
    raw = ("<msg><appmsg><title>方案</title><type>6</type>"
           "<appattach><totallen>204800</totallen><fileext>pdf</fileext></appattach>"
           "</appmsg></msg>")
    out = clean(raw)
    assert out.startswith("[文件] 方案.pdf")
    assert "200 KB" in out


def test_超长卡片标题被截断():
    raw = "<msg><appmsg><title>%s</title><type>57</type></appmsg></msg>" % ("很长的内容" * 40)
    out = clean(raw)
    assert out.startswith("[引用消息] ")
    assert len(out) <= 80 + len("[引用消息] ")


# ---------------- sysmsg 系统消息 ----------------

def test_撤回消息():
    raw = ('<sysmsg type="revokemsg"><revokemsg>'
           '<replacemsg><![CDATA["张三" 撤回了一条消息]]></replacemsg>'
           "</revokemsg></sysmsg>")
    assert clean(raw) == '"张三" 撤回了一条消息'


def test_群成员变更模板回填昵称():
    raw = ("<sysmsg type=\"sysmsgtemplate\"><sysmsgtemplate><content_template>"
           "<template><![CDATA[\"$username$\"邀请\"$names$\"加入了群聊]]></template>"
           '<link_list><link name="username"><memberlist><member>'
           "<nickname><![CDATA[椰子]]></nickname></member></memberlist></link>"
           '<link name="names"><memberlist><member>'
           "<nickname><![CDATA[lucky moon]]></nickname></member></memberlist></link>"
           "</link_list></content_template></sysmsgtemplate></sysmsg>")
    out = clean(raw)
    assert out == '[系统消息] "椰子"邀请"lucky moon"加入了群聊'
    assert "$" not in out


def test_未知系统消息不暴露英文枚举():
    raw = '<sysmsg type="unknown_kind"></sysmsg>'
    out = clean(raw)
    assert out.startswith("[系统消息]")
    assert "<" not in out


def test_任何清洗结果都不含裸标签():
    samples = [
        "<msg><appmsg><title>x</title><type>3</type></appmsg></msg>",
        "<sysmsg type=\"voip\"></sysmsg>",
        '<msg><img aeskey="k"/></msg>',
    ]
    for s in samples:
        out = clean(s)
        assert "<" not in out and ">" not in out, out


# ---------------- 自发送回环过滤 ----------------

@pytest.mark.parametrize("content,hit", [
    ("@张三（张三） [AI自动回复] 收到，马上处理", True),
    ("@脱单进度0-（脱单进度0-） [AI自动回复] 收到", True),
    ("@26-27内部智能应用创新大赛（26-27内部智能应用创新大赛） [AI自动回复] 收到", True),
    # 对方真发来含这串字的普通消息，不该被误丢
    ("我在想 [AI自动回复] 这个功能怎么实现", False),
    ("@张三 这个文件我看过了", False),
])
def test_自发送回环识别(content, hit):
    from app.main import _looks_like_self_echo

    assert _looks_like_self_echo({"platform": "wechat", "content": content}) is hit


def test_非微信平台不触发回环过滤():
    from app.main import _looks_like_self_echo

    msg = {"platform": "dingtalk", "content": "@张三（张三） [AI自动回复] 收到"}
    assert _looks_like_self_echo(msg) is False


async def test_回环消息进不了数据库(client):
    """端到端：即便采集层疏漏，_ingest 也必须把它挡在入库之前。"""
    from app import db
    from app.main import _ingest

    before = db.query("SELECT COUNT(*) n FROM messages")[0]["n"]
    r = await _ingest({"platform": "wechat",
                       "sender": "张三",
                       "chat": "张三",
                       "content": "@张三（张三） [AI自动回复] 收到，马上处理"})
    after = db.query("SELECT COUNT(*) n FROM messages")[0]["n"]
    assert r.get("dropped") == "self_echo"
    assert after == before
