# cron-delegation-board

A cron job is delegated, the executor disappears, and nobody notices
until the next morning. A kanban board built for AI coding agents
does not help: this is not a coding task, it is a recurring
scheduled job with one executor, one outcome, and one piece of
evidence. This repository is only the shell: a single JSONL file as
the source of truth, a tiny claim/done/failed protocol, a sweep for
unfinished work, and a Markdown snapshot for humans.

It makes no calls, sends nothing, reads no account. The supervisor
(the scheduler) and the executors only ever append lines to the
same file. No server, no database, no dependencies — the whole
board is one file you can read with `cat`.

## Where the idea comes from

The sister project `delegated-work-supervisor` watches delegated
work and reminds you when it stalls. Watching is half the job: the
other half is a protocol the executor cannot silently skip — claim
before you work, report done with evidence or failed with a reason,
or the sweep lists you as unfinished. A board that only the
supervisor writes is a log; a board the executor must claim on is
a contract.

The shape that actually works, distilled from running daily cron
delegation for real:

- **One file is the truth.** `tasks.jsonl`, one JSON object per
  line, append-only. No database to migrate, no server to keep
  alive, and the whole history is greppable.
- **Claim before you work.** An executor runs `claim` first. A
  second executor claiming the same job is refused, so two workers
  never do the same run twice.
- **Done needs evidence, failed needs a reason.** A `done`
  without an evidence path is refused; a `failed` without a fixed
  category and one sentence of reason is refused. Failures must
  be reported, never silently dropped.
- **Failed returns to the pool.** A failed job can be claimed
  again on the next run. Done is terminal for that round.
- **The sweep is the supervisor's only job.** It lists three
  things: never picked up, claimed but stale (no report within
  the stale window), and failed. An empty sweep means nothing is
  unfinished — no news is the good news.
- **The snapshot is read-only.** `render` prints Markdown with
  the counts and one line per job. It never changes the file.

## File layout

- `src/board.py` — pure functions (`claim`, `mark_done`,
  `mark_failed`, `sweep`, `render_md`) plus a thin CLI.
- `test/test_board.py` — tests for the pure functions and the CLI.
- `config.example.yaml` — example config (copy to `config.yaml`).
- `LICENSE`, `.gitignore`.

## Usage

```bash
# Executor claims the job, then reports the outcome.
python3 src/board.py claim  --file tasks.jsonl --cron-id daily-job \
    --claimed-by worker-1 --ts 2026-12-02T10:00:00+08:00
python3 src/board.py done   --file tasks.jsonl --cron-id daily-job \
    --claimed-by worker-1 --evidence path/to/evidence --ts 2026-12-02T10:30:00+08:00
# ... or, when it fails:
python3 src/board.py failed --file tasks.jsonl --cron-id daily-job \
    --claimed-by worker-1 --category 超时 --reason "one sentence" \
    --ts 2026-12-02T10:30:00+08:00

# Supervisor: what is unfinished, and the human-readable snapshot.
python3 src/board.py sweep  --file tasks.jsonl --now 2026-12-02T13:00:00+08:00
python3 src/board.py render --file tasks.jsonl --now 2026-12-02T13:00:00+08:00
```

Failure categories are fixed (`超时`, `限流`, `登录失效`,
`额度用完`, `脚本报错`, `证据缺失`, `其他`) so failures can be
aggregated by category instead of drifting into free text.

## Tests

```bash
python3 -m unittest discover -s test -v
```

## License

MIT. See `LICENSE`.
