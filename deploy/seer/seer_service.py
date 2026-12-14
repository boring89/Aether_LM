#!/usr/bin/env python3
"""The seer on the G16 (M41, 12-14): OmniParser v2's icon_caption, run by OpenVINO on the iGPU, behind a unix socket.

    SEER_SOCKET=/run/aether-seer/seer.sock SEER_MODEL_DIR=/var/lib/aether-seer/ir python -I seer_service.py

Started by systemd (aether-seer.service: no network, a read-only system and home, 4 GB at most). The HTTP layer is
the standard library only; numpy, Pillow and OpenVINO are imported when the model loads, in a thread of their own
(``warming`` until then), so the socket answers at once.

- ``GET /health`` -> ``{"state": "warming" | "ready" | "failed", "rev", "device"}`` (``error`` when failed);
- ``POST /name`` ``{"items": [{"dh": 16 hex, "png_b64": a PNG}]}`` -> ``[{"dh", "name", "score"}]`` in the order asked:
  ``name`` is the model's caption (or null), ``score`` the geometric mean of the probabilities of the tokens it
  chose (0..1). At most 8 MB a request, 256 crops, 1 MB and 1024 px a side a crop; 503 while warming.

One request at a time (the server has one thread), the crops of a request through the model in batches of 16.
Each crop is stretched to 64x64 (bilinear), as OmniParser does, then rescaled and normalised as the model's
processor says (manifest.json), prompt ``<CAPTION>``, greedy (computed in f32: ``SEER_PRECISION``), at most 20 new tokens, with the logits rules of the
model's generation_config.json that the converter checked and recorded (forced BOS and EOS, no repeated 3-grams,
min length). The model files are checked against the manifest's sha256s before they are loaded.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import io
import json
import logging
import math
import os
import re
import signal
import socketserver
import struct
import sys
import threading
from http.server import BaseHTTPRequestHandler
from pathlib import Path

LOG = logging.getLogger("aether-seer")
SOCKET = os.environ.get("SEER_SOCKET", "/run/aether-seer/seer.sock")
MODEL_DIR = os.environ.get("SEER_MODEL_DIR", "/var/lib/aether-seer/ir")
CACHE_DIR = os.environ.get("SEER_CACHE_DIR", "/var/cache/aether-seer")
DEVICE = os.environ.get("SEER_DEVICE", "GPU")  # "GPU" means the Intel iGPU, chosen by pick_device
# 12-14 (on the G16): the iGPU computes in f16 by default and then chose other tokens than transformers on 2 of the
# 39 labelled crops (low-score ones); in f32 it chose the same on all 39, p95 0.38 s a crop (f16: 0.11 s)
PRECISION = os.environ.get("SEER_PRECISION", "f32")

MAX_BODY = 8 * 1024 * 1024
MAX_ITEMS = 256
MAX_PNG = 1024 * 1024
MAX_SIDE = 1024
RUN_BATCH = 16
SIDE = 64
MAX_TEXT = 120
DH = re.compile(r"[0-9a-f]{16}")
PNG = b"\x89PNG\r\n\x1a\n"
MODEL_FILES = ("encoder.xml", "encoder.bin", "decoder.xml", "decoder.bin", "tokenizer.json")
GENERATION_KEYS = ("decoder_start_token_id", "eos_token_id", "pad_token_id", "forced_bos_token_id",
                   "forced_eos_token_id", "no_repeat_ngram_size", "min_length", "max_new_tokens")


def pick_device(core, want: str) -> str:
    """The device to run on. A bare "GPU" means the integrated Intel GPU, never a discrete one.

    On the G16, NVIDIA's OpenCL ICD makes the RTX 4060, which serves the 9B, show as an OpenVINO GPU too.
    The seer must never take it, so a GPU is accepted only if its name says Intel and does not say (dGPU).
    If none qualifies the service refuses to start, rather than falling back to some other GPU.
    """
    if want != "GPU":
        if want.startswith("GPU"):
            name = str(core.get_property(want, "FULL_DEVICE_NAME"))
            if "Intel" not in name or "dGPU" in name:
                raise RuntimeError(f"{want} is {name!r}, not the integrated Intel GPU")
        return want
    for dev in core.available_devices:
        if dev.startswith("GPU"):
            name = str(core.get_property(dev, "FULL_DEVICE_NAME"))
            if "Intel" in name and "dGPU" not in name:
                return dev
    raise RuntimeError("no integrated Intel GPU: install intel-opencl-icd (the RTX 4060 is never used)")


def compile_config(precision: str) -> dict:
    """OpenVINO's settings for both models: latency first, and the inference precision ("f32", "f16", or "" for the
    device's default)."""
    if precision not in ("f32", "f16", ""):
        raise RuntimeError(f"SEER_PRECISION {precision!r}: f32, f16 or empty")
    config = {"PERFORMANCE_HINT": "LATENCY"}
    if precision:
        config["INFERENCE_PRECISION_HINT"] = precision
    return config


