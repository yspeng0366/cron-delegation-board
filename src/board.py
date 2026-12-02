"""cron-delegation-board — a file-based delegation board for cron jobs.

One JSONL file is the single source of truth. A scheduler (the
"supervisor") registers cron jobs; an executor claims one with
``claim``, reports the outcome with ``done`` or ``failed``, and the
supervisor sweeps unfinished work and renders a Markdown snapshot.

This module is pure functions only: it takes parsed entries and
returns new entries plus an error string (or None). No file I/O,
no network, no clock reads inside the core — the caller supplies
timestamps, so every function is trivially testable.

Entry shape (one JSON object per line)::

    {"cron_id": "example-daily-job", "status": "unclaimed"}
    {"cron_id": "example-daily-job", "status": "claimed",
     "claimed_by": "example-executor", "claimed_at": "2026-12-02T10:00:00+08:00"}
    {"cron_id": "example-daily-job", "status": "done",
     "claimed_by": "example-executor", "evidence": "path/to/evidence"}
    {"cron_id": "example-daily-job", "status": "failed",
     "claimed_by": "example-executor", "category": "超时",
     "reason": "one sentence"}

Status flow: unclaimed -> claimed -> done | failed. A failed job
returns to the pool: the next run may claim it again.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta

STATUSES = ("unclaimed", "claimed", "done", "failed")

# Failure categories. Keep this list fixed so the supervisor can
# aggregate failures by category without free-text drift.
CATEGORIES = ("超时", "限流", "登录失效", "额度用完", "脚本报错", "证据缺失", "其他")

# How many minutes a claim may sit without a done/failed report
# before the sweep flags it as stale (example: 120).
DEFAULT_STALE_MINUTES = 120


def parse_entry(line):
    """Parse one JSONL line. Blank lines and bad JSON return None."""
    line = line.strip()
    if not line:
        return None
    try:
        entry = json.loads(line)
    except (ValueError, TypeError):
        return None
    if not isinstance(entry, dict):
        return None
    return entry


def load_entries(text):
    """Parse a whole JSONL document, skipping blank/bad lines."""
    return [e for e in (parse_entry(l) for l in text.splitlines()) if e is not None]


def validate_entry(entry):
    """Return a list of validation errors; empty list means valid."""
    errors = []
    if not isinstance(entry, dict):
        return ["entry is not an object"]
    cron_id = entry.get("cron_id")
    if not cron_id or not isinstance(cron_id, str):
        errors.append("cron_id is missing or not a string")
    status = entry.get("status")
    if status not in STATUSES:
        errors.append("status must be one of %s" % (", ".join(STATUSES),))
        return errors
    if status in ("claimed", "done", "failed"):
        if not entry.get("claimed_by") or not isinstance(entry.get("claimed_by"), str):
            errors.append("claimed_by is required when status is %s" % status)
    if status == "done" and not entry.get("evidence"):
        errors.append("evidence is required when status is done")
    if status == "failed":
        if entry.get("category") not in CATEGORIES:
            errors.append("category must be one of %s" % (", ".join(CATEGORIES),))
        if not entry.get("reason") or not isinstance(entry.get("reason"), str):
            errors.append("reason is required when status is failed")
    return errors


def latest_for(entries, cron_id):
    """Return the newest entry for a cron job, or None."""
    matches = [e for e in entries if e.get("cron_id") == cron_id]
    return matches[-1] if matches else None


def _parse_ts(value):
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def claim(entries, cron_id, claimed_by, ts):
    """Claim a job. Returns (new_entries, error).

    Refuses when the job is already claimed by someone else, or
    already done (done is terminal for that round). A failed job
    may be claimed again; an unclaimed job may be claimed by
    anyone. The original list is never mutated.
    """
    if not cron_id or not isinstance(cron_id, str):
        return list(entries), "cron_id is missing or not a string"
    if not claimed_by or not isinstance(claimed_by, str):
        return list(entries), "claimed_by is missing or not a string"
    latest = latest_for(entries, cron_id)
    if latest is not None:
        if latest.get("status") == "claimed":
            return list(entries), "already claimed by %s" % latest.get("claimed_by")
        if latest.get("status") == "done":
            return list(entries), "already done, nothing to claim"
    new_entry = {
        "cron_id": cron_id,
        "status": "claimed",
        "claimed_by": claimed_by,
        "claimed_at": ts,
    }
    return list(entries) + [new_entry], None


def mark_done(entries, cron_id, claimed_by, evidence, ts):
    """Report a job done. Returns (new_entries, error).

    Requires an open claim by the same executor and non-empty
    evidence. A job with no open claim cannot be marked done —
    silent work without a claim is invisible to the supervisor.
    """
    if not evidence or not isinstance(evidence, str):
        return list(entries), "evidence is required"
    latest = latest_for(entries, cron_id)
    if latest is None or latest.get("status") != "claimed":
        return list(entries), "no open claim for %s" % cron_id
    if latest.get("claimed_by") != claimed_by:
        return list(entries), "claimed by %s, not %s" % (
            latest.get("claimed_by"), claimed_by)
    new_entry = {
        "cron_id": cron_id,
        "status": "done",
        "claimed_by": claimed_by,
        "claimed_at": latest.get("claimed_at"),
        "evidence": evidence,
        "done_at": ts,
    }
    return list(entries) + [new_entry], None


def mark_failed(entries, cron_id, claimed_by, category, reason, ts):
    """Report a job failed. Returns (new_entries, error).

    The category must come from the fixed CATEGORIES list and the
    reason must be one sentence; failures must be reported, never
    silently dropped, so a failed job stays visible to the sweep.
    """
    if category not in CATEGORIES:
        return list(entries), "category must be one of %s" % (", ".join(CATEGORIES),)
    if not reason or not isinstance(reason, str):
        return list(entries), "reason is required"
    latest = latest_for(entries, cron_id)
    if latest is None or latest.get("status") != "claimed":
        return list(entries), "no open claim for %s" % cron_id
    if latest.get("claimed_by") != claimed_by:
        return list(entries), "claimed by %s, not %s" % (
            latest.get("claimed_by"), claimed_by)
    new_entry = {
        "cron_id": cron_id,
        "status": "failed",
        "claimed_by": claimed_by,
        "claimed_at": latest.get("claimed_at"),
        "category": category,
        "reason": reason,
        "failed_at": ts,
    }
    return list(entries) + [new_entry], None


def status_counts(entries):
    """Count latest status per cron job: {status: n}."""
    latest = {}
    for e in entries:
        if e.get("cron_id"):
            latest[e["cron_id"]] = e.get("status")
    counts = {s: 0 for s in STATUSES}
    for status in latest.values():
        if status in counts:
            counts[status] += 1
    return counts


def sweep(entries, now, stale_minutes=DEFAULT_STALE_MINUTES):
    """Find unfinished work. Returns a dict with three lists.

    - unclaimed: jobs whose latest entry is unclaimed (never picked up)
    - stale_claimed: jobs claimed longer than stale_minutes ago
      with no done/failed report
    - failed: jobs whose latest entry is failed (need a retry or a
      human decision)
    """
    now_dt = _parse_ts(now)
    latest = {}
    for e in entries:
        if e.get("cron_id"):
            latest[e["cron_id"]] = e
    out = {"unclaimed": [], "stale_claimed": [], "failed": []}
    for cron_id, e in latest.items():
        status = e.get("status")
        if status == "unclaimed":
            out["unclaimed"].append(cron_id)
        elif status == "failed":
            out["failed"].append(cron_id)
        elif status == "claimed":
            claimed_at = _parse_ts(e.get("claimed_at"))
            if now_dt is None or claimed_at is None:
                out["stale_claimed"].append(cron_id)
            elif now_dt - claimed_at > timedelta(minutes=stale_minutes):
                out["stale_claimed"].append(cron_id)
    return out


def render_md(entries, now):
    """Render a Markdown snapshot of the board (read-only view)."""
    counts = status_counts(entries)
    pending = sweep(entries, now)
    lines = ["# 派活看板", "", "更新时间：%s" % now, ""]
    lines.append("待领 %d / 进行中 %d / 已完成 %d / 未完成 %d" % (
        counts["unclaimed"], counts["claimed"],
        counts["done"], counts["failed"]))
    lines.append("")
    latest = {}
    for e in entries:
        if e.get("cron_id"):
            latest[e["cron_id"]] = e
    for cron_id in sorted(latest):
        e = latest[cron_id]
        status = e.get("status")
        who = e.get("claimed_by", "-")
        extra = ""
        if status == "done":
            extra = "证据：%s" % e.get("evidence", "-")
        elif status == "failed":
            extra = "%s：%s" % (e.get("category", "-"), e.get("reason", "-"))
        lines.append("- %s | %s | %s %s" % (cron_id, status, who, extra))
    if pending["stale_claimed"]:
        lines.append("")
        lines.append("超期未报：%s" % "、".join(sorted(pending["stale_claimed"])))
    return "\n".join(lines) + "\n"


def main(argv=None):
    """Thin CLI: claim | done | failed | sweep | render over a JSONL file.

    This is only the interface placeholder — argument parsing and
    file I/O live here so the core stays pure. The integrator wires
    it to the real scheduler.
    """
    import argparse

    parser = argparse.ArgumentParser(prog="board")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("claim")
    p.add_argument("--file", required=True)
    p.add_argument("--cron-id", required=True)
    p.add_argument("--claimed-by", required=True)
    p.add_argument("--ts", required=True)
    p = sub.add_parser("done")
    p.add_argument("--file", required=True)
    p.add_argument("--cron-id", required=True)
    p.add_argument("--claimed-by", required=True)
    p.add_argument("--evidence", required=True)
    p.add_argument("--ts", required=True)
    p = sub.add_parser("failed")
    p.add_argument("--file", required=True)
    p.add_argument("--cron-id", required=True)
    p.add_argument("--claimed-by", required=True)
    p.add_argument("--category", required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--ts", required=True)
    p = sub.add_parser("sweep")
    p.add_argument("--file", required=True)
    p.add_argument("--now", required=True)
    p.add_argument("--stale-minutes", type=int, default=DEFAULT_STALE_MINUTES)
    p = sub.add_parser("render")
    p.add_argument("--file", required=True)
    p.add_argument("--now", required=True)
    args = parser.parse_args(argv)

    with open(args.file, encoding="utf-8") as f:
        text = f.read()
    entries = load_entries(text)
    if args.cmd == "claim":
        entries, err = claim(entries, args.cron_id, args.claimed_by, args.ts)
    elif args.cmd == "done":
        entries, err = mark_done(entries, args.cron_id, args.claimed_by,
                                 args.evidence, args.ts)
    elif args.cmd == "failed":
        entries, err = mark_failed(entries, args.cron_id, args.claimed_by,
                                   args.category, args.reason, args.ts)
    elif args.cmd == "sweep":
        print(json.dumps(sweep(entries, args.now, args.stale_minutes),
                         ensure_ascii=False))
        return 0
    elif args.cmd == "render":
        print(render_md(entries, args.now), end="")
        return 0
    if err:
        print("error: %s" % err)
        return 1
    with open(args.file, "w", encoding="utf-8") as f:
        for e in entries:
            f.write(json.dumps(e, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
