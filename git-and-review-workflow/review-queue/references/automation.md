# Automation contract

The coordinator operates on Alexis's Mac using the installed skills and his GitHub account. The orchestrator owns the event subscriptions, wakes, and private digest delivery. Use these contracts when configuring the routines.

## Wakes and dispatch

- **Arrival.** Subscribe to GitHub `pull_request` with action `review_requested` and `requested_reviewer.login` equal to `alchambron` across Alexis's repositories. Invoke `$review-queue` immediately with the repository and PR number and run `plan --repo OWNER/REPO --number N`. This reads the PR directly, including before GitHub search can index it. Acknowledge duplicate event deliveries through normal reservation checks.
- **Hourly.** Keep an hourly `$review-queue reconcile` wake around the clock. Run `digest --retry-pending` independently of GitHub, import successful exports, and record any remaining export errors. Run `plan` without `--number`. The sweep searches open, non-draft direct review requests across all repositories (`is:pr is:open draft:false user-review-requested:alchambron`), fetches each candidate's live PR metadata, and selects direct requests that need work, including missed events, changed head or base, genuine re-requests after feedback, PRs whose prior review was never pinged to Alexis, and failed or incomplete runs. Team requests and requests for another reviewer alone are skipped with explicit reasons. Also read durable active jobs, reconcile their real T3 thread state, and advance parked runtime work FIFO when a slot becomes available. Schedule a queue wake on worker or slot completion so a parked job can proceed before the next sweep.
- **Checkout resolution.** Map each `owner/repo` to its existing local checkout on the Mac. `queue.py plan` resolves checkouts from:
  1. `--repos-config FILE` (or `$REVIEW_QUEUE_REPOS_CONFIG`) or `~/.codex/review-state/review-queue/repos.json` (`{"owner/repo": "/abs/path"}` or `{"repositories": {...}}`).
  2. `--t3-projects FILE` (or `$REVIEW_QUEUE_T3_PROJECTS`), accepting the JSON output of `t3_project_list`.
  3. Built-in defaults when neither config nor T3 project list is supplied:
     - `EnerZam/JouleMV` → `/Users/alchambron/Documents/Projects/Joule_MV/JouleMV`
     - `EnerZam/WebSynco_React_Front` → `/Users/alchambron/Documents/Projects/WebSynco/WebSynco_React_Front`
     - `EnerZam/WebSynco` → `/Users/alchambron/Documents/Projects/WebSynco/WebSynco`
     - `EnerZam/WebSynco_React_Native` → `/Users/alchambron/Documents/Projects/WebSynco/WebSynco_React_Native`
  Every resolved path is verified on disk (existing directory with `.git`). An eligible PR with a missing, invalid, or unmapped checkout stays out of `selected`. Its row in `skipped` carries `status: needs_attention`, the exact reason, and a one-line `ping` with the PR link and the local setup Alexis needs to fix. The skill never clones.
- **Availability.** Verify the Mac and relevant resources are available before asserting `--host-ready`. Already-reserved work in another slot can continue. On offline, busy, unknown, or failed dispatch, persist the reason and retry on the next wake. `update-from-work` shares the same `queue-slots.lock` live slot (`update` phase in `shared_slots.py`) as `review-queue` live acceptance and `respond-queue` fixers, so active updater work is arbitrated automatically through `claim` / `claim-live` without ad-hoc thread inspection or a morning cutoff window.
- **Serialization.** Use one dispatcher for selection-to-thread assignment across triggers (e.g. a nonblocking flock on `~/.codex/review-state/review-queue/dispatch.lock`). Reserve before starting the worker. Create the T3 thread idle first in the target repository's project/checkout, or claim with a durable dispatch ID and save its thread/link mapping in the run directory. Keep an immutable one-PR selection and a unique durable repository-scoped run directory per attempt:
  `~/.codex/review-state/review-queue/runs/<owner>/<repo>/pr-<number>-<head8>-<rand>/`
  Legacy JouleMV run paths under `runs/pr-<number>.<rand>/` remain readable through their stored absolute paths in `state.json` and `review-all/state.json`.

## Guarded decision dispatch

Use the owner's shared `~/.codex/review-state/review-queue/skip-prs.json` on the Air in place of both Box lists. Its format is `{"skip_prs":["owner/repo#123"]}`. An explicit empty list clears this source. Preserve built-in, additional local and per-wake exclusions. The production state path on the Air requires this file. Other state roots accept an absent file. Malformed files block dispatch everywhere. Event and sweep planning skip excluded entries before individual metadata fetches. Claims, guards, decisions and live admission read the policy again.

