#!/usr/bin/env python3
"""Publish prepared PR replies and reviewer requests, then read both back.

Usage: publish.py PLAN.json [PLAN.json ...] [--dry-run] [--journal-dir DIR]

A plan is either an analyzer report (comments with draftReply) or an explicit plan:
  {"url": PR_URL, "expectedHeadSha": SHA, "analyzedAt": ISO,
   "humanFeedbackSnapshot": OBJECT_FROM_feedback_snapshot.py,
   "replies": [{"key": "4426046010", "kind": "inline", "inReplyTo": 4426046010, "body": "..."},
               {"key": "review-5700340832", "kind": "conversation", "body": "..."}],
   "reviewers": ["login"], "requirePendingReviewers": true,
   "allowDraftReviewRequests": false, "stableReplyMarkers": true}

For each PR, in order: verify the PR is open at expectedHeadSha; stop as stale if a human
posted or edited feedback after analysis, or the original feedback snapshot changed;
post each reply once (a hidden marker makes reruns idempotent)
and read it back; then request each reviewer unless already requested or already reviewed
the final head, and read the request back. With requirePendingReviewers, only a pending
request passes verification, and a failed request or readback gets one durable retry.
Set allowDraftReviewRequests to false to require a ready PR for strict requests. Use
stableReplyMarkers only with reply keys that identify an item and its queue batch across
re-analysis. Every step is journaled before and after the write in a repository-qualified
journal. Missing snapshots require reconstruction from
original complete raw evidence or fresh analysis. Retries preserve verified readbacks;
revised plans archive their previous journal. --dry-run leaves journals unchanged.
Exit 0 complete, 1 blocked, 3 stale.
"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from feedback_snapshot import SnapshotError, build_snapshot, is_known_bot

URL = re.compile(r"https://github\.com/([A-Za-z0-9-]+)/([A-Za-z0-9_.-]+)/pull/([1-9]\d*)/?")
KEY = re.compile(r"[A-Za-z0-9._:-]{1,100}")


class PublishError(Exception):
    pass


class StalePublication(PublishError):
    def __init__(self, reason, message, **details):
        super().__init__(message)
        self.reason = reason
        self.details = details


def now():
    return datetime.now(timezone.utc).isoformat()


def timestamp(value):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("timezone is required")
        return parsed
    except (AttributeError, TypeError, ValueError) as error:
        raise PublishError(f"Invalid timestamp {value!r}: {error}") from None


def gh(method, path, body=None, paginate=False):
    command = ["gh", "api", "-X", method, path]
    if paginate:
        command += ["--paginate", "--slurp"]
    if body is not None:
        command += ["--input", "-"]
    result = subprocess.run(command, input=None if body is None else json.dumps(body),
                            text=True, capture_output=True, timeout=120)
    if result.returncode:
        raise PublishError(result.stderr.strip() or f"gh api {method} {path} failed")
    data = json.loads(result.stdout or "null")
    if paginate:
        return [item for page in data for item in page]
    return data


def marker(key, analyzed_at, *, stable=False):
    if stable:
        return f"<!-- respond-queue {key} -->"
    return f"<!-- respond-all {key} {analyzed_at} -->"


def publication_journal_path(plan_path, url, journal_dir=None):
    """Namespace journals by repository; accept a legacy file only for its PR."""
    match = URL.fullmatch(url or "")
    if not match or match.group(2) in (".", ".."):
        raise PublishError("Journal identity must be a full GitHub PR URL")
    owner, repo, number = match.groups()
    parent = Path(journal_dir) if journal_dir else Path(plan_path).parent
    namespaced = parent.parent.parent.name == "prs"
    if namespaced:
        if (parent.parent.name.casefold(), parent.name.casefold()) != (owner.casefold(), repo.casefold()):
            raise PublishError("Plan/journal directory belongs to a different repository")
        candidate = parent / f"pr-{number}-publication.json"
    else:
        candidate = parent / "prs" / owner.casefold() / repo.casefold() / f"pr-{number}-publication.json"
    if candidate.exists():
        if json.loads(candidate.read_text()).get("url") != url:
            raise PublishError(f"Journal identity mismatch: {candidate}")
        return candidate
    legacy = parent / f"pr-{number}-publication.json"
    if not namespaced and legacy.exists():
        try:
            if json.loads(legacy.read_text()).get("url") == url:
                return legacy
        except (OSError, ValueError, AttributeError):
            pass
    return candidate


def load_plan(path):
    data = json.loads(Path(path).read_text())
    url = data.get("url")
    match = URL.fullmatch(url or "")
    if not match or match.group(2) in (".", ".."):
        raise PublishError(f"{path}: url must be a full GitHub PR URL")
    head = data.get("expectedHeadSha") or data.get("headSha")
    analyzed_at = data.get("analyzedAt")
    if not head or not analyzed_at:
        raise PublishError(f"{path}: expectedHeadSha/headSha and analyzedAt are required")
    timestamp(analyzed_at)
    if "replies" in data:
        replies = data["replies"]
    else:
        replies = []
        for comment in data.get("comments", []):
            if not comment.get("draftReply") or comment.get("publish") is False:
                continue
            kind = comment.get("replyKind") or ("inline" if comment.get("inReplyTo") else "conversation")
            replies.append({"key": str(comment["id"]), "kind": kind, "body": comment["draftReply"],
                            "inReplyTo": comment.get("inReplyTo") or (
                                comment["id"] if kind == "inline" else None)})
    if "reviewersToRequest" in data:
        reviewers = data["reviewersToRequest"]
    else:
        reviewers = [r if isinstance(r, str) else r["login"] for r in data.get("reviewers", [])
                     if isinstance(r, str) or r.get("request", True)]
    for field in ("requirePendingReviewers", "allowDraftReviewRequests", "stableReplyMarkers"):
        if field in data and not isinstance(data[field], bool):
            raise PublishError(f"{path}: {field} must be a boolean")
    for reply in replies:
        reply["key"] = str(reply.get("key", ""))
        if not KEY.fullmatch(reply["key"]):
            raise PublishError(f"{path}: reply key {reply['key']!r} must match {KEY.pattern}")
        if reply.get("kind") not in ("inline", "conversation") or not reply.get("body"):
            raise PublishError(f"{path}: reply {reply['key']} needs kind inline|conversation and body")
        if reply["kind"] == "inline":
            # The ID becomes part of an API path: accept only a positive integer.
            target = str(reply.get("inReplyTo", ""))
            if not target.isdigit() or int(target) <= 0:
                raise PublishError(f"{path}: inline reply {reply['key']} needs a numeric inReplyTo")
            reply["inReplyTo"] = int(target)
    owner, repo, number = match.groups()
    return {"path": Path(path), "url": url, "repo": f"{owner}/{repo}", "number": int(number),
            "head": head, "analyzedAt": analyzed_at, "replies": replies,
            "humanFeedbackSnapshot": data.get("humanFeedbackSnapshot"),
            "requirePendingReviewers": data.get("requirePendingReviewers", False),
            "allowDraftReviewRequests": data.get("allowDraftReviewRequests", True),
            "stableReplyMarkers": data.get("stableReplyMarkers", False),
            "reviewers": list(dict.fromkeys(reviewers))}


class Journal:
    def __init__(self, path, plan, readonly=False):
        self.path = path
        self.readonly = readonly
        self.data = {"url": plan["url"], "expectedHeadSha": plan["head"],
                     "analyzedAt": plan["analyzedAt"], "plan": str(plan["path"]),
                     "startedAt": now(), "status": "running", "replies": {}, "reviewers": {}}
        if path.exists():
            raw = path.read_bytes()
            previous = json.loads(raw)
            if previous.get("url") != plan["url"]:
                raise PublishError(f"Journal identity mismatch: {path}")
            self.data["history"] = previous.get("history", [])
            if (previous.get("expectedHeadSha"), previous.get("analyzedAt")) == (
                    plan["head"], plan["analyzedAt"]):
                # A stale/failed retry cannot undo already observed GitHub actions.
                self.data["replies"] = previous.get("replies", {})
                self.data["reviewers"] = previous.get("reviewers", {})
            elif not readonly:
                archive = path.with_name(f"{path.stem}.{hashlib.sha256(raw).hexdigest()[:16]}.json")
                if not archive.exists():
                    archive.write_bytes(raw)
                self.data["history"] = [*self.data["history"], str(archive)]
                if plan.get("requirePendingReviewers") and previous.get("expectedHeadSha") == plan["head"]:
                    self.data["reviewers"] = {login: item for login, item in previous.get("reviewers", {}).items()
                                              if "requestAttempts" in item}

    def record(self, section, key, **fields):
        self.data[section].setdefault(key, {}).update(fields, at=now())
        self.save()

    def finish(self, status, **fields):
        self.data.update(status=status, finishedAt=now(), **fields)
        self.save()

    def save(self):
        if self.readonly:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.data, indent=1) + "\n")
        os.replace(temporary, self.path)


def human_after(items, viewer, since, date_key, *, ignore_known_bots=False):
    cutoff = timestamp(since)
    return [item.get("html_url") for item in items
            if (item.get("user") or {}).get("type") == "User"
            and item["user"]["login"].casefold() != viewer.casefold()
            and (not ignore_known_bots or not is_known_bot(item["user"]))
            and any(timestamp(value) > cutoff for value in (
                item.get(date_key), item.get("updated_at")) if value)]


def checked_pull(plan, viewer, *, allow_draft=True):
    pull = gh("GET", f"repos/{plan['repo']}/pulls/{plan['number']}")
    if pull["state"] != "open":
        reason = f"PR is {pull['state']}"
        raise StalePublication(reason, reason)
    observed_head = pull["head"]["sha"]
    if observed_head != plan["head"]:
        raise StalePublication("head_moved", f"head moved to {observed_head[:8]}; re-analyze",
                               observedHeadSha=observed_head)
    if plan.get("requirePendingReviewers") and (pull.get("user") or {}).get("login", "").casefold() != viewer.casefold():
        raise StalePublication("author_mismatch", "current viewer is not the PR author")
    if not allow_draft and pull.get("draft") is not False:
        raise StalePublication("draft_pr", "reviewer request requires a ready PR")
    return pull


def require_snapshot(plan):
    expected_snapshot = plan.get("humanFeedbackSnapshot")
    if not isinstance(expected_snapshot, dict) or expected_snapshot.get("schemaVersion") != 1:
        raise StalePublication("missing_feedback_snapshot",
                               "missing humanFeedbackSnapshot; reconstruct from original analysis evidence")
    return expected_snapshot


def checked_feedback(plan, viewer):
    expected_snapshot = require_snapshot(plan)
    base, number = f"repos/{plan['repo']}", plan["number"]
    ignore_known_bots = expected_snapshot.get("ignoreKnownBots") is True
    issue_comments = gh("GET", f"{base}/issues/{number}/comments?per_page=100", paginate=True)
    review_comments = gh("GET", f"{base}/pulls/{number}/comments?per_page=100", paginate=True)
    reviews = gh("GET", f"{base}/pulls/{number}/reviews?per_page=100", paginate=True)
    try:
        observed_snapshot = build_snapshot(plan["url"], viewer, issue_comments, review_comments, reviews,
                                           ignore_known_bots=ignore_known_bots)
    except SnapshotError as error:
        raise StalePublication("unverifiable_feedback", f"cannot verify human feedback: {error}",
                               error=str(error)) from error
    if expected_snapshot != observed_snapshot:
        raise StalePublication("human_feedback_changed", "human feedback changed since analysis; re-analyze")
    newer = []
    for items, date_key in ((issue_comments, "created_at"), (review_comments, "created_at"), (reviews, "submitted_at")):
        newer.extend(human_after(items, viewer, plan["analyzedAt"], date_key,
                                 ignore_known_bots=ignore_known_bots))
    if newer:
        raise StalePublication("new_human_feedback",
                               f"{len(newer)} human item(s) after analysis; re-analyze: {newer[0]}",
                               newFeedback=newer)
    return issue_comments, review_comments, reviews


def pending_reviewer(pull, login):
    return any(user["login"].casefold() == login.casefold() for user in pull["requested_reviewers"])


def ensure_pending_reviewer(plan, viewer, login, journal, dry_run, before_write=None):
    head = plan["head"]
    endpoint = f"repos/{plan['repo']}/pulls/{plan['number']}/requested_reviewers"
    allow_draft = plan.get("allowDraftReviewRequests", True)
    previous = journal.data["reviewers"].get(login, {})
    attempts = previous.get("requestAttempts", 0)
    error = previous.get("error") or "request not visible on readback"
    pull = checked_pull(plan, viewer, allow_draft=allow_draft)
    outcome = "Already requested" if pending_reviewer(pull, login) else None
    if dry_run and not outcome:
        return "dry_run", "would request"

    while not outcome and attempts < 2:
        checked_feedback(plan, viewer)
        pull = checked_pull(plan, viewer, allow_draft=allow_draft)
        if pending_reviewer(pull, login):
            outcome = "Already requested"
            break
        if before_write is not None:
            before_write()
        attempts += 1
        journal.record("reviewers", login, status="in_flight", headSha=head, requestAttempts=attempts,
                       pendingVerified=False, exhausted=False)
        try:
            gh("POST", endpoint, {"reviewers": [login]})
        except (PublishError, subprocess.TimeoutExpired, json.JSONDecodeError) as write_error:
            error = str(write_error)
        else:
            error = "request not visible on readback"
        try:
            after = checked_pull(plan, viewer, allow_draft=allow_draft)
            if pending_reviewer(after, login):
                outcome = "Requested"
                break
        except StalePublication:
            raise
        except (PublishError, subprocess.TimeoutExpired, json.JSONDecodeError, KeyError) as readback_error:
            error = str(readback_error)
        journal.record("reviewers", login, status="blocked", outcome="Blocked", error=error,
                       exhausted=attempts == 2)
    if not outcome:
        journal.record("reviewers", login, status="blocked", outcome="Blocked", headSha=head,
                       requestAttempts=attempts, pendingVerified=False, exhausted=True, error=error)
        return "blocked", f"Blocked: {error}"
    journal.record("reviewers", login, status="verified", outcome=outcome, headSha=head,
                   requestAttempts=attempts, pendingVerified=True, exhausted=False, error=None)
    return "verified", outcome


def publish(plan, viewer, dry_run, journal_dir, *, before_write=None):
    repo, number, head = plan["repo"], plan["number"], plan["head"]
    base = f"repos/{repo}"
    journal = Journal(publication_journal_path(plan["path"], plan["url"], journal_dir), plan,
                      readonly=dry_run)
    lines = []
    tag = f"{repo}#{number}"
    try:
        require_snapshot(plan)
        checked_pull(plan, viewer)
        issue_comments, review_comments, reviews = checked_feedback(plan, viewer)
    except StalePublication as error:
        journal.finish("stale", reason=error.reason, **error.details)
        return 3, [f"{tag}\tstale\t{error}"]

    blocked = 0
    for reply in plan["replies"]:
        key = reply["key"]
        mark = marker(key, plan["analyzedAt"], stable=plan.get("stableReplyMarkers", False))
        pool = review_comments if reply["kind"] == "inline" else issue_comments
        existing = next((c for c in pool if c["user"]["login"] == viewer and mark in (c.get("body") or "")), None)
        if existing:
            journal.record("replies", key, status="verified", outcome="existing", url=existing["html_url"])
            lines.append(f"{tag}\treply {key}\texisting\t{existing['html_url']}")
            continue
        if reply["kind"] == "inline" and not any(c["id"] == reply["inReplyTo"] for c in review_comments):
            blocked += 1
            journal.record("replies", key, status="blocked", error="inReplyTo is not a review comment on this PR")
            lines.append(f"{tag}\treply {key}\tblocked\tinReplyTo {reply['inReplyTo']} is not on this PR")
            continue
        if dry_run:
            lines.append(f"{tag}\treply {key}\twould post {reply['kind']}")
            continue
        if before_write is not None:
            before_write()
        body = reply["body"].rstrip() + "\n\n" + mark
        journal.record("replies", key, status="in_flight", kind=reply["kind"])
        try:
            if reply["kind"] == "inline":
                created = gh("POST", f"{base}/pulls/{number}/comments/{reply['inReplyTo']}/replies",
                             {"body": body})
                readback = gh("GET", f"{base}/pulls/comments/{created['id']}")
            else:
                created = gh("POST", f"{base}/issues/{number}/comments", {"body": body})
                readback = gh("GET", f"{base}/issues/comments/{created['id']}")
            if mark not in (readback.get("body") or ""):
                raise PublishError("readback body is missing the marker")
            journal.record("replies", key, status="verified", outcome="posted", url=readback["html_url"])
            lines.append(f"{tag}\treply {key}\tposted\t{readback['html_url']}")
        except (PublishError, subprocess.TimeoutExpired) as error:
            blocked += 1
            journal.record("replies", key, status="blocked", error=str(error))
            lines.append(f"{tag}\treply {key}\tblocked\t{error}")

    strict = plan.get("requirePendingReviewers")
    reviewers = plan["reviewers"]
    if strict and blocked:
        lines.append(f"{tag}\treviewers\tBlocked until replies are verified")
        reviewers = []
    for login in reviewers:
        if login.casefold() == viewer.casefold():
            continue
        if strict:
            try:
                status, outcome = ensure_pending_reviewer(plan, viewer, login, journal, dry_run, before_write)
            except StalePublication as error:
                journal.finish("stale", reason=error.reason, **error.details)
                return 3, [*lines, f"{tag}\tstale\t{error}"]
            blocked += status == "blocked"
            lines.append(f"{tag}\treviewer {login}\t{outcome}")
            continue
        requested = {u["login"] for u in gh("GET", f"{base}/pulls/{number}")["requested_reviewers"]}
        if login in requested:
            outcome = "Already requested"
        elif any(r["user"] and r["user"]["login"] == login and r.get("commit_id") == head
                 and r.get("state") != "PENDING" for r in reviews):
            outcome = "Already reviewed final head"
        elif dry_run:
            lines.append(f"{tag}\treviewer {login}\twould request")
            continue
        else:
            journal.record("reviewers", login, status="in_flight", headSha=head)
            try:
                gh("POST", f"{base}/pulls/{number}/requested_reviewers", {"reviewers": [login]})
                after = {u["login"] for u in gh("GET", f"{base}/pulls/{number}")["requested_reviewers"]}
                if login not in after:
                    raise PublishError("request not visible on readback")
                outcome = "Requested"
            except (PublishError, subprocess.TimeoutExpired) as error:
                blocked += 1
                journal.record("reviewers", login, status="blocked", outcome="Blocked", error=str(error))
                lines.append(f"{tag}\treviewer {login}\tBlocked\t{error}")
                continue
        journal.record("reviewers", login, status="verified", outcome=outcome, headSha=head)
        lines.append(f"{tag}\treviewer {login}\t{outcome}")

    status = "dry_run" if dry_run else ("blocked" if blocked else "complete")
    journal.finish(status)
    lines.append(f"{tag}\t{status}\thead={head[:8]}\tjournal={journal.path}")
    return (1 if blocked else 0), lines


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("plans", nargs="+")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--journal-dir")
    args = parser.parse_args()
    viewer = gh("GET", "user")["login"]
    worst = 0
    for path in args.plans:
        try:
            code, lines = publish(load_plan(path), viewer, args.dry_run, args.journal_dir)
        except (PublishError, subprocess.TimeoutExpired, KeyError, json.JSONDecodeError) as error:
            code, lines = 1, [f"{path}\terror\t{error}"]
        print("\n".join(lines), flush=True)
        worst = max(worst, code)
    return worst


if __name__ == "__main__":
    sys.exit(main())
