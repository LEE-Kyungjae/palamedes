"""DataGround file delivery and registered JSON checks at the consuming host.

The host supplies the reader and its shared budget. Palamedes never opens a URI.
"""

from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from dataclasses import dataclass
from typing import Callable, Optional

from .modules import InputChecks


_BYTES = "stored_bytes_against_registered_metadata"
_FIELDS = "registered_fields_at_stored_record_index"
_DELIVERY = ("transfer_status", "metadata_committed_at", "uploaded_at", "size_bytes", "file_name")


def _mime(item):
    values = {item[k].split(";", 1)[0].strip().lower() for k in ("content_type", "mime_type")
              if isinstance(item.get(k), str) and item[k].strip()}
    if len(values) > 1:
        raise ValueError("Conflicting artifact MIME types")
    return next(iter(values), "")


def check_delivery_reference(delivery, item):
    """An abbreviated row reference must agree with the selected file manifest."""
    if delivery is None:
        if any(k in item for k in _DELIVERY):
            raise ValueError("Missing file delivery manifest")
        return
    for key in (*_DELIVERY, "checksum_algorithm"):
        if key in item and (item[key] != delivery.get(key) or type(item[key]) is not type(delivery.get(key))):
            raise ValueError("Conflicting file delivery metadata")
    if _mime(item) and _mime(item) != delivery["mime_type"]:
        raise ValueError("Conflicting artifact MIME types")


def delivery_manifest(artifact, entry):
    """Project only fields needed by the registered reader. Never fall back on partial delivery."""
    if not any(k in item for item in (artifact, entry) for k in _DELIVERY):
        return None
    primary = artifact if "transfer_status" in artifact else entry
    if (primary.get("transfer_status") != "delivered" or type(primary.get("size_bytes")) is not int
            or primary["size_bytes"] <= 0 or primary.get("checksum_algorithm", "sha256") != "sha256"
            or not all(isinstance(primary.get(k), str) and primary[k].strip()
                       for k in ("file_name", "metadata_committed_at", "storage_uri", "checksum"))
            or not re.fullmatch(r"(?:sha256:)?[a-f0-9]{64}", primary["checksum"].lower())):
        raise ValueError("Incomplete file delivery or unsupported checksum")
    delivery = {k: primary[k] for k in (*_DELIVERY, "storage_uri", "checksum") if k in primary}
    delivery.update(checksum_algorithm="sha256", mime_type=_mime(primary) or _mime(artifact) or _mime(entry))
    for item in (artifact, entry):
        check_delivery_reference(delivery, item)
    return delivery


def bind_file_delivery(artifact: dict, manifest: dict) -> dict:
    """Join a raw artifact to its file delivery without copying connection or local path details."""
    if not isinstance(artifact, dict) or not isinstance(manifest, dict):
        raise ValueError("Expected a raw artifact and delivery manifest")
    for key in ("source_capture_id", "storage_uri", "checksum"):
        if (not isinstance(artifact.get(key), str) or not artifact[key].strip()
                or artifact[key] != manifest.get(key)):
            raise ValueError(f"File delivery does not match {key}")
    if manifest.get("transfer_status") != "delivered":
        raise ValueError("A delivered file is required")
    bound = {**artifact, **delivery_manifest(manifest, artifact)}
    for key in ("source_id", "crawl_run_id", "crawl_result_id", "license_policy"):
        if manifest.get(key) not in (None, ""):
            if key in artifact and artifact[key] != manifest[key]:
                raise ValueError(f"File delivery does not match {key}")
            bound[key] = manifest[key]
    return bound


