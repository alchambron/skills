# JouleMV review scenarios

Use these scenarios as leads. Choose cases that exercise the current diff within the allowed scope. Confirm a defect only when a trace or reproduction connects the change to a wrong outcome. Record missing evidence separately. Keep preferences advisory.

## core Scope and adjacent behavior

- Compare each claim with the immediate layer. Identify both the promised change and an existing behavior that must survive. Watch for unrelated workflow or shared-tool edits. A different name or smaller helper is optional unless a documented rule or concrete failure applies.
- Follow one changed value from storage through the API and UI to another consumer. Compare save, reload, chart and export for the same record. Include a legacy record if the representation changed.

## tests Could an incorrect implementation pass?

- Predict a plausible wrong result. Give a second, excluded meter a distinctive nonzero value and verify that including it would break the assertion. Assert the evaluator’s output and row count. Rereading seeded inputs can hide a broken calculation. Demonstrating a weak test establishes a test gap only.
- For screen tests use the actual component and recorded HTTP fixture. Compare recorder coverage, nullability and fractional values with the real response. For SQL, distinguish checking text from running the production query on an authorized isolated database. For lazy screens verify the first render from a cold start.

## locale Translated data and exports

- For copy alone, compare requested wording, placeholders and affected language keys. Check route labels when the route changes. Skip unrelated runtime checks.
- Choose records with distinct English and French names. Filter to two known invoice IDs, switch language without navigating, wait for the refetch and download. Verify translated headings and server values, identical selected IDs in the table and file, and preserved numeric types. Check both cache identity and table state across remounts.

## state Cache and incomplete results

- Keep a report open. Save a change to a source rate, assignment or constant that should alter the result. Compare the same period in the open view, after reopening and after a fresh request. Trace query keys and invalidation paths if they disagree.
- Pair an empty history with valid current metrics. Fail one source while the others succeed. Keep unaffected values visible, distinguish failures from empty results and verify retry.

## calculation Energy, units and missing values

- Calculate expected results independently for the same period at meter and building level. Vary the unit, catalog variant, rate effective date and invoice selection. Check conversion before pricing, rounding and aggregation.
- Contrast zero, null and a missing day. Test overlapping or equally covered invoices in both orders. Check the chosen components come from the intended invoices, count coverage once and verify recovery as an incomplete month leaves the rolling year.

## time Calendar boundaries and instants

- Choose different browser and site zones. Test local midnight, a skipped hour and both occurrences of a repeated hour. Compare saved instants, plotted order, latest value and reload. Preserve distinct observations where required.
- Check the first and last included dates by hand. For a rolling date picker, count distinct dates. Include leap day when mapping to a different year.

## access Permissions and audit history

- Compare an authorized empty portfolio, a viewer and a denied selection. Check UI visibility against server behavior, ensuring a denied write leaves data unchanged. Client simulation alone cannot verify the server.
- For tracking changes, trace the actual sign-in or download path. Compare successful and rejected attempts, including a failed full-row load. Verify expected event count, outcome and permitted actor, tenant and entity metadata.

## concurrency Response order and retries

- Delay save A, open edit B, then finish A. Confirm the correct row changed and B retained its draft. Follow a successful delete with a failed refresh. Stale controls should stay unavailable.
- For idempotent jobs, replay an accepted request after losing its response and after a later failure. Verify stable identity and a single accepted attempt.

## migration Tenant upgrades and stack order

- Compare new versions with the current target and each parent. Check sequential order, including descendants after a renumber or base refresh. Preserve already applied versions. Keep SQL review holds separate from defects.
- For upgrade-sensitive changes use an authorized disposable tenant at the prior schema with existing constraints and representative history. Verify the upgrade preserves records, installs the intended objects once and handles subsequent runs according to the migration guard.

## parser Files and expressions

- Import a quoted decimal comma, a grouped amount and a mismatched unit. Compare stored values with expected amounts or documented validation. Open exported files and check editable identifiers remain literal while numbers stay numeric.
- For expression changes, contrast a valid function with a same-named constant and quoted text. Compare validation and evaluation. For a cutoff, test adjacent values and confirm both reach the intended branch.

## ui Interaction and layout

- When a table infers controls from data, repeat the same action with a valid first row and with a leading placeholder. Keep a distinct valid row later. Check which control appears and what it matches. For example, with ISO dates and a 12-hour clock, a later raw time of `13:05` displays as `01:05 PM`. In a text filter, type `01:05 PM` and verify the matching row stays visible, unrelated rows disappear and clearing restores the original set. If a date picker appears, select the day and verify membership. Compare the results even when both versions choose the same control.
- Check long localized chart labels and focused range handles at the affected width. Keep titles, dates and times readable. Use distinct IDs with identical names to check selection.
- Open a nested picker or mobile panel using the keyboard. Check focus, Escape, the parent draft and restored focus. Check reduced motion if animation changed.

## ci Workflow selection and retries

- Trace a representative changed path through trigger filters, job conditions and the actual test command. Confirm it selects the intended test. Separate predicted selection from observed hosted results.
- For coordination changes, trace two PRs sharing a commit, a newer push and a partial rerun. Verify results stay attached to the intended PR and revision, and unrelated successful jobs retain valid evidence.
