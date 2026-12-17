"""Local invocation markers and half-open [start, cutoff) cumulative counter accounting."""
import datetime as dt
import fcntl
import gzip
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import uuid

FIELDS = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens", "total_tokens")
MARKER = "token-invocations.json"


def parse_time(value):
    stamp = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("Include a timezone in each timestamp")
    return stamp.astimezone(dt.timezone.utc)


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def save(path, data):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False) as tmp:
        try:
            json.dump(data, tmp, indent=1)
            tmp.write("\n")
            tmp.flush()
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def arguments(parser):
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--start", metavar="UTC", help="Open a new interval after collection")
    actions.add_argument("--child", metavar="SESSION", help="Register an owned session")
    actions.add_argument("--phase", metavar="NAME", help="Record a phase boundary now")
    actions.add_argument("--close", action="store_true", help="Freeze the interval and export usage")
    parser.add_argument("--cutoff", help="Exclusive UTC end for --close (default now)")
    parser.add_argument("--coordinator", help="Session ID for --start (default CODEX_THREAD_ID)")
    parser.add_argument("--pr", action="append", default=[], help="Assign --child to OWNER/REPO#N (repeatable)")
    parser.add_argument("--peer", action="append", default=[], help="Additional concurrent run directory (repeatable)")
    parser.add_argument("--aggregate", action="store_true", help="Include aggregate totals across continuations")


def identifier(value):
    if not re.fullmatch(r"[A-Za-z0-9_./:-]{1,180}", value):
        raise ValueError("Expected an identifier")
    return value


