#!/usr/bin/env python3
"""Small, read-only GitHub operations for the review-all coordinator."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

import history
import ledger
import render_results
from check_dependencies import require_dependencies
from collect_reviews import CollectionError, GitHub, repository_parts, save_json, verify_selection
from project_profiles import project_profile


def find_pr(data, repository, number):
    for pr in data["prs"]:
        if (pr["repository"], pr["number"]) == (repository, number):
            return pr
    raise ValueError("PR missing from ledger")


def prepare(path, repository, number, checkout, standards, requirements):
    """Index the immutable git objects once. Never depend on the checked-out branch."""
    repository_parts(repository)
    pr = find_pr(ledger.read(path), repository, number)
    if pr.get("reselection_required") or pr.get("acceptance_only") or pr["review"]["status"] == "blocked":
        raise ValueError("This revision is not eligible for static review")
    base, head = pr["base_sha"], pr["head_sha"]
    if not base or not head:
        raise ValueError("Missing pinned revisions")
    raw = path.parent / repository / str(number)
    target = raw / "review-inputs" / base / head
    target.mkdir(parents=True, exist_ok=True)

    def git(*args):
        return subprocess.check_output(["git", "-C", str(checkout), *args])

    merge_base = git("merge-base", base, head).decode().strip()
    names = git("diff", "--name-only", "--no-renames", "-z", merge_base, head)
    files = names.decode(errors="surrogateescape").split("\0")[:-1]
    patch = target / "changes.diff"
    with patch.open("wb") as stream:
        subprocess.run(["git", "-C", str(checkout), "diff", "--no-ext-diff", "--no-textconv",
                        "--binary", merge_base, head], stdout=stream, check=True)
    index = {
        "repository": repository, "number": number, "base": base, "head": head, "merge_base": merge_base,
        "commits": git("rev-list", "--reverse", f"{base}..{head}").decode().splitlines(),
        "files": files, "diff": str(patch), "raw": str(raw), "standards": standards,
        "requirements": requirements, "basis": pr.get("review_basis"), "history": pr.get("review_history"),
        "coverage_gaps": pr.get("coverage_gaps", []),
    }
    snapshot = json.loads((path.parent / "snapshot.json").read_text())
    original = find_pr(snapshot, repository, number)
    if (original["base_sha"], original["head_sha"]) != (base, head):
        raise ValueError("Snapshot drifted. Recollect before preparing inputs")
    index["missing_patches"] = original["coverage"].get("missing_patches", [])
    save_json(target / "index.json", index)
    return {"index": str(target / "index.json"), "files": len(files), "commits": len(index["commits"])}


def check_current(pr, api):
    current = ledger.require_pr(api, pr)
    if pr.get("selection"):
        verify_selection(pr["selection"], current, pr, api.host, pr["selection"]["login"])
    if (current["state"] != "open" or current.get("draft") is not False or
            (current["base"]["sha"], current["head"]["sha"]) != (pr["base_sha"], pr["head_sha"])):
        raise ValueError("PR eligibility changed. Replan before continuing")
    return current


def runtime_gate(path, repository, number, api, reproduction=None):
    data = ledger.read(path)
    pr = find_pr(data, repository, number)
    if (pr.get("reselection_required") or pr.get("pending_cleanup") or pr.get("resume_error")
            or pr["live"]["status"] not in ("pending", "blocked")):
        raise ValueError("Resolve stale evidence, completed stages or cleanup before startup")
    live = pr["live"]
    if (any(k in live for k in ("runtime_commit", "environment", "cleanup"))
            and render_results.cleanup_status(live) == "pending"):
        raise ValueError("Active runtime cleanup is outstanding")
    if api.get("user").get("login") != data["login"]:
        raise ValueError("Review account changed")
    retry = pr.get("acceptance_only")
    if retry:
        source = ledger.trusted_retry(pr["selection"], pr["review_basis"])
        allowed = {s["id"] for s in source["scenarios"] if s["status"] in ("blocked", "partial")}
        if any(s["id"] not in allowed for s in pr["scenarios"] if s["status"] in ("blocked", "partial")):
            raise ValueError("Retry exceeds previously planned acceptance")
    if reproduction:
        if pr["review"]["status"] != "pending" or pr.get("acceptance_only") or not reproduction.strip():
            raise ValueError("Focused reproduction requires a pending static candidate")
    elif (not retry and pr["review"]["status"] != "clean") or not any(
            s["status"] in ("blocked", "partial") for s in pr["scenarios"]):
        raise ValueError("Runtime requires clean static review and a saved unfinished scenario")
    current = check_current(pr, api)
    requested = data["login"].casefold() in {r["login"].casefold() for r in current["requested_reviewers"]}
    if bool(retry) == requested:
        raise ValueError("Direct review request changed. Replan before startup")
    return {"repository": repository, "number": number, "head": pr["head_sha"],
            "purpose": reproduction or "acceptance"}


def decision_candidate(item, login, api):
    """Check the live request against history, without fetching a second diff."""
    repo, number = item["repository"], item["number"]
    repository_parts(repo)
    key = history.key_of(repo, number)
    with history.locked() as directory:
        entry = history.read_state(directory)["prs"].get(key)
    kind, basis = history.classify(entry, item["head"], False)
    if (kind != "awaiting_decision" or item.get("kind") != kind or item["basis"].get("mode") != "decision"
            or basis["fromBase"] != item["base"] or not basis["previousRun"]
            or item["basis"].get("previousRun") != basis["previousRun"] or entry.get("closed")):
        raise ValueError("Decision does not match current history")
    candidate = {"repository": repo, "number": number, "base_sha": item["base"], "head_sha": item["head"],
                 "selection": {"host": api.host, "login": login, **{k: item[k] for k in ("repository", "number", "base", "head")}},
                 "review_basis": {**basis, "kind": kind}, **project_profile(repo)}
    current = check_current(candidate, api)
    reviewers = [r["login"] for r in current["requested_reviewers"]]
    if login.casefold() not in {name.casefold() for name in reviewers} or not current.get("updated_at"):
        raise ValueError("Cannot confirm outstanding direct request")
    candidate.update(title=current["title"], url=current["html_url"], requested_reviewers=reviewers,
                     state="open", draft=False, updated_at=current["updated_at"], coverage={"warnings": []})
    if "review_rounds" in item:
        candidate["review_rounds"] = item["review_rounds"]
    return candidate


def finalize(path, api, *, decision_only=False):
    data = ledger.resume(path, api=api)
    report = render_results.render(path, path.parent / "report")
    rendered = ledger.read(Path(report["results"]))
    incomplete = []
    for pr, shown in zip(data["prs"], rendered["prs"]):
        if (shown["freshness"] != "current" or pr.get("pending_cleanup") or pr.get("resume_error")
                or pr.get("reselection_required") or shown["live"].get("cleanup_status") == "pending"
                or shown["live"]["display_status"] != pr["live"]["status"]
                or shown["publication"]["display_status"] != pr["publication"]["status"]
                or pr["review"]["status"] not in history.DONE_REVIEW
                or pr["publication"]["status"] not in history.DONE_PUBLICATION
                or pr["live"]["status"] not in history.DONE_LIVE):
            incomplete.append(history.key_of(pr["repository"], pr["number"]))
        if decision_only:
            if incomplete or pr["review_request"]["status"] != "requested":
                raise ValueError("Decision evidence changed during refresh. Replan")
            current = check_current(pr, api)
            if (current.get("updated_at") != pr["decision_updated_at"] or
                    data["login"].casefold() not in {r["login"].casefold() for r in current["requested_reviewers"]}):
                raise ValueError("Request or discussion changed during decision reuse")
    collection = data.get("collection", {})
    if not collection.get("selection_complete", collection.get("complete", True)):
        incomplete.append("selection")
    history.record(path, incomplete=incomplete)
    return {"report": report["guide"], "warnings": report["warnings"], "incomplete": incomplete}


def decision(selection, output, api):
    """None is a safe fallback before creating the run. Never overwrite a previous ledger."""
    if not require_dependencies():
        raise ValueError("Incompatible review-all installation")
    if output.exists():
        raise FileExistsError(output)
    if (selection.get("searchComplete") is not True or not selection.get("selected") or
            any(i.get("basis", {}).get("mode") != "decision" for i in selection["selected"])):
        return None
    skipped = selection.get("skipped", [])
    excluded = {row["key"].casefold() for row in skipped if row.get("key")}
    keys = {history.key_of(row["repository"], row["number"]).casefold() for row in selection["selected"]}
    if excluded & keys or len(keys) != len(selection["selected"]):
        return None
    warnings = selection.get("warnings", []) + [f"{row.get('key')}: {row.get('reason')}" for row in skipped]
    login = api.get("user")["login"]
    if selection.get("host", "github.com") != api.host or login != selection["login"]:
        raise ValueError("Wrong account or host for selection")
    try:
        candidates = [decision_candidate(item, login, api) for item in selection["selected"]]
        snapshot = {"version": 1, "host": api.host, "login": login, "collected_at": ledger.now(),
                    "collection": {"complete": True, "warnings": warnings, "dispositions": skipped}, "prs": candidates}
        for candidate in candidates:
            probe = dict(candidate, pr_state="open", github_updated_at=candidate["updated_at"],
                         review_request={"status": "requested"})
            source_path, source = ledger.reuse_source(snapshot, probe)
            candidate["review_history"] = source.get("review_history", {})
            report_dir = source_path.parent / "report"
            if not all((report_dir / name).is_file() and (report_dir / name).stat().st_size
                       for name in ("summary.md", "scenario-guide.html", "inline-report.html")):
                return None
            rendered = ledger.read(report_dir / "results.json")
            if rendered.get("host", "github.com") != api.host or rendered["login"] != login:
                return None
            prior = find_pr(rendered, candidate["repository"], candidate["number"])
            if (prior.get("freshness") != "current" or prior["review"]["status"] != source["review"]["status"]
                    or prior["base_sha"] != candidate["base_sha"] or prior["head_sha"] != candidate["head_sha"]
                    or any(prior[k].get("display_status") != source[k]["status"] for k in ("live", "publication"))):
                return None
    except (ValueError, KeyError, TypeError, OSError, CollectionError):
        return None
    output.mkdir(parents=True)
    save_json(output / "snapshot.json", snapshot)
    path = output / "results.json"
    ledger.initialize(output / "snapshot.json", path)
    result = ledger.carry(path)
    if result["skipped"]:
        raise ValueError("Evidence changed. Replan with a fresh run")
    return finalize(path, api, decision_only=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    shortcut = commands.add_parser("decision")
    shortcut.add_argument("--selection", type=Path, required=True)
    shortcut.add_argument("--output", type=Path, required=True)
    for name in ("prepare", "runtime", "finalize", "checkpoint"):
        command = commands.add_parser(name)
        command.add_argument("--input", type=Path, required=True)
        if name in ("prepare", "runtime"):
            command.add_argument("--repository", required=True)
            command.add_argument("--number", type=int, required=True)
        if name == "prepare":
            command.add_argument("--checkout", type=Path, required=True)
            command.add_argument("--standards", action="append", required=True)
            command.add_argument("--requirements", action="append", required=True)
        if name == "runtime":
            command.add_argument("--reproduction", help="Specific pending finding requiring focused confirmation")
        if name == "checkpoint":
            command.add_argument("--ops", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "decision":
            selection = json.loads(args.selection.read_text())
            result = decision(selection, args.output, GitHub(selection.get("host", "github.com")))
            if result is None:
                print(json.dumps({"fallback": "Use normal collection"}))
                return 10
        else:
            if not require_dependencies():
                return 2
            path = args.input.resolve()
            api = GitHub(ledger.read(path).get("host", "github.com"))
            if args.command == "prepare":
                result = prepare(path, args.repository, args.number, args.checkout, args.standards, args.requirements)
            elif args.command == "runtime":
                result = runtime_gate(path, args.repository, args.number, api, args.reproduction)
            elif args.command == "checkpoint":
                ledger.apply_batch(path, json.loads(args.ops.read_text()), base_dir=args.ops.parent)
                result = ledger.summarize_ledger(path)
            else:
                result = finalize(path, api)
        print(json.dumps(result))
        return 2 if result.get("incomplete") else 0
    except (OSError, ValueError, KeyError, TypeError, CollectionError, subprocess.CalledProcessError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
