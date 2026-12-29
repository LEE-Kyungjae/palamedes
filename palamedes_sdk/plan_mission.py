"""Read-only handoff from a core plan snapshot to the planning module."""

from __future__ import annotations

from .modules import _check_data


_TEXT = ("goal", "success_metric", "selected_option", "deadline", "planning_horizon", "review_cadence")
_LISTS = ("constraints", "definition_of_done", "phase_plan")


def planning_mission_from_plan(plan: dict) -> dict:
    """Project a current plan without promoting its notes to evidence or granting authority."""
    from palamedes import CONTRACT_VERSION, plan_fingerprint, validate_plan_shape

    if not isinstance(plan, dict) or not validate_plan_shape(plan)["valid"]:
        raise ValueError("Expected a complete Palamedes plan snapshot")
    if plan["schema_version"] != CONTRACT_VERSION or plan["version"] != CONTRACT_VERSION:
        raise ValueError(f"Expected Palamedes plan version {CONTRACT_VERSION}")
    if not plan["goal"].strip():
        raise ValueError("The plan needs a non-empty goal")
    _check_data(plan)
    mission = {key: plan[key] for key in _TEXT if plan[key].strip()}
    for key in (*_LISTS, "non_goals"):
        value = plan.get(key, [])
        if key == "non_goals" and isinstance(value, str) and value.strip():
            mission[key] = value
            continue
        if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
            raise ValueError(f"Expected non-empty strings in plan field {key}")
        if value:
            mission[key] = list(value)
    # Only the inner object goes into model requests. Bind the whole revision locally
    # so a changed plan cannot silently reuse a preview or review checkpoint.
    return {
        "contract": "palamedes-plan-mission/1",
        "plan_fingerprint": plan_fingerprint(plan),
        "mission": mission,
    }
