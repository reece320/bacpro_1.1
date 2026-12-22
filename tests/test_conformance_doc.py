"""CONFORMANCE.md stays honest: rows parse, no Fail, every Pass is backed.

* every row has an ID, a requirement, a known result, evidence and a source;
* no row is Fail;
* every Pass names at least one test with an independent tag (anything but
  [own]), and every test it names exists;
* every test node ID anywhere in the table exists (file and function);
* the file makes no "compliant" or "certified" claim (the brief forbids it;
  only the disclaimer's "not a certification" wording is allowed).

check_release.py imports ``rows`` and ``problems`` from here.
"""
from __future__ import annotations

import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOC = os.path.join(ROOT, "docs", "audit", "CONFORMANCE.md")
RESULTS = {"Pass", "Fail", "Deviation", "Not supported", "Needs hardware", "Not tested"}
INDEPENDENT = {"bacpypes3", "pymodbus", "tshark", "bacnet-stack", "vector", "measured"}
ROW = re.compile(r"^\| ([A-Z0-9]+-[0-9]+) \|(.*)\|\s*$")
NODE = re.compile(r"(tests/[\w/]+\.py|test_\w+\.py)(?:::(\w+))?((?:\s*\[[\w-]+\])*)")


def rows(path: str = DOC) -> list[dict]:
    out = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            m = ROW.match(line.rstrip("\n"))
            if not m:
                continue
            cells = [c.strip() for c in m.group(2).split(" | ")]
            out.append({"id": m.group(1), "cells": cells, "line": line.rstrip("\n")})
    return out


def _evidence(cell: str) -> list[tuple[str, str | None, set]]:
    found = []
    for m in NODE.finditer(cell):
        tags = set(re.findall(r"\[([\w-]+)\]", m.group(3) or ""))
        found.append((m.group(1), m.group(2), tags))
    return found


def _exists(path: str, func: str | None) -> bool:
    full = os.path.join(ROOT, path)
    if not os.path.isfile(full):
        return False
    if func is None:
        return True
    with open(full, encoding="utf-8") as fh:
        return re.search(rf"^\s*def {re.escape(func)}\(", fh.read(), re.M) is not None


def problems(path: str = DOC) -> list[str]:
    bad = []
    table = rows(path)
    if not table:
        return [f"{path}: no rows"]
    seen = set()
    for row in table:
        rid, cells = row["id"], row["cells"]
        if rid in seen:
            bad.append(f"{rid}: duplicate ID")
        seen.add(rid)
        if len(cells) != 4:
            bad.append(f"{rid}: {len(cells)} cells after the ID, want 4")
            continue
        requirement, result, evidence, source = cells
        if result not in RESULTS:
            bad.append(f"{rid}: unknown result {result!r}")
        if result == "Fail":
            bad.append(f"{rid}: Fail")
        if not requirement:
            bad.append(f"{rid}: no requirement")
        nodes = _evidence(evidence)
        for path_, func, _tags in nodes:
            if not _exists(path_, func):
                bad.append(f"{rid}: {path_}::{func} does not exist")
        if result == "Pass":
            backed = [n for n in nodes if n[1] and (n[2] & INDEPENDENT)]
            if not backed:
                bad.append(f"{rid}: Pass without an independent test")
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    for word in re.findall(r"[^\n]*\b(?:compliant|certified|compliance)\b[^\n]*", text, re.I):
        bad.append(f"forbidden claim: {word.strip()[:80]}")
    return bad


def test_conformance_record_is_complete_and_backed():
    assert problems() == []


def test_the_checker_catches_a_fail_and_an_unbacked_pass(tmp_path):
    doc = tmp_path / "C.md"
    doc.write_text(
        "| X-1 | rule | Fail | tests/test_conformance_doc.py::test_conformance_record_is_complete_and_backed [vector] | s |\n"
        "| X-2 | rule | Pass | tests/test_conformance_doc.py::test_conformance_record_is_complete_and_backed [own] | s |\n"
        "| X-3 | rule | Pass | tests/test_conformance_doc.py::no_such_test [tshark] | s |\n"
        "We are fully compliant.\n", encoding="utf-8")
    found = problems(str(doc))
    assert "X-1: Fail" in found
    assert "X-2: Pass without an independent test" in found
    assert any(p.startswith("X-3: tests/test_conformance_doc.py::no_such_test") for p in found)
    assert any(p.startswith("forbidden claim") for p in found)
