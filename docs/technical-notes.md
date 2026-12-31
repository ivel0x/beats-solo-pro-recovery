# What the tool checks

This is a record of one repair on an A1881 and an interpretation of its matching 4A394 audio firmware. It is an unofficial procedure. The original repair ran on native macOS code. The public Mac tool uses the same cleanup report as the one-use program. It adds a second matching version read, interactive approval and another full check before the write.

The [Python window and CLI](python.md) use the same fixed request. Both current implementations have been exercised with simulated devices. The [Windows follow-up](case-report.md#would-this-work-for-another-pair) describes a partial result with an earlier tool. The timing measurements from the successful repair come from the original Mac investigation.

## Identification

The macOS transport looks for one USB HID device with vendor/product IDs `290B:0800`, manufacturer `Beats Electronics`, product `Solo Pro`, usage page `0xFF00` and 64-byte input and output reports. It compares the I/O Registry entry ID and watches for removal. The custom Bluetooth name is irrelevant. A local advisory lock limits concurrent copies for the current user. Close other utilities yourself.

The protocol parser expects report ID 2 and a single B2P frame. It checks the frame header, declared and available lengths, sequence, response command, status and checksum. A delayed reply to an earlier read cannot serve as a fresh cue. The checksum uses polynomial `0x04C11DB7`, initial value zero, no reflection and a final complement, stored little-endian. The HID report ID and trailing padding are excluded.

| Query | Acceptance condition for repair |
| --- | --- |
| Controller version | First 12 payload bytes match 1.9.12 |
| Controller hinge | Both cups physically open. The standard path requires an open reply. The [opt-in path](#closed-hinge-option) requires a closed reply. |
| Audio hinge | A valid zero for each timing cue. A timeout never counts. |
| Audio version | First 12 bytes match 40.1187016003000000.181 (4A394). Byte 24 is the active slot (`00` or `01`). Byte 25 is the pending value (`02`–`FE`). Both must stay the same until cleanup. |
| Update status | The 25-byte reply matches the recorded fields. Offset 0 is `DE`, 1–2 are zero and 17–24 are `00 00 00 00 FF 00 00 00`. |

Offsets start at zero after the reply status byte. The version and status fields are observations on this build. For a valid status reply the tools print only the listed offsets, in decimal, and their values in hexadecimal. The status match alone cannot rule out a real update.

## Where the active slot comes from

On 4A394 the two bytes in the version reply come from different sources. In the audio firmware, `0x1027C` reads bit 3 of a control word. The routine at `0x812D4` refreshes the cached slot from that reading. The version handler at `0x94D4C` copies the cached slot to byte 24 and reads the pending byte from the saved settings record for byte 25.

The cleanup routine at `0x80894` requests pending `FF`, refreshes the cached slot and requests a retry-count reset. We found no direct change to the active slot in that path. The same fixed request is used for either slot. A [community simulation of `00 92`](https://github.com/theProject/operation-solo/issues/1#issuecomment-8130639616) produced `00 FF` with bit 3 held at zero. The simulation assumed the saved change would persist and supplied the bit value at startup. We have no hardware confirmation of either assumption for slot `00`.

## What the pending byte means

The one confirmed repair involved `01 AE`. We reviewed the following paths in the 4A394 audio firmware to assess other pending values.

| Firmware offsets | Observation |
| --- | --- |
| `0x8CECC`, `0x818D8` | Initialization writes `FF` to byte zero of the settings record. The setter stores a byte and requests persistence. |
| `0x7FA64`, `0x8089A`, `0x968A4` | The direct calls to that setter pass an update value, the cleanup value `FF`, or a byte from a diagnostic command. An unexpected byte alone does not establish damage. |
| `0x812FA`, `0x817B2`, `0x81892`, `0x8E0BE` | These paths distinguish `FF` from a pending selection. |
| `0x90F5E`, `0x10328` | One path falls back to the current selection for bytes above `01`. The selector rejects every target above `01`. |
| `0x94D60`, `0x9695A` | The version and diagnostic paths read the saved byte. |

We found no separate meaning for values in `02`–`FE` in the paths reviewed. Static inspection cannot rule out other uses. Only `01 AE` with the controller reporting open has a confirmed end-to-end recovery. All other eligible readings are potential matches. The window limits repair to slot `01`. Terminal tools retain both slots with an extra warning for `00`. Neither tool offers cleanup for pending `00`, `01` or `FF`.

## Timing and outcome

1. Check for a matching startup pattern. The first check requires two timed version readings in separate windows and the update status. If the audio side is already responsive, an ordinary version read can rule out this fault.
2. Require two matching selections. In the window a matching read-only check enables a separate review on slot `01`. Review repeats the assessment and compares both bytes and the hinge condition with that check. Consent requires ticking the risk acknowledgment and choosing **Attempt repair once**. Both terminals ask for `repair`, case-insensitive. Persist an interruption warning before final sampling. Repeat the controller check, timed version read and update status read on the same open handle. Stop if either byte changes.
3. After the status read, wait up to 20 seconds for another suitable zero within the overall sampling budget. Aim for a 50 ms delay from that reply. Refuse the write outside 46–81 ms. The tolerance is a precaution around the observed timing. The actual timing margin is unknown.
4. Send the fixed update cleanup report at most once per attempt. Neither the approval text nor the observed bytes go into the request. The USB request carries no expected old value, so it cannot check for a change between the last read and the write. Check for a matching acknowledgment. Even if the reply is missing, give the device time and attempt read-only verification. There is no automatic retry.
5. Check the controller and require four quick open-state replies and three consecutive quick version responses with the original active slot and pending `FF`. A change from `00 92` to `00 FF` meets this version check. A change to `01 FF` leaves the outcome uncertain. USB verification cannot confirm sound, Bluetooth or persistence after power cycling. Test those after unplugging and folding.

In an earlier comparison on the faulty pair, 6 of 6 version requests sent about 50 ms after a zero worked. None of 6 at about 525 ms worked. The successful cleanup was sent 54.56 ms after a zero, and its reply arrived 328.99 ms after that zero. This is why the tool times the request from a fresh reply instead of using a fixed period.

## Closed hinge option

The [Windows diagnostic report](https://github.com/ivel0x/beats-solo-pro-recovery/issues/1#issuecomment-8240240586) contained 12 closed readings from each chip, eight identical `01 0C` replies and three matching status replies. All three version reads targeting 50 ms succeeded. This is evidence of a consistent pending selection. It does not establish the cause of the hinge readings or prove that cleanup will work.

When a regular check repeatedly observes closed replies from both chips, the window can ask whether both cups are actually unfolded. **Yes, check again** starts a separate read-only check. The equivalent terminal option is `--closed-hinge`. Each usable round requires an explicit `00` from each chip. An open reply, invalid response, different build, changed selection or mismatched update status stops this path. A diagnostic run can never authorize a change.

In a [follow-up Windows check](https://github.com/ivel0x/beats-solo-pro-recovery/issues/1#issuecomment-8240749385) the audio hinge timed out on the fourth round. The tool now skips rounds with a timeout on either hinge, the audio version or the read-only update status. Each new round starts with a fresh controller hinge request. Earlier validated version readings still count and the selection must stay consistent. A timeout supplies no hinge value, timing cue or update status.

Sampling is bounded by 26 rounds or 75 seconds per check, whichever comes first. After approval the tool requires a fresh version and matching status. Only a validated status reply starts the final 20-second window for a fresh pair of hinge readings. A missed read cannot extend either deadline. The cleanup request is never retried.

All matches in this mode are experimental. The warning describes the possibility of a remaining hinge fault. The same device must pass fresh version, status and timing checks before the single fixed request. The tool only reads the hinge state. The cleanup packet contains no user-supplied value.

During verification this mode can collect the three version readings even if either hinge still reports closed or replies are slow. Three readings of the same active slot with pending `FF` are reported separately. Complete USB verification still requires the acknowledgment, open hinges, expected firmware and normal reply times. A partial result returns 4 and must never prompt another attempt.

## Reading a USB log

The report uses elapsed time from the start of the session. Each request has a sequence number (`seq`), a request name, an outcome and the elapsed milliseconds measured by the host. A timeout means no matching response reached the tool before the deadline. Late replies from earlier requests cannot satisfy a later one.

| Log field | Interpretation |
| --- | --- |
| `controller_hinge` | The USB controller's view of the cups. `01` means open. `00` means the controller does not see both cups open. A timeout gives no position information. |
| `audio_hinge` | The audio chip's copy of the hinge state. A zero while the controller reports open can occur during startup. |
| `audio_version` | A valid 4A394 response includes the active and pending selections. |
| `target_ms`, `after_zero_ms` | Intended delay and measured host send time after an audio zero. `elapsed_ms` measures the separate request round trip. |
| `update_status` | Once 4A394 responds, the tool can read status with `0x1122 DE 00`. It prints only the 11 selected fields and flags differences. This request is read-only. |
| `cleanup` | Only repair mode can send this request. Acknowledgment still requires read-only verification. |

**Regular check.** The normal read deadline is 1.85 seconds. A read-only check retries a controller hinge timeout up to twice per session, each after a 250 ms pause with a fresh sequence number. If the controller reports closed or still times out, `--check` uses the remaining time for up to four observation rounds. It returns 3 (inconclusive) even if later readings show open. Invalid responses or a changed device still stop the run.

**Timing test.** After verifying controller 1.9.12, `--diagnose` starts up to 12 rounds within 75 seconds. Each read gets up to five seconds. If no controller reading confirms open, the log still includes the audio observations and the command returns 3.

**Observation rounds.** Both read-only paths record the controller and audio hinge states separately. A controller `00` or timeout still allows an audio query. Each round tries one audio version or update status request. The first valid 4A394 response allows a status read in the next round. The tool then interleaves status reads with version reads so they do not compete for the same startup interval.

- After an audio `00`, the timing test cycles version reads across 50, 25 and 100 ms targets. The short check and timed status reads use 50 ms.
- After an audio `01` or timeout, the tool tries a direct read. These replies count toward the totals and stay separate from the timing comparison.
- A repeated current/pending pair and matching status fields describe the saved state. They cannot establish the physical hinge position or a safe write time. A controller and audio chip that both report `00` do not show the open/closed mismatch seen in the original recovery.

**Repair remains separate.** The standard repair path stops on a missed controller hinge reading. It requires open controller readings before offering confirmation, during the fresh checks before cleanup and during verification. The [closed hinge option](#closed-hinge-option) requires its own checks. No diagnostic results carry into repair mode.

**Saving reports.** USB report v3 starts in the [local reports folder](python.md#where-reports-are-saved). Each run has its own file. The tools replace it at checkpoints, leaving disk access outside the final timing window. Diagnosis can continue if storage fails. A repair requires a saved starting record and a persisted warning before the final checks.

| Saved state | Meaning |
| --- | --- |
| `checking` | A check started. The tool has not armed a write. |
| `no_write` | This run finished without attempting a settings change. |
| `armed` | Final sampling may have started. A change is possible even if the program stopped before recording a reply. |
| `uncertain` | The request may have gone through. Acknowledgment or full verification is missing. |
| `verified` | The acknowledgment and USB verification passed. Bluetooth still needs testing. |

The last three states mean **do not repeat the repair**. A read-only follow-up creates a separate report and never resumes an interrupted attempt. The window holds the session lock from loading reports until it closes. Each CLI holds it through the final report save. This prevents an active attempt from looking like an interrupted one to a second copy.

Local history can miss attempts from older versions or other computers, and reports omit headset identifiers. Confirm that this pair has never had a USB repair attempt before approving one. If the final save fails, the previous warning may be the last state on disk. Review the on-screen result as well.

Completed reports include an exit code. Optional owner answers about pairing, playback, reconnection and taps are independent of the USB result. A skipped answer stays **Not tested**.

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
| 0 | Timing test completed, no pending selection, or cleanup acknowledged and USB checks passed. Read the printed result. |
| 1 | Tooling, USB access or session lock unavailable |
| 2 | Read-only check matched the original `01 AE` case with the controller reporting open |
| 3 | A check failed or the result was inconclusive before a write |
| 4 | Attempt made, outcome uncertain. Do not run repair again. |
| 5 | Canceled or no interactive terminal |
| 6 | Read-only check found a potential match. This includes every match with the closed hinge option. |
| 64 | Invalid arguments |

Run `sh tests/run.sh` to exercise the protocol and recovery decision logic with generated replies. The tests do not validate macOS USB timing, physical hardware or persistence. To review the implementation, see [macOS transport](../src/macos.m), [decision logic](../src/recovery.c) and [wire format](../src/protocol.c).
