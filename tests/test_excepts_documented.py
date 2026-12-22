"""Every exception handler that does not re-raise is listed with its reason.

docs/audit/EXCEPTS.md lists each handler in the product code whose whole body
is pass, continue or return of a constant, and why it is safe.  A new one
fails this test until it is fixed or given a reason there.
"""
import collections
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import excepts_scan  # noqa: E402

DOC = os.path.join(ROOT, "docs", "audit", "EXCEPTS.md")


def _listed(text):
    """Count of (path, function) mentions under 'Current handlers'."""
    current = text.split("## Current handlers", 1)[1]
    counts = collections.Counter()
    for line in current.splitlines():
        table = re.match(r"\| `([^`]+)` `([^`]+)` \| `[^`]+`(?: \(x(\d+)\))? \|", line)
        if table:
            counts[(table.group(1), table.group(2))] += int(table.group(3) or 1)
            continue
        if line.startswith("**"):
            for path, func in re.findall(r"`([^`]+)` `([^`]+)` \(", line):
                counts[(path, func)] += 1
    return counts


def _found():
    return collections.Counter((p, f) for p, _, f, _, _ in excepts_scan.scan())


def test_every_silent_handler_is_listed_with_a_reason():
    with open(DOC, encoding="utf-8") as fh:
        listed = _listed(fh.read())
    found = _found()
    missing = {k: n - listed[k] for k, n in found.items() if n > listed[k]}
    assert not missing, (
        "silent exception handlers not listed in docs/audit/EXCEPTS.md "
        f"(fix them or add the reason): {missing}")


def test_the_list_has_no_handler_that_is_gone():
    with open(DOC, encoding="utf-8") as fh:
        listed = _listed(fh.read())
    found = _found()
    stale = {k: n - found[k] for k, n in listed.items() if n > found[k]}
    assert not stale, f"docs/audit/EXCEPTS.md lists handlers that are gone: {stale}"


def test_the_count_matches():
    with open(DOC, encoding="utf-8") as fh:
        text = fh.read()
    total = int(re.search(r"Handlers found: (\d+)\.", text).group(1))
    assert total == sum(_found().values())


def test_the_test_catches_a_missing_row():
    """Taking one row out of the file must be noticed."""
    with open(DOC, encoding="utf-8") as fh:
        text = fh.read()
    row = next(l for l in text.splitlines() if l.startswith("| `server.py` `binary_texts`"))
    listed = _listed(text.replace(row + "\n", ""))
    found = _found()
    assert any(n > listed[k] for k, n in found.items())
