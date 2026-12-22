"""Date, Time and DateTime values are shown as dates and times.

Date Value (42) can be switched on as a point type in Settings, and it is in
VALUE_TYPES, so the point list reads its Present_Value.  The display
formatter took every decoded dict for an object identifier and printed
"{type}:{instance}", so every date read "None:None".  A time or a
date-time anywhere a value is shown would have read the same way.

The notation is bacpypes3's own (primitivedata.Date and Time __str__):
year-month-day weekday and HH:MM:SS.hh, "*" for an unspecified (X'FF')
octet, odd/even months (13/14) and last/odd/even days (32/33/34).  Each
value comes from bacpypes3 (a device for the point list, its encoder for
time and date-time) and bacpro's text is compared with what bacpypes3
prints for the same value.  Clause numbers not verified.
"""
from __future__ import annotations

import pytest
import testenv  # first: a private data folder for this run

testenv.pytest_importorskip("bacpypes3")

from b3stack import B3Stack  # noqa: E402

B3_INST = 434100
DATES = {1: (255, 5, 255, 255),      # *-5-* *
         2: (124, 5, 21, 2),         # 2024-5-21 tue
         3: (255, 13, 32, 255),      # *-odd-last *
         4: (125, 14, 33, 5)}        # 2025-even-odd fri
TIMES = {1: (12, 255, 255, 255),     # 12:*:*.*
         2: (7, 30, 5, 0)}           # 07:30:05.00
DATETIMES = {1: ((124, 5, 21, 2), (7, 30, 5, 0)),
             2: ((255, 255, 255, 255), (255, 255, 255, 255))}


def _objects():
    from bacpypes3.local.device import DeviceObject
    from bacpypes3.object import DateValueObject
    from bacpypes3.primitivedata import Date
    return [DeviceObject(objectIdentifier=("device", B3_INST), objectName="B3-Dates",
                         vendorIdentifier=260, maxApduLengthAccepted=1476,
                         segmentationSupported="segmentedBoth")] + [
        DateValueObject(objectIdentifier=("date-value", i), objectName=f"Date {i}",
                        presentValue=Date(v), statusFlags=[0, 0, 0, 0])
        for i, v in DATES.items()]


@pytest.fixture(scope="module")
def b3dev():
    stack = B3Stack(_objects, B3_INST).start()
    yield stack
    stack.stop()


@pytest.fixture
def rows(server, api, b3dev):
    import settings
    before = sorted(settings.enabled_types() - settings.ALWAYS_TYPES)
    settings.update(enabled_types=before + [42])
    server.ip_client.demo_target = False
    server.CACHE.clear()
    try:
        data = api.get(f"/api/device?address=127.0.0.1:{b3dev.port}"
                       f"&instance={B3_INST}").get_json()
    finally:
        settings.update(enabled_types=before)
        server.CACHE.clear()
    return {(o["type"], o["instance"]): o for o in data["objects"]}


@pytest.mark.parametrize("instance", sorted(DATES))
def test_a_date_value_point_reads_as_bacpypes3_prints_it(rows, b3dev, instance):
    row = rows.get((42, instance))
    assert row is not None, f"date-value,{instance} missing from the point list"
    want = str(b3dev.attr(f"date-value,{instance}", "presentValue"))
    assert row["present_value_display"] == want, row["present_value"]


def _decoded(b3_value):
    """bacpypes3's encoding of *b3_value*, decoded by bacpro as a property value."""
    from bacnet import encoding as enc
    raw = bytes(b3_value.encode().encode().pduData)
    return enc.decode_property_value(b"\x3e" + raw + b"\x3f", 0)


@pytest.mark.parametrize("octets", sorted(TIMES.values()))
def test_a_time_reads_as_bacpypes3_prints_it(octets):
    import server
    from bacpypes3.primitivedata import Time
    assert server.format_value(_decoded(Time(octets)), 50) == str(Time(octets))


@pytest.mark.parametrize("date,time", sorted(DATETIMES.values()))
def test_a_date_time_reads_as_bacpypes3_prints_it(date, time):
    import server
    from bacpypes3.basetypes import DateTime
    from bacpypes3.primitivedata import Date, Time
    value = DateTime(date=Date(date), time=Time(time))
    assert server.format_value(_decoded(value), 44) == f"{value.date} {value.time}"


def test_an_object_identifier_still_reads_as_type_and_instance():
    import server
    assert server.format_value({"type": 8, "instance": 1001}, 17) == "8:1001"
