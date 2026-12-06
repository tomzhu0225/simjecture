"""Local, workspace-scoped research knowledge shared by the UI, CLI and agents.

The index is derived data. Source versions and retrieval receipts retain their
identity; a search result never becomes accepted scientific evidence.
"""

from __future__ import annotations

import fcntl as fcntl
import subprocess as subprocess
import threading as threading
import time as time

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
    MAX_FILES,
    KnowledgeIndexerMixin,
)
from .knowledge_query import (
    STOP_WORDS,
    KnowledgeQueryMixin,
)
from .knowledge_store import (
    _KNOWLEDGE_SCHEMA_STATEMENTS as _KNOWLEDGE_SCHEMA_STATEMENTS,
)
from .knowledge_store import (
    MAX_FILE_BYTES,
    PARSER_VERSION,
    KnowledgeStore,
    digest,
    read_json,
    tokens,
)


class Knowledge(KnowledgeIndexerMixin, KnowledgeQueryMixin):
    """Local, workspace-scoped research knowledge index and query interface."""


__all__ = [
    "DEFAULT_EXCLUDES",
    "DOCUMENT_SUFFIXES",
    "EXCLUDED_DIRS",
    "MAX_FILES",
    "MAX_FILE_BYTES",
    "PARSER_VERSION",
    "SPECIAL_NAMES",
    "STOP_WORDS",
    "TEXT_SUFFIXES",
    "Knowledge",
    "KnowledgeIndexerMixin",
    "KnowledgeQueryMixin",
    "KnowledgeStore",
    "chunks",
    "digest",
    "document_title",
    "extract",
    "read_json",
    "tokens",
]
