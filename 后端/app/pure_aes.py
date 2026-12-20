"""pure_aes.py — 纯 Python 的 AES 解密（仅用于企业微信入站图片 / 多媒体的 AES-256-CBC 解密）。

为什么不用 pycryptodome：
  · 这台 Windows 机的应用控制策略会拦截 pycryptodome 的原生 .pyd
    （Crypto.Cipher._raw_aes*.pyd，WinError 4551）；
  · feishu_stream_connector 里已经预注入了 Crypto 桩模块（避免 lark_oapi 导入失败），
    桩里的 Crypto.Cipher.AES 一被调用就抛 RuntimeError；
  · 所以企业微信图片的 AES-256-CBC 解密必须绕开 Crypto，走纯 Python 实现。

实现内容：
  · AES 分组加解密（128 / 192 / 256 位密钥，这里只用 256 位）
  · CBC 模式的解密（PKCS#7 去填充）
  · 不含任何第三方依赖，纯字节运算，约 200 行

接口：
  decrypt_cbc(data: bytes, key: bytes, iv: bytes | None = None) -> bytes
"""
from __future__ import annotations

# ------------------------------------------------------------------ S 盒与逆 S 盒
_SBOX = (
    0x63, 0x7C, 0x77, 0x7B, 0xF2, 0x6B, 0x6F, 0xC5, 0x30, 0x01, 0x67, 0x2B, 0xFE, 0xD7, 0xAB, 0x76,
    0xCA, 0x82, 0xC9, 0x7D, 0xFA, 0x59, 0x47, 0xF0, 0xAD, 0xD4, 0xA2, 0xAF, 0x9C, 0xA4, 0x72, 0xC0,
    0xB7, 0xFD, 0x93, 0x26, 0x36, 0x3F, 0xF7, 0xCC, 0x34, 0xA5, 0xE5, 0xF1, 0x71, 0xD8, 0x31, 0x15,
    0x04, 0xC7, 0x23, 0xC3, 0x18, 0x96, 0x05, 0x9A, 0x07, 0x12, 0x80, 0xE2, 0xEB, 0x27, 0xB2, 0x75,
    0x09, 0x83, 0x2C, 0x1A, 0x1B, 0x6E, 0x5A, 0xA0, 0x52, 0x3B, 0xD6, 0xB3, 0x29, 0xE3, 0x2F, 0x84,
    0x53, 0xD1, 0x00, 0xED, 0x20, 0xFC, 0xB1, 0x5B, 0x6A, 0xCB, 0xBE, 0x39, 0x4A, 0x4C, 0x58, 0xCF,
    0xD0, 0xEF, 0xAA, 0xFB, 0x43, 0x4D, 0x33, 0x85, 0x45, 0xF9, 0x02, 0x7F, 0x50, 0x3C, 0x9F, 0xA8,
    0x51, 0xA3, 0x40, 0x8F, 0x92, 0x9D, 0x38, 0xF5, 0xBC, 0xB6, 0xDA, 0x21, 0x10, 0xFF, 0xF3, 0xD2,
    0xCD, 0x0C, 0x13, 0xEC, 0x5F, 0x97, 0x44, 0x17, 0xC4, 0xA7, 0x7E, 0x3D, 0x64, 0x5D, 0x19, 0x73,
    0x60, 0x81, 0x4F, 0xDC, 0x22, 0x2A, 0x90, 0x88, 0x46, 0xEE, 0xB8, 0x14, 0xDE, 0x5E, 0x0B, 0xDB,
    0xE0, 0x32, 0x3A, 0x0A, 0x49, 0x06, 0x24, 0x5C, 0xC2, 0xD3, 0xAC, 0x62, 0x91, 0x95, 0xE4, 0x79,
    0xE7, 0xC8, 0x37, 0x6D, 0x8D, 0xD5, 0x4E, 0xA9, 0x6C, 0x56, 0xF4, 0xEA, 0x65, 0x7A, 0xAE, 0x08,
    0xBA, 0x78, 0x25, 0x2E, 0x1C, 0xA6, 0xB4, 0xC6, 0xE8, 0xDD, 0x74, 0x1F, 0x4B, 0xBD, 0x8B, 0x8A,
    0x70, 0x3E, 0xB5, 0x66, 0x48, 0x03, 0xF6, 0x0E, 0x61, 0x35, 0x57, 0xB9, 0x86, 0xC1, 0x1D, 0x9E,
    0xE1, 0xF8, 0x98, 0x11, 0x69, 0xD9, 0x8E, 0x94, 0x9B, 0x1E, 0x87, 0xE9, 0xCE, 0x55, 0x28, 0xDF,
    0x8C, 0xA1, 0x89, 0x0D, 0xBF, 0xE6, 0x42, 0x68, 0x41, 0x99, 0x2D, 0x0F, 0xB0, 0x54, 0xBB, 0x16,
)

_INV_SBOX = [0] * 256
for _i, _v in enumerate(_SBOX):
    _INV_SBOX[_v] = _i
_INV_SBOX = tuple(_INV_SBOX)

_RCON = (0x00, 0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36)


def _xtime(a: int) -> int:
    a <<= 1
    if a & 0x100:
        a ^= 0x11B
    return a & 0xFF


def _mul(a: int, b: int) -> int:
    """GF(2^8) 乘法（a·b mod x^8+x^4+x^3+x+1）。"""
    r = 0
    while b:
        if b & 1:
            r ^= a
        a = _xtime(a)
        b >>= 1
    return r


