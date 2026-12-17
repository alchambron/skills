#!/usr/bin/env python3
"""Prepare blind synthetic inputs and score adjudicated review-all replay pairs offline."""
import argparse
import hashlib
import json
from pathlib import Path
from statistics import median

# Requirement, before, candidate, control, accepted finding. Never send the key to a reviewer.
PAIRS = {
    "chart": ("During an external reload keep a draft's original local start, even across DST gaps.",
              "const savedHere = false;",
              "const savedHere = +new Date(start) === +new Date(incoming.start);",
              "const savedHere = successfulLocalSaveRevision !== previousLocalSaveRevision;",
              "A reload during a draft replaces a clock value when distinct starts map to one JS Date."),
    "filter": ("Existing OR terms must stop emitting OR (8) as soon as allowOr is false.",
               "const outgoing = terms;",
               "const outgoing = terms.map(t => ({...t, condition: t.condition ?? 1}));",
               "const outgoing = terms.map(t => ({...t, condition: !allowOr && t.condition === 8 ? 1 : t.condition}));",
               "An existing condition 8 survives disabling OR and reaches Apply."),
    "invoice": ("Test both the ordered visible and parsed CSV columns. Only date and total should remain.",
                "expect(columns).toContain('date');",
                "for (const row of [columns, csvHeaders]) expect(row).toContain('total');",
                "for (const row of [columns, csvHeaders]) expect(row).toEqual(['date', 'total']);",
                "Both removed columns can return without failing the regression test."),
    "fixture": ("The test requests site and credentials. Any unhandled request must fail it.",
                "mock('site');",
                "mock('site'); onUnhandled(() => undefined);",
                "mock('site'); mock('credentials'); onUnhandled(r => { throw Error(r.url); });",
                "Missing credentials fixture goes unnoticed because unhandled requests are suppressed."),
}


def prepare(directory):
    directory.mkdir(parents=True)
    inputs = directory / "inputs"
    inputs.mkdir()
    key = {}
    for label, (contract, before, candidate, control, finding) in PAIRS.items():
        for after in (candidate, control):
            packet = {"project": label, "contract": contract, "before": before, "after": after}
            encoded = json.dumps(packet, sort_keys=True)
            case = hashlib.sha256(encoded.encode()).hexdigest()[:16]
            (inputs / f"{case}.json").write_text(encoded)
            key[case] = {label: finding} if after == candidate else {}
    (directory / "key.json").write_text(json.dumps(key, indent=2))
    return {"cases": len(key), "inputs": str(inputs)}


def score(key, rows):
    """Human adjudication labels repeated descriptions of one root cause with the same ID."""
    seen, metrics, outcomes = set(), {}, {}
    for row in rows:
        version, case, trial = row["version"], row["case"], row["trial"]
        identity = (version, case, trial)
        if identity in seen or version not in ("baseline", "candidate") or case not in key:
            raise ValueError("Invalid or duplicate run")
        seen.add(identity)
        expected = set(key[case])
        found = set(row["findings"])
        outcomes[identity] = expected & found
        result = metrics.setdefault(version, {"hits": 0, "misses": [], "false_positives": [], "measurements": {}})
        result["hits"] += len(expected & found)
        for name, labels in (("misses", expected - found), ("false_positives", found - expected)):
            result[name].extend([case, trial, label] for label in sorted(labels))
        for metric in ("elapsed_seconds", "uncached_plus_output", "cached_input", "coordinator_tokens"):
            value = row.get(metric)
            if value is not None:
                result["measurements"].setdefault(metric, []).append(value)
    trials = {trial for _, _, trial in seen}
    if not trials or len(seen) != 2 * len(key) * len(trials):
        raise ValueError("Both versions need every case in every trial")
    for result in metrics.values():
        hits = result["hits"]
        for name, field in (("precision", "false_positives"), ("recall", "misses")):
            denominator = hits + len(result[field])
            result[name] = hits / denominator if denominator else None
        result["measurements"] = {k: {"n": len(v), "median": median(v), "range": [min(v), max(v)]}
                                  for k, v in result["measurements"].items()}
    metrics["lost_catches"] = [[case, trial, label] for case in key for trial in sorted(trials)
                               for label in sorted(outcomes["baseline", case, trial] - outcomes["candidate", case, trial])]
    metrics["trials"] = len(trials)
    return metrics


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--score", type=Path, help="Adjudicated JSON array for both versions")
    args = parser.parse_args()
    if args.score:
        print(json.dumps(score(json.loads((args.directory / "key.json").read_text()),
                               json.loads(args.score.read_text())), indent=2))
    else:
        print(json.dumps(prepare(args.directory)))
