"""Published API token pricing tables and historical pilot observations."""

from __future__ import annotations

from typing import Any

PRICING_DATE = "2026-10-01"
PRICES: dict[str, dict[str, Any]] = {
    "gpt-5.5": {
        "input": 5.0,
        "cached": 0.50,
        "output": 30.0,
        "max_input": 272000,
        "writes_must_be_zero": True,
        "source": "https://developers.openai.com/api/docs/models/gpt-5.5",
    },
    "gemini-3.7-flash": {
        "input": 0.75,
        "cached": 0.075,
        "output": 3.75,
        "source": "https://ai.google.dev/gemini-api/docs/pricing",
    },
    "gemini-3.6-flash": {
        "input": 0.75,
        "cached": 0.075,
        "output": 3.75,
        "source": "https://ai.google.dev/gemini-api/docs/pricing",
    },
    "gemini-3.1-pro-preview": {
        "input": 2.0,
        "cached": 0.20,
        "output": 12.0,
        "max_input": 200000,
        "source": "https://ai.google.dev/gemini-api/docs/pricing",
    },
    "claude-opus-4-6": {
        "input": 5.0,
        "cached": 0.50,
        "write": 6.25,
        "output": 25.0,
        "writes_must_be_zero": True,
        "source": "https://platform.claude.com/docs/en/about-claude/pricing",
    },
    "claude-sonnet-4-6": {
        "input": 3.0,
        "cached": 0.30,
        "write": 3.75,
        "output": 15.0,
        "writes_must_be_zero": True,
        "source": "https://platform.claude.com/docs/en/about-claude/pricing",
    },
    "grok-4.7-build-fast": {
        "input": 4.0,
        "cached": 1.0,
        "output": 12.0,
        "max_input": 200000,
        "basis": "Grok Build token rate (non-public API)",
        "source": "https://docs.x.ai/developers/pricing#grok-47-fast-pricing-cursor-and-grok-build-only",
    },
    "mimo-v2.6-pro": {
        "input": 0.435,
        "cached": 0.0036,
        "output": 0.87,
        "source": "https://mimo.mi.com/docs/en-US/quick-start/usage-guide/text-generation/batch-api",
    },
    "mimo-v2.6-flash": {
        "input": 0.14,
        "cached": 0.0028,
        "output": 0.28,
        "source": "https://mimo.mi.com/docs/en-US/quick-start/usage-guide/text-generation/batch-api",
    },
    "grok-4.6": {
        "input": 2.0,
        "cached": 0.50,
        "output": 6.0,
        "max_input": 200000,
        "source": "https://docs.x.ai/developers/models/grok-4.6",
    },
    "gpt-6-sol": {
        "input": 2.0,
        "cached": 0.20,
        "write": 2.50,
        "output": 10.0,
        "max_input": 272000,
        "source": "https://developers.openai.com/api/docs/models/gpt-6-sol",
    },
    "gpt-6-luna": {
        "input": 0.10,
        "cached": 0.01,
        "write": 0.125,
        "output": 0.50,
        "max_input": 272000,
        "source": "https://developers.openai.com/api/docs/models/gpt-6-luna",
    },
    "gpt-5.6-sol": {
        "input": 4.0,
        "cached": 0.40,
        "write": 5.0,
        "output": 20.0,
        "max_input": 272000,
        "source": "https://developers.openai.com/api/docs/models/gpt-5.6-sol",
    },
    "gpt-5.6-terra": {
        "input": 2.0,
        "cached": 0.20,
        "write": 2.50,
        "output": 12.0,
        "max_input": 272000,
        "source": "https://developers.openai.com/api/docs/models/gpt-5.6-terra",
    },
    "gpt-5.6-luna": {
        "input": 0.20,
        "cached": 0.02,
        "write": 0.25,
        "output": 1.20,
        "max_input": 272000,
        "source": "https://developers.openai.com/api/docs/models/gpt-5.6-luna",
    },
    "glm-5.3": {
        "input": 1.40,
        "cached": 0.26,
        "output": 4.40,
        "source": "https://docs.z.ai/guides/overview/pricing",
    },
    "grok-4.5": {
        "input": 2.0,
        "cached": 0.30,
        "output": 6.0,
        "max_input": 200000,
        "source": "https://docs.x.ai/developers/models/grok-4.5",
    },
    "gpt-6.1-sol": {
        "input": 2.0,
        "cached": 0.10,
        "write": 2.50,
        "output": 10.0,
        "max_input": 272000,
        "source": "https://developers.openai.com/api/docs/models/gpt-6.1-sol",
    },
    "gpt-6-astra": {
        "input": 10.0,
        "cached": 1.0,
        "write": 12.50,
        "output": 50.0,
        "max_input": 272000,
        "source": "https://developers.openai.com/api/docs/models/gpt-6-astra",
    },
    "grok-4.7": {
        "input": 2.0,
        "cached": 0.50,
        "output": 6.0,
        "max_input": 200000,
        "source": "https://docs.x.ai/developers/models/grok-4.7",
    },
    "gemini-3.8-flash": {
        "input": 0.75,
        "cached": 0.075,
        "output": 3.75,
        "source": "https://ai.google.dev/gemini-api/docs/pricing",
    },
    "deepseek-flash": {
        "input": 0.30,
        "cached": 0.006,
        "output": 1.20,
        "source": "https://api-docs.deepseek.com/quick_start/pricing/",
    },
    "deepseek-v4-pro": {
        "input": 1.32,
        "cached": 0.044,
        "output": 3.96,
        "source": "https://api-docs.deepseek.com/quick_start/pricing/",
    },
}

