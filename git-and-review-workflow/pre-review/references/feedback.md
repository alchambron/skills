# Compare later feedback

## Delivery record

Only in authorized delivery, after verifying the committed candidate, save a small private Markdown summary outside the repository at `~/.codex/review-state/pre-review/EnerZam/JouleMV/<full-head-sha>/<full-base-sha>.md`. Use actual Git SHAs and private permissions (umask 077). Preserve prior runs. Include the merge base, fingerprint, scenario IDs, expected vs observed outcomes, untested reasons, repair count and recommendation. Add the PR URL once the parent has created it. Keep personal data, credentials, raw diffs, customer records and comment bodies out. Report storage failures without blocking publication. No record for a standalone read.

For disputed findings, include the affected criterion or invariant, trigger, base and final outcomes, evidence and disposition. Mark missing comparisons explicitly. Keep unresolved findings visible even when the repair limit is reached.

## After a human review

During an already authorized analysis of feedback on an owned JouleMV PR, use the review and diff already available. No extra watcher or publication. Follow the calling workflow's scope and output contract. Include the comparison in the private handoff only. In a machine-readable queue, preserve its schema and use an allowed private report, otherwise omit the extra output.

1. Match the PR, layer and reviewed head with the delivery record. Check the parent and intervening changes. When history is absent or ambiguous, label attribution unknown. Never assume the latest commit was reviewed. A regression introduced after handoff is separate from a pre-review miss.
2. Count distinct human issues once. Exclude bots, duplicates, approval holds and purely stylistic preferences. Verify the failure existed on the handed-off version. Separate a missed scenario, a weak assertion, an unexecuted check, a finding raised but incorrectly dismissed, a known reported risk and changed requirements. Compare the actual consequence before labeling it a known risk.
3. For a recurring issue, look for the same underlying failure in the optional private history or another verified review. Suggest one concrete addition or refinement with source links, applicable diff, setup, action, observable result and the closest existing scenario. Prefer extending an existing check. If a reviewer conflicts with an explicit user decision, flag that conflict.
4. Propose the learning privately. Do not silently edit any skill, memory, automation, PR or public reply. Avoid indefinite follow-up. The ordinary response workflow retains its own permissions.
