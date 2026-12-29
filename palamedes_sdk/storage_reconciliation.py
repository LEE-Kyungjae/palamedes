"""Check a DataGround storage assessment without opening files or requesting access to any row."""

from __future__ import annotations

from palamedes_observe import fingerprint

from .evidence_modules import _instant, _text
from .expert_domains import COLLECTION
from .modules import InputChecks, Module, Outcome, run_module
from .recording import Recorder


CONTRACT = "palamedes-storage-reconciliation/1"
VERSION = "storage-reconciliation/1"
_COUNT_KEYS = (
    "observed_file_count", "observed_unique_record_count", "manifested_file_count",
    "unmanifested_file_count", "orphan_delivered_manifest_count", "database_known_paper_count",
    "database_papers_missing_file_count", "duplicate_paper_id_count", "duplicate_file_count",
    "partial_file_count", "corrupt_manifest_count",
)


def _check_counts(counts, status):
    if (not isinstance(counts, dict) or set(counts) != set(_COUNT_KEYS)
            or any(type(n) is not int or n < 0 for n in counts.values())):
        raise ValueError("Expected nonnegative integer storage counts")
    observed = counts["observed_file_count"]
    unique = counts["observed_unique_record_count"]
    unregistered = counts["unmanifested_file_count"]
    if counts["manifested_file_count"] + unregistered != observed:
        raise ValueError("Storage manifest counts differ from the file inventory")
    duplicates = counts["duplicate_paper_id_count"]
    extra = counts["duplicate_file_count"]
    if (unique + extra != observed or duplicates > min(unique, extra)
            or bool(duplicates) != bool(extra)):
        raise ValueError("Inconsistent storage duplicate counts")
    missing = counts["database_papers_missing_file_count"]
    if not 0 <= counts["database_known_paper_count"] - missing <= unique:
        raise ValueError("Inconsistent database record coverage")

    # DataGround gives outstanding registration priority even when other anomalies coexist.
    anomalies = (counts["orphan_delivered_manifest_count"], missing, duplicates,
                 counts["partial_file_count"], counts["corrupt_manifest_count"])
    expected = "reconciling" if unregistered else "needs_review" if any(anomalies) else "healthy"
    if status != expected:
        raise ValueError("Storage status differs from the reported counts")


def _check_snapshot(snapshot):
    if (not isinstance(snapshot, dict) or set(snapshot) != {
            "contract", "source_id", "run_id", "checked_at", "counts", "status"}
            or snapshot["contract"] != CONTRACT):
        raise ValueError("Expected a private storage reconciliation snapshot")
    for name in ("source_id", "run_id", "checked_at"):
        if _text(snapshot, name) != snapshot[name]:
            raise ValueError("Expected exact storage identifiers and check time")
    _check_counts(snapshot["counts"], snapshot["status"])
    return _instant(snapshot["checked_at"])


def storage_snapshot(assessment: dict, *, source_id: str, run_id: str, checked_at: str) -> dict:
    """Project DataGround's assess_storage_reconciliation result. Exclude paths and anomaly samples."""
    if not isinstance(assessment, dict):
        raise ValueError("Expected a DataGround storage assessment")
    identity = dict(source_id=source_id, run_id=run_id, checked_at=checked_at)
    if any(k in assessment and assessment[k] != v for k, v in identity.items()):
        raise ValueError("Storage assessment identity mismatch")
    snapshot = dict(contract=CONTRACT, **identity, status=assessment.get("status"),
                    counts={key: assessment.get(key) for key in _COUNT_KEYS})
    _check_snapshot(snapshot)
    return snapshot


def _validate_input(inputs):
    if set(inputs) != {"snapshot", "cutoff"}:
        raise ValueError("Expected a storage snapshot and cutoff")
    if _check_snapshot(inputs["snapshot"]) > _instant(inputs["cutoff"]):
        raise ValueError("Storage assessment unavailable at cutoff")
    return InputChecks(("storage_reconciliation_counts", "storage_assessment_at_cutoff"))


def _summary(snapshot):
    c, status = snapshot["counts"], snapshot["status"]
    statement = (
        f"{snapshot['checked_at']} 기준 저장소 대조 상태는 {status}입니다. "
        f"파일 {c['observed_file_count']}개 중 등록 {c['manifested_file_count']}개, "
        f"미등록 {c['unmanifested_file_count']}개입니다. "
        f"파일에서 확인한 고유 ID는 {c['observed_unique_record_count']}개이며 "
        f"중복 ID {c['duplicate_paper_id_count']}개에 추가 파일 {c['duplicate_file_count']}개가 있습니다. "
        f"DB 기록 {c['database_known_paper_count']}건 중 파일 누락은 {c['database_papers_missing_file_count']}건입니다. "
        f"파일이 없는 등록 내역은 {c['orphan_delivered_manifest_count']}건, "
        f"부분 파일은 {c['partial_file_count']}개, 손상으로 표시된 등록 내역은 {c['corrupt_manifest_count']}건입니다."
    )
    return dict(evidence_id=fingerprint(snapshot), statement=statement, status=status,
                checked_at=snapshot["checked_at"], counts=dict(c))


def storage_reconciliation_module(*, share: bool = False) -> Module:
    """Only the host can permit citation of the counts. This result cannot stand in for a capture."""
    if type(share) is not bool:
        raise ValueError("Expected explicit boolean storage sharing policy")

    def execute(inputs, guidance):
        return _summary(inputs["snapshot"])

    def verify(inputs, output):
        expected = _summary(inputs["snapshot"])
        if fingerprint(output) != fingerprint(expected):
            raise ValueError("Storage summary differs from the checked snapshot")
        return (expected["evidence_id"],)

    return Module("collection", VERSION, COLLECTION, execute, verify, check_input=_validate_input,
                  observation_fields=("evidence_id", "statement") if share else None)


def check_storage_snapshot(snapshot: dict, *, cutoff: str, record: Recorder, share: bool = False) -> Outcome:
    """Verify aggregate consistency and availability. The host owns source authenticity and access."""
    return run_module(storage_reconciliation_module(share=share), "Storage Reconciliation",
                      {"snapshot": snapshot, "cutoff": cutoff}, record=record)
