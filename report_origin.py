"""Report provenance. A host must select the trusted route independently of the manifest."""
import hashlib
import json
import re


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))


def fingerprint(value):
    return hashlib.sha256(encoded(value).encode("utf-8")).hexdigest()


def require_origin(inputs, authority, *, freeze_id=None):
    """Validate provenance against an independently selected route, never a transport."""
    def hex_id(value, length=64):
        return isinstance(value, str) and len(value) == length and re.fullmatch("[0-9a-f]+", value)

    if (authority not in ("managed", "pbs", "replay") or not isinstance(inputs, dict)
            or inputs.get("authority") != authority or "freeze_id" not in inputs
            or inputs["freeze_id"] != freeze_id
            or (not hex_id(freeze_id) if authority == "managed" else freeze_id is not None)):
        raise ValueError("Missing or mixed publication authority")
    candidates = inputs.get("candidates")
    config = inputs.get("config")
    rows = config.get("candidates") if isinstance(config, dict) else None
    if (not isinstance(candidates, dict) or not candidates or not isinstance(rows, list)
            or len(rows) != len(candidates) or any(not isinstance(row, dict) or
            not isinstance(row.get("id"), str) for row in rows)
            or {row["id"] for row in rows} != set(candidates)):
        raise ValueError("Incomplete publication candidates")
    attempts = set()
    for record in candidates.values():
        if not isinstance(record, dict):
            raise ValueError("Missing candidate evidence")
        if authority == "managed":
            if (record.keys() != {"attempt", "seal", "manifest"} or not hex_id(record["attempt"], 32)
                    or not hex_id(record["seal"]) or not hex_id(record["manifest"])
                    or record["attempt"] in attempts):
                raise ValueError("Invalid managed attempt evidence")
            attempts.add(record["attempt"])
        else:
            required = {"manifest", "artifacts", "input_sha256"}
            if (not required <= record.keys() <= required | {"sdf_sha256"}
                    or not all(hex_id(value) for value in record.values())):
                raise ValueError("Invalid recorded candidate evidence")
