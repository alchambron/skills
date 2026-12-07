# Automation contract

This file documents triggers only. Installation creates no schedules, webhooks or coordinator jobs.

Wake on any submitted review, a pull request review comment, or an issue comment on a PR. Filter to published activity by non-bot humans other than the PR author, on open `alchambron` PRs in the [five repositories](../SKILL.md#standing-authorization-from-alexis). The queue reads all pages of submitted reviews, inline comments and PR conversation comments. It accepts current human changes requests and explicit or common informal change asks from COMMENTED reviews and comments. Nits and nonblocking requests qualify. Acknowledgements, praise and undirected questions do not enter the fixer. Questions explicitly directed to Alexis can require his answer.

Run `plan --repo OWNER/REPO --number N --output FILE` for a named PR. Keep a periodic unscoped reconciliation wake for events missed during downtime, saved batches, and draft PRs that become ready. Installation creates no trigger or schedule.

## Configuration

Use `<state-dir>/config.json` or pass the same `--config FILE` before every command. An absent file uses the defaults in `queue.py`.

| Field | Value | Effect |
| --- | --- | --- |
| `drafts` | `skip` (default) | Keeps drafts out of analysis and repair. |
| `drafts` | `handle` | Fixes and replies on drafts and attempts verified reviewer requests immediately. |
| `drafts` | `handle_no_rerequest` | Fixes and replies on drafts, saves outstanding reviewer requests, and verifies them on a later ready PR run. |
| `auto_split` | `false` (default) | Escalates an explicit request to split a change. |
| `auto_split` | `true` | Runs the [split workflow](split.md) for a clean, specifically requested move. |

The queue leaves draft status to the author. Verify live eligibility before dispatch and every external write.

## Repository checkouts

Use the first available repository map from `--repos-config FILE`, `REVIEW_QUEUE_REPOS_CONFIG`, `~/.codex/review-state/review-queue/repos.json`, or the built-in Air defaults for the five repositories. The JSON accepts `{"repositories": {"owner/repo": "/absolute/checkout"}}` or the inner mapping directly. Use the same map for planning, claims and guards. A shared map can cover additional review repositories. Respond-queue selects from the five repos named in its standing authorization.

Give each analyzer its PR's qualified key, URL, exact head and selected `checkout` path. Confirm the checkout belongs to the PR's repository before fetching or creating a worktree. Use it as the source for pinned Git reads or an analysis worktree and for the fixer's isolated one-writer worktree. Worker paths and artifact names must preserve repository identity when PR numbers match across projects. If the mapped checkout is missing or invalid, the PR stays out of `matches`. Its row in `skips` records the concrete reason. Reconcile missing checkout or host evidence on a later wake.

## Exclusions

`plan`, `claim`, and `guard` apply the union of three read-only policy sources.

- `skip_prs` in the respond-queue `state.json`, if present.
- `skip_prs` in `<state-dir>/skip-prs.json`.
- `skip_prs` in the review-queue policy selected by `--review-skip-prs FILE`, `RESPOND_QUEUE_REVIEW_SKIP_PRS`, or `~/.codex/review-state/review-queue/skip-prs.json` by default.

Use `{"skip_prs": ["owner/repo#123"]}` for policy files. A bare number means an `EnerZam/JouleMV` PR. An empty list clears only the exclusions from that source. The fixed JouleMV STOP list covers #1601, #1845, #1903 and #1905. A qualified feedback event on a STOP PR records one escalation. Planning skips other policy exclusions before fetching individual feedback. Claims and write guards recheck the union.

Check the connected open stack through same-repository head branches. Integration branches include `work`, the default branch, and `feat/joulemv-consumption` only in `EnerZam/EnerZam_UI_React`. Those refs do not link PRs. A mixed-author or ambiguous stack is excluded in its entirety.

If a legacy wake explicitly relies on an unavailable shared review-queue state file, `"replaces_shared_state": true` records the owner's authorization to use the local review-queue policy in its place. Apply all other available exclusions as well. For a wake with a required exclusion source and neither a readable list nor an owner-approved replacement, report the missing source before claiming work.

## Commands and state

Use `python3 SKILL/scripts/queue.py [--respond-all PATH --respond PATH] COMMAND`. Place policy overrides `--repos-config FILE` and `--review-skip-prs FILE` before the command.
The default shared Mac state directory is exactly `/Users/alchambron/.codex/review-state/respond-queue` (`~/.codex/review-state/respond-queue`). `--state` exists for isolated tests; production coordinators and children use the default, across all threads. Cross-machine reservations are outside this Mac's contract.

`claim`, `observe-ci`, `complete`, and `handoff` operate on one PR and default to `EnerZam/JouleMV` if `--repo` is omitted. `guard` and `finish` derive the repository from the token's job.

- `plan --output FILE [--repo OWNER/REPO] [--number N]` freezes feedback IDs against the current head. It writes matching rows for `ledger.py queue`, saved `resumes`, `ready_review_requests`, and any newly recorded `escalations`. PR identity, feedback source and ID, and head define ownership. An edit at the same head cannot dispatch the same ID twice. Reconcile the existing saved run on edits. A newer head can re-evaluate unfinished findings. Verified replies remain settled for that source version across pushes. The legacy respond-all history suppresses already recorded feedback. Partial API reads fail closed. A pure sign-off hold becomes an external hold without an analyzer or an Alexis escalation.
- `claim --phase analysis|fix [--repo OWNER/REPO] --number N --batch HASH --head SHA --run-dir RUN_DIR --thread ID --host-ready` checks the frozen batch, eligibility, current triggers, head, exclusions, shared slots and durable round limits, then returns a token. Analysis is allowed on new, queued or analyzed batches. A fix requires a finished analysis, settled CI or a prior `no_push`. Any batch of the same PR in `waiting_ci` blocks a fix. After a push, saved `passed` or `failed` CI must match the recorded pushed head and the claim head. The coordinator supplies current verified host readiness. Claims never time out.
- `guard --token TOKEN --head SHA --snapshot FILE` requires active fixer ownership, the frozen ledger batch, current batch triggers, the current open PR and its author, stack and head, and live human feedback equal to FILE's original `humanFeedbackSnapshot` from respond's `feedback_snapshot.py`. Network checks run outside the state lock. The guard rechecks the reservation and exclusion policy before returning. Run immediately before each push. Queue publication runs the guard internally for each reply and each request attempt.
- `publish --token TOKEN --manifest FILE --checkout WORKTREE` uses the publication contract below. It returns verified replies, reviewer readbacks, and any new escalation lines. Retry stale or transient results with reconciled evidence. `needs_decision` leaves a terminal decision to record after cleanup.
- `request-ready --repo OWNER/REPO --number N --thread ID --host-ready` reconciles saved outstanding requests, including drafts that have become ready and interruptions after replies. It uses a short fixer slot. It verifies readiness, live head and eligibility before requesting. An interrupted reservation follows the normal cleanup rules. After verifying the request journal and cleanup, use `finish` with a `no_push` outcome to release it.
- `finish --token TOKEN --outcome FILE --cleanup-verified` releases the reservation after verified worker and runtime cleanup. The outcome requires `status`, with `analyzed`, `handoff`, or `skipped` for analysis and `waiting_ci`, `no_push`, `handoff`, or `skipped` for a fix. Include `reason` for handoff and skip. Include `reason_code` on a handoff only when it matches an escalation criterion. Other fields are `head`, `actions` (strings), `commits` (pushed SHA strings), `replies` (verified URL strings), `re_request` (reviewer-to-readback object), and `ci` (state, head, timestamp and evidence). CI states are `pending`, `passed`, `failed`, `missing`, `unknown`, and `not_required`. `waiting_ci` requires the pushed 40-hex `head` in `commits` and `ci` pending on that head. `no_push` requires no commits, an unchanged head and `ci.state` of `not_required`. Use `complete` for completion. Failed CI requires a next round or handoff.
- `observe-ci [--repo OWNER/REPO] --number N --batch HASH --head SHA --ci FILE` records live exact-head CI evidence for a `waiting_ci` batch with no live worker. FILE contains settled `state` (`passed`, `failed`, or `missing`), `head` and evidence or timestamp. The supplied SHA, FILE's head, the recorded pushed head, and the pending CI head must match.
- `handoff [--repo OWNER/REPO] --number N --batch HASH --reason TEXT [--kind external_hold|infra_blocked|needs_decision] [--reason-code CODE]` records exhausted rounds, infrastructure or eligibility blockers after the worker exits. When `--kind` is omitted, `handoff_kind` is inferred from the reason. Terminal batches stay closed.
- `complete [--repo OWNER/REPO] --number N --batch HASH --run-dir RUN_DIR` is the only transition to `completed`. It requires `ci_settled` with `passed` CI on the recorded pushed head, or `no_push`. The respond ledger entry must match the repository, PR, batch and head, and be settled by `history.settled`. New batches also require verified queue publication on that head. A durable draft deferral satisfies the initial publication checkpoint and stays visible until reconciled.
- `digest [--date YYYY-MM-DD | --retry-pending]` writes dated and rolling digest files offline. It tracks dated exports to retry in `pending_digest_dates`. The coordinator copies the dated files to the 9 AM digest input.

Durable `state.json` uses `schema_version: 2`. Batch keys are `owner/repo#N:HASH`. Job records remain keyed by token. Jobs and batches carry `repository`, `number` and `pr_key`, and a job's `batch_key` points to its qualified batch. Legacy bare-number JouleMV jobs and batches migrate idempotently when the helper loads state. Successful writes persist v2, retaining tokens, rounds, status, CI and saved run paths. The respond ledger and publication journals retain their repository-qualified identities.

## Verify and publish

Use the exact-head analyzer with a snapshot built via `feedback_snapshot.py --ignore-known-bots`. Verify the content of every selected request and compare the feedback commit and timestamp to the pinned current head. Inspect later commits and relevant tests. Apply only findings still present. A push after review is evidence to inspect, even for a no-code-change round. Pair each already-fixed finding with the reachable fixing commit and verification against the current head. For a resolved or previously answered item, check the recorded reply and actual change before considering it handled.

Write a publication manifest with `expectedHeadSha`, the original `analyzedAt` and `humanFeedbackSnapshot`, and a `results` object indexed by `review:ID`, `inline:ID` or `comment:ID`. Give each result an `outcome` and concrete `evidence`.

| Outcome | Additional evidence |
| --- | --- |
| `fixed`, `already_fixed` | `fixingSha` and a concise `reply`. |
| `split` | The same fields and the [saved split spec and URL](split.md). |
| `covered` | `coveredBy`, the key of an inline finding covered by this review wrapper. |
| `no_change` | Cite why no request remains, such as a verified existing answer or a comment that asks for no change. Use `already_fixed` when the author pushed the fix without answering. |
| `escalate` | A `reasonCode` below and evidence of the unresolved decision or scope boundary. |

The queue sends inline replies in their thread and conversation replies with the original review or comment link. Replies include the verified fixing SHA. Preserve journals on retries. Every human reviewer with a verified addressed reply gets a request even when their earlier review was at the final head. The publisher checks `requested_reviewers`, retries once if needed, and records the result. A pending request already visible in GitHub satisfies the readback.

## Escalations

Use these reason codes for a concrete unresolved item. The queue retains one lowercase line per reason, PR and head. Return newly recorded lines once to the coordinator. The digest retains the history.

| Code | Condition |
| --- | --- |
| `conflicting_feedback` | Reviewers give incompatible asks. |
| `product_decision` | A request needs a product or design decision. |
| `question_for_author` | A reviewer asks Alexis directly for an answer. |
| `out_of_scope` | A request exceeds the PR scope and cannot be split safely, including an ambiguous split target or a dependent patch. |
| `rounds_exhausted` | Both fixer rounds are consumed and a finding remains. |
| `pr_ci_failed` | Exact-head CI still fails for a PR-caused reason after both rounds. |
| `merge_conflict` | A merge conflict cannot be resolved safely. |
| `stop_list`, `mixed_stack` | The STOP list or stack ownership blocks the PR. |
| `request_failed` | The review request failed readback after the retry. |
| `split_disabled` | A reviewer explicitly requests a split with the flag disabled. |

Transient API failures, offlined hosts, an occupied slot, unrelated CI failures and external sign-off stay in the ledger or digest for reconciliation. They do not emit decision pings.

## Shared Mac slots

All three queues (`review-queue`, `respond-queue`, and `update-from-work`) use `respond-queue/scripts/shared_slots.py` and the same lock at `~/.codex/review-state/queue-slots.lock`. Claims hold it while checking and updating `respond-queue/state.json`, `review-queue/state.json`, and `update-from-work/state.json` under that root. Two slots cover the combined count of response analyzers and static PR reviews across all repositories. One slot covers the combined count of response fixers, live review runtimes, and `update-from-work` branch updates across all repositories, from setup through verified cleanup. A review waiting for its live slot reserves its `(repository, number)` PR identity across all queues and uses neither execution slot; identical PR numbers in different repositories do not collide as duplicate PRs, while legacy entries without `repository` default to `EnerZam/JouleMV`. A response or updater waiting for CI releases its live slot after verified cleanup. An active reservation for a PR prevents another worker from starting on that same `(repository, number)` PR in any queue.

Both queues also use the existing single heavy-command slot at `~/.codex/review-state/heavy/slot-0.lock` for builds, tests, installs and runtime starts. Keep the default `REVIEW_STATE_ROOT` and one heavy command slot in both workflows. The queue reservations cover workers and runtimes beyond individual commands. `--state` is for isolated tests with sibling queue directories under one temporary root.

Pause response wakes and reconcile active reservations before switching versions. Preserve state and history and replace the complete folder for each updated skill. Before resuming, check companion versions in `requirements.json`, verify the routine passes repository flags for targeted non-JouleMV jobs and follow-up commands, and check that the digest importer reads repository identity from each row.

## Durable digest schema (version 2)

Exact rolling index path: `/Users/alchambron/.codex/review-state/respond-queue/digest-index.json` (Markdown: `digest.md`).
Dated digest paths (Toronto date, with `pending_digest_dates` retry via `digest --retry-pending`): `/Users/alchambron/.codex/review-state/respond-queue/digest/YYYY-MM-DD.json` and `.md`.

The top-level object includes `schema_version: 2`, `date` (dated exports), `generated_at` (UTC ISO timestamp), `source` (recorded evidence), `prs` (one object per PR and feedback batch), `handoffs_by_kind` (`needs_decision`, `external_hold`, `infra_blocked`), `reservations` (all jobs, or only active jobs on dated exports), and `skips` (up to 200 recent rows with reason and optional URL, head, command and timestamp). PR-scoped rows carry `repository`, `number`, and `pr_key`. Use `owner/repo#N` in Markdown rows. The digest includes recorded `escalations`.

Each `prs[]` row includes `feedback_batch` (SHA256 hex), `head`, `fix_rounds` (0..2), `status` (`queued`, `active`, `analyzed`, `waiting_ci`, `ci_settled`, `no_push`, `completed`, `handoff`, `skipped`), `actions` (array), `commits` (pushed SHAs), `replies` (verified links), `re_request` (reviewer-to-readback object), `ci` (state, exact head and evidence), `handoff_reason` (string or null), `handoff_kind` (`external_hold`, `infra_blocked`, `needs_decision`, or null), and optional `updated_at`. A handed-off batch is terminal for automatic dispatch. Retain its unfinished respond ledger and drafts. New feedback starts a separate batch. A live reservation on the PR blocks concurrent work.

Each `reservations[]` row includes `token`, `phase`, `head`, `batch_key`, `run_dir` (absolute respond-all run path), `thread`, `status`, `started_at` and optional `finished_at`. Active reservations remain visible after crashes. To recover a lost token, match `pr_key`, phase, thread and run directory. Verify the worker, checkout writer and runtimes stopped and the journals were reconciled, then `finish` with that token. Digest snapshots describe CI observations recorded by the queue.
