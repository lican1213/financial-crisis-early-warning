"""Workflow guard: production polling must not write data into feature branches."""
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class WorkflowSafetyTests(unittest.TestCase):
    def test_production_monitor_only_runs_on_main(self):
        content = (ROOT / ".github/workflows/check.yml").read_text(encoding="utf-8")
        self.assertIn("  push:\n    branches:\n      - main\n", content)
        self.assertIn("  monitor:\n    if: github.ref == 'refs/heads/main'\n", content)
        self.assertIn("git add -A data", content)  # A branch restriction guards a real write step.

    def test_research_workflow_never_posts_crisis_or_runs_on_feature_branch(self):
        content = (ROOT / ".github/workflows/research.yml").read_text(encoding="utf-8")
        self.assertIn("  official-research:\n    if: github.ref == 'refs/heads/main'", content)
        self.assertIn("branches: [main]", content)
        self.assertIn("continue-on-error: true", content)
        self.assertNotIn("fcews.delivery", content)
        # Bridge is allowed only to publish a read-only freshness snapshot.
        # It does not deliver an Issue or user-facing crisis notification.
        self.assertIn("PYTHONPATH=src python -m fcews.bridge", content)
        self.assertIn("git add data/chatgpt_feed.json", content)
        self.assertIn("git pull --ff-only origin main", content)
        self.assertLess(
            content.index("git add data/nbs_pmi_context.json"),
            content.index("PYTHONPATH=src python -m fcews.bridge"),
        )
        self.assertLess(
            content.index("PYTHONPATH=src python -m fcews.bridge"),
            content.index("git add data/chatgpt_feed.json"),
        )
        self.assertIn("id: property", content)
        self.assertIn("id: staffing", content)
        self.assertIn("if: always()", content)
        self.assertIn("steps.property.outcome == 'failure'", content)
        self.assertIn("steps.staffing.outcome == 'failure'", content)
        self.assertLess(content.index("git add data/staffing_ir_context.json"),
                        content.index("PYTHONPATH=src python -m fcews.bridge"))

    def test_dual_hourly_slots_are_only_best_effort(self):
        content = (ROOT / ".github/workflows/check.yml").read_text(encoding="utf-8")
        self.assertIn("cron: '13 * * * *'", content)
        self.assertIn("cron: '43 * * * *'", content)
        self.assertIn("git pull --rebase origin main", content)

    def test_weekly_exact_schedule_isolated_from_hourly_alert_gate(self):
        content = (ROOT / "docs/operations/CADENCE.md").read_text(encoding="utf-8")
        # Only the current cadence table is authoritative, not historical ADR text.
        table = content.split("## Delivery boundary", 1)[0]
        hourly = [line for line in table.splitlines() if line.startswith("| Hourly |")]
        weekly = [line for line in table.splitlines() if line.startswith("| Sunday 10:00 |")]
        self.assertEqual(len(hourly), 1)
        self.assertEqual(len(weekly), 1)
        self.assertIn("condition-watch", hourly[0])
        self.assertIn("including Sunday 10:00", hourly[0])
        self.assertIn("only original four material-risk gates", hourly[0])
        self.assertIn("Otherwise silent", hourly[0])
        self.assertNotIn("six-module", hourly[0])
        self.assertIn("exact-schedule", weekly[0])
        self.assertIn("even without a crisis alert", weekly[0])
        self.assertIn("not GitHub baseline or completed status", weekly[0])
        self.assertIn("Missing sources/baseline writes must not suppress report", weekly[0])
        self.assertNotIn("Paused ChatGPT", table)
        self.assertNotIn("condition-watch", weekly[0])

    def test_agent_contract_does_not_reintroduce_combined_weekly_route(self):
        for name in ("AGENTS.md", "docs/operations/DEVELOPMENT.md"):
            content = (ROOT / name).read_text(encoding="utf-8")
            self.assertIn("ADR-0005", content)
            self.assertIn("alert-only", content)
            self.assertNotIn("No separate weekly task:", content)
            self.assertNotIn("weekly report automation remains disabled", content)

    def test_cboe_context_covers_friday_us_close_without_feature_branch_writes(self):
        content = (ROOT / ".github/workflows/volatility.yml").read_text(encoding="utf-8")
        # The existing 08:45 Beijing cadence runs five times weekly, after each US session.
        self.assertIn("cron: '45 0 * * 2-6'", content)
        self.assertNotIn("cron: '45 0 * * 1-5'", content)
        self.assertIn("  push:\n    branches: [main]\n", content)
        self.assertIn("  volatility:\n    if: github.ref == 'refs/heads/main'", content)
        self.assertNotIn("fcews.delivery", content)