HISTORICAL_PILOT: dict[str, Any] = {
    "date": "2026-09-30",
    "source": (
        "https://github.com/tomzhu0225/simjecture/blob/main/docs/testing/mimo-flash-comparison.md"
    ),
    "note": (
        "Single-run live-simulation pilot under a different contract; "
        "kept separate from the repeated benchmark cohorts."
    ),
    "observations": [
        {
            "task": "Live FLASH / 900s",
            "model": "mimo-v2.6-flash",
            "delivered": False,
            "verified_seconds": None,
            "input_tokens": 878201,
            "output_tokens": 11175,
        },
        {
            "task": "Live FLASH / 900s",
            "model": "mimo-v2.6-pro",
            "delivered": True,
            "verified_seconds": 790.85,
            "input_tokens": 1710612,
            "output_tokens": 24417,
        },
        {
            "task": "Live FLASH / 900s",
            "model": "deepseek-flash",
            "delivered": True,
            "verified_seconds": 400.45,
            "input_tokens": 2692318,
            "output_tokens": 29422,
        },
        {
            "task": "CSV control / 180s",
            "model": "mimo-v2.6-flash",
            "delivered": True,
            "verified_seconds": 114.35,
            "input_tokens": 164603,
            "output_tokens": 2954,
        },
        {
            "task": "CSV control / 180s",
            "model": "mimo-v2.6-pro",
            "delivered": True,
            "verified_seconds": 151.13,
            "input_tokens": 340400,
            "output_tokens": 7126,
        },
        {
            "task": "CSV control / 180s",
            "model": "deepseek-flash",
            "delivered": True,
            "verified_seconds": 113.69,
            "input_tokens": 2561585,
            "output_tokens": 12436,
        },
    ],
}


def token_cost(trial: dict[str, Any]) -> float | None:
    """A dated standard/short-context API equivalent, never a subscription invoice."""
    aliases = {
        f"gemini-{version}-flash-{effort}": f"gemini-{version}-flash"
        for version in ("3.6", "3.7", "3.8")
        for effort in ("low", "medium", "high")
    } | {"claude-opus-4-6-thinking": "claude-opus-4-6"}
    model = trial.get("model")
    lookup = aliases.get(model, model) if isinstance(model, str) else None
    rate = PRICES.get(lookup) if lookup else None
    required = ("input_tokens", "output_tokens", "cached_input_tokens")
    if not rate or any(trial[k] is None for k in required) or trial["requests_without_usage"] != 0:
        return None
    if "max_input" in rate:
        maximum = trial["max_request_input_tokens"]
        if maximum is None or maximum > rate["max_input"]:
            return None
    writes = trial.get("cache_write_input_tokens")
    if rate.get("writes_must_be_zero") and writes != 0:
        return None
    if "write" in rate and writes is None:
        return None
    writes = writes or 0
    if any(
        isinstance(val, bool) or not isinstance(val, int) or val < 0
        for val in (
            trial["input_tokens"],
            trial["output_tokens"],
            trial["cached_input_tokens"],
            writes,
        )
    ):
        return None
    uncached = trial["input_tokens"] - trial["cached_input_tokens"] - writes
    if uncached < 0:
        return None
    return (
        uncached * rate["input"]
        + trial["cached_input_tokens"] * rate["cached"]
        + writes * rate.get("write", rate["input"])
        + trial["output_tokens"] * rate["output"]
    ) / 1_000_000
