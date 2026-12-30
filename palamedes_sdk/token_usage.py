"""Provider-independent token counts shared by chat, Planning and host reviews."""

from collections.abc import Mapping
from typing import Dict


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
