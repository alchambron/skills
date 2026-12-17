#!/usr/bin/env python3
"""Report the tokens a review-all run used, in total and per PR, from Codex rollout transcripts.

Usage: token_usage.py --run-dir RUN_DIR [--sessions-root DIR] [--output FILE] [--markdown]

For new runs use --start UTC, register each --child SESSION [--pr OWNER/REPO#N], then --close.
Only registered sessions are counted. Overlapping jobs share events equally by session ID.
Legacy unmarked runs are estimated from a review task and bounded by the next user turn.
Writes RUN_DIR/token-usage.json by default and prints a compact JSON summary, or with --markdown the table for the
final response. Reads local files only.
"""

import argparse
import datetime as dt
import json
from pathlib import Path
import re
import sys

import token_invocations as inv
from token_invocations import FIELDS, parse_time


def empty():
    return {field: 0 for field in FIELDS}


def add(target, usage):
    for field in FIELDS:
        target[field] += usage[field]


def totals(usage):
    return {**usage, "uncached_input_tokens": usage["input_tokens"] - usage["cached_input_tokens"]}


def first_brief(text):
    """The plaintext task of a T3-delegated session; native sub-agent briefs are encrypted."""
    for line in text.splitlines():
        if '"role":"user"' not in line.replace(" ", ""):
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        for part in (record.get("payload") or {}).get("content") or []:
            value = part.get("text") or ""
            if value and not value.startswith(("# AGENTS", "<")):
                return value
    return None


def task_patterns(pr):
    """PR identity inside a native task name, e.g. runtime_JouleMV_1847 or scenario-WebSynco-79-b."""
    repository = re.escape(pr["repository"].split("/", 1)[1])
    return re.compile(rf"(?<![A-Za-z0-9]){repository}[_-]+{pr['number']}(?!\d)", re.IGNORECASE)


def candidate_files(root, start, end):
    day = start.date() - dt.timedelta(days=1)
    while day <= end.date() + dt.timedelta(days=1):
        directory = root / f"{day:%Y}" / f"{day:%m}" / f"{day:%d}"
        if directory.is_dir():
            yield from sorted(directory.glob("rollout-*.jsonl*"))
        day += dt.timedelta(days=1)


def pr_patterns(pr):
    owner, repository = pr["repository"].split("/", 1)
    number = pr["number"]
    escaped = re.escape(owner) + r"[/-]{1,2}" + re.escape(repository)
    return re.compile(
        rf"{re.escape(pr['repository'])}/pull/{number}(?!\d)|{re.escape(pr['repository'])}#{number}(?!\d)"
        rf"|{escaped}[/-]{number}(?![\d])", re.IGNORECASE)


def read_prs(run_dir):
    ledger = json.loads((run_dir / "results.json").read_text(encoding="utf-8"))
    return [{"key": f"{pr['repository']}#{pr['number']}", "repository": pr["repository"], "number": pr["number"],
             "url": pr.get("url")} for pr in ledger.get("prs", [])]


def collect(run_dir, sessions_root, problems=None):
    """Unmarked histories need evidence of the review task as well as the run path."""
    problems = set() if problems is None else problems
    problems.add("Legacy invocation boundaries and ownership inferred")
    given = Path(run_dir).expanduser()
    run_dir = given.resolve()
    prs = read_prs(run_dir)
    collected = parse_time(json.loads((run_dir / "results.json").read_text())["collected_at"])
    spellings = {str(given.absolute()), str(run_dir)}
    for spelling in list(spellings):
        if spelling.startswith(str(Path.home()) + "/"):
            spellings.add("~" + spelling[len(str(Path.home())):])
    named = re.compile("(?:" + "|".join(map(re.escape, spellings)) + r")(?=/|\s|$|[\"'])")
    candidates, children, delegates = [], {}, {}
    for path in candidate_files(Path(sessions_root), collected, collected):
        try:
            session = inv.read_session(path, legacy=True, defer_children=True)
        except (OSError, EOFError, ValueError, TypeError, AttributeError):
            continue
        sid = session["id"]
        if not sid or not session["start"]:
            continue
        if session["parent"]:
            children[sid] = session
            continue
        turns = [(stamp, brief) for stamp, line in session["messages"] if (brief := first_brief(line))]
        for i, (start, brief) in enumerate(turns):
            end = turns[i + 1][0] if i + 1 < len(turns) else session["end"] + dt.timedelta(microseconds=1)
            if not any(start <= stamp < end and named.search(line) for stamp, line in session["messages"]):
                continue
            if start <= collected < end and re.search(r"(?i)(?:^|\s)[$/]review-all\b", brief):
                candidates.append((session, start, end))
            elif re.search(r"(?i)\b(?:sub-agent|worker|agent|reviewer)\b", brief) and any(
                    pr_patterns(pr).search(brief) for pr in prs):
                delegates[sid] = session
    if len(candidates) != 1:
        raise ValueError("Unavailable telemetry: no unique review invocation")
    coordinator, start, end = candidates[0]
    included = {coordinator["id"]: coordinator}
    included.update({sid: s for sid, s in delegates.items() if start <= s["start"] < end and sid not in included})
    while True:
        new = {sid: s for sid, s in children.items()
               if sid not in included and s["parent"] in included and start <= s["start"] < end}
        if not new:
            break
        included.update(new)
    record = {"id": "legacy", "start": start.isoformat(), "cutoff": end.isoformat()}
    for sid, session in list(included.items()):
        if "path" in session:
            try:
                session = inv.read_session(session["path"], legacy=True)
            except (OSError, EOFError, ValueError, TypeError, AttributeError):
                problems.add(f"{sid}: unreadable child")
                del included[sid]
                continue
            included[sid] = session
        inv.measure(session, record, [], problems, legacy=True)
    return run_dir, prs, coordinator, list(included.values())


