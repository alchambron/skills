---
name: joulemv-sql-style
description: Rewrite this branch's new update-tenant.sql migration blocks in Bahareh's house style, renumber them past open PRs, and verify them with the CI version guard and a local rollback run.
disable-model-invocation: true
---

# JouleMV SQL house style

Bahareh has owned `src/main/sql/update-tenant.sql` since the start, and her blocks define the **house style**. Conform the current branch's new migration blocks to it, so the file reads as if she wrote them.

Run inside the JouleMV checkout of the branch to fix. `SKILL_DIR` below is this skill's folder. Edit `src/main/sql/update-tenant.sql` only; any other file needs the user's yes first (step 3). Leave the result uncommitted for the user to review.

This skill adds style on top of the repository's policy. Read the policy first: `.agents/skills/joulemv-sql-migrations/SKILL.md`, and `AGENT.md#nls-translation-queries` when a block adds an `_nls` table.

## Steps

1. **Scope.** Run `git fetch origin work`, then `git diff origin/work...HEAD -- src/main/sql/update-tenant.sql`. List each new block: version, line, and the objects it touches. Done when every added or changed line belongs to a listed block or to the trailing template. A changed block that also exists on `origin/work` is merged history: restore it from `origin/work` and carry the intended change into a new block. With no diff, report "nothing to conform" and stop.

2. **Mark frozen blocks.** A new block is **unapplied** unless the PR description or the user says it reached test, staging or production. Preview databases are disposable and don't count. A **frozen** (applied) block keeps its version and SQL, and corrections go in a new block. Unapplied blocks are free to merge, reshape and renumber.

3. **Check tenant fit.** `update-tenant.sql` runs once per tenant schema, in every environment. Flag each new block that:
   - creates or changes objects outside the tenant schema, other than the shared `root.` application tables (`root.permission`, `root.role_permission`, `root.app_user`, `root.app_role`);
   - runs only in some environments (`current_setting(...)`, environment flags, or any guard beyond the version check);
   - serves one environment's tooling (test data, operations support).

   For each flag, propose where the SQL belongs instead, such as a test-only SQL file run by the test step in `cicd/production/migrate-tenants.sh`, and ask the user. Move it only on a yes; otherwise keep it and still apply the house style. Done when every new block is marked tenant-fit or carries the user's decision.

