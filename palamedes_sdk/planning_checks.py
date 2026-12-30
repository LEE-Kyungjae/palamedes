"""Bind a planning result to its inputs and keep host decisions separate from structural checks."""

from __future__ import annotations

from copy import deepcopy
import re

from palamedes_observe import fingerprint


MAX_PLANNING_CONTEXT_CHARS = 50_000
_CONTRACT = "palamedes-planning-inputs/1"
_OPTIONS = ("plan_scale", "planning_stage", "expert_depth", "max_calls")


def _input_spec(values):
    if "expert_full" in values:
        optional = tuple(k for k in ("expert_term_limit", "expert_diagnostic") if k in values)
        return "palamedes-planning-inputs/4", (*_OPTIONS, *optional, "expert_full")
    if "expert_diagnostic" in values:
        options = (*_OPTIONS, "expert_term_limit") if "expert_term_limit" in values else _OPTIONS
        return "palamedes-planning-inputs/3", (*options, "expert_diagnostic")
    if "expert_term_limit" in values:
        return "palamedes-planning-inputs/2", (*_OPTIONS, "expert_term_limit")
    return _CONTRACT, _OPTIONS


def _decision(result):
    """Validate the host's recorded verdict. No verdict is inferred from a valid structure."""
    if "reality_validation" not in result and "overall_valid" not in result:
        return {}
    report = result.get("reality_validation")
    if not isinstance(report, dict):
        raise ValueError("Missing host planning assessment")
    actionable = report.get("actionable")
    reasons = report.get("reason_codes")
    if (type(actionable) is not bool or report.get("structurally_valid", True) is not True
            or report.get("execution_authority_issued", False) is not False
            or report.get("decision") != ("accept" if actionable else "reject")
            or not isinstance(reasons, list) or not all(isinstance(code, str) and code.strip() for code in reasons)
            or bool(reasons) == actionable or result.get("overall_valid") is not actionable):
        raise ValueError("Inconsistent host planning assessment")
    return {"actionable": actionable, "decision": report["decision"],
            "reason_codes": list(reasons), "overall_valid": result["overall_valid"]}


def planning_status(result: dict) -> dict:
    """Report structural validity independently of any recorded host decision."""
    status = {"structurally_valid": result["final_validation"]["valid"], **_decision(result)}
    review = result.get("expert_review", {})
    if review.get("diagnostic") is True:
        status["diagnostic_reviewed"] = True
    if review.get("full") is True:
        status.update(full_reviewed=True, selected_stage=review["selected"])
    if "selected_terms" in review:
        status["reviewed_terms"] = list(review["selected_terms"])
    return status


def record_planning_checks(result: dict, inputs: dict, assess=None) -> dict:
    """Call an optional trusted local assessor on a copy, after structural validation."""
    if result["final_validation"]["valid"] is not True:
        raise ValueError("Assessments require a structurally valid planning brief")
    context = inputs["context"]
    if assess is not None:
        _decision(result)
        assessment = deepcopy(assess(deepcopy(result["planning_brief"]), context))
        if not isinstance(assessment, dict):
            raise ValueError("Expected a host planning assessment")
        if "reality_validation" in result and fingerprint(result["reality_validation"]) != fingerprint(assessment):
            raise ValueError("Conflicting host planning assessments")
        result = dict(result, reality_validation=assessment, overall_valid=assessment.get("actionable"))
    _decision(result)
    contract, options = _input_spec(inputs)
    return dict(result, planning_inputs={
        "contract": contract, **{key: inputs[key] for key in options},
        "input_id": fingerprint(inputs), "context_id": fingerprint(context),
        "assessment_id": fingerprint(result.get("reality_validation")),
    })


def check_planning_preview(result, receipt, expected, source_policy, context_binding):
    """Compare a host's trusted preview with the verified output and its direct sources."""
    if "planning_preview_id" in result:
        digest = result["planning_preview_id"]
        if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError("Invalid planning preview ID")
    if expected is None:
        return
    if "planning_preview_id" not in result:
        raise ValueError("This generation did not record an expected preview")
    if (not isinstance(expected, dict) or expected.get("contract") != "palamedes-prompt-preview/1"
            or expected.get("domain") != "planning" or expected.get("execution_authority_issued") is not False
            or fingerprint(expected) != result["planning_preview_id"]):
        raise ValueError("Planning generation differs from the expected preview")
    # Parent identities and the host's policy are distinct from the projected input data.
    parent = "parent_ids" if "parent_ids" in receipt else "parent_id"
    if (any(key not in expected or expected[key] != receipt[key]
            for key in ("input_id", "request_id", "guidance_id", parent))
            or fingerprint(expected.get("guidance")) != receipt["guidance_id"]
            or expected.get("source_policy_id") != (source_policy.policy_id if source_policy else None)
            or expected.get("context_binding") != context_binding):
        raise ValueError("Inputs, guidance or source policy differ from the expected preview")
    resume = expected.get("review_resume")
    if resume is not None:
        count = result.get("review_resume", {}).get("reused_calls")
        stages = [step["stage"] for step in result.get("expert_review", {}).get("calls", ())]
        if not isinstance(resume, dict) or not count or resume.get("reused_stages") != stages[:count]:
            raise ValueError("Reused stages differ from the expected preview")


