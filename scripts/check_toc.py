#!/usr/bin/env python3
"""Check README.md's table of contents against its headings (#532).

Two checks:
- the "Every section" list under `## Contents` is exactly the README's H2 and
  H3 headings, in order and at the right depth (Contents itself excluded);
- every in-page link `](#anchor)` anywhere in the README names a heading,
  under GitHub's slug rules.

`--print` writes the list the headings call for, to paste in after a heading
changes. Exits 1 on any mismatch."""
import re
import sys
from pathlib import Path

README = Path(__file__).resolve().parent.parent / "README.md"
# A fence per CommonMark: at most three spaces in, and a backtick fence's info
# string holds no backtick (so "```x```" in an indented block is not one).
_FENCE = re.compile(r"^ {0,3}(`{3,}(?=[^`]*$)|~{3,})")
# A fence closes only on the same character, at least as many, and nothing
# after but whitespace; a shorter run inside a longer fence is content.
_CLOSE = " {0,3}%s{%d,}\\s*$"
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_TOC_ITEM = re.compile(r"^(\s*)- \[(.*)\]\(#([^)]*)\)\s*$")
_LINK = re.compile(r"\]\(#([^)\s]*)\)")


def slug(text):
    """GitHub's heading anchor: lowercase, keep letters, digits, `-`, `_` and
    spaces, each space one `-` (no collapsing)."""
    text = re.sub(r"`", "", text).strip().lower()
    text = "".join(c for c in text if c.isalnum() or c in "-_ ")
    return text.replace(" ", "-")


def prose(lines):
    """(line number, line) for each line outside fenced code."""
    close = None
    opened = indent = 0
    for n, line in enumerate(lines, 1):
        if close is not None:
            if close.match(line):
                close = None
                continue
            if not (line.strip() and len(line) - len(line.lstrip(" ")) < indent):
                continue
            # Less indented than its opener: the list item holding the fence
            # has ended, and the fence with it, so this line is prose again.
            # (A top-level fence indented 1-3 spaces would misread here, and
            # the result is a loud failure, not a silent pass.)
            close = None
        m = _FENCE.match(line)
        if m:
            run = m.group(1)
            close = re.compile(_CLOSE % (re.escape(run[0]), len(run)))
            indent = len(line) - len(line.lstrip(" "))
            opened = n
            continue
        yield n, line
    if close is not None:
        # Unclosed, this scan skipped everything after it. GitHub may not
        # have (a fence in a list item ends with the item), so whatever was
        # skipped went unchecked: fail rather than pass on what was not read.
        raise ValueError(f"README.md:{opened}: fence never closes; nothing after it was checked")


def headings(lines):
    """[(level, text, anchor)] outside fenced code, with GitHub's -1, -2 for
    repeated slugs."""
    seen = {}
    out = []
    for _, line in prose(lines):
        m = _HEADING.match(line)
        if not m:
            continue
        base = slug(m.group(2))
        n = seen.get(base, 0)
        seen[base] = n + 1
        out.append((len(m.group(1)), m.group(2), base if n == 0 else f"{base}-{n}"))
    return out


def toc_items(lines):
    """[(level, text, anchor)] of the bulleted list under `## Contents`."""
    out = []
    inside = False
    for _, line in prose(lines):
        if line.startswith("## "):
            inside = line.strip() == "## Contents"
            continue
        if not inside:
            continue
        m = _TOC_ITEM.match(line)
        if m:
            out.append((2 + len(m.group(1)) // 2, m.group(2), m.group(3)))
    return out


def expected(heads):
    return [(lvl, text.replace("`", ""), anchor) for lvl, text, anchor in heads
            if lvl in (2, 3) and text != "Contents"]


def main():
    lines = README.read_text().splitlines()
    try:
        heads = headings(lines)
    except ValueError as exc:
        print(exc)
        return 1
    want = expected(heads)
    if "--print" in sys.argv:
        for lvl, text, anchor in want:
            print(f"{'  ' * (lvl - 2)}- [{text}](#{anchor})")
        return 0
    errors = []
    got = toc_items(lines)
    for i in range(max(len(want), len(got))):
        w = want[i] if i < len(want) else None
        g = got[i] if i < len(got) else None
        if w != g:
            errors.append(f"toc entry {i + 1}: expected {w}, found {g}")
            break                      # one shift makes every later line differ
    anchors = {a for _, _, a in heads}
    for n, line in prose(lines):
        for a in _LINK.findall(line):
            if a not in anchors:
                errors.append(f"README.md:{n}: #{a} names no heading")
    for e in errors:
        print(e)
    if not errors:
        print(f"ok: {len(got)} toc entries, every in-page link resolves")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
