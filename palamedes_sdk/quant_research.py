"""Compare two dates in a host-supplied series of verified Quant observations."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from decimal import Decimal, localcontext
from typing import Callable, Iterable, Optional

from palamedes_observe import fingerprint

from .evidence_modules import _instant, _text
from .expert_domains import QUANT
from .modules import Module, Observation, ObservationSet, Outcome, run_module, verify_receipt_chain


@dataclass(frozen=True)
class MetricSample:
    """One investment MetricPoint.to_dict() paired with its original capture and evidence."""

    point: dict
    evidence: Outcome
    collection_receipt: dict
    recorded_at: Optional[str] = None


def metric_samples_from_ledger(
    ledger, resolve: Callable[[str], tuple[Outcome, dict]], *, metric: str, subject: str,
    baseline_at: str, current_at: str, cutoff: str,
) -> tuple[MetricSample, ...]:
    """Read matching revisions from one verified investment ledger snapshot.

    The host resolves each evidence ID to its Quant outcome and collection receipt.
    Ledger event payloads alone do not establish a Palamedes module handoff.
    """
    dates, limit = {_instant(baseline_at), _instant(current_at)}, _instant(cutoff)
    events = ledger.events()
    report = ledger.verify()
    if (report.get("valid") is not True or report.get("events") != len(events)
            or (events and report.get("fingerprint") != events[-1].event_hash)):
        raise ValueError("Ledger changed during verification or failed its integrity check")
    registered = {event.record_id: event for event in events if event.event_type == "evidence.registered"}
    samples = []
    for event in events:
        if event.event_type != "metric.observed" or _instant(event.recorded_at) > limit:
            continue
        point = event.payload
        if point.get("metric") != metric or point.get("subject") != subject:
            continue
        if (_instant(_text(point, "event_time")) not in dates
                or _instant(_text(point, "known_at")) > limit
                or _instant(_text(point, "collected_at")) > limit):
            continue
        evidence_id = _text(point, "evidence_id")
        registration = registered.get(evidence_id)
        if registration is None or _text(point, "point_id") != event.record_id:
            raise ValueError("Unlinked metric event")
        recorded_at = max(event.recorded_at, registration.recorded_at, key=_instant)
        if _instant(recorded_at) > limit:
            continue
        outcome, source = resolve(evidence_id)
        if fingerprint(registration.payload) != fingerprint(outcome.checked_output("quant")):
            raise ValueError("Registered evidence differs from the Quant outcome")
        samples.append(MetricSample(dict(point), outcome, source, recorded_at))
    return tuple(samples)


def _checked_sample(sample, metric, subject):
    point, source = sample["point"], sample["collection_receipt"]
    if not isinstance(point, dict) or not isinstance(sample["evidence"], dict):
        raise ValueError("Expected a metric point and its Quant outcome")
    saved = sample["evidence"]
    outcome = Outcome(saved.get("receipt"), saved.get("output"), saved.get("receipt_id"))
    verify_receipt_chain([source, outcome.receipt], outcome.receipt_id)
    evidence = outcome.checked_output("quant")
    if ("observation_id" not in outcome.receipt
            or _text(evidence, "license_policy").split(":", 1)[0].strip().casefold() == "entitlement"):
        raise PermissionError("Local-only evidence cannot be included in a shareable comparison")
    observation = outcome.checked_observation("quant")
    evidence_id = _text(evidence, "evidence_id")
    capture_id = _text(evidence, "raw_capture_id")
    metadata = evidence.get("metadata")
    if (not isinstance(metadata, dict) or source["domain"] != "collection"
            or source["evidence_ids"] != [capture_id, metadata.get("checksum")]
            or outcome.receipt["evidence_ids"] != [evidence_id, capture_id]
            or observation != {"evidence_id": evidence_id, "statement": evidence.get("claim")}
            or evidence.get("quality") != "curated"):
        raise ValueError("Metric evidence does not match the source capture")

    if point.get("metric") != metric or point.get("subject") != subject:
        raise ValueError("Metric or subject does not match the requested series")
    for field in ("subject", "unit", "revision", "evidence_id"):
        if _text(point, field) != _text(evidence, field):
            raise ValueError(f"Metric point differs from evidence in {field}")
    if (type(point.get("value")) not in (float, int) or type(evidence.get("value")) not in (float, int)
            or point["value"] != evidence["value"]):
        raise ValueError("Metric point requires the measured numeric value")
    times = ("event_time", "known_at", "collected_at")
    event, known, collected = (_instant(_text(point, key)) for key in times)
    if (not event <= known <= collected
            or any(_instant(_text(evidence, key)) != _instant(point[key]) for key in times)):
        raise ValueError("Metric times do not match the evidence")
    return event, known, collected, evidence


def _window(inputs):
    return tuple(_instant(_text(inputs, key)) for key in ("baseline_at", "current_at", "cutoff"))


def _candidates(samples, inputs):
    """Keep unrelated dates and later arrivals out of the historical receipt."""
    try:
        baseline, current, cutoff = _window(inputs)
    except ValueError:
        # The module will record the invalid query without consuming the series.
        return
    for sample in samples:
        if not isinstance(sample, MetricSample) or not isinstance(sample.evidence, Outcome):
            raise ValueError("Expected MetricSample objects with Quant outcomes")
        point, evidence = sample.point, sample.evidence.output
        if isinstance(point, dict) and isinstance(evidence, dict):
            try:
                # Never use a mismatched point timestamp to hide conflicting evidence.
                event = _instant(_text(point, "event_time"))
                collected = _instant(_text(point, "collected_at"))
                same = (event == _instant(_text(evidence, "event_time"))
                        and collected == _instant(_text(evidence, "collected_at")))
                if same and (event not in (baseline, current) or collected > cutoff):
                    continue
                if isinstance(sample.recorded_at, str) and _instant(sample.recorded_at) > cutoff:
                    continue
            except ValueError:
                # Keep malformed candidates for the module's normal rejection path.
                pass
        yield asdict(sample)


def _select(inputs):
    return tuple(sample["evidence"]["output"] for sample in _selected_samples(inputs))


def _selected_samples(inputs):
    baseline, current, cutoff = _window(inputs)
    if not baseline < current <= cutoff:
        raise ValueError("Expected baseline_at < current_at <= cutoff")
    metric, subject = _text(inputs, "metric"), _text(inputs, "subject")
    candidates = {baseline: {}, current: {}}
    point_ids = set()
    for sample in inputs["samples"]:
        if sample["recorded_at"] is not None and _instant(_text(sample, "recorded_at")) > cutoff:
            continue
        event, known, collected, _ = _checked_sample(sample, metric, subject)
        if event not in candidates or collected > cutoff:
            continue
        point_id = _text(sample["point"], "point_id")
        if point_id in point_ids:
            raise ValueError("Conflicting records for the same metric point")
        point_ids.add(point_id)
        # A revised value can be public before this host actually obtains it.
        revisions = candidates[event]
        rank = known, collected
        if rank in revisions and revisions[rank]["evidence"]["receipt_id"] != sample["evidence"]["receipt_id"]:
            raise ValueError("Ambiguous simultaneous metric revisions")
        revisions[rank] = sample
    if any(not rows for rows in candidates.values()):
        raise ValueError("No verified observation available at one or both requested dates")
    selected = tuple(rows[max(rows)] for rows in candidates.values())
    first, last = (sample["evidence"]["output"] for sample in selected)
    if any(first.get(key) != last.get(key) for key in ("source_id", "unit", "currency")):
        raise ValueError("Comparison requires the same source, unit and currency")
    if first["evidence_id"] == last["evidence_id"]:
        raise ValueError("Two distinct observations are required")
    return selected


def _measurement(evidence):
    return {key: evidence[key] for key in (
        "source_id", "raw_capture_id", "evidence_id", "event_time", "known_at", "collected_at",
        "revision", "value",
    )}


def _difference(first, last):
    a, b = (Decimal(str(item["value"])) for item in (first, last))
    with localcontext() as context:
        # Retain the smallest fractional place even when the magnitudes differ.
        context.prec = max(a.adjusted(), b.adjusted()) - min(a.as_tuple().exponent, b.as_tuple().exponent) + 2
        delta = b - a
        return format(delta.normalize(), "f") if delta else "0"


def _compare(inputs, guidance):
    first, last = _select(inputs)
    delta = _difference(first, last)
    return {
        "metric": inputs["metric"], "subject": inputs["subject"], "cutoff": inputs["cutoff"],
        "unit": first["unit"], "currency": first.get("currency", ""),
        "baseline": _measurement(first), "current": _measurement(last), "difference": delta,
        "direction": "unchanged" if delta == "0" else "decrease" if delta.startswith("-") else "increase",
        "limitations": ["Only the supplied revisions were considered.",
                        "Two observations do not establish a trend or its cause."],
        "execution_authority_issued": False,
    }


def _verify(inputs, output):
    first, last = _select(inputs)
    direction = "unchanged"
    if last["value"] != first["value"]:
        direction = "increase" if last["value"] > first["value"] else "decrease"
    if (any(output[key] != inputs[key] for key in ("metric", "subject", "cutoff"))
            or any(output[key] != first[key] for key in ("unit", "currency"))
            or output["direction"] != direction
            or output["baseline"] != _measurement(first) or output["current"] != _measurement(last)
            or output["difference"] != _difference(first, last)):
        raise ValueError("Comparison differs from the selected observations")
    return first["evidence_id"], last["evidence_id"]


def compare_quant_observations(
    samples: Iterable[MetricSample], *, metric: str, subject: str, baseline_at: str,
    current_at: str, cutoff: str, record: Callable[[dict], None],
) -> Outcome:
    """Use complete revision histories. A prefiltered latest-only series may omit the baseline."""
    inputs = _comparison_inputs(samples, metric=metric, subject=subject, baseline_at=baseline_at,
                                current_at=current_at, cutoff=cutoff)
    return _run_comparison(inputs, record)


def _comparison_inputs(samples, *, metric, subject, baseline_at, current_at, cutoff):
    inputs = dict(metric=metric, subject=subject, baseline_at=baseline_at, current_at=current_at, cutoff=cutoff)
    rows = {fingerprint(sample): sample for sample in _candidates(samples, inputs)}
    inputs["samples"] = [rows[key] for key in sorted(rows)]
    return inputs


def _run_comparison(inputs, record):
    module = Module("quant", "comparison/1", QUANT, _compare, _verify)
    return run_module(module, "Point-in-Time Analysis", inputs, record=record)


def verify_quant_comparison(result: Outcome, samples: Iterable[MetricSample], **query) -> None:
    """Recompute a saved comparison from its source records without writing receipts."""
    _replay_inputs(result, samples, query)


def _replay_inputs(result, samples, query):
    result.checked_output("quant")
    inputs = _comparison_inputs(samples, **query)
    replay = _run_comparison(inputs, record=lambda _: None)
    if result.receipt_id != replay.receipt_id:
        raise ValueError("Quant comparison does not match this series and cutoff")
    return inputs


def comparison_observations(result: Outcome, samples: Iterable[MetricSample], **query) -> ObservationSet:
    """Replay the comparison and export only the selected baseline and current source claims."""
    inputs = _replay_inputs(result, samples, query)
    observations = []
    for sample in _selected_samples(inputs):
        outcome = Outcome(**sample["evidence"])
        packet = outcome.export_observation(parents=[sample["collection_receipt"]])
        observations.append(Observation.from_dict(packet))
    return ObservationSet(tuple(observations))


_INPUT_CONTRACT = "palamedes-quant-input/1"
_RECEIPT_FIELDS = {
    "contract", "domain", "version", "parent_id", "execution_authority_issued", "request_id",
    "input_id", "guidance_id", "terms", "status", "output_id", "evidence_ids",
    "module_prompt_id", "input_checks", "observation_fields", "observation_id",
}


def _check_portable_sample(sample):
    # The original receipts must cross the host boundary unchanged. Do not carry
    # arbitrary provider responses or host annotations in the exported chain.
    for receipt in (sample["collection_receipt"], sample["evidence"]["receipt"]):
        if not isinstance(receipt, dict) or set(receipt) - _RECEIPT_FIELDS:
            raise ValueError("Unexpected fields in a source receipt")
        for key in ("terms", "input_checks"):
            values = receipt.get(key, [])
            if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
                raise ValueError("Invalid source receipt labels")
        if "module_prompt_id" in receipt:
            _text(receipt, "module_prompt_id")
    if ({"observation_fields", "observation_id"}.intersection(sample["collection_receipt"])
            or sample["evidence"]["receipt"].get("observation_fields") != ["evidence_id", "claim"]):
        raise ValueError("Unexpected source observation fields")
    evidence = sample["evidence"]["output"]
    _text(evidence, "source_id")
    if not isinstance(evidence.get("currency"), str):
        raise ValueError("Expected a currency string on the measurement")


def quant_comparison_input(
    samples: Iterable[MetricSample], *, metric: str, subject: str, baseline_at: str,
    current_at: str, cutoff: str,
) -> dict:
    """Prepare a host-private file for a single comparison, including the eligible revisions.

    Use the same query to obtain ledger samples. This file can contain storage
    metadata. Only export observations after checking disclosure rights.
    """
    inputs = _comparison_inputs(samples, metric=metric, subject=subject, baseline_at=baseline_at,
                                current_at=current_at, cutoff=cutoff)
    _selected_samples(inputs)
    for sample in inputs["samples"]:
        _check_portable_sample(sample)
    return {"contract": _INPUT_CONTRACT, "inputs": inputs, "input_id": fingerprint(inputs)}


def read_quant_input(packet: dict) -> tuple[tuple[MetricSample, ...], dict]:
    """Reconstruct only a canonical, already scoped local input. Never follow a stored URI."""
    if (not isinstance(packet, dict) or set(packet) != {"contract", "inputs", "input_id"}
            or packet["contract"] != _INPUT_CONTRACT or not isinstance(packet["inputs"], dict)):
        raise ValueError("Expected a Palamedes Quant input")
    inputs = packet["inputs"]
    fields = ("metric", "subject", "baseline_at", "current_at", "cutoff")
    if (set(inputs) != {*fields, "samples"} or not isinstance(inputs["samples"], list)
            or packet["input_id"] != fingerprint(inputs)):
        raise ValueError("Invalid Quant input fields or fingerprint")
    query = {name: inputs[name] for name in fields}
    try:
        samples = tuple(MetricSample(s["point"], Outcome(**s["evidence"]), s["collection_receipt"],
                                     s["recorded_at"]) for s in inputs["samples"])
        # This also rejects appended out-of-scope history, duplicates and extra fields.
        canonical = quant_comparison_input(samples, **query)
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("Invalid Quant sample") from exc
    if canonical["input_id"] != packet["input_id"]:
        raise ValueError("Noncanonical Quant input for this series and cutoff")
    return samples, query
