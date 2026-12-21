"""N6: Windows CI runs the whole suite on every pull request, and a failure
anywhere fails the job.

Version 1.9.0's Windows job ran only on a tag or by hand, ran 10 of the 11
legacy scripts and none of tests/, and ran them as ten lines of one
PowerShell step.  GitHub's PowerShell wrapper only checks the exit code of
the last native command, so an early failure was hidden by a later pass.
"""
import glob
import os
import re
import sys

import testenv

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import run_tests  # noqa: E402

yaml = testenv.pytest_importorskip("yaml")
WORKFLOWS = os.path.join(ROOT, ".github", "workflows")


def _load(name):
    with open(os.path.join(WORKFLOWS, name), encoding="utf-8") as fh:
        doc = yaml.safe_load(fh)
    # PyYAML reads the bare key ``on`` as the boolean True.
    doc["on"] = doc.pop(True, doc.get("on"))
    return doc


def _all():
    return {os.path.basename(p): _load(os.path.basename(p))
            for p in glob.glob(os.path.join(WORKFLOWS, "*.yml"))}


def _windows_jobs(doc):
    return {name: job for name, job in doc.get("jobs", {}).items()
            if "windows" in str(job.get("runs-on", ""))}


def _runs_full_suite(job) -> bool:
    return any(re.search(r"(^|\s)python\s+run_tests\.py(\s|$)", step.get("run", ""))
               for step in job.get("steps", []))


def test_every_legacy_script_is_in_the_runner():
    scripts = sorted(os.path.basename(p)[:-3] for p in glob.glob(os.path.join(ROOT, "test_*.py")))
    assert sorted(run_tests.LEGACY) == scripts


def test_windows_runs_the_full_suite_on_every_pull_request():
    docs = _all()
    found = []
    for name, doc in docs.items():
        triggers = doc["on"]
        if "pull_request" not in (triggers or {}):
            continue
        for job_name, job in _windows_jobs(doc).items():
            if _runs_full_suite(job):
                found.append(f"{name}:{job_name}")
    assert found, "no Windows job runs python run_tests.py on pull requests"


def test_the_windows_build_tests_before_it_builds():
    doc = _load("build-windows.yml")
    assert "pull_request" in doc["on"]
    for job in _windows_jobs(doc).values():
        steps = job["steps"]
        build = next(i for i, s in enumerate(steps) if "pyinstaller" in s.get("run", ""))
        assert _runs_full_suite({"steps": steps[:build]}), \
            "the executable is built without running the full suite first"


def test_installer_is_built_and_smoke_tested():
    doc = _load("build-windows.yml")
    steps = [s for job in _windows_jobs(doc).values() for s in job["steps"]]
    installer = [s for s in steps if "ISCC" in s.get("run", "") or "iscc" in s.get("run", "")]
    assert installer and not any(s.get("continue-on-error") for s in installer), \
        "the installer build must be able to fail the job"
    assert any("/VERYSILENT" in s.get("run", "") and "/api/status" in s.get("run", "")
               for s in steps), "the installed copy is never started"


def test_no_step_can_hide_an_early_failure():
    """Two or more commands in one PowerShell step: only the last one's exit
    code counts.  Such a step must use bash (which GitHub runs with -e) or
    check each exit code itself."""
    bad = []
    for name, doc in _all().items():
        for job_name, job in doc.get("jobs", {}).items():
            windows = "windows" in str(job.get("runs-on", ""))
            default_shell = (job.get("defaults", {}).get("run", {}).get("shell")
                             or doc.get("defaults", {}).get("run", {}).get("shell"))
            for step in job.get("steps", []):
                run = step.get("run")
                if not run:
                    continue
                shell = step.get("shell") or default_shell or ("pwsh" if windows else "bash")
                commands = [line for line in run.splitlines()
                            if re.match(r"\s*(python|py|pytest|npm|npx|node|pip)\b", line)]
                if shell in ("pwsh", "powershell") and len(commands) > 1:
                    if "LASTEXITCODE" not in run:
                        bad.append(f"{name}:{job_name}:{step.get('name')}")
    assert not bad, bad


def test_no_workflow_copy_outside_github_workflows():
    """A stale copy of a workflow at the repo root (GitHub never runs it)
    differed from the real one and read as how CI works."""
    names = set(os.listdir(WORKFLOWS))
    strays = [name for name in os.listdir(ROOT) if name in names]
    assert strays == [], strays
