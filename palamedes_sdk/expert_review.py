"""Budget and resume the expert review protocol without sending module inputs to a provider."""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import dataclass
from typing import Callable, Optional

from palamedes_observe import fingerprint

from .attempt_budget import _reserve_provider_attempt
from .expert_prompt import (
    SelectionContext, applied_guidance, expert_prompt, refine_prompt, review_shortlist_required, verify_refinement,
)
from .recording import Recorder, confirm_recorded, require_recorder
from .term_matching import DEFAULT_CANDIDATE_LIMIT


_CHECKPOINT = "palamedes-review-checkpoint/1"
_PACKET = "palamedes-module-prompt/1"


@dataclass(frozen=True, repr=False)
class ModuleReview:
    """Private host inputs for one reviewed request. Keep these off the capture wire."""

    request: str
    packet: dict
    expected_preview: dict
    selection: SelectionContext = SelectionContext()


@dataclass(frozen=True)
class ReviewBudget:
    """Total calls including the host's reserved calls and any completed review stages."""

    minimum: int
    with_repair: int


def _review_stages(guidance, depth, term_limit, diagnostic=False, full=False):
    narrow = review_shortlist_required(guidance, depth, term_limit, diagnostic=diagnostic, full=full)
    if not guidance or not depth:
        return [], []
    preparation = [f"D{i}" for i in range(1, depth + 1)]
    if narrow:
        preparation.insert(2, "D2b")
    first, second = preparation + ["D5", "D6"], ["D7", "D6b"]
    return (first + second, []) if full else (first, second)


def review_call_budget(guidance: dict, *, depth: int, reserved_calls: int = 0,
                       term_limit: Optional[int] = None, diagnostic: bool = False,
                       full: bool = False) -> ReviewBudget:
    stages, repair = _review_stages(guidance, depth, term_limit, diagnostic, full)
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
    diagnostic: bool = False, full: bool = False,
    checkpoint: Optional[Recorder] = None, resume: Optional[dict] = None,
    scope: Optional[dict] = None, reserve_attempt: Optional[Recorder] = None,
) -> dict:
    """Reuse a valid prefix. The host owns the provider and private checkpoint storage.

    max_calls counts completed stages across runs. The optional reservation
    happens before each fresh provider attempt, including ones with no response.
    """
    budget = review_call_budget(guidance, depth=depth, reserved_calls=reserved_calls,
                                term_limit=term_limit, diagnostic=diagnostic, full=full)
    if max_calls is not None and (type(max_calls) is not int or max_calls < budget.minimum):
        raise ValueError(f"Model call budget requires at least {budget.minimum} calls for this request")
    if checkpoint is not None:
        require_recorder(checkpoint, "checkpoint")
    if reserve_attempt is not None:
        require_recorder(reserve_attempt, "provider attempt")
    parameters = {"request": request, "guidance": guidance, "depth": depth, "scope": scope}
    if term_limit is not None:
        parameters["term_limit"] = term_limit
    if diagnostic:
        parameters["diagnostic"] = True
    if full:
        parameters["full"] = True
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
            if reserve_attempt is not None:
                required = budget.with_repair if stage in ("D7", "D6b") else budget.minimum
                _reserve_provider_attempt(reserve_attempt, guidance.get("domain", "review"), stage, required - index)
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
            response = checkpoint(dict(state, checkpoint_id=fingerprint(state)))
            confirm_recorded(response, "Checkpoint recorder")

    result = refine_prompt(request, guidance, stage_call, depth=depth, term_limit=term_limit,
                           diagnostic=diagnostic, full=full, on_validated=save_validated)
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


class _PendingStage(Exception):
    """The first review call that cannot be satisfied from the saved prefix."""


