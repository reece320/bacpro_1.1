# Exception handlers that do not re-raise (Phase 7)

The brief asks for dead code and swallowing excepts to be found and dealt with.
This file lists every exception handler in the product code whose whole body
is `pass`, `continue`, or `return` of a constant, and says why each one is safe
or how it was fixed.

## Method

- Scope: the 28 product `.py` files (`git ls-files '*.py'` without `tests/`,
  `tools/`, `test_*.py`, `testenv.py`, `run_tests.py`, `conftest.py` and
  `check_release.py`).
- Each file is parsed with Python's `ast` module (`tools/excepts_scan.py`). A
  handler is listed when its body is a single `pass`, `continue` or `return`
  of a constant (`None`, `False`, a string or a number). A handler that logs,
  sets a flag, marks a row or re-raises is not listed.
- `tests/test_excepts_documented.py` fails when the scan finds a handler this
  file does not list, or when this file lists one that has gone. A new silent
  handler has to be fixed or given its reason here.
- Each handler is sorted into a kind by where it is and what its `try` does.
  Any handler that is not clearly cleanup, parsing, an optional driver feature,
  simulator code or start-up was read one by one. The verdict for each is
  in the table below.
- 144 handlers at the start of Phase 7, 139 now.

## Fixed in Phase 7

Each fix started with a failing test.

| Commit | Where | Before | After |
|---|---|---|---|
| 20ff736 | `audit_log.py` `record` | A command log entry the disk refused (full disk, read-only folder) was dropped from the file with no word. The entry was still in memory but was not in the CSV export. | The entry is marked `saved: false` and kept in memory. The export includes it. The Command log view shows how many entries could not be saved and why, and asks for the CSV to be exported now. |
| 383bb16 | `settings.py` `save` | Settings the disk refused were reported as saved. | The settings apply for this session only, and the toast and the Settings view say so. |
| a2d39e2 | `settings.py` `load` | An unreadable `settings.json` was ignored and then overwritten by the next save. | The file is kept as `settings.json.unreadable`. bacpro runs on the defaults and says so in a toast and in the Settings view. |
| 39458d3 | `inventory.py` `load` | An unreadable `inventory.json` started an empty list that was then saved over the old file. | The file is kept as `inventory.json.unreadable`, and a warning is logged. |
| 8fd8bb3 | `modbus/api.py` `_audit` | A Modbus write or connect entry the command log could not take was lost without a trace. | The entry is written to the application log with its full text. |

## Front end: catch blocks that do not use the error

ESLint (`no-unused-vars`) flagged 26 `catch (err)` blocks in
`static/app.js` that never look at the error. Each was read. Four of them
hid a failure the operator needed to see, and are fixed:

| Commit | Where | Before | After |
|---|---|---|---|
| d22e280 | `loadPriority` | A Priority_Array read that failed, or had not come back yet, was drawn as 16 NULL slots ("nothing commands this point"). | The slots show as unknown, the drawer says why, with a Retry, and the relinquish and write confirmations say the array was not read. |
| a2798a8 | `loadPriority` | (found while fixing d22e280) An answer that arrived after the operator opened another point was drawn on that point. | Only the latest answer for the point on screen is drawn. |
| 7eb8bde | `loadSettings` | With bacpro not answering, the Settings view asked for the settings again on every draw: 2156 requests in 3 s. | The view says the settings could not be read, with a Retry. |
| 6046d0c | `loadAudit` | The Command log said "No commands issued yet" when it could not read the log. | It says the log could not be read, with a Retry. |

The other 23 are deliberate. They now use a `catch` with no binding
(`catch { ... }`), which says so, and ESLint treats an unused binding as
an error.

