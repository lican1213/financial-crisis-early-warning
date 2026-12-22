"""Tests for the read-only P6/P9 poll receipt verifier (stdlib only).

All fixtures are minimal, explicitly marked SYNTHETIC NON-PRODUCTION documents
built in temporary directories. Real public 2026-12-16/2026-12-22 receipts are
replayed read-only in the delivery logs, never copied into this test bundle.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "verify_poll_receipt_p6.py"
FILES = ("poll_heartbeat.json", "health.json", "latest_check.json", "chatgpt_feed.json", "outbox.json")
SYNTHETIC_KEY = "_SYNTHETIC_NOT_PRODUCTION"
SYNTHETIC_LABEL = "P9 SYNTHETIC COUNTEREXAMPLE — NOT PRODUCTION"
STABLE_FIELDS = (
    "status", "severity", "present_families", "critical_families",
    "confirming_families", "confirmation_date", "confirmation_evidence",
    "confirmation_matches", "source_errors", "observations",
)
HB_TIME = "2026-12-17T01:45:00+00:00"
CHECK_TIME = "2026-12-17T01:35:00+00:00"
CREDIT_DATE = "2026-12-16"
ISSUE_URL = "https://github.com/lican1213/financial-crisis-early-warning/issues/999999"
ISSUE_NUMBER = 999999


def compact_fingerprint(value) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def snapshot_sha(check: dict) -> str:
    return compact_fingerprint({key: check.get(key) for key in STABLE_FIELDS})


def feed_fingerprint(feed: dict) -> str:
    payload = {key: value for key, value in feed.items() if key != "fingerprint_sha256"}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def seal_docs(docs: dict) -> dict:
    check = docs["latest_check.json"]
    check["evidence_sha256"] = snapshot_sha(check)
    hb = docs["poll_heartbeat.json"]
    hb["evidence_sha256"] = check["evidence_sha256"]
    feed = docs["chatgpt_feed.json"]
    feed["latest_evidence_sha256"] = check["evidence_sha256"]
    feed["fingerprint_sha256"] = feed_fingerprint(feed)
    return docs


def write_fixture(
    directory: Path,
    docs: dict,
    label: str,
    *,
    reseal: bool = True,
    mark_feed: bool = True,
) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    copied = copy.deepcopy(docs)
    for name, value in copied.items():
        if name == "chatgpt_feed.json" and not mark_feed:
            continue
        value[SYNTHETIC_KEY] = f"{SYNTHETIC_LABEL}: {label}"
    if reseal:
        seal_docs(copied)
    for name, value in copied.items():
        (directory / name).write_text(
            json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    return directory


def minimal_docs() -> dict:
    hb = {
        "recorded_at_utc": HB_TIME,
        "trigger": "schedule",
        "run_id": "99990000001",
        "run_attempt": "1",
        "natural_schedule_only": True,
        "natural_schedule_attempt": True,
        "stage_outcomes": {
            "collect": "success", "persist": "success", "bridge": "success", "delivery": "success",
        },
        "evidence_stages_completed": True,
        "full_poll_completed": True,
        "monitor_health": "healthy",
        "evidence_sha256": "0" * 64,
        "last_successful_poll_utc": HB_TIME,
        "last_successful_scheduled_poll_utc": HB_TIME,
        "operational_only": True,
        "authorizes_notification": False,
    }
    health = {
        "status": "healthy",
        "present_families": ["credit"],
        "live_families": ["credit"],
        "missing_required_families": [],
        "source_error_types": {},
        "unresolved_source_errors": [],
        "recovered_source_errors": [],
        "lagging_live_observations_business_days": {},
        "last_observation_dates": {"BAMLH0A0HYM2": CREDIT_DATE},
        "last_successful_data": True,
    }
    check = {
        "evidence_sha256": "0" * 64,
        "first_recorded_utc": CHECK_TIME,
        "alert_candidate": False,
        "status": "healthy",
        "severity": "unknown",
        "present_families": ["credit"],
        "critical_families": [],
        "confirming_families": [],
        "confirmation_date": None,
        "confirmation_evidence": {},
        "confirmation_matches": {},
        "source_errors": {},
        "observations": {
            "BAMLH0A0HYM2": {
                "date": CREDIT_DATE,
                "value": 3.57,
                "source": "https://fred.stlouisfed.org/series/BAMLH0A0HYM2",
            }
        },
    }
    feed = {
        "latest_evidence_sha256": "0" * 64,
        "fingerprint_sha256": "0" * 64,
        "monitor_health": "healthy",
        "current_technical_severity": "unknown",
        "last_evidence_observation_dates": {"BAMLH0A0HYM2": CREDIT_DATE},
        "candidate_count": 0,
        "candidates": [],
        "should_send_user_notification": False,
        "contract": {"no_exactly_once_chatgpt_receipt_without_chatgpt_writeback": True},
        "transport": "ChatGPT_hourly_poll_not_GitHub_webhook",
    }
    return {
        "poll_heartbeat.json": hb,
        "health.json": health,
        "latest_check.json": check,
        "chatgpt_feed.json": feed,
        "outbox.json": {"pending": [], "delivered": []},
    }


def green_docs() -> dict:
    docs = minimal_docs()
    evidence = {
        "reasons": ["SYNTHETIC_P8_TEST_ONLY"],
        "family_days": [["credit", CREDIT_DATE, 3.57]],
        "events": [],
        "reviewed_event_evidence": [],
        "confirmation_date": None,
        "confirmation_evidence": {},
        "confirmation_matches": {},
        "newly_confirmed_families": [],
        "baseline": "SYNTHETIC",
    }
    candidate_id = compact_fingerprint(evidence)[:20]
    docs["chatgpt_feed.json"].update({
        "candidate_count": 1,
        "candidates": [{
            "candidate_id": candidate_id,
            "created_at_utc": "2026-12-17T01:40:00+00:00",
            "issue_url": ISSUE_URL,
            "github_issue_number": ISSUE_NUMBER,
            "first_delivered_utc": "2026-12-17T01:44:00+00:00",
            "github_issue_status": "acknowledged",
            "review_state": "needs_independent_primary_verification",
            "user_alert_authorized": False,
            "evidence": evidence,
        }],
    })
    docs["outbox.json"] = {
        "pending": [],
        "delivered": [{
            "id": candidate_id,
            "issue_number": ISSUE_NUMBER,
            "created_at_utc": "2026-12-17T01:40:00+00:00",
            "issue_url": ISSUE_URL,
            "delivered_at_utc": "2026-12-17T01:44:00+00:00",
            "evidence": evidence,
        }],
    }
    return seal_docs(docs)


def next_day_green_docs() -> dict:
    docs = green_docs()
    docs["poll_heartbeat.json"].update({
        "recorded_at_utc": "2026-12-18T01:45:00+00:00",
        "last_successful_poll_utc": "2026-12-18T01:45:00+00:00",
        "last_successful_scheduled_poll_utc": "2026-12-18T01:45:00+00:00",
    })
    return seal_docs(docs)


def vix_recovered_credit_missing_docs() -> dict:
    docs = minimal_docs()
    old_success = "2026-12-10T09:58:36+00:00"
    docs["poll_heartbeat.json"].update({
        "recorded_at_utc": "2026-12-16T06:34:20+00:00",
        "run_id": "99990000116",
        "stage_outcomes": {
            "collect": "failure", "persist": "success", "bridge": "success", "delivery": "success",
        },
        "evidence_stages_completed": False,
        "full_poll_completed": False,
        "monitor_health": "degraded",
        "last_successful_poll_utc": old_success,
        "last_successful_scheduled_poll_utc": old_success,
    })
    error_types = {"FRED:BAMLH0A0HYM2": "TimeoutError"}
    docs["health.json"].update({
        "status": "degraded",
        "present_families": ["volatility"],
        "live_families": ["volatility"],
        "missing_required_families": ["credit", "funding", "system"],
        "source_error_types": error_types,
        "unresolved_source_errors": ["FRED:BAMLH0A0HYM2"],
        "recovered_source_errors": [],
        "lagging_live_observations_business_days": {},
        "last_observation_dates": {
            "BAMLH0A0HYM2": "2026-12-08",
            "VIXCLS": "2026-12-15",
        },
        "last_successful_data": False,
    })
    docs["latest_check.json"].update({
        "first_recorded_utc": "2026-12-16T06:30:00+00:00",
        "status": "degraded",
        "present_families": ["volatility"],
        "source_errors": error_types,
        "observations": {
            "VIXCLS": {
                "date": "2026-12-15",
                "value": 25.4,
                "source": "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv",
            }
        },
    })
    docs["chatgpt_feed.json"].update({
        "monitor_health": "degraded",
        "last_evidence_observation_dates": {"VIXCLS": "2026-12-15"},
        "candidate_count": 0,
        "candidates": [],
    })
    docs["outbox.json"] = {"pending": [], "delivered": []}
    return seal_docs(docs)


def stale_credit_1222_docs() -> dict:
    """Synthetic 2026-12-22 receipt with credit observation date 2026-12-15 (5 business days old)."""
    docs = minimal_docs()
    hb = "2026-12-22T17:14:41.577865+00:00"
    check_time = "2026-12-22T16:48:05.159186+00:00"
    docs["poll_heartbeat.json"].update({
        "recorded_at_utc": hb,
        "run_id": "99990000222",
        "monitor_health": "partial",
        "last_successful_poll_utc": hb,
        "last_successful_scheduled_poll_utc": hb,
    })
    docs["health.json"].update({
        "status": "partial",
        "lagging_live_observations_business_days": {"BAMLH0A0HYM2": 5},
        "last_observation_dates": {"BAMLH0A0HYM2": "2026-12-15"},
    })
    docs["latest_check.json"].update({
        "first_recorded_utc": check_time,
        "status": "partial",
        "severity": "unknown",
        "observations": {
            "BAMLH0A0HYM2": {
                "date": "2026-12-15",
                "value": 3.57,
                "source": "https://fred.stlouisfed.org/series/BAMLH0A0HYM2",
            }
        },
    })
    docs["chatgpt_feed.json"].update({
        "monitor_health": "partial",
        "last_evidence_observation_dates": {"BAMLH0A0HYM2": "2026-12-15"},
    })
    return seal_docs(docs)


def pending_docs() -> dict:
    docs = minimal_docs()
    evidence = {
        "reasons": ["SYNTHETIC_P9_PENDING_TEST_ONLY"],
        "family_days": [["credit", CREDIT_DATE, 3.57]],
        "events": [],
        "reviewed_event_evidence": [],
        "confirmation_date": None,
        "confirmation_evidence": {},
        "confirmation_matches": {},
        "newly_confirmed_families": [],
        "baseline": "SYNTHETIC",
    }
    candidate_id = compact_fingerprint(evidence)[:20]
    docs["chatgpt_feed.json"].update({
        "candidate_count": 1,
        "candidates": [{
            "candidate_id": candidate_id,
            "created_at_utc": "2026-12-17T01:40:00+00:00",
            "issue_url": None,
            "github_issue_number": None,
            "first_delivered_utc": None,
            "github_issue_status": "pending",
            "review_state": "needs_independent_primary_verification",
            "user_alert_authorized": False,
            "evidence": evidence,
        }],
    })
    docs["outbox.json"] = {
        "pending": [{
            "id": candidate_id,
            "created_at_utc": "2026-12-17T01:40:00+00:00",
            "evidence": evidence,
            "title": "SYNTHETIC P9 PENDING CANDIDATE",
            "body": "Synthetic pending body.\n\n<!-- FCEWS-FP:" + candidate_id + " -->\n",
        }],
        "delivered": [],
    }
    return seal_docs(docs)


def failed_clock_docs(poll_value, scheduled_value) -> dict:
    docs = minimal_docs()
    docs["poll_heartbeat.json"].update({
        "recorded_at_utc": "2026-12-22T17:14:00+00:00",
        "run_id": "99990000222",
        "stage_outcomes": {
            "collect": "failure", "persist": "success", "bridge": "success", "delivery": "success",
        },
        "evidence_stages_completed": False,
        "full_poll_completed": False,
        "monitor_health": "degraded",
        "last_successful_poll_utc": poll_value,
        "last_successful_scheduled_poll_utc": scheduled_value,
    })
    docs["health.json"].update({"status": "degraded", "last_successful_data": False})
    docs["latest_check.json"].update({
        "status": "degraded", "first_recorded_utc": "2026-12-22T16:48:00+00:00",
    })
    docs["chatgpt_feed.json"].update({"monitor_health": "degraded"})
    return seal_docs(docs)


def rerun_docs(attempt: str = "2", trigger: str = "schedule") -> dict:
    docs = green_docs()
    docs["poll_heartbeat.json"].update({
        "trigger": trigger,
        "run_attempt": attempt,
        "natural_schedule_attempt": False,
        "recorded_at_utc": "2026-12-17T02:45:00+00:00",
        "last_successful_poll_utc": "2026-12-17T02:45:00+00:00",
        "last_successful_scheduled_poll_utc": "2026-12-17T01:45:00+00:00",
    })
    return seal_docs(docs)


class PollReceiptVerifierP9Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmp_path = Path(self.tmp.name)

    def run_tool(self, input_dir: Path, *extra: str) -> dict:
        completed = subprocess.run(
            [sys.executable, str(TOOL), "--input-dir", str(input_dir), *extra],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=True,
        )
        self.assertEqual(completed.stderr, "")
        return json.loads(completed.stdout)

    def test_p8_green_same_batch_recomputes_fingerprints_and_issue_ack_is_not_delivery(self) -> None:
        docs = green_docs()
        path = write_fixture(self.tmp_path / "green", docs, "green")
        result = self.run_tool(path)
        self.assertTrue(result["read_only"])
        self.assertFalse(result["network_used"])
        self.assertFalse(result["filesystem_mtime_used"])
        self.assertEqual(result["verifier_revision"], "p9-20261223")
        self.assertTrue(result["provenance"]["synthetic"])
        self.assertFalse(result["provenance"]["counts_as_production"])
        self.assertEqual(result["provenance"]["classification"], "SYNTHETIC_NON_PRODUCTION")

        batch = result["batch_verification"]
        self.assertEqual(batch["status"], "OK")
        self.assertEqual(batch["fingerprints"]["latest_check"]["status"], "OK")
        self.assertEqual(batch["fingerprints"]["chatgpt_feed"]["status"], "OK")
        self.assertEqual(batch["pairing_proof_level"], "EVIDENCE_COMPATIBLE_NOT_EXECUTION_PROOF")
        self.assertEqual(batch["limit"], "CROSS_FILE_RUN_ID_PROOF_UNAVAILABLE")
        self.assertEqual(batch["heartbeat_success_clocks"]["status"], "OK")

        runner = result["runner"]
        self.assertEqual(runner["status"], "OK")
        self.assertEqual(runner["conclusion"], "GREEN")
        self.assertTrue(runner["operational_green"])
        self.assertEqual(runner["success_clock_consistency"]["status"], "OK")
        self.assertIn("run_id", runner["proof_scope"])

        credit = result["credit"]
        self.assertEqual(credit["status"], "OK")
        self.assertEqual(credit["freshness"], "FRESH")
        self.assertEqual(credit["observation_date"], "2026-12-16")
        self.assertEqual(credit["observation_value"], 3.57)
        self.assertEqual(credit["observation_value_status"], "ok")
        self.assertTrue(credit["observation_value_valid"])
        self.assertEqual(credit["snapshot_business_age_days"], 1)
        self.assertEqual(credit["as_of_business_age_days"], 1)
        self.assertEqual(credit["business_day_grace"], 3)
        self.assertTrue(credit["observation_source_valid"])

        candidate_id = docs["chatgpt_feed.json"]["candidates"][0]["candidate_id"]
        candidate = result["candidate"]
        self.assertEqual(candidate["status"], "OK")
        self.assertTrue(candidate["present"])
        self.assertEqual(candidate["reported_candidate_count"], 1)
        self.assertEqual(candidate["github_issue_acknowledged_count"], 1)
        self.assertEqual(candidate["reported_acknowledged_count"], 1)
        self.assertEqual(candidate["confirmed_acknowledged_ids"], [candidate_id])

        delivery = result["user_delivery"]
        self.assertEqual(delivery["status"], "UNKNOWN")
        self.assertIsNone(delivery["delivered"])
        self.assertFalse(delivery["delivery_proven"])
        self.assertEqual(delivery["user_delivery_evidence"], [])
        self.assertEqual(delivery["candidate_issue_delivery"]["outbox_delivered_count"], 1)
        self.assertEqual(delivery["candidate_issue_delivery"]["outbox_delivered_ids"], [candidate_id])
        self.assertEqual(delivery["candidate_issue_delivery"]["confirmed_issue_delivery_count"], 1)
        self.assertIn("runner_delivery_step_success_is_not_user_delivery", delivery["reasons"])
        self.assertIn("github_issue_acknowledged_is_not_user_delivery", delivery["reasons"])
        self.assertIn("no_explicit_user_delivery_receipt_field_in_inputs", delivery["reasons"])
        self.assertEqual(result["overall_status"], "UNKNOWN")

    def test_p7_different_batch_is_degraded_and_non_production(self) -> None:
        docs = green_docs()
        docs["poll_heartbeat.json"]["evidence_sha256"] = "f" * 64
        path = write_fixture(self.tmp_path / "different_batch", docs, "different_batch", reseal=False, mark_feed=False)
        result = self.run_tool(path)
        batch = result["batch_verification"]
        self.assertEqual(batch["status"], "DEGRADED")
        self.assertIsNone(batch["paired_evidence_sha256"])
        self.assertTrue(batch["mixed_batch_possible"])
        self.assertIn("evidence_sha256_mismatch", batch["reasons"])
        self.assertEqual(result["credit"]["status"], "DEGRADED")
        self.assertEqual(result["credit"]["freshness"], "UNKNOWN")
        self.assertIn("batch_not_verified:DEGRADED", result["credit"]["reasons"])
        self.assertEqual(result["candidate"]["status"], "DEGRADED")
        self.assertIsNone(result["candidate"]["present"])
        self.assertEqual(result["candidate"]["github_issue_acknowledged_count"], 0)
        self.assertEqual(result["candidate"]["reported_acknowledged_count"], 1)
        self.assertEqual(result["overall_status"], "DEGRADED")

    def test_p8_latest_check_evidence_fingerprint_mismatch_blocks_fresh(self) -> None:
        docs = green_docs()
        docs["latest_check.json"]["observations"]["BAMLH0A0HYM2"]["value"] = 19.99
        path = write_fixture(self.tmp_path / "value_tamper", docs, "value_tamper", reseal=False, mark_feed=False)
        result = self.run_tool(path)
        batch = result["batch_verification"]
        self.assertEqual(batch["status"], "DEGRADED")
        self.assertIn("latest_check_evidence_fingerprint_mismatch", batch["reasons"])
        self.assertEqual(batch["fingerprints"]["latest_check"]["status"], "MISMATCH")
        self.assertEqual(batch["fingerprints"]["chatgpt_feed"]["status"], "OK")
        self.assertEqual(result["credit"]["status"], "DEGRADED")
        self.assertEqual(result["credit"]["freshness"], "UNKNOWN")
        self.assertEqual(result["candidate"]["status"], "DEGRADED")
        self.assertIsNone(result["candidate"]["present"])
        self.assertEqual(result["candidate"]["github_issue_acknowledged_count"], 0)
        self.assertEqual(result["overall_status"], "DEGRADED")

    def test_p8_chatgpt_feed_fingerprint_mismatch_is_degraded(self) -> None:
        docs = green_docs()
        docs["chatgpt_feed.json"]["fingerprint_sha256"] = "0" * 64
        path = write_fixture(self.tmp_path / "feed_tamper", docs, "feed_tamper", reseal=False, mark_feed=False)
        result = self.run_tool(path)
        batch = result["batch_verification"]
        self.assertEqual(batch["status"], "DEGRADED")
        self.assertIn("chatgpt_feed_fingerprint_mismatch", batch["reasons"])
        self.assertEqual(batch["fingerprints"]["latest_check"]["status"], "OK")
        self.assertEqual(batch["fingerprints"]["chatgpt_feed"]["status"], "MISMATCH")
        self.assertEqual(result["credit"]["freshness"], "UNKNOWN")
        self.assertEqual(result["candidate"]["status"], "DEGRADED")
        self.assertIsNone(result["candidate"]["present"])
        self.assertEqual(result["overall_status"], "DEGRADED")

    def test_p8_credit_value_missing_or_non_numeric_or_non_finite_never_fresh(self) -> None:
        cases = {
            "missing": (None, "remove", "missing_field:latest_check.observations.BAMLH0A0HYM2.value", "UNKNOWN"),
            "non_numeric": (None, "unavailable", "credit_observation_value_non_numeric", "DEGRADED"),
            "non_finite": (None, float("inf"), "credit_observation_value_non_finite", "DEGRADED"),
        }
        for name, (_, value, reason, expected_status) in cases.items():
            with self.subTest(name=name):
                docs = green_docs()
                if value == "remove":
                    del docs["latest_check.json"]["observations"]["BAMLH0A0HYM2"]["value"]
                else:
                    docs["latest_check.json"]["observations"]["BAMLH0A0HYM2"]["value"] = value
                path = write_fixture(self.tmp_path / f"credit_value_{name}", docs, f"credit_value_{name}", reseal=True)
                result = self.run_tool(path)
                credit = result["credit"]
                self.assertEqual(result["batch_verification"]["status"], "OK")
                self.assertEqual(credit["status"], expected_status)
                self.assertNotEqual(credit["freshness"], "FRESH")
                self.assertEqual(credit["freshness"], "UNKNOWN")
                self.assertIn(reason, credit["reasons"])
                self.assertIn("credit_freshness_unproven", credit["reasons"])
                self.assertIsNot(credit["observation_value_valid"], True)
                self.assertEqual(result["overall_status"], expected_status)

    def test_p8_stale_credit_same_day_health_lagging_prevents_fresh(self) -> None:
        docs = stale_credit_1222_docs()
        path = write_fixture(self.tmp_path / "stale_credit_1222", docs, "stale_credit_1222", reseal=True)
        result = self.run_tool(path)
        self.assertEqual(result["batch_verification"]["status"], "OK")
        credit = result["credit"]
        self.assertEqual(credit["observation_date"], "2026-12-15")
        self.assertEqual(credit["age_days"], 7)
        self.assertEqual(credit["snapshot_age_days"], 7)
        self.assertEqual(credit["snapshot_business_age_days"], 5)
        self.assertEqual(credit["as_of_business_age_days"], 5)
        self.assertEqual(credit["business_day_grace"], 3)
        self.assertTrue(credit["health_lagging_record_present"])
        self.assertEqual(credit["health_lagging_business_days"], 5)
        self.assertEqual(credit["status"], "DEGRADED")
        self.assertEqual(credit["freshness"], "STALE")
        self.assertIn("credit_observation_older_than_3_business_days", credit["reasons"])
        self.assertIn("credit_flagged_lagging_in_health", credit["reasons"])
        self.assertEqual(result["overall_status"], "DEGRADED")

    def test_p8_health_lagging_map_missing_or_contradictory_prevents_fresh(self) -> None:
        for name in ("missing_map", "missing_credit_key", "contradictory_value", "healthy_with_lagging"):
            with self.subTest(name=name):
                docs = stale_credit_1222_docs()
                if name == "missing_map":
                    del docs["health.json"]["lagging_live_observations_business_days"]
                elif name == "missing_credit_key":
                    docs["health.json"]["lagging_live_observations_business_days"] = {}
                elif name == "contradictory_value":
                    docs["health.json"]["lagging_live_observations_business_days"]["BAMLH0A0HYM2"] = 4
                else:
                    docs["health.json"]["status"] = "healthy"
                    docs["poll_heartbeat.json"]["monitor_health"] = "healthy"
                    docs["latest_check.json"]["status"] = "healthy"
                    docs["chatgpt_feed.json"]["monitor_health"] = "healthy"
                path = write_fixture(self.tmp_path / f"lag_{name}", docs, f"lag_{name}", reseal=True)
                result = self.run_tool(path)
                credit = result["credit"]
                self.assertNotEqual(credit["freshness"], "FRESH")
                self.assertIn(credit["status"], {"UNKNOWN", "DEGRADED"})
                if name == "missing_map":
                    self.assertIn("missing_field:health.lagging_live_observations_business_days", credit["reasons"])
                elif name == "contradictory_value":
                    self.assertIn("health_lagging_business_days_mismatch", credit["reasons"])
                elif name == "healthy_with_lagging":
                    self.assertIn("healthy_with_lagging_credit_in_health", credit["reasons"])

    def test_p8_credit_source_requires_official_host_standard_port_and_no_userinfo(self) -> None:
        bad_sources = [
            "https://fred.stlouisfed.org:8443/series/BAMLH0A0HYM2",
            "https://user@fred.stlouisfed.org/series/BAMLH0A0HYM2",
            "https://fred.stlouisfed.org:444/series/BAMLH0A0HYM2",
            "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv",
        ]
        for index, source in enumerate(bad_sources):
            with self.subTest(source=source):
                docs = green_docs()
                docs["latest_check.json"]["observations"]["BAMLH0A0HYM2"]["source"] = source
                path = write_fixture(self.tmp_path / f"bad_source_{index}", docs, f"bad_source_{index}", reseal=True)
                result = self.run_tool(path)
                self.assertEqual(result["batch_verification"]["status"], "OK")
                credit = result["credit"]
                self.assertEqual(credit["status"], "DEGRADED")
                self.assertEqual(credit["freshness"], "UNKNOWN")
                self.assertFalse(credit["observation_source_valid"])
                self.assertIn("credit_observation_source_not_official_fred_series", credit["reasons"])
                self.assertEqual(result["overall_status"], "DEGRADED")

    def test_p8_old_green_snapshot_with_next_day_heartbeat_is_not_fresh(self) -> None:
        path = write_fixture(
            self.tmp_path / "old_green_next_day",
            next_day_green_docs(),
            "old_green_next_day",
            reseal=True,
        )
        result = self.run_tool(path)
        batch = result["batch_verification"]
        self.assertEqual(batch["status"], "DEGRADED")
        self.assertTrue(batch["mixed_batch_possible"])
        self.assertIn("latest_check_first_recorded_utc_date_differs_from_heartbeat", batch["reasons"])
        self.assertEqual(batch["date_separation"]["heartbeat_date_utc"], "2026-12-18")
        self.assertEqual(batch["date_separation"]["evidence_snapshot_date_utc"], "2026-12-17")
        self.assertFalse(batch["date_separation"]["same_utc_date"])
        credit = result["credit"]
        self.assertEqual(credit["status"], "DEGRADED")
        self.assertEqual(credit["freshness"], "UNKNOWN")
        self.assertIn("batch_not_verified:DEGRADED", credit["reasons"])
        self.assertEqual(result["runner"]["conclusion"], "GREEN")
        self.assertEqual(result["candidate"]["status"], "DEGRADED")
        self.assertIsNone(result["candidate"]["present"])
        self.assertEqual(result["user_delivery"]["status"], "UNKNOWN")
        self.assertEqual(result["overall_status"], "DEGRADED")

    def test_p8_cross_day_stale_credit_stays_unverified(self) -> None:
        docs = next_day_green_docs()
        docs["health.json"]["last_observation_dates"]["BAMLH0A0HYM2"] = "2026-12-07"
        docs["latest_check.json"]["observations"]["BAMLH0A0HYM2"]["date"] = "2026-12-07"
        docs["chatgpt_feed.json"]["last_evidence_observation_dates"]["BAMLH0A0HYM2"] = "2026-12-07"
        path = write_fixture(self.tmp_path / "cross_day_stale", docs, "cross_day_stale", reseal=True)
        result = self.run_tool(path)
        self.assertEqual(result["batch_verification"]["status"], "DEGRADED")
        self.assertIn("latest_check_first_recorded_utc_date_differs_from_heartbeat", result["batch_verification"]["reasons"])
        credit = result["credit"]
        self.assertEqual(credit["observation_date"], "2026-12-07")
        self.assertEqual(credit["age_days"], 11)
        self.assertEqual(credit["snapshot_age_days"], 10)
        self.assertEqual(credit["status"], "DEGRADED")
        self.assertEqual(credit["freshness"], "UNKNOWN")
        self.assertIn("credit_observation_older_than_7_days", credit["reasons"])
        self.assertEqual(result["overall_status"], "DEGRADED")

    def test_p8_old_green_snapshot_missing_date_is_unknown(self) -> None:
        docs = next_day_green_docs()
        del docs["latest_check.json"]["first_recorded_utc"]
        path = write_fixture(self.tmp_path / "missing_snapshot_date", docs, "missing_snapshot_date", reseal=True)
        result = self.run_tool(path)
        batch = result["batch_verification"]
        self.assertEqual(batch["status"], "UNKNOWN")
        self.assertIn("missing_or_invalid_field:latest_check.first_recorded_utc", batch["reasons"])
        self.assertIsNone(batch["date_separation"]["evidence_snapshot_date_utc"])
        credit = result["credit"]
        self.assertEqual(credit["status"], "UNKNOWN")
        self.assertEqual(credit["freshness"], "UNKNOWN")
        self.assertIn("batch_not_verified:UNKNOWN", credit["reasons"])
        self.assertIsNone(result["candidate"]["present"])
        self.assertEqual(result["overall_status"], "UNKNOWN")

    def test_p8_missing_fields_are_unknown_with_reasons(self) -> None:
        docs = green_docs()
        del docs["health.json"]["last_observation_dates"]
        del docs["chatgpt_feed.json"]["candidate_count"]
        path = write_fixture(self.tmp_path / "missing_fields", docs, "missing_fields", reseal=True)
        result = self.run_tool(path)
        self.assertEqual(result["batch_verification"]["status"], "UNKNOWN")
        self.assertIn("missing_field:health.last_observation_dates", result["batch_verification"]["reasons"])
        self.assertEqual(result["credit"]["status"], "UNKNOWN")
        self.assertIn("missing_field:health.last_observation_dates", result["credit"]["reasons"])
        self.assertEqual(result["candidate"]["status"], "UNKNOWN")
        self.assertIsNone(result["candidate"]["present"])
        self.assertIn("missing_or_invalid_field:chatgpt_feed.candidate_count", result["candidate"]["reasons"])
        self.assertEqual(result["user_delivery"]["status"], "UNKNOWN")
        self.assertEqual(result["overall_status"], "UNKNOWN")

    def test_p8_timestamp_mismatch_is_degraded(self) -> None:
        docs = green_docs()
        docs["latest_check.json"]["first_recorded_utc"] = "2026-12-17T02:00:00+00:00"
        path = write_fixture(self.tmp_path / "timestamp_mismatch", docs, "timestamp_mismatch", reseal=True)
        result = self.run_tool(path)
        self.assertEqual(result["batch_verification"]["status"], "DEGRADED")
        self.assertIn("latest_check_first_recorded_after_heartbeat", result["batch_verification"]["reasons"])
        self.assertEqual(result["credit"]["freshness"], "UNKNOWN")
        self.assertEqual(result["overall_status"], "DEGRADED")

    def test_p8_vix_recovered_credit_missing_stays_degraded_and_silent(self) -> None:
        docs = vix_recovered_credit_missing_docs()
        path = write_fixture(self.tmp_path / "vix_recovered", docs, "vix_recovered", reseal=True)
        result = self.run_tool(path)
        self.assertEqual(result["batch_verification"]["status"], "OK")
        self.assertEqual(result["runner"]["conclusion"], "FAILED")
        self.assertEqual(result["runner"]["success_clock_consistency"]["status"], "OK")
        credit = result["credit"]
        self.assertEqual(credit["status"], "DEGRADED")
        self.assertEqual(credit["observation_date"], "2026-12-08")
        self.assertFalse(credit["in_latest_check"])
        self.assertTrue(credit["in_health_cache"])
        self.assertFalse(credit["current_run_live"])
        self.assertTrue(credit["missing_required_family"])
        self.assertEqual(credit["source_error"], "TimeoutError")
        self.assertEqual(credit["age_days"], 8)
        self.assertEqual(credit["snapshot_age_days"], 8)
        self.assertEqual(credit["freshness"], "STALE")
        self.assertIn("credit_absent_from_latest_check_observations", credit["reasons"])
        self.assertIn("credit_source_error:FRED:BAMLH0A0HYM2=TimeoutError", credit["reasons"])
        self.assertIn("credit_observation_older_than_7_days", credit["reasons"])
        candidate = result["candidate"]
        self.assertEqual(candidate["status"], "OK")
        self.assertFalse(candidate["present"])
        self.assertEqual(candidate["reported_candidate_count"], 0)
        delivery = result["user_delivery"]
        self.assertEqual(delivery["status"], "UNKNOWN")
        self.assertTrue(delivery["silent_by_contract_field"])
        self.assertIn("runner_delivery_step_success_is_not_user_delivery", delivery["reasons"])
        self.assertEqual(result["overall_status"], "DEGRADED")

    def test_p8_success_clock_natural_success_requires_synchronized_clocks(self) -> None:
        for field, bad_value, reason in (
            ("last_successful_poll_utc", "2026-12-17T01:00:00+00:00", "last_successful_poll_not_synchronized_with_recorded_at"),
            ("last_successful_scheduled_poll_utc", "2026-12-17T22:00:00+00:00", "last_successful_scheduled_poll_not_synchronized_with_natural_success"),
        ):
            with self.subTest(field=field):
                docs = green_docs()
                docs["poll_heartbeat.json"][field] = bad_value
                path = write_fixture(self.tmp_path / f"clock_{field}", docs, f"clock_{field}", reseal=True)
                result = self.run_tool(path)
                runner = result["runner"]
                self.assertEqual(runner["status"], "DEGRADED")
                self.assertEqual(runner["conclusion"], "UNKNOWN")
                self.assertFalse(runner["operational_green"])
                self.assertEqual(runner["success_clock_consistency"]["status"], "DEGRADED")
                self.assertIn(reason, runner["success_clock_consistency"]["reasons"])
                self.assertEqual(result["batch_verification"]["status"], "DEGRADED")
                self.assertEqual(result["credit"]["freshness"], "UNKNOWN")
                self.assertEqual(result["overall_status"], "DEGRADED")

    def test_p8_success_clock_rerun_and_failed_runs_preserve_history_semantics(self) -> None:
        docs = green_docs()
        docs["poll_heartbeat.json"].update({
            "run_attempt": "2",
            "natural_schedule_attempt": False,
            "recorded_at_utc": "2026-12-17T02:45:00+00:00",
            "last_successful_poll_utc": "2026-12-17T02:45:00+00:00",
            "last_successful_scheduled_poll_utc": "2026-12-17T01:45:00+00:00",
        })
        path = write_fixture(self.tmp_path / "clock_rerun", docs, "clock_rerun", reseal=True)
        result = self.run_tool(path)
        self.assertEqual(result["runner"]["success_clock_consistency"]["status"], "OK")
        self.assertEqual(result["runner"]["conclusion"], "GREEN")
        self.assertEqual(result["batch_verification"]["status"], "OK")
        self.assertEqual(result["credit"]["freshness"], "FRESH")

        failed = vix_recovered_credit_missing_docs()
        path_failed = write_fixture(self.tmp_path / "clock_failed", failed, "clock_failed", reseal=True)
        result_failed = self.run_tool(path_failed)
        self.assertEqual(result_failed["runner"]["success_clock_consistency"]["status"], "OK")
        self.assertEqual(result_failed["runner"]["conclusion"], "FAILED")

        moved = vix_recovered_credit_missing_docs()
        moved["poll_heartbeat.json"]["last_successful_poll_utc"] = moved["poll_heartbeat.json"]["recorded_at_utc"]
        path_moved = write_fixture(self.tmp_path / "clock_failed_moved", moved, "clock_failed_moved", reseal=True)
        result_moved = self.run_tool(path_moved)
        self.assertEqual(result_moved["runner"]["success_clock_consistency"]["status"], "DEGRADED")
        self.assertIn("last_successful_poll_moved_by_incomplete_or_failed_run",
                      result_moved["runner"]["success_clock_consistency"]["reasons"])
        self.assertNotEqual(result_moved["runner"]["conclusion"], "GREEN")

    def test_p8_candidate_before_heartbeat_used_but_created_after_heartbeat_degraded(self) -> None:
        docs = green_docs()
        candidate = docs["chatgpt_feed.json"]["candidates"][0]
        outbox_item = docs["outbox.json"]["delivered"][0]
        candidate.update({
            "created_at_utc": "2026-12-17T01:49:00+00:00",
            "first_delivered_utc": "2026-12-17T01:50:00+00:00",
        })
        outbox_item.update({
            "created_at_utc": "2026-12-17T01:49:00+00:00",
            "delivered_at_utc": "2026-12-17T01:50:00+00:00",
        })
        path = write_fixture(self.tmp_path / "candidate_late", docs, "candidate_late", reseal=True)
        result = self.run_tool(path)
        self.assertEqual(result["batch_verification"]["status"], "OK")
        candidate_result = result["candidate"]
        self.assertEqual(candidate_result["status"], "DEGRADED")
        self.assertIsNone(candidate_result["present"])
        self.assertEqual(candidate_result["reported_present"], True)
        self.assertEqual(candidate_result["reported_acknowledged_count"], 1)
        self.assertEqual(candidate_result["github_issue_acknowledged_count"], 0)
        self.assertTrue(any("candidate_created_after_heartbeat:" in reason for reason in candidate_result["reasons"]))
        self.assertEqual(result["user_delivery"]["status"], "UNKNOWN")
        self.assertFalse(result["user_delivery"]["delivery_proven"])
        self.assertEqual(result["overall_status"], "DEGRADED")

    def test_p8_candidate_delivered_before_created_degraded(self) -> None:
        docs = green_docs()
        candidate = docs["chatgpt_feed.json"]["candidates"][0]
        outbox_item = docs["outbox.json"]["delivered"][0]
        candidate.update({
            "created_at_utc": "2026-12-17T01:43:00+00:00",
            "first_delivered_utc": "2026-12-17T01:42:00+00:00",
        })
        outbox_item.update({
            "created_at_utc": "2026-12-17T01:43:00+00:00",
            "delivered_at_utc": "2026-12-17T01:42:00+00:00",
        })
        path = write_fixture(self.tmp_path / "candidate_early", docs, "candidate_early", reseal=True)
        result = self.run_tool(path)
        candidate_result = result["candidate"]
        self.assertEqual(candidate_result["status"], "DEGRADED")
        self.assertIsNone(candidate_result["present"])
        self.assertEqual(candidate_result["github_issue_acknowledged_count"], 0)
        self.assertEqual(candidate_result["reported_acknowledged_count"], 1)
        self.assertTrue(any("candidate_delivery_before_creation:" in reason for reason in candidate_result["reasons"]))
        self.assertEqual(result["overall_status"], "DEGRADED")

    def test_p8_feed_ack_with_outbox_pending_only_not_confirmed(self) -> None:
        docs = green_docs()
        pending = copy.deepcopy(docs["outbox.json"]["delivered"][0])
        pending["delivered_at_utc"] = None
        for key in ("issue_url", "issue_number", "delivered_at_utc"):
            pending.pop(key, None)
        docs["outbox.json"] = {"pending": [pending], "delivered": []}
        path = write_fixture(self.tmp_path / "candidate_pending", docs, "candidate_pending", reseal=True)
        result = self.run_tool(path)
        candidate_result = result["candidate"]
        self.assertEqual(candidate_result["status"], "DEGRADED")
        self.assertIsNone(candidate_result["present"])
        self.assertEqual(candidate_result["reported_present"], True)
        self.assertEqual(candidate_result["reported_acknowledged_count"], 1)
        self.assertEqual(candidate_result["github_issue_acknowledged_count"], 0)
        self.assertTrue(any("acknowledged_candidate_not_delivered_in_outbox:" in reason
                            for reason in candidate_result["reasons"]))
        self.assertEqual(candidate_result["outbox"]["pending_count"], 1)
        self.assertEqual(candidate_result["outbox"]["delivered_count"], 0)
        self.assertEqual(result["user_delivery"]["status"], "UNKNOWN")
        self.assertEqual(result["user_delivery"]["candidate_issue_delivery"]["confirmed_issue_delivery_count"], 0)
        self.assertEqual(result["overall_status"], "DEGRADED")

    def test_p8_candidate_issue_link_and_evidence_id_rules(self) -> None:
        cases = ("feed_wrong_host", "outbox_number_mismatch", "evidence_id_mismatch")
        for name in cases:
            with self.subTest(name=name):
                docs = green_docs()
                if name == "feed_wrong_host":
                    docs["chatgpt_feed.json"]["candidates"][0]["issue_url"] = (
                        "https://evil.example/lican1213/financial-crisis-early-warning/issues/999999"
                    )
                elif name == "outbox_number_mismatch":
                    docs["outbox.json"]["delivered"][0]["issue_number"] = 999998
                else:
                    docs["chatgpt_feed.json"]["candidates"][0]["evidence"]["reasons"] = ["TAMPERED"]
                path = write_fixture(self.tmp_path / f"candidate_rule_{name}", docs, f"candidate_rule_{name}", reseal=True)
                result = self.run_tool(path)
                candidate_result = result["candidate"]
                self.assertEqual(candidate_result["status"], "DEGRADED")
                self.assertIsNone(candidate_result["present"])
                self.assertEqual(candidate_result["github_issue_acknowledged_count"], 0)
                self.assertEqual(candidate_result["reported_acknowledged_count"], 1)
                self.assertEqual(result["overall_status"], "DEGRADED")

    def test_p8_recent_file_mtimes_do_not_change_freshness_or_delivery(self) -> None:
        docs = minimal_docs()
        baseline_path = write_fixture(self.tmp_path / "mtime_a", docs, "mtime", reseal=True)
        other_path = write_fixture(self.tmp_path / "mtime_b", docs, "mtime", reseal=True)
        now = time.time()
        for name in FILES:
            os.utime(other_path / name, (now, now))
        baseline = self.run_tool(baseline_path)
        result = self.run_tool(other_path)
        for section in ("batch_verification", "runner", "credit", "candidate", "user_delivery"):
            self.assertEqual(result[section], baseline[section], section)
        self.assertFalse(result["filesystem_mtime_used"])
        self.assertEqual(result["credit"]["freshness"], "FRESH")
        self.assertEqual(result["user_delivery"]["status"], "UNKNOWN")
        self.assertIsNone(result["user_delivery"]["delivered"])
        self.assertEqual(result["overall_status"], "UNKNOWN")

    def test_p9_pending_outbox_old_created_at_degrades_and_is_not_confirmed(self) -> None:
        docs = pending_docs()
        docs["outbox.json"]["pending"][0]["created_at_utc"] = "2026-12-14T00:45:00+00:00"
        path = write_fixture(self.tmp_path / "p9_pending_old", docs, "p9_pending_old", reseal=True)
        result = self.run_tool(path)
        candidate = result["candidate"]
        self.assertEqual(candidate["status"], "DEGRADED")
        self.assertIsNone(candidate["present"])
        self.assertEqual(candidate["reported_present"], True)
        self.assertEqual(candidate["reported_acknowledged_count"], 0)
        self.assertTrue(any("fields_mismatch:" in reason for reason in candidate["reasons"]))
        self.assertTrue(any("older_than_72h" in reason for reason in candidate["reasons"]))
        self.assertEqual(result["overall_status"], "DEGRADED")

    def test_p9_outbox_id_alias_and_pending_evidence_mismatch_are_not_confirmed(self) -> None:
        docs = green_docs()
        row = docs["outbox.json"]["delivered"][0]
        row["candidate_id"] = row.pop("id")
        path = write_fixture(self.tmp_path / "p9_id_alias", docs, "p9_id_alias", reseal=True)
        result = self.run_tool(path)
        candidate = result["candidate"]
        self.assertEqual(candidate["status"], "DEGRADED")
        self.assertIsNone(candidate["present"])
        self.assertEqual(candidate["github_issue_acknowledged_count"], 0)
        self.assertEqual(candidate["reported_acknowledged_count"], 1)
        self.assertIn("missing_field:outbox.delivered[0].id", candidate["reasons"])
        self.assertIn("outbox_candidate_id_field_not_allowed:outbox.delivered[0]", candidate["reasons"])
        self.assertIn("feed_candidate_missing_from_outbox:"
                      + docs["chatgpt_feed.json"]["candidates"][0]["candidate_id"], candidate["reasons"])

        mismatched = pending_docs()
        mismatched["chatgpt_feed.json"]["candidates"][0]["evidence"] = None
        path2 = write_fixture(self.tmp_path / "p9_pending_evidence", mismatched, "p9_pending_evidence", reseal=True)
        result2 = self.run_tool(path2)
        candidate2 = result2["candidate"]
        self.assertEqual(candidate2["status"], "DEGRADED")
        self.assertIsNone(candidate2["present"])
        self.assertEqual(candidate2["reported_present"], True)
        self.assertTrue(any("fields_mismatch:" in reason and "evidence" in reason
                            for reason in candidate2["reasons"]))
        self.assertTrue(any("candidate_evidence_missing:" in reason for reason in candidate2["reasons"]))

    def test_p9_issue_url_requires_positive_ascii_decimal_and_unique_url(self) -> None:
        invalid_urls = [
            "https://github.com/lican1213/financial-crisis-early-warning/issues/1_234",
            "https://github.com/lican1213/financial-crisis-early-warning/issues/01234",
            "https://github.com/lican1213/financial-crisis-early-warning/issues/+1234",
            "https://github.com/lican1213/financial-crisis-early-warning/issues/\u0661\u0662\u0663\u0664",
            "https://github.com/lican1213/financial-crisis-early-warning/issues/1234?x=1",
            "https://github.com/lican1213/financial-crisis-early-warning/issues/1234\n",
        ]
        for index, url in enumerate(invalid_urls):
            with self.subTest(url=url):
                docs = green_docs()
                docs["chatgpt_feed.json"]["candidates"][0]["issue_url"] = url
                docs["chatgpt_feed.json"]["candidates"][0]["github_issue_number"] = 1234
                docs["outbox.json"]["delivered"][0]["issue_url"] = url
                docs["outbox.json"]["delivered"][0]["issue_number"] = 1234
                path = write_fixture(self.tmp_path / f"p9_bad_issue_url_{index}", docs, f"p9_bad_issue_url_{index}", reseal=True)
                result = self.run_tool(path)
                candidate = result["candidate"]
                self.assertEqual(candidate["status"], "DEGRADED")
                self.assertIsNone(candidate["present"])
                self.assertEqual(candidate["github_issue_acknowledged_count"], 0)
                self.assertEqual(result["overall_status"], "DEGRADED")

        duplicate = green_docs()
        evidence2 = copy.deepcopy(duplicate["chatgpt_feed.json"]["candidates"][0]["evidence"])
        evidence2["reasons"] = ["SYNTHETIC_P9_DUPLICATE_ISSUE_TEST_ONLY"]
        candidate_id2 = compact_fingerprint(evidence2)[:20]
        candidate2 = copy.deepcopy(duplicate["chatgpt_feed.json"]["candidates"][0])
        candidate2.update({"candidate_id": candidate_id2, "evidence": evidence2})
        duplicate["chatgpt_feed.json"]["candidates"].append(candidate2)
        duplicate["chatgpt_feed.json"]["candidate_count"] = 2
        outbox2 = copy.deepcopy(duplicate["outbox.json"]["delivered"][0])
        outbox2.update({"id": candidate_id2, "evidence": evidence2})
        duplicate["outbox.json"]["delivered"].append(outbox2)
        path_dup = write_fixture(self.tmp_path / "p9_duplicate_issue", duplicate, "p9_duplicate_issue", reseal=True)
        result_dup = self.run_tool(path_dup)
        candidate_dup = result_dup["candidate"]
        self.assertEqual(candidate_dup["status"], "DEGRADED")
        self.assertIsNone(candidate_dup["present"])
        self.assertEqual(candidate_dup["github_issue_acknowledged_count"], 0)
        self.assertEqual(candidate_dup["reported_acknowledged_count"], 2)
        self.assertTrue(any(reason.startswith("duplicate_issue_url_across_candidates:")
                            for reason in candidate_dup["reasons"]))
        self.assertTrue(any(reason.startswith("duplicate_issue_number_across_candidates:")
                            for reason in candidate_dup["reasons"]))
        self.assertEqual(
            result_dup["user_delivery"]["candidate_issue_delivery"]["confirmed_issue_delivery_count"], 0
        )
        self.assertEqual(result_dup["overall_status"], "DEGRADED")

    def test_p9_missing_evidence_never_confirms_candidate(self) -> None:
        docs = green_docs()
        feed_candidate = docs["chatgpt_feed.json"]["candidates"][0]
        outbox_item = docs["outbox.json"]["delivered"][0]
        feed_candidate["candidate_id"] = "not-a-digest"
        feed_candidate["evidence"] = None
        outbox_item["id"] = "not-a-digest"
        outbox_item["evidence"] = None
        path = write_fixture(self.tmp_path / "p9_missing_evidence", docs, "p9_missing_evidence", reseal=True)
        result = self.run_tool(path)
        candidate = result["candidate"]
        self.assertEqual(candidate["status"], "UNKNOWN")
        self.assertIsNone(candidate["present"])
        self.assertEqual(candidate["github_issue_acknowledged_count"], 0)
        self.assertEqual(candidate["reported_acknowledged_count"], 1)
        self.assertIn("candidate_evidence_missing:not-a-digest", candidate["reasons"])
        self.assertIn("outbox_candidate_evidence_missing:not-a-digest", candidate["reasons"])
        self.assertEqual(result["user_delivery"]["candidate_issue_delivery"]["confirmed_issue_delivery_count"], 0)
        self.assertEqual(result["overall_status"], "UNKNOWN")

    def test_p9_actual_bridge_generator_pending_and_delivered_are_confirmed(self) -> None:
        from fcews.bridge import build_feed

        for stage, expected_ack in (("pending", 0), ("delivered", 1)):
            with self.subTest(stage=stage):
                docs = pending_docs() if stage == "pending" else green_docs()
                bridge_root = self.tmp_path / f"p9_bridge_root_{stage}"
                data_dir = bridge_root / "data"
                data_dir.mkdir(parents=True)
                for name in ("health.json", "latest_check.json", "outbox.json"):
                    (data_dir / name).write_text(
                        json.dumps(docs[name], sort_keys=True), encoding="utf-8"
                    )
                docs["chatgpt_feed.json"] = build_feed(
                    bridge_root, now=datetime.fromisoformat(HB_TIME)
                )
                path = write_fixture(
                    self.tmp_path / f"p9_bridge_generated_{stage}",
                    docs,
                    f"p9_bridge_generated_{stage}",
                    reseal=True,
                )
                result = self.run_tool(path)
                self.assertEqual(result["batch_verification"]["status"], "OK")
                self.assertEqual(result["batch_verification"]["fingerprints"]["latest_check"]["status"], "OK")
                self.assertEqual(result["batch_verification"]["fingerprints"]["chatgpt_feed"]["status"], "OK")
                candidate = result["candidate"]
                self.assertEqual(candidate["status"], "OK")
                self.assertTrue(candidate["present"])
                self.assertEqual(candidate["github_issue_acknowledged_count"], expected_ack)
                self.assertEqual(candidate["reported_acknowledged_count"], expected_ack)
                self.assertEqual(
                    result["user_delivery"]["candidate_issue_delivery"]["confirmed_issue_delivery_count"],
                    expected_ack,
                )
                self.assertEqual(result["user_delivery"]["status"], "UNKNOWN")
                self.assertFalse(result["user_delivery"]["delivery_proven"])

    def _generated_p10_bridge_docs(self, label: str, rows: list[tuple[str, int, int]]) -> dict:
        from fcews.bridge import build_feed

        now = datetime.fromisoformat(HB_TIME)
        docs = minimal_docs()
        delivered = []
        for row_label, age_hours, issue_number in rows:
            evidence = {"reasons": [f"SYNTHETIC_P10_{row_label}_ONLY"]}
            candidate_id = compact_fingerprint(evidence)[:20]
            delivered.append({
                "id": candidate_id,
                "issue_number": issue_number,
                "created_at_utc": (now - timedelta(hours=age_hours)).isoformat(),
                "issue_url": (
                    "https://github.com/lican1213/financial-crisis-early-warning/issues/"
                    f"{issue_number}"
                ),
                "delivered_at_utc": (now - timedelta(hours=age_hours / 2)).isoformat(),
                "evidence": evidence,
            })
        docs["outbox.json"] = {"pending": [], "delivered": delivered}
        bridge_root = self.tmp_path / f"p10_bridge_root_{label}"
        data_dir = bridge_root / "data"
        data_dir.mkdir(parents=True)
        for name in ("health.json", "latest_check.json", "outbox.json"):
            (data_dir / name).write_text(json.dumps(docs[name], sort_keys=True), encoding="utf-8")
        docs["chatgpt_feed.json"] = build_feed(bridge_root, now=now)
        return docs

    def test_p10_generated_74h_history_only_stays_unconfirmed_with_raw_outbox(self) -> None:
        docs = self._generated_p10_bridge_docs("history_only", [("old", 74, 8123)])
        self.assertEqual(docs["chatgpt_feed.json"]["candidate_count"], 0)
        raw_id = docs["outbox.json"]["delivered"][0]["id"]
        path = write_fixture(self.tmp_path / "p10_history_only", docs, "p10_history_only", reseal=True)
        result = self.run_tool(path)
        candidate = result["candidate"]
        delivery = result["user_delivery"]
        issue_delivery = delivery["candidate_issue_delivery"]
        self.assertEqual(candidate["present"], False)
        self.assertEqual(candidate["github_issue_acknowledged_count"], 0)
        self.assertEqual(issue_delivery["outbox_delivered_count"], 1)
        self.assertEqual(issue_delivery["outbox_delivered_ids"], [raw_id])
        self.assertEqual(issue_delivery["confirmed_issue_delivery_count"], 0)
        self.assertEqual(
            issue_delivery["confirmed_issue_delivery_count"],
            candidate["github_issue_acknowledged_count"],
        )
        self.assertEqual(delivery["status"], "UNKNOWN")
        self.assertIsNone(delivery["delivered"])
        self.assertFalse(delivery["delivery_proven"])

    def test_p10_generated_74h_history_plus_current_confirms_only_current(self) -> None:
        docs = self._generated_p10_bridge_docs(
            "history_current", [("old", 74, 8123), ("current", 1, 8124)]
        )
        self.assertEqual(docs["chatgpt_feed.json"]["candidate_count"], 1)
        current_id = docs["chatgpt_feed.json"]["candidates"][0]["candidate_id"]
        raw_ids = sorted(item["id"] for item in docs["outbox.json"]["delivered"])
        self.assertEqual(len(raw_ids), 2)
        path = write_fixture(
            self.tmp_path / "p10_history_current", docs, "p10_history_current", reseal=True
        )
        result = self.run_tool(path)
        candidate = result["candidate"]
        delivery = result["user_delivery"]
        issue_delivery = delivery["candidate_issue_delivery"]
        self.assertEqual(candidate["status"], "OK")
        self.assertTrue(candidate["present"])
        self.assertEqual(candidate["github_issue_acknowledged_count"], 1)
        self.assertEqual(candidate["confirmed_acknowledged_ids"], [current_id])
        self.assertEqual(issue_delivery["outbox_delivered_count"], 2)
        self.assertEqual(issue_delivery["outbox_delivered_ids"], raw_ids)
        self.assertEqual(issue_delivery["confirmed_issue_delivery_count"], 1)
        self.assertEqual(
            issue_delivery["confirmed_issue_delivery_count"],
            candidate["github_issue_acknowledged_count"],
        )
        self.assertEqual(delivery["status"], "UNKNOWN")
        self.assertIsNone(delivery["delivered"])
        self.assertFalse(delivery["delivery_proven"])

    def test_p9_runner_identity_invalid_not_green(self) -> None:
        cases = (
            ("attempt_zero", rerun_docs(attempt="0"), "run_attempt_not_positive"),
            ("attempt_negative", rerun_docs(attempt="-1"), "invalid_field:heartbeat.run_attempt"),
            ("trigger_unknown", rerun_docs(trigger="unknown"), "invalid_field:heartbeat.trigger"),
        )
        for name, docs, expected_reason in cases:
            with self.subTest(name=name):
                path = write_fixture(self.tmp_path / f"p9_runner_{name}", docs, f"p9_runner_{name}", reseal=True)
                result = self.run_tool(path)
                runner = result["runner"]
                self.assertEqual(runner["status"], "DEGRADED")
                self.assertEqual(runner["conclusion"], "UNKNOWN")
                self.assertFalse(runner["operational_green"])
                self.assertEqual(runner["success_clock_consistency"]["status"], "DEGRADED")
                self.assertIn(expected_reason, runner["success_clock_consistency"]["reasons"])
                self.assertEqual(result["batch_verification"]["status"], "DEGRADED")
                self.assertEqual(result["credit"]["freshness"], "UNKNOWN")
                self.assertEqual(result["overall_status"], "DEGRADED")

        bad_run_id = green_docs()
        bad_run_id["poll_heartbeat.json"]["run_id"] = "12x"
        path_run = write_fixture(self.tmp_path / "p9_runner_bad_run_id", bad_run_id, "p9_bad_run_id", reseal=True)
        result_run = self.run_tool(path_run)
        self.assertEqual(result_run["runner"]["status"], "DEGRADED")
        self.assertEqual(result_run["runner"]["conclusion"], "UNKNOWN")
        self.assertIn("invalid_field:heartbeat.run_id", result_run["runner"]["success_clock_consistency"]["reasons"])

        natural_flag = green_docs()
        natural_flag["poll_heartbeat.json"]["natural_schedule_only"] = False
        path_flag = write_fixture(self.tmp_path / "p9_runner_natural_flag", natural_flag, "p9_natural_flag", reseal=True)
        result_flag = self.run_tool(path_flag)
        self.assertEqual(result_flag["runner"]["status"], "DEGRADED")
        self.assertEqual(result_flag["runner"]["conclusion"], "UNKNOWN")
        self.assertIn("heartbeat_natural_schedule_only_not_true",
                      result_flag["runner"]["success_clock_consistency"]["reasons"])
        self.assertEqual(result_flag["batch_verification"]["status"], "DEGRADED")

    def test_p9_failed_receipt_clock_history_consistency(self) -> None:
        cases = (
            ("poll_before_scheduled", "2026-12-22T09:33:00+00:00",
             "2026-12-22T16:48:00+00:00", "last_successful_poll_earlier_than_scheduled_poll"),
            ("scheduled_without_poll", None,
             "2026-12-22T16:48:00+00:00", "last_successful_scheduled_poll_without_any_success"),
        )
        for name, poll_value, scheduled_value, expected_reason in cases:
            with self.subTest(name=name):
                docs = failed_clock_docs(poll_value, scheduled_value)
                path = write_fixture(self.tmp_path / f"p9_failed_clock_{name}", docs, f"p9_failed_clock_{name}", reseal=True)
                result = self.run_tool(path)
                runner = result["runner"]
                self.assertEqual(runner["status"], "DEGRADED")
                self.assertEqual(runner["conclusion"], "UNKNOWN")
                self.assertEqual(runner["success_clock_consistency"]["status"], "DEGRADED")
                self.assertIn(expected_reason, runner["success_clock_consistency"]["reasons"])
                self.assertEqual(result["batch_verification"]["status"], "DEGRADED")
                self.assertEqual(result["overall_status"], "DEGRADED")

    def test_p9_severity_conflict_and_persisted_severity_not_compared(self) -> None:
        conflict = green_docs()
        conflict["chatgpt_feed.json"]["current_technical_severity"] = "red"
        path_conflict = write_fixture(self.tmp_path / "p9_severity_conflict", conflict, "p9_severity_conflict", reseal=True)
        result_conflict = self.run_tool(path_conflict)
        batch = result_conflict["batch_verification"]
        self.assertEqual(batch["status"], "DEGRADED")
        self.assertIn("current_technical_severity_mismatch", batch["reasons"])
        self.assertEqual(batch["fingerprints"]["chatgpt_feed"]["status"], "OK")
        self.assertEqual(result_conflict["credit"]["freshness"], "UNKNOWN")
        self.assertIsNone(result_conflict["candidate"]["present"])
        self.assertEqual(result_conflict["candidate"]["github_issue_acknowledged_count"], 0)
        self.assertEqual(result_conflict["overall_status"], "DEGRADED")

        persisted = green_docs()
        persisted["chatgpt_feed.json"]["persisted_regime_severity"] = "red"
        path_persisted = write_fixture(self.tmp_path / "p9_persisted_severity", persisted, "p9_persisted", reseal=True)
        result_persisted = self.run_tool(path_persisted)
        self.assertEqual(result_persisted["batch_verification"]["status"], "OK")
        self.assertEqual(result_persisted["credit"]["freshness"], "FRESH")
        self.assertEqual(result_persisted["candidate"]["status"], "OK")

    def test_p9_huge_json_integer_overflow_is_handled(self) -> None:
        docs = green_docs()
        docs["latest_check.json"]["observations"]["BAMLH0A0HYM2"]["value"] = 10 ** 400
        path = write_fixture(self.tmp_path / "p9_huge_int", docs, "p9_huge_int", reseal=True)
        result = self.run_tool(path)
        self.assertEqual(result["batch_verification"]["status"], "OK")
        credit = result["credit"]
        self.assertEqual(credit["status"], "DEGRADED")
        self.assertEqual(credit["freshness"], "UNKNOWN")
        self.assertIsNone(credit["observation_value"])
        self.assertEqual(credit["observation_value_status"], "overflow")
        self.assertIs(credit["observation_value_valid"], False)
        self.assertIn("credit_observation_value_overflow", credit["reasons"])
        self.assertEqual(result["overall_status"], "DEGRADED")

    def test_p9_fred_source_controls_empty_port_and_standard_443(self) -> None:
        bad_sources = [
            "https://fred.stlouisfed.org\n/series/BAMLH0A0HYM2",
            "https://fred.stlouisfed.org\r/series/BAMLH0A0HYM2",
            "https://fred.stlouisfed.org:/series/BAMLH0A0HYM2",
            "https://fred.stlouisfed.org:0443/series/BAMLH0A0HYM2",
            "https://fred.stlouisfed.org/series/BAMLH0A0HYM2/",
        ]
        for index, source in enumerate(bad_sources):
            with self.subTest(source=source):
                docs = green_docs()
                docs["latest_check.json"]["observations"]["BAMLH0A0HYM2"]["source"] = source
                path = write_fixture(self.tmp_path / f"p9_fred_bad_{index}", docs, f"p9_fred_bad_{index}", reseal=True)
                result = self.run_tool(path)
                credit = result["credit"]
                self.assertEqual(credit["status"], "DEGRADED")
                self.assertEqual(credit["freshness"], "UNKNOWN")
                self.assertFalse(credit["observation_source_valid"])
                self.assertIn("credit_observation_source_not_official_fred_series", credit["reasons"])
                self.assertEqual(result["overall_status"], "DEGRADED")

        good = green_docs()
        good["latest_check.json"]["observations"]["BAMLH0A0HYM2"]["source"] = (
            "https://fred.stlouisfed.org:443/series/BAMLH0A0HYM2"
        )
        path_good = write_fixture(self.tmp_path / "p9_fred_good_443", good, "p9_fred_good_443", reseal=True)
        result_good = self.run_tool(path_good)
        self.assertEqual(result_good["credit"]["status"], "OK")
        self.assertEqual(result_good["credit"]["freshness"], "FRESH")
        self.assertTrue(result_good["credit"]["observation_source_valid"])



if __name__ == "__main__":
    unittest.main()
