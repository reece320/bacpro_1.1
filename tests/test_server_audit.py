"""Server/API checks added in the second audit pass.

Clause numbers cited in this file have not been checked against the
standard: clause not verified.
"""
import time


def test_binary_point_drawer_carries_device_state_texts(api, bsim_factory):
    """Active_Text / Inactive_Text (135 12.4.x / 12.7.x) are the controller's
    own labels; the drawer used to show a generic Active/Inactive only."""
    sim = bsim_factory()
    address = f"127.0.0.1:{sim.port}"
    res = api.get(f"/api/priority?address={address}&object_type=4&instance=101&device=1001")
    body = res.get_json()
    assert res.status_code == 200, body
    assert len(body["priority_array"]) == 16
    assert (body.get("active_text"), body.get("inactive_text")) == ("Start", "Stop")
    # A binary without texts answers without them, and is not slowed down.
    started = time.time()
    plain = api.get(f"/api/priority?address={address}&object_type=4&instance=102&device=1001")
    assert plain.status_code == 200
    assert "active_text" not in plain.get_json()
    assert time.time() - started < 2.0


def test_object_type_names_match_the_standard():
    """135-2020 Clause 21 BACnetObjectType, cross-checked with bacpypes3.
    34-47 were shifted (Integer Value read "Lift"); 48-64 were missing."""
    import re
    from bacpypes3.primitivedata import ObjectType
    from bacnet.constants import OBJECT_TYPES
    ref = {v: k for k, v in vars(ObjectType).items()
           if isinstance(v, int) and not k.startswith("_")}

    def norm(text):
        return re.sub(r"[^a-z0-9]", "", text.lower())

    for code, name in OBJECT_TYPES.items():
        assert norm(name) == norm(ref[code]), (code, name, ref[code])
    assert all(code in OBJECT_TYPES for code in range(0, 65))


def test_value_types_follow_the_object_definitions():
    from bacnet.constants import ANALOG_TYPES, VALUE_TYPES
    no_present_value = {8, 9, 10, 15, 16, 18, 20, 25, 27, 29, 56, 57, 58, 59, 61, 62}
    assert not VALUE_TYPES & no_present_value
    assert {17, 45, 46, 48, 54} <= VALUE_TYPES
    assert ANALOG_TYPES <= VALUE_TYPES


def test_write_encodings_for_value_objects_match_bacpypes3():
    from bacpypes3.primitivedata import CharacterString, Double, Integer, Real, Unsigned
    from bacnet import encoding as enc

    def b3(value):
        return bytes(value.encode().encode().pduData) if hasattr(value.encode(), "encode") \
            else bytes(value.encode().pduData)

    cases = [(45, -12, Integer(-12)), (48, 70000, Unsigned(70000)),
             (46, 1.25e9, Double(1.25e9)), (54, 62.5, Real(62.5)),
             (40, "Occupied", CharacterString("Occupied"))]
    for obj_type, value, ref in cases:
        body = enc.encode_write_value(obj_type, value)
        assert body[0] == 0x3E and body[-1] == 0x3F
        assert body[1:-1] == b3(ref), (obj_type, body.hex(" "))
