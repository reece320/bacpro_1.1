"""Run the whole bacpro test suite with one command.

    python run_tests.py           # legacy protocol scripts + pytest audit suite
    python run_tests.py --quick   # pytest audit suite only (tests/)

Everything runs against loopback simulators (bacpro's own, bacpypes3 and
pymodbus); nothing is sent to a real network.  Needs: flask, pyserial, psutil,
pytest, bacpypes3, pymodbus; the UI e2e also needs node + playwright and is
skipped without them.
"""
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
LEGACY = ["test_protocol", "test_mstp", "test_adapters", "test_rs485_pty", "test_bbmd",
          "test_modbus", "test_modbus_api", "test_api",
          "test_discovery", "test_inventory", "test_routing", "test_routing_field",
          "test_points", "test_ui", "test_scale", "test_browser"]


def main(argv) -> int:
    failed = []
    if "--quick" not in argv:
        for name in LEGACY:
            started = time.time()
            proc = subprocess.run([sys.executable, f"{name}.py"], cwd=ROOT,
                                  capture_output=True, text=True)
            tail = [line for line in proc.stdout.splitlines() if "passed" in line][-1:]
            print(f"{name:18s} {'ok  ' if proc.returncode == 0 else 'FAIL'} "
                  f"{time.time() - started:5.1f}s  {tail[0] if tail else ''}")
            if proc.returncode:
                failed.append(name)
                print(proc.stdout[-3000:], proc.stderr[-2000:])
    rc = subprocess.call([sys.executable, "-m", "pytest", "tests", "-q",
                          "-p", "no:cacheprovider"], cwd=ROOT)
    if rc:
        failed.append("pytest tests/")
    print("\nALL PASSED" if not failed else f"\nFAILED: {', '.join(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
