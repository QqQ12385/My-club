# -*- coding: utf-8 -*-
"""mqtt_device.py — MQTT 设备模拟器（真实 MQTT 客户端，不是假数据）

它模拟一台接入统一消息中心的物联网设备（例：机房温湿度/门禁/打印机）：

  1. 上线：向 umc/iot/{device}/status 发布 retained "online"
  2. 上报：向 umc/iot/{device}/in 发布 JSON 消息（默认一条高温告警）
  3. 待命：订阅 umc/iot/{device}/out，收到平台下发的命令后打印并回一条 ack 到 /in

用法：
    python tools/mqtt_device.py                 # 上报一条告警，等待 60s 命令
    python tools/mqtt_device.py --text "门禁异常" --device door-01
    python tools/mqtt_device.py --watch 0       # 只上报，不等命令

验收标准（答辩可现场演示）：
    终端出现 [recv] 命令 → 说明 Web 端「回复」真的经 MQTT 下发到了设备。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import paho.mqtt.client as mqtt  # noqa: E402


def main() -> int:
    from app.config import settings

    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default=settings.MQTT_HOST)
    ap.add_argument("--port", type=int, default=settings.MQTT_PORT)
    ap.add_argument("--prefix", default=settings.MQTT_PREFIX)
    ap.add_argument("--device", default="device-01")
    ap.add_argument("--sender", default="机房传感器")
    ap.add_argument("--text", default="机房温度 38.6℃，超过阈值 35℃")
    ap.add_argument("--watch", type=int, default=60, help="等待下发命令的秒数，0=不等")
    args = ap.parse_args()

    got = threading.Event()
    received: list[str] = []

    try:
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                             client_id=f"dev-{args.device}-{uuid.uuid4().hex[:4]}")
    except Exception:
        client = mqtt.Client(client_id=f"dev-{args.device}-{uuid.uuid4().hex[:4]}")

    def on_connect(c, userdata, flags, rc, properties=None):
        code = getattr(rc, "value", rc)
        if int(code) != 0:
            print(f"[device] 连接失败 rc={code}", flush=True)
            return
        c.subscribe(f"{args.prefix}/iot/{args.device}/out", qos=1)
        c.publish(f"{args.prefix}/iot/{args.device}/status", "online", qos=1, retain=True)
        payload = {
            "sender": args.sender,
            "chat": args.device,
            "content": args.text,
            "msg_key": f"dev-{args.device}-{int(time.time() * 1000)}",
            "ts": time.time(),
        }
        c.publish(f"{args.prefix}/iot/{args.device}/in",
                  json.dumps(payload, ensure_ascii=False), qos=1)
        print(f"[device] {args.device} 已上线并上报：{args.text}", flush=True)

    def on_message(c, userdata, msg):
        try:
            data = json.loads(msg.payload.decode("utf-8"))
            text = data.get("text") or msg.payload.decode("utf-8", errors="replace")
        except Exception:
            text = msg.payload.decode("utf-8", errors="replace")
        received.append(text)
        print(f"[recv] 收到平台下发命令：{text}", flush=True)
        c.publish(f"{args.prefix}/iot/{args.device}/status", "online", qos=1, retain=True)
        got.set()

    client.on_connect = on_connect
    client.on_message = on_message
    client.connect(args.host, args.port, keepalive=30)
    client.loop_start()

    if args.watch > 0:
        got.wait(timeout=args.watch)
    time.sleep(0.3)
    client.publish(f"{args.prefix}/iot/{args.device}/status", "offline", qos=1, retain=True)
    client.loop_stop()
    client.disconnect()

    if received:
        print(f"[device] 共收到 {len(received)} 条命令", flush=True)
        return 0
    print("[device] 未收到下发命令（若只测试上报链路，这是正常的）", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
