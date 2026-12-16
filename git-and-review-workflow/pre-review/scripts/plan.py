"""Read a local JouleMV change and suggest scenarios. Never edits or publishes."""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

REFS = Path(__file__).resolve().parents[1] / "references"
# File paths are hints. Add behavior-specific topics after inspecting the diff.
TOPICS = {
    "locale": r"locale|i18n|translation|report|export|csv|summary|portfolio|/api/|language",
    "state": r"frontend/src/(api|screens|hooks|shared)|cache|dashboard|report|export",
    "calculation": r"calcul|saving|demand|consumption|invoice|energy|emission|constant|projection|meter|formula|regression|utility|tariff|portfolio|billing",
    "time": r"time|(?<!up)date|range|period|annual|monthly|fiscal|invoice|plot|chart|formula|projection|schedule",
    "access": r"permission|access|auth|audit|role|login|usage|user|controller|session",
    "concurrency": r"save|mutation|queue|import|job|session|worker|retry|edit|assignment",
    "migration": r"src/main/sql/|migration|update-tenant",
    "parser": r"pars|import|export|csv|excel|formula|scanner|compiler|upload",
    "ui": r"\.tsx$|\.css$|frontend/src/(screens|shared|router)|chart|modal|dialog",
    "ci": r"^\.github/|^cicd/|docker|workflow|pom\.xml|package\.json|build\.",
}
ROLES = ["Standards", "Business rules", "Test quality", "Regression", "Runtime"]


def git(*args):
    return subprocess.check_output(
        ["git", "--no-optional-locks", *args],
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"},
    )


def resolve(ref):
    return git("rev-parse", "--verify", "--end-of-options", ref+"^{commit}").decode().strip()


def paths(*args):
    return [os.fsdecode(p) for p in git(*args).split(b"\0") if p]


def local_hash(name):
    path = Path(name)
    mode = path.lstat().st_mode
    if stat.S_ISLNK(mode):
        data = os.fsencode(os.readlink(path))
    elif stat.S_ISREG(mode):
        with path.open("rb") as f:
            h = hashlib.sha256()
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        data = h.digest()
    else:
        raise ValueError(f"Inspect unsupported local entry separately: {name!r}")
    return hashlib.sha256(str(mode).encode() + data).hexdigest()


def snapshot(base_ref, head_ref):
    # No remote access. A missing origin is allowed for isolated review fixtures.
    os.chdir(os.fsdecode(git("rev-parse", "--show-toplevel").rstrip(b"\n")))
    if b"origin" in git("remote").splitlines():
        origin = git("remote", "get-url", "origin").decode().strip()
        if not re.search(r"^(?:(?:https?|ssh|git)://)?(?:[^/@]+@)?github\.com[:/]EnerZam/JouleMV(?:\.git)?/?$", origin, re.I):
            raise ValueError("Origin is not EnerZam/JouleMV. Verify the repository before review.")
    base, head = resolve(base_ref), resolve(head_ref or "HEAD")
    bases = git("merge-base", "--all", base, head).decode().splitlines()
    if len(bases) != 1:
        raise ValueError("No unique merge base")
    start = bases[0]
    args = [start, head] if head_ref else [start]
    flags = ["--no-ext-diff", "--no-textconv", "--no-renames", "--ignore-submodules=none"]
    tracked = paths("diff", *flags, "--name-only", "-z", *args, "--")
    extra = {}
    staged = []
    if not head_ref:
        if git("ls-files", "--unmerged", "-z"):
            raise ValueError("Resolve the unmerged index before reviewing a combined change")
        staged = paths("diff", *flags, "--cached", "--name-only", "-z", "HEAD", "--")
        extra = {p: local_hash(p) for p in paths("ls-files", "--others", "--exclude-standard", "-z")}
    digest = hashlib.sha256(git("diff", *flags, "--binary", "--full-index", *args, "--"))
    if staged:
        digest.update(git("diff", *flags, "--cached", "--raw", "--no-abbrev", "HEAD", "--"))
    digest.update(json.dumps([base, start, head, extra], sort_keys=True).encode())
    if (base, head) != (resolve(base_ref), resolve(head_ref or "HEAD")):
        raise ValueError("Base or head moved during planning. Re-run.")
    return dict(base=base, merge_base=start, head=head, scope="commit" if head_ref else "worktree",
                fingerprint=digest.hexdigest(), tracked=tracked, untracked=list(extra), staged_vs_head=staged)


