# Coordinator operations

All examples use the checked installation’s `scripts/` directory. Run dependency checks first. Keep raw inputs private. Record the run’s UTC start before collection. The collector and decision shortcut each require a fresh output directory.

## Unchanged decisions

For an interactive selection of only decisions, use `coordinator.py decision --selection FILE --output RUN_DIR`. Exit 0 means a fresh report and history update. Display it and retain the user's outstanding decision. Exit 10 leaves the directory unused for ordinary collection. Exit 2 requires inspection of the checkpoint and a fresh eligibility check. Never rerun a publisher to repair a report. In mixed batches use normal collection and ledger carry. Inspect skipped entries and changed discussion before proceeding. For a queue reservation follow the queue dispatcher’s guard and finish procedure.

## Static review

After initialization and carry, run once per PR needing review, against a local repository containing both objects.

```sh
python3 coordinator.py prepare --input "$RUN_DIR/results.json" --repository "$REPO" --number "$N" \
  --checkout "$CHECKOUT" --standards "$STANDARDS" --requirements "$REQUIREMENTS"
```

Repeat the last two options for additional sources. Provide paths to pinned standards, ticket evidence or the bounded PR fallback, and prior closing commitments. The index points to the full binary-capable diff, changed paths, commits, missing patches and raw reviews and comments. Reviewers read the same inputs independently. Never truncate coverage to the index summary. If objects are missing, fetch exact revisions without switching branches or record a blocker.

Use `coordinator.py checkpoint --input RUN_DIR/results.json --ops FILE` for one atomic set of [phase updates](results-format.md#checkpoint-and-resume), including publication receipts after the authorized publisher’s readback. No helper submits reviews. Enter unfinished planned scenarios as blocked with an explicit reason before execution.

## Runtime

Immediately before allocating a runtime run `coordinator.py runtime --input RUN_DIR/results.json --repository OWNER/REPO --number N`. Save its receipt. Successful validation still requires the host's permissions, shared locks and any queue live slot and fresh guard. Defer dependency installs, builds, cloning and service starts until a clean review needs unfinished acceptance. Never start on a stale or blocked result.

A concrete pending finding may need minimal confirmation before classification. Record the trigger and reason with `--reproduction "specific candidate and observable consequence"`, obey the same ownership and slot rules, collect only the needed evidence, then clean up. Never use this for speculative setup. Honor explicitly requested extra testing separately and record its scope. Continue independent static work while another PR tests.

## Delivery

Use `coordinator.py finalize --input RUN_DIR/results.json` to refresh, render and record. Resolve incomplete entries before claiming completion. Keep both HTML files, Markdown, rendered JSON and copied evidence. Retain historical links as prior work. Resume interrupted ledgers directly. Never replace them with a new selection.

## Optional token accounting

When Codex transcripts are available, use the following operations with `python3 token_usage.py --run-dir "$RUN_DIR"`. Missing telemetry never delays testing or handoff.

1. After the ledger exists, use `--start "$START"` with the previously captured UTC time. Supply `--coordinator SESSION_ID` if CODEX_THREAD_ID does not identify the actual worker. On an immediate decision open and close around the captured interval after the helper returns.
2. Register each actual child rollout with `--child SESSION_ID` and repeat `--pr OWNER/REPO#N` for its assignments. Leave shared work unassigned. Mark phase transitions with `--phase static`, `--phase acceptance` and `--phase reporting`. Do not use queue tokens or dispatcher IDs as worker IDs.
3. Use `--close --markdown` at handoff. Provide `--peer OTHER_RUN_DIR` for overlapping work outside sibling directories at first close. Use `--markdown` alone for repeat exports. Counts freeze on first measurement. If a child ID or interval is unavailable, disclose the coverage gap.
4. For a genuine continuation close any interrupted interval with `--close --cutoff LAST_KNOWN_UTC` if known. Open a new interval and use `--aggregate` for combined reporting. A ledger refresh alone does not open a new invocation. Label legacy estimates, partial transcripts and account-wide limit changes.
