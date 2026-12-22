# Site test for bacpro 1.10

The audit tested bacpro on loopback only: simulators, bacpypes3, pymodbus,
bacnet-stack and virtual serial lines. This page is the test on a real site.
It checks what loopback cannot show: real adapters and converters, real
controllers and their timing, the Windows firewall, and the numbers a
technician sees against the site's own BMS front end.

Do the read-only part (A) first, all of it. Do the write part (B) only after A
has passed, and only to the one spare point named below.

## Before you go

- [ ] The site owner, or the controls contractor, has agreed to the test and
      to its time window.
- [ ] **The spare point is named, in writing, by the user of this report (not
      chosen on the day).** Fill in:

      | | |
      |---|---|
      | Device instance | |
      | Object (type and instance) | |
      | What it is wired to | nothing / a test output / ... |
      | Priority to write at | 8 unless the site says otherwise |
      | Value to write | |
      | Who agreed it | |

      bacpro refuses priority 6 and asks a second, explicit question before
      priority 1 or 2. Neither is needed for this test.

- [ ] If a Modbus write is to be tested: a spare holding register named the
      same way (unit, address, value). If there is none, skip B4.
- [ ] The laptop has the bacpro 1.10 build from the branch's Windows CI run
      (installer or exe), not a copy built by hand. Note the version shown in
      the rail.
- [ ] Wireshark is installed, for A2.
- [ ] Copy the existing bacpro data folder aside if this laptop has used
      bacpro before, so settings and inventory can be put back.

## A. Read only

Nothing in part A writes to a device. Scans send Who-Is, reads send
ReadProperty / ReadPropertyMultiple, Modbus sweeps send reads, and the
MS/TP and RTU tools listen before they send anything.

| # | Step | Expected | Result |
|---|------|----------|--------|
| A1 | Start bacpro. Time it from double-click to the device list. | Ready in under 3 s. bacpro adds its Windows Firewall rule for the BACnet/IP port, or says plainly that it could not (README, Windows Firewall); note which. No error banner. | |
| A2 | Start a Wireshark capture on every adapter (filter `udp port 47808`, or the port set in Settings). Press Scan. | Two Who-Is per adapter per attempt, sent as Original-Broadcast-NPDU: one for the local network and one for every network behind a router (DNET 65535). With "Include devices behind routers" off, only the first. First rows appear in under 1.5 s. (CONFORMANCE BIP-7) | |
| A3 | Compare the device list with the BMS front end's. | Same devices, same names and instances. Note any device bacpro shows that the front end does not, and the reverse. | |
| A4 | Open one controller with at least 50 points. Pick ten: an analog input, an analog value, a binary input, a binary output, a multi-state value, and five others. | Name, value, units and status match the front end. Multi-state and binary points show the controller's own state texts. | |
| A5 | Load the largest controller on site. Time it. | 3,000 points in under 2 s on BACnet/IP. Scrolling stays smooth. | |
| A6 | Open a commandable point (an AO or AV). Read its priority array. | It matches the front end's view of the same point. While it is being read the slots show "…"; if it cannot be read bacpro says so and does not show 16 NULL slots. | |
| A7 | Unplug the network cable for 30 s, then plug it back in. | Values go to "last value" markers, not to zeros or blanks, and come back live on their own. | |
| A8 | Routed devices (MS/TP behind a router), if the site has any: read one routed device's points. | Points load; the device is reached through its network number. | |
| A9 | BBMD / foreign device, if the site needs it: register with the site BBMD. | Registration is reported, renewals are shown, unregister removes the entry. | |
| A10 | MS/TP direct, with a USB to RS-485 converter, if the site has a trunk you may join: press **Test adapter**, then **Connect** with baud **Auto-detect** and MAC **auto**. Watch the controllers' MS/TP error counters on the front end, if it shows them, before and after. | Test adapter only listens on a live trunk. bacpro finds the baud, takes a free MAC, and joins the token ring; error counters do not rise. Note the converter and its USB latency timer, especially at 9600 baud. (CONFORMANCE MSTP-12, MSTP-13) | |
| A11 | Modbus TCP, to a meter or gateway: connect, sweep units 1 to 247 at the Balanced pace (Settings, Network load), read the registers the meter's manual lists. | The sweep holds at most 4 connections to the gateway and takes about 20 s when most units are silent (less if the gateway answers "absent" itself). A BMS already connected to the gateway keeps its connection. Values match the meter's own display, in the byte order and scaling set. | |
| A12 | Modbus RTU, with a converter: press **Find line settings**, then sweep. | Find line settings listens first and transmits only on a silent line. A silent unit is asked again after the first pass; on a noisy line sweep twice before deciding a unit is not there. A unit listed as **garbled** answered with a bad frame twice: check baud, parity and wiring. (CONFORMANCE MB-15) | |
| A13 | Export the point list as CSV. | It matches the screen, including the last-value markers. | |
| A14 | Open the Command log. | The MS/TP and Modbus connections, Find line settings, Test adapter and any BBMD registration above are listed, each saying what was done. Scans, reads and exports are not commands and are not listed. | |
| A15 | Leave bacpro polling one controller for an hour. Note memory use (Task Manager) at the start and the end. | Memory does not keep rising; values stay live. | |

Stop here if any of A1 to A15 failed, and report it before part B.

## B. Writes: the spare point only

Write only to the spare point and register named above. Record the point's
value and its whole priority array (A6) before B1, so it can be put back.

| # | Step | Expected | Result |
|---|------|----------|--------|
| B1 | Open the spare point. Write the agreed value at the agreed priority. | The confirmation names the device, the point, the priority and the value, and says if the priority array was not read. After Write, the readback shows the new value in under 1 s, and the front end shows it too. The Command log has the write with its outcome. | |
| B2 | Relinquish the same priority. | The confirmation says which slot is released. The value returns to what the next slot holds; the priority array matches what you recorded, apart from the slot you released. No other system's slot is touched. | |
| B3 | Start a write at priority 1, then press Cancel at the second question. | bacpro asks a second, explicit life-safety question. After Cancel nothing is sent (check the Command log). | |
| B4 | Modbus, only if a spare register was named: read it and note its value, write the agreed value, then read it back. | The confirmation names the target, the unit, the address, the value with its format, and the function code. Readback matches. Modbus has no priority and no relinquish: the old value has to be written back by hand (see Afterwards). | |
| B5 | MS/TP, only if the spare point is on an MS/TP controller bacpro joined in A10: write it once. | The write is sent once. If the reply is lost, bacpro says the write may have applied and asks you to read the value back; it does not send it again. | |

## Afterwards

- [ ] Put the spare point back as recorded: relinquish the slot written in B1
      if B2 did not, and check the priority array against your record.
- [ ] If B4 was done, write the spare register's old value back and read it.
- [ ] Export the Command log and attach it.
- [ ] Put the saved bacpro data folder back, if you copied one aside.
- [ ] Send the filled-in tables, the Wireshark capture from A2, and the
      Command log export.
