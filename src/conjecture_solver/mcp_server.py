"""MCP/DSH bridge for the model-independent Simjecture campaign kernel.

The bridge is intentionally a thin adapter.  It owns no scientific state and
does not import the optional MCP SDK or :mod:`campaign_kernel` at module import
time.  This lets schema tests and kernel fakes run in the base installation,
while ``simjecture-mcp`` remains a normal stdio MCP server when the ``mcp``
extra is installed.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import sys
from pathlib import Path

from .mcp_bridge import (
    CampaignMCPBridge,
    MCPBridge,
    MCPServerBridge,
)
from .mcp_sdk import _mcp_error_payload as _mcp_error_payload
from .mcp_sdk import _model as _model
from .mcp_sdk import _sdk_result as _sdk_result
from .mcp_sdk import _sdk_text as _sdk_text
from .mcp_sdk import _sdk_tool as _sdk_tool
from .mcp_sdk import create_mcp_server, create_server, run_stdio
from .mcp_types import MAX_DEFAULT_OUTPUT_CHARS as MAX_DEFAULT_OUTPUT_CHARS
from .mcp_types import MAX_HYPOTHESIS_CHARS as MAX_HYPOTHESIS_CHARS
from .mcp_types import MAX_OUTPUT_CHARS as MAX_OUTPUT_CHARS
from .mcp_types import (
    BridgeConfig,
    CampaignKernelProtocol,
    MCPBridgeError,
    MCPInputError,
)


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="simjecture-mcp",
        description="Expose one Simjecture CampaignKernel over MCP stdio.",
    )
    parser.add_argument("--workspace", type=Path, default=None)
    parser.add_argument("--campaign", default=None)
    parser.add_argument("--hypothesis-file", type=Path, default=None)
    parser.add_argument("--max-output-chars", type=int, default=None)
    return parser.parse_args()


def main() -> None:
    """CLI entry point installed as ``simjecture-mcp``."""

    args = _arguments()
    config = BridgeConfig.from_environment()
    if (
        args.workspace is not None
        or args.campaign is not None
        or args.hypothesis_file is not None
        or args.max_output_chars is not None
    ):
        config = dataclasses.replace(
            config,
            workspace=args.workspace or config.workspace,
            campaign=args.campaign if args.campaign is not None else config.campaign,
            hypothesis_file=(
                args.hypothesis_file if args.hypothesis_file is not None else config.hypothesis_file
            ),
            max_output_chars=args.max_output_chars
            if args.max_output_chars is not None
            else config.max_output_chars,
        )
    bridge = CampaignMCPBridge(config=config)
    try:
        asyncio.run(run_stdio(bridge))
    except MCPBridgeError as error:
        print(f"simjecture-mcp: {error}", file=sys.stderr)
        raise SystemExit(2) from error


__all__ = [
    "BridgeConfig",
    "CampaignKernelProtocol",
    "CampaignMCPBridge",
    "MCPBridge",
    "MCPBridgeError",
    "MCPInputError",
    "MCPServerBridge",
    "create_mcp_server",
    "create_server",
    "main",
    "run_stdio",
]


if __name__ == "__main__":  # pragma: no cover - exercised by stdio clients
    main()
