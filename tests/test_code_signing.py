"""The Windows build signs what it ships, and never pretends to have done so.

These read the workflow; signing itself is proved on the Windows runner by
its "Prove the signing script" step, with a throwaway certificate.
"""
import os

import testenv

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
yaml = testenv.pytest_importorskip("yaml")


def _steps():
    path = os.path.join(ROOT, ".github", "workflows", "build-windows.yml")
    with open(path, encoding="utf-8") as fh:
        doc = yaml.safe_load(fh)
    return [s for job in doc["jobs"].values() for s in job["steps"]]


def _at(steps, *words):
    found = [i for i, s in enumerate(steps)
             if all(w in s.get("run", "") + s.get("name", "") for w in words)]
    assert found, words
    return found[0]


def test_the_exe_is_signed_before_it_is_tested_and_packed():
    steps = _steps()
    sign = _at(steps, "sign_windows.ps1", "dist\\bacpro.exe")
    assert _at(steps, "pyinstaller") < sign
    assert sign < _at(steps, "Smoke test the executable")
    assert sign < _at(steps, "ISCC.exe")


def test_the_installer_is_signed_before_it_is_tested_and_uploaded():
    steps = _steps()
    sign = _at(steps, "sign_windows.ps1", "bacpro-setup.exe")
    assert _at(steps, "ISCC.exe") < sign < _at(steps, "Smoke test the installer")


def test_the_certificate_is_never_given_to_a_pull_request():
    signing = [s for s in _steps() if "secrets." in str(s)]
    assert len(signing) == 2, [s.get("name") for s in signing]
    for step in signing:
        for name, value in step["env"].items():
            assert "github.event_name != 'pull_request' &&" in value, (name, value)


def test_no_signing_step_may_fail_quietly():
    for step in _steps():
        if "sign_windows.ps1" in step.get("run", ""):
            assert not step.get("continue-on-error"), step["name"]


def test_no_certificate_is_kept_in_the_repository():
    kept = []
    for folder, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in ("node_modules", ".git")]
        kept += [os.path.join(folder, f) for f in files
                 if f.lower().endswith((".pfx", ".p12", ".pvk"))]
    assert kept == []
