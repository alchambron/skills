---
name: ticket-status
description: "Turn a ticket screenshot or list into a live GitHub PR status table with authors and who acts next. Use for ticket status checks, review or fix ownership, and refreshes of an earlier ticket list."
---

# Ticket Status

Report read-only in the current conversation. A status request authorizes lookup only.

## Match the tickets

Read all visible IDs and descriptions across the supplied screenshots or text. Preserve prefixes and leading zeros, deduplicate overlapping rows, and retain first-seen order. On a refresh, reuse the requested ticket set and fetch fresh GitHub data. If an ID is unclear, flag that row and continue with the rest.

Use the repository the user specifies. Default `JMV-*` to `EnerZam/JouleMV` even from another workspace. For other prefixes, use the project context or supplied links. Ask for the repository only if the target is genuinely ambiguous.

Search open, draft, merged and closed PRs. Check titles, branches, bodies and ticket wording. Verify ambiguous matches against the changed files. Prefer active follow-ups over historical merges. Inspect every relevant stack layer and linked dependency. A merged test PR into an open feature branch leaves the ticket open.

## Decide who acts next

Check the current head, author, draft state, latest human decisions, requested reviewers, replies and unresolved findings. Check conflicts and CI for outstanding author work. Follow pagination when it could change the result. Use current evidence over prior summaries.

- **🟡 Waiting for review** — Name the requested human reviewer(s), or `Unassigned` if none is assigned. A published fix followed by a re-review request belongs here even if the old changes-requested decision persists, unless newer feedback requires another fix.
- **🔴 Waiting for fix** — Name the PR author or explicit fix owner for outstanding changes, an unpublished fix, or unfinished draft work. Use the latest human exchange to distinguish an actual fix from a request for another person's sign-off. A bot comment alone does not establish a human request.
- **🟢 Approved** — All active layers have effective approval. Use `—` for Responsible unless a confirmed blocker needs an owner. Approval alone makes no claim about CI or mergeability.
- **🟣 Merged** — All relevant work reached the intended integration branch. Use `—` for Responsible.
- **⚪ No PR** — A completed search found no matching PR. Use `—` for PR, Author and Responsible. Use `⚪ No matching PR*` for a misleading ticket-number match and add one short linked footnote. Distinguish `⚪ Closed` for closed, unmerged work and `⚪ Unverified` for missing access or insufficient evidence.

For a mixed stack, show the first blocking action and its owner. Link the blocking PR and summarize the other layers in the PR cell, for example `+ 6 approved PRs`. For independent PRs with different authors, keep the links and names in corresponding order.

## Return the table

Use exactly these columns, one row per distinct ticket, sorted by the status order above. Preserve input order within each group. Link each displayed PR number to its actual GitHub URL. Use `You` for Alexis (`alchambron`), `Arash` for `arashj`, and verified first names or GitHub logins for others. Keep Author and Responsible independent.

| Ticket | PR | Author | Status | Responsible |
|---|---|---|---|---|
| JMV-IM-000 | [#123](https://github.com/EnerZam/JouleMV/pull/123) | You | 🟡 Waiting for review | Arash |

Replace the example with live rows. Return just the table and any essential ambiguity footnote. Omit ticket descriptions, counts, CI detail and recommendations unless requested.
