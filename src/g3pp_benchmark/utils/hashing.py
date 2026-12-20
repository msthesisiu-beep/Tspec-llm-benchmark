"""Stable file hashing and document identifiers."""

import hashlib
from pathlib import Path


def sha256_file(path: Path) -> str:
    """Return the SHA-256 digest of a file without loading it all into memory."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def stable_document_id(
    release: str, specification_number: str, version: str, source_sha256: str
) -> str:
    """Derive a deterministic DOC identifier from pinned source identity."""
    identity = "\x1f".join(
        (release.strip(), specification_number.strip(), version.strip(), source_sha256.lower())
    )
    return f"DOC-{hashlib.sha256(identity.encode('utf-8')).hexdigest()[:20].upper()}"
