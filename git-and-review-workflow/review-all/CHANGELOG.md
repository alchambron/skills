# Changelog

## 1.6.0

- Check the selected account, repository and both revisions throughout collection, reuse and recovery. Keep unfinished interactive acceptance visible after a request clears.
- Share a pinned input index, gate runtime setup on a saved plan and refresh evidence before recording history. Reuse unchanged decisions without review or runtime children.
- Account for individual invocations and overlapping jobs. Label partial measurements. Add offline benchmark cases and paired scoring.
- Retain existing command formats and the five companion ranges. Recollect older selections that cannot prove the selected revisions.

## 1.5.1

- Updated the review-queue companion documentation for its score-based loop check.

## 1.5.0

- Added **Follow-up review convergence and scope discipline** rules to `SKILL.md`: follow-up reviews after prior `CHANGES_REQUESTED` rounds focus on verifying prior findings and regressions in new commits without expanding scope, honor prior closing commitments/checklists, and escalate whack-a-mole or architectural loops to Alexis (`publication.status: not_requested` with recommended direction) instead of posting endless incremental `REQUEST_CHANGES` reviews.
- `scripts/collect_reviews.py` now summarizes prior `CHANGES_REQUESTED` reviews authored by the reviewer (since any latest `APPROVED` review) and unresolved thread count into `review_history` on every collected PR, and preserves `review_rounds` metadata passed in a queue selection.
- `scripts/ledger.py` preserves `review_history` and `review_rounds` on `init` and reports `prior_changes_requested` in `summary`.
- `scripts/render_results.py` displays prior `CHANGES_REQUESTED` round counts and `publication.reason` for escalated `not_requested` reviews in `summary.md`.

## 1.4.0

- `scripts/render_results.py` now writes `summary.md` alongside `scenario-guide.html`, `inline-report.html`, and `results.json`, and supports `--print-markdown` so coordinators (including `review-queue`) can emit the complete review verdict, `file:line` findings, live acceptance scenarios, GitHub review links, and HTML report links inline as Markdown in the T3 thread.
- Updated `SKILL.md` and `references/results-format.md` to document `summary.md` inline delivery and clarify that same-head `discussion` re-requests must either post a fresh review or escalate with an explicit ping to Alexis rather than silently ending as `publication: reused`.
