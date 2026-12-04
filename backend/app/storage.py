"""PDF file storage on the data volume.

Layout: UPLOAD_DIR/<document_id>/<version_no>-<sha256 prefix>.pdf
Files are never overwritten or deleted when a document is replaced, so every version
in the chain stays downloadable and rollback needs no file operations.
The database stores paths relative to UPLOAD_DIR.
"""

import hashlib
import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException, UploadFile

from app import config

_READ_CHUNK = 1024 * 1024


@dataclass
class StagedFile:
    path: Path
    sha256: bytes
    size: int
    original_filename: str


def _tmp_dir() -> Path:
    d = config.UPLOAD_DIR / ".incoming"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _safe_name(name: str) -> str:
    base = Path(name or "document.pdf").name
    return "".join(c for c in base if c.isalnum() or c in "._- ")[:200] or "document.pdf"


async def stage_upload(file: UploadFile) -> StagedFile:
    """Stream an upload to a temp file, enforcing size and PDF signature."""
    if not (file.filename or "").lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Only PDF files are supported")

    fd, tmp = tempfile.mkstemp(suffix=".pdf", dir=_tmp_dir())
    digest = hashlib.sha256()
    size = 0
    try:
        with os.fdopen(fd, "wb") as out:
            first = True
            while True:
                chunk = await file.read(_READ_CHUNK)
                if not chunk:
                    break
                if first:
                    if b"%PDF-" not in chunk[:1024]:
                        raise HTTPException(status_code=400, detail="File is not a PDF")
                    first = False
                size += len(chunk)
                if size > config.MAX_UPLOAD_BYTES:
                    raise HTTPException(
                        status_code=413, detail=f"File exceeds {config.MAX_UPLOAD_BYTES // (1024 * 1024)} MB"
                    )
                digest.update(chunk)
                out.write(chunk)
        if size == 0:
            raise HTTPException(status_code=400, detail="Empty file")
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return StagedFile(Path(tmp), digest.digest(), size, _safe_name(file.filename))


def stage_local_file(src: Path) -> StagedFile:
    """Copy a local PDF into staging (seeding, tests)."""
    fd, tmp = tempfile.mkstemp(suffix=".pdf", dir=_tmp_dir())
    os.close(fd)
    shutil.copyfile(src, tmp)
    data = Path(tmp).read_bytes()
    return StagedFile(Path(tmp), hashlib.sha256(data).digest(), len(data), _safe_name(src.name))


def relative_path_for(document_id: int, version_no: int, sha256: bytes) -> str:
    return f"{document_id}/{version_no}-{sha256.hex()[:16]}.pdf"


def commit_staged(staged: StagedFile, relative: str) -> Path:
    dest = resolve(relative)
    dest.parent.mkdir(parents=True, exist_ok=True)
    os.replace(staged.path, dest)
    return dest


def discard(staged: StagedFile) -> None:
    staged.path.unlink(missing_ok=True)


def resolve(relative: str) -> Path:
    root = config.UPLOAD_DIR.resolve()
    path = (root / relative).resolve()
    if root not in path.parents:
        raise ValueError("storage path escapes upload directory")
    return path
