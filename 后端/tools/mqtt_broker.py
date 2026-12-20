# -*- coding: utf-8 -*-
"""mqtt_broker.py — 本地 MQTT Broker（amqtt，纯 Python，无需安装 Mosquitto）

用途：
    答辩/演示现场没有外网也能跑 MQTT 通道。启动后监听 127.0.0.1:1883，
    与真实设备（tools/mqtt_device.py）组成「设备 ↔ Broker ↔ 平台」完整链路。

启动：
    .venv\\Scripts\\python.exe tools\\mqtt_broker.py
    （或双击 启动MQTT演示.bat，会同时拉起 Broker、设备模拟器和后端）
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

logging.basicConfig(level=logging.WARNING,
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def build_config(host: str, port: int) -> dict:
    return {
        "listeners": {
            "default": {"type": "tcp", "bind": f"{host}:{port}", "max_connections": 50},
        },
        "sys_interval": 0,
        "auth": {"allow-anonymous": True, "plugins": ["auth_anonymous"]},
        "topic-check": {"enabled": False},
    }


async def main() -> None:
    from app.config import settings
    host = os.getenv("MQTT_BIND_HOST", "127.0.0.1")
    port = int(os.getenv("MQTT_PORT", settings.MQTT_PORT or 1883))
    try:
        from amqtt.broker import Broker
    except Exception as e:                                    # noqa: BLE001
        print(f"[broker] amqtt 未安装：{e}")
        print("       安装：.venv\\Scripts\\python.exe -m pip install amqtt")
        return

    broker = Broker(build_config(host, port))
    await broker.start()
    print(f"[broker] MQTT Broker 已启动：{host}:{port}（匿名连接，Ctrl+C 退出）", flush=True)
    try:
        while True:
            await asyncio.sleep(3600)
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        await broker.shutdown()
        print("[broker] 已停止", flush=True)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
