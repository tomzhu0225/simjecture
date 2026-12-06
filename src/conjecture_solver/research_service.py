"""Local evidence service for running sandboxed experiments, recording receipts, and reviews."""

# This local API assumes cooperative same-account agents, not hostile ones.

from __future__ import annotations

import os
import subprocess
import time

from .research_core import ResearchService
from .research_lab import Lab, main
from .research_reviews import ResearchVerdict
from .research_storage import fingerprint, put, sha
from .research_swarm_rpc import SWARM_CALL_OPS

__all__ = [
    "SWARM_CALL_OPS",
    "Lab",
    "ResearchService",
    "ResearchVerdict",
    "fingerprint",
    "main",
    "os",
    "put",
    "sha",
    "subprocess",
    "time",
]

if __name__ == "__main__":
    main()
