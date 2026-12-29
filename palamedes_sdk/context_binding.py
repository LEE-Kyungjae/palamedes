"""Bind shared context to the ordered direct sources verified by one producer."""

from __future__ import annotations

from typing import Union

from palamedes_observe import fingerprint

from .modules import Observation, ObservationSet, Outcome, _direct_parent_receipts
from .planning_checks import MAX_PLANNING_CONTEXT_CHARS


def _binding(domain, context, direct):
    if not isinstance(domain, str) or not domain.strip() or domain != domain.strip():
        raise ValueError("Expected a producer domain for context binding")
    if not isinstance(context, str) or not context.strip() or len(context) > MAX_PLANNING_CONTEXT_CHARS:
        raise ValueError("Context binding requires complete, nonempty Planning context")
    ids = [fingerprint(item) for item in direct if item["domain"] == domain]
    if not ids:
        raise ValueError("Context binding needs direct observations from the named domain")
    digest = fingerprint({
        "contract": "palamedes-context-binding/1", "domain": domain,
        "context_id": fingerprint(context), "parent_ids": ids,
    })
    return f"{domain}:{digest}"


def _source_receipts(evidence):
    if isinstance(evidence, ObservationSet):
        evidence.checked_observations()
        return tuple(item.receipt for item in evidence.observations)
    if isinstance(evidence, (Observation, Outcome)):
        evidence.checked_observation()
        return (evidence.receipt,)
    raise ValueError("Context binding requires source observations")


def context_binding(domain: str, context: str, evidence: Union[Observation, ObservationSet, Outcome]) -> str:
    """Issue on the trusted producer after verifying how the text was derived.

    This compares inputs. It cannot authenticate the party providing the expected value.
    Other domains may contribute their own observations under the consumer's source policy.
    """
    return _binding(domain, context, _source_receipts(evidence))


def _require(expected, context, direct):
    if not isinstance(expected, str) or ":" not in expected:
        raise ValueError("Expected a domain and fingerprint for context binding")
    if _binding(expected.rsplit(":", 1)[0], context, direct) != expected:
        raise ValueError("Context binding differs from the producer's context or direct observations")


def require_context_binding(expected: str, context: str, evidence: Union[Observation, ObservationSet, Outcome]) -> None:
    """Check the exact context and ordered producer receipts before consuming the observations."""
    _require(expected, context, _source_receipts(evidence))


def _require_recorded_binding(expected, context, chain):
    # Only after verify_parent_observations has checked the entire chain and its projections.
    _require(expected, context, _direct_parent_receipts(chain))
