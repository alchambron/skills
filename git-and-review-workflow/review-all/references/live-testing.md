# Isolated feature testing

Read before preparing a runtime for the PR's planned acceptance scenarios. Use the manual guide's scenarios and expected outcomes, then execute them; do not stop at generating a checklist or reaching a login page.

## First run on another machine

Use this installation's bundled `scripts/` and `assets/`, not paths copied from the author's machine. The bundled runtime and scenario helpers require macOS/Linux (or a compatible Unix environment), Python 3, Git and authenticated `gh`; browser scenarios also require Node/npm. Read the target runtime's documented prerequisites and run the JouleMV helper's `doctor` when that profile applies. A missing tool, test database or login is a setup blocker to resolve, not permission to skip acceptance.

Read the resolved `manual-test-guide` skill and its saved scenario plan before execution. An empty helper cache is normal: create the needed helpers from the pinned source and documented local configuration. Reuse only helpers verified against this repository's current contract. Obtain test credentials through the host's secure input flow when documented local configuration provides none. If no secure input tool exists, ask the user to populate the documented local configuration privately and then verify access; do not request secrets in chat. Never copy the author's secrets, database, session or private fixture IDs.

Resolve browser policy from the current host. The bundled headless runner is the normal scripted engine for `review-all`, including outside T3 Code where allowed. T3-specific Navigator and inline HTML tools are required only on hosts that expose them, subject to their fallback rules. Missing agent delegation means run runtime preparation and scenarios serially in the current agent, retaining the same receipts and cleanup. Missing inline HTML tools means deliver the standalone generated report.

## Target runtime

The default is a detached disposable worktree at the exact reviewed PR head, outside the user's checkout. Label all evidence `pr-head-only`. When the user asks for integration testing, build an isolated merge of the pinned base and head; verify both parents. Abort conflicts and report the integration limit rather than resolving them as part of review. A live deployed site is relevant only when its exact revision is verified and its mutation scope is authorized.

