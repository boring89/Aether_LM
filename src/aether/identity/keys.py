"""Aether's key pair (M14): Ed25519 through macOS's CryptoKit, via a small Swift helper.

The private key lives in ``<identity dir>/key.json`` (mode 0600). Aether's
identifier is derived from the public key, so it does not depend on a
model, a machine or a name: ``aether:`` + the first 20 base32 characters of
SHA-256(public key).
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import subprocess
import threading
from pathlib import Path

SOURCE = Path(__file__).with_name("sign.swift")


class KeyError_(RuntimeError):
    pass


def identifier(public: bytes) -> str:
    return "aether:" + base64.b32encode(hashlib.sha256(public).digest()).decode().lower()[:20]


class Signer:
    """A long-lived ``aether-sign`` process."""

    def __init__(self, binary: Path | None = None):
        if binary is None:
            from aether.config.settings import DATA_DIR
            binary = DATA_DIR / "bin" / "aether-sign"
        self.binary = Path(binary)
        self._process: subprocess.Popen | None = None
        self._lock = threading.Lock()

    def _ensure(self) -> subprocess.Popen:
        if self._process is not None and self._process.poll() is None:
            return self._process
        if not self.binary.exists() or self.binary.stat().st_mtime < SOURCE.stat().st_mtime:
            if shutil.which("swiftc") is None:
                raise KeyError_("swiftc is needed to build the signing helper")
            self.binary.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["swiftc", "-O", str(SOURCE), "-o", str(self.binary)], check=True, capture_output=True,
                           timeout=300)
        self._process = subprocess.Popen([str(self.binary)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, text=True, bufsize=1)
        self._process.stdout.readline()
        return self._process

    def _call(self, **request) -> dict:
        with self._lock:
            process = self._ensure()
            process.stdin.write(json.dumps(request) + "\n")
            process.stdin.flush()
            reply = json.loads(process.stdout.readline() or "{}")
        if "error" in reply:
            raise KeyError_(reply["error"])
        return reply

    def keygen(self) -> tuple[bytes, bytes]:
        reply = self._call(op="keygen")
        return base64.b64decode(reply["private"]), base64.b64decode(reply["public"])

    def public(self, private: bytes) -> bytes:
        return base64.b64decode(self._call(op="public", private=base64.b64encode(private).decode())["public"])

    def sign(self, private: bytes, data: bytes) -> bytes:
        return base64.b64decode(self._call(op="sign", private=base64.b64encode(private).decode(),
                                           data=base64.b64encode(data).decode())["signature"])

    def verify(self, public: bytes, data: bytes, signature: bytes) -> bool:
        return bool(self._call(op="verify", public=base64.b64encode(public).decode(),
                               data=base64.b64encode(data).decode(),
                               signature=base64.b64encode(signature).decode())["valid"])

    def seal(self, key: bytes, data: bytes) -> bytes:
        return base64.b64decode(self._call(op="seal", key=base64.b64encode(key).decode(),
                                           data=base64.b64encode(data).decode())["sealed"])

    def open(self, key: bytes, sealed: bytes) -> bytes:
        return base64.b64decode(self._call(op="open", key=base64.b64encode(key).decode(),
                                           sealed=base64.b64encode(sealed).decode())["data"])

    def close(self) -> None:
        if self._process is not None:
            try:
                self._process.stdin.close()
                self._process.wait(2)
                self._process.stdout.close()
            except (OSError, subprocess.SubprocessError):
                self._process.kill()
            self._process = None


class KeyPair:
    """Loads or creates the key file; signs and verifies with it."""

    def __init__(self, directory: Path, signer: Signer | None = None):
        self.dir = Path(directory)
        self.signer = signer or Signer()
        path = self.dir / "key.json"
        if path.exists():
            data = json.loads(path.read_text())
            self.private = base64.b64decode(data["private"])
            self.public = base64.b64decode(data["public"])
            if self.signer.public(self.private) != self.public:
                raise KeyError_(f"{path}: the public key does not match the private key")
            self.created = False
        else:
            self.private, self.public = self.signer.keygen()
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as fh:
                json.dump({"private": base64.b64encode(self.private).decode(),
                           "public": base64.b64encode(self.public).decode()}, fh)
            tmp.replace(path)
            self.created = True

    @property
    def id(self) -> str:
        return identifier(self.public)

    def sign(self, data: bytes) -> bytes:
        return self.signer.sign(self.private, data)

    def verify(self, data: bytes, signature: bytes, public: bytes | None = None) -> bool:
        return self.signer.verify(public or self.public, data, signature)
