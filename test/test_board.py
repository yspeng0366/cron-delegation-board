"""Tests for cron-delegation-board/src/board.py (pure functions + CLI)."""

import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from board import (  # noqa: E402
    CATEGORIES,
    claim,
    load_entries,
    mark_done,
    mark_failed,
    parse_entry,
    render_md,
    status_counts,
    sweep,
    validate_entry,
)

T0 = "2026-12-02T10:00:00+08:00"
T1 = "2026-12-02T10:30:00+08:00"
T2 = "2026-12-02T13:00:00+08:00"


def entries_with(*dicts):
    return list(dicts)


class TestParse(unittest.TestCase):
    def test_valid_line(self):
        e = parse_entry('{"cron_id": "a", "status": "unclaimed"}')
        self.assertEqual(e["cron_id"], "a")

    def test_blank_line_is_none(self):
        self.assertIsNone(parse_entry("   "))
        self.assertIsNone(parse_entry(""))

    def test_bad_json_is_none(self):
        self.assertIsNone(parse_entry("{not json"))

    def test_non_object_is_none(self):
        self.assertIsNone(parse_entry("[1, 2]"))

    def test_load_skips_bad_lines(self):
        text = '{"cron_id": "a", "status": "unclaimed"}\n\n{bad}\n{"cron_id": "b", "status": "done", "claimed_by": "x", "evidence": "e"}\n'
        got = load_entries(text)
        self.assertEqual([e["cron_id"] for e in got], ["a", "b"])


class TestValidate(unittest.TestCase):
    def test_unclaimed_valid(self):
        self.assertEqual(validate_entry({"cron_id": "a", "status": "unclaimed"}), [])

    def test_missing_cron_id(self):
        errs = validate_entry({"status": "unclaimed"})
        self.assertTrue(any("cron_id" in e for e in errs))

    def test_bad_status(self):
        errs = validate_entry({"cron_id": "a", "status": "running"})
        self.assertTrue(any("status" in e for e in errs))

    def test_claimed_needs_claimed_by(self):
        errs = validate_entry({"cron_id": "a", "status": "claimed"})
        self.assertTrue(any("claimed_by" in e for e in errs))

    def test_done_needs_evidence(self):
        errs = validate_entry({"cron_id": "a", "status": "done", "claimed_by": "x"})
        self.assertTrue(any("evidence" in e for e in errs))

    def test_failed_needs_category_and_reason(self):
        errs = validate_entry({"cron_id": "a", "status": "failed", "claimed_by": "x"})
        self.assertEqual(len(errs), 2)
        errs2 = validate_entry({"cron_id": "a", "status": "failed",
                                "claimed_by": "x", "category": "限流"})
        self.assertEqual(len(errs2), 1)

    def test_failed_bad_category(self):
        errs = validate_entry({"cron_id": "a", "status": "failed",
                               "claimed_by": "x", "category": "不知道",
                               "reason": "r"})
        self.assertTrue(any("category" in e for e in errs))

    def test_every_category_valid(self):
        for cat in CATEGORIES:
            errs = validate_entry({"cron_id": "a", "status": "failed",
                                   "claimed_by": "x", "category": cat,
                                   "reason": "r"})
            self.assertEqual(errs, [], cat)

    def test_non_dict(self):
        self.assertTrue(validate_entry("nope"))


