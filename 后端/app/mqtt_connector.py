"""mqtt_connector.py — MQTT 物联网通道（真实设备接入，不是预留）

为什么加这条通道：
    初赛评审指出「MQTT 只做了主题预留、没有真实设备」，本模块把这条链路做成可运行、
    可复现、可出证据的第四条通道：

        设备 --publish--> umc/iot/{device}/in  --> 归一化入站 --> 统一消息中心/WebSocket
        Web 回复 --send_router--> umc/iot/{device}/out --> 设备收到命令

主题约定（SUB 用于入站，PUB 用于出站）：
    umc/{platform}/{device}/in      设备上报（JSON：sender/chat/content/msg_key/ts）
    umc/{platform}/{device}/out     平台下发（JSON：text/msg_id/ts）
    umc/{platform}/{device}/status  设备在线状态（retained：online/offline）

线程模型：
    paho-mqtt 自带网络线程，收到消息后用 run_coroutine_threadsafe 投回 FastAPI 的事件循环，
    再走 _ingest()，与钉钉/飞书/RPA 完全同一条归一化管线。
"""
from __future__ import annotations

import asyncio
import json
import threading
import time

from .config import settings


class MqttBridge:
    key = "iot"

    def __init__(self):
        self._client = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._on_message = None
        self.started = False
        self.connected = False
        self.last_error = ""
        self.broker = ""
        self.in_total = 0
        self.out_total = 0
        self.devices: dict[str, dict] = {}
        self._lock = threading.Lock()

    # ---------------- 生命周期 ----------------
    @property
    def enabled(self) -> bool:
        return str(getattr(settings, "MQTT_ENABLED", "0")).strip().lower() in ("1", "true", "yes", "on")

    def start(self, loop: asyncio.AbstractEventLoop, on_message) -> bool:
        if not self.enabled:
            return False
        if self.started:
            return True
        try:
            import paho.mqtt.client as mqtt
        except Exception as e:                                   # noqa: BLE001
            self.last_error = f"paho-mqtt 未安装：{e}"
            return False

        host = getattr(settings, "MQTT_HOST", "127.0.0.1") or "127.0.0.1"
        port = int(getattr(settings, "MQTT_PORT", 1883) or 1883)
        self.broker = f"{host}:{port}"
        self._loop = loop
        self._on_message = on_message
        client_id = getattr(settings, "MQTT_CLIENT_ID", "") or "umc-server"

        try:
            client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
        except Exception:
            client = mqtt.Client(client_id=client_id)
        user = getattr(settings, "MQTT_USERNAME", "") or ""
        if user:
            client.username_pw_set(user, getattr(settings, "MQTT_PASSWORD", "") or "")
        if str(getattr(settings, "MQTT_TLS", "0")).lower() in ("1", "true", "yes"):
            client.tls_set()

        client.on_connect = self._on_connect
        client.on_disconnect = self._on_disconnect
        client.on_message = self._on_paho_message
        client.reconnect_delay_set(min_delay=1, max_delay=15)
        self._client = client
        self.started = True
        try:
            client.connect_async(host, port, keepalive=30)
            client.loop_start()
        except Exception as e:                                   # noqa: BLE001
            self.last_error = f"连接 Broker 失败：{e}"
            self.started = False
            return False
        return True

    def stop(self) -> None:
        if self._client:
            try:
                self._client.loop_stop()
                self._client.disconnect()
            except Exception:
                pass
        self._client = None
        self.started = False
        self.connected = False

    def reload_credentials(self) -> None:
        """配置变更后重建连接（Broker 地址/账号可能变了）。"""
        if not self.enabled:
            return
        loop = self._loop
        cb = self._on_message
        self.stop()
        if loop and cb:
            self.start(loop, cb)

    # ---------------- paho 回调 ----------------
    def _on_connect(self, client, userdata, flags, rc, properties=None):
        code = getattr(rc, "value", rc)
        if int(code) == 0:
            self.connected = True
            self.last_error = ""
            prefix = getattr(settings, "MQTT_PREFIX", "umc") or "umc"
            client.subscribe(f"{prefix}/+/+/in", qos=1)
            client.subscribe(f"{prefix}/+/+/status", qos=1)
            try:
                from . import db
                db.ha_event("mqtt_connect", self.broker, "MQTT Broker 连接成功，已订阅入站主题")
            except Exception:
                pass
        else:
            self.connected = False
            self.last_error = f"CONNACK rc={code}"

    def _on_disconnect(self, client, userdata, *args):
        self.connected = False
        try:
            from . import db
            db.ha_event("mqtt_disconnect", self.broker, "与 Broker 断开，客户端自动重连中")
        except Exception:
            pass

    def _on_paho_message(self, client, userdata, msg):
        try:
            topic = msg.topic
            parts = topic.split("/")
            if len(parts) != 4:
                return
            prefix, platform, device, kind = parts
            raw = msg.payload.decode("utf-8", errors="replace")
            if kind == "status":
                self._mark_device(device, raw)
                return
            if kind != "in":
                return
            try:
                payload = json.loads(raw)
            except Exception:
                payload = {"content": raw}
            payload.setdefault("sender", device)
            payload.setdefault("chat", device)
            payload.setdefault("platform", platform or "iot")
            payload.setdefault("conv_id", f"mqtt:{device}")
            payload.setdefault("msg_key", f"mqtt-{device}-{time.time():.3f}")
            self.in_total += 1
            self._mark_device(device, "online")
            if self._loop and self._on_message:
                asyncio.run_coroutine_threadsafe(self._on_message(payload), self._loop)
        except Exception as e:                                   # noqa: BLE001
            self.last_error = f"处理入站消息失败：{e}"

    def _mark_device(self, device: str, raw: str) -> None:
        with self._lock:
            d = self.devices.setdefault(device, {})
            d["last_seen"] = time.time()
            d["status"] = raw[:20]

    # ---------------- 出站 ----------------
    def publish(self, device: str, text: str, msg_id: str = "",
                platform: str = "iot") -> tuple[bool, str]:
        if not (self.started and self.connected and self._client):
            return False, f"MQTT 未连接（{self.last_error or 'broker 不可达'}）"
        prefix = getattr(settings, "MQTT_PREFIX", "umc") or "umc"
        topic = f"{prefix}/{platform}/{device}/out"
        body = json.dumps({"text": text, "msg_id": msg_id, "ts": time.time()},
                          ensure_ascii=False)
        try:
            info = self._client.publish(topic, body, qos=1, timeout=5)
            if info.rc != 0:
                return False, f"MQTT 发布失败 rc={info.rc}"
            info.wait_for_publish(timeout=5)
            self.out_total += 1
            return True, ""
        except Exception as e:                                   # noqa: BLE001
            return False, f"MQTT 发布异常：{e}"

    def health(self) -> dict:
        if not self.enabled:
            return {"ok": False, "simulated": False,
                    "reason": "MQTT 未启用（.env 中 MQTT_ENABLED=1 可开启）"}
        if self.connected:
            return {"ok": True, "simulated": False, "broker": self.broker,
                    "devices": len(self.devices), "in": self.in_total, "out": self.out_total}
        return {"ok": False, "simulated": False,
                "reason": self.last_error or "MQTT 正在连接 Broker…", "broker": self.broker}

    def snapshot(self) -> dict:
        with self._lock:
            devs = [{"device": k, "last_seen": v.get("last_seen", 0),
                     "status": v.get("status", "")} for k, v in self.devices.items()]
        return {
            "enabled": self.enabled, "started": self.started, "connected": self.connected,
            "broker": self.broker, "in_total": self.in_total, "out_total": self.out_total,
            "last_error": self.last_error, "devices": devs,
        }


mqtt_bridge = MqttBridge()
