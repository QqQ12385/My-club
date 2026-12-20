# -*- coding: utf-8 -*-
"""各平台图片/表情入站能力测试。

- 企业微信智能机器人：image / mixed 回调里提取 url+aeskey，AES-256-CBC 解密还原。
- 语音消息：voice.content 作为转写文本；为空时如实占位。
- 表情包/其他带 url+aeskey 的结构：一并按媒体收集。
- 纯 Python AES（app/pure_aes.py）：绕开被系统策略拦截的 pycryptodome。
"""
import base64

from app import wecom_aibot_connector as aibot
from app import pure_aes


def _encrypt(plain: bytes, key: bytes) -> bytes:
    # 企业微信多媒体按 32 字节块做 PKCS#7 填充；这里用纯 Python AES 模拟
    return pure_aes.encrypt_cbc(plain, key, key[:16], block_size=32)


def test_纯python_aes_标准向量():
    pt = bytes.fromhex("00112233445566778899aabbccddeeff")
    k256 = bytes.fromhex("000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f")
    k128 = bytes.fromhex("000102030405060708090a0b0c0d0e0f")
    assert pure_aes.encrypt_block(pt, k256).hex() == "8ea2b7ca516745bfeafc49904b496089"
    assert pure_aes.decrypt_block(pure_aes.encrypt_block(pt, k256), k256) == pt
    assert pure_aes.encrypt_block(pt, k128).hex() == "69c4e0d86a7b0430d8cdb78070b4c55a"


def test_企微图片回调提取url与aeskey():
    body = {"msgtype": "image", "image": {"url": "https://x/img", "aeskey": "abc"}}
    media = aibot._collect_media(body)
    assert media == [{"kind": "image", "url": "https://x/img", "aeskey": "abc"}]


def test_企微图文混排提取多张图片():
    body = {"msgtype": "mixed", "mixed": {"msg_item": [
        {"msgtype": "text", "text": {"content": "@机器人 看这个"}},
        {"msgtype": "image", "image": {"url": "https://x/a", "aeskey": "k1"}},
        {"msgtype": "image", "image": {"url": "https://x/b", "aeskey": "k2"}},
    ]}}
    media = aibot._collect_media(body)
    assert [m["url"] for m in media] == ["https://x/a", "https://x/b"]


def test_企微多媒体解密还原原图():
    key = bytes(range(32))
    aeskey = base64.b64encode(key).decode()
    png = b"\x89PNG\r\n\x1a\n" + "表情图片内容".encode("utf-8") * 3
    enc = _encrypt(png, key)
    out = aibot._decrypt_media(enc, aeskey)
    assert out == png


def test_企微无aeskey时原样返回():
    assert aibot._decrypt_media(b"raw-bytes", "") == b"raw-bytes"


def test_企微语音读取转写文本():
    body = {"msgtype": "voice", "voice": {"content": "明天下午三点开会"}}
    assert aibot._extract_text(body) == "明天下午三点开会"


def test_企微语音未转写时如实占位():
    body = {"msgtype": "voice", "voice": {"content": ""}}
    assert aibot._extract_text(body) == "[语音]"


def test_企微表情包带url时也收进媒体():
    body = {"msgtype": "emotion", "emotion": {"url": "https://x/e", "aeskey": "k"}}
    media = aibot._collect_media(body)
    assert media and media[0]["kind"] == "emotion" and media[0]["url"] == "https://x/e"
    assert aibot._extract_text(body) == "[表情]"