# ------------------------------------------------------------------ 密钥扩展
def _expand_key(key: bytes) -> list[list[int]]:
    """返回轮密钥列表：每个元素是 16 字节的轮密钥（4 个 32 位字）。"""
    nk = len(key) // 4
    if len(key) not in (16, 24, 32):
        raise ValueError("AES 密钥长度必须是 16 / 24 / 32 字节")
    nr = nk + 6
    w = [list(key[4 * i:4 * i + 4]) for i in range(nk)]
    for i in range(nk, 4 * (nr + 1)):
        temp = list(w[i - 1])
        if i % nk == 0:
            temp = temp[1:] + temp[:1]
            temp = [_SBOX[b] for b in temp]
            temp[0] ^= _RCON[i // nk]
        elif nk > 6 and i % nk == 4:
            temp = [_SBOX[b] for b in temp]
        w.append([w[i - nk][j] ^ temp[j] for j in range(4)])
    return [sum(w[4 * r:4 * r + 4], []) for r in range(nr + 1)]


# ------------------------------------------------------------------ 加 / 解密分组
def _add_round_key(s: list[int], rk: list[int]) -> None:
    for i in range(16):
        s[i] ^= rk[i]


def _shift_rows(s: list[int], inverse: bool = False) -> None:
    # 列主序：s[r + 4c]
    if not inverse:
        shifts = (0, 1, 2, 3)
    else:
        shifts = (0, 3, 2, 1)
    out = s[:]
    for r in range(4):
        sh = shifts[r]
        for c in range(4):
            out[r + 4 * c] = s[r + 4 * ((c + sh) % 4)]
    s[:] = out


def _mix_columns(s: list[int], inverse: bool = False) -> None:
    for c in range(4):
        i = 4 * c
        a0, a1, a2, a3 = s[i], s[i + 1], s[i + 2], s[i + 3]
        if not inverse:
            s[i] = _mul(a0, 2) ^ _mul(a1, 3) ^ a2 ^ a3
            s[i + 1] = a0 ^ _mul(a1, 2) ^ _mul(a2, 3) ^ a3
            s[i + 2] = a0 ^ a1 ^ _mul(a2, 2) ^ _mul(a3, 3)
            s[i + 3] = _mul(a0, 3) ^ a1 ^ a2 ^ _mul(a3, 2)
        else:
            s[i] = _mul(a0, 14) ^ _mul(a1, 11) ^ _mul(a2, 13) ^ _mul(a3, 9)
            s[i + 1] = _mul(a0, 9) ^ _mul(a1, 14) ^ _mul(a2, 11) ^ _mul(a3, 13)
            s[i + 2] = _mul(a0, 13) ^ _mul(a1, 9) ^ _mul(a2, 14) ^ _mul(a3, 11)
            s[i + 3] = _mul(a0, 11) ^ _mul(a1, 13) ^ _mul(a2, 9) ^ _mul(a3, 14)


def encrypt_block(block: bytes, key: bytes) -> bytes:
    rks = _expand_key(key)
    s = list(block)
    _add_round_key(s, rks[0])
    nr = len(rks) - 1
    for r in range(1, nr):
        s[:] = [_SBOX[b] for b in s]
        _shift_rows(s)
        _mix_columns(s)
        _add_round_key(s, rks[r])
    s[:] = [_SBOX[b] for b in s]
    _shift_rows(s)
    _add_round_key(s, rks[nr])
    return bytes(s)


def decrypt_block(block: bytes, key: bytes) -> bytes:
    rks = _expand_key(key)
    s = list(block)
    nr = len(rks) - 1
    _add_round_key(s, rks[nr])
    for r in range(nr - 1, 0, -1):
        _shift_rows(s, inverse=True)
        s[:] = [_INV_SBOX[b] for b in s]
        _add_round_key(s, rks[r])
        _mix_columns(s, inverse=True)
    _shift_rows(s, inverse=True)
    s[:] = [_INV_SBOX[b] for b in s]
    _add_round_key(s, rks[0])
    return bytes(s)


# ------------------------------------------------------------------ CBC 模式
def encrypt_cbc(data: bytes, key: bytes, iv: bytes | None = None,
                block_size: int = 16) -> bytes:
    """AES-CBC 加密并做 PKCS#7 填充（主要用于测试；block_size 可设 32 模拟企业微信）。"""
    if iv is None:
        iv = key[:16]
    if len(iv) != 16:
        raise ValueError("IV 必须是 16 字节")
    pad = block_size - (len(data) % block_size)
    padded = data + bytes([pad]) * pad
    prev = iv
    out = bytearray()
    for off in range(0, len(padded), 16):
        blk = bytes(a ^ b for a, b in zip(padded[off:off + 16], prev))
        enc = encrypt_block(blk, key)
        out.extend(enc)
        prev = enc
    return bytes(out)


def decrypt_cbc(data: bytes, key: bytes, iv: bytes | None = None) -> bytes:
    """AES-CBC 解密并去 PKCS#7 填充。iv 缺省取 key[:16]（企业微信的规则）。"""
    if not data or len(data) % 16 != 0:
        raise ValueError("密文长度必须是 16 的倍数")
    if iv is None:
        iv = key[:16]
    if len(iv) != 16:
        raise ValueError("IV 必须是 16 字节")
    prev = iv
    out = bytearray()
    for off in range(0, len(data), 16):
        blk = data[off:off + 16]
        dec = decrypt_block(blk, key)
        out.extend(bytes(a ^ b for a, b in zip(dec, prev)))
        prev = blk
    # PKCS#7 去填充：标准是 1..16；企业微信多媒体资源按 32 字节块去填充，可能到 32
    pad = out[-1] if out else 0
    if 1 <= pad <= 32 and len(out) >= pad and out[-pad:] == bytes([pad]) * pad:
        del out[-pad:]
    return bytes(out)