def attribute(prs, coordinator, sessions):
    patterns = {pr["key"]: pr_patterns(pr) for pr in prs}
    names = {pr["key"]: task_patterns(pr) for pr in prs}
    per_pr = {pr["key"]: empty() for pr in prs}
    shared, total, rows = empty(), empty(), []
    for session in sorted(sessions, key=lambda s: s["start"]):
        add(total, session["usage"])
        brief = None if session["parent"] else first_brief(session["text"])
        owned = [key for key in patterns if (brief and patterns[key].search(brief))
                 or (session["name"] and names[key].search(session["name"]))]
        if "assignments" in session:
            counts = {key: 1 for key in session["assignments"] if key in per_pr}
            basis = "assignment"
        elif owned:
            counts = {key: 1 for key in owned}
            basis = "task"
        else:
            counts = {key: len(pattern.findall(session["text"])) for key, pattern in patterns.items()}
            basis = "references"
        mentioned = sum(counts.values())
        label = session["name"] or ("delegated " + ", ".join(owned) if owned else "delegated")
        role = "coordinator" if session is coordinator else label
        if session is coordinator or not mentioned:
            add(shared, session["usage"])
            split = {}
        else:
            split = {key: count / mentioned for key, count in counts.items() if count}
            for key, allocation in inv.split(session["usage"], counts).items():
                add(per_pr[key], allocation)
        minutes = (session["end"] - session["start"]).total_seconds() / 60 if session["start"] and session["end"] else None
        rows.append({"session": session["id"], "role": role, "minutes": round(minutes, 1) if minutes is not None else None,
                     **totals(session["usage"]),
                     "prs": {key: round(weight, 2) for key, weight in split.items()},
                     "attribution": "shared" if not split else basis})
    overhead = inv.split(shared, {key: 1 for key in per_pr})
    report_prs = []
    for pr in prs:
        with_shared = dict(per_pr[pr["key"]])
        add(with_shared, overhead[pr["key"]])
        report_prs.append({"pr": pr["key"], "url": pr["url"], "direct": totals(per_pr[pr["key"]]),
                           "withSharedSplit": totals(with_shared)})
    limits = coordinator["limits"]
    return {"total": totals(total), "shared": totals(shared), "prs": report_prs, "sessions": rows,
            "weeklyLimitPercent": {"start": limits[0], "end": limits[-1], "delta": round(limits[-1] - limits[0], 1),
                                   "note": "account-wide; includes other sessions running at the same time"} if limits else None}


def millions(value):
    return f"{value / 1_000_000:.1f}M"