4. **Reshape.** Apply every rule in [House style](#house-style) to every unapplied block. Change a column name, type or table shape the application reads only when `git grep` shows no code depends on it, or the user agrees to the code change; otherwise list it as a kept difference and name the code involved. Done when each rule has been checked against each block, and each remaining difference is listed with its reason.

5. **Renumber.** Count the unapplied blocks (N) and run `python3 "$SKILL_DIR/scripts/migration_versions.py" next --count N`. It prints the lowest **contiguous run** of versions above `origin/work`'s highest that no open PR holds; the CI guard rejects a version another open PR uses. Assign the run in file order, then set the trailing template to the version it prints after the run. `claims` lists who holds which version.

6. **Verify.**
   - `python3 "$SKILL_DIR/scripts/migration_versions.py" check` runs the repository's CI migration guard on the working-tree file against `origin/work` and every open PR. It must print `Migration versions checked`.
   - `python3 "$SKILL_DIR/scripts/migration_versions.py" dry-run --schema t1` applies the file to the local database named in `.env` inside one transaction that ends in `ROLLBACK`. It must exit 0. It refuses a non-local `DB_URL`, psql meta-commands, and any transaction control besides the file's own `START TRANSACTION` and final `COMMIT`. It still executes the file's SQL as the `.env` user, so run it only after step 4 has read every new block. A failure inside a block this branch didn't add is reported, not fixed. When no local database answers, skip and say so.
   - `git status --short` lists only the files the user approved.

   Pass `--exclude <PR number>` to `check`, `next` and `claims` when the output shows this branch's own PR was not excluded.

7. **Report**, per block: old and new version, rules applied, differences kept and why, tenant-fit flags with the user's decision, and both verification results.

## House style

Each rule names exemplar versions. When a shape is unclear, read the exemplar with `grep -n "'<version>'" src/main/sql/update-tenant.sql`.

### Block skeleton

Copy the commented template at the end of `origin/work`'s file, restoring it if the branch edited it. The layout, including the tab before `INSERT`:

```sql
DO $$
DECLARE
    v_new_version TEXT := '1.1.N';
BEGIN
    IF NOT EXISTS (SELECT 1 FROM database_version_history WHERE version = v_new_version) THEN

        <statements, indented 8 spaces>

    	INSERT INTO database_version_history (version) VALUES (v_new_version);
    END IF;
END;
$$;
```

The version check is the whole guard. Blocks are separated by one blank line. New blocks go after the last block, before the template and the final `COMMIT;`. The file's first `SET search_path` line and `START TRANSACTION;` stay as they are.

### Grouping (1.1.11, 1.1.50 to 1.1.56)

- Tables that form one structure are created together in one block, each in its final shape.
- Each replaced function gets its own block.
- A change to an object created by an unapplied block of the same branch is folded into the creating block.

### Tables and types (1.1.11, 1.1.27, 1.1.109, 1.1.121)

- Ids and references: `integer` or `INT`; `bigint` for high-volume log and dataset tables.
- Codes and names: `character varying(n)`. Free text: `text`. Values: `numeric` or `double precision`. Flags: `boolean DEFAULT false`. Times: `timestamp without time zone`. Days: `date`.
- Generated ids come from a sequence: `CREATE SEQUENCE IF NOT EXISTS seq_<table>_id;` and `<table>_id integer NOT NULL DEFAULT nextval('seq_<table>_id'::regclass)`.
- A set of values users see is a lookup table with a `code` column plus a `_nls` table and its `_res` view (1.1.109). A `CHECK (column IN (...))` stays only for internal status codes the UI never lists; report it as a kept difference.
- Use the idempotent forms: `CREATE TABLE IF NOT EXISTS`, `CREATE SEQUENCE IF NOT EXISTS`, `CREATE INDEX IF NOT EXISTS`, `ADD COLUMN IF NOT EXISTS`.

### Constraints and indexes (1.1.11, 1.1.64, 1.1.121)

- Name every constraint and declare it after the columns: `CONSTRAINT pk_<table> PRIMARY KEY (...)`, `CONSTRAINT fk_<table>_<column> FOREIGN KEY (<column>) REFERENCES <parent> (<column>)`, `CONSTRAINT uq_<table>_<columns> UNIQUE (...)`.
- Every column holding another table's id gets a named foreign key, including user ids to `root.app_user (user_id)` (1.1.64).
- Indexes are named `idx_<table>_<columns>`.

### Grants (1.1.27, 1.1.64)

- Right after each `CREATE SEQUENCE`: `GRANT USAGE ON SEQUENCE <sequence> TO JOULEMV_DATABASE_USER;`
- Right after each `CREATE TABLE`: `GRANT SELECT, INSERT, UPDATE, DELETE ON <table> TO JOULEMV_DATABASE_USER;`. A branch that deliberately withholds `DELETE`, for journal or audit history, keeps the narrower grant; report it.

### Functions and triggers (1.1.7, 1.1.50, 1.1.121, 1.1.126, 1.1.127)

- `CREATE OR REPLACE FUNCTION name(...) RETURNS ... AS $BODY$ ... $BODY$ LANGUAGE plpgsql;`
- When the argument list or return type changes, start with `DROP FUNCTION IF EXISTS name(<old argument types>);`.
- Triggers: `DROP TRIGGER IF EXISTS <trigger> ON <table>;`, then `CREATE TRIGGER`.
- Long functions carry short numbered step comments (`-- 1) Pull raw formula values`), as in `curtailment_scheduler` (1.1.126).

### Root tables and seed data (1.1.71)

- Qualify shared tables with `root.`.
- Seed rows with explicit ids and `ON CONFLICT (...) DO NOTHING`, so every tenant run repeats safely.

### Comments (1.1.11, 1.1.121)

- Before each object: `-- TABLE <name>`, or `-- <object>` followed by `-- #### Sequence`, `-- #### Table`, `-- #### Index`, `-- #### Function` or `-- #### Trigger`.
- Inline `--` comments explain non-obvious logic. Feature, environment and deployment context goes in the PR description.
