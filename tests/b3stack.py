"""bacpypes3 on loopback, for the interop tests.

bacpypes3 is an independent BACnet stack (not derived from bacpro), so a
test where bacpro talks to a bacpypes3 device, or a bacpypes3 client talks
to bacpro's simulator, is evidence about bacpro's encoder and decoder that a
bacpro-to-bacpro test cannot give: each side decodes what the other built.

Each stack runs its own asyncio loop in a daemon thread.  bacpypes3 objects
must be created inside a running loop (their constructor schedules
_post_init), so builders are coroutines run on that loop, and the tests read
a bacpypes3 object's state through ``B3Stack.call`` rather than across
threads.
"""
from __future__ import annotations

import asyncio
import socket
import threading

from conftest import free_port


class B3Stack:
    """A bacpypes3 Application bound to 127.0.0.1:<free port>."""

    def __init__(self, objects_factory, instance: int):
        self._factory = objects_factory
        self.instance = instance
        self.port = free_port()
        self.address = ("127.0.0.1", self.port)
        self.app = None
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self.loop.run_forever,
                                        name=f"bacpypes3-{instance}", daemon=True)

    # ---------------------------------------------------------------- life
    def start(self) -> "B3Stack":
        self._thread.start()
        self.call(self._build)
        return self

    async def _build(self):
        from bacpypes3.app import Application, NormalLinkLayer_ipv4
        from bacpypes3.pdu import IPv4Address

        objects = self._factory()
        self.app = Application.from_object_list(objects)
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(self.address)
        addr = IPv4Address(f"127.0.0.1:{self.port}")
        link = NormalLinkLayer_ipv4(addr, bind_socket=sock)
        self.app.link_layers[objects[0].objectIdentifier] = link
        self.app.nsap.bind(link, address=addr)
        await asyncio.sleep(0.05)           # let every object's _post_init run

    def stop(self) -> None:
        if self.app is not None:
            try:
                self.call(self._close, timeout=5)
            except Exception:  # noqa: BLE001 - best effort at teardown
                pass
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._thread.join(timeout=5)

    async def _close(self):
        self.app.close()

    # ------------------------------------------------------------- helpers
    def call(self, coro_fn, *args, timeout: float = 15.0, **kwargs):
        """Run ``coro_fn(*args, **kwargs)`` on the stack's loop; return its result."""
        future = asyncio.run_coroutine_threadsafe(coro_fn(*args, **kwargs), self.loop)
        return future.result(timeout)

    def obj(self, objid: str):
        """The local bacpypes3 object, e.g. obj("analog-value,1")."""
        from bacpypes3.primitivedata import ObjectIdentifier

        async def get():
            return self.app.get_object_id(ObjectIdentifier(objid))
        return self.call(get)

    def attr(self, objid: str, name: str):
        async def get():
            from bacpypes3.primitivedata import ObjectIdentifier
            return getattr(self.app.get_object_id(ObjectIdentifier(objid)), name)
        return self.call(get)

    def set_attr(self, objid: str, name: str, value) -> None:
        async def put():
            from bacpypes3.primitivedata import ObjectIdentifier
            setattr(self.app.get_object_id(ObjectIdentifier(objid)), name, value)
        self.call(put)

    # ------------------------------------------- client side (to a device)
    def read(self, address, objid: str, prop: str, array_index=None):
        """ReadProperty to *address* ("127.0.0.1:port"); returns the decoded
        value, or the bacpypes3 error object if the device answered with one
        (bacpypes3's Error/Reject/Abort derive from BaseException)."""
        return self.call(self._read, address, objid, prop, array_index)

    async def _read(self, address, objid, prop, array_index):
        from bacpypes3.apdu import ErrorRejectAbortNack
        from bacpypes3.pdu import Address
        try:
            return await self.app.read_property(Address(address), objid, prop,
                                                array_index)
        except (Exception, ErrorRejectAbortNack) as exc:  # noqa: BLE001 - the result
            return exc

    def rpm(self, address, parameter_list):
        async def go():
            from bacpypes3.pdu import Address
            return await self.app.read_property_multiple(Address(address), parameter_list)
        return self.call(go)

    def write(self, address, objid: str, prop: str, value, priority=None,
              array_index=None):
        async def go():
            from bacpypes3.apdu import ErrorRejectAbortNack
            from bacpypes3.pdu import Address
            try:
                return await self.app.write_property(Address(address), objid, prop,
                                                     value, array_index, priority)
            except (Exception, ErrorRejectAbortNack) as exc:  # noqa: BLE001 - the result
                return exc
        return self.call(go)

    def who_is(self, address, low=None, high=None, timeout=2):
        async def go():
            from bacpypes3.pdu import Address
            return await self.app.who_is(low, high, Address(address), timeout=timeout)
        return self.call(go, timeout=timeout + 10)


def client_stack(instance: int = 599001) -> B3Stack:
    """A bacpypes3 client: a device object of its own and nothing else."""
    def objects():
        from bacpypes3.local.device import DeviceObject
        return [DeviceObject(objectIdentifier=("device", instance),
                             objectName="b3-client", vendorIdentifier=999,
                             maxApduLengthAccepted=1476,
                             segmentationSupported="segmentedBoth")]
    return B3Stack(objects, instance).start()