class TestClaim(unittest.TestCase):
    def test_claim_unclaimed(self):
        base = entries_with({"cron_id": "a", "status": "unclaimed"})
        got, err = claim(base, "a", "worker-1", T0)
        self.assertIsNone(err)
        self.assertEqual(got[-1]["status"], "claimed")
        self.assertEqual(got[-1]["claimed_by"], "worker-1")
        self.assertEqual(len(base), 1)  # original not mutated

    def test_claim_unknown_job_creates_entry(self):
        got, err = claim([], "new-job", "w", T0)
        self.assertIsNone(err)
        self.assertEqual(got[-1]["status"], "claimed")

    def test_double_claim_refused(self):
        base = entries_with({"cron_id": "a", "status": "claimed",
                             "claimed_by": "w1", "claimed_at": T0})
        _, err = claim(base, "a", "w2", T1)
        self.assertIn("w1", err)

    def test_same_executor_reclaim_refused(self):
        base = entries_with({"cron_id": "a", "status": "claimed",
                             "claimed_by": "w1", "claimed_at": T0})
        _, err = claim(base, "a", "w1", T1)
        self.assertIsNotNone(err)

    def test_claim_done_refused(self):
        base = entries_with({"cron_id": "a", "status": "done",
                             "claimed_by": "w1", "evidence": "e"})
        _, err = claim(base, "a", "w2", T1)
        self.assertIn("done", err)

    def test_claim_failed_allowed_again(self):
        base = entries_with({"cron_id": "a", "status": "failed",
                             "claimed_by": "w1", "category": "超时",
                             "reason": "r"})
        got, err = claim(base, "a", "w2", T1)
        self.assertIsNone(err)
        self.assertEqual(got[-1]["status"], "claimed")

    def test_claim_missing_args(self):
        _, err = claim([], "", "w", T0)
        self.assertIsNotNone(err)
        _, err = claim([], "a", "", T0)
        self.assertIsNotNone(err)


class TestDoneFailed(unittest.TestCase):
    def _claimed(self):
        return entries_with({"cron_id": "a", "status": "claimed",
                             "claimed_by": "w1", "claimed_at": T0})

    def test_done_happy_path(self):
        got, err = mark_done(self._claimed(), "a", "w1", "path/to/log", T1)
        self.assertIsNone(err)
        self.assertEqual(got[-1]["status"], "done")
        self.assertEqual(got[-1]["evidence"], "path/to/log")
        self.assertEqual(got[-1]["claimed_at"], T0)

    def test_done_without_claim(self):
        _, err = mark_done([], "a", "w1", "e", T1)
        self.assertIn("no open claim", err)

    def test_done_wrong_executor(self):
        _, err = mark_done(self._claimed(), "a", "w2", "e", T1)
        self.assertIn("w1", err)

    def test_done_empty_evidence(self):
        _, err = mark_done(self._claimed(), "a", "w1", "", T1)
        self.assertIn("evidence", err)

    def test_failed_happy_path(self):
        got, err = mark_failed(self._claimed(), "a", "w1", "限流", "429 三次", T1)
        self.assertIsNone(err)
        self.assertEqual(got[-1]["status"], "failed")
        self.assertEqual(got[-1]["category"], "限流")

    def test_failed_bad_category(self):
        _, err = mark_failed(self._claimed(), "a", "w1", "没电", "r", T1)
        self.assertIn("category", err)

    def test_failed_empty_reason(self):
        _, err = mark_failed(self._claimed(), "a", "w1", "超时", "", T1)
        self.assertIn("reason", err)

    def test_failed_without_claim(self):
        _, err = mark_failed([], "a", "w1", "超时", "r", T1)
        self.assertIn("no open claim", err)

    def test_failed_then_reclaim_then_done(self):
        entries, _ = mark_failed(self._claimed(), "a", "w1", "超时", "r", T1)
        entries, err = claim(entries, "a", "w2", T1)
        self.assertIsNone(err)
        entries, err = mark_done(entries, "a", "w2", "evidence", T2)
        self.assertIsNone(err)
        self.assertEqual(entries[-1]["status"], "done")