def _preview_resume(preview: dict, request: str, resume: dict, scope: dict) -> dict:
    """Replay exactly the checks used by execution. Stop before obtaining a new response."""
    if not preview["review_stages"]:
        raise ValueError("Review checkpoints require a positive review depth and matching guidance")

    def stop(stage, inputs):
        raise _PendingStage(stage)

    calls = preview["calls"]
    try:
        state = _snapshot(resume)
        run_prompt_review(
            request, preview["guidance"], stop, resume=state, scope=scope,
            depth=preview["depth"], reserved_calls=calls["reserved"],
            term_limit=preview.get("term_limit"), diagnostic=preview.get("diagnostic", False),
            full=preview.get("full", False),
        )
    except _PendingStage as pending:
        next_stage = pending.args[0]
    except ValueError:
        # A failed final verdict can contain private issues from the provider.
        raise ValueError("Review checkpoint is incompatible, invalid or failed its final review") from None
    else:
        next_stage = None

    reused = [step["stage"] for step in state["steps"]]
    normal, repair = preview["review_stages"], preview["repair_stages"]
    if next_stage is None:
        remaining, optional = [], []
    elif next_stage in repair:
        remaining, optional = repair[repair.index(next_stage):], []
    else:
        remaining, optional = normal[normal.index(next_stage):], repair
    minimum_new = len(remaining) + calls["reserved"]
    minimum = len(reused) + minimum_new
    maximum = minimum + len(optional)
    limit = calls["max_calls"]
    return dict(preview, review_resume={
        "checkpoint_id": state["checkpoint_id"], "reused_stages": reused,
        "pending_stages": remaining, "optional_stages": optional,
        "minimum_new_calls": minimum_new, "maximum_new_calls": minimum_new + len(optional),
    }, calls=dict(calls, minimum=minimum, with_repair=maximum,
                  can_start=limit is None or limit >= minimum,
                  can_cover_repair=(limit is None or limit >= maximum) if remaining and repair else None))


