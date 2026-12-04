#!/usr/bin/env python3
"""Version and verification helper for the joulemv-sql-style skill.

Run from inside a JouleMV checkout.

  claims              print origin/work's highest version and the versions open PRs hold
  next --count N      print the lowest contiguous run of N free versions above origin/work
  check               run the repository's CI migration guard on the working-tree file
  dry-run [--schema]  apply the working-tree file to a local schema, then ROLLBACK

claims, next and check fetch origin/work and every open PR head into refs/sql-style/pr/.
The current branch's own PR is excluded; pass --exclude N when gh cannot detect it.
"""

import argparse
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SQL_PATH = "src/main/sql/update-tenant.sql"
BASE = "origin/work"
REF_NS = "refs/sql-style/pr/"
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
FALLBACK_PSQL = "/Library/PostgreSQL/18/bin/psql"


def run(cmd, *, env=None, input_text=None, check=True, cwd=None):
    result = subprocess.run(cmd, text=True, capture_output=True, env=env, input=input_text, cwd=cwd)
    if check and result.returncode:
        sys.exit(f"{' '.join(cmd[:3])} failed: {result.stderr.strip()}")
    return result


def git(*args, env=None, check=True):
    return run(["git", *args], env=env, check=check).stdout


def repo_root():
    return Path(git("rev-parse", "--show-toplevel").strip())


def load_guard(root):
    path = root / ".github/scripts/check_sql_migrations.py"
    if not path.exists():
        sys.exit(f"Missing {path}. Update the branch from work first.")
    spec = importlib.util.spec_from_file_location("check_sql_migrations", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module, path


def version_key(version):
    return tuple(int(part) for part in version.split("."))


def file_at(ref):
    result = run(["git", "show", f"{ref}:{SQL_PATH}"], check=False)
    return result.stdout if result.returncode == 0 else ""


def parse_versions(guard, text, label):
    try:
        return [item.version for item in guard.parse_migrations(text)]
    except guard.MigrationError as error:
        print(f"warning: {label}: {error}; its versions were skipped", file=sys.stderr)
        return []


def own_pr_numbers(extra):
    numbers = set(extra)
    result = run(["gh", "pr", "view", "--json", "number"], check=False)
    if result.returncode == 0:
        numbers.add(json.loads(result.stdout)["number"])
    return numbers


def fetch_open_prs(exclude):
    git("fetch", "--quiet", "origin", "work")
    branch = git("rev-parse", "--abbrev-ref", "HEAD").strip()
    listing = run(["gh", "pr", "list", "--state", "open", "--limit", "500", "--json", "number,headRefName"])
    own = own_pr_numbers(exclude)
    numbers = sorted(
        pr["number"] for pr in json.loads(listing.stdout)
        if pr["number"] not in own and pr["headRefName"] != branch
    )
    for ref in git("for-each-ref", "--format=%(refname)", REF_NS).split():
        git("update-ref", "-d", ref)
    specs = [f"+refs/pull/{number}/head:{REF_NS}{number}" for number in numbers]
    for start in range(0, len(specs), 50):
        git("fetch", "--quiet", "origin", *specs[start:start + 50])
    return numbers, sorted(own)


def collect_claims(guard, numbers):
    base = set(parse_versions(guard, file_at(BASE), BASE))
    if not base:
        sys.exit(f"No migration versions found in {BASE}:{SQL_PATH}")
    held = {}
    for number in numbers:
        for version in parse_versions(guard, file_at(f"{REF_NS}{number}"), f"PR #{number}"):
            if version not in base:
                held.setdefault(version, set()).add(number)
    return max(base, key=version_key), held


def command_claims(guard, args):
    numbers, own = fetch_open_prs(args.exclude)
    base_max, held = collect_claims(guard, numbers)
    print(f"{BASE} highest version: {base_max}")
    print(f"excluded (this branch's PR): {', '.join(f'#{n}' for n in own) or 'none detected'}")
    print(f"open PRs compared: {len(numbers)}")
    for version in sorted(held, key=version_key):
        print(f"{version}: " + ", ".join(f"#{n}" for n in sorted(held[version])))


def command_next(guard, args):
    if args.count < 1:
        sys.exit("--count must be at least 1")
    numbers, _ = fetch_open_prs(args.exclude)
    base_max, held = collect_claims(guard, numbers)
    prefix, last = base_max.rsplit(".", 1)
    start = int(last) + 1
    while any(f"{prefix}.{start + offset}" in held for offset in range(args.count)):
        start += 1
    run_versions = [f"{prefix}.{start + offset}" for offset in range(args.count)]
    print(f"{BASE} highest version: {base_max}")
    print("contiguous free run: " + " ".join(run_versions))
    print(f"next template version: {prefix}.{start + args.count}")


def working_tree_commit(root):
    blob = git("hash-object", "-w", str(root / SQL_PATH)).strip()
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, GIT_INDEX_FILE=os.path.join(tmp, "index"))
        git("read-tree", "HEAD", env=env)
        run(["git", "update-index", "--index-info"], env=env, input_text=f"100644 {blob}\t{SQL_PATH}\n")
        tree = git("write-tree", env=env).strip()
    return git("commit-tree", tree, "-p", "HEAD", "-m", "joulemv-sql-style working-tree check").strip()


