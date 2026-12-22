"""Minimal Solidity ABI encoder / decoder (standard library only).

Supports the subset needed for DEX quoting and Multicall3:
uintN / intN / address / bool / bytesN / bytes / string,
tuples, fixed arrays and dynamic arrays (nested freely).
"""

from .keccak import selector


# ---------------------------------------------------------------- type parsing

def _split_top(s: str):
    """Split 'a,(b,c),d' on top-level commas."""
    parts, depth, cur = [], 0, ""
    for ch in s:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    if cur:
        parts.append(cur)
    return parts


def parse_type(t: str):
    t = t.strip()
    if t.endswith("]"):
        i = t.rindex("[")
        inner, size = t[:i], t[i + 1:-1]
        return ("array", parse_type(inner), int(size) if size else None)
    if t.startswith("("):
        return ("tuple", [parse_type(p) for p in _split_top(t[1:-1])])
    return ("base", t)


def _is_dynamic(node) -> bool:
    kind = node[0]
    if kind == "base":
        return node[1] in ("bytes", "string")
    if kind == "array":
        return node[2] is None or _is_dynamic(node[1])
    return any(_is_dynamic(c) for c in node[1])


# ------------------------------------------------------------------- encoding

def _pad32(b: bytes) -> bytes:
    return b + b"\x00" * (-len(b) % 32)


def _enc_base(name: str, v) -> bytes:
    if name.startswith("uint"):
        v = int(v)
        if v < 0:
            raise ValueError(f"negative value for {name}")
        return v.to_bytes(32, "big")
    if name.startswith("int"):
        return (int(v) % (1 << 256)).to_bytes(32, "big")
    if name == "address":
        return int(str(v), 16).to_bytes(32, "big")
    if name == "bool":
        return (1 if v else 0).to_bytes(32, "big")
    if name in ("bytes", "string"):
        raw = v.encode() if isinstance(v, str) and name == "string" else bytes(v)
        return len(raw).to_bytes(32, "big") + _pad32(raw)
    if name.startswith("bytes"):
        return _pad32(bytes(v))
    raise ValueError(f"unsupported type {name}")


def _enc_sequence(nodes, values) -> bytes:
    heads, tails = [], []
    head_len = sum(32 if _is_dynamic(n) else _static_size(n) for n in nodes)
    for n, v in zip(nodes, values):
        enc = _encode(n, v)
        if _is_dynamic(n):
            heads.append((head_len + sum(len(t) for t in tails)).to_bytes(32, "big"))
            tails.append(enc)
        else:
            heads.append(enc)
    return b"".join(heads) + b"".join(tails)


def _static_size(node) -> int:
    if node[0] == "base":
        return 32
    if node[0] == "array":
        return node[2] * _static_size(node[1])
    return sum(_static_size(c) for c in node[1])


def _encode(node, value) -> bytes:
    kind = node[0]
    if kind == "base":
        return _enc_base(node[1], value)
    if kind == "tuple":
        return _enc_sequence(node[1], value)
    inner, size = node[1], node[2]
    value = list(value)
    if size is None:
        return len(value).to_bytes(32, "big") + _enc_sequence([inner] * len(value), value)
    return _enc_sequence([inner] * size, value)


def encode(types, values) -> bytes:
    node = ("tuple", [parse_type(t) for t in types])
    return _encode(node, values)


def encode_call(signature: str, *args) -> bytes:
    """encode_call('getAmountsOut(uint256,address[])', 10**6, [a, b])"""
    arg_str = signature[signature.index("(") + 1:-1]
    types = _split_top(arg_str) if arg_str else []
    return selector(signature) + encode(types, list(args))


# ------------------------------------------------------------------- decoding

def _word(data: bytes, off: int) -> int:
    return int.from_bytes(data[off:off + 32], "big")


def _decode(node, data: bytes, off: int):
    kind = node[0]
    if kind == "base":
        name = node[1]
        if name in ("bytes", "string"):
            ln = _word(data, off)
            raw = data[off + 32:off + 32 + ln]
            return raw.decode(errors="replace") if name == "string" else raw
        w = _word(data, off)
        if name.startswith("uint"):
            return w
        if name.startswith("int"):
            bits = int(name[3:] or 256)
            w &= (1 << bits) - 1
            return w - (1 << bits) if w >= 1 << (bits - 1) else w
        if name == "address":
            return "0x" + data[off + 12:off + 32].hex()
        if name == "bool":
            return w != 0
        if name.startswith("bytes"):
            return data[off:off + int(name[5:])]
        raise ValueError(f"unsupported type {name}")
    if kind == "tuple":
        return _dec_sequence(node[1], data, off)
    inner, size = node[1], node[2]
    if size is None:
        size = _word(data, off)
        off += 32
    return _dec_sequence([inner] * size, data, off)


def _dec_sequence(nodes, data: bytes, base: int):
    out, cur = [], base
    for n in nodes:
        if _is_dynamic(n):
            out.append(_decode(n, data, base + _word(data, cur)))
            cur += 32
        else:
            out.append(_decode(n, data, cur))
            cur += _static_size(n)
    return out


def decode(types, data: bytes):
    return _decode(("tuple", [parse_type(t) for t in types]), data, 0)
