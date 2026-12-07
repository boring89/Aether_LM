"""Erasure coding and secret sharing over GF(256) (M19), in pure Python.

``encode(data, k, m)`` -> ``k + m`` shards, any ``k`` of which rebuild the data
(systematic Reed-Solomon with a Cauchy matrix: every ``k`` rows of [I; C]
are invertible). ``split(secret, k, n)`` -> ``n`` Shamir shares, any ``k`` of
which give the secret and fewer give nothing at all.

Speed comes from ``bytes.translate``: multiplying a whole shard by one field
element is a single table lookup per byte in C, and adding shards is an XOR
of two big integers.
"""

from __future__ import annotations

import os

_EXP = [0] * 512
_LOG = [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def gmul(a: int, b: int) -> int:
    return 0 if a == 0 or b == 0 else _EXP[_LOG[a] + _LOG[b]]


def ginv(a: int) -> int:
    if a == 0:
        raise ZeroDivisionError("0 has no inverse in GF(256)")
    return _EXP[255 - _LOG[a]]


MUL = [bytes(gmul(c, v) for v in range(256)) for c in range(256)]


def _scale(data: bytes, c: int) -> bytes:
    return data.translate(MUL[c]) if c != 1 else data


def _xor(a: bytes, b: bytes) -> bytes:
    return (int.from_bytes(a, "big") ^ int.from_bytes(b, "big")).to_bytes(len(a), "big")


def _combine(rows: list[bytes], coefficients: list[int]) -> bytes:
    out = 0
    for row, c in zip(rows, coefficients):
        if c:
            out ^= int.from_bytes(_scale(row, c), "big")
    return out.to_bytes(len(rows[0]), "big")


def _matrix_row(index: int, k: int) -> list[int]:
    if index < k:
        return [1 if j == index else 0 for j in range(k)]
    x = index  # parity rows: Cauchy 1 / (x_i + y_j), x in k.., y in 0..k-1, all distinct
    return [ginv(x ^ j) for j in range(k)]


def _invert(matrix: list[list[int]]) -> list[list[int]]:
    n = len(matrix)
    a = [row[:] + [1 if i == j else 0 for j in range(n)] for i, row in enumerate(matrix)]
    for col in range(n):
        pivot = next(r for r in range(col, n) if a[r][col])
        a[col], a[pivot] = a[pivot], a[col]
        inv = ginv(a[col][col])
        a[col] = [gmul(v, inv) for v in a[col]]
        for r in range(n):
            if r != col and a[r][col]:
                f = a[r][col]
                a[r] = [v ^ gmul(f, w) for v, w in zip(a[r], a[col])]
    return [row[n:] for row in a]


def encode(data: bytes, k: int, m: int) -> list[bytes]:
    if not (1 <= k and k + m <= 256):
        raise ValueError("need 1 <= k and k + m <= 256")
    size = -(-len(data) // k) or 1
    padded = data.ljust(size * k, b"\0")
    shards = [padded[i * size:(i + 1) * size] for i in range(k)]
    for j in range(k, k + m):
        shards.append(_combine(shards[:k], _matrix_row(j, k)))
    return shards


def decode(shards: dict[int, bytes], k: int, length: int) -> bytes:
    """``shards``: index -> shard for at least ``k`` indices; ``length``: the original data length."""
    if len(shards) < k:
        raise ValueError(f"need {k} shards, have {len(shards)}")
    chosen = sorted(shards)[:k]
    if chosen == list(range(k)):
        return b"".join(shards[i] for i in chosen)[:length]
    inverse = _invert([_matrix_row(i, k) for i in chosen])
    rows = [shards[i] for i in chosen]
    data = [_combine(rows, inverse[r]) for r in range(k)]
    return b"".join(data)[:length]


def split(secret: bytes, k: int, n: int) -> dict[int, bytes]:
    """Shamir shares at x = 1..n; the polynomial's constant term is the secret, byte by byte."""
    if not 1 <= k <= n <= 255:
        raise ValueError("need 1 <= k <= n <= 255")
    coefficients = [os.urandom(len(secret)) for _ in range(k - 1)]
    shares = {}
    for x in range(1, n + 1):
        share, power = secret, 1
        for c in coefficients:
            power = gmul(power, x)
            share = _xor(share, _scale(c, power))
        shares[x] = share
    return shares


def join(shares: dict[int, bytes]) -> bytes:
    """Lagrange interpolation at 0 from any ``k`` shares (more is fine)."""
    xs = sorted(shares)
    secret = bytes(len(shares[xs[0]]))
    for j in xs:
        weight = 1
        for m in xs:
            if m != j:
                weight = gmul(weight, gmul(m, ginv(m ^ j)))
        secret = _xor(secret, _scale(shares[j], weight))
    return secret