# ---------------------------------------------------------------------------- tokens to text (stdlib)

def bytes_to_unicode() -> dict[int, str]:
    """The byte-level BPE alphabet (GPT-2, BART): every byte as a printable character."""
    keep = list(range(ord("!"), ord("~") + 1)) + list(range(ord("¡"), ord("¬") + 1)) + list(range(ord("®"), ord("ÿ") + 1))
    chars = keep[:]
    n = 0
    for b in range(256):
        if b not in keep:
            keep.append(b)
            chars.append(256 + n)
            n += 1
    return dict(zip(keep, (chr(c) for c in chars)))


class Detokenizer:
    """Ids to text from the model's tokenizer.json, as ``batch_decode(skip_special_tokens=True)`` would: special
    tokens dropped, byte-level BPE undone, the usual spaces before punctuation taken out."""

    def __init__(self, tokenizer: dict):
        vocab = (tokenizer.get("model") or {}).get("vocab") or {}
        self.tokens = {int(i): str(t) for t, i in vocab.items()}
        self.added: dict[int, str] = {}
        self.special: set[int] = set()
        for tok in tokenizer.get("added_tokens") or []:
            self.added[int(tok["id"])] = str(tok["content"])
            if tok.get("special"):
                self.special.add(int(tok["id"]))
        self.bytes = {c: b for b, c in bytes_to_unicode().items()}

    def decode(self, ids) -> str:
        out, pending = [], ""
        for i in ids:
            i = int(i)
            if i in self.special:
                continue
            if i in self.added:
                out.append(self._text(pending))
                pending = ""
                out.append(self.added[i])
                continue
            pending += self.tokens.get(i, "")
        out.append(self._text(pending))
        text = "".join(out)
        for a, b in ((" .", "."), (" ?", "?"), (" !", "!"), (" ,", ","), (" ' ", "'"), (" n't", "n't"),
                     (" 'm", "'m"), (" 's", "'s"), (" 've", "'ve"), (" 're", "'re")):
            text = text.replace(a, b)
        return text.strip()

    def _text(self, chars: str) -> str:
        return bytes(self.bytes[c] for c in chars if c in self.bytes).decode("utf-8", "replace")


def banned_ngrams(seq: list[int], n: int) -> set[int]:
    """The tokens that would repeat an n-gram already in ``seq`` (transformers' NoRepeatNGramLogitsProcessor)."""
    if n <= 0 or len(seq) + 1 < n:
        return set()
    prefix = tuple(seq[len(seq) - n + 1:]) if n > 1 else ()
    return {seq[i + n - 1] for i in range(len(seq) - n + 1) if tuple(seq[i:i + n - 1]) == prefix}


