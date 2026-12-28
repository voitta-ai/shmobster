"""What this process is in the middle of, for `deploy/service.sh upgrade` (#585).

A restart kills a turn that is still running, and an open approval card stalls
the task it belongs to until someone answers the re-issued card. So the
upgrade command asks before it restarts. How quiet the log is says nothing
(a long tool call logs nothing for minutes), so the answer comes from the
process's own record: each turn notes itself in the state file while it runs,
under this process's pid, and the approval queue is already kept there (#589).

`python -m shmobster.busy <state file>` prints one line per open card and per
running turn, and exits 1 when there is any, 0 when there is none and 2 when
the file cannot be read. It reads the file as JSON and imports no config, so it
runs from a shell that has none of the service's variables. It prints ids,
channels and ages, never a card's command.
"""
import contextlib
import itertools
import json
import logging
import os
import sys
import time

_KEY = "running_turns"
_N = itertools.count(1)


@contextlib.contextmanager
def turn(channel, thread_ts):
    """Note a turn in the state file while it runs. Bookkeeping only: a failed
    write is logged, and never costs the turn."""
    from . import state
    pid, key = str(os.getpid()), str(next(_N))

    def _add(cur):
        cur = dict(cur) if isinstance(cur, dict) else {}
        mine = dict(cur.get(pid) or {})
        mine[key] = {"channel": channel, "thread_ts": thread_ts, "since": int(time.time())}
        cur[pid] = mine
        return cur

    def _drop(cur):
        cur = dict(cur) if isinstance(cur, dict) else {}
        mine = dict(cur.get(pid) or {})
        mine.pop(key, None)
        if mine:
            cur[pid] = mine
        else:
            cur.pop(pid, None)
        return cur

    try:
        state.update(_KEY, _add, default={})
    except Exception:  # noqa: BLE001 -- bookkeeping
        logging.warning("busy: could not record a running turn", exc_info=True)
    try:
        yield
    finally:
        try:
            state.update(_KEY, _drop, default={})
        except Exception:  # noqa: BLE001 -- bookkeeping
            logging.warning("busy: could not clear a running turn", exc_info=True)


def _alive(pid):
    try:
        os.kill(int(pid), 0)
    except (OSError, ValueError):
        return False
    return True


def report(data, now=None):
    """The lines for what is open in `data`, the state file's contents."""
    now = now or time.time()
    lines = []
    for key, value in sorted(data.items()):
        if not key.startswith("approvals:") or not isinstance(value, dict):
            continue
        for row in value.get("open") or []:
            age = int(now - (row.get("parked_at") or now)) // 60
            lines.append(f"open card [{row.get('id')}] in {row.get('channel')}, parked {age} min ago")
    for pid, turns in sorted((data.get(_KEY) or {}).items()):
        if not _alive(pid):
            continue        # a process that is gone runs nothing
        for t in (turns or {}).values():
            age = int(now - (t.get("since") or now))
            lines.append(f"running turn in {t.get('channel')} (thread {t.get('thread_ts')}), "
                         f"for {age} s, process {pid}")
    return lines


def main(argv):
    path = argv[1] if len(argv) > 1 else os.getenv("SHMOBSTER_STATE", "shmobster-state.json")
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError) as exc:
        print(f"cannot read the state file {path}: {type(exc).__name__}", file=sys.stderr)
        return 2
    lines = report(data if isinstance(data, dict) else {})
    for line in lines:
        print(line)
    retval = 1 if lines else 0
    return retval


if __name__ == "__main__":
    sys.exit(main(sys.argv))
