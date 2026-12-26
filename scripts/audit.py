#!/usr/bin/env python3
"""Audit the locked dependencies for known vulnerabilities (#586).

    scripts/audit.py        # needs pip-audit installed in the same Python

Runs pip-audit over requirements.txt and exits with its status. An advisory
listed in .github/audit-accept.toml does not fail the audit through its
`expires` date, and its reason is printed. An entry without an id, a date and
a reason fails the audit.
"""
import datetime
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ACCEPTED = ROOT / ".github" / "audit-accept.toml"


def accepted(today):
    """The advisory ids accepted on `today`. Prints every entry."""
    ids = []
    for n, entry in enumerate(tomllib.loads(ACCEPTED.read_text()).get("accept", []), 1):
        block = entry if isinstance(entry, dict) else {}     # [accept], in single brackets, is no list of blocks
        vuln, expires, reason = block.get("id"), block.get("expires"), block.get("reason")
        if not (isinstance(vuln, str) and vuln.strip() and type(expires) is datetime.date
                and isinstance(reason, str) and reason.strip()):
            sys.exit(f"{ACCEPTED.name}, entry {n}: must be an [[accept]] block with an id, a reason and "
                     "an expires date (2027-01-31, without quotes)")
        if today > expires:
            print(f"no longer accepted, expired on {expires}: {vuln}: {reason}", flush=True)
        else:
            print(f"accepted until {expires}: {vuln}: {reason}", flush=True)
            ids.append(vuln)
    return ids


def main():
    today = datetime.datetime.now(datetime.timezone.utc).date()
    ignore = [arg for vuln in accepted(today) for arg in ("--ignore-vuln", vuln)]
    # The lock is what a deployment installs. Auditing the environment instead
    # would include pip-audit's own dependencies, which never ship.
    # --strict so a package pip-audit cannot resolve fails the audit instead of
    # being skipped. Without it the gate is quietly narrower than it looks: the
    # audit passes having audited less than everything.
    retval = subprocess.run([sys.executable, "-m", "pip_audit", "--strict", "--disable-pip",
                             "--require-hashes", "-r", str(ROOT / "requirements.txt"),
                             *ignore]).returncode
    return retval


if __name__ == "__main__":
    sys.exit(main())