def markdown(report):
    if not report["total"]["total_tokens"]:
        return "Token telemetry unavailable. " + " ".join(report["coverage"]["issues"])
    total = report["total"]["total_tokens"]
    lines = ["| PR | Tokens, own work | Tokens with shared split | Share of total |", "|---|---:|---:|---:|"]
    for row in sorted(report["prs"], key=lambda r: -r["withSharedSplit"]["total_tokens"]):
        lines.append(f"| {row['pr']} | {millions(row['direct']['total_tokens'])} | "
                     f"{millions(row['withSharedSplit']['total_tokens'])} | {row['withSharedSplit']['total_tokens'] / total:.0%} |")
    lines.append(f"| Shared (coordinator, children without a PR) | {millions(report['shared']['total_tokens'])} | | "
                 f"{report['shared']['total_tokens'] / total:.0%} |")
    usage = report["total"]
    cached = usage["cached_input_tokens"] / (usage["input_tokens"] or 1)
    lines.append(f"| **Total** ({len(report['sessions'])} sessions) | **{millions(usage['total_tokens'])}** | | 100% |")
    lines.append("")
    lines.append(f"Input {millions(usage['input_tokens'])} ({cached:.0%} cached), output {millions(usage['output_tokens'])} "
                 f"(reasoning {millions(usage['reasoning_output_tokens'])}).")
    limit = report.get("weeklyLimitPercent")
    if limit:
        lines.append(f"Weekly limit {limit['start']:g}% → {limit['end']:g}% during the run (account-wide, includes other sessions).")
    coverage = report.get("coverage", {"status": "estimated", "issues": []})
    lines.append(f"Coverage {coverage['status']}. PR splits are estimates. "
                 f"Uncached input {usage['uncached_input_tokens']:,} tokens.")
    lines.extend(coverage["issues"])
    return "\n".join(lines)


def export(args, run_dir, prs, records):
    problems = set()
    if records is None:
        _, _, coordinator, sessions = collect(args.run_dir, args.sessions_root, problems)
        report = attribute(prs, coordinator, sessions)
    else:
        if not records[-1]["cutoff"]:
            raise ValueError("Use --close to finish the invocation before exporting")
        aggregate = empty()
        for record in records if args.aggregate else records[-1:]:
            measurement = inv.snapshot(run_dir, record, args)
            problems.update(measurement["issues"])
            coordinator, sessions = inv.restore(record, measurement)
            report = attribute(prs, coordinator, sessions)
            report["invocation"] = {**inv.timing(record), "total": report["total"]}
            add(aggregate, report["total"])
        if args.aggregate:
            counts = totals(aggregate)
            report["aggregate"] = {"invocations": len(records),
                                   "total": counts if counts["total_tokens"] else dict.fromkeys(counts)}
    status = "partial" if problems else "complete"
    if not report["total"]["total_tokens"]:
        status = "unavailable"
        for key in ("total", "shared"):
            report[key] = dict.fromkeys(report[key])
        if "invocation" in report:
            report["invocation"]["total"] = report["total"]
        for row in report["prs"]:
            row["direct"] = row["withSharedSplit"] = report["total"]
    coverage = {"status": status, "issues": sorted(problems),
                "measuredSessions": sum(s["usage"]["total_tokens"] > 0 for s in sessions),
                "expectedSessions": 1 + len(records[-1]["children"]) if records else None}
    return {"runDir": str(run_dir), "generatedAt": inv.now(), "coordinatorSession": coordinator["id"],
            "coverage": coverage, **report}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--run-dir", required=True)
    parser.add_argument("--sessions-root", default=str(Path.home() / ".codex" / "sessions"))
    parser.add_argument("--output")
    parser.add_argument("--markdown", action="store_true", help="Print the final-response table instead of JSON")
    inv.arguments(parser)
    args = parser.parse_args(argv)
    try:
        run_dir = Path(args.run_dir).expanduser().resolve()
        prs = read_prs(run_dir)
        records = inv.update(args, run_dir, prs)
        if args.start or args.child or args.phase:
            print(json.dumps({"invocation": records[-1]["id"], "children": len(records[-1]["children"])}))
            return 0
        report = export(args, run_dir, prs, records)
        output = Path(args.output) if args.output else run_dir / "token-usage.json"
        inv.save(output, report)
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2
    if args.markdown:
        print(markdown(report))
        return 0
    print(json.dumps({"output": str(output), "coverage": report["coverage"], "sessions": len(report["sessions"]),
                      "totalTokens": report["total"]["total_tokens"], "sharedTokens": report["shared"]["total_tokens"],
                      "perPr": {row["pr"]: {"direct": row["direct"]["total_tokens"],
                                            "withSharedSplit": row["withSharedSplit"]["total_tokens"]} for row in report["prs"]},
                      "weeklyLimitPercent": report["weeklyLimitPercent"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
