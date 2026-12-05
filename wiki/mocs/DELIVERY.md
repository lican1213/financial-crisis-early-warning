---
title: MOC — Delivery and Continuity
kind: moc
status: active
updated: 2026-11-06
summary: Routes runbooks, daily checks, notification semantics and next-agent context.
---

# MOC — operations

- [Handoff](../operations/HANDOFF.md): source of truth for what actually ran.
- [Maintenance](../operations/MAINTENANCE.md): session, daily, weekly, incident checks.
- [Incidents/failures](../operations/INCIDENTS.md): open risks and remediation proof.
- [Taskboard](../tasks.md): Issues for execution and closures.
- [Change log](../log.md): project changes, not one log entry per hourly poll.
- [Alert gate](../concepts/alert-contract.md): GitHub candidate ≠ external user notification.
- [Interface catalog](../datasets/registry.md): coverage and known absences.

When a session resumes, confirm default branch HEAD, open Issues, CI state, last successful data timestamp and whether notifications were actually delivered; never infer from README claims.

Related: [MOC engineering](ENGINEERING.md).

## Cadence, 2026-10-29
[Hourly/daily/weekly/monthly schedule](../../docs/operations/CADENCE.md) records exact UTC and Beijing times, Action owner, persistent run evidence, weekly risk-grade reconciliation, and monthly out-of-sample audit. GitHub candidate issues are separate from end-user ChatGPT notifications. [Recent source run](https://github.com/lican1213/financial-crisis-early-warning/actions/runs/40788157364).

## Verified delivery and cadence (2026-10-29)
- [GitHub integration canary #11](https://github.com/lican1213/financial-crisis-early-warning/issues/11) created/read/closed as a non-crisis test.
- Existing ChatGPT hourly/weekly task prompts read GitHub source snapshots; no GitHub webhook can directly deliver ChatGPT responses in this deployment.
- [Hour/day/week/month cycle](../../docs/operations/CADENCE.md) and [operational handoff](../operations/HANDOFF.md). All unverified data-health or regulator-review failures remain separate from crisis notifications.

## 2026-11-06 scheduled-delivery evidence

The repository's hourly `check.yml` has experienced multi-hour gaps although individual market-source runs succeeded. The [new schedule audit](../../src/fcews/schedule_health.py), invoked by [daily audit](../../.github/workflows/daily-audit.yml), counts only successfully completed schedule-triggered checks over a sliding 24-hour window and warns on gaps longer than 90 minutes. A warning is **operations-only** and never a market alert. An independent external scheduler/heartbeat would be needed to promise genuinely hourly execution. Separate ChatGPT condition-watch still polls the read-only feed and must stay silent outside the four user's alert gates. [Failure evidence](../operations/INCIDENTS.md).

## 2026-11-22 — current single-task two-mode delivery contract

[ADR-0005](../decisions/ADR-0005.md) supersedes the November 19 routing decision [ADR-0004](../decisions/ADR-0004.md): the original standalone exact-schedule Sunday 10:00 Beijing report is enabled again, and hourly condition-watch is alert-only at all hours. The [weekly baseline](../../data/weekly_baseline.json) is optional source-gated research, not a receipt. Verify actual report text, terminal delivery and natural scheduler coverage separately. See [cadence](../../docs/operations/CADENCE.md).
