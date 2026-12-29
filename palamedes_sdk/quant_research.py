"""Compare two dates in a host-supplied series of verified Quant observations."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, dataclass
from decimal import Context, Decimal, MAX_EMAX, MIN_EMIN
from typing import Callable, Iterable, Optional

from palamedes_observe import fingerprint

from .evidence_modules import _instant, _text, verify_capture_versions
from .expert_domains import QUANT
from .modules import Module, Observation, ObservationSet, Outcome, run_module, verify_receipt_chain
from .quant_ledger import verified_events
from .recording import Recorder, require_recorder


@dataclass(frozen=True)
class MetricSample:
    """One investment MetricPoint.to_dict() paired with its original capture and evidence."""

    point: dict
    evidence: Outcome
    collection_receipt: dict
    recorded_at: Optional[str] = None


def _capture_evidence(outcome, source):
    if not isinstance(outcome, Outcome):
        raise ValueError("Expected a verified Quant outcome")
    verify_receipt_chain([source, outcome.receipt], outcome.receipt_id)
    verify_capture_versions(source, outcome.receipt)
    return outcome.checked_output("quant")


_METRIC_RECEIPT_EVENT = "palamedes.metric.receipt"
_POINT_FIELDS = {
    "point_id", "metric", "subject", "value", "unit", "event_time", "known_at",
    "collected_at", "evidence_id", "revision",
}


def _metric_receipt(sample):
    point = sample["point"]
    if not isinstance(point, dict) or set(point) != _POINT_FIELDS:
        raise ValueError("Expected a complete MetricPoint")
    for key in ("point_id", "metric", "subject", "evidence_id"):
        if _text(point, key) != point[key]:
            raise ValueError(f"Unexpected whitespace in {key}")
    _checked_sample(sample, point["metric"], point["subject"])
    _check_portable_sample(sample)
    return {
        "contract": "palamedes-quant-metric-receipt/1",
        "point_fingerprint": fingerprint(point),
        "collection_receipt": sample["collection_receipt"],
        "receipt": sample["evidence"]["receipt"],
        "receipt_id": sample["evidence"]["receipt_id"],
    }


def metric_ledger_records(sample: MetricSample) -> list[tuple[str, str, dict]]:
    """Build one batch for a new, shareable observation. Only the host appends it.

    The ledger owns registration time. Keep the claim and storage metadata in
    evidence.registered and record only the two receipts and point binding here.
    """
    if (not isinstance(sample, MetricSample) or not isinstance(sample.evidence, Outcome)
            or sample.recorded_at is not None):
        raise ValueError("Expected a new metric sample without a registration time")
    data = asdict(sample)
    receipt = _metric_receipt(data)
    point = data["point"]
    return [
        ("evidence.registered", point["evidence_id"], data["evidence"]["output"]),
        (_METRIC_RECEIPT_EVENT, point["point_id"], receipt),
        ("metric.observed", point["point_id"], point),
    ]


def _recorded_sample(point, evidence, link, recorded_at, limit):
    if link is None or _instant(link.recorded_at) > limit:
        raise ValueError("Missing metric receipt at the requested cutoff")
    packet = link.payload
    if not isinstance(packet, dict):
        raise ValueError("Expected a metric receipt")
    outcome = Outcome(packet.get("receipt"), evidence, packet.get("receipt_id"))
    sample = MetricSample(point, outcome, packet.get("collection_receipt"),
                          max(recorded_at, link.recorded_at, key=_instant))
    data = asdict(sample)
    if _metric_receipt(data) != packet:
        raise ValueError("Recorded receipt differs from the metric or its sources")
    return MetricSample(data["point"], Outcome(**data["evidence"]), data["collection_receipt"], data["recorded_at"])


def metric_samples_from_ledger(
    ledger, resolve: Optional[Callable[[str], tuple[Outcome, dict]]] = None, *, metric: str, subject: str,
    baseline_at: str, current_at: str, cutoff: str, use_recorded_receipts: bool = False,
) -> tuple[MetricSample, ...]:
    """Read matching revisions from one verified investment ledger snapshot.

    Choose the host's resolver or explicitly opt in to receipts stored with
    every eligible point. Never switch sources if a lookup fails.
    """
    if type(use_recorded_receipts) is not bool:
        raise TypeError("Expected a boolean receipt selection")
    if use_recorded_receipts:
        if resolve is not None:
            raise TypeError("Choose either a resolver or the recorded receipts")
    elif not callable(resolve):
        raise TypeError("Supply a metric resolver or set use_recorded_receipts=True")
    query = dict(metric=metric, subject=subject, baseline_at=baseline_at, current_at=current_at, cutoff=cutoff)
    baseline, current, limit = _window(query)
    dates = {baseline, current}
    metric, subject = _text(query, "metric"), _text(query, "subject")
    events = verified_events(ledger)
    registered = {event.record_id: event for event in events if event.event_type == "evidence.registered"}
    links = ({e.record_id: e for e in events if e.event_type == _METRIC_RECEIPT_EVENT}
             if use_recorded_receipts else {})
    samples = []
    pending = []
    for event in events:
        if event.event_type != "metric.observed" or _instant(event.recorded_at) > limit:
            continue
        point = event.payload
        if not isinstance(point, dict):
            raise ValueError("Expected a registered metric point")
        if point.get("metric") != metric or point.get("subject") != subject:
            continue
        in_window = _in_window(point, dates, limit)
        key = point.get("evidence_id")
        registration = registered.get(key.strip()) if isinstance(key, str) else None
        if registration is None:
            if not in_window:
                continue
            raise ValueError("Unlinked metric event")
        if in_window and _text(point, "point_id") != event.record_id:
            raise ValueError("Unlinked metric event")
        recorded_at = max(event.recorded_at, registration.recorded_at, key=_instant)
        if _instant(recorded_at) > limit:
            continue
        evidence = registration.payload
        if not isinstance(evidence, dict):
            raise ValueError("Expected registered Quant evidence")
        # A conflicting point date must not hide a revision visible in the registered evidence.
        if not in_window and not _in_window(evidence, dates, limit):
            continue
        _match_measurement(point, evidence)
        if use_recorded_receipts:
            samples.append(_recorded_sample(point, evidence, links.get(event.record_id), recorded_at, limit))
        else:
            pending.append((deepcopy(point), registration.record_id, recorded_at, fingerprint(evidence)))

    if resolve is None:
        return tuple(samples)
    # The resolver may read private captures. Validate all eligible ledger links before its first call.
    for point, evidence_id, recorded_at, expected in pending:
        outcome, source = deepcopy(resolve(evidence_id))
        if expected != fingerprint(_capture_evidence(outcome, source)):
            raise ValueError("Registered evidence differs from the Quant outcome")
        samples.append(MetricSample(point, outcome, source, recorded_at))
    return tuple(samples)


def _in_window(record, dates, limit):
    return (_instant(_text(record, "event_time")) in dates
            and _instant(_text(record, "known_at")) <= limit
            and _instant(_text(record, "collected_at")) <= limit)


def _decimal_value(record):
    """Use the decimal spelling of a JSON number for matching, ordering and subtraction."""
    value = record.get("value")
    if type(value) not in (float, int):
        raise ValueError("Metric point requires the measured numeric value")
    number = Decimal(str(value))
    if not number.is_finite():
        raise ValueError("Metric point requires a finite numeric value")
    return number


def _checked_sample(sample, metric, subject):
    point, source = sample["point"], sample["collection_receipt"]
    if not isinstance(point, dict) or not isinstance(sample["evidence"], dict):
        raise ValueError("Expected a metric point and its Quant outcome")
    saved = sample["evidence"]
    outcome = Outcome(saved.get("receipt"), saved.get("output"), saved.get("receipt_id"))
    evidence = _capture_evidence(outcome, source)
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
    return _match_measurement(point, evidence)


def _match_measurement(point, evidence):
    for field in ("subject", "unit", "revision", "evidence_id"):
        if _text(point, field) != _text(evidence, field):
            raise ValueError(f"Metric point differs from evidence in {field}")
    if _decimal_value(point) != _decimal_value(evidence):
        raise ValueError("Metric point requires the measured numeric value")
    times = ("event_time", "known_at", "collected_at")
    event, known, collected = (_instant(_text(point, key)) for key in times)
    if (not event <= known <= collected
            or any(_instant(_text(evidence, key)) != _instant(point[key]) for key in times)):
        raise ValueError("Metric times do not match the evidence")
    return event, known, collected, evidence


def _window(inputs):
    baseline, current, cutoff = (_instant(_text(inputs, key)) for key in ("baseline_at", "current_at", "cutoff"))
    if not baseline < current <= cutoff:
        raise ValueError("Expected baseline_at < current_at <= cutoff")
    return baseline, current, cutoff


def _candidates(samples, inputs):
    """Keep unrelated dates and later arrivals out of the historical receipt."""
    try:
        baseline, current, cutoff = _window(inputs)
        _text(inputs, "metric")
        _text(inputs, "subject")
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
    a, b = _decimal_value(first), _decimal_value(last)
    # Cover both coefficients, the gap between them and a carry. A host's
    # decimal limits must not change an offline comparison or its receipt.
    digits = max(a.adjusted(), b.adjusted()) - min(a.as_tuple().exponent, b.as_tuple().exponent) + 2
    context = Context(prec=digits, Emin=MIN_EMIN, Emax=MAX_EMAX, clamp=0)
    delta = context.subtract(b, a)
    return format(context.normalize(delta), "f") if delta else "0"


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
    a, b = _decimal_value(first), _decimal_value(last)
    direction = "unchanged" if b == a else "increase" if b > a else "decrease"
    if (any(output[key] != inputs[key] for key in ("metric", "subject", "cutoff"))
            or any(output[key] != first[key] for key in ("unit", "currency"))
            or output["direction"] != direction
            or output["baseline"] != _measurement(first) or output["current"] != _measurement(last)
            or output["difference"] != _difference(first, last)):
        raise ValueError("Comparison differs from the selected observations")
    return first["evidence_id"], last["evidence_id"]


def compare_quant_observations(
    samples: Iterable[MetricSample], *, metric: str, subject: str, baseline_at: str,
    current_at: str, cutoff: str, record: Recorder,
) -> Outcome:
    """Use complete revision histories. A prefiltered latest-only series may omit the baseline."""
    require_recorder(record)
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


def _check_portable_sample(sample):
    # Receipt shape and fingerprints were checked for each candidate by _checked_sample.
    # Only the Quant producer may approve a projection in this two-module file.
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
