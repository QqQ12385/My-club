"""wecom_crypto.py — 企业微信回调加解密（纯 Python，零依赖）

为什么不直接用 pycryptodome：
  飞书连接器为了绕开 Windows 应用控制策略对 Crypto 原生扩展的拦截，
  在 sys.modules 里注入了「完整 Crypto 桩模块」，把真库整个顶掉了。
  所以这里自己实现 AES-256-CBC + PKCS7，避免被桩模块污染。

协议（企业微信「接收消息服务器URL」验证 / 消息回调）：
  signature = sha1(sorted([token, timestamp, nonce, echostr]) 拼接)
  密文 = base64(AES-256-CBC(key=b64decode(EncodingAESKey + "="), iv=key[:16], PKCS7))
  明文 = random(16B) + msg_len(4B, 网络序) + msg + receiveid
"""
from __future__ import annotations

import base64
import hashlib
import struct

# ---------------------------------------------------------------- AES 常量
SBOX = (
    0x63, 0x7c, 0x77, 0x7b, 0xf2, 0x6b, 0x6f, 0xc5, 0x30, 0x01, 0x67, 0x2b, 0xfe, 0xd7, 0xab, 0x76,
    0xca, 0x82, 0xc9, 0x7d, 0xfa, 0x59, 0x47, 0xf0, 0xad, 0xd4, 0xa2, 0xaf, 0x9c, 0xa4, 0x72, 0xc0,
    0xb7, 0xfd, 0x93, 0x26, 0x36, 0x3f, 0xf7, 0xcc, 0x34, 0xa5, 0xe5, 0xf1, 0x71, 0xd8, 0x31, 0x15,
    0x04, 0xc7, 0x23, 0xc3, 0x18, 0x96, 0x05, 0x9a, 0x07, 0x12, 0x80, 0xe2, 0xeb, 0x27, 0xb2, 0x75,
    0x09, 0x83, 0x2c, 0x1a, 0x1b, 0x6e, 0x5a, 0xa0, 0x52, 0x3b, 0xd6, 0xb3, 0x29, 0xe3, 0x2f, 0x84,
    0x53, 0xd1, 0x00, 0xed, 0x20, 0xfc, 0xb1, 0x5b, 0x6a, 0xcb, 0xbe, 0x39, 0x4a, 0x4c, 0x58, 0xcf,
    0xd0, 0xef, 0xaa, 0xfb, 0x43, 0x4d, 0x33, 0x85, 0x45, 0xf9, 0x02, 0x7f, 0x50, 0x3c, 0x9f, 0xa8,
    0x51, 0xa3, 0x40, 0x8f, 0x92, 0x9d, 0x38, 0xf5, 0xbc, 0xb6, 0xda, 0x21, 0x10, 0xff, 0xf3, 0xd2,
    0xcd, 0x0c, 0x13, 0xec, 0x5f, 0x97, 0x44, 0x17, 0xc4, 0xa7, 0x7e, 0x3d, 0x64, 0x5d, 0x19, 0x73,
    0x60, 0x81, 0x4f, 0xdc, 0x22, 0x2a, 0x90, 0x88, 0x46, 0xee, 0xb8, 0x14, 0xde, 0x5e, 0x0b, 0xdb,
    0xe0, 0x32, 0x3a, 0x0a, 0x49, 0x06, 0x24, 0x5c, 0xc2, 0xd3, 0xac, 0x62, 0x91, 0x95, 0xe4, 0x79,
    0xe7, 0xc8, 0x37, 0x6d, 0x8d, 0xd5, 0x4e, 0xa9, 0x6c, 0x56, 0xf4, 0xea, 0x65, 0x7a, 0xae, 0x08,
    0xba, 0x78, 0x25, 0x2e, 0x1c, 0xa6, 0xb4, 0xc6, 0xe8, 0xdd, 0x74, 0x1f, 0x4b, 0xbd, 0x8b, 0x8a,
    0x70, 0x3e, 0xb5, 0x66, 0x48, 0x03, 0xf6, 0x0e, 0x61, 0x35, 0x57, 0xb9, 0x86, 0xc1, 0x1d, 0x9e,
    0xe1, 0xf8, 0x98, 0x11, 0x69, 0xd9, 0x8e, 0x94, 0x9b, 0x1e, 0x87, 0xe9, 0xce, 0x55, 0x28, 0xdf,
    0x8c, 0xa1, 0x89, 0x0d, 0xbf, 0xe6, 0x42, 0x68, 0x41, 0x99, 0x2d, 0x0f, 0xb0, 0x54, 0xbb, 0x16,
)