Keep the one-PR selection outside its fresh run directory. Claim as usual using a durable coordinator dispatch ID. For `kind: awaiting_decision` with `basis.mode: decision`, invoke this command once before launching any worker.

```sh
python3 "$REVIEW_QUEUE/scripts/queue.py" decision --token "$TOKEN" --selection "$SELECTION"
```

The command verifies the immutable selection, reservation, checkout, direct request, loop score and pins. It calls the installed review-all coordinator's `decision` helper directly, guards again and finishes through the normal digest and release path. Preserve the reason from `publication.reason` for an earlier escalation. Never reuse a source directory as the output.

- **Exit 0** means a fresh single-PR ledger, reports, history and local digest are ready. Run `summary --token TOKEN`. Start no review worker, publisher or live runtime.
- **Exit 10** means the compatible installation lacks the helper or evidence needs more work and the output is still absent. Use the existing static token and untouched run path for the normal guarded worker. Keep the dispatch-ID mapping outside the fresh output. Respect the worker's required discussion, review, acceptance or cleanup scope.
- **Exit 2** means stop. A failed owned shortcut records a blocked attempt and releases its slot. Inspect state on interruption, ownership conflicts or export errors. Retry pending digests offline. If a crash left a running reservation, verify the coordinator has stopped and all owned resources are clean before using `finish --status blocked --cleanup-verified --reason ...`. Reconcile history and replan with a fresh path. Never repeat dispatch or notification from a partial report.

## Worker dispatch

For each worker, use this brief with the actual paths and IDs:

> Explicitly invoke Alexis's installed $review-all for PR_URL (REPOSITORY#NUMBER) only, in unattended/headless report mode, using local checkout CHECKOUT_PATH. Load REVIEW_ALL/SKILL.md and follow the complete workflow and resolved companions. Use SELECTION_PATH and RUN_DIR with review-queue reservation TOKEN. Guard current eligibility, pins, and the automated review loop score before collection and each publication and runtime start. On any follow-up head after prior CHANGES_REQUESTED rounds (review_history.is_follow_up or incremental/discussion mode), apply review-all's Follow-up review convergence and scope discipline: verify prior findings and new-commit regressions without expanding scope, honor prior closing commitments, and if you observe a whack-a-mole or architectural loop, do not post another incremental REQUEST_CHANGES—record publication.status: not_requested with the recommended direction and live.status: not_required, and prepare an explicit escalation reason for finish --ping-alexis --reason "...". On a same-head re-request (discussion mode), either publish a fresh review or prepare an explicit escalation reason for Alexis; never resolve silently as publication: reused. If static review verifies actionable defects and publishes a fresh verified REQUEST_CHANGES review, skip scenario planning and live acceptance (record live.status: not_required) and finish immediately without claiming the live slot. Allow inexpensive discovery only until static review is clean, scenarios are saved and the revision is current. Then park, claim-live and guard before builds, cloning a database or starting services. A specific static candidate needing reproduction may use the live slot for the smallest authorized check. Record why and clean up. Generate scenario-guide.html, inline-report.html, and summary.md via render_results.py and verify all three exist; skip html_preview, html_render, and custom layout-check scripts. Follow review-all's evidence, publication, history, and cleanup requirements. Return the ledger, report paths (HTML and summary.md), verified publication links, and cleanup evidence.

If runtime is queued, checkpoint in the same thread's ledger and yield. Resume the whole installed workflow from that checkpoint as soon as capacity permits. Review-all decides which scenarios to run and which verified findings to publish. When static review publishes verified `REQUEST_CHANGES`, live acceptance is skipped (`live.status: not_required`) and no live slot is claimed. A request cleared by its own publication still permits report rendering, history, and owned cleanup. Further runtime starts or publications require a current direct request. Record `publication.status: not_required` when a clean review requires no publication.

## No silent skips and re-requests

- **Awaiting decision gate.** `plan` skips a PR as `awaiting Alexis decision at current pins` only when BOTH:
  1. `previousRun` actually contains both non-empty HTML reports, `report/summary.md` and matching raw and rendered ledgers (`results.json` and `report/results.json`) with a finished review (`review.status` in `clean`/`issues`, `live.status` in `complete`/`not_required`) at that exact `(repository, number, head_sha, base_sha)`.
  2. `review-queue` has a completed finish record and emitted ping for Alexis at that exact `(repository, number, head, base)` (not superseded by a failed/blocked attempt).
  Otherwise the PR stays eligible for scoring. Check for discussion changes and verify source evidence through the installed review-all reuse validator where available.
