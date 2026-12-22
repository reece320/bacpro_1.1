"""CSV exports open correctly in Excel and cannot run formulas (brief N5).

Both exports (the points table and the device inventory) build their text
with static/csv.js, which is run here under node exactly as the browser
runs it:

* every cell is quoted and quotes are doubled (RFC 4180);
* the file starts with a UTF-8 byte-order mark, without which Excel reads
  the file in the local code page and shows a degree sign as "Â°";
* a cell that starts with = + - @, a tab or a carriage return (or their
  full-width forms) is prefixed with an apostrophe, so a device whose name
  is "=HYPERLINK(...)" cannot put a live formula in the technician's
  spreadsheet (OWASP CSV injection).  Plain numbers, negative ones
  included, are left alone so they stay numbers.
"""
import json
import os
import shutil
import subprocess

import pytest

import testenv

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NODE = shutil.which("node")


def _csv(rows):
    if NODE is None:
        testenv.pytest_skip("node is needed to run static/csv.js")
    script = ("const csv = require(process.argv[1]);"
              "process.stdout.write(JSON.stringify(csv.text(JSON.parse(process.argv[2]))));")
    out = subprocess.run([NODE, "-e", script, os.path.join(ROOT, "static", "csv.js"),
                          json.dumps(rows)], capture_output=True, text=True, encoding="utf-8", errors="replace", check=True)
    return json.loads(out.stdout)


def test_starts_with_a_byte_order_mark_and_keeps_the_degree_sign():
    text = _csv([["units"], ["°C"]])
    assert text.startswith("﻿")
    assert text.encode("utf-8").startswith(b"\xef\xbb\xbf")
    assert '"°C"' in text


@pytest.mark.parametrize("raw", ["=1+1", "+cmd|' /C calc'!A0", "-1+1", "@SUM(A1)",
                                 "\t=1", "\r=1", "＝1+1", "=HYPERLINK(\"x\")"])
def test_formula_cells_are_neutralised(raw):
    text = _csv([[raw]])
    cell = text.lstrip("﻿").rstrip("\r\n")
    assert cell.startswith("\"'"), cell


@pytest.mark.parametrize("raw", ["-5.2", "21.5", "-0", "1e-3", "-1.5E+3", "0", "+7"])
def test_numbers_stay_numbers(raw):
    cell = _csv([[raw]]).lstrip("﻿").rstrip("\r\n")
    assert cell == f'"{raw}"'


def test_quotes_commas_and_newlines_survive():
    text = _csv([['AHU "North", level 2\nroof', None, 3]])
    assert text.lstrip("﻿") == '"AHU ""North"", level 2\nroof","","3"\r\n'


def test_rows_end_with_crlf():
    text = _csv([["a", "b"], ["1", "2"]])
    assert text.lstrip("﻿") == '"a","b"\r\n"1","2"\r\n'


def test_both_exports_use_the_shared_writer():
    src = open(os.path.join(ROOT, "static", "app.js"), encoding="utf-8").read()
    assert src.count("bacproCsv.text(") == 2
    assert "text/csv" in src
    html = open(os.path.join(ROOT, "static", "index.html"), encoding="utf-8").read()
    assert html.index("csv.js") < html.index("app.js")
