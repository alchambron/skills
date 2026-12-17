# Offline evaluation

## Reproduce

Run the following in the candidate's scripts directory with Python 3.9+ and Git. No GitHub credentials, service, app database or installed browser needed. The optional embedded report DOM tests need Node.

```sh
python3 -m unittest test_history test_collect_reviews test_ledger test_selection_safety \
  test_render_results test_coordinator test_token_usage test_token_invocations test_benchmark \
  test_agent_run test_scenario_run.UnitTests test_check_dependencies test_skill_versions
(cd ../../review-queue/scripts && python3 -m unittest test_queue test_queue_digest)
python3 benchmark.py "$PRIVATE_TMP/replay"
```

Use an empty private directory for each evaluation. Only share the generated `inputs/` and the corresponding version's review instructions with a fresh reviewer. Keep the key, scoring script, other answers and the historical source outside its inputs. The snippets are synthetic minimal changes. Treat the stated contract as complete. Ask for the case ID, trigger and concrete defect or a clean verdict. Use the same model, effort, tool access and input order for both versions. Repeat independently at least three times. Never publish a replay review or run the production queue.

The chart case tests the difference between saved local clock values and normalized dates. The filter case covers an existing disallowed condition. Invoice and fixture cases cover missing assertions and suppressed request failures. Each has a fixed control. Code-level tests separately cover dependency and technical exemptions, missing patches, multi-repository identity, drift, re-requests, retries, decisions, reservation contention, digest retries and overlapping telemetry.

## Adjudicate

Map each supported finding to the matching root cause in the private key. Give each unsupported claim a distinct stable ID. Collapse duplicates. Supply an array with one object per case, version and trial to `python3 benchmark.py "$PRIVATE_TMP/replay" --score "$PRIVATE_TMP/trials.json"`. Example row:

```json
{"version":"candidate","trial":1,"case":"CASE_ID","findings":[]}
```

Use versions `baseline` and `candidate`. Score each independent test set separately. Inspect missing detections, false positives and lost catches, especially behavioral failures versus test gaps. Precision is undefined when there are no findings. Never substitute a zero measurement for missing data.

## Matched operational replays

To measure costs, use isolated state, fake GitHub responses, identical local objects and disposable fixtures. Pin each workload's host, repository, previous and current revisions, requirements, available evidence and required scenarios. Keep caches and model settings comparable. Include a clean dependency change, unchanged decision, interrupted acceptance, changed discussion and mixed batch. Use a separate manifest per workload with the same case IDs for both versions. For cost-only workloads the key can map each ID to an empty object. Record optional `elapsed_seconds`, `cached_input`, `uncached_plus_output` and `coordinator_tokens` only when known. Measure wall time from invocation through handoff and separately from collection through report. Recompute both token baselines with the same interval rules, excluding incomplete traces from savings claims.

Compare medians, ranges and sample sizes. Investigate any lost detection, increased false positives or clean live slowdown above 10%. Target 50% reductions in time and uncached input plus output for unchanged decisions and 20% lower uncached input plus output for fresh reviews. Static packet scores and corrected counter attribution do not establish operating cost or live acceptance performance.