def update(args, run, prs):
    """Hold only the local marker lock. Export can be repeated without moving the cutoff."""
    path = run / MARKER
    if (args.cutoff and not args.close) or (args.pr and not args.child) or (args.coordinator and not args.start):
        raise ValueError("Use --cutoff with --close, --pr with --child, --coordinator with --start")
    if not (args.start or args.close or args.child or args.phase):
        return json.loads(path.read_text()) if path.exists() else None
    with (run / (MARKER + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        records = json.loads(path.read_text()) if path.exists() else []
        current = records[-1] if records else None
        if args.start:
            start = parse_time(args.start)
            if current and (not current["cutoff"] or parse_time(current["cutoff"]) > start):
                raise ValueError("Close the previous invocation before opening the next one")
            coord = args.coordinator or os.environ.get("CODEX_THREAD_ID")
            records.append({"id": uuid.uuid4().hex, "start": start.isoformat(), "cutoff": None,
                            "coordinator": identifier(coord) if coord else None, "children": {},
                            "phases": [["preparation", start.isoformat()]]})
        elif not current:
            raise ValueError("No invocation marker")
        elif current["cutoff"]:
            if args.close and (not args.cutoff or parse_time(args.cutoff) == parse_time(current["cutoff"])):
                return records
            raise ValueError("Invocation already closed")
        elif args.child:
            if args.child == current["coordinator"] or not set(args.pr) <= {pr["key"] for pr in prs}:
                raise ValueError("Invalid child or PR assignment")
            assignments = sorted(set(args.pr))
            if current["children"].get(args.child, assignments) != assignments:
                raise ValueError("Conflicting PR assignment for an existing child")
            current["children"][identifier(args.child)] = assignments
        elif args.phase:
            stamp = now()
            if parse_time(stamp) < parse_time(current["phases"][-1][1]):
                raise ValueError("Phase precedes the invocation or its latest phase")
            current["phases"].append([identifier(args.phase), stamp])
        elif args.close:
            cutoff = parse_time(args.cutoff or now())
            if cutoff <= parse_time(current["start"]) or cutoff < parse_time(current["phases"][-1][1]):
                raise ValueError("Cutoff precedes the invocation or its latest phase")
            current["cutoff"] = cutoff.isoformat()
        save(path, records)
        return records


def timing(record):
    times = {}
    for (phase, start), (_, end) in zip(record["phases"], record["phases"][1:] + [["", record["cutoff"]]]):
        times[phase] = times.get(phase, 0) + (parse_time(end) - parse_time(start)).total_seconds()
    return {"id": record["id"], "start": record["start"], "cutoff": record["cutoff"], "phaseSeconds": times}


def peers(run, extra, current, problems):
    jobs = {}
    paths = set(run.parent.glob("*/" + MARKER))
    paths.update(Path(p).expanduser() / MARKER for p in extra)
    for path in paths:
        if path.resolve() == run / MARKER:
            continue
        try:
            for record in json.loads(path.read_text()):
                if (record["id"] != current["id"] and parse_time(record["start"]) < parse_time(current["cutoff"])
                        and (not record["cutoff"] or parse_time(record["cutoff"]) > parse_time(current["start"]))):
                    jobs[record["id"]] = record
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            problems.add("Unreadable peer marker")
    return list(jobs.values())


def lines(path):
    if path.suffix == ".zst":
        with subprocess.Popen(["zstd", "-qdc", "--", str(path)], stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL) as proc:
            yield from proc.stdout
            if proc.wait():
                raise OSError("Cannot decode transcript")
    else:
        with (gzip.open(path, "rb") if path.suffix == ".gz" else path.open("rb")) as stream:
            yield from stream


def read_session(path, legacy=False, defer_children=False):
    session = {"id": None, "parent": None, "name": None, "start": None, "end": None, "events": [],
               "incomplete": False, "text": "", "messages": []}
    for line in lines(path):
        # Explicit attribution never needs tool output or message contents.
        if not legacy and b"token_count" not in line and b"session_meta" not in line:
            continue
        try:
            row = json.loads(line)
            payload = row.get("payload") or {}
            stamp = parse_time(row["timestamp"])
        except (ValueError, KeyError, AttributeError, TypeError):
            session["incomplete"] = True
            continue
        session["end"] = stamp
        if row.get("type") == "session_meta":
            session["id"] = payload.get("id")
            session["start"] = stamp
            source = payload.get("source")
            if isinstance(source, dict) and isinstance(source.get("subagent"), dict):
                spawn = source["subagent"].get("thread_spawn") or {}
                session["parent"] = spawn.get("parent_thread_id")
                session["name"] = spawn.get("agent_path")
                if defer_children and session["parent"]:
                    session["path"] = path
                    return session
        if row.get("type") == "event_msg" and payload.get("type") == "token_count":
            usage = (payload.get("info") or {}).get("total_token_usage")
            rates = payload.get("rate_limits") or {}
            primary, secondary = rates.get("primary") or {}, rates.get("secondary") or {}
            weekly = next((r for r in (primary, secondary) if r.get("window_minutes") == 7 * 24 * 60), {})
            if not weekly and legacy and "window_minutes" not in primary:
                weekly = primary
            limit = weekly.get("used_percent")
            session["events"].append((stamp, usage, limit))
        if legacy:
            session["messages"].append((stamp, line.decode(errors="replace")))
    return session


def split(usage, weights):
    """Apportion whole tokens in stable order. Preserve totals and nested counters."""
    result = {key: {} for key in weights}
    scale = sum(weights.values())
    for field in ("total_tokens", "input_tokens", "cached_input_tokens", "reasoning_output_tokens"):
        remaining = usage[field]
        for key in weights:
            result[key][field] = usage[field] * weights[key] // scale
            remaining -= result[key][field]
        for key in sorted(weights, key=lambda key: (-(usage[field] * weights[key] % scale), key))[:remaining]:
            result[key][field] += 1
    # Keep subsets inside their parents even when weighted rounding favors different PRs.
    for subset, whole in (("input_tokens", "total_tokens"), ("cached_input_tokens", "input_tokens"),
                          ("reasoning_output_tokens", "output_tokens")):
        for row in result.values():
            row[subset] = min(row[subset], row[whole])
        remaining = usage[subset] - sum(row[subset] for row in result.values())
        for key in sorted(result):
            row = result[key]
            extra = min(remaining, row[whole] - row[subset])
            row[subset] += extra
            remaining -= extra
            if subset == "input_tokens":
                row["output_tokens"] = row["total_tokens"] - row["input_tokens"]
    return result


def measure(session, record, peers, problems, legacy=False):
    start, end = parse_time(record["start"]), parse_time(record["cutoff"])
    previous = {key: 0 for key in FIELDS} if session["start"] >= start else None
    usage = {key: 0 for key in FIELDS}
    limits = []
    sid = session["id"]
    if session["incomplete"]:
        problems.add(f"{sid}: incomplete transcript")
    for stamp, counters, limit in sorted(session["events"], key=lambda event: event[0]):
        if stamp >= end:
            break
        if stamp >= start and isinstance(limit, (int, float)):
            limits.append(limit)
        if not isinstance(counters, dict) or any(type(counters.get(k)) != int for k in FIELDS):
            if stamp >= start:
                problems.add(f"{sid}: missing counters")
            continue
        baseline, previous = previous, counters
        if stamp < start:
            continue
        if baseline is None:
            problems.add(f"{sid}: missing baseline")
            continue
        delta = {key: counters[key] - baseline[key] for key in FIELDS}
        if legacy:
            # Some historical exports omit or misreport the cache breakdown.
            delta["cached_input_tokens"] = max(0, min(delta["input_tokens"], delta["cached_input_tokens"]))
        if (min(delta.values()) < 0 or delta["cached_input_tokens"] > delta["input_tokens"]
                or delta["reasoning_output_tokens"] > delta["output_tokens"]
                or delta["input_tokens"] + delta["output_tokens"] != delta["total_tokens"]):
            problems.add(f"{sid}: invalid or reset counters")
            continue
        owners = {record["id"]: 1}
        for peer in peers:
            if (peer["id"] != record["id"] and sid in (peer["coordinator"], *peer["children"])
                    and parse_time(peer["start"]) <= stamp and (not peer["cutoff"] or stamp < parse_time(peer["cutoff"]))):
                if "measurement" in peer and record["id"] not in peer["measurement"]["peers"]:
                    problems.add(f"{sid}: prior export already accounted for overlapping events")
                    owners.clear()
                    break
                owners[peer["id"]] = 1
        if not owners:
            continue
        if len(owners) > 1:
            problems.add(f"{sid}: shared across jobs, equal split estimated")
            delta = split(delta, owners)[record["id"]]
        for key in FIELDS:
            usage[key] += delta[key]
    if usage["total_tokens"] <= 0:
        problems.add(f"{sid}: no measurable delta")
    session.update(usage=usage, limits=limits, start=max(session["start"], start), end=min(session["end"], end))
    session["end"] = max(session["start"], session["end"])
    session["text"] = "".join(line for stamp, line in session["messages"] if start <= stamp < end)
    return session


def owned_sessions(root, record, peers, problems):
    """Match exact session IDs, including files filed under an earlier session creation date."""
    coordinator = record["coordinator"]
    wanted = set(record["children"])
    if coordinator:
        wanted.add(coordinator)
    else:
        problems.add("Unknown coordinator")
    found = {}
    if wanted:
        for path in sorted(Path(root).rglob("rollout-*.jsonl*")):
            stem = path.name.split(".jsonl")[0]
            if not any(stem.endswith("-" + sid) for sid in wanted):
                # Older exports can have a nonstandard filename. Check only their metadata.
                if re.search(r"-[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$", stem):
                    continue
                try:
                    if json.loads(next(lines(path))).get("payload", {}).get("id") not in wanted:
                        continue
                except (OSError, EOFError, ValueError, TypeError, AttributeError, StopIteration):
                    continue
            try:
                session = read_session(path)
            except (OSError, EOFError, ValueError, TypeError, AttributeError):
                problems.add("Unreadable transcript")
                continue
            sid = session["id"]
            if sid not in wanted:
                continue
            if sid in found:
                previous = found[sid]
                previous["events"].extend(session["events"])
                previous["start"] = min(previous["start"], session["start"])
                previous["end"] = max(previous["end"], session["end"])
                previous["incomplete"] |= session["incomplete"]
            else:
                found[sid] = session
    for sid in wanted - set(found):
        problems.add(f"{sid}: missing transcript")
    for sid, session in found.items():
        # A compressed archive and live transcript may contain the same events.
        events = {(stamp, json.dumps(usage, sort_keys=True)): (stamp, usage, limit)
                  for stamp, usage, limit in session["events"]}
        session["events"] = events.values()
        measure(session, record, peers, problems)
    return list(found.values())


def snapshot(run, record, args):
    """Freeze counts only. Later transcript rotation or sibling cleanup must not change a closed total."""
    if "measurement" in record:
        return record["measurement"]
    problems = set()
    jobs = peers(run, args.peer, record, problems)
    sessions = owned_sessions(args.sessions_root, record, jobs, problems)
    rows = []
    for session in sessions:
        limits = session["limits"]
        rows.append({"id": session["id"], "usage": session["usage"],
                     "limits": [limits[0], limits[-1]] if limits else [],
                     "start": session["start"].isoformat(), "end": session["end"].isoformat()})
    measurement = {"sessions": rows, "issues": sorted(problems), "peers": sorted(job["id"] for job in jobs)}
    path = run / MARKER
    with (run / (MARKER + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        records = json.loads(path.read_text())
        current = next((r for r in records if r["id"] == record["id"]), None)
        if current is None:
            raise ValueError("Invocation changed during measurement")
        existing = current.setdefault("measurement", measurement)
        save(path, records)
        return existing


def restore(record, measurement):
    sessions = []
    coordinator = {"id": record["coordinator"], "limits": []}
    for row in measurement["sessions"]:
        session = {**row, "start": parse_time(row["start"]), "end": parse_time(row["end"]),
                   "name": None, "parent": None, "text": "", "assignments": record["children"].get(row["id"], [])}
        if row["id"] == record["coordinator"]:
            coordinator = session
        sessions.append(session)
    return coordinator, sessions
