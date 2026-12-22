#!/usr/bin/env python3
"""Read-only verifier for one FCEWS poll receipt directory.

This tool reads only JSON files under an explicitly supplied directory. It never
writes files, reads filesystem mtimes, uses the network, or authorizes alerts.
Standard library only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

SCHEMA = "fcews.poll_receipt_verification.v1"
VERIFIER_REVISION = "p9-20261223"
CREDIT_SERIES = "BAMLH0A0HYM2"
CREDIT_MAX_AGE_DAYS = 7
CREDIT_BUSINESS_DAY_GRACE = 3
BRIDGE_MAX_AGE_HOURS = 72
PROJECT = "lican1213/financial-crisis-early-warning"
STABLE_SNAPSHOT_FIELDS = (
    "status", "severity", "present_families", "critical_families",
    "confirming_families", "confirmation_date", "confirmation_evidence",
    "confirmation_matches", "source_errors", "observations",
)
REQUIRED_STAGES = ("collect", "persist", "bridge", "delivery")
REQUIRED_FILES = (
    ("heartbeat", "poll_heartbeat.json"),
    ("health", "health.json"),
    ("check", "latest_check.json"),
    ("feed", "chatgpt_feed.json"),
)
OPTIONAL_FILES = (("outbox", "outbox.json"),)
OK = "OK"
UNKNOWN = "UNKNOWN"
DEGRADED = "DEGRADED"


class Findings:
    """Collect missing/unknown reasons separately from contradicting evidence."""

    def __init__(self) -> None:
        self.missing: list[str] = []
        self.degraded: list[str] = []

    def add_missing(self, reason: str) -> None:
        if reason not in self.missing:
            self.missing.append(reason)

    def add_degraded(self, reason: str) -> None:
        if reason not in self.degraded:
            self.degraded.append(reason)

    def merge(self, other: "Findings") -> None:
        for reason in other.degraded:
            self.add_degraded(reason)
        for reason in other.missing:
            self.add_missing(reason)

    @property
    def status(self) -> str:
        if self.degraded:
            return DEGRADED
        if self.missing:
            return UNKNOWN
        return OK

    @property
    def reasons(self) -> list[str]:
        return self.degraded + self.missing


def parse_utc(value: Any, *, field: str) -> tuple[datetime | None, str | None]:
    if not isinstance(value, str) or not value.strip():
        return None, f"missing_or_invalid_field:{field}"
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None, f"invalid_timestamp:{field}"
    if parsed.tzinfo is None:
        return None, f"timezone_missing:{field}"
    return parsed.astimezone(timezone.utc), None


def utc_text(value: datetime | None) -> str | None:
    return value.astimezone(timezone.utc).isoformat() if value is not None else None


def fingerprint_compact(record: Any) -> str:
    """Match src/fcews/cli.py fingerprint(): sorted compact JSON + SHA-256."""
    return hashlib.sha256(
        json.dumps(record, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def snapshot_evidence_sha(check: dict[str, Any]) -> str:
    """Recompute latest_check.evidence_sha256 from cli.py stable_snapshot fields."""
    snapshot = {key: check.get(key) for key in STABLE_SNAPSHOT_FIELDS}
    return fingerprint_compact(snapshot)


def feed_payload_fingerprint(feed: dict[str, Any]) -> str:
    """Match bridge.py: SHA-256 over json.dumps(payload, sort_keys=True), excluding fingerprint_sha256."""
    payload = {key: value for key, value in feed.items() if key != "fingerprint_sha256"}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def elapsed_business_days(observed: date, now: date) -> int:
    """Match src/fcews/quality.py elapsed_business_days (Mon-Fri only)."""
    if observed > now:
        raise ValueError("observation is future dated")
    current = observed + timedelta(days=1)
    count = 0
    while current <= now:
        if current.weekday() < 5:
            count += 1
        current += timedelta(days=1)
    return count


def url_has_forbidden_characters(value: str) -> bool:
    """Reject URL controls and whitespace before urllib parsing can silently strip them."""
    return any(
        ord(ch) < 0x20 or 0x7f <= ord(ch) <= 0x9f or ch.isspace()
        for ch in value
    )


def credit_source_is_official(series: str, source: Any) -> bool:
    """Accept only the official FRED HTTPS page on the exact series path and standard port."""
    if not isinstance(source, str) or not source:
        return False
    if url_has_forbidden_characters(source):
        return False
    try:
        parsed = urlsplit(source)
    except ValueError:
        return False
    if parsed.scheme.lower() != "https" or parsed.query or parsed.fragment:
        return False
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        return False
    # Explicitly reject empty/nonstandard ports and userinfo; default or :443 only.
    if not re.fullmatch(r"(?i:fred\.stlouisfed\.org)(?::443)?", parsed.netloc):
        return False
    return parsed.path == "/series/" + series


def assess_success_clocks(hb: dict[str, Any] | None) -> dict[str, Any]:
    """Validate heartbeat run identity and success clocks against src/fcews/heartbeat.py."""
    missing: list[str] = []
    degraded: list[str] = []
    info: dict[str, Any] = {
        "full_poll_completed": None,
        "natural_schedule_expected": None,
        "run_identity_valid": None,
        "recorded_at_utc": None,
        "last_successful_poll_utc": None,
        "last_successful_scheduled_poll_utc": None,
    }
    if hb is None:
        return {"status": UNKNOWN, "missing": ["missing_input:heartbeat"], "degraded": [], **info}

    recorded, recorded_error = parse_utc(hb.get("recorded_at_utc"), field="heartbeat.recorded_at_utc")
    if recorded_error:
        missing.append(recorded_error)
    else:
        info["recorded_at_utc"] = utc_text(recorded)

    # Match heartbeat.receipt(): trigger enum, digit run_id, positive digit run_attempt.
    trigger = hb.get("trigger")
    trigger_valid = False
    if "trigger" not in hb or trigger is None:
        missing.append("missing_field:heartbeat.trigger")
    elif not isinstance(trigger, str) or not trigger:
        degraded.append("invalid_field:heartbeat.trigger")
    elif trigger not in {"schedule", "push", "workflow_dispatch"}:
        degraded.append("invalid_field:heartbeat.trigger")
    else:
        trigger_valid = True

    run_id = hb.get("run_id")
    run_id_valid = False
    if "run_id" not in hb or run_id is None:
        missing.append("missing_field:heartbeat.run_id")
    elif not isinstance(run_id, str) or not run_id or not run_id.isascii() or not run_id.isdigit():
        degraded.append("invalid_field:heartbeat.run_id")
    else:
        run_id_valid = True

    attempt = hb.get("run_attempt")
    attempt_valid = False
    if "run_attempt" not in hb or attempt is None:
        missing.append("missing_field:heartbeat.run_attempt")
    elif not isinstance(attempt, str) or not attempt:
        degraded.append("invalid_field:heartbeat.run_attempt")
    elif not attempt.isascii() or not attempt.isdigit():
        degraded.append("invalid_field:heartbeat.run_attempt")
    elif int(attempt) < 1:
        degraded.append("run_attempt_not_positive")
    else:
        attempt_valid = True

    natural_expected = (
        (trigger == "schedule" and attempt == "1")
        if trigger_valid and attempt_valid
        else None
    )
    info["natural_schedule_expected"] = natural_expected
    info["run_identity_valid"] = trigger_valid and attempt_valid and run_id_valid

    if "natural_schedule_only" not in hb:
        missing.append("missing_field:heartbeat.natural_schedule_only")
    elif hb.get("natural_schedule_only") is not True:
        degraded.append("heartbeat_natural_schedule_only_not_true")

    if "natural_schedule_attempt" not in hb:
        missing.append("missing_field:heartbeat.natural_schedule_attempt")
    else:
        declared_natural = hb.get("natural_schedule_attempt")
        if not isinstance(declared_natural, bool):
            missing.append("invalid_field:heartbeat.natural_schedule_attempt")
        elif natural_expected is not None and declared_natural != natural_expected:
            degraded.append("natural_schedule_attempt_inconsistent_with_trigger_or_attempt")

    full_poll = hb.get("full_poll_completed")
    full_poll_bool = full_poll if isinstance(full_poll, bool) else None
    info["full_poll_completed"] = full_poll_bool

    clock_values: dict[str, datetime | None] = {}
    for field in ("last_successful_poll_utc", "last_successful_scheduled_poll_utc"):
        info[field] = None
        if field not in hb:
            missing.append(f"missing_field:heartbeat.{field}")
            clock_values[field] = None
            continue
        raw = hb.get(field)
        if raw is None:
            clock_values[field] = None
            continue
        parsed, error = parse_utc(raw, field=f"heartbeat.{field}")
        if error:
            missing.append(error)
            clock_values[field] = None
            continue
        info[field] = utc_text(parsed)
        clock_values[field] = parsed

    poll_time = clock_values["last_successful_poll_utc"]
    scheduled_time = clock_values["last_successful_scheduled_poll_utc"]
    # A scheduled success is also an any-success; it cannot exist alone or after the latest any success.
    if scheduled_time is not None and poll_time is None:
        degraded.append("last_successful_scheduled_poll_without_any_success")
    if scheduled_time is not None and poll_time is not None and poll_time < scheduled_time:
        degraded.append("last_successful_poll_earlier_than_scheduled_poll")

    if recorded is not None:
        if poll_time is not None and poll_time > recorded:
            degraded.append("last_successful_poll_after_heartbeat_recorded_at")
        if scheduled_time is not None and scheduled_time > recorded:
            degraded.append("last_successful_scheduled_poll_after_heartbeat_recorded_at")
        if full_poll_bool is True:
            if poll_time is None:
                degraded.append("last_successful_poll_missing_for_completed_poll")
            elif poll_time != recorded:
                degraded.append("last_successful_poll_not_synchronized_with_recorded_at")
            if natural_expected is True:
                if scheduled_time is None:
                    degraded.append("last_successful_scheduled_poll_missing_for_natural_completed_poll")
                elif scheduled_time != recorded:
                    degraded.append("last_successful_scheduled_poll_not_synchronized_with_natural_success")
            elif natural_expected is False:
                # Non-natural rerun/push success must update last_poll only and preserve
                # the prior scheduled-success clock (heartbeat.py lines 33-42).
                if scheduled_time is not None and scheduled_time >= recorded:
                    degraded.append("last_successful_scheduled_poll_moved_by_non_natural_success")
        elif full_poll_bool is False:
            if poll_time is not None and poll_time >= recorded:
                degraded.append("last_successful_poll_moved_by_incomplete_or_failed_run")
            if scheduled_time is not None and scheduled_time >= recorded:
                degraded.append("last_successful_scheduled_poll_moved_by_incomplete_or_failed_run")

    status = DEGRADED if degraded else (UNKNOWN if missing else OK)
    return {
        "status": status,
        "missing": missing,
        "degraded": degraded,
        "reasons": degraded + missing,
        **info,
    }

def read_json_object(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None, "missing_file"
    except OSError as exc:
        return None, f"unreadable_file:{type(exc).__name__}"
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        return None, f"invalid_json:{exc.msg}"
    if not isinstance(value, dict):
        return None, "json_root_not_object"
    return value, None


def find_synthetic_markers(value: Any, path: str = "") -> list[str]:
    """Find conspicuous SYNTHETIC markers; never infer production from absence."""
    found: list[str] = []

    def walk(node: Any, node_path: str) -> None:
        if isinstance(node, dict):
            for key, child in node.items():
                key_text = str(key)
                child_path = f"{node_path}.{key_text}" if node_path else key_text
                if "SYNTHETIC" in key_text.upper():
                    found.append(child_path)
                walk(child, child_path)
        elif isinstance(node, list):
            for index, child in enumerate(node):
                walk(child, f"{node_path}[{index}]")
        elif isinstance(node, str):
            if "SYNTHETIC" in node.upper():
                found.append(node_path or "(root_string)")

    walk(value, path)
    # Preserve order but avoid duplicate paths when both key and marker text match.
    unique: list[str] = []
    for item in found:
        if item not in unique:
            unique.append(item)
    return unique


def build_provenance(
    loaded: dict[str, dict[str, Any] | None],
    parse_errors: dict[str, str],
) -> dict[str, Any]:
    markers: list[str] = []
    for name, obj in loaded.items():
        if obj is not None:
            for marker in find_synthetic_markers(obj, name):
                if marker not in markers:
                    markers.append(marker)
    synthetic = bool(markers)
    return {
        "synthetic": synthetic,
        "synthetic_markers": markers,
        "classification": "SYNTHETIC_NON_PRODUCTION" if synthetic else "UNMARKED_LOCAL_SAMPLE",
        "counts_as_production": False if synthetic else None,
        "note": (
            "Synthetic marker detected; this input is not production evidence."
            if synthetic
            else "No synthetic marker detected, but absence of a marker is not production attestation."
        ),
        "parse_errors": dict(parse_errors),
    }


def merge_input_errors(flags: Findings, parse_errors: dict[str, str], names: tuple[str, ...]) -> None:
    for name in names:
        error = parse_errors.get(name)
        if error:
            flags.add_missing(f"input:{name}:{error}")


def build_batch(
    hb: dict[str, Any] | None,
    health: dict[str, Any] | None,
    check: dict[str, Any] | None,
    feed: dict[str, Any] | None,
    parse_errors: dict[str, str],
    explicit_as_of: datetime | None,
) -> tuple[dict[str, Any], datetime | None]:
    flags = Findings()
    merge_input_errors(flags, parse_errors, ("heartbeat", "health", "check", "feed"))
    same_utc_date: bool | None = None
    clock_assessment = assess_success_clocks(hb)
    for reason in clock_assessment["missing"]:
        flags.add_missing(reason)
    for reason in clock_assessment["degraded"]:
        flags.add_degraded(reason)

    hb_time, hb_time_error = (parse_utc(hb.get("recorded_at_utc"), field="heartbeat.recorded_at_utc")
                              if hb is not None else (None, "missing_input:heartbeat"))
    if hb_time_error:
        flags.add_missing(hb_time_error)

    as_of = explicit_as_of if explicit_as_of is not None else hb_time
    as_of_source = "cli" if explicit_as_of is not None else "heartbeat.recorded_at_utc"
    if as_of is None:
        flags.add_missing("as_of_time_unavailable")
    if explicit_as_of is not None and hb_time is not None and explicit_as_of < hb_time:
        flags.add_degraded("as_of_before_heartbeat_recorded_at")
    if explicit_as_of is not None and hb_time is not None and hb_time > explicit_as_of:
        flags.add_degraded("heartbeat_recorded_after_as_of")

    sha_values: dict[str, Any] = {
        "heartbeat": hb.get("evidence_sha256") if hb is not None else None,
        "latest_check": check.get("evidence_sha256") if check is not None else None,
        "chatgpt_feed": feed.get("latest_evidence_sha256") if feed is not None else None,
    }
    for name, value in sha_values.items():
        if not isinstance(value, str) or not value.strip():
            flags.add_missing(f"missing_field:{name}.evidence_sha256")
    present_shas = [value for value in sha_values.values() if isinstance(value, str) and value.strip()]
    paired_sha = present_shas[0] if present_shas and len(set(present_shas)) == 1 and len(present_shas) == 3 else None
    if len(set(present_shas)) > 1:
        flags.add_degraded("evidence_sha256_mismatch")

    # P8: recompute latest_check evidence fingerprint and chatgpt_feed payload
    # fingerprint from the runtime generation rules instead of trusting the
    # self-declared hash fields.
    check_missing_fields: list[str] = []
    if check is not None:
        for field in STABLE_SNAPSHOT_FIELDS:
            if field not in check:
                check_missing_fields.append(field)
                flags.add_missing(f"missing_field:latest_check.{field}")
    recomputed_check_sha = snapshot_evidence_sha(check) if check is not None else None
    declared_check_sha = check.get("evidence_sha256") if check is not None else None
    if (
        isinstance(declared_check_sha, str)
        and declared_check_sha.strip()
        and recomputed_check_sha is not None
        and declared_check_sha != recomputed_check_sha
    ):
        flags.add_degraded("latest_check_evidence_fingerprint_mismatch")
    latest_check_fp_status = (
        "MISMATCH" if "latest_check_evidence_fingerprint_mismatch" in flags.degraded
        else (OK if isinstance(declared_check_sha, str) and declared_check_sha.strip() and recomputed_check_sha is not None
              else UNKNOWN)
    )

    recomputed_feed_sha = feed_payload_fingerprint(feed) if feed is not None else None
    declared_feed_sha = feed.get("fingerprint_sha256") if feed is not None else None
    if feed is not None:
        if not isinstance(declared_feed_sha, str) or not declared_feed_sha.strip():
            flags.add_missing("missing_field:chatgpt_feed.fingerprint_sha256")
        elif recomputed_feed_sha is not None and declared_feed_sha != recomputed_feed_sha:
            flags.add_degraded("chatgpt_feed_fingerprint_mismatch")
    feed_fp_status = (
        "MISMATCH" if "chatgpt_feed_fingerprint_mismatch" in flags.degraded
        else (OK if isinstance(declared_feed_sha, str) and declared_feed_sha.strip() and recomputed_feed_sha is not None
              else UNKNOWN)
    )

    statuses: dict[str, Any] = {
        "heartbeat": hb.get("monitor_health") if hb is not None else None,
        "health": health.get("status") if health is not None else None,
        "latest_check": check.get("status") if check is not None else None,
        "chatgpt_feed": feed.get("monitor_health") if feed is not None else None,
    }
    for name, value in statuses.items():
        if not isinstance(value, str) or not value:
            flags.add_missing(f"missing_field:{name}.monitor_health_or_status")
    if len({value for value in statuses.values() if isinstance(value, str) and value}) > 1:
        flags.add_degraded("monitor_health_mismatch")

    # bridge.py copies latest_check.severity (not persisted_regime_severity) into the feed.
    feed_tech_severity = feed.get("current_technical_severity") if feed is not None else None
    check_tech_severity = check.get("severity") if check is not None else None
    if feed is not None:
        if "current_technical_severity" not in feed:
            flags.add_missing("missing_field:chatgpt_feed.current_technical_severity")
        elif not isinstance(feed_tech_severity, str) or not feed_tech_severity:
            flags.add_degraded("invalid_field:chatgpt_feed.current_technical_severity")
    if (
        isinstance(feed_tech_severity, str)
        and isinstance(check_tech_severity, str)
        and feed_tech_severity != check_tech_severity
    ):
        flags.add_degraded("current_technical_severity_mismatch")

    health_present = health.get("present_families") if health is not None else None
    check_present = check.get("present_families") if check is not None else None
    for name, value in (("health", health_present), ("latest_check", check_present)):
        if not isinstance(value, list):
            flags.add_missing(f"missing_field:{name}.present_families")
    if isinstance(health_present, list) and isinstance(check_present, list):
        if sorted(map(str, health_present)) != sorted(map(str, check_present)):
            flags.add_degraded("present_families_mismatch")

    health_dates = health.get("last_observation_dates") if health is not None else None
    check_obs = check.get("observations") if check is not None else None
    feed_dates = feed.get("last_evidence_observation_dates") if feed is not None else None
    for name, value in (
        ("health.last_observation_dates", health_dates),
        ("latest_check.observations", check_obs),
        ("chatgpt_feed.last_evidence_observation_dates", feed_dates),
    ):
        if not isinstance(value, dict):
            flags.add_missing(f"missing_field:{name}")
    if isinstance(health_dates, dict) and isinstance(check_obs, dict) and isinstance(feed_dates, dict):
        for code, info in check_obs.items():
            if not isinstance(info, dict) or not isinstance(info.get("date"), str):
                flags.add_missing(f"invalid_field:latest_check.observations.{code}.date")
                continue
            observed = info["date"]
            if code not in health_dates:
                flags.add_missing(f"missing_field:health.last_observation_dates.{code}")
            elif health_dates.get(code) != observed:
                flags.add_degraded(f"observation_date_mismatch_health:{code}")
            if code not in feed_dates:
                flags.add_missing(f"missing_field:chatgpt_feed.last_evidence_observation_dates.{code}")
            elif feed_dates.get(code) != observed:
                flags.add_degraded(f"observation_date_mismatch_feed:{code}")
        for code in feed_dates:
            if code not in check_obs:
                flags.add_degraded(f"feed_observation_not_in_latest_check:{code}")

    health_errors = health.get("source_error_types") if health is not None else None
    check_errors = check.get("source_errors") if check is not None else None
    for name, value in (("health.source_error_types", health_errors), ("latest_check.source_errors", check_errors)):
        if not isinstance(value, dict):
            flags.add_missing(f"missing_field:{name}")
    if isinstance(health_errors, dict) and isinstance(check_errors, dict):
        if health_errors != check_errors:
            flags.add_degraded("source_error_types_mismatch")

    check_time, check_time_error = (parse_utc(check.get("first_recorded_utc"), field="latest_check.first_recorded_utc")
                                    if check is not None else (None, "missing_input:latest_check"))
    if check_time_error:
        flags.add_missing(check_time_error)
    if check_time is not None and hb_time is not None:
        if check_time > hb_time:
            flags.add_degraded("latest_check_first_recorded_after_heartbeat")
        same_utc_date = check_time.date() == hb_time.date()
        if not same_utc_date:
            flags.add_degraded("latest_check_first_recorded_utc_date_differs_from_heartbeat")
    if explicit_as_of is not None and check_time is not None and check_time > explicit_as_of:
        flags.add_degraded("latest_check_first_recorded_after_as_of")

    if hb is not None and hb.get("last_successful_poll_utc") is not None:
        last_poll, last_poll_error = parse_utc(
            hb.get("last_successful_poll_utc"), field="heartbeat.last_successful_poll_utc"
        )
        if last_poll_error:
            flags.add_missing(last_poll_error)
        elif hb_time is not None and last_poll is not None and last_poll > hb_time:
            flags.add_degraded("last_successful_poll_after_heartbeat_recorded_at")

    missing_families = health.get("missing_required_families") if health is not None else None
    if not isinstance(missing_families, list):
        flags.add_missing("missing_field:health.missing_required_families")
    if isinstance(health, dict):
        if health.get("status") == "healthy" and isinstance(missing_families, list) and missing_families:
            flags.add_degraded("healthy_with_missing_required_families")
        if health.get("status") == "healthy" and health.get("last_successful_data") is not True:
            flags.add_degraded("healthy_without_last_successful_data")

    mixed = any(
        reason.endswith("_mismatch")
        or reason.startswith("observation_date_mismatch_")
        or reason.startswith("feed_observation_not_in_latest_check:")
        or reason in {"latest_check_first_recorded_after_heartbeat",
                      "latest_check_first_recorded_utc_date_differs_from_heartbeat",
                      "latest_check_first_recorded_after_as_of",
                      "last_successful_poll_after_heartbeat_recorded_at",
                      "last_successful_scheduled_poll_after_heartbeat_recorded_at",
                      "latest_check_evidence_fingerprint_mismatch",
                      "chatgpt_feed_fingerprint_mismatch",
                      "as_of_before_heartbeat_recorded_at",
                      "heartbeat_recorded_after_as_of",
                      "healthy_with_missing_required_families",
                      "healthy_without_last_successful_data"}
        for reason in flags.degraded
    )
    return {
        "status": flags.status,
        "paired_evidence_sha256": paired_sha,
        "evidence_sha256": sha_values,
        "fingerprints": {
            "latest_check": {
                "declared_evidence_sha256": declared_check_sha if isinstance(declared_check_sha, str) else None,
                "recomputed_evidence_sha256": recomputed_check_sha,
                "status": latest_check_fp_status,
                "missing_snapshot_fields": check_missing_fields,
                "field_set": list(STABLE_SNAPSHOT_FIELDS),
            },
            "chatgpt_feed": {
                "declared_fingerprint_sha256": declared_feed_sha if isinstance(declared_feed_sha, str) else None,
                "recomputed_fingerprint_sha256": recomputed_feed_sha,
                "status": feed_fp_status,
            },
        },
        "pairing_proof_level": "EVIDENCE_COMPATIBLE_NOT_EXECUTION_PROOF",
        "pairing_proof_note": "Equal hashes and the same UTC date show batch compatibility; run_id exists only in heartbeat and cannot prove these files came from one execution.",
        "monitor_health": statuses,
        "heartbeat_success_clocks": clock_assessment,
        "as_of_utc": utc_text(as_of),
        "as_of_source": as_of_source,
        "heartbeat_recorded_at_utc": utc_text(hb_time),
        "latest_check_first_recorded_utc": utc_text(check_time),
        "date_separation": {
            "heartbeat_date_utc": hb_time.date().isoformat() if hb_time is not None else None,
            "evidence_snapshot_date_utc": check_time.date().isoformat() if check_time is not None else None,
            "same_utc_date": same_utc_date,
            "health_timestamp_available": False,
            "chatgpt_feed_timestamp_available": False,
            "basis": "heartbeat and latest_check snapshot must share one UTC date; health and feed carry no timestamp",
        },
        "mixed_batch_possible": mixed,
        "pairing_basis": {
            "heartbeat_latest_check_chatgpt_feed": "evidence_sha256 equality, recomputed latest_check stable-snapshot SHA-256, recomputed chatgpt_feed payload SHA-256, plus same UTC date for heartbeat and latest_check snapshot",
            "health": "semantic consistency only (status, families, observation dates, source errors, lagging business-day diagnostics); health has no batch id or timestamp",
            "chatgpt_feed": "latest_evidence_sha256 equality, recomputed payload fingerprint, and observation dates; feed has no snapshot timestamp",
        },
        "limit": "CROSS_FILE_RUN_ID_PROOF_UNAVAILABLE",
        "filesystem_mtime_used": False,
        "reasons": flags.reasons,
    }, as_of


def build_runner(hb: dict[str, Any] | None, parse_errors: dict[str, str]) -> dict[str, Any]:
    flags = Findings()
    merge_input_errors(flags, parse_errors, ("heartbeat",))
    clock_assessment = assess_success_clocks(hb)
    for reason in clock_assessment["missing"]:
        flags.add_missing(reason)
    for reason in clock_assessment["degraded"]:
        flags.add_degraded(reason)
    if hb is None:
        return {
            "status": flags.status,
            "conclusion": UNKNOWN,
            "operational_green": None,
            "success_clock_consistency": clock_assessment,
            "reasons": flags.reasons,
            "meaning": "operational poll outcome only; not data freshness, market alert, or user delivery",
        }

    stages = hb.get("stage_outcomes")
    if not isinstance(stages, dict):
        flags.add_missing("missing_field:heartbeat.stage_outcomes")
        stages = None
    else:
        for stage in REQUIRED_STAGES:
            value = stages.get(stage)
            if not isinstance(value, str) or not value:
                flags.add_missing(f"missing_field:heartbeat.stage_outcomes.{stage}")

    full_poll = hb.get("full_poll_completed")
    if not isinstance(full_poll, bool):
        flags.add_missing("missing_field:heartbeat.full_poll_completed")
    evidence_completed = hb.get("evidence_stages_completed")
    if not isinstance(evidence_completed, bool):
        flags.add_missing("missing_field:heartbeat.evidence_stages_completed")
    monitor_health = hb.get("monitor_health")
    if not isinstance(monitor_health, str) or not monitor_health:
        flags.add_missing("missing_field:heartbeat.monitor_health")
    for field in ("run_id", "run_attempt", "trigger"):
        if not isinstance(hb.get(field), str) or not hb.get(field):
            flags.add_missing(f"missing_field:heartbeat.{field}")
    if hb.get("authorizes_notification") is not False:
        if "authorizes_notification" not in hb:
            flags.add_missing("missing_field:heartbeat.authorizes_notification")
        else:
            flags.add_degraded("heartbeat_authorizes_notification_not_false")
    if "operational_only" in hb and hb.get("operational_only") is not True:
        flags.add_degraded("heartbeat_operational_only_not_true")

    fields_ready = stages is not None and all(
        isinstance(stages.get(stage), str) and bool(stages.get(stage)) for stage in REQUIRED_STAGES
    ) and isinstance(full_poll, bool) and isinstance(evidence_completed, bool) and isinstance(monitor_health, str) and bool(monitor_health)
    all_success = all(stages.get(stage) == "success" for stage in REQUIRED_STAGES) if fields_ready else None
    failed_stages = (
        [stage for stage in REQUIRED_STAGES if stages.get(stage) in {"failure", "failed", "error", "timeout", "cancelled"}]
        if stages is not None
        else []
    )

    if fields_ready:
        expected_evidence = (
            all(stages.get(stage) == "success" for stage in ("collect", "persist", "bridge"))
            and monitor_health in {"healthy", "partial"}
            and isinstance(hb.get("evidence_sha256"), str)
            and bool(hb.get("evidence_sha256"))
        )
        if evidence_completed != expected_evidence:
            flags.add_degraded("evidence_stages_completed_inconsistent")
        expected_completed = expected_evidence and stages.get("delivery") == "success"
        if full_poll != expected_completed:
            flags.add_degraded("full_poll_completed_inconsistent")
        if full_poll and not all_success:
            flags.add_degraded("full_poll_completed_with_non_success_stage")
        if full_poll and monitor_health not in {"healthy", "partial"}:
            flags.add_degraded("full_poll_completed_with_degraded_health")

    if flags.status == UNKNOWN:
        conclusion = UNKNOWN
    elif flags.degraded:
        conclusion = UNKNOWN
    elif fields_ready and full_poll is True and all_success and monitor_health in {"healthy", "partial"}:
        conclusion = "GREEN"
    elif fields_ready and full_poll is False:
        conclusion = "FAILED" if failed_stages else "INCOMPLETE"
    else:
        conclusion = UNKNOWN

    return {
        "status": flags.status,
        "conclusion": conclusion,
        "operational_green": conclusion == "GREEN",
        "run_id": hb.get("run_id"),
        "run_attempt": hb.get("run_attempt"),
        "trigger": hb.get("trigger"),
        "recorded_at_utc": hb.get("recorded_at_utc"),
        "monitor_health": monitor_health,
        "stage_outcomes": stages,
        "all_stage_steps_success": all_success,
        "evidence_stages_completed": evidence_completed,
        "full_poll_completed": full_poll,
        "authorizes_notification": hb.get("authorizes_notification"),
        "last_successful_poll_utc": hb.get("last_successful_poll_utc"),
        "last_successful_scheduled_poll_utc": hb.get("last_successful_scheduled_poll_utc"),
        "success_clock_consistency": clock_assessment,
        "proof_scope": "Evidence-compatible receipt fields only; other files carry no run_id, so same-run identity is not proven.",
        "reasons": flags.reasons,
        "meaning": "operational poll outcome only; not data freshness, market alert, or user delivery",
    }


def build_credit(
    health: dict[str, Any] | None,
    check: dict[str, Any] | None,
    feed: dict[str, Any] | None,
    batch: dict[str, Any],
    parse_errors: dict[str, str],
) -> dict[str, Any]:
    flags = Findings()
    merge_input_errors(flags, parse_errors, ("health", "check", "feed"))
    parsed_date: date | None = None
    health_dates = health.get("last_observation_dates") if health is not None else None
    check_obs = check.get("observations") if check is not None else None
    feed_dates = feed.get("last_evidence_observation_dates") if feed is not None else None
    for name, value in (
        ("health.last_observation_dates", health_dates),
        ("latest_check.observations", check_obs),
        ("chatgpt_feed.last_evidence_observation_dates", feed_dates),
    ):
        if not isinstance(value, dict):
            flags.add_missing(f"missing_field:{name}")

    hdate = health_dates.get(CREDIT_SERIES) if isinstance(health_dates, dict) else None
    check_item = check_obs.get(CREDIT_SERIES) if isinstance(check_obs, dict) else None
    cdate = check_item.get("date") if isinstance(check_item, dict) else None
    credit_source = check_item.get("source") if isinstance(check_item, dict) else None
    fdate = feed_dates.get(CREDIT_SERIES) if isinstance(feed_dates, dict) else None
    if isinstance(check_obs, dict) and CREDIT_SERIES in check_obs and not isinstance(check_item, dict):
        flags.add_missing("invalid_field:latest_check.observations.BAMLH0A0HYM2")
    if isinstance(hdate, str) and not hdate.strip():
        flags.add_missing("invalid_field:health.last_observation_dates.BAMLH0A0HYM2")
        hdate = None
    if isinstance(cdate, str) and not cdate.strip():
        flags.add_missing("invalid_field:latest_check.observations.BAMLH0A0HYM2.date")
        cdate = None
    if isinstance(fdate, str) and not fdate.strip():
        flags.add_missing("invalid_field:chatgpt_feed.last_evidence_observation_dates.BAMLH0A0HYM2")
        fdate = None

    credit_value_status = "not_in_latest_check"
    credit_value_valid: bool | None = None
    credit_value_for_output: float | None = None
    if isinstance(check_item, dict):
        if "value" not in check_item or check_item.get("value") is None:
            credit_value_status = "missing"
            credit_value_valid = False
            flags.add_missing("missing_field:latest_check.observations.BAMLH0A0HYM2.value")
        else:
            raw_value = check_item.get("value")
            if isinstance(raw_value, bool) or not isinstance(raw_value, (int, float)):
                credit_value_status = "non_numeric"
                credit_value_valid = False
                flags.add_degraded("credit_observation_value_non_numeric")
            else:
                try:
                    numeric_value = float(raw_value)
                except OverflowError:
                    credit_value_status = "overflow"
                    credit_value_valid = False
                    flags.add_degraded("credit_observation_value_overflow")
                else:
                    if not math.isfinite(numeric_value):
                        credit_value_status = "non_finite"
                        credit_value_valid = False
                        flags.add_degraded("credit_observation_value_non_finite")
                    else:
                        credit_value_status = "ok"
                        credit_value_valid = True
                        credit_value_for_output = numeric_value

    source_dates = {
        "health": hdate if isinstance(hdate, str) else None,
        "latest_check": cdate if isinstance(cdate, str) else None,
        "chatgpt_feed": fdate if isinstance(fdate, str) else None,
    }
    parsed_dates: dict[str, date] = {}
    for source, value in source_dates.items():
        if value is None:
            continue
        try:
            parsed_dates[source] = date.fromisoformat(value)
        except ValueError:
            flags.add_missing(f"invalid_credit_date:{source}")
    distinct_dates = {value for value in source_dates.values() if isinstance(value, str)}
    if len(distinct_dates) > 1:
        flags.add_degraded("credit_dates_mismatch")
    observation_date = next(iter(distinct_dates)) if len(distinct_dates) == 1 else None
    if observation_date is not None and len(parsed_dates) == len([v for v in source_dates.values() if v is not None]):
        parsed_date = date.fromisoformat(observation_date)
    if not distinct_dates:
        flags.add_missing("credit_observation_date_missing_from_all_inputs")

    in_health = source_dates["health"] is not None
    in_check = source_dates["latest_check"] is not None
    in_feed = source_dates["chatgpt_feed"] is not None
    source_valid = credit_source_is_official(CREDIT_SERIES, credit_source) if in_check else None
    if in_check and not source_valid:
        flags.add_degraded("credit_observation_source_not_official_fred_series")
    if not in_check:
        flags.add_degraded("credit_absent_from_latest_check_observations")
    elif not in_feed:
        flags.add_missing("missing_field:chatgpt_feed.last_evidence_observation_dates.BAMLH0A0HYM2")
    if in_check and not in_health:
        flags.add_missing("missing_field:health.last_observation_dates.BAMLH0A0HYM2")

    missing_families = health.get("missing_required_families") if health is not None else None
    live_families = health.get("live_families") if health is not None else None
    unresolved = health.get("unresolved_source_errors") if health is not None else None
    error_types = health.get("source_error_types") if health is not None else None
    lagging_map = health.get("lagging_live_observations_business_days") if health is not None else None
    for name, value, expected_type in (
        ("health.missing_required_families", missing_families, list),
        ("health.live_families", live_families, list),
        ("health.unresolved_source_errors", unresolved, list),
        ("health.source_error_types", error_types, dict),
        ("health.lagging_live_observations_business_days", lagging_map, dict),
    ):
        if value is None or not isinstance(value, expected_type):
            flags.add_missing(f"missing_field:{name}")

    credit_missing_family = "credit" in missing_families if isinstance(missing_families, list) else None
    credit_live = "credit" in live_families if isinstance(live_families, list) else None
    credit_error_key = "FRED:" + CREDIT_SERIES
    credit_source_error = error_types.get(credit_error_key) if isinstance(error_types, dict) else None
    credit_unresolved = credit_error_key in unresolved if isinstance(unresolved, list) else None
    if credit_missing_family is True:
        flags.add_degraded("credit_listed_missing_required_family")
    if credit_live is False:
        flags.add_degraded("credit_not_in_live_families_current_run")
    if credit_source_error is not None:
        flags.add_degraded(f"credit_source_error:{credit_error_key}={credit_source_error}")
    if credit_unresolved is True:
        flags.add_degraded("credit_unresolved_source_error")
    if credit_live is True and credit_unresolved is True:
        flags.add_degraded("credit_live_but_unresolved_error")
    if credit_live is True and credit_missing_family is True:
        flags.add_degraded("credit_live_but_missing_required_family")

    as_of_text = batch.get("as_of_utc")
    as_of = None
    if isinstance(as_of_text, str):
        try:
            as_of = datetime.fromisoformat(as_of_text)
        except ValueError:
            flags.add_missing("invalid_as_of_for_credit")
    age_days: int | None = None
    snapshot_age_days: int | None = None
    snapshot_business_days: int | None = None
    as_of_business_days: int | None = None
    health_lagging_business_days: int | None = None
    credit_has_lagging_record = isinstance(lagging_map, dict) and CREDIT_SERIES in lagging_map
    health_lagging_invalid = False
    snapshot_text = batch.get("latest_check_first_recorded_utc")
    snapshot_dt = None
    if isinstance(snapshot_text, str):
        try:
            snapshot_dt = datetime.fromisoformat(snapshot_text)
        except ValueError:
            flags.add_missing("invalid_evidence_snapshot_time_for_credit")
    if parsed_date is not None and snapshot_dt is not None:
        snapshot_age_days = (snapshot_dt.date() - parsed_date).days
        if snapshot_age_days < 0:
            flags.add_degraded("credit_observation_date_after_evidence_snapshot")
        else:
            try:
                snapshot_business_days = elapsed_business_days(parsed_date, snapshot_dt.date())
            except ValueError:
                snapshot_business_days = None
            if snapshot_business_days is not None and snapshot_business_days > CREDIT_BUSINESS_DAY_GRACE:
                flags.add_degraded(
                    f"credit_observation_older_than_{CREDIT_BUSINESS_DAY_GRACE}_business_days"
                )
        if snapshot_age_days > CREDIT_MAX_AGE_DAYS:
            flags.add_degraded(f"credit_observation_older_than_{CREDIT_MAX_AGE_DAYS}_days")

    if credit_has_lagging_record:
        raw_lagging = lagging_map.get(CREDIT_SERIES)
        if isinstance(raw_lagging, bool) or not isinstance(raw_lagging, int):
            health_lagging_invalid = True
            flags.add_degraded("invalid_health_lagging_live_observations_business_days:BAMLH0A0HYM2")
        else:
            health_lagging_business_days = raw_lagging
            if snapshot_business_days is not None and raw_lagging != snapshot_business_days:
                flags.add_degraded("health_lagging_business_days_mismatch")
            if raw_lagging > CREDIT_BUSINESS_DAY_GRACE or raw_lagging < 0:
                flags.add_degraded("credit_flagged_lagging_in_health")
            else:
                flags.add_degraded("credit_flagged_lagging_within_grace_contradiction")
    if health is not None and health.get("status") == "healthy" and credit_has_lagging_record:
        flags.add_degraded("healthy_with_lagging_credit_in_health")

    freshness = UNKNOWN
    if parsed_date is not None and as_of is not None:
        age_days = (as_of.date() - parsed_date).days
        if age_days < 0:
            flags.add_degraded("credit_observation_date_after_as_of")
        else:
            try:
                as_of_business_days = elapsed_business_days(parsed_date, as_of.date())
            except ValueError:
                as_of_business_days = None
            if as_of_business_days is not None and as_of_business_days > CREDIT_BUSINESS_DAY_GRACE:
                flags.add_degraded(
                    f"credit_observation_older_than_{CREDIT_BUSINESS_DAY_GRACE}_business_days_at_as_of"
                )
    elif parsed_date is not None and as_of is None:
        flags.add_missing("credit_as_of_time_unavailable")

    business_stale = (
        (snapshot_business_days is not None and snapshot_business_days > CREDIT_BUSINESS_DAY_GRACE)
        or (as_of_business_days is not None and as_of_business_days > CREDIT_BUSINESS_DAY_GRACE)
        or (health_lagging_business_days is not None
            and (health_lagging_business_days > CREDIT_BUSINESS_DAY_GRACE or health_lagging_business_days < 0))
    )
    if parsed_date is not None and as_of is not None and age_days is not None and age_days >= 0:
        if age_days > CREDIT_MAX_AGE_DAYS or (
            snapshot_age_days is not None and snapshot_age_days > CREDIT_MAX_AGE_DAYS
        ):
            flags.add_degraded(f"credit_observation_older_than_{CREDIT_MAX_AGE_DAYS}_days")
        if business_stale:
            freshness = "STALE"
        elif age_days > CREDIT_MAX_AGE_DAYS or (
            snapshot_age_days is not None and snapshot_age_days > CREDIT_MAX_AGE_DAYS
        ):
            freshness = "STALE"

    date_separation = batch.get("date_separation") if isinstance(batch.get("date_separation"), dict) else {}
    same_utc_date = date_separation.get("same_utc_date")

    batch_status = batch.get("status")
    if batch_status == DEGRADED:
        flags.add_degraded("batch_not_verified:DEGRADED")
    elif batch_status == UNKNOWN:
        flags.add_missing("batch_not_verified:UNKNOWN")

    # Only a complete, semantically consistent current-run observation recorded
    # in the same evidence snapshot day can be FRESH.
    current_run_evidence_ok = (
        batch_status == OK
        and observation_date is not None
        and in_health and in_check and in_feed
        and source_valid is True
        and credit_value_valid is True
        and same_utc_date is True
        and credit_live is True
        and credit_missing_family is False
        and credit_unresolved is False
        and credit_source_error is None
        and isinstance(error_types, dict)
        and isinstance(lagging_map, dict)
        and not credit_has_lagging_record
        and age_days is not None
        and 0 <= age_days <= CREDIT_MAX_AGE_DAYS
        and snapshot_age_days is not None
        and 0 <= snapshot_age_days <= CREDIT_MAX_AGE_DAYS
        and snapshot_business_days is not None
        and 0 <= snapshot_business_days <= CREDIT_BUSINESS_DAY_GRACE
        and as_of_business_days is not None
        and 0 <= as_of_business_days <= CREDIT_BUSINESS_DAY_GRACE
        and not business_stale
    )
    if current_run_evidence_ok:
        freshness = "FRESH"
        # Remove the non-fresh-cache reason only in this complete positive case.
        flags.degraded = [r for r in flags.degraded if r != "credit_absent_from_latest_check_observations"]
    elif age_days is not None and 0 <= age_days <= CREDIT_MAX_AGE_DAYS and not business_stale:
        freshness = UNKNOWN
        flags.add_missing("credit_freshness_unproven")
    elif age_days is not None and (age_days > CREDIT_MAX_AGE_DAYS or business_stale):
        freshness = "STALE"

    if batch_status != OK:
        freshness = UNKNOWN

    return {
        "status": flags.status,
        "series": CREDIT_SERIES,
        "observation_date": observation_date,
        "observation_date_sources": source_dates,
        "observation_value": credit_value_for_output,
        "observation_value_status": credit_value_status,
        "observation_value_valid": credit_value_valid,
        "observation_source": credit_source if isinstance(credit_source, str) else None,
        "observation_source_valid": source_valid,
        "freshness": freshness,
        "freshness_basis": "observation date, 3-business-day runtime grace, and health lagging diagnostics relative to evidence snapshot and evaluation as-of; heartbeat alone never refreshes credit",
        "age_days": age_days,
        "snapshot_age_days": snapshot_age_days,
        "max_age_days": CREDIT_MAX_AGE_DAYS,
        "business_day_grace": CREDIT_BUSINESS_DAY_GRACE,
        "snapshot_business_age_days": snapshot_business_days,
        "as_of_business_age_days": as_of_business_days,
        "health_lagging_record_present": credit_has_lagging_record,
        "health_lagging_business_days": health_lagging_business_days,
        "health_lagging_invalid": health_lagging_invalid,
        "as_of_utc": as_of_text,
        "evidence_snapshot_utc": snapshot_text,
        "date_separation_verified": same_utc_date is True,
        "in_latest_check": in_check,
        "in_health_cache": in_health,
        "in_chatgpt_feed": in_feed,
        "current_run_live": credit_live,
        "missing_required_family": credit_missing_family,
        "source_error": credit_source_error,
        "unresolved_source_error": credit_unresolved,
        "reasons": flags.reasons,
        "meaning": "BAMLH0A0HYM2 date/freshness only; cached dates, newer heartbeats, and VIX never substitute for a live current-run credit observation",
    }


def github_issue_link(
    link: Any, issue_number: Any
) -> tuple[str | None, int | None, str | None]:
    """Match bridge.py issue URL rule strictly: ASCII positive decimal issue number, no extras."""
    if not isinstance(link, str) or not link:
        return None, None, "issue_url_missing"
    if url_has_forbidden_characters(link):
        return None, None, "issue_url_forbidden_character"
    try:
        parsed = urlsplit(link)
    except ValueError:
        return None, None, "issue_url_unparseable"
    if parsed.scheme != "https" or parsed.netloc != "github.com":
        return None, None, "issue_url_wrong_host_or_scheme"
    if parsed.query or parsed.fragment:
        return None, None, "issue_url_query_or_fragment"
    prefix = "/" + PROJECT + "/issues/"
    if not parsed.path.startswith(prefix):
        return None, None, "issue_url_wrong_project_path"
    suffix = parsed.path[len(prefix):]
    if not re.fullmatch(r"[1-9][0-9]*", suffix):
        return None, None, "issue_url_number_not_positive_ascii_decimal"
    url_number = int(suffix)
    if (
        isinstance(issue_number, bool)
        or not isinstance(issue_number, int)
        or issue_number < 1
        or issue_number != url_number
    ):
        return link, None, "issue_number_does_not_match_url"
    return link, url_number, None


def build_candidate(
    feed: dict[str, Any] | None,
    outbox: dict[str, Any] | None,
    outbox_error: str | None,
    batch: dict[str, Any],
    parse_errors: dict[str, str],
) -> dict[str, Any]:
    flags = Findings()
    merge_input_errors(flags, parse_errors, ("feed",))
    count = feed.get("candidate_count") if feed is not None else None
    candidates = feed.get("candidates") if feed is not None else None
    if not isinstance(count, int) or isinstance(count, bool) or count < 0:
        flags.add_missing("missing_or_invalid_field:chatgpt_feed.candidate_count")
    if not isinstance(candidates, list):
        flags.add_missing("missing_field:chatgpt_feed.candidates")

    as_of_time: datetime | None = None
    hb_time: datetime | None = None
    if isinstance(batch.get("as_of_utc"), str):
        as_of_time, _ = parse_utc(batch.get("as_of_utc"), field="batch.as_of_utc")
    if isinstance(batch.get("heartbeat_recorded_at_utc"), str):
        hb_time, _ = parse_utc(batch.get("heartbeat_recorded_at_utc"), field="batch.heartbeat_recorded_at_utc")
    if as_of_time is None:
        flags.add_missing("candidate_evaluation_time_unavailable")

    def within_bridge_age(created: datetime | None) -> bool:
        return (
            created is not None
            and as_of_time is not None
            and timedelta(0) <= as_of_time - created <= timedelta(hours=BRIDGE_MAX_AGE_HOURS)
        )

    reported_ids: list[str] = []
    feed_records: dict[str, dict[str, Any]] = {}
    raw_declared_ack_count = 0
    if isinstance(candidates, list):
        for index, item in enumerate(candidates):
            path = f"chatgpt_feed.candidates[{index}]"
            if not isinstance(item, dict):
                flags.add_missing(f"invalid_field:{path}")
                continue
            candidate_id = item.get("candidate_id")
            if not isinstance(candidate_id, str) or not candidate_id:
                flags.add_missing(f"missing_field:{path}.candidate_id")
                continue
            if candidate_id in feed_records:
                flags.add_degraded(f"duplicate_feed_candidate_id:{candidate_id}")
            reported_ids.append(candidate_id)
            status = item.get("github_issue_status")
            if status == "acknowledged":
                raw_declared_ack_count += 1

            created_dt, created_error = parse_utc(
                item.get("created_at_utc"), field=f"{path}.created_at_utc"
            )
            if created_error:
                flags.add_missing(created_error)
            if created_dt is not None and hb_time is not None and created_dt > hb_time:
                flags.add_degraded(f"candidate_created_after_heartbeat:{candidate_id}")
            if created_dt is not None and as_of_time is not None:
                if created_dt > as_of_time:
                    flags.add_degraded(f"candidate_created_after_as_of:{candidate_id}")
                elif as_of_time - created_dt > timedelta(hours=BRIDGE_MAX_AGE_HOURS):
                    flags.add_degraded(f"candidate_older_than_{BRIDGE_MAX_AGE_HOURS}h:{candidate_id}")

            delivered_dt: datetime | None = None
            issue_url_valid: str | None = None
            issue_number_valid: int | None = None
            if status == "acknowledged":
                delivered_dt, delivered_error = parse_utc(
                    item.get("first_delivered_utc"), field=f"{path}.first_delivered_utc"
                )
                if delivered_error:
                    flags.add_missing(delivered_error)
                if created_dt is not None and delivered_dt is not None and delivered_dt < created_dt:
                    flags.add_degraded(f"candidate_delivery_before_creation:{candidate_id}")
                if delivered_dt is not None and hb_time is not None and delivered_dt > hb_time:
                    flags.add_degraded(f"candidate_delivered_after_heartbeat:{candidate_id}")
                if delivered_dt is not None and as_of_time is not None and delivered_dt > as_of_time:
                    flags.add_degraded(f"candidate_delivered_after_as_of:{candidate_id}")
                link, number, link_error = github_issue_link(
                    item.get("issue_url"), item.get("github_issue_number")
                )
                if link_error:
                    reason_prefix = (
                        "candidate_issue_number_mismatch" if link_error == "issue_number_does_not_match_url"
                        else "candidate_issue_url_invalid"
                    )
                    flags.add_degraded(f"{reason_prefix}:{candidate_id}:{link_error}")
                else:
                    issue_url_valid, issue_number_valid = link, number
            elif status == "pending":
                if item.get("first_delivered_utc") is not None:
                    flags.add_degraded(f"pending_candidate_has_delivery_timestamp:{candidate_id}")
                if item.get("issue_url") not in (None, "") or item.get("github_issue_number") not in (None, 0):
                    flags.add_degraded(f"pending_candidate_has_issue_link:{candidate_id}")
            else:
                flags.add_degraded(f"candidate_issue_status_invalid:{candidate_id}")

            evidence = item.get("evidence")
            evidence_fingerprint_valid: bool | None = None
            if evidence is None:
                evidence_fingerprint_valid = False
                flags.add_missing(f"candidate_evidence_missing:{candidate_id}")
            elif not isinstance(evidence, dict):
                evidence_fingerprint_valid = False
                flags.add_degraded(f"candidate_evidence_not_object:{candidate_id}")
            elif fingerprint_compact(evidence)[:20] != candidate_id:
                evidence_fingerprint_valid = False
                flags.add_degraded(f"candidate_evidence_fingerprint_mismatch:{candidate_id}")
            else:
                evidence_fingerprint_valid = True

            feed_records[candidate_id] = {
                "candidate_id": candidate_id,
                "status": status,
                "created_at_utc": utc_text(created_dt),
                "first_delivered_utc": utc_text(delivered_dt),
                "issue_url": issue_url_valid,
                "github_issue_number": issue_number_valid,
                "evidence_fingerprint_valid": evidence_fingerprint_valid,
                "evidence": evidence,
                "raw_issue_url": item.get("issue_url"),
                "raw_github_issue_number": item.get("github_issue_number"),
            }

    if isinstance(count, int) and not isinstance(count, bool) and isinstance(candidates, list):
        if count != len(candidates):
            flags.add_degraded("candidate_count_mismatch")

    outbox_summary: dict[str, Any] = {
        "present": outbox is not None,
        "parse_error": outbox_error,
        "pending_count": None,
        "delivered_count": None,
        "pending_ids": [],
        "delivered_ids": [],
        "outbox_only_ids": [],
        "multiple_stage_ids": [],
    }
    outbox_by_stage: dict[str, dict[str, dict[str, Any]]] = {"pending": {}, "delivered": {}}
    if outbox is not None:
        pending = outbox.get("pending")
        delivered = outbox.get("delivered")
        if not isinstance(pending, list):
            flags.add_missing("missing_field:outbox.pending")
            pending = None
        if not isinstance(delivered, list):
            flags.add_missing("missing_field:outbox.delivered")
            delivered = None
        if pending is not None and delivered is not None:
            for stage, rows in (("pending", pending), ("delivered", delivered)):
                for index, item in enumerate(rows):
                    path = f"outbox.{stage}[{index}]"
                    if not isinstance(item, dict):
                        flags.add_missing(f"invalid_field:{path}")
                        continue
                    # bridge.py reads outbox.id strictly; candidate_id is not an alias.
                    item_id = item.get("id")
                    if not isinstance(item_id, str) or not item_id:
                        flags.add_missing(f"missing_field:{path}.id")
                        if item.get("candidate_id") is not None:
                            flags.add_degraded(f"outbox_candidate_id_field_not_allowed:{path}")
                        continue
                    if item_id in outbox_by_stage[stage]:
                        flags.add_degraded(f"outbox_duplicate_candidate_id:{stage}:{item_id}")
                    created_dt, created_error = parse_utc(
                        item.get("created_at_utc"), field=f"{path}.created_at_utc"
                    )
                    if created_error:
                        flags.add_missing(created_error)
                    if created_dt is not None and hb_time is not None and created_dt > hb_time:
                        flags.add_degraded(f"outbox_candidate_created_after_heartbeat:{item_id}")
                    if created_dt is not None and as_of_time is not None and created_dt > as_of_time:
                        flags.add_degraded(f"outbox_candidate_created_after_as_of:{item_id}")
                    evidence = item.get("evidence")
                    evidence_fingerprint_valid: bool | None = None
                    if evidence is None:
                        evidence_fingerprint_valid = False
                        flags.add_missing(f"outbox_candidate_evidence_missing:{item_id}")
                    elif not isinstance(evidence, dict):
                        evidence_fingerprint_valid = False
                        flags.add_degraded(f"outbox_candidate_evidence_not_object:{item_id}")
                    elif fingerprint_compact(evidence)[:20] != item_id:
                        evidence_fingerprint_valid = False
                        flags.add_degraded(f"outbox_candidate_evidence_fingerprint_mismatch:{item_id}")
                    else:
                        evidence_fingerprint_valid = True
                    delivered_dt: datetime | None = None
                    issue_url_valid: str | None = None
                    issue_number_valid: int | None = None
                    if stage == "pending":
                        if item.get("delivered_at_utc") is not None:
                            flags.add_degraded(f"outbox_pending_candidate_has_delivered_at:{item_id}")
                        if item.get("issue_url") not in (None, "") or item.get("issue_number") not in (None, 0):
                            flags.add_degraded(f"outbox_pending_candidate_has_issue_link:{item_id}")
                        if evidence is None and (
                            "<!-- FCEWS-FP:" + item_id + " -->" not in str(item.get("body", ""))
                        ):
                            flags.add_degraded(
                                f"outbox_pending_candidate_missing_evidence_or_fingerprint_marker:{item_id}"
                            )
                    else:
                        delivered_dt, delivered_error = parse_utc(
                            item.get("delivered_at_utc"), field=f"{path}.delivered_at_utc"
                        )
                        if delivered_error:
                            flags.add_missing(delivered_error)
                        if created_dt is not None and delivered_dt is not None and delivered_dt < created_dt:
                            flags.add_degraded(f"outbox_candidate_delivery_before_creation:{item_id}")
                        if delivered_dt is not None and hb_time is not None and delivered_dt > hb_time:
                            flags.add_degraded(f"outbox_candidate_delivered_after_heartbeat:{item_id}")
                        if delivered_dt is not None and as_of_time is not None and delivered_dt > as_of_time:
                            flags.add_degraded(f"outbox_candidate_delivered_after_as_of:{item_id}")
                        link, number, link_error = github_issue_link(
                            item.get("issue_url"), item.get("issue_number")
                        )
                        if link_error:
                            reason_prefix = (
                                "outbox_issue_number_mismatch"
                                if link_error == "issue_number_does_not_match_url"
                                else "outbox_issue_url_invalid"
                            )
                            flags.add_degraded(f"{reason_prefix}:{item_id}:{link_error}")
                        else:
                            issue_url_valid, issue_number_valid = link, number
                    outbox_by_stage[stage][item_id] = {
                        "id": item_id,
                        "stage": stage,
                        "created_at_utc": utc_text(created_dt),
                        "delivered_at_utc": utc_text(delivered_dt),
                        "issue_url": issue_url_valid,
                        "issue_number": issue_number_valid,
                        "raw_issue_url": item.get("issue_url"),
                        "raw_issue_number": item.get("issue_number"),
                        "evidence_fingerprint_valid": evidence_fingerprint_valid,
                        "evidence": evidence,
                        "created_dt": created_dt,
                        "created_within_max_age": within_bridge_age(created_dt),
                    }
            pending_ids = sorted(outbox_by_stage["pending"])
            delivered_ids = sorted(outbox_by_stage["delivered"])
            multiple_stage_ids = sorted(set(pending_ids) & set(delivered_ids))
            if multiple_stage_ids:
                flags.add_degraded(
                    "outbox_candidate_in_multiple_stages:" + ",".join(multiple_stage_ids)
                )
            outbox_set = set(pending_ids) | set(delivered_ids)
            feed_set = set(reported_ids)
            missing_in_outbox = sorted(feed_set - outbox_set)
            if missing_in_outbox:
                flags.add_degraded("feed_candidate_missing_from_outbox:" + ",".join(missing_in_outbox))
            outbox_summary.update({
                "pending_count": len(pending),
                "delivered_count": len(delivered),
                "pending_ids": pending_ids,
                "delivered_ids": delivered_ids,
                "outbox_only_ids": sorted(outbox_set - feed_set),
                "multiple_stage_ids": multiple_stage_ids,
            })
            # Cross-check feed candidate claims against outbox stages/fields for both states.
            for cid, frec in feed_records.items():
                f_status = frec["status"]
                in_pending = cid in outbox_by_stage["pending"]
                in_delivered = cid in outbox_by_stage["delivered"]
                if f_status == "acknowledged":
                    if not in_delivered:
                        flags.add_degraded(f"acknowledged_candidate_not_delivered_in_outbox:{cid}")
                    elif in_pending:
                        flags.add_degraded(f"feed_outbox_candidate_stage_mismatch:{cid}")
                    if in_delivered:
                        orec = outbox_by_stage["delivered"][cid]
                        mismatches = []
                        if frec["created_at_utc"] != orec["created_at_utc"]:
                            mismatches.append("created_at_utc")
                        if frec["first_delivered_utc"] != orec["delivered_at_utc"]:
                            mismatches.append("delivered_at_utc")
                        if frec["raw_issue_url"] != orec["raw_issue_url"]:
                            mismatches.append("issue_url")
                        if frec["raw_github_issue_number"] != orec["raw_issue_number"]:
                            mismatches.append("issue_number")
                        if frec.get("evidence") != orec.get("evidence"):
                            mismatches.append("evidence")
                        if mismatches:
                            flags.add_degraded(
                                f"feed_outbox_candidate_fields_mismatch:{cid}:" + ",".join(mismatches)
                            )
                        if orec["created_dt"] is not None and as_of_time is not None and not orec["created_within_max_age"]:
                            if orec["created_dt"] <= as_of_time:
                                flags.add_degraded(f"outbox_candidate_older_than_{BRIDGE_MAX_AGE_HOURS}h:{cid}")
                elif f_status == "pending":
                    if in_delivered:
                        flags.add_degraded(f"feed_candidate_pending_but_outbox_delivered:{cid}")
                    if not in_pending and not in_delivered:
                        pass  # already covered by feed_candidate_missing_from_outbox
                    if in_pending:
                        orec = outbox_by_stage["pending"][cid]
                        mismatches = []
                        if frec["created_at_utc"] != orec["created_at_utc"]:
                            mismatches.append("created_at_utc")
                        if frec.get("evidence") != orec.get("evidence"):
                            mismatches.append("evidence")
                        if mismatches:
                            flags.add_degraded(
                                f"feed_outbox_candidate_fields_mismatch:{cid}:" + ",".join(mismatches)
                            )
                        if orec["created_dt"] is not None and as_of_time is not None and not orec["created_within_max_age"]:
                            if orec["created_dt"] <= as_of_time:
                                flags.add_degraded(f"outbox_candidate_older_than_{BRIDGE_MAX_AGE_HOURS}h:{cid}")
            # Bridge builds the feed from outbox; a recent valid outbox item absent
            # from the feed is a stage/feed inconsistency. Older outbox history is normal.
            for stage in ("pending", "delivered"):
                for oid, orec in outbox_by_stage[stage].items():
                    if oid in feed_records:
                        continue
                    if orec.get("created_within_max_age"):
                        flags.add_degraded(f"outbox_{stage}_candidate_missing_from_feed:{oid}")

            # One Issue URL/number cannot be confirmed for two distinct evidence IDs.
            link_usage: list[tuple[str, str, int]] = []
            for cid, frec in feed_records.items():
                if (
                    frec["status"] == "acknowledged"
                    and isinstance(frec["issue_url"], str)
                    and isinstance(frec["github_issue_number"], int)
                ):
                    link_usage.append((cid, frec["issue_url"], frec["github_issue_number"]))
            for oid, orec in outbox_by_stage["delivered"].items():
                if isinstance(orec["issue_url"], str) and isinstance(orec["issue_number"], int):
                    link_usage.append((oid, orec["issue_url"], orec["issue_number"]))
            url_to_ids: dict[str, set[str]] = {}
            number_to_ids: dict[int, set[str]] = {}
            for cid, url, number in link_usage:
                url_to_ids.setdefault(url, set()).add(cid)
                number_to_ids.setdefault(number, set()).add(cid)
            for url, ids in url_to_ids.items():
                if len(ids) > 1:
                    flags.add_degraded("duplicate_issue_url_across_candidates:" + ",".join(sorted(ids)))
            for number, ids in number_to_ids.items():
                if len(ids) > 1:
                    flags.add_degraded("duplicate_issue_number_across_candidates:" + ",".join(sorted(ids)))
    elif outbox_error and outbox_error != "missing_file":
        flags.add_missing(f"input:outbox:{outbox_error}")
    if outbox is None and reported_ids and outbox_error == "missing_file":
        flags.add_degraded("feed_candidates_present_without_outbox")

    batch_status = batch.get("status")
    if batch_status == DEGRADED:
        flags.add_degraded("batch_not_verified:DEGRADED")
    elif batch_status == UNKNOWN:
        flags.add_missing("batch_not_verified:UNKNOWN")

    reported_present: bool | None = None
    if isinstance(count, int) and not isinstance(count, bool) and isinstance(candidates, list) and count == len(candidates):
        reported_present = count > 0
    present = reported_present if batch_status == OK and flags.status == OK else None
    confirmed_acknowledged_ids = (
        sorted(cid for cid, rec in feed_records.items() if rec["status"] == "acknowledged")
        if batch_status == OK and flags.status == OK
        else []
    )
    confirmed_acknowledged_count = len(confirmed_acknowledged_ids)

    return {
        "status": flags.status,
        "present": present,
        "reported_present": reported_present,
        "reported_candidate_count": count if isinstance(count, int) and not isinstance(count, bool) else None,
        "reported_candidate_ids": reported_ids,
        "github_issue_acknowledged_count": confirmed_acknowledged_count,
        "confirmed_acknowledged_ids": confirmed_acknowledged_ids,
        "reported_acknowledged_count": raw_declared_ack_count,
        "outbox": outbox_summary,
        "batch_status": batch_status,
        "timing_basis": {
            "as_of_utc": batch.get("as_of_utc"),
            "heartbeat_recorded_at_utc": batch.get("heartbeat_recorded_at_utc"),
            "max_candidate_age_hours": BRIDGE_MAX_AGE_HOURS,
            "rules": "strict outbox.id (not candidate_id) and feed.candidate_id; evidence required and fingerprint must equal id; outbox/feed created_at must match and age <= 72h; created <= heartbeat/as_of; delivered >= created and <= heartbeat/as_of; pending/delivered stages and fields must match; acknowledged requires matching delivered outbox record, unique valid GitHub issue URL (positive ASCII decimal)/number and evidence; duplicate issue URL/number across IDs is not double-counted",
        },
        "reasons": flags.reasons,
        "meaning": "candidate presence only; an acknowledged GitHub Issue is not a user alert delivery; contradictory or missing evidence is never confirmed",
    }

def build_user_delivery(
    hb: dict[str, Any] | None,
    feed: dict[str, Any] | None,
    outbox: dict[str, Any] | None,
    candidate: dict[str, Any],
    batch: dict[str, Any],
) -> dict[str, Any]:
    reasons = ["no_explicit_user_delivery_receipt_field_in_inputs"]
    should_send = feed.get("should_send_user_notification") if feed is not None else None
    if not isinstance(should_send, bool):
        reasons.append("missing_field:chatgpt_feed.should_send_user_notification")
        should_send = None
    contract = feed.get("contract") if feed is not None else None
    no_writeback = contract.get("no_exactly_once_chatgpt_receipt_without_chatgpt_writeback") if isinstance(contract, dict) else None
    if no_writeback is True:
        reasons.append("contract_has_no_exactly_once_chatgpt_receipt_without_writeback")
    hb_stage_delivery = None
    if hb is not None and isinstance(hb.get("stage_outcomes"), dict):
        hb_stage_delivery = hb["stage_outcomes"].get("delivery")
    if hb_stage_delivery == "success":
        reasons.append("runner_delivery_step_success_is_not_user_delivery")
    if candidate.get("github_issue_acknowledged_count", 0) > 0:
        reasons.append("github_issue_acknowledged_is_not_user_delivery")
    elif candidate.get("reported_acknowledged_count", 0) > 0:
        reasons.append("unconfirmed_issue_acknowledgement_claim_is_not_user_delivery")
    if candidate.get("status") != OK:
        reasons.append(f"candidate_not_verified:{candidate.get('status')}")

    issue_ids: list[str] = []
    delivered_rows = outbox.get("delivered") if isinstance(outbox, dict) else None
    if isinstance(delivered_rows, list):
        for item in delivered_rows:
            if isinstance(item, dict):
                item_id = item.get("id") or item.get("candidate_id")
                if isinstance(item_id, str) and item_id:
                    issue_ids.append(item_id)
    reasons.append("outbox_tracks_github_candidate_issue_delivery_only")
    reasons.append("filesystem_mtime_is_not_delivery_evidence")
    if batch.get("status") != OK:
        reasons.append(f"batch_not_verified:{batch.get('status')}")
    if should_send is False:
        reasons.append("user_notification_not_requested_by_feed_field")

    return {
        "status": UNKNOWN,
        "delivered": None,
        "delivery_proven": False,
        "user_delivery_evidence": [],
        "user_notification_requested": should_send,
        "silent_by_contract_field": should_send is False,
        "candidate_issue_delivery": {
            "outbox_delivered_count": len(delivered_rows) if isinstance(delivered_rows, list) else None,
            "outbox_delivered_ids": sorted(set(issue_ids)),
            "confirmed_issue_delivery_count": candidate.get("github_issue_acknowledged_count", 0),
            "consistent_with_feed_candidate_check": candidate.get("status") == OK,
            "meaning": "GitHub candidate Issue delivery evidence only; never proof that a user received an alert",
        },
        "runner_delivery_step": hb_stage_delivery,
        "transport": feed.get("transport") if feed is not None else None,
        "reasons": reasons,
    }


def overall_status(runner: dict[str, Any], batch: dict[str, Any], credit: dict[str, Any],
                   candidate: dict[str, Any], delivery: dict[str, Any]) -> tuple[str, list[str]]:
    statuses = {
        "batch": batch.get("status"),
        "runner": runner.get("status"),
        "credit": credit.get("status"),
        "candidate": candidate.get("status"),
        "user_delivery": delivery.get("status"),
    }
    degraded = any(status == DEGRADED for status in statuses.values()) or runner.get("conclusion") in {"FAILED", "INCOMPLETE"}
    unknown = any(status == UNKNOWN for status in statuses.values())
    status = DEGRADED if degraded else (UNKNOWN if unknown else OK)
    reasons: list[str] = []
    if runner.get("conclusion") not in {None, "GREEN"}:
        reasons.append(f"runner.conclusion={runner.get('conclusion')}")
    for name, section_status in statuses.items():
        if section_status != OK:
            reasons.append(f"{name}.status={section_status}")
    return status, reasons


def verify(input_dir: Path, explicit_as_of: datetime | None = None) -> dict[str, Any]:
    loaded: dict[str, dict[str, Any] | None] = {}
    parse_errors: dict[str, str] = {}
    for key, filename in REQUIRED_FILES + OPTIONAL_FILES:
        path = input_dir / filename
        value, error = read_json_object(path)
        if key == "outbox" and error == "missing_file":
            loaded[key] = None
            parse_errors[key] = error
            continue
        loaded[key] = value
        if error:
            parse_errors[key] = error

    hb = loaded.get("heartbeat")
    health = loaded.get("health")
    check = loaded.get("check")
    feed = loaded.get("feed")
    outbox = loaded.get("outbox")

    provenance = build_provenance(loaded, parse_errors)
    batch, as_of = build_batch(hb, health, check, feed, parse_errors, explicit_as_of)
    runner = build_runner(hb, parse_errors)
    credit = build_credit(health, check, feed, batch, parse_errors)
    candidate = build_candidate(feed, outbox, parse_errors.get("outbox"), batch, parse_errors)
    delivery = build_user_delivery(hb, feed, outbox, candidate, batch)
    overall, overall_reasons = overall_status(runner, batch, credit, candidate, delivery)

    return {
        "schema": SCHEMA,
        "verifier_revision": VERIFIER_REVISION,
        "read_only": True,
        "network_used": False,
        "filesystem_mtime_used": False,
        "input_dir_label": input_dir.name,
        "inputs": {
            "heartbeat": "poll_heartbeat.json",
            "health": "health.json",
            "latest_check": "latest_check.json",
            "chatgpt_feed": "chatgpt_feed.json",
            "outbox_optional": "outbox.json",
        },
        "input_parse_errors": parse_errors,
        "provenance": provenance,
        "overall_status": overall,
        "overall_reasons": overall_reasons,
        "batch_verification": batch,
        "runner": runner,
        "credit": credit,
        "candidate": candidate,
        "user_delivery": delivery,
        "proxy_rejections": [
            "runner_step_success_is_not_data_freshness_or_user_delivery",
            "github_issue_acknowledgement_is_not_user_delivery",
            "cached_observation_date_is_not_current_run_freshness",
            "newer_heartbeat_does_not_refresh_an_older_evidence_snapshot",
            "vix_is_not_credit_evidence",
            "filesystem_mtime_is_not_freshness_or_delivery",
            "self_declared_hash_fields_are_not_verified_without_recomputation",
            "run_id_presence_is_not_cross_file_execution_proof",
            "outbox_pending_or_feed_ack_claims_are_not_confirmed_without_timing_and_stage_consistency",
            "feed_outbox_generator_mismatch_is_not_confirmed_candidate",
            "duplicate_issue_url_or_number_is_not_double_counted",
            "invalid_heartbeat_identity_is_not_green",
            "feed_technical_severity_must_match_latest_check_severity",
            "huge_json_integer_credit_value_overflow_is_degraded",
        ],
        "limitations": [
            "Same batch requires equal evidence_sha256, recomputed latest_check stable-snapshot SHA-256, recomputed chatgpt_feed payload SHA-256, matching latest_check.severity and chatgpt_feed.current_technical_severity (not persisted_regime_severity), and the same UTC date for heartbeat.recorded_at_utc and latest_check.first_recorded_utc; cross-day or missing snapshot dates are not FRESH.",
            "health.json has no batch id or timestamp and chatgpt_feed.json has no snapshot timestamp; they are paired only by semantic consistency and evidence_sha256 with latest_check.",
            "No file crosses a run_id with heartbeat; matching fields prove evidence compatibility, not that all files came from one execution.",
            "Credit freshness is anchored to latest_check evidence snapshot date, evaluation time, the runtime 3-business-day grace rule, and health.lagging_live_observations_business_days; BAMLH0A0HYM2 must have a finite numeric value (huge JSON integer float overflow degrades) from its official FRED HTTPS series source on the exact path and default/443 port with no controls or userinfo, never VIX.",
            "Success clocks are checked against heartbeat.py completed/natural-first-attempt rules and validate trigger enum, numeric run_id, positive run_attempt, natural_schedule_only/attempt, and scheduled-success <= any-success; failed/retry receipts may retain historical clocks.",
            "Candidate existence and acknowledgement require strict outbox.id/feed.candidate_id, evidence and recomputable ID, matching feed/outbox created/delivered timing and stage, 72h age, unique valid ASCII-decimal GitHub issue URL/number, and duplicate issue URL/number are not double-counted; raw declared counts are reported separately.",
            "No ChatGPT user-delivery receipt field exists in these inputs; user delivery stays UNKNOWN.",
            "As-of defaults to heartbeat.recorded_at_utc; pass --as-of for an explicit evaluation time.",
            "Synthetic-marked inputs are classified as non-production; unmarked inputs are not automatically attested as production.",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Read-only verifier for heartbeat/health/latest_check/chatgpt_feed receipts."
    )
    parser.add_argument("--input-dir", required=True, type=Path, help="directory containing the JSON receipt files")
    parser.add_argument("--as-of", default=None, help="optional timezone-aware ISO-8601 evaluation time")
    args = parser.parse_args(argv)
    if not args.input_dir.is_dir():
        parser.error("--input-dir must be an existing directory")
    explicit_as_of = None
    if args.as_of is not None:
        explicit_as_of, error = parse_utc(args.as_of, field="--as-of")
        if error:
            parser.error(error)
    result = verify(args.input_dir, explicit_as_of=explicit_as_of)
    print(json.dumps(result, indent=2, sort_keys=True, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())