def png_size(data: bytes) -> tuple[int, int] | None:
    if len(data) < 24 or data[:8] != PNG or data[12:16] != b"IHDR":
        return None
    return struct.unpack(">II", data[16:24])


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_manifest(model_dir: Path, check: bool = True) -> dict:
    """manifest.json, with every file it lists present and (``check``) of the sha256 it says."""
    manifest = json.loads((model_dir / "manifest.json").read_text(encoding="utf-8"))
    files = manifest.get("files") or {}
    for name in MODEL_FILES:
        if name not in files:
            raise RuntimeError(f"the manifest lists no {name}")
    for name, want in files.items():
        if "/" in name or name.startswith("."):
            raise RuntimeError(f"an odd file name in the manifest: {name!r}")
        if check and sha256(model_dir / name) != want:
            raise RuntimeError(f"{name} is not the file the converter wrote (sha256 differs)")
    gen = manifest.get("generation") or {}
    missing = [k for k in ("decoder_start_token_id", "eos_token_id", "max_new_tokens") if gen.get(k) is None]
    if missing:
        raise RuntimeError(f"the manifest's generation lacks {missing}")
    unknown = set(gen) - set(GENERATION_KEYS)
    if unknown:
        raise RuntimeError(f"generation rules this service does not apply: {sorted(unknown)}")
    return manifest


# ---------------------------------------------------------------------------- the model (OpenVINO)


