"""Build tools/uart_drain_shim.c (test-only) and return the .so path.

The shim is preloaded into the bacnet-stack stations of the virtual RS-485
trunk so that their drain waits for the line as a UART's does; see the
comment at the top of uart_drain_shim.c and tests/test_uart_drain_shim.py.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SOURCE = os.path.join(HERE, "uart_drain_shim.c")


def build(cache_dir: str | None = None) -> str:
    """Compile the shim once per source version; return the shared object."""
    cc = shutil.which("cc") or shutil.which("gcc")
    if not cc:
        raise RuntimeError("a C compiler (cc) is needed to build tools/uart_drain_shim.c")
    with open(SOURCE, "rb") as fh:
        digest = hashlib.sha256(fh.read()).hexdigest()[:12]
    cache_dir = cache_dir or os.path.join(tempfile.gettempdir(), "bacpro-uart-shim")
    os.makedirs(cache_dir, exist_ok=True)
    out = os.path.join(cache_dir, f"uart_drain_shim-{digest}.so")
    if not os.path.exists(out):
        tmp = f"{out}.{os.getpid()}.tmp"
        proc = subprocess.run([cc, "-shared", "-fPIC", "-O2", "-Wall", "-o", tmp, SOURCE, "-ldl"],
                              capture_output=True, text=True)
        if proc.returncode != 0:
            raise RuntimeError(f"building {SOURCE} failed:\n{proc.stderr}")
        os.replace(tmp, out)
    return out