def _field_selection(select_fields, row, index):
    """Require the registered selection to cover the actual values sent to the investment adapter."""
    if not callable(select_fields) or type(index) is not int or not 0 <= index < 100000:
        raise ValueError("Registered JSON fields and a record index are required")
    selection = select_fields(deepcopy(row))
    if (not isinstance(selection, dict) or type(selection.get("record_index")) is not int
            or selection["record_index"] != index or not isinstance(selection.get("fields"), list)
            or not 1 <= len(selection["fields"]) <= 32):
        raise ValueError("Invalid registered JSON selection")
    required = {"symbol", "claim", "event_time", "known_at"}
    required.update(k for k in ("value", "unit", "currency", "revision", "citation_anchor")
                    if row.get(k) not in (None, ""))
    seen, fields = set(), []
    for field in selection["fields"]:
        name = field.get("name") if isinstance(field, dict) else None
        if (not isinstance(name, str) or not name or name.startswith("_") or name in seen or name not in row
                or not isinstance(field.get("path"), str) or len(field["path"]) > 200
                or not re.fullmatch(r"\$\.[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+){0,7}", field["path"])):
            raise ValueError("Invalid registered JSON field")
        encoded = json.dumps(row[name], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        if field.get("expected_sha256") != hashlib.sha256(encoded.encode()).hexdigest():
            raise ValueError("Registered JSON field is bound to another value")
        seen.add(name)
        fields.append({k: field[k] for k in ("name", "path", "expected_sha256")})
    if not required.issubset(seen):
        raise ValueError("Registered JSON selection omits an observation field")
    return {"record_index": index, "fields": fields}


def _check_json(report, selection):
    fields = report.get("fields") if isinstance(report, dict) else None
    if (not isinstance(fields, list) or len(fields) != len(selection["fields"])
            or report.get("status") != "available" or report.get("scope") != _FIELDS
            or type(report.get("record_index")) is not int or report["record_index"] != selection["record_index"]):
        raise ValueError("Stored JSON fields unavailable or incomplete")
    for actual, expected in zip(fields, selection["fields"]):
        if (not isinstance(actual, dict) or actual.get("name") != expected["name"]
                or actual.get("path") != expected["path"] or actual.get("status") != "available"
                or actual.get("matches_staging_value") is not True):
            raise ValueError("Stored JSON field does not match the curated row")


def valid_stored_checks(names) -> bool:
    """Recognize the two ordered check lists a stored artifact reader can record."""
    return names == [_BYTES] or names == [_BYTES, _FIELDS]


@dataclass(frozen=True)
class StoredArtifactCheck:
    """Bind DataGround's budgeted reader and optionally its registered field selector."""

    verify: Callable
    select_fields: Optional[Callable] = None

    def check(self, delivery, row, index) -> InputChecks:
        if delivery is None or not callable(self.verify):
            raise ValueError("A delivered artifact and registered reader are required")
        name, mime = delivery["file_name"].lower(), delivery["mime_type"]
        pdf = mime == "application/pdf" or name.endswith(".pdf")
        is_json = mime == "application/json" or name.endswith(".json")
        selection = None
        if is_json or self.select_fields is not None:
            if mime != "application/json" or pdf:
                raise ValueError("Expected a registered JSON artifact")
            selection = _field_selection(self.select_fields, row, index)
        result = self.verify(deepcopy(delivery), max_chars=0, json_selection=deepcopy(selection))
        checksum = delivery["checksum"].lower().removeprefix("sha256:")
        if (not isinstance(result, dict) or result.get("verified") is not True
                or result.get("scope") != _BYTES or result.get("status") != "verified"
                or result.get("storage_uri") != delivery["storage_uri"]
                or any(type(result.get(k)) is not int or result[k] != delivery["size_bytes"]
                       for k in ("expected_size_bytes", "size_bytes"))
                or any(result.get(k) != checksum for k in ("expected_sha256", "sha256"))
                or result.get("is_pdf") is not pdf or (pdf and result.get("pdf_header_valid") is not True)):
            raise ValueError("Stored bytes could not be verified against the delivery manifest")
        if selection:
            _check_json(result.get("json_field_evidence"), selection)
            return InputChecks((_BYTES, _FIELDS))
        return InputChecks((_BYTES,))