def _check_options(saved, result):
    stage, scale = saved["planning_stage"], saved["plan_scale"]
    depth, limit = saved["expert_depth"], saved["max_calls"]
    for brief in (result["draft"], result["planning_brief"]):
        if stage != brief["planning_stage"] or (scale != "auto" and scale != brief["plan_scale"]):
            raise ValueError("Planning scale or stage differs from the input")
    if limit is not None and (type(limit) is not int or limit < result["call_count"]):
        raise ValueError("Planning call count exceeds the recorded limit")
    guidance, stages = result.get("expert_prompt"), result.get("expert_stages")
    if (depth is not None and (type(depth) is not int or depth not in (0, 2, 3, 4))
            or (depth == 0 and guidance) or bool(stages) != bool(depth and guidance)):
        raise ValueError("Invalid recorded planning depth")
    if stages and depth != (4 if "D4" in stages else 3 if "D3" in stages else 2):
        raise ValueError("Planning depth differs from the review")
    cap = saved.get("expert_term_limit")
    if "expert_term_limit" in saved and (not depth or type(cap) is not int or cap < 1):
        raise ValueError("Invalid recorded planning term limit")
    if stages and result.get("expert_review", {}).get("term_limit") != cap:
        raise ValueError("Planning term limit differs from the review")
    if "expert_diagnostic" in saved and (not depth or saved["expert_diagnostic"] is not True):
        raise ValueError("Invalid recorded planning diagnostic option")
    if stages and result.get("expert_review", {}).get("diagnostic") is not saved.get("expert_diagnostic"):
        raise ValueError("Planning diagnostic option differs from the review")
    if "expert_full" in saved and (not depth or saved["expert_full"] is not True):
        raise ValueError("Invalid recorded planning full review option")
    if stages and result.get("expert_review", {}).get("full") is not saved.get("expert_full"):
        raise ValueError("Planning full review option differs from the review")


def _check_inputs(result, receipt, mission, context):
    if context is not None and not isinstance(context, str):
        raise ValueError("Expected planning context text")
    if "planning_inputs" not in result:
        if "full" in result.get("expert_review", {}):
            raise ValueError("Missing planning inputs for full review")
        if "diagnostic" in result.get("expert_review", {}):
            raise ValueError("Missing planning inputs for diagnostic review")
        if "term_limit" in result.get("expert_review", {}):
            raise ValueError("Missing planning inputs for the reviewed term limit")
        if context is not None:
            raise ValueError("Legacy planning result has no context fingerprint")
        return False, None
    saved = result["planning_inputs"]
    if not isinstance(saved, dict):
        raise ValueError("Planning inputs or assessment differ from the saved record")
    contract, options = _input_spec(saved)
    if (saved.keys() != {*options, "contract", "input_id", "context_id", "assessment_id"}
            or saved["contract"] != contract or saved["input_id"] != receipt["input_id"]
            or saved["assessment_id"] != fingerprint(result.get("reality_validation"))
            or not all(isinstance(saved[k], str) and re.fullmatch("[0-9a-f]{64}", saved[k])
                       for k in ("input_id", "context_id"))):
        raise ValueError("Planning inputs or assessment differ from the saved record")
    _check_options(saved, result)
    if context is None:
        if saved["context_id"] != fingerprint(""):
            return False, None
        context = ""
    if fingerprint(context) != saved["context_id"]:
        raise ValueError("Planning context mismatch")
    if mission is None:
        return False, context
    inputs = dict(mission_record=mission, context=context, **{key: saved[key] for key in options})
    for key in ("source_observation", "source_observations"):
        if key in result:
            inputs["upstream"] = result[key]
    if fingerprint(inputs) != receipt["input_id"]:
        raise ValueError("Planning input fingerprint mismatch")
    return True, context


def verify_planning_checks(result, receipt, mission, context, assess) -> dict:
    """Run only after receipt, structural reports and source observations have been verified."""
    status = planning_status(result)
    checked, original = _check_inputs(result, receipt, mission, context)
    if assess is not None:
        if not callable(assess):
            raise TypeError("Expected a planning assessment callback")
        if "decision" not in status or not checked:
            raise ValueError("Reassessment requires a recorded decision and the original planning inputs")
        replay = assess(deepcopy(result["planning_brief"]), original)
        if fingerprint(replay) != fingerprint(result["reality_validation"]):
            raise ValueError("Host planning assessment mismatch")
    return {
        "inputs_checked": checked, "context_checked": original is not None,
        "assessment_rechecked": assess is not None, **status,
    }
