# What the tool checks

This is a record of one repair on an A1881 and an interpretation of its matching 4A394 audio firmware. It is an unofficial procedure. The original repair ran on native macOS code. The public Mac tool uses the same cleanup report as the one-use program. It adds a second matching version read, interactive approval and another full check before the write.

The separate [Python script](python.md) is an **untested convenience port**. We compared its generated reports offline. The physical timings in this document all come from the original Mac investigation.

## Identification

The macOS transport looks for one USB HID device with vendor/product IDs `290B:0800`, manufacturer `Beats Electronics`, product `Solo Pro`, usage page `0xFF00` and 64-byte input and output reports. It compares the I/O Registry entry ID and watches for removal. The custom Bluetooth name is irrelevant. A local advisory lock limits concurrent copies for the current user. Close other utilities yourself.

The protocol parser expects report ID 2 and a single B2P frame. It checks the frame header, declared and available lengths, sequence, response command, status and checksum. A delayed reply to an earlier read cannot serve as a fresh cue. The checksum uses polynomial `0x04C11DB7`, initial value zero, no reflection and a final complement, stored little-endian. The HID report ID and trailing padding are excluded.

| Query | Acceptance condition for repair |
| --- | --- |
| Controller version | First 12 payload bytes match 1.9.12 |
| Controller hinge | Both cups open |
| Audio hinge | A valid zero while the controller sees open. A timeout never counts. |
| Audio version | First 12 bytes match 40.1187016003000000.181 (4A394), bytes 24 and 25 are `01 AE` |
| Update status | The 25-byte reply matches the recorded fields. Offset 0 is `DE`, 1–2 are zero and 17–24 are `00 00 00 00 FF 00 00 00`. |

Offsets start at zero after the reply status byte. The version and status fields are observations on this build. Only the listed status offsets were retained. Other data is ignored. The status match alone cannot rule out a real update.

## Timing and outcome

1. Check for a matching startup pattern. The first check requires two timed version readings in separate windows and the update status. If the audio side is already responsive, an ordinary version read can rule out this fault.
2. For repair, require a terminal and an exact confirmation. Repeat the controller check, a timed version read and an update status read on the same connected device.
3. After the status read, wait up to 20 seconds for another suitable zero within the overall sampling budget. Aim for a 50 ms delay from that reply. Refuse the write outside 46–81 ms. The tolerance is a precaution around the observed timing. The actual timing margin is unknown.
4. Send the fixed update cleanup report at most once per invocation. Check for a matching acknowledgment. Even if the reply is missing, give the device time and attempt read-only verification. There is no automatic retry.
5. Check the controller and require four quick open-state replies and three consecutive quick `01 FF` version responses. USB verification cannot confirm sound or Bluetooth. Test those after unplugging and folding.

In an earlier comparison on the faulty pair, 6 of 6 version requests sent about 50 ms after a zero worked. None of 6 at about 525 ms worked. The successful cleanup was sent 54.56 ms after a zero, and its reply arrived 328.99 ms after that zero. This is why the tool times the request from a fresh reply instead of using a fixed period.

## How we interpreted the cause

These offsets refer to the audio firmware image examined for 4A394. They document the reasoning behind the checks. No vendor code or firmware is bundled.

| Firmware observation | Interpretation |
| --- | --- |
| `0x8E0B6`, `0x8E0BA` | The application sets its on flag, then checks for a pending selection. An open hinge alone cannot establish that it reached this point. |
| `0x94D56`, `0x10328`, `0x80834` | The last version field comes from byte 0 of the settings record. The selector accepts 0 or 1. A separate path can increment `fwTries` and queue a restart after a rejected choice. |
| `0x80894` | Update cleanup sets the pending field to `FF` and requests a retry-count reset. Only the pending field was verified by readback. |
| `0x943D8`, `0x70054`, `0x834AA` | The custom name starts at byte `0x69` in the same 240-byte `new_var` record. An empty custom name falls back to “Solo Pro”. |

A reset acknowledgment establishes receipt. We do not know whether the earlier factory reset completed. The timing and later recovery support a startup loop linked to saved update state. They do not establish how the value became invalid or prove that every similar failure is software-related.

## Command results

| Exit | Meaning |
| --- | --- |
| 0 | No pending selection, or cleanup acknowledged and USB checks passed. Read the printed result. |
| 1 | Tooling, USB access or session lock unavailable |
| 2 | Read-only check found the matching case |
| 3 | A check failed or the result was inconclusive before a write |
| 4 | Attempt made, outcome uncertain. Do not run repair again. |
| 5 | Canceled or no interactive terminal |
| 64 | Invalid arguments |

Run `sh tests/run.sh` to exercise the protocol and recovery decision logic with generated replies. The tests do not validate macOS USB timing, physical hardware or persistence. To review the implementation, see [macOS transport](../src/macos.m), [decision logic](../src/recovery.c) and [wire format](../src/protocol.c).
