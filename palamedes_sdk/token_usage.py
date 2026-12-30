"""Provider-independent token counts shared by chat, Planning and host reviews."""

from collections.abc import Mapping
from typing import Dict, Iterable, Optional


def normalize_token_usage(usage: object) -> Dict[str, int]:
    """Keep known nonnegative integer counts. Derive a total only from both sides."""
    if not isinstance(usage, Mapping):
        return {}
    aliases = {
        "input_tokens": ("input_tokens", "prompt_tokens"),
        "output_tokens": ("output_tokens", "completion_tokens"),
        "cached_input_tokens": ("cached_input_tokens",),
        "total_tokens": ("total_tokens",),
    }
    normalized: Dict[str, int] = {}
    for target, candidates in aliases.items():
        for candidate in candidates:
            value = usage.get(candidate)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                normalized[target] = int(value)
                break
    if "total_tokens" not in normalized and {
        "input_tokens",
        "output_tokens",
    } <= normalized.keys():
        normalized["total_tokens"] = (
            normalized["input_tokens"] + normalized["output_tokens"]
        )
    return normalized


def summarize_token_usage(reports: Iterable[object]) -> Dict[str, Optional[int]]:
    """Count each call once. Keep a lower bound separate from a complete total.

    Input and output have to belong to the same call to imply its total.
    Cached input is part of input and is never charged a second time.
    """
    known = None
    incomplete = 0
    for report in reports:
        usage = normalize_token_usage(report)
        amount = usage.get("total_tokens")
        if amount is None:
            incomplete += 1
            # If both sides were present, normalization already derived a total.
            amount = usage.get("input_tokens", usage.get("output_tokens"))
        if amount is not None:
            known = (known or 0) + amount
    if not incomplete and known is None:
        known = 0
    return {
        "known_tokens": known,
        "total_tokens": None if incomplete else known,
        "incomplete_token_calls": incomplete,
    }