- **Explicit deduplicated skips.** Every skipped candidate (ineligible, active reservation, missing checkout, awaiting decision, loop-score escalation, or fetch error) receives a concrete reason, is printed in `plan`'s stdout JSON and selection file, and is persisted once (deduplicated by `pr_key`, `command`, `reason`, `head`, `base`) into `state.json` and the dated digest.
- **Same-head re-requests and loop escalations.** When a PR was previously reviewed with verified `REQUEST_CHANGES` and is re-requested at the same head (`kind: rerequested` / `basis.mode: discussion`), `finish --status completed` refuses `publication: reused` unless `--ping-alexis --reason "..."` is passed. Likewise, when a worker withholds another `REQUEST_CHANGES` on an issues verdict (`publication: not_requested`, e.g., whack-a-mole or architectural loop escalation), `finish --status completed` requires `--ping-alexis --reason "..."` so Alexis receives an explicit escalation ping (`owner/repo#1234 review escalated, needs Alexis decision`).

## Automated review loop score

`plan` scores the two latest published `CHANGES_REQUESTED` rounds after the latest `APPROVED` review by `alchambron`. The round history combines paginated GitHub reviews by that account with finished, verified Request changes jobs in `state.json`. It deduplicates by review ID or normalized URL, with a commit match for legacy queue rows missing an ID. Dismissed reviews, reused publications, and unpublished escalations contribute no rounds. An approval by Alexis starts a new history window.

**Score = 0.50 × repeated findings + 0.30 × unresolved repeats + 0.20 × same head.**

| Input | How it is derived |
| --- | --- |
| Repeated findings | Number of findings shared by both rounds divided by the number in either round. Each finding is identified by its GitHub thread root's file path and whitespace-normalized body, so line movement alone does not make it new. New findings and removed findings lower overlap. |
| Unresolved repeats | Fraction of shared findings with an unresolved thread in both rounds, using current GitHub resolution. A root belongs to a round through its review ID or an explicitly reused thread permalink in a matching verified queue result or its pinned ledger. |
| Same head | 1 if the newest scored review's commit equals the current PR head, otherwise 0. A new head removes 20 percentage points. |

Fewer than two published rounds score 0. An empty finding intersection gives zero for both finding terms, even when the head is unchanged. Review summary text and unanchored findings do not supply comparable thread evidence. Reworded findings can appear new. A history or thread API failure yields a visible retryable skip, with details in plan warnings. The selection carries the descriptive round count and the score breakdown in `review_rounds`.

`scripts/queue.py` compares the exact score to `LOOP_THRESHOLD` (0.75). A score **strictly above 75%** blocks automated dispatch or continued work and records a deduplicated `needs_attention` response with `ping_alexis: true` and a one-line request for Alexis to review the PR himself. The dated digest includes the related review links. A score of **75% or less** leaves the PR eligible for automated review, regardless of its round count. `claim`, `guard`, and `claim-live` recompute the score from live GitHub evidence. Old count-based skips stay in the stored history and are omitted from regenerated digests.

## Inline T3 thread presentation

After `finish` succeeds, run:

```sh
python3 "$REVIEW_QUEUE/scripts/queue.py" summary --token "$TOKEN"
```

End the coordinator's T3 thread with the returned Markdown verbatim (matching `respond-queue`'s structured presentation): top summary table, per-PR verdict, findings table with `file:line`, live acceptance scenarios run, GitHub review permalink(s), and clickable local links to `scenario-guide.html`, `inline-report.html`, and `summary.md`. Keep the HTML reports intact alongside the inline Markdown.

## Commands and shared state

Use the installed `review-queue/scripts/queue.py` with Python 3. Pass `--review-all PATH --respond-queue PATH` before the command for non-sibling installations. Production uses `~/.codex/review-state/review-queue`. `--state` is for isolated tests.