| Function | What is ignored | Why it is safe |
|---|---|---|
| `api` | A reply body that is not JSON | The status code still decides; the error path reports it. |
| `loadPorts` | The MS/TP serial port list could not be fetched | The list says "Port scan failed". |
| `pollMstp` | One MS/TP status poll failed | The next poll reports it; the connection pill shows the service state. |
| `loadInterfaces` | The adapter list could not be fetched | A scan still runs on the default adapter. |
| `selectDevice`, `backToSummary` | `history.pushState` refused (file:// or a locked-down browser) | Only the back button is affected. |
| `refreshDeviceRow` | The Device object re-read for a scan row failed | The row keeps what the scan read; the points are already on screen. |
| `drawerWidth`, `saveDrawerWidth`, the drawer resize handlers (x2), `uiState`, `saveUi`, `initSidebar` (x2), `toggleFieldCustomiser` | `localStorage` refused (private mode, quota) | Layout preferences only: they do not persist. |
| `renderModbusView` | Clearing the Modbus traffic log failed | The panel is refreshed straight after and still shows the traffic. |
| `refreshTraffic` | The Modbus traffic fetch failed | The panel keeps its last contents. |
| `modRefreshStatus` | The Modbus status fetch failed | The view keeps its last state; the connection pill says the service is offline. |
| `loadModbusPorts` | The Modbus serial port list could not be fetched | The list keeps its last contents. |
| `refreshBbmd` | The BBMD status fetch failed | The Network view keeps its last state; the connection pill says the service is offline. |
| `refreshStatus` | The status fetch failed | It sets the connection pill to "Service offline". |
| `restoreFromHash` | Restoring a device from the inventory failed on reload | The empty start screen is shown. |

`loadBinaryTexts` already had no binding: Active_Text and Inactive_Text are
labels, and without them the drawer says Active and Inactive.

## Current handlers

Handlers found: 147.

| Kind | Count | Why it is safe |
|---|---:|---|
| cleanup | 22 | Closing, releasing, flushing or deleting during cleanup or shutdown |
| parse | 31 | A value that is not a number, address or record is skipped or refused (the caller reports it) |
| driver | 24 | Optional serial-driver features and diagnostics (latency timer, RS-485 mode, process names) |
| sim | 17 | The built-in simulators (demo and test devices, not on the plant path) |
| startup | 10 | Launcher and start-up (log folder, signal handlers, message boxes, version file) |
| text | 4 | CharacterString decoding. DBCS: an unknown or mis-declared code page keeps the ASCII and marks the rest, never a guessed code page. JIS X 0208: tries the JIS forms (ISO-2022-JP, raw row/cell pairs, EUC-JP, Shift-JIS) in turn, then ASCII with replacement marks |
| loop | 2 | Socket timeout or full queue in a poll loop |
| reviewed one by one | 29 | See the next table |

## Reviewed one by one

| Where | Handler | Verdict |
|---|---|---|
| `audit_log.py` `_read` | `except OSError: pass` | Unreadable log at start: the in-memory log starts empty and new entries are still appended, so nothing on disk is overwritten. |
| `bacnet/client.py` `_grow_receive_buffer` | `except (OSError, ValueError): continue` | Tries smaller receive buffers until the OS accepts one; the default stays if none is accepted. |
| `bacnet/client.py` `_recv_loop` | `except Exception: continue` | One malformed frame must not stop the receiver. Reply parse errors are caught further in and reported to the waiting request ("Malformed ComplexACK", "Unparseable BACnet error response"), so this only catches the unexpected; a dropped frame becomes a timeout, never a value. |
| `bacnet/client.py` `_send_segment_ack` | `except OSError: pass` | A SegmentACK that cannot be sent: the device re-sends or aborts, and the read reports a timeout or abort. |
| `bacnet/client.py` `burst` | `except OSError: pass` | One broadcast interface that cannot send; the others still go. |
| `bacnet/client.py` `locate` | `except OSError: pass` | One unicast locate probe that cannot send; the next address is tried. |
| `cov.py` `_cancel` | `except BacnetTimeout: return False` | A COV cancellation nobody answered: the caller stops trying, and the subscription's 120 s lifetime ends it. |
| `cov.py` `_cancel` | `except Exception: pass` | A COV cancellation the controller refused or that could not be sent: the same lifetime ends it. |
| `bacnet/client.py` `write_property` | `except BacnetError: pass` | The route probe before a write answered with an error: the device is there, so the route is pinned. A timeout or not-located still refuses the write (raised above this line). |
| `bacnet/mstp.py` `_close_serial` | `except Exception: pass` | Closing a port that is already gone. |
| `bacnet/mstp.py` `_deliver` | `except Exception: pass` | An application handler fault on an unconfirmed message (I-Am is recorded before it) must not stop the MS/TP state machine. |
| `bacnet/mstp.py` `_input_pending` | `except Exception: return False` | A port that cannot report waiting bytes reads as none waiting; the next read sees the data. |
| `modbus/linefind.py` `_capture` | `except Exception: pass` | A port that cannot report waiting bytes during the line search. |
| `modbus/linefind.py` `probe` | `except mc.ModbusError: continue` | One probe that got no valid answer; the next setting is tried. |
| `modbus/master.py` `_exchange_locked` | `except Exception: pass` | Shortening the port timeout to drain stale bytes; a port without it drains at the normal timeout. |
| `modbus/master.py` `_record` | `except Exception: pass` | The traffic log never breaks a read (the read's own result is unaffected). |
| `modbus/master.py` `_silence_gap` | `except Exception: pass` | Optional low-latency timing helper; the default gap applies without it. |
| `modbus/master.py` `close` | `except Exception: pass` (x2) | Closing a port or releasing its owner during shutdown. |
| `modbus/master.py` `probe_unit` | `except Exception: continue` | Device identification (FC43/14) is optional; the unit's online status comes from the read before it. |
| `modbus/master.py` `probe_unit` | `except Exception: pass` | Device identification (FC43/14) is optional; the unit's online status comes from the read before it. |
| `modbus/master.py` `_rest_of_identity` | `except Exception: pass` | The objects after More Follows (FC43/14) are optional: the unit is already online and keeps the objects its first reply named. |
| `modbus/master.py` `open` | `except OSError: return False` | Connecting the master's own connection ahead of a unit sweep, so a device that takes one connection gives it to the master and not to another lane. If the device refuses, the sweep's first request on that connection reports the refusal and the unit is asked again. |
| `server.py` `_after_silent_rpm` | `except BacnetTimeout: pass` | Deliberate: a timeout here is the answer (offline, or RPM dropped). See the docstring. |
| `server.py` `_after_silent_rpm` | `except BacnetTimeout: return 'silent'` | Deliberate: a timeout here is the answer (offline, or RPM dropped). See the docstring. |
| `server.py` `_apdu_batch_size` | `except Exception: pass` | Falls back to the default batch size. |
| `server.py` `_load_device_cache` | `except (OSError, ValueError): return None` | An unreadable or stale object-list cache is not used; the device is walked again. |
| `server.py` `_load_device_cache` | `except Exception: return None` | An unreadable or stale object-list cache is not used; the device is walked again. |
| `server.py` `_read_indexed_parallel` | `except Exception: continue` | A lost batch is a gap: those rows are marked unread (fixed in Phase 3), not given old values. |
| `server.py` `_save_device_cache` | `except OSError: pass` | The object-list cache is a speed-up only; not saving it costs a re-walk next time. |
| `server.py` `_same_written` | `except Exception: return False` | A value read back that this point type cannot be written with is not the value bacpro wrote, so the slot is not claimed. |
| `server.py` `api_mstp_connect` | `except Exception: pass` | Setting the baud found by the probe on a port that was already at that baud during the probe; a fake port may lack the attribute. |
| `server.py` `binary_texts` | `except Exception: pass` | Active_Text/Inactive_Text are labels; without them the drawer says Active/Inactive. |
| `server.py` `check_point` | `except BacnetError: pass` | The controller itself refused the label, so it is gone: a change, which stops the write. A timeout is raised above this line and also stops it. |
| `server.py` `has_priority_array` | `except Exception: return None` | No answer: nothing is decided and the write goes as it would have before (13bb4e2). |

## Every other handler, by kind

**cleanup** (22): `bacnet/adapter_check.py` `diagnose` (Exception); `bacnet/client.py` `_bind_receiver` (OSError); `bacnet/client.py` `_bind_sender` (OSError); `bacnet/client.py` `_release` (OSError); `bacnet/client.py` `_release` (OSError); `bacnet/client.py` `reclaim_port` (OSError); `bacnet/rs485.py` `after_tx` (Exception); `bacnet/rs485.py` `open_port` (Exception); `modbus/api.py` `_disconnect` (Exception); `modbus/api.py` `api_modbus_connect` (Exception); `modbus/api.py` `api_modbus_sim_stop` (Exception); `modbus/linefind.py` `_set` (Exception); `modbus/master.py` `__init__` (Exception); `modbus/master.py` `_link_lost` (Exception); `modbus/master.py` `close` (OSError); `modbus/master.py` `reconfigure` (Exception); `run.py` `_close` (Exception); `run.py` `main` (OSError); `server.py` `_close_quietly` (Exception); `server.py` `api_cache_clear` (OSError); `server.py` `api_cache_clear` (OSError); `server.py` `disconnect_mstp` (Exception).

**parse** (33): `audit_log.py` `_read` (ValueError); `bacnet/client.py` `_device_key` ((TypeError, IndexError, ValueError)); `bacnet/client.py` `_record_attempt` ((TypeError, IndexError, ValueError)); `bacnet/client.py` `_reply_matches` ((TypeError, ValueError, IndexError)); `bacnet/client.py` `_route_key` ((TypeError, IndexError, ValueError)); `bacnet/client.py` `_other_senders` (ValueError); `bacnet/client.py` `_sender_for` (ValueError); `bacnet/client.py` `_window` ((TypeError, IndexError, ValueError)); `bacnet/client.py` `locate` ((TypeError, IndexError, ValueError)); `bacnet/client.py` `who_is` ((TypeError, ValueError)); `bacnet/encoding.py` `_min_signed` (OverflowError); `bacnet/mstp.py` `route_for` ((TypeError, ValueError)); `inventory.py` `load` ((KeyError, TypeError, ValueError)); `modbus/codec.py` `value_text` (OverflowError); `server.py` `_device_arg` ((TypeError, ValueError)); `server.py` `_hex_mac` ((TypeError, ValueError)); `server.py` `_learn_width` (ValueError); `server.py` `_loopback_peer` (ValueError); `server.py` `_note_max_apdu` ((TypeError, ValueError)); `server.py` `_restore_learned` ((TypeError, ValueError)); `server.py` `api_devices_recheck` ((KeyError, TypeError, ValueError)); `server.py` `api_devices_recheck` ((KeyError, TypeError, ValueError)); `server.py` `instance_in_ranges` ((TypeError, ValueError)); `server.py` `note_priority_array` ((TypeError, ValueError)); `server.py` `parse_instance_ranges` (ValueError); `server.py` `parse_instance_ranges` (ValueError); `server.py` `parse_instance_ranges` (ValueError); `server.py` `parse_networks` ((TypeError, ValueError)); `server.py` `parse_targets` (ValueError); `server.py` `read_live_batch` ((IndexError, TypeError)); `server.py` `read_metadata_batch` ((IndexError, TypeError)); `server.py` `refuse_json_that_is_not_an_object` (ValueError); `settings.py` `_clean_types` ((TypeError, ValueError)).

**driver** (24): `bacnet/adapter_check.py` `_transmit_check` (Exception); `bacnet/adapters.py` `_read` (OSError); `bacnet/adapters.py` `scan_linux_usb` (ValueError); `bacnet/netinfo.py` `_from_psutil` (Exception); `bacnet/netinfo.py` `_prefix_from_mask` (Exception); `bacnet/netinfo.py` `_primary_ip` (OSError); `bacnet/netinfo.py` `flush` (Exception); `bacnet/netinfo.py` `udp_port_owners` (Exception); `bacnet/netinfo.py` `udp_port_owners` (Exception); `bacnet/rs485.py` `_try_low_latency` (Exception); `bacnet/rs485.py` `_try_low_latency` (OSError); `bacnet/rs485.py` `_windows_ftdi_latency` (OSError); `bacnet/rs485.py` `_windows_ftdi_latency` (OSError); `bacnet/rs485.py` `_windows_ftdi_latency` (OSError); `bacnet/rs485.py` `enter` (Exception); `bacnet/rs485.py` `exit` (Exception); `bacnet/rs485.py` `exit` (Exception); `bacnet/rs485.py` `open_port` ((AttributeError, ValueError)); `bacnet/rs485.py` `open_port` (Exception); `bacnet/rs485.py` `open_port` (Exception); `bacnet/rs485.py` `open_port` (Exception); `bacnet/rs485.py` `read_latency_ms` (Exception); `bacnet/rs485.py` `setup` (Exception); `bacnet/rs485.py` `setup` (Exception).

**sim** (17): `bacnet/mstp_sim.py` `_write` (Exception); `bacnet/simulator.py` `_handle_read_property` (Exception); `bacnet/simulator.py` `_handle_rpm` (Exception); `bacnet/simulator.py` `_handle_write_property` (Exception); `bacnet/simulator.py` `_loop` (Exception); `bacnet/simulator.py` `_loop` (Exception); `bacnet/simulator.py` `_loop` (socket.timeout); `bacnet/simulator.py` `_send` (OSError); `bacnet/simulator.py` `_send_bvlc` (OSError); `bacnet/simulator.py` `stop` (OSError); `modbus/slave.py` `_accept_loop` (socket.timeout); `modbus/slave.py` `_answer` (mc.ModbusError); `modbus/slave.py` `_loop` (Exception); `modbus/slave.py` `_serve` (OSError); `modbus/slave.py` `_serve` (OSError); `modbus/slave.py` `stop` (OSError); `modbus/slave.py` `stop` (OSError).

**startup** (10): `paths.py` `app_version` (OSError); `run.py` `_message_box` (Exception); `run.py` `_stop_on_signals` ((ValueError, OSError)); `run.py` `hook` (Exception); `run.py` `identify` (Exception); `run.py` `install_excepthook` (Exception); `run.py` `main` (KeyboardInterrupt); `run.py` `redirect_streams` (OSError); `run.py` `setup_logging` (OSError); `run.py` `setup_logging` (OSError).

**text** (4): `bacnet/encoding.py` `_dbcs_text` ((LookupError, UnicodeDecodeError)); `bacnet/encoding.py` `_jis_text` (UnicodeDecodeError); `bacnet/encoding.py` `_jis_text` (UnicodeDecodeError); `bacnet/encoding.py` `_jis_text` (UnicodeDecodeError).

**loop** (2): `bacnet/client.py` `_handle_frame` (queue.Full); `bacnet/client.py` `_recv_loop` (socket.timeout).

