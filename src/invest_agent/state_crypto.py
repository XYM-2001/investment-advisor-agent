"""Fernet-encrypted tar.gz archive for persisting portfolio state in a private GitHub branch."""

from __future__ import annotations

import base64
import hashlib
import io
import tarfile
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

STATE_RELATIVE_PATHS: tuple[str, ...] = (
    "data/portfolio.db",
    "config/profile.yaml",
    "reports/latest.md",
    "reports/latest_actions.json",
)


def _derive_fernet_key(raw_key: str) -> bytes:
    cleaned = raw_key.strip()
    if not cleaned:
        raise ValueError("STATE_ENCRYPTION_KEY cannot be empty.")
    try:
        decoded = base64.urlsafe_b64decode(cleaned.encode("ascii"))
        if len(decoded) == 32 and len(cleaned) == 44:
            return cleaned.encode("ascii")
    except Exception:
        pass
    digest = hashlib.sha256(cleaned.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


def pack_state(root: Path, out_path: Path, key: str) -> list[str]:
    """Pack existing state files under `root` into an encrypted archive at `out_path`."""
    fernet = Fernet(_derive_fernet_key(key))
    buf = io.BytesIO()
    packed: list[str] = []
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for rel in STATE_RELATIVE_PATHS:
            src = root / rel
            if src.is_file():
                tf.add(src, arcname=rel)
                packed.append(rel)
    if not packed:
        raise FileNotFoundError(f"No state files found under {root} to pack.")
    encrypted = fernet.encrypt(buf.getvalue())
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(encrypted)
    return packed


def unpack_state(in_path: Path, root: Path, key: str) -> list[str]:
    """Decrypt `in_path` and safely extract state files into `root`."""
    fernet = Fernet(_derive_fernet_key(key))
    raw = in_path.read_bytes()
    try:
        decrypted = fernet.decrypt(raw)
    except InvalidToken as exc:
        raise ValueError("Invalid STATE_ENCRYPTION_KEY or corrupted state archive.") from exc

    root_resolved = root.resolve()
    extracted: list[str] = []
    with tarfile.open(fileobj=io.BytesIO(decrypted), mode="r:gz") as tf:
        for member in tf.getmembers():
            if not member.isfile():
                raise ValueError(f"Refusing non-regular tar member: {member.name}")
            rel = Path(member.name)
            if rel.is_absolute() or ".." in rel.parts:
                raise ValueError(f"Refusing unsafe tar member path: {member.name}")
            dest = (root_resolved / rel).resolve()
            if not dest.is_relative_to(root_resolved):
                raise ValueError(f"Refusing path outside root: {member.name}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            fobj = tf.extractfile(member)
            if fobj is None:
                continue
            dest.write_bytes(fobj.read())
            extracted.append(member.name.replace("\\", "/"))
    return extracted
