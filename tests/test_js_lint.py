"""Front-end scripts: no call to a name that does not exist (brief N3).

"Scan again" on the device summary called startScan(), which was never
defined: the click threw a ReferenceError and nothing happened.  ESLint's
no-undef rule finds that whole class of bug without a browser.  ESLint is a
test-only tool (npm install -g eslint@9 globals); bacpro ships no node code.
Errors fail; unused-variable warnings are reported by the release gate's
lint step.
"""
import json
import os
import pathlib
import shutil
import subprocess
import tempfile


import testenv

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = ["static/app.js", "static/csv.js"]


def _eslint():
    exe = os.environ.get("BACPRO_ESLINT") or shutil.which("eslint")
    if not exe:
        return None, None
    npm = shutil.which("npm")        # npm.cmd on Windows: not found without which
    if not npm:
        return exe, None
    try:
        root = subprocess.run([npm, "root", "-g"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=30).stdout.strip()
    except Exception:  # noqa: BLE001
        return exe, None
    path = os.path.join(root, "globals", "index.js")
    return exe, (path if os.path.exists(path) else None)


def test_front_end_scripts_have_no_undefined_names():
    exe, globals_path = _eslint()
    if not exe or not globals_path:
        testenv.pytest_skip("eslint and globals are needed (npm install -g eslint@9 globals)")
    with tempfile.TemporaryDirectory() as tmp:
        config = os.path.join(tmp, "eslint.config.mjs")
        with open(config, "w", encoding="utf-8") as fh:
            fh.write(
                # An ES module import takes a URL: a bare C:\\ path fails.
                f'import globals from {json.dumps(pathlib.Path(globals_path).as_uri())};\n'
                'export default [{ files: ["**/*.js"], languageOptions: {\n'
                '  ecmaVersion: 2022, sourceType: "script",\n'
                '  globals: { ...globals.browser, module: "readonly" } },\n'
                '  rules: { "no-undef": "error", "no-redeclare": "error",\n'
                '           "no-dupe-keys": "error", "no-unreachable": "error" } }];\n')
        out = subprocess.run([exe, "--no-warn-ignored", "-c", config, "-f", "json"]
                             + [os.path.join(ROOT, s) for s in SCRIPTS],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, cwd=ROOT)
    report = json.loads(out.stdout or "[]")
    errors = [f"{os.path.relpath(f['filePath'], ROOT)}:{m['line']} {m['message']}"
              for f in report for m in f["messages"] if m.get("severity") == 2]
    assert not errors, errors
