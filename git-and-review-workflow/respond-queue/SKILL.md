---
name: respond-queue
description: Automatically address actionable human feedback on alchambron's PRs across five EnerZam repositories, verify reviewer re-requests, and export the Mac digest. Use on feedback events, reconciliation sweeps, or queue resumption.
---

# Automatic response queue

## Standing authorization from Alexis

On open PRs authored by `alchambron` in `EnerZam/JouleMV`, `EnerZam/WebSynco_React_Front`, `EnerZam/WebSynco`, `EnerZam/WebSynco_React_Native`, and `EnerZam/EnerZam_UI_React`, Alexis authorizes verification and repair of actionable human feedback and PR-caused CI failures, focused checks, commits, normal pushes, replies and requests to addressed reviewers. This covers at most two fixer rounds per batch. It overrides respond-all's combined-plan approval and legacy file-count approval thresholds for in-scope repairs. Honor repository-specific substantive boundaries and current user limits. Never approve, merge, force-push, resolve threads, mark a draft ready, or answer approval prompts on Alexis's behalf.

Read [automation.md](references/automation.md) for wake-up events, configuration, exclusions, commands and shared slots. When a reviewer explicitly requests a separate PR and `auto_split` is enabled, authorization also covers the specific same-repository split in [split.md](references/split.md).

## Coordinate a wake

1. Read [respond-all](../respond-all/SKILL.md), [respond](../respond/SKILL.md), and the queue's [automation contract](references/automation.md). Use the queue's companion version check. Use explicit companion paths for flattened skill installations when needed.
2. Reconcile saved reservations and confirm Mac capacity before dispatch. Run `plan` for the event's repository and PR or a full sweep. Initialize the respond-all ledger with the selection and record standing authorization. Resume `resumes` from their saved runs. Reconcile `ready_review_requests` using `request-ready`. An event is a wake-up hint. Live GitHub evidence controls eligibility and writes.
3. Claim `analysis` for the selected head before dispatch. Use respond's analyzer and the [coverage and publication contract](references/automation.md#verify-and-publish). Verify **every** selected finding on the current head, including when the author pushed since the feedback. Account for each GitHub ID in the report. Release the analysis reservation after the worker exits.
4. Claim `fix` and create one isolated worktree from the mapped checkout. Apply still-open in-scope findings and relevant CI repairs. Use the shared heavy lock for each build, install, test or runtime. Verified prior fixes need evidence and a reply even when the fixer produces no diff. Use `guard` before each normal push. Use `guard-split` and the split reference for the enabled split path.
5. Run the queue's `publish` with a result for each frozen feedback ID. It guards each reply and each reviewer request, confirms the fixing commit belongs to the exact remote head, and saves GitHub readbacks. The `handle_no_rerequest` draft mode persists requests until a later ready PR wake. Carry publication and any escalations into the respond ledger. Use the queue publisher in place of the generic fixer's direct publication step.
6. Immediately link every pushed or opened PR. Record exact-head pending CI after verified worker cleanup, then use the supported watcher. Call `observe-ci` on settled CI. For PR-caused failures, use the remaining fixer round and verify publication on its final head. Finish a publication-only fix as `no_push`. For stale feedback, refresh evidence and resume its saved batch where eligible. Use `complete` only after verified publication or durable draft deferral and a settled matching ledger, with passed exact-head CI for pushes. Record infrastructure and transient blockers for reconciliation.
7. Report only the supported [escalations](references/automation.md#escalations) to Alexis. Use each new consolidated lowercase line once. Record outcome evidence in the ledger and use respond-all `history.py record` for settled entries. Export the digest on handback even for an empty run, and stop the watcher at final handback.

Keep each reservation until the named worker, checkout writer and runtimes are verified stopped. Recover a lost token from state by matching repository, PR number, phase, thread and run. Reconcile journals before releasing a reservation. Retain unfinished work and pending requests across wakes. Do not reset rounds or use another state root to bypass limits.