class Engine:
    """The converted model (convert_icon_caption.py): ``encoder`` (pixels -> the language encoder's states, the
    prompt folded in) and ``decoder`` (ids so far, encoder states -> the next token's logits)."""

    def __init__(self, model_dir: str | Path = MODEL_DIR, device: str = DEVICE, cache_dir: str | None = CACHE_DIR,
                 check: bool = True, precision: str = PRECISION):
        self.model_dir, self.device, self.cache_dir, self.check = Path(model_dir), device, cache_dir, check
        self.precision = precision
        self.rev = ""
        self.manifest: dict = {}

    def load(self) -> None:
        self.manifest = read_manifest(self.model_dir, self.check)
        self.rev = str(self.manifest.get("rev") or "")[:16]
        os.environ.setdefault("OPENVINO_TELEMETRY_OPTOUT", "1")
        import numpy as np
        import openvino as ov
        from PIL import Image

        self.np, self.Image = np, Image
        Image.MAX_IMAGE_PIXELS = MAX_SIDE * MAX_SIDE
        core = ov.Core()
        if self.cache_dir:
            try:
                core.set_property({"CACHE_DIR": str(self.cache_dir)})
            except Exception as exc:  # noqa: BLE001 - a cache is only faster
                LOG.warning("no kernel cache: %s", exc)
        config = compile_config(self.precision)
        self.device = pick_device(core, self.device)
        LOG.warning("device %s: %s (%s)", self.device, core.get_property(self.device, "FULL_DEVICE_NAME"),
                    self.precision or "default precision")
        self.encoder = core.compile_model(str(self.model_dir / "encoder.xml"), self.device, config)
        self.decoder = core.compile_model(str(self.model_dir / "decoder.xml"), self.device, config)
        tokenizer = json.loads((self.model_dir / "tokenizer.json").read_text(encoding="utf-8"))
        self.detok = Detokenizer(tokenizer)
        image = self.manifest.get("image") or {}
        if int(image.get("side", SIDE)) != SIDE:
            raise RuntimeError(f"the model was converted for {image.get('side')} px, not {SIDE}")
        self.scale = float(image.get("rescale_factor", 1 / 255))
        self.mean = np.array(image.get("image_mean", [0.485, 0.456, 0.406]), dtype=np.float32).reshape(3, 1, 1)
        self.std = np.array(image.get("image_std", [0.229, 0.224, 0.225]), dtype=np.float32).reshape(3, 1, 1)
        self.gen = dict(self.manifest["generation"])
        self.name([self._blank()])   # the first run compiles the kernels: warm here, not on a request

    def _blank(self) -> bytes:
        out = io.BytesIO()
        self.Image.new("RGB", (SIDE, SIDE), (128, 128, 128)).save(out, format="PNG")
        return out.getvalue()

    def pixels(self, png: bytes):
        """One crop as the model's input: RGB, stretched to 64x64 (bilinear, as OmniParser's cv2.resize), rescaled,
        normalised, channels first."""
        np = self.np
        with self.Image.open(io.BytesIO(png)) as im:
            im = im.convert("RGB").resize((SIDE, SIDE), self.Image.BILINEAR)
            arr = np.asarray(im, dtype=np.float32).transpose(2, 0, 1) * self.scale
        return (arr - self.mean) / self.std

    def generate(self, pixel_values) -> list[tuple[list[int], float]]:
        """Greedy decoding with the recorded rules; (generated ids, score) per row."""
        np = self.np
        gen = self.gen
        enc = self.encoder([pixel_values])[self.encoder.output(0)]
        rows = pixel_values.shape[0]
        start, eos = int(gen["decoder_start_token_id"]), int(gen["eos_token_id"])
        pad = int(gen.get("pad_token_id") if gen.get("pad_token_id") is not None else eos)
        steps = int(gen["max_new_tokens"])
        longest = 1 + steps
        seqs = [[start] for _ in range(rows)]
        done = [False] * rows
        logps: list[list[float]] = [[] for _ in range(rows)]
        for _ in range(steps):
            logits = self.decoder([np.array(seqs, dtype=np.int64), enc])[self.decoder.output(0)]
            now = len(seqs[0])
            for b in range(rows):
                if done[b]:
                    seqs[b].append(pad)
                    continue
                row = logits[b].astype(np.float64)
                if now == 1 and gen.get("forced_bos_token_id") is not None:
                    tok = int(gen["forced_bos_token_id"])
                elif now == longest - 1 and gen.get("forced_eos_token_id") is not None:
                    tok = int(gen["forced_eos_token_id"])
                else:
                    chosen = row.copy()
                    if now < int(gen.get("min_length") or 0):
                        chosen[eos] = -np.inf
                    for t in banned_ngrams(seqs[b], int(gen.get("no_repeat_ngram_size") or 0)):
                        chosen[t] = -np.inf
                    tok = int(chosen.argmax())
                    top = row.max()
                    logps[b].append(float(row[tok] - top - math.log(float(np.exp(row - top).sum()))))
                seqs[b].append(tok)
                if tok == eos:
                    done[b] = True
            if all(done):
                break
        out = []
        for b in range(rows):
            ids = seqs[b][1:]
            if eos in ids:
                ids = ids[:ids.index(eos) + 1]
            score = math.exp(sum(logps[b]) / len(logps[b])) if logps[b] else 0.0
            out.append((ids, score))
        return out

    def name(self, pngs: list[bytes]) -> list[tuple[str | None, float]]:
        np = self.np
        out: list[tuple[str | None, float]] = []
        for i in range(0, len(pngs), RUN_BATCH):
            batch = np.stack([self.pixels(p) for p in pngs[i:i + RUN_BATCH]]).astype(np.float32)
            for ids, score in self.generate(batch):
                text = self.detok.decode(ids)[:MAX_TEXT]
                out.append((text or None, round(score, 4)))
        return out


# ---------------------------------------------------------------------------- the service


