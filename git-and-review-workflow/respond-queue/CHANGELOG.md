# Changelog

## 1.5.0

- Discover eligible feedback across the five mapped EnerZam repositories and scope a sweep with `--repo` or `--number`. Workers use the target repository's mapped checkout. Missing or invalid checkouts surface in the plan and digest.
- Qualify reservations, batches, and digest rows by `owner/repo#N`. Migrate legacy JouleMV state on use and keep JouleMV as the default for commands that take a single PR.
- Apply local response and review queue exclusions during planning, claims, and write guards. The shared slot caps and two-fix-round limit continue to apply.

## 1.4.0

- `scripts/shared_slots.py` now scopes duplicate-PR reservation checks by `(repository, number)` (defaulting missing `repository` to `EnerZam/JouleMV` for backward compatibility with legacy state files and single-repo callers) while keeping the exact same combined `static: 2` and `live: 1` caps across all repositories and queues.