class TestSweepRender(unittest.TestCase):
    def _board(self):
        return entries_with(
            {"cron_id": "job-a", "status": "unclaimed"},
            {"cron_id": "job-b", "status": "claimed", "claimed_by": "w1",
             "claimed_at": T0},
            {"cron_id": "job-c", "status": "done", "claimed_by": "w1",
             "evidence": "e"},
            {"cron_id": "job-d", "status": "failed", "claimed_by": "w1",
             "category": "限流", "reason": "429"},
        )

    def test_status_counts(self):
        counts = status_counts(self._board())
        self.assertEqual(counts, {"unclaimed": 1, "claimed": 1,
                                  "done": 1, "failed": 1})

    def test_sweep_finds_unclaimed_and_failed(self):
        out = sweep(self._board(), T1)
        self.assertEqual(out["unclaimed"], ["job-a"])
        self.assertEqual(out["failed"], ["job-d"])

    def test_sweep_stale_claim(self):
        # claimed at 10:00, now 13:00, default stale 120 min -> stale
        out = sweep(self._board(), T2)
        self.assertEqual(out["stale_claimed"], ["job-b"])
        # 30 min later it is not stale yet
        out = sweep(self._board(), T1)
        self.assertEqual(out["stale_claimed"], [])

    def test_sweep_custom_stale_window(self):
        out = sweep(self._board(), T1, stale_minutes=10)
        self.assertEqual(out["stale_claimed"], ["job-b"])

    def test_sweep_latest_entry_wins(self):
        entries = entries_with(
            {"cron_id": "a", "status": "failed", "claimed_by": "w",
             "category": "超时", "reason": "r"},
            {"cron_id": "a", "status": "claimed", "claimed_by": "w",
             "claimed_at": T1},
        )
        out = sweep(entries, T1)
        self.assertEqual(out["failed"], [])
        self.assertEqual(out["stale_claimed"], [])

    def test_render_contains_counts_and_rows(self):
        md = render_md(self._board(), T1)
        self.assertIn("待领 1 / 进行中 1 / 已完成 1 / 未完成 1", md)
        self.assertIn("job-a | unclaimed", md)
        self.assertIn("job-c | done", md)
        self.assertIn("证据：e", md)
        self.assertIn("限流：429", md)

    def test_render_flags_stale(self):
        md = render_md(self._board(), T2)
        self.assertIn("超期未报：job-b", md)


class TestCLI(unittest.TestCase):
    def _run_cli(self, args, board_text):
        src = os.path.join(os.path.dirname(__file__), "..", "src", "board.py")
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl",
                                        delete=False, encoding="utf-8") as f:
            f.write(board_text)
            path = f.name
        try:
            cmd = [sys.executable, src] + [a.replace("{F}", path) for a in args]
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            with open(path, encoding="utf-8") as f:
                after = f.read()
            return proc, after
        finally:
            os.unlink(path)

    def test_cli_claim_done_roundtrip(self):
        start = '{"cron_id": "a", "status": "unclaimed"}\n'
        proc, after = self._run_cli(
            ["claim", "--file", "{F}", "--cron-id", "a",
             "--claimed-by", "w1", "--ts", T0], start)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        proc, after = self._run_cli(
            ["done", "--file", "{F}", "--cron-id", "a",
             "--claimed-by", "w1", "--evidence", "ev", "--ts", T1], after)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(json.loads(after.splitlines()[-1])["status"], "done")

    def test_cli_failed_bad_category_exits_1(self):
        start = '{"cron_id": "a", "status": "claimed", "claimed_by": "w1", "claimed_at": "%s"}\n' % T0
        proc, _ = self._run_cli(
            ["failed", "--file", "{F}", "--cron-id", "a",
             "--claimed-by", "w1", "--category", "没电",
             "--reason", "r", "--ts", T1], start)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("category", proc.stdout)

    def test_cli_render(self):
        start = '{"cron_id": "a", "status": "unclaimed"}\n'
        proc, _ = self._run_cli(["render", "--file", "{F}", "--now", T1], start)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("待领 1", proc.stdout)

    def test_cli_sweep_json(self):
        start = ('{"cron_id": "a", "status": "claimed", "claimed_by": "w1", '
                 '"claimed_at": "%s"}\n' % T0)
        proc, _ = self._run_cli(
            ["sweep", "--file", "{F}", "--now", T2], start)
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(json.loads(proc.stdout)["stale_claimed"], ["a"])


if __name__ == "__main__":
    unittest.main()
