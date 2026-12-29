"""Budget and resume the expert review protocol without sending module inputs to a provider."""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import dataclass
from typing import Callable, Optional

from palamedes_observe import fingerprint

from .expert_prompt import (
    SelectionContext, applied_guidance, expert_prompt, refine_prompt, review_shortlist_required, verify_refinement,
)


_CHECKPOINT = "palamedes-review-checkpoint/1"
_PACKET = "palamedes-module-prompt/1"


@dataclass(frozen=True)
class ReviewBudget:
    """Total calls including the host's reserved calls and any completed review stages."""

    minimum: int
    with_repair: int


def _review_stages(guidance, depth, term_limit, diagnostic=False):
    narrow = review_shortlist_required(guidance, depth, term_limit, diagnostic=diagnostic)
    if not guidance or not depth:
        return [], []
    preparation = [f"D{i}" for i in range(1, depth + 1)]
    if narrow:
        preparation.insert(2, "D2b")
    return preparation + ["D5", "D6"], ["D7", "D6b"]


def review_call_budget(guidance: dict, *, depth: int, reserved_calls: int = 0,
                       term_limit: Optional[int] = None, diagnostic: bool = False) -> ReviewBudget:
    stages, repair = _review_stages(guidance, depth, term_limit, diagnostic)
    if type(reserved_calls) is not int or reserved_calls < 0:
        raise ValueError("Expected a nonnegative number of reserved calls")
    minimum = len(stages) + reserved_calls
    return ReviewBudget(minimum, minimum + len(repair))


def _snapshot(value):
    """Require stage responses and saved state to survive a strict JSON round trip."""
    try:
        data = json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))
    except (TypeError, ValueError) as exc:
        raise ValueError("Expected JSON review data") from exc
    if data != value:
        raise ValueError("Review data changes on serialization")
    return data


def _restore(resume, binding_id, limit):
    if resume is None:
        return []
    saved = _snapshot(resume)
    if not isinstance(saved, dict) or set(saved) != {"contract", "binding_id", "steps", "checkpoint_id"}:
        raise ValueError("Invalid review checkpoint")
    digest = saved.pop("checkpoint_id")
    steps = saved["steps"]
    if (digest != fingerprint(saved) or saved["contract"] != _CHECKPOINT or saved["binding_id"] != binding_id
            or not isinstance(steps, list) or not 1 <= len(steps) <= limit):
        raise ValueError("Review checkpoint does not match this request, module or budget")
    return steps


def run_prompt_review(
    request: str, guidance: dict, invoke: Callable[[str, dict], dict], *,
    depth: int, max_calls: Optional[int] = None, reserved_calls: int = 0, term_limit: Optional[int] = None,
    diagnostic: bool = False,
    checkpoint: Optional[Callable[[dict], None]] = None, resume: Optional[dict] = None,
    scope: Optional[dict] = None,
) -> dict:
    """Reuse a valid prefix. The host owns the provider and private checkpoint storage.

    The cap counts completed stages across runs. A provider failure before a response
    has no stage to save. Hosts must separately account for any such billed attempts.
    """
    budget = review_call_budget(guidance, depth=depth, reserved_calls=reserved_calls,
                                term_limit=term_limit, diagnostic=diagnostic)
    if max_calls is not None and (type(max_calls) is not int or max_calls < budget.minimum):
        raise ValueError(f"Model call budget requires at least {budget.minimum} calls for this request")
    if checkpoint is not None and not callable(checkpoint):
        raise TypeError("Expected a checkpoint recorder")
    parameters = {"request": request, "guidance": guidance, "depth": depth, "scope": scope}
    if term_limit is not None:
        parameters["term_limit"] = term_limit
    if diagnostic:
        parameters["diagnostic"] = True
    binding = fingerprint(parameters)
    steps = _restore(resume, binding, budget.with_repair - reserved_calls)
    completed = len(steps)
    index = 0

    def stage_call(stage, inputs):
        nonlocal index
        if stage == "D7" and max_calls is not None and max_calls < budget.with_repair:
            raise ValueError("Model call budget cannot cover repair, recheck and reserved calls")
        inputs_id = fingerprint(inputs)
        if index < len(steps):
            step = steps[index]
            if (not isinstance(step, dict) or set(step) != {"stage", "inputs_id", "output"}
                    or step["stage"] != stage or step["inputs_id"] != inputs_id):
                raise ValueError("Invalid review checkpoint stage or inputs")
            output = step["output"]
        else:
            output = _snapshot(invoke(stage, inputs))
            if not isinstance(output, dict):
                raise ValueError(f"Invalid {stage} output")
            steps.append({"stage": stage, "inputs_id": inputs_id, "output": output})
        index += 1
        return output

    def save_validated(stage):
        # A valid negative verdict is complete. Malformed provider replies are retried.
        if checkpoint is not None and index > completed:
            state = {"contract": _CHECKPOINT, "binding_id": binding, "steps": deepcopy(steps)}
            checkpoint(dict(state, checkpoint_id=fingerprint(state)))

    result = refine_prompt(request, guidance, stage_call, depth=depth, term_limit=term_limit, diagnostic=diagnostic,
                           on_validated=save_validated)
    if len(steps) != index:
        raise ValueError("Unexpected steps after the final review")
    return result


