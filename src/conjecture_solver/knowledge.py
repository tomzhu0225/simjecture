"""Local, workspace-scoped research knowledge shared by the UI, CLI and agents.

The index is derived data. Source versions and retrieval receipts retain their
identity; a search result never becomes accepted scientific evidence.
"""

from __future__ import annotations

import subprocess as subprocess
import threading as threading
import time as time
from types import ModuleType

from .knowledge_extract import (
    DOCUMENT_SUFFIXES,
    SPECIAL_NAMES,
    TEXT_SUFFIXES,
    chunks,
    document_title,
    extract,
)
from .knowledge_indexer import (
    DEFAULT_EXCLUDES,
    EXCLUDED_DIRS,
    EXTRACT_WORKER_MAX_DOCS,
    EXTRACT_WORKER_TIMEOUT,
    MAX_FILES,
    KnowledgeIndexerMixin,
)
from .knowledge_query import (
    MAX_READ_SPAN_CHARS,
    MAX_READ_SPAN_CHUNKS,
    STOP_WORDS,
    KnowledgeQueryMixin,
)
from .knowledge_store import (
    _KNOWLEDGE_SCHEMA_STATEMENTS as _KNOWLEDGE_SCHEMA_STATEMENTS,
)
from .knowledge_store import (
    LOCAL_SCHEMA_VERSION,
    MAX_FILE_BYTES,
    MAX_NOTEBOOK_BYTES,
    MAX_TEXT_FILE_BYTES,
    PARSER_VERSION,
    KnowledgeStore,
    decode_version_content,
    digest,
    encode_version_content,
    index_text,
    is_single_symbol_query,
    read_json,
    tokens,
)

fcntl: ModuleType | None
try:
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None
else:
    fcntl = _fcntl


class Knowledge(KnowledgeIndexerMixin, KnowledgeQueryMixin):
    """Local, workspace-scoped research knowledge index and query interface."""


__all__ = [
    "DEFAULT_EXCLUDES",
    "DOCUMENT_SUFFIXES",
    "EXCLUDED_DIRS",
    "EXTRACT_WORKER_MAX_DOCS",
    "EXTRACT_WORKER_TIMEOUT",
    "LOCAL_SCHEMA_VERSION",
    "MAX_FILES",
    "MAX_FILE_BYTES",
    "MAX_NOTEBOOK_BYTES",
    "MAX_READ_SPAN_CHARS",
    "MAX_READ_SPAN_CHUNKS",
    "MAX_TEXT_FILE_BYTES",
    "PARSER_VERSION",
    "SPECIAL_NAMES",
    "STOP_WORDS",
    "TEXT_SUFFIXES",
    "Knowledge",
    "KnowledgeIndexerMixin",
    "KnowledgeQueryMixin",
    "KnowledgeStore",
    "chunks",
    "decode_version_content",
    "digest",
    "document_title",
    "encode_version_content",
    "extract",
    "index_text",
    "is_single_symbol_query",
    "read_json",
    "tokens",
]