def command_check(guard_path, root, args):
    numbers, _ = fetch_open_prs(args.exclude)
    commit = working_tree_commit(root)
    cmd = [sys.executable, str(guard_path), "--base-ref", BASE, "--head-ref", commit]
    for number in numbers:
        cmd += ["--other-ref", f"PR #{number}={REF_NS}{number}"]
    result = subprocess.run(cmd, cwd=root)
    sys.exit(result.returncode)


def read_env(root):
    candidates = [root / ".env"]
    porcelain = git("worktree", "list", "--porcelain").splitlines()
    if porcelain and porcelain[0].startswith("worktree "):
        candidates.append(Path(porcelain[0].split(" ", 1)[1]) / ".env")
    for path in candidates:
        if path.exists():
            values = {}
            for line in path.read_text().splitlines():
                match = re.match(r"\s*(?:export\s+)?([A-Z_][A-Z0-9_]*)\s*=\s*(.*)$", line)
                if match:
                    values[match.group(1)] = match.group(2).strip().strip("'\"")
            return path, values
    sys.exit("No .env found in this checkout or the main worktree; cannot locate the local database.")


def command_dry_run(root, args):
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", args.schema):
        sys.exit("--schema must be a bare SQL identifier")
    env_path, values = read_env(root)
    match = re.match(r"jdbc:postgresql://([^:/?]+)(?::(\d+))?/([^?]+)", values.get("DB_URL", ""))
    if not match:
        sys.exit(f"DB_URL in {env_path} is not a jdbc:postgresql URL")
    host, port, database = match.group(1), match.group(2) or "5432", match.group(3)
    if host not in LOCAL_HOSTS:
        sys.exit(f"Refusing dry-run: DB_URL host {host} is not local.")
    psql = shutil.which("psql") or FALLBACK_PSQL
    if not Path(psql).exists():
        sys.exit("psql not found")

    lines = (root / SQL_PATH).read_text().splitlines()
    commits = [index for index, line in enumerate(lines) if line.strip() == "COMMIT;"]
    if len(commits) != 1 or not lines[0].startswith("SET search_path"):
        sys.exit("Expected a first-line SET search_path and exactly one COMMIT; line. Dry-run aborted.")
    lines[0] = f"SET client_min_messages TO warning;\nSET search_path TO {args.schema};"
    lines[commits[0]] = "ROLLBACK;"

    env = dict(os.environ, PGPASSWORD=values.get("DB_PASS", ""))
    base_cmd = [psql, "-X", "-v", "ON_ERROR_STOP=1", "-h", host, "-p", port,
                "-U", values.get("DB_USER", "postgres"), "-d", database]
    applied = run(base_cmd + ["-Atc", f"SELECT version FROM {args.schema}.database_version_history"],
                  env=env, check=False)
    if applied.returncode:
        sys.exit(f"Local database unavailable: {applied.stderr.strip()}")
    done = set(applied.stdout.split())
    guard, _ = load_guard(root)
    pending = [v for v in parse_versions(guard, "\n".join(lines), SQL_PATH) if v not in done]
    print(f"{database}.{args.schema} via {env_path}: will run then roll back {len(pending)} block(s): "
          + (" ".join(pending) or "none"))

    result = run(base_cmd + ["-q"], env=env, input_text="\n".join(lines) + "\n", check=False)
    output = (result.stdout + result.stderr).strip().splitlines()
    print("\n".join(output[-25:]) or "(no output)")
    print("dry-run passed: every pending block ran and was rolled back" if result.returncode == 0
          else f"dry-run FAILED (psql exit {result.returncode}); nothing was committed")
    sys.exit(result.returncode)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("claims", "next", "check"):
        command = sub.add_parser(name)
        command.add_argument("--exclude", type=int, action="append", default=[],
                             help="PR number to leave out of the comparison (this branch's PR)")
        if name == "next":
            command.add_argument("--count", type=int, required=True)
    dry_run = sub.add_parser("dry-run")
    dry_run.add_argument("--schema", default="t1")
    args = parser.parse_args()

    root = repo_root()
    os.chdir(root)
    if args.command == "dry-run":
        command_dry_run(root, args)
        return
    guard, guard_path = load_guard(root)
    if args.command == "claims":
        command_claims(guard, args)
    elif args.command == "next":
        command_next(guard, args)
    else:
        command_check(guard_path, root, args)


if __name__ == "__main__":
    main()