def _module_scope(module):
    return {"domain": module.domain, "version": module.version}


def _advice(module, request, selection):
    if not isinstance(request, str):
        raise ValueError("Expected a text request")
    return expert_prompt(request, module.domain, module.techniques,
                         supporting_domains=module.supporting_domains, selection=selection)


def preview_module_prompt(
    module, request: str, *, depth: Optional[int] = None, reserved_calls: int = 0,
    max_calls: Optional[int] = None, selection: SelectionContext = SelectionContext(),
    term_limit: Optional[int] = None, diagnostic: bool = False,
) -> dict:
    """Describe a fresh run from a Module or PromptProfile without invoking any host callbacks."""
    if not isinstance(request, str):
        raise ValueError("Expected a text request")
    if max_calls is not None and (type(max_calls) is not int or max_calls < 0):
        raise ValueError("Expected a nonnegative call limit")
    guidance = {} if depth == 0 else _advice(module, request, selection)
    review_depth = 0 if depth is None else depth
    budget = review_call_budget(guidance, depth=review_depth, reserved_calls=reserved_calls,
                                term_limit=term_limit, diagnostic=diagnostic)
    stages, repair = _review_stages(guidance, review_depth, term_limit, diagnostic)
    return {
        "contract": "palamedes-prompt-preview/1", "domain": module.domain, "depth": depth,
        **({"diagnostic": True} if diagnostic else {}),
        **({"term_limit": term_limit} if term_limit is not None else {}),
        "request_id": fingerprint(request), "guidance_id": fingerprint(guidance), "guidance": guidance,
        "review_stages": stages, "repair_stages": repair,
        "calls": {
            "reserved": reserved_calls, "minimum": budget.minimum, "with_repair": budget.with_repair,
            "max_calls": max_calls, "can_start": max_calls is None or max_calls >= budget.minimum,
            "can_cover_repair": (max_calls is None or max_calls >= budget.with_repair) if repair else None,
        },
        "execution_authority_issued": False,
    }


def prepare_module_prompt(
    module, request: str, invoke: Callable[[str, dict], dict], *, depth: int,
    max_calls: Optional[int] = None, selection: SelectionContext = SelectionContext(),
    checkpoint: Optional[Callable[[dict], None]] = None, resume: Optional[dict] = None,
    term_limit: Optional[int] = None, diagnostic: bool = False,
) -> Optional[dict]:
    """Review a host-approved request separately from capture, conversion or other execution."""
    guidance = _advice(module, request, selection) if depth else {}
    scope = _module_scope(module)
    result = run_prompt_review(request, guidance, invoke, depth=depth, max_calls=max_calls, term_limit=term_limit,
                               diagnostic=diagnostic, checkpoint=checkpoint, resume=resume, scope=scope)
    if not result["stages"]:
        return None
    return {"contract": _PACKET, **scope, "guidance": guidance, **result}


def verify_module_prompt(
    module, request: str, packet: dict, *, selection: SelectionContext = SelectionContext(), outcome=None,
) -> dict:
    """Reconstruct the advice and stage inputs locally. Return only what execution needs."""
    packet = _snapshot(packet)
    scope = _module_scope(module)
    guidance = _advice(module, request, selection)
    if (not guidance or not isinstance(packet, dict)
            or set(packet) != {"contract", "domain", "version", "guidance", "prompt", "stages", "review"}
            or packet["contract"] != _PACKET or any(packet[k] != v for k, v in scope.items())
            or packet["guidance"] != guidance):
        raise ValueError("Reviewed prompt does not match this module and request")
    verify_refinement(guidance, packet["stages"], packet["review"], packet["prompt"], request=request)
    if outcome is not None:
        outcome.checked_output(module.domain)
        receipt = outcome.receipt
        if (receipt.get("version") != module.version or receipt.get("request_id") != fingerprint(request)
                or receipt.get("guidance_id") != fingerprint(guidance)
                or receipt.get("module_prompt_id") != fingerprint(packet)
                or receipt.get("terms") != [item["term"] for item in guidance["techniques"]]):
            raise ValueError("Module receipt does not match the reviewed prompt")
    return applied_guidance(guidance, packet["review"], packet["prompt"])