- `migrate` idempotently upgrades v1 `state.json` (bare JouleMV numbers) to v2 (`owner/repo#number` keys across `jobs`, `prs`, and `skips`) without losing history. Normal commands also migrate transparently on read/write.
- `plan [--repo OWNER/REPO] [--number N] [--repos-config FILE] [--t3-projects FILE] --output FILE` reads GitHub and `review-all` history, resolves local checkouts, scores review loops, records new skips in state and the dated digest, and prints selected and skipped summaries. At dispatch retain the selection metadata and exactly one unchanged entry in `selected`. Feed this file to `review-all`'s collector.
- `claim --selection FILE --run-dir DIR --thread LINK --host-ready` rechecks eligibility, pins, and loop score before returning a static reservation token (`token`, `repository`, `pr_key`). Run `guard --token TOKEN` to recheck those conditions before collecting or publishing.
- `decision --token TOKEN --selection FILE` follows [guarded decision dispatch](#guarded-decision-dispatch).
- `park --token TOKEN` moves from static to waiting for live after the static workers and their heavy operations have stopped. `claim-live --token TOKEN --host-ready` rechecks eligibility, pins, and loop score before claiming the shared runtime slot.
- `defer [--repo OWNER/REPO] [--number N] [--token TOKEN] --reason TEXT` records an external blocker for the digest.
- `finish --token TOKEN --status completed|blocked|failed [--reason TEXT] [--ping-alexis] --cleanup-verified` saves a result, updates `state.prs[pr_key]`, and refreshes its local dated digest. Use `completed` only after `review-all` delivers the matching report with validated coverage, settled publication (no silent `reused` on same-head re-requests and no silent `not_requested` on issues verdicts), and HTML. The first completed finish checks the current GitHub head and base; if either moved, it saves a blocked result and the coordinator replans.
- `summary (--token TOKEN | --run-dir DIR)` prints the rendered inline Markdown summary (`report/summary.md`, or renders from `results.json` via `review-all/scripts/render_results.py`).
- `digest [--date YYYY-MM-DD | --retry-pending]` regenerates dated JSON and Markdown offline using Toronto dates.

All three queues (`review-queue`, `respond-queue`, and `update-from-work`) use `~/.codex/review-state/queue-slots.lock` and `respond-queue/scripts/shared_slots.py`. The combined caps across ALL repositories and queues remain **two static reviews or response analyses** and **one live runtime, response fixer, or branch update**. Duplicate-PR checks are scoped by `(repository, number)` so identical PR numbers in different repositories do not collide. Preserve the separate heavy-command lock at `$REVIEW_STATE_ROOT/heavy/slot-0.lock` with one slot for installs, builds, tests, and runtime startup.

The legacy `--max-rounds` flag is a deprecated no-op. `REVIEW_QUEUE_MAX_ROUNDS` is ignored.

Before switching versions, pause wakes for both queues and reconcile active work and cleanup. Replace the complete folder for each updated skill and check the companion ranges in `requirements.json`. Retain both queue state directories and `review-all` history.

## Digest delivery (schema version 2)

The Mac writes `~/.codex/review-state/review-queue/digest/YYYY-MM-DD.json` and `.md`. On each finish, new plan skip or late loop escalation, and daily 09:00 America/Toronto wake, the orchestrator imports these into `/home/box/shared/t3-review-queue/digest/<date>.json` and `.md` on its host. Preserve the absolute original HTML path (`html_path`) and Markdown summary path (`summary_path`).

The JSON has `schema_version: 2`, `date`, `generated_at`, `repositories` (sorted distinct `owner/repo` strings present in the digest), `reviews`, `reservations`, and `skips`. Each finished review emits `token`, `repository`, `pr_key` (`owner/repo#number`), `pr` (number), `url`, `head_sha`, `base_sha`, `verdict`, `outcome`, `html_path`, `summary_path`, `review_url`, `finished_at`, `ping`, `ping_alexis`, `reason`, `live`, `publication`, `thread`, and `run_dir`. Reused evidence adds `reused_from` (source run) and, for completed live checks, `tested_head` (original tested SHA). Every reservation and PR-scoped skip carries `repository` and `pr_key`. Markdown places checkout pings in **Needs attention** above recorded results.

For the 09:00 digest, read the two Toronto calendar dates spanned by the interval since the previous 09:00 cutoff. Deduplicate imported rows by `token` and put one ping per `pr_key` at the top of the digest using its latest finish in the interval:
- `owner/repo#1234 review ready, check before approving` (clean completed report)
- `owner/repo#1234 changes requested, see report` (newly verified publication)
- `owner/repo#1234 prior findings reused, needs Alexis decision` (prior evidence or escalation with no new submission)
- `owner/repo#1234 re-requested at reviewed head, needs Alexis decision` (same-head re-request escalated via `--ping-alexis` with `publication: reused`)
- `owner/repo#1234 review escalated, needs Alexis decision` (follow-up/architectural loop escalated via `--ping-alexis` without posting another `REQUEST_CHANGES`)
- `owner/repo#1234 review <outcome>, <detail>` (blocked/failed/incomplete)

Also include the `ping` from each `skips` row with `status: needs_attention` (missing checkouts and loop-score escalations, along with any prior-round links) in the same private digest under **Needs attention**. Use `at` to filter these rows to the digest interval and retain the latest attention ping per `pr_key`. Keep report links, active or parked work, deduplicated skip reasons, and cleanup below. Deliver this existing digest to Alexis only.
