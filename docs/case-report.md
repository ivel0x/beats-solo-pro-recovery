# Beats Solo Pro flashing white, tapping twice and missing from Bluetooth

One pair of Solo Pro headphones would charge and light up. Every couple of seconds there were two faint taps, but the phone and Mac could never find the headphones. The mode button had no obvious effect. Repeated battery drains and the usual button reset had already been tried.

**What worked was clearing a stuck firmware update setting over the Lightning cable.** The same firmware kept running. The owner confirmed that the headphones paired, played audio and stopped tapping after unplugging and cycling power by folding them.

## The clue in the version reply

The USB controller could answer even when the audio chip was barely responding. With both cups open, the controller consistently reported open. The audio chip sometimes returned a zero for its own copy of that state. A version request about 50 ms after receiving a zero often caught the audio chip during startup.

The final two bytes of the version reply turned out to matter more than the version number.

| Observation on one A1881 | Before cleanup | After cleanup |
| --- | --- | --- |
| Controller and audio builds | 1.9.12 and 4A394 | 1.9.12 and 4A394 |
| Current firmware selection | `01` | `01` |
| Pending firmware selection | `AE` in five timed checks and again before repair | `FF` in three consecutive checks |
| Audio responses | Brief bursts with long gaps | Three version replies in 5–6 ms each |
| Bluetooth | No pairing on phone or Mac | Mac detected an announcement, phone paired and played audio |
| Repeating taps | Present | Stopped |

An earlier USB factory reset was acknowledged but the symptoms continued. The separate cleanup request received an acknowledgment too. This time the pending selection changed and Bluetooth returned about three seconds later.

## Most likely explanation

The audio chip appears to have been repeatedly trying to start with an invalid pending firmware choice. The startup code can request a restart even when the firmware selector rejects the choice. That fits the measurements. There was no direct crash log or restart counter, and cleanup also affects retry state. We cannot isolate which part of the cleanup was decisive.

The Bluetooth name was garbled when the headphones reappeared. The firmware keeps the custom name and pending selection in the same saved settings record. Damaged settings could explain both observations. The owner renamed the headphones normally. We have no evidence of what originally damaged the record.

## Would this work for another pair?

The [macOS utility](../README.md) starts with a read-only diagnosis. We have one confirmed recovery for `01 AE`, using the original one-use native macOS implementation. Another [Solo Pro owner reported `00 92`](https://github.com/theProject/operation-solo/issues/1#issuecomment-8130007958) on the same builds. The tools treat that combination and all other eligible readings outside `01 AE` as a **potential match** and require extra consent. Recovery with active slot `00` remains unverified. The [Python repair](python.md) remains unverified on headphones.

For the specific timings, limits and refusal conditions, see the [technical notes](technical-notes.md).
