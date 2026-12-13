"""Temporary diagnostic: what the offline-device poll does on Windows."""
import sys, os, time, collections, threading
sys.path.insert(0, os.getcwd())
import testenv  # noqa
import server
import test_points as T

log = collections.Counter()
events = []
lock = threading.Lock()
t0 = [0.0]
orig_rpm = server.ip_client.read_property_multiple
orig_rp = server.ip_client.read_property
orig_heard = server._heard
orig_missed = server._missed

def wrap(name, fn):
    def inner(*a, **kw):
        s = time.time()
        try:
            r = fn(*a, **kw)
            out = "ok"
            return r
        except Exception as exc:
            out = f"{type(exc).__name__}: {str(exc)[:80]}"
            raise
        finally:
            with lock:
                log[(name, out)] += 1
                if len(events) < 60:
                    events.append((round(s - t0[0], 3), name, round(time.time() - s, 3),
                                   kw.get("timeout"), out))
    return inner

def heard(key):
    with lock:
        log[("_heard", key)] += 1
        if len(events) < 60:
            import traceback
            events.append((round(time.time() - t0[0], 3), "_heard",
                           "".join(traceback.format_stack(limit=4)[:-1])))
    return orig_heard(key)

def missed(key, count=1):
    with lock:
        log[("_missed", count)] += 1
    return orig_missed(key, count)

orig_timed = T._timed_load
state = {"n": 0}
def timed(addr, inst, limit, **kw):
    state["n"] += 1
    if state["n"] == 1:
        server.ip_client.read_property_multiple = wrap("rpm", orig_rpm)
        server.ip_client.read_property = wrap("rp", orig_rp)
        server._heard = heard
        server._missed = missed
        print("timeout_for:", server.inv.timeout_for("ip:('127.0.0.1', 47868)/4004"))
        print("rtt:", server.inv.rtt_snapshot("ip:('127.0.0.1', 47868)/4004"))
        print("liveness before:", server._LIVENESS)
        t0[0] = time.time()
    r = orig_timed(addr, inst, limit, **kw)
    if state["n"] == 1:
        print("took", r.get("took"), "error", r.get("error"))
        print("liveness after:", server._LIVENESS)
        for k, v in sorted(log.items(), key=lambda x: -x[1])[:30]:
            print("  ", v, k)
        for e in events:
            print("  ev", e)
        server.ip_client.read_property_multiple = orig_rpm
        server.ip_client.read_property = orig_rp
        server._heard = orig_heard
        server._missed = orig_missed
    return r
T._timed_load = timed
T.test_an_offline_device_costs_one_timeout()