def preview_module_prompt(
    module, request: str, *, depth: Optional[int] = None, reserved_calls: int = 0,
    max_calls: Optional[int] = None, selection: SelectionContext = SelectionContext(),
    term_limit: Optional[int] = None, diagnostic: bool = False, full: bool = False,
    resume: Optional[dict] = None, module_version: Optional[str] = None,
) -> dict:
    """Optionally pin a fresh review to a host version. Checkpoints already bind it."""
    if not isinstance(request, str):
        raise ValueError("Expected a text request")
    if max_calls is not None and (type(max_calls) is not int or max_calls < 0):
        raise ValueError("Expected a nonnegative call limit")
    guidance = {} if depth == 0 else _advice(module, request, selection)
    review_depth = 0 if depth is None else depth
    budget = review_call_budget(guidance, depth=review_depth, reserved_calls=reserved_calls,
                                term_limit=term_limit, diagnostic=diagnostic, full=full)
    stages, repair = _review_stages(guidance, review_depth, term_limit, diagnostic, full)
    preview = {
        "contract": "palamedes-prompt-preview/1", "domain": module.domain, "depth": depth,
        **({"candidate_limit": selection.candidate_limit}
           if selection.candidate_limit != DEFAULT_CANDIDATE_LIMIT else {}),
        **({"diagnostic": True} if diagnostic else {}),
        **({"full": True} if full else {}),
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
    if resume is None and module_version is None:
        return preview
    version = getattr(module, "version", module_version)
    if (not isinstance(version, str) or not version.strip()
            or (resume is None and version != version.strip())
            or (module_version is not None and module_version != version)):
        raise ValueError("Expected a matching module version")
    if resume is None:
        return dict(preview, module_version=version)
    return _preview_resume(preview, request, resume, {"domain": module.domain, "version": version})


def _expected_module_version(module, expected):
    # The saved preview selects the check. Only the receiving module supplies its actual version.
    return module.version if isinstance(expected, dict) and "module_version" in expected else None


def _require_preview(expected: dict, actual: dict) -> str:
    """Compare the complete JSON, including optional checks, order and numeric types."""
    digest = fingerprint(actual)
    if not isinstance(expected, dict) or fingerprint(_snapshot(expected)) != digest:
        raise ValueError("Inputs or guidance differ from the expected preview")
    return digest


def prepare_module_prompt(
    module, request: str, invoke: Callable[[str, dict], dict], *, depth: int,
    max_calls: Optional[int] = None, selection: SelectionContext = SelectionContext(),
    checkpoint: Optional[Recorder] = None, resume: Optional[dict] = None,
    term_limit: Optional[int] = None, diagnostic: bool = False, full: bool = False,
    expected_preview: Optional[dict] = None, reserved_calls: int = 0,
    reserve_attempt: Optional[Recorder] = None,
) -> Optional[dict]:
    """Review a host-approved request separately from capture, conversion or other execution."""
    if expected_preview is None:
        guidance = _advice(module, request, selection) if depth else {}
    else:
        # Only a resume preview pins the choice of checkpoint.
        pinned = isinstance(expected_preview, dict) and "review_resume" in expected_preview
        actual = preview_module_prompt(
            module, request, depth=depth, reserved_calls=reserved_calls, max_calls=max_calls,
            selection=selection, term_limit=term_limit, diagnostic=diagnostic, full=full,
            resume=resume if pinned else None, module_version=_expected_module_version(module, expected_preview),
        )
        _require_preview(expected_preview, actual)
        guidance = actual["guidance"]
    scope = _module_scope(module)
    result = run_prompt_review(request, guidance, invoke, depth=depth, max_calls=max_calls, term_limit=term_limit,
                               diagnostic=diagnostic, full=full, checkpoint=checkpoint, resume=resume, scope=scope,
                               reserved_calls=reserved_calls, reserve_attempt=reserve_attempt)
    if not result["stages"]:
        return None
    return {"contract": _PACKET, **scope, "guidance": guidance, **result}


def _check_module_preview(module, request, packet, selection, expected):
    """Check the already replayed review against the receiving host's policy."""
    expected = _snapshot(expected)
    calls = expected.get("calls") if isinstance(expected, dict) else None
    if not isinstance(calls, dict):
        raise ValueError("Invalid expected preview")
    review = packet["review"]
    options = dict(depth=review["depth"], term_limit=review.get("term_limit"),
                   diagnostic=review.get("diagnostic", False), full=review.get("full", False),
                   reserved_calls=calls.get("reserved"), max_calls=calls.get("max_calls"))
    actual = preview_module_prompt(module, request, selection=selection,
                                   module_version=_expected_module_version(module, expected), **options)
    # A repair may have been optional at preview time but already used by this packet.
    limit = actual["calls"]["max_calls"]
    if limit is not None and len(review["calls"]) + actual["calls"]["reserved"] > limit:
        raise ValueError("Reviewed prompt exceeds the expected preview call budget")

    if "review_resume" in expected:
        # Reconstruct the prefix from the responses, including the versioned module
        # scope and stage inputs. A matching stage count alone says nothing about them.
        resume = expected["review_resume"]
        if not isinstance(resume, dict):
            raise ValueError("Invalid expected preview checkpoint")
        matched = None

        def capture(state):
            nonlocal matched
            if state["checkpoint_id"] == resume.get("checkpoint_id"):
                matched = state

        scope = _module_scope(module)
        run_prompt_review(request, packet["guidance"], lambda stage, _: packet["stages"][stage],
                          checkpoint=capture, scope=scope, **options)
        if matched is None:
            raise ValueError("Reviewed prompt lacks the expected preview checkpoint")
        actual = _preview_resume(actual, request, matched, scope)
    return _require_preview(expected, actual)


def _review_receipt_fields(module, request: str, packet: dict) -> dict:
    """Compare only after replaying this exact prompt and checking receipt integrity."""
    guidance = packet["guidance"]
    return {
        "domain": module.domain, "version": module.version, "request_id": fingerprint(request),
        "guidance_id": fingerprint(guidance), "module_prompt_id": fingerprint(packet),
        "terms": [item["term"] for item in guidance["techniques"]],
    }


def verify_module_prompt(
    module, request: str, packet: dict, *, selection: SelectionContext = SelectionContext(), outcome=None,
    expected_preview: Optional[dict] = None,
) -> dict:
    """Reconstruct the advice and stage inputs locally. Return only what execution needs."""
    packet = _snapshot(packet)
    scope = _module_scope(module)
    guidance = _advice(module, request, selection)
    if (not guidance or not isinstance(packet, dict)
            or set(packet) != {"contract", "domain", "version", "guidance", "prompt", "stages", "review"}
            or packet["contract"] != _PACKET or any(packet[k] != v for k, v in scope.items())
            or fingerprint(packet["guidance"]) != fingerprint(guidance)):
        raise ValueError("Reviewed prompt does not match this module and request")
    verify_refinement(guidance, packet["stages"], packet["review"], packet["prompt"], request=request)
    if expected_preview is not None:
        preview_id = _check_module_preview(module, request, packet, selection, expected_preview)
    if outcome is not None:
        outcome.checked_output(module.domain)
        receipt = outcome.receipt
        if expected_preview is not None and receipt.get("module_preview_id") != preview_id:
            raise ValueError("Module receipt does not match the expected preview")
        expected = _review_receipt_fields(module, request, packet)
        if any(receipt.get(key) != value for key, value in expected.items()):
            raise ValueError("Module receipt does not match the reviewed prompt")
    return applied_guidance(guidance, packet["review"], packet["prompt"])
