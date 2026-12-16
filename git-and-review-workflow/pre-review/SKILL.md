---
name: pre-review
description: Review local EnerZam/JouleMV changes before creating a PR or stack layer. Standalone $pre-review is read-only. In authorized delivery, verify and repair in-scope defects before PR classification. Use the feedback reference for subsequent human review analysis. Skip unrelated repositories and routine PR updates.
---

# JouleMV pre-review

## Choose the mode

- **Standalone** applies to `$pre-review`, a review-only request or an uncertain handoff. Read and report in chat. No edits, persistent reports, Git mutations, remote writes or application data changes. Use static evidence and existing results when a check would write. State what remains unverified.
- **Delivery** applies inside an authorized JouleMV implementation and new PR creation, including drafts and each layer. Run before the first push when possible, always before final PR classification and creation. Only the implementation owner can apply authorized fixes. Respect explicit user limits, including a publish-only request for an unchanged commit. No extra approval for ordinary in-scope repairs. An existing PR update, CI repair or feedback response does not start another pre-review.
- **Later feedback** on an owned JouleMV PR uses only [feedback.md](references/feedback.md) alongside the existing response workflow. Do not start reviewers, repair code or publish through that reference.
- Limit automatic use to `EnerZam/JouleMV`. Verify the target by repository identity, including the upstream for a fork. If origin differs, inspect manually against the verified target. An explicit request to skip, narrow or limit work takes precedence.

## Capture the change

Read applicable project instructions. Use the confirmed brief and acceptance criteria for this task, including exclusions, worked examples and existing behavior to preserve. If unavailable, identify the gap and review provable behavior. Do not invent a spec or reopen the ticket interview.

Resolve the intended integration ref or immediate stack parent from the request, stack plan or repository context. Use a unique known target. For an ordinary standalone JouleMV feature with no stack indicators, use local `origin/work` and disclose that assumption and freshness. Ask only if consequential ambiguity remains. For delivery verify the current base with the authorized host or Git remote. For local parents use the planned parent commit and recheck it at publication.

Run [plan.py](scripts/plan.py) from the worktree using the actual ref. Resolve the script relative to this SKILL.md. The examples assume the default installation. The helper only plans the review.

```sh
python3 ~/.codex/skills/pre-review/scripts/plan.py --base "$parent"
python3 ~/.codex/skills/pre-review/scripts/plan.py --base "$parent" --head "$candidate"
```

The first form covers the net working tree against the merge base, including nonignored new files. The second inspects a committed candidate alone. Use the form matching the requested scope. Review the index against HEAD with `git diff --cached` when staged changes differ from disk, including staged changes canceled by unstaged edits. Distinguish this from the net proposed diff. Inspect the actual patch with `git diff <merge-base> [<candidate>] --`, relevant untracked files and commit list. Protect secrets and exclude unrelated edits. If the working set contains unrelated changes, isolate the task by paths and hunks, list exclusions and verify the final committed diff independently. Never stage unrelated work. An empty selection means no change to review. A planner error needs a manual equivalent or an explicit coverage gap.

## Select and run checks

Use the matching sections of [checks.md](references/checks.md). The planner can also suggest examples from a private history index when available. The index stays outside the public repository. Ignore retired entries. History suggests tests. It cannot prove a current defect or supersede instructions.

Confirm the file hints against behavior and direct consumers. Add missed topics with repeated `--add` flags, drop irrelevant ones and promote high-impact shared changes. Use one local pass for genuine docs or copy changes. Check key parity, placeholders and intended wording. Expand if behavior or tooling changes.

For substantive changes use up to five independent read-only reviewers in fresh contexts, in waves within available slots. Combine related roles when helpful. Use the Standards and Spec method in the project’s `.agents/skills/joulemv-code-review/SKILL.md` with the selected local fixed point. Do not resolve a different PR from the branch or invoke a publication workflow. Use the host's native delegation rules and minimal context, excluding implementation reasoning and other reviewers' conclusions. Give each reviewer the same snapshot, patch scope, requirements, relevant checks and a bounded role. Forbid edits, nested delegation and external actions. If delegation is unavailable or restricted, cover the roles locally and disclose the limitation.

| Role | Question to answer |
| --- | --- |
| Standards | Which documented rule or scope boundary does this diff violate? Separate optional simplification. |
| Business rules | Which worked example, invariant, unit, role or exclusion fails? Calculate expectations independently. |
| Test quality | What plausible wrong implementation still passes? Check distinguishing inputs, real output and test selection. |
| Regression | Which adjacent consumer, existing record, stack layer or error path now behaves differently? |
| Runtime | Which smallest real interaction or isolated data case would distinguish the outcomes? Specify expected evidence. |

Require a changed location, trigger, expected and observed behavior, impact, evidence type and uncertainty for each candidate. The owner coordinates focused checks serially and states the question before execution. Standard changes need targeted checks for concrete uncertainties. For deep changes add relevant boundary data and a second consumer or failure path. Use authorized isolated fixtures only. Apply the project's screen, migration and browser guidance where relevant. Inspect the actual artifact when export behavior changes. Keep broad validation in hosted CI. Label a static trace, local test, browser observation and database result separately.

## Resolve and recheck

1. Deduplicate by cause. Compare with the base and trace the current caller or reproduce the smallest disputed case. Separate verified defects, demonstrated test gaps, mandatory rule violations, advice, existing problems and unverified concerns. A weak test alone says nothing conclusive about production correctness. Keep SQL process holds separate.
2. In standalone mode stop with findings. In delivery, repair confirmed in-scope issues and add focused regression coverage where applicable. Leave preference-only suggestions advisory. Surface any conflict with an explicit instruction, unresolved product decision or required out-of-scope change. Continue independent checks.
3. After each substantive repair batch, rerun affected checks and obtain a fresh independent review of the revised diff, including adjacent behavior beyond the original findings. Use at most **two repair rounds** per layer, including the final verification after round two. Do not reset the counter on a new SHA or recursive handoff. Stop early when clear. Never loop on an unavailable check.
4. Recompute the fingerprint before reporting. If the reviewed diff or parent moved, invalidate affected evidence and recheck. Before creation verify the committed candidate with the second form and `git diff --check <merge-base> <candidate> --`. Reconcile any differences with the reviewed content, including generated files. Recheck dependent layers after parent changes.

## Hand off

Give the pinned base, head and local scope, brief findings ordered by impact, fixes and rounds, checks with results, remaining risks, and one outcome.

- **Ready for PR** when no confirmed blocker remains and required pre-PR evidence is present. List optional gaps explicitly. Hosted CI and human approval are separate.
- **Blocked** for unresolved material defects, mandatory violations, missing required pre-PR evidence or an unstable candidate. State the precise next action. Optional runtime gaps alone do not block. Respect explicit draft or publication instructions and preserve outstanding gaps.
- **No change** for an empty candidate.

Return to the authorized parent workflow. It owns classification, accepted ticket criteria, publishing, linking and CI. Never approve, merge, post feedback or grant publication authority here. For authorized delivery only, retain the private record described in [feedback.md](references/feedback.md) so later feedback can be compared.