INV_SBOX = [0] * 256
for _i, _v in enumerate(SBOX):
    INV_SBOX[_v] = _i

RCON = (0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40)


def _gmul(a: int, b: int) -> int:
    """GF(2^8) 乘法。"""
    p = 0
    for _ in range(8):
        if b & 1:
            p ^= a
        hi = a & 0x80
        a = (a << 1) & 0xFF
        if hi:
            a ^= 0x1B
        b >>= 1
    return p


def _expand_key(key: bytes) -> list[bytes]:
    """AES-256 密钥扩展，返回 15 个 16 字节轮密钥。"""
    if len(key) != 32:
        raise ValueError("AES-256 需要 32 字节密钥")
    w = [list(key[4 * i:4 * i + 4]) for i in range(8)]
    for i in range(8, 60):
        t = list(w[i - 1])
        if i % 8 == 0:
            t = t[1:] + t[:1]
            t = [SBOX[b] for b in t]
            t[0] ^= RCON[i // 8 - 1]
        elif i % 8 == 4:
            t = [SBOX[b] for b in t]
        w.append([w[i - 8][j] ^ t[j] for j in range(4)])
    return [bytes(b for word in w[r * 4:(r + 1) * 4] for b in word) for r in range(15)]


def _shift_rows(s: list[int]) -> list[int]:
    """行移位（state 按列优先存放：index = r + 4c）。"""
    return [s[r + 4 * ((c + r) % 4)] for c in range(4) for r in range(4)]


def _inv_shift_rows(s: list[int]) -> list[int]:
    return [s[r + 4 * ((c - r) % 4)] for c in range(4) for r in range(4)]


def _mix_columns(s: list[int]) -> list[int]:
    out = [0] * 16
    for c in range(4):
        a0, a1, a2, a3 = s[4 * c:4 * c + 4]
        out[4 * c + 0] = _gmul(a0, 2) ^ _gmul(a1, 3) ^ a2 ^ a3
        out[4 * c + 1] = a0 ^ _gmul(a1, 2) ^ _gmul(a2, 3) ^ a3
        out[4 * c + 2] = a0 ^ a1 ^ _gmul(a2, 2) ^ _gmul(a3, 3)
        out[4 * c + 3] = _gmul(a0, 3) ^ a1 ^ a2 ^ _gmul(a3, 2)
    return out


def _inv_mix_columns(s: list[int]) -> list[int]:
    out = [0] * 16
    for c in range(4):
        a0, a1, a2, a3 = s[4 * c:4 * c + 4]
        out[4 * c + 0] = _gmul(a0, 14) ^ _gmul(a1, 11) ^ _gmul(a2, 13) ^ _gmul(a3, 9)
        out[4 * c + 1] = _gmul(a0, 9) ^ _gmul(a1, 14) ^ _gmul(a2, 11) ^ _gmul(a3, 13)
        out[4 * c + 2] = _gmul(a0, 13) ^ _gmul(a1, 9) ^ _gmul(a2, 14) ^ _gmul(a3, 11)
        out[4 * c + 3] = _gmul(a0, 11) ^ _gmul(a1, 13) ^ _gmul(a2, 9) ^ _gmul(a3, 14)
    return out


def _xor(a: list[int], b: bytes) -> list[int]:
    return [x ^ y for x, y in zip(a, b)]


def encrypt_block(rk: list[bytes], block: bytes) -> bytes:
    s = _xor(list(block), rk[0])
    for rnd in range(1, 14):
        s = [SBOX[b] for b in s]
        s = _shift_rows(s)
        s = _mix_columns(s)
        s = _xor(s, rk[rnd])
    s = [SBOX[b] for b in s]
    s = _shift_rows(s)
    s = _xor(s, rk[14])
    return bytes(s)


def decrypt_block(rk: list[bytes], block: bytes) -> bytes:
    s = _xor(list(block), rk[14])
    for rnd in range(13, 0, -1):
        s = _inv_shift_rows(s)
        s = [INV_SBOX[b] for b in s]
        s = _xor(s, rk[rnd])
        s = _inv_mix_columns(s)
    s = _inv_shift_rows(s)
    s = [INV_SBOX[b] for b in s]
    s = _xor(s, rk[0])
    return bytes(s)


def cbc_decrypt(key: bytes, iv: bytes, data: bytes) -> bytes:
    if len(data) % 16:
        raise ValueError("密文长度必须是 16 的倍数")
    rk = _expand_key(key)
    out = bytearray()
    prev = iv
    for i in range(0, len(data), 16):
        block = data[i:i + 16]
        plain = decrypt_block(rk, block)
        out += bytes(x ^ y for x, y in zip(plain, prev))
        prev = block
    return bytes(out)


def cbc_encrypt(key: bytes, iv: bytes, data: bytes) -> bytes:
    if len(data) % 16:
        raise ValueError("明文长度必须是 16 的倍数")
    rk = _expand_key(key)
    out = bytearray()
    prev = iv
    for i in range(0, len(data), 16):
        block = bytes(x ^ y for x, y in zip(data[i:i + 16], prev))
        enc = encrypt_block(rk, block)
        out += enc
        prev = enc
    return bytes(out)


# ---------------------------------------------------------------- PKCS7
def pkcs7_pad(data: bytes, block: int = 32) -> bytes:
    n = block - (len(data) % block)
    return data + bytes([n]) * n


def pkcs7_unpad(data: bytes) -> bytes:
    if not data:
        raise ValueError("空数据")
    n = data[-1]
    if n < 1 or n > 32 or data[-n:] != bytes([n]) * n:
        raise ValueError("PKCS7 填充非法")
    return data[:-n]


# ---------------------------------------------------------------- 协议层
def signature(token: str, timestamp: str, nonce: str, encrypt: str) -> str:
    """企业微信签名：四个值字典序排序后拼接取 sha1。"""
    items = sorted([token, timestamp, nonce, encrypt])
    return hashlib.sha1("".join(items).encode("utf-8")).hexdigest()


def decrypt_message(encrypt_b64: str, aes_key: str, receiveid: str = "") -> str:
    """解密回调包体，返回消息明文。"""
    key = base64.b64decode((aes_key or "") + "=")
    if len(key) != 32:
        raise ValueError(f"EncodingAESKey 长度异常（解出 {len(key)} 字节，应为 32）")
    raw = base64.b64decode(encrypt_b64)
    plain = pkcs7_unpad(cbc_decrypt(key, key[:16], raw))
    if len(plain) < 20:
        raise ValueError("明文长度不足")
    msg_len = struct.unpack("!I", plain[16:20])[0]
    msg = plain[20:20 + msg_len].decode("utf-8")
    got_receiveid = plain[20 + msg_len:].decode("utf-8", errors="ignore")
    if receiveid and got_receiveid and got_receiveid != receiveid:
        raise ValueError(f"receiveid 不匹配（收到 {got_receiveid}，期望 {receiveid}）")
    return msg


def encrypt_message(msg: str, aes_key: str, receiveid: str = "") -> str:
    """加密消息（仅用于本地自测，构造和官方一致的报文）。"""
    key = base64.b64decode((aes_key or "") + "=")
    body = msg.encode("utf-8")
    payload = b"0123456789abcdef" + struct.pack("!I", len(body)) + body + receiveid.encode("utf-8")
    return base64.b64encode(cbc_encrypt(key, key[:16], pkcs7_pad(payload))).decode()
