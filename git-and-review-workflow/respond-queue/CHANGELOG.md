# Changelog

## 1.6.0

- Select actionable commented reviews, inline comments and PR issue comments alongside current human change requests.
- Keep post-feedback pushes eligible and verify earlier fixes per finding, with replies and confirmed reviewer re-requests.
- Persist feedback IDs by head, verified publication, deferred draft requests and deduplicated escalation reasons.
- Add three draft modes and an opt-in, exact-patch workflow for reviewer-requested PR splits.
- Preserve shared slots and enforce the permanent JouleMV STOP list.

## 1.5.1

- Treat `feat/joulemv-consumption` as an integration branch in `EnerZam/EnerZam_UI_React` so its open PR does not enter ownership checks for feature PRs targeting it. Mixed-author feature stacks remain excluded.

## 1.5.0

- Discover eligible feedback across the five mapped EnerZam repositories and scope a sweep with `--repo` or `--number`. Workers use the target repository's mapped checkout. Missing or invalid checkouts surface in the plan and digest.
- Qualify reservations, batches, and digest rows by `owner/repo#N`. Migrate legacy JouleMV state on use and keep JouleMV as the default for commands that take a single PR.
- Apply local response and review queue exclusions during planning, claims, and write guards. The shared slot caps and two-fix-round limit continue to apply.

## 1.4.0

- `scripts/shared_slots.py` now scopes duplicate-PR reservation checks by `(repository, number)` (defaulting missing `repository` to `EnerZam/JouleMV` for backward compatibility with legacy state files and single-repo callers) while keeping the exact same combined `static: 2` and `live: 1` caps across all repositories and queues.
