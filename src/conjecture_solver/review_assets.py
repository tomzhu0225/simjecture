"""Complete immutable review files with bounded, read-only views."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import stat
import uuid
from pathlib import Path
from typing import Any

from .autonomous_flags import unhobble_core_safe_enabled
from .path_safety import resolve_contained_file
from .research_storage import sha

INLINE_SOURCE_BYTES = 32 * 1024
INLINE_PACKET_BYTES = 128 * 1024
UNHOBBLED_INLINE_PACKET_BYTES = 48 * 1024


def _detect_utf16_encoding(prefix: bytes) -> str | None:
    if prefix.startswith(b"\xff\xfe") and not prefix.startswith(b"\xff\xfe\x00\x00"):
        return "utf-16-le"
    if prefix.startswith(b"\xfe\xff"):
        return "utf-16-be"
    return None


def decode_page(block, max_bytes, *, encoding=None, strip_bom=True):
    """Finish a UTF-8 or UTF-16 codepoint at the page edge without splitting code units."""
    end = min(len(block), max_bytes)
    active_encoding = encoding or _detect_utf16_encoding(block)
    if active_encoding in {"utf-16-le", "utf-16-be"}:
        if end % 2 == 1 and end < len(block):
            end += 1
        while True:
            try:
                text = block[:end].decode(active_encoding)
                break
            except UnicodeDecodeError as error:
                if error.reason == "unexpected end of data" and end + 2 <= len(block):
                    end += 2
                    continue
                text = block[:end].decode(active_encoding, errors="replace")
                break
        if strip_bom and text.startswith("\ufeff"):
            text = text[1:]
        return text, end
    while True:
        try:
            return block[:end].decode("utf-8"), end
        except UnicodeDecodeError as error:
            if error.reason == "unexpected end of data" and end < len(block):
                end += 1
                continue
            return block[:end].decode("utf-8", errors="replace"), end


def object_directory(root):
    root = Path(root).resolve()
    directory = root / "review_objects"
    if directory.is_symlink():
        raise ValueError("Review objects must be real contained files")
    directory.mkdir(exist_ok=True)
    return directory


def _resolve_freeze_source(root, source, *, source_root=None):
    source_path = Path(source)
    if source_root is not None:
        base = Path(source_root)
        if source_path.is_absolute():
            try:
                rel = source_path.relative_to(base)
            except ValueError:
                try:
                    rel = source_path.relative_to(base.resolve())
                except ValueError as exc:
                    raise ValueError(f"Review source escapes source root: {source!r}") from exc
        else:
            rel = source_path
        return resolve_contained_file(base, rel)
    if not source_path.is_absolute():
        return resolve_contained_file(root, source_path)
    root_path = Path(root)
    for candidate_root in (root_path, root_path.resolve()):
        try:
            rel = source_path.relative_to(candidate_root)
        except ValueError:
            continue
        return resolve_contained_file(candidate_root, rel)
    if ".." in source_path.parts:
        raise ValueError(f"Review source must not contain parent traversal: {source!r}")
    return resolve_contained_file(source_path.parent, source_path.name)


def freeze_file(root, source, *, expected_sha256=None, source_root=None) -> dict[str, Any]:
    source = _resolve_freeze_source(root, source, source_root=source_root)
    digest = sha(source)
    if expected_sha256 is not None and digest != expected_sha256:
        raise ValueError("Review source changed from its frozen binding")
    directory = object_directory(root)
    target = directory / digest
    if not target.exists():
        temporary = directory / ("." + uuid.uuid4().hex)
        try:
            flags = (
                os.O_RDONLY
                | getattr(os, "O_NONBLOCK", 0)
                | getattr(os, "O_NOFOLLOW", 0)
            )
            fd = os.open(source, flags)
            with os.fdopen(fd, "rb") as src:
                if not stat.S_ISREG(os.fstat(src.fileno()).st_mode):
                    raise ValueError("Review source must be a regular file")
                with temporary.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
            if sha(temporary) != digest:
                raise ValueError("Review source changed while freezing")
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
    if target.is_symlink() or sha(target) != digest:
        raise ValueError("Immutable review object changed")
    return dict(
        path=f"review_objects/{digest}", sha256=digest, bytes=target.stat().st_size, read_only=True
    )


def freeze_json(root, value):
    data = json.dumps(value, sort_keys=True, allow_nan=False).encode()
    digest = hashlib.sha256(data).hexdigest()
    directory = object_directory(root)
    path = directory / digest
    if not path.exists():
        temporary = directory / ("." + uuid.uuid4().hex)
        try:
            temporary.write_bytes(data)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError("Immutable review object changed")
    return dict(path=f"review_objects/{digest}", sha256=digest, bytes=len(data), read_only=True)


def source_views(root, workspace, bindings, names):
    workspace = Path(workspace)
    sources, references = {}, {}
    for name in names:
        path = resolve_contained_file(workspace, name)
        reference = freeze_file(
            root, path, expected_sha256=bindings[name], source_root=workspace
        )
        references[name] = reference
        if reference["bytes"] <= INLINE_SOURCE_BYTES:
            raw = path.read_bytes()
            utf16 = _detect_utf16_encoding(raw[:4])
            if utf16 is not None:
                decoded = raw.decode(utf16, errors="strict")
                sources[name] = decoded[1:] if decoded.startswith("\ufeff") else decoded
            else:
                with contextlib.suppress(UnicodeDecodeError):
                    sources[name] = raw.decode("utf-8")
        reference["included_inline"] = name in sources
    return sources, references


def packet_view(root, packet, *, backend: str | None = None):
    """Bound model input, never the authoritative packet or acceptance hash."""
    limit = (
        min(INLINE_PACKET_BYTES, UNHOBBLED_INLINE_PACKET_BYTES)
        if unhobble_core_safe_enabled()
        else INLINE_PACKET_BYTES
    )
    if len(json.dumps(packet).encode()) <= limit:
        return packet
    reference = freeze_json(root, packet)
    if unhobble_core_safe_enabled() and backend != "builtin":
        retrieval = (
            "Use read-only native file tools (e.g. read_file) on the study-relative path in "
            "packet_reference. Each field below has a JSON path into the complete packet. Do not "
            "infer missing evidence from an excerpt; inspect relevant fields before deciding."
        )
    else:
        retrieval = (
            "Read the reference with read_review_asset(sha256, json_path, offset, "
            "max_bytes), or use read-only native file tools on its study-relative path. "
            "Each field below has a JSON path into the complete packet. Do not infer "
            "missing evidence from an excerpt; retrieve relevant fields before deciding."
        )
    view: dict[str, Any] = dict(
        packet_reference=reference,
        authority="Indexed view only. The complete packet and its hash remain authoritative.",
        retrieval=retrieval,
        fields={},
    )
    for key, value in packet.items():
        encoded = json.dumps(value).encode()
        if key == "target_claim" or (
            len(encoded) <= 4096 and len(json.dumps(view).encode()) + len(encoded) < 24000
        ):
            view[key] = value
        else:
            view["fields"][key] = dict(
                json_path=key,
                bytes=len(encoded),
                items=len(value) if isinstance(value, (list, dict)) else None,
            )
    return view


def read_asset(root, digest, *, json_path=None, offset=0, max_bytes=16384):
    from .evidence_paths import evidence_value
    from .research_audit import strict_json

    if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError("Choose a recorded review object SHA256")
    if (
        type(offset) is not int
        or offset < 0
        or type(max_bytes) is not int
        or not 1 <= max_bytes <= 65536
    ):
        raise ValueError("Use a nonnegative byte offset and a page of 1..65536 bytes")
    path = object_directory(root) / digest
    if path.is_symlink() or not path.is_file() or sha(path) != digest:
        raise ValueError("Review object missing or changed")
    file_encoding: str | None = None
    if json_path:
        if path.stat().st_size > 64 * 1024 * 1024:
            raise ValueError("Review object exceeds 64 MiB JSON inspection limit")
        raw_bytes = path.read_bytes()
        utf16 = _detect_utf16_encoding(raw_bytes[:4])
        if utf16 is not None:
            decoded_text = raw_bytes.decode(utf16)
            if decoded_text.startswith("\ufeff"):
                decoded_text = decoded_text[1:]
        else:
            decoded_text = raw_bytes.decode("utf-8")
        value = evidence_value(strict_json(decoded_text), json_path)
        data = json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
        total = len(data)
        block = data[offset : offset + max_bytes + 3]
    else:
        total = path.stat().st_size
        with path.open("rb") as stream:
            head = stream.read(4)
            file_encoding = _detect_utf16_encoding(head)
            stream.seek(offset)
            extra = 4 if file_encoding is not None else 3
            block = stream.read(max_bytes + extra)
    content, consumed = decode_page(
        block, max_bytes, encoding=file_encoding, strip_bom=(offset == 0)
    )
    end = offset + consumed
    return dict(
        sha256=digest,
        json_path=json_path,
        offset=offset,
        bytes=consumed,
        total_bytes=total,
        next_offset=end if end < total else None,
        content=content,
        authority="Hash-verified excerpt; scientific sufficiency requires review",
    )
