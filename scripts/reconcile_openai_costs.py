#!/usr/bin/env python3
"""Compare one day of OpenAI's billed cost with what shmobster metered (#496).

    OPENAI_ADMIN_KEY=... scripts/reconcile_openai_costs.py --project proj_abc
    scripts/reconcile_openai_costs.py --project proj_abc --day 2026-11-30 --vendors images

shmobster meters every paid call as it happens (trajectories' `calls`), which is
what its daily cap counts. OpenAI's Costs API has the real dollars, but only in
daily buckets, with lag, and only with an Admin key -- a key that can also
manage keys and members. So this runs outside the agent, as its own scheduled
job, and the Admin key lives in that job's environment only: never in
shmobster-config.json, a channel policy's `env`, or the agent's launchd plist.

Days are UTC, the Costs API's buckets and the trajectory files' names. The
default day is yesterday, since today's bucket is still filling.

`--vendors` names the trajectory vendors that bill to this OpenAI project:
`images` (draw_panel) by default, plus any waterfall rung name that calls
OpenAI with a key from the same project.

Prints one line and exits 0 whatever the gap: the line is the record. Exit 2
means the comparison could not be made.
"""
import argparse
import datetime
import glob
import json
import os
import sys
import urllib.parse
import urllib.request

DIR = os.getenv("SHMOBSTER_TRAJECTORIES", "trajectories")
API = "https://api.openai.com/v1/organization/costs"


def billed(key, project, day):
    """OpenAI's cost for `project` on UTC `day`, in dollars."""
    start = int(datetime.datetime.combine(day, datetime.time(), datetime.timezone.utc).timestamp())
    params = {"start_time": start, "end_time": start + 86400, "bucket_width": "1d",
              "project_ids": project, "limit": 1}
    total = 0.0
    page = None
    while True:
        q = dict(params, **({"page": page} if page else {}))
        req = urllib.request.Request(f"{API}?{urllib.parse.urlencode(q)}",
                                     headers={"Authorization": f"Bearer {key}"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read())
        for bucket in data.get("data") or []:
            for r in bucket.get("results") or []:
                amount = r.get("amount") or {}
                if str(amount.get("currency", "usd")).lower() != "usd":
                    raise ValueError(f"unexpected currency {amount.get('currency')!r}")
                total += float(amount.get("value") or 0)
        page = data.get("next_page") if data.get("has_more") else None
        if not page:
            break
    retval = total
    return retval


def metered(day, vendors):
    """(dollars, priced calls, unpriced calls) shmobster recorded on UTC `day`."""
    usd, priced, unpriced = 0.0, 0, 0
    for path in glob.glob(os.path.join(DIR, "*", f"{day.isoformat()}.jsonl")):
        with open(path) as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                for c in rec.get("calls") or []:
                    if not isinstance(c, dict) or c.get("vendor") not in vendors:
                        continue
                    v = c.get("cost")
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        usd += float(v)
                        priced += 1
                    else:
                        unpriced += 1
    retval = (usd, priced, unpriced)
    return retval


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--project", required=True, help="the OpenAI project id (proj_...)")
    ap.add_argument("--day", help="UTC day, YYYY-MM-DD (default: yesterday)")
    ap.add_argument("--vendors", default="images",
                    help="comma-separated trajectory vendors billed to this project (default: images)")
    args = ap.parse_args()
    key = os.getenv("OPENAI_ADMIN_KEY")
    if not key:
        print("reconcile: OPENAI_ADMIN_KEY is not set", file=sys.stderr)
        return 2
    day = (datetime.date.fromisoformat(args.day) if args.day
           else datetime.datetime.now(datetime.timezone.utc).date() - datetime.timedelta(days=1))
    vendors = {v.strip() for v in args.vendors.split(",") if v.strip()}
    try:
        actual = billed(key, args.project, day)
    except Exception as exc:  # noqa: BLE001 -- the line says what failed, never the key
        print(f"reconcile {day}: could not read the Costs API: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    usd, priced, unpriced = metered(day, vendors)
    gap = actual - usd
    pct = f" ({gap / actual:+.1%} of billed)" if actual else ""
    print(f"reconcile {day} project={args.project} vendors={','.join(sorted(vendors))}: "
          f"billed ${actual:.4f}, metered ${usd:.4f} over {priced} priced call(s)"
          + (f" and {unpriced} unpriced" if unpriced else "")
          + f", gap ${gap:+.4f}{pct}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
