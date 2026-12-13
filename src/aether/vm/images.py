"""The Debian images Aether's VM is built from, and their pinned checksums (12-13).

docs/m8-vm.md promised a SHA512 check of the image that the code never did; ``verify_image``
is that check. A hash is pinned here only after it has been compared with Debian's SHA512SUMS
for the exact file that was downloaded.
"""

from __future__ import annotations

import hashlib
import tarfile
from pathlib import Path

from .machine import VMError

IMAGES = {
    # the image the Mac VM was provisioned from (downloaded 12-07 to ~/models/vm with its SHA512SUMS;
    # 12-13: the archive there matched line 40 of that SHA512SUMS). provision.py clones the raw disk
    # extracted from it ("raw"); the archive is what the hash covers.
    "arm64": {
        "file": "debian-13-nocloud-arm64.tar.xz",
        "raw": "disk.raw",
        "sha512": "c016c1dffe34dd56d5f37244008e3ac03efb17fc1663cfe67af1d65d8a7d0875557f161b9249483f694838da227afb3b4624677e63fd691ed20586ffb64f3dd2",
    },
    # the G16's image (step 6 of docs/vm-g16-plan.md): the dated build 20261209-2687, downloaded 12-13 over
    # HTTPS from cloud.debian.org to the G16 (~/aether-vm-download/20261209-2687). It matched that build's
    # SHA512SUMS there, and a second copy of SHA512SUMS fetched separately on the Mac. Debian publishes
    # no signature for the cloud images' SHA512SUMS.
    "x86_64": {
        "file": "debian-13-nocloud-amd64-20261209-2687.tar.xz",
        "raw": "disk.raw",
        "sha512": "71349d9bbd543bbe61857c0b3776f4be33c8d8b57210757234b2641ed00c7e07f8d9e7f0f84a8fe268f7441ff8d8e3bffb7626d78ed849b62164ea93148e71b9",
    },
}

CHUNK = 1 << 20


def sha512_of(path: Path) -> str:
    """Stream the file: the images are hundreds of MB, never read whole."""
    digest = hashlib.sha512()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(CHUNK), b""):
            digest.update(block)
    return digest.hexdigest()


def verify_image(path: Path, sha512: str | None) -> None:
    """Raise VMError("BAD_IMAGE") unless the file at ``path`` has exactly this SHA512."""
    path = Path(path)
    if not sha512:
        raise VMError("BAD_IMAGE", f"no pinned SHA512 for {path.name}: pin it before using the image")
    if not path.is_file():
        raise VMError("BAD_IMAGE", f"{path} does not exist")
    actual = sha512_of(path)
    if actual != sha512.strip().lower():
        raise VMError("BAD_IMAGE", f"{path.name}: SHA512 {actual[:16]}… is not the pinned {sha512[:16]}…")


def member_sha512(archive: Path, member: str) -> str:
    """The SHA512 of one file inside a .tar.xz, streamed (12-13 review: the raw disk is what gets cloned,
    so it is checked against the verified archive it came from; tarfile reads Debian's sparse disk.raw)."""
    try:
        with tarfile.open(archive, "r:xz") as tar:
            source = tar.extractfile(tar.getmember(member))
            if source is None:
                raise VMError("BAD_IMAGE", f"{member} in {Path(archive).name} is not a file")
            digest = hashlib.sha512()
            for block in iter(lambda: source.read(CHUNK), b""):
                digest.update(block)
            return digest.hexdigest()
    except (OSError, KeyError, tarfile.TarError) as exc:
        raise VMError("BAD_IMAGE", f"cannot read {member} from {Path(archive).name}: {exc}") from exc


def verify_extracted(image: Path, archive: Path, member: str) -> None:
    """Raise VMError("BAD_IMAGE") unless ``image`` is byte for byte ``member`` of ``archive``."""
    image = Path(image)
    if not image.is_file():
        raise VMError("BAD_IMAGE", f"{image} does not exist")
    if sha512_of(image) != member_sha512(archive, member):
        raise VMError("BAD_IMAGE", f"{image.name} is not the {member} in {Path(archive).name}")
