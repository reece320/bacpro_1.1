"""BACnet enumerations used by the UI (object types, properties, units)."""

OBJECT_TYPES = {
    0: "Analog Input",
    1: "Analog Output",
    2: "Analog Value",
    3: "Binary Input",
    4: "Binary Output",
    5: "Binary Value",
    6: "Calendar",
    7: "Command",
    8: "Device",
    9: "Event Enrollment",
    10: "File",
    11: "Group",
    12: "Loop",
    13: "Multi-state Input",
    14: "Multi-state Output",
    15: "Notification Class",
    16: "Program",
    17: "Schedule",
    18: "Averaging",
    19: "Multi-state Value",
    20: "Trend Log",
    21: "Life Safety Point",
    22: "Life Safety Zone",
    23: "Accumulator",
    24: "Pulse Converter",
    25: "Event Log",
    26: "Global Group",
    27: "Trend Log Multiple",
    28: "Load Control",
    29: "Structured View",
    30: "Access Door",
    31: "Timer",
    32: "Access Credential",
    33: "Access Point",
    # 34-65 per ASHRAE 135-2020 Clause 21 BACnetObjectType (checked against
    # bacpypes3).  This block was shifted and partly invented: Integer Value
    # showed as "Lift", BitString Value as "Channel", and Network Port,
    # Lighting Output and Channel -- in every current controller -- were
    # unnamed.
    34: "Access Rights",
    35: "Access User",
    36: "Access Zone",
    37: "Credential Data Input",
    38: "Network Security",
    39: "BitString Value",
    40: "CharacterString Value",
    41: "Date Pattern Value",
    42: "Date Value",
    43: "DateTime Pattern Value",
    44: "DateTime Value",
    45: "Integer Value",
    46: "Large Analog Value",
    47: "OctetString Value",
    48: "Positive Integer Value",
    49: "Time Pattern Value",
    50: "Time Value",
    51: "Notification Forwarder",
    52: "Alert Enrollment",
    53: "Channel",
    54: "Lighting Output",
    55: "Binary Lighting Output",
    56: "Network Port",
    57: "Elevator Group",
    58: "Escalator",
    59: "Lift",
    60: "Staging",
    61: "Audit Log",
    62: "Audit Reporter",
    63: "Color",
    64: "Color Temperature",
}

# Object types that carry a Present_Value, per the object definitions in
# ASHRAE 135-2020 Clause 12.  File, Program, Trend Log, Trend Log Multiple,
# Event Log, Notification Class, Event Enrollment, Structured View, Averaging,
# Network Port, the access-control types without a value, Elevator Group,
# Escalator, Lift and the audit types do not.  Asking one of those for a
# present-value costs a round trip that comes back as unknown-property -- or,
# on a controller that silently drops inapplicable requests, a full timeout.
# On a real site controller with 64 Files and 79 Trend Logs that was 648
# wasted requests and over a minute.  Schedule (17) does carry one: it is the
# value the schedule is commanding right now.
VALUE_TYPES = {
    0, 1, 2, 3, 4, 5, 7, 11, 12, 13, 14, 17, 19, 21, 22, 23, 24, 26, 28,
    30, 31, 37, 39, 40, 41, 42, 43, 44, 45, 46, 47, 48, 49, 50, 53, 54, 55,
    60, 63, 64,
}

# Of those, the ones whose present-value is numeric and which carry an
# Engineering Units property.  Binary and multi-state objects have none.
ANALOG_TYPES = {0, 1, 2, 12, 23, 24, 45, 46, 48}

# Short labels for table badges
OBJECT_SHORT = {
    0: "AI", 1: "AO", 2: "AV", 3: "BI", 4: "BO", 5: "BV",
    6: "CAL", 8: "DEV", 10: "FILE", 12: "LOOP", 13: "MSI", 14: "MSO",
    15: "NC", 16: "PRG", 17: "SCH", 19: "MSV", 20: "TL", 23: "ACC",
    40: "CSV", 45: "IV", 46: "LAV", 48: "PIV", 53: "CH", 54: "LO", 55: "BLO",
    56: "NP",
}

PROPERTIES = {
    "object-identifier": 75,
    "object-name": 77,
    "object-type": 79,
    "present-value": 85,
    "description": 28,
    "units": 117,
    "status-flags": 111,
    "event-state": 36,
    "reliability": 103,
    "out-of-service": 81,
    "cov-increment": 22,
    "vendor-name": 121,
    "vendor-identifier": 120,
    "model-name": 70,
    "firmware-revision": 44,
    "application-software-version": 12,
    "protocol-version": 98,
    "protocol-revision": 139,
    "system-status": 112,
    "location": 58,
    "object-list": 76,
    "max-apdu-length-accepted": 62,
    "segmentation-supported": 107,
    "number-of-states": 74,
    "state-text": 110,
    "polarity": 84,
    "relinquish-default": 104,
    "priority-array": 87,
    "database-revision": 155,
}

# Engineering units: the full BACnet enumeration, generated from the
# authoritative bacpypes3 table into bacnet/units.py.  Re-exported here so the
# rest of the code keeps importing from one place.
from .units import UNITS, unit_label  # noqa: E402,F401


# Only IDs that are widely documented; anything else renders as "Vendor N".
VENDORS = {
    0: "ASHRAE",
    1: "NIST",
}

SYSTEM_STATUS = {
    0: "Operational",
    1: "Operational Read-Only",
    2: "Download Required",
    3: "Download In Progress",
    4: "Non-Operational",
    5: "Backup In Progress",
    6: "Download Failed",
}

SEGMENTATION = {
    0: "Segmented Both",
    1: "Segmented Transmit",
    2: "Segmented Receive",
    3: "No Segmentation",
}