def history_path():
    history = Path.home() / ".codex/review-state/pre-review/EnerZam/JouleMV/history.csv"
    if history.is_file():
        return history
    # Support the original personal installation without copying its data to source.
    local = Path.home() / ".codex/skills/pre-review/references/history.csv"
    return local if local.is_file() else None


def examples(files, topics):
    history = history_path()
    if history is None:
        return {}
    files = set(files)
    words = set(re.findall(r"[a-z0-9]{4,}", re.sub(r"([a-z])([A-Z])", r"\1 \2", " ".join(files)).lower()))
    words -= {"test", "tests", "main", "frontend", "java", "json", "data", "service", "shared", "screens"}
    seen = {}
    with history.open(encoding="utf-8-sig") as source:
        for row in csv.DictReader(source):
            if not all(row.get(key) for key in ("topic", "pr", "comment", "file", "subject")):
                continue
            if not row["pr"].isdigit() or not row["comment"].isdigit():
                continue
            topic = row["topic"]
            if topic not in topics:
                continue
            overlap = words.intersection(re.findall(r"[a-z0-9]+", row["subject"].lower()))
            # Prefer a file match or more than one shared keyword to generic word overlap.
            score = (row["file"] in files, len(overlap) if len(overlap) >= 2 else 0,
                     topic == "tests" and "calculation" in topics and "zero" in row["subject"].lower())
            if topic not in seen or score > seen[topic][0]:
                link = f'https://github.com/EnerZam/JouleMV/pull/{row["pr"]}#discussion_r{row["comment"]}'
                seen[topic] = score, dict(subject=row["subject"], source=link)
    return {topic: value for topic, (score, value) in seen.items() if any(score)}


def plan(files, added):
    if not files:
        return dict(level="empty", roles=[], topics=[], examples={})
    copy = all(re.fullmatch(r"frontend/src/locales/(en|fr|es)\.json", f) or
               (f.endswith(".md") and not f.endswith(("AGENT.md","AGENTS.md","SKILL.md"))) for f in files)
    topics = {"core", *added}
    if copy and not added:
        if any(f.endswith(".json") for f in files):
            topics.add("locale")
        level, roles = "light candidate", ROLES[:2]
    else:
        topics.add("tests")
        for key, pattern in TOPICS.items():
            if any(re.search(pattern, f, re.I) for f in files):
                topics.add(key)
        deep = {"migration", "access", "calculation", "concurrency", "time"} & topics
        level = "deep" if deep else "standard"
        roles = ROLES if topics - {"core", "tests", "ci"} else ROLES[:4]
    try:
        matches = examples(files, topics)
    except (OSError, UnicodeError, csv.Error):
        print("Private history unavailable. Using the bundled scenarios.", file=sys.stderr)
        matches = {}
    return dict(level=level, roles=roles, topics=sorted(topics), examples=matches)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, help="Intended immediate parent ref or SHA")
    parser.add_argument("--head", help="Committed revision only. Default includes working changes")
    parser.add_argument("--add", choices=sorted(TOPICS), action="append", default=[])
    args = parser.parse_args()
    snap = snapshot(args.base, args.head)
    result = plan(snap["tracked"] + snap["untracked"] + snap["staged_vs_head"], args.add)
    print(json.dumps({**snap, **result}, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(f"Cannot plan review: {error}")
