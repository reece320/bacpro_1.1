"""Simulators asked for an OS-chosen port each get a port of their own.

The simulator set SO_REUSEADDR before binding.  On UDP that lets a second
socket bind a port that is already held (bacnet/client.py _bind_receiver
explains why bacpro itself never sets it).  With port 0, Linux may then
choose a port another SO_REUSEADDR simulator already holds: the kernel finds
no conflict, so the two share it and each unicast reaches only one of them.
A 250-controller scale test found 246 to 249 of 250, varying from run to
run.  Each missed simulator had been sent its Who-Is five times, received
nothing, and shared its port with another simulator (checked with psutil).

An OS-chosen port is now bound without SO_REUSEADDR.  A fixed port keeps
the flag, as before.  The check binds 600 simulators: with the shared
choice about six repeats are expected, so it failed every time before.
"""
from __future__ import annotations

from bacnet.simulator import BacnetSimulator


def test_os_chosen_ports_are_never_shared():
    sims = []
    try:
        for _ in range(600):
            sim = BacnetSimulator(port=0)
            sim.start()
            sims.append(sim)
        ports = [s.port for s in sims]
        repeats = len(ports) - len(set(ports))
        assert repeats == 0, f"{repeats} simulators share a port with another"
    finally:
        for sim in sims:
            sim.stop()