Apply the [runtime gate](coordinator.md#runtime) before any build, service or database clone. At pinning only check prerequisites. A PR needing executable live acceptance gets one bounded runtime and two kinds of children:

- **Runtime child**, one per PR. Use `reasoning_effort: "medium"` when supported; runtime setup is mechanical. It prepares the worktree and runtime, seeds the fixtures every scenario shares, proves a real login and API read, saves the login session, and writes `RUN_DIR/runtime/OWNER--REPO-N/runtime.json`. It returns without running scenarios, leaving the runtime up. Up to two runtimes exist at once, each for a different repository, on a 16 GB machine shared with the browser and other threads. Builds, dependency installs and runtime startup take the shared heavy slot below.
- **Scenario children**, up to three per PR and four on the machine. They are fresh-context native children, started once `runtime.json` exists and their scenarios are planned. Use `reasoning_effort: "medium"` when replaying saved scenario scripts unchanged on `incremental` or `retry` runs; keep `high` for first-time scenario authoring and failure classification. Each owns a disjoint set of scenario IDs and the fixtures it creates, and runs its scenarios as scripts (below). It never starts, restarts or stops the runtime; it reports a dead runtime to the coordinator.

Put scenarios that change shared state in one child and run them in sequence: tenant or user settings, the shared login session (logout, another login, another role), and records another scenario reads. Every other scenario creates its own fixture records, named with its scenario ID. Children own distinct worktrees, ports, cloned databases, tabs and result files.

`runtime.json` holds `repository`, `number`, `headSha`, `frontendUrl`, `backendUrl`, `storageState` (the saved session file, mode 0600), `params` for scripts (tenant, fixture IDs), the helpers README path, `worktree`, and `stop`, the exact cleanup command. It holds no credentials. After the PR's scenario children finish, the coordinator runs `stop` and records the cleanup receipt. The coordinator gathers results and owns GitHub publication.

Use the host's worktree ownership rules for delegated checkouts. Pass the repository and pinned revision through supported delegation options; do not create a child's checkout in the shell when the host owns isolation. When the target repository cannot be delegated with those options, prepare and test it in the current agent using an owned detached checkout, or record the unsupported setup as a blocker.

Reuse verified saved helpers before writing new ones. Login, database, fixture and polling scripts live in `~/.codex/review-state/review-all/helpers/OWNER/REPO/` across runs, each listed in that directory's `README.md` with one usage line. This is a local cache, not a required preinstalled dependency; create it when absent. Read an existing README and a helper's `--help`, and inspect its source when needed to verify compatibility or fix it. A new helper goes there with its README line, so the next run can reuse it. Script helpers are `.mjs` modules exporting functions that take the runner's `t` (login, open a dialog, read a grid); scenario scripts import them by the current machine's resolved path. Print only the lines needed from snapshots, logs and API responses; save the full output to a file in the child's result directory.

## Run scenarios as scripts

Write each scenario as one script, `RUN_DIR/scenarios/OWNER--REPO-N/ID.mjs`, using the contract at the top of `scripts/scenario_runner.mjs`, then run it:

```sh
python3 "$SKILL_DIR/scripts/scenario_run.py" run --script "$SCRIPT" --runtime "$RUNTIME_JSON" \
  --out "$RUN_DIR/scenarios/OWNER--REPO-N/ID"
```

The runner executes the whole scenario in the skill's own headless Chromium (pinned Playwright, installed on first use) and prints one JSON line: status, checks passed, failed check names, failed step, screenshots and failure evidence. Exit 0 is a pass, 1 a failed check, 2 a stopped script. Each expected outcome is a `t.check` or `t.waitFor`; a script without checks is an error. Wrap actions in `t.step`, so a stopped script saves a screenshot and the page's ARIA tree.

On exit 2, read the saved ARIA tree and screenshot and decide. A script defect (wrong locator, missing wait) is fixed and rerun. A product defect is the scenario's failure, with that evidence. Take locators from the ARIA tree rather than probing the page one action per step. On exit 1, the failed checks are the observations to classify.

Open every screenshot used as evidence with the image viewer and check that it is legible and shows the final outcome. Record the script path as the scenario's `script` and the result file as `result`. A later `incremental` or `retry` run replays the previous run's `script` for each scenario it reruns, editing it only where the new commits changed the flow.

The runtime child logs in once, with a login script run with `--save-session RUN_DIR/runtime/OWNER--REPO-N/session.json`, and records that file as `storageState`. JouleMV revokes a user's older tokens at each new login, so scenario children share this session and never log in again as that user. A scenario that needs a logout, a new login or another role uses its own seeded user, in the shared-state group.

The T3 Code Navigator remains for scenarios the user asks to watch and for checks the script cannot judge, such as layout at several widths; record which scenarios used it.

## Start the runtime

Choose the target's [project profile](project-profiles.md) before preparing a runtime. For JouleMV only, from the disposable worktree run this skill's bundled helper:

```sh
python3 "$SKILL_DIR/scripts/agent_run.py" doctor
python3 "$SKILL_DIR/scripts/heavy_lock.py" --label runtime-start -- \
  python3 "$SKILL_DIR/scripts/agent_run.py" start --schema-mode current
```

`heavy_lock.py` holds the machine-wide heavy slot only while the runtime builds and starts, so it never overlaps a respond-all fixer's build; wrap WebSynco builds and installs the same way.

Choose `current` only when the reviewed change adds no tenant SQL migration and the existing cloned schema can exercise its behavior. It clones local data unchanged and does not verify migration execution. For SQL migration changes, choose `--schema-mode migrate`; a migration failure remains a blocker unless the actual prerequisite can be corrected within the owned fixture scope. Do not bypass the migration being tested. For backend-only PRs whose acceptance scenarios are purely technical (API/SQL/service checks with no browser UI scenarios), pass `--skip-frontend` to `agent_run.py start` so Vite and `frontend/node_modules` are not prepared or started. By default `agent_run.py` tries fast PostgreSQL template cloning (`createdb -T`) with automatic fallback to parallel directory-format `pg_dump`/`pg_restore`, caches clean-tree backend WAR builds by backend tree hash, disables external notification transports, uses private Vite caches, and records commit/schema mode in its receipts.

Read the command's current `--help`, JSON and logs paths rather than caching ports, JDK requirements or source database names. Require the returned commit to match the intended target, verify the checkout has no unexpected source edits, and save it as `live.runtime_commit` with `live.scope` and `live.environment`. For an integration commit, save its verified parents as `live.integration_parents`. Keep these fields distinct from the PR pins and any dependency repository revisions. HTTP responsiveness, including a legacy `/login` 401, is transport readiness only; real credential login and actual API data must succeed before any feature scenario passes. A missing dependency or server prerequisite is a concrete blocker, not a reason to claim a test succeeded.

For WebSynco React, follow the profile's paired frontend/backend runtime procedure and owned database clone. Record both revisions and the tenant/schema; the standard shared `wt` backend is not isolated test data. Other repositories need their own verified startup procedure. For backend-only changes without a UI, provide technical acceptance checks using the actual changed code and suitable local dependencies. For notification changes, a loopback SMTP collector can prove the message/query behavior without external delivery; identify fixture-schema, scheduler and delivery limits. Do not present mocked network data as live backend evidence.

## Unblock execution

Treat a startup or scenario failure as a decision point. Inspect the exact error and the target's documented prerequisites, then perform the necessary reversible remediation already authorized by the task: for example, install the pinned dependency with existing authorized registry access, create owned runtime directories, select a supported local toolchain, correct isolated runtime configuration, or seed disposable records in the ownership-checked test clone. Retry the affected check after a concrete change; preserve earlier attempts and stop repeating an unchanged failure. Keep the reviewed source, lockfile requirements, migration under test, shared services and source databases intact. An adapter or fixture that substitutes for behavior under test limits the evidence; it cannot establish that behavior passed.

Check documented local configuration and existing session authorization before asking again. If progress needs genuinely missing information, a secret, or permission beyond the granted scope, ask promptly with the specific dependency and affected checks. Use the host's secret-request tool for credentials, feeding its private result directly to the authorized consumer; never request secret values in chat. A pending request is not authorization. Continue independent scenarios, PRs and evidence work while waiting.

Keep the blocker open and keep involving the user until it is verified resolved. After each response or reported action, retry the affected prerequisite and check the result; if it still blocks progress, explain the remaining dependency and ask for the next specific input or action. An unanswered, dismissed or timed-out request is not resolution or authorization. Follow up on unresolved requests at the next progress checkpoint or resumption, bundling related blockers and avoiding repeated unchanged prompts. When independent work is exhausted, give a checkpoint with the exact pending user action and wait using the host's supported interaction mechanism. Do not declare the affected work complete or silently defer it; only the user's explicit pause, cancellation or acceptance of that deferral ends the unblocking loop. Preserve the blocker and evidence for resumption.

Record each failure and remediation attempt in the affected scenario's structured `actual` or the shared runtime's `live.environment`, with evidence references: command/action and exact nonsecret error, attempted change and retry result, affected/unverified checks, remaining dependency and user action, and cleanup performed or pending. Use the existing ledger fields rather than inventing a pass to clear a blocker.

## Browser and fixtures

Scripted scenarios run in the headless runner above. Use the built-in T3 Code Navigator `preview_*` for interactive browser work, following the current host instructions for available tools and permitted fallback. Start with `preview_status`; reuse a suitable tab owned by the current agent or unclaimed, and call `preview_open` only when needed. Keep the returned `tabId` on every subsequent call. Never drive a human-owned tab or another agent's tab. Each concurrently testing child owns one tab and reuses it across scenarios and PRs where safe; when a new tab is needed, prevent reuse of another child's tab with `reuseExistingTab: false`. Prefer semantic locators from fresh snapshots.

Include this contract in every launched or delegated brief that permits Navigator use. Coordinate sequential work through an agent with browser access when a child lacks it. Correct actionable arguments and follow the host's retry/fallback conditions; quote the exact error before an allowed fallback. A missing browser capability limits the affected browser checks: retain the blocker, request necessary user action promptly, and continue independent authorized work. Browser fallback grants no additional access, publication or approval permission. Static-only scopes do not require browser work.

Read development credentials privately from the target project's documented source or current user session and feed them directly to the login tools; if unavailable, use the secret-request procedure above. Never print values, tokens, complete environment files or credential-bearing logs. Test permissions according to that project's policy, including any explicit frontend-gate deferral; backend authorization still requires real server evidence. Controlled client-state simulations may help diagnosis but do not prove backend authorization.

Prefer existing records, then disposable test records in the owned clone. Seed boundary data or change a test account's role only inside that clone with explicit database identity checks. Record the fixture and restoration. Create necessary disposable fixtures when the authorized clone and canonical definitions support them. Missing original tickets, production accounts, language controls, root fixtures, or rich data remain visible coverage gaps after applicable setup attempts; request any necessary missing input promptly. Distinguish seed/schema skew from defects in the reviewed change; compare canonical source definitions where IDs or types are uncertain.

## Evidence

For each scenario save its stable ID, preconditions, verified route, concrete actions, expected and observed result. Plan every distinct changed user flow and directly affected regression during static review. A known defect blocks dependent checks; run independent high-risk checks when useful and retain deferred scenarios as blocked with their reason. Continue useful independent checks after a failure; mark dependent checks blocked with a reason. An unavailable screenshot alone does not turn an independently observed behavior into a fabricated pass or failure.

Save a screenshot for each visible observed outcome: `t.shot` in a script, `preview_snapshot({tabId,save:true})` in the Navigator, or the equivalent capture from a host-authorized fallback. Inspect the saved image for legibility **and agreement with the final rendered outcome**. A crisp screenshot of an earlier state is not proof. Wait for the relevant values, resize if useful, and retry capture at most twice; then retain page/API evidence and mark visual evidence unavailable. Save no blank frames as acceptance pictures.

Copy each downloaded export into the run evidence directory immediately, before another download can evict it. Verify its filename and relevant contents, such as rows, amounts, headers and click-time timestamp. Retain the file and verification description. Display precision and export precision are separate expectations unless the feature spec ties them together.

Use unique scenario IDs; distinguish variants and keep retried attempts under one final outcome. Mark a scenario `pass` only when its required behavior and variants were exercised with supporting evidence. Use `partial` for exercised subcases with unverified required steps, `blocked` for unexecuted checks with a concrete dependency, `observed` when behavior lacks an acceptance judgment, and `spec_gap` when a missing requirement prevents that judgment. A reproduced acceptance defect is `fail`, even when other checks remain. Keep convention observations, preexisting behavior and environmental blockers distinct from verified new defects. Report review outcomes and acceptance counts separately; completed static reviews never imply finished runtime coverage.

## Classify failed scenarios

A scenario's `fail` result records unmet acceptance behavior; the publication decision requires a separate, explicit judgment. For each failure, compare the pinned base/head and the PR's requirements, reproduce or trace the trigger and consequence, and record the classification and supporting evidence in the scenario's existing `actual` field. Resolve each failure as one of these:

- **Verified actionable PR defect:** the change introduces the failure or breaks a behavior promised by the PR. Publish it, or link equivalent existing feedback after checking its content and revision relevance.
- **Inherited behavior outside the PR contract:** show that the failure predates the change and that the PR neither newly exposes it nor promises to correct the affected behavior. Explain why no new review is required.
- **Environment failure:** identify the prerequisite and affected checks, retain the evidence, and follow the unblocking loop. Environment failure alone is not a product finding.
- **Unresolved attribution or requirement:** state the missing comparison, reproduction or spec evidence and pursue it. Keep publication disposition pending until resolved or explicitly deferred by the user; do not conclude `not_required` from uncertainty.

An inherited helper or rendering bug can still violate a newly introduced flow or export contract. Its age alone is insufficient reason to dismiss it: check whether the changed caller or promised behavior now depends on it. For example, when a PR promises exports that match displayed month names, verify a language change with the grid still open; stale cells and newly localized exports require validation against that promise even if cell memoization predates the patch.

Preserve the failed acceptance result when deciding that no new blocking review is warranted; record the reason separately. For each failed scenario, reconcile the final disposition with the PR's `review` and `publication` records and the user-facing summary. A PR can have no verified new review finding and still have failed acceptance checks; explain both outcomes explicitly.

## Cleanup and failure handling

After any start attempt, run the target profile's cleanup in a finally-style path: the runtime child cleans up when its own setup fails; otherwise the coordinator runs `runtime.json`'s `stop` once the scenario children finish. JouleMV uses the same helper's `stop` from the owned worktree; WebSynco uses its recorded owned backend/frontend processes, database and checkouts. Verify the owned database was dropped and server processes stopped; inspect `status` or ownership-checked process/database evidence if the receipt is ambiguous. An `already_stopped` result is sufficient only when owned resources are confirmed absent. Cleanup receipts pin the database endpoint and process ownership from startup. If ownership cannot be verified, retain the receipt and report cleanup pending; do not reconstruct ownership from a changed environment file. Legacy receipts without an endpoint require manual ownership verification before cleanup. Never stop another thread's runtime or drop a source/shared database.

Remove the detached worktree, including privately copied `.env` files, only after cleanup succeeds and evidence has been retained outside it. A copied helper or bounded test adapter may diagnose a startup incompatibility; record exactly what it changes. Prefer the bundled schema-mode/readiness controls over ad hoc patches, and keep PR source untouched.

Report failed cleanup explicitly and retain ownership metadata for a safe retry. A runtime watchdog is a backstop, not a cleanup receipt.