class Service:
    """The state the socket reports, and the one lock every use of the model takes."""

    def __init__(self, engine):
        self.engine = engine
        self.state = "warming"
        self.error = ""
        self._lock = threading.Lock()

    def warm(self) -> None:
        try:
            with self._lock:
                self.engine.load()
            self.state = "ready"
            LOG.warning("ready on %s (rev %s)", self.engine.device, self.engine.rev)
        except Exception as exc:  # noqa: BLE001 - reported by /health; systemd sees the service up
            self.state, self.error = "failed", f"{type(exc).__name__}: {exc}"[:300]
            LOG.error("the model did not load: %s", self.error)

    def health(self) -> dict:
        out = {"state": self.state, "rev": getattr(self.engine, "rev", ""), "device": getattr(self.engine, "device", "")}
        if self.error:
            out["error"] = self.error
        return out

    def name(self, payload) -> tuple[int, object]:
        if self.state != "ready":
            return 503, {"state": self.state}
        items = payload.get("items") if isinstance(payload, dict) else None
        if not isinstance(items, list) or not items:
            return 400, {"error": "items: a list of {dh, png_b64}"}
        if len(items) > MAX_ITEMS:
            return 400, {"error": f"at most {MAX_ITEMS} crops a request"}
        dhs, pngs = [], []
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("dh"), str) or not DH.fullmatch(item["dh"]):
                return 400, {"error": "each item needs a dh of 16 hex digits"}
            raw = item.get("png_b64")
            if not isinstance(raw, str) or len(raw) > MAX_PNG * 4 // 3 + 8:
                return 400, {"error": f"crop {item['dh']}: png_b64 missing or over {MAX_PNG} bytes"}
            try:
                png = base64.b64decode(raw, validate=True)
            except (binascii.Error, ValueError):
                return 400, {"error": f"crop {item['dh']}: not base64"}
            size = png_size(png)
            if size is None or not (0 < size[0] <= MAX_SIDE and 0 < size[1] <= MAX_SIDE) or len(png) > MAX_PNG:
                return 400, {"error": f"crop {item['dh']}: not a PNG of at most {MAX_SIDE} px a side"}
            dhs.append(item["dh"])
            pngs.append(png)
        try:
            with self._lock:
                named = self.engine.name(pngs)
        except Exception as exc:  # noqa: BLE001 - one bad request is not the service down
            LOG.warning("naming failed: %s", exc)
            return 500, {"error": f"{type(exc).__name__}"}
        return 200, [{"dh": dh, "name": text, "score": score} for dh, (text, score) in zip(dhs, named)]


class Handler(BaseHTTPRequestHandler):
    server_version = "aether-seer/1"
    sys_version = ""
    timeout = 15

    def address_string(self) -> str:   # a unix socket has no peer address
        return "unix"

    def log_message(self, fmt, *args) -> None:
        LOG.debug(fmt, *args)

    def _send(self, status: int, obj) -> None:
        body = json.dumps(obj, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path != "/health":
            return self._send(404, {"error": "GET /health only"})
        self._send(200, self.server.service.health())

    def do_POST(self) -> None:
        if self.path != "/name":
            return self._send(404, {"error": "POST /name only"})
        length = self.headers.get("Content-Length", "")
        if not length.isdigit():
            return self._send(411, {"error": "a Content-Length is needed"})
        if int(length) > MAX_BODY:
            self.close_connection = True
            return self._send(413, {"error": f"at most {MAX_BODY} bytes a request"})
        body = self.rfile.read(int(length))
        if len(body) != int(length):
            return self._send(400, {"error": "the request was cut short"})
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return self._send(400, {"error": "not JSON"})
        status, reply = self.server.service.name(payload)
        self._send(status, reply)


class Server(socketserver.UnixStreamServer):
    """One request at a time, so the model is used serially."""

    def __init__(self, path: str, service: Service):
        self.service = service
        target = Path(path)
        if target.is_socket():
            target.unlink()   # a stale socket from a previous run
        super().__init__(path, Handler)
        os.chmod(path, 0o660)

    def handle_error(self, request, client_address) -> None:
        """A caller that hung up (its 2 s were over) is a line in the log, not a traceback."""
        LOG.info("a request ended early: %s", sys.exc_info()[1])


def main() -> int:
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(levelname)s %(message)s")
    os.environ.setdefault("OPENVINO_TELEMETRY_OPTOUT", "1")
    os.umask(0o007)
    service = Service(Engine())
    server = Server(SOCKET, service)
    threading.Thread(target=service.warm, name="seer-warm", daemon=True).start()

    def stop(*_):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    LOG.warning("listening on %s (model %s, device %s)", SOCKET, MODEL_DIR, DEVICE)
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        server.server_close()
        Path(SOCKET).unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
