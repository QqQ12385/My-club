"""消息列表不能再被「最新 200 条」截断

背景：微信 RPA 一次回捞会灌入几百条消息，接口原来全局 LIMIT 200，
导致钉钉/飞书/站内消息被挤出窗口（网页筛选里显示 0、对应会话直接消失）。
"""
from __future__ import annotations


async def test_微信大量消息不淹没钉钉和站内消息(client, seed_msg):
    seed_msg(platform="dingtalk", sender="123", chat="星辰科技", content="钉钉老消息", conv_id="cid-dt")
    seed_msg(platform="user", sender="高远", chat="1", content="站内老消息", conv_id="user:1")
    for i in range(210):
        seed_msg(platform="wechat", sender="微信好友", chat=f"微信群{i % 4}",
                 content=f"微信批量{i}", conv_id="")
    all_b = (await client.get("/api/messages")).json()
    assert all_b["total"] == 212
    dt = (await client.get("/api/messages?platform=dingtalk")).json()
    assert dt["total"] == 1 and dt["messages"][0]["content"] == "钉钉老消息"
    um = (await client.get("/api/messages?platform=user")).json()
    assert um["total"] == 1 and um["messages"][0]["content"] == "站内老消息"
    # 仍可按需限制条数
    lim = (await client.get("/api/messages?limit=50")).json()
    assert lim["total"] == 50
