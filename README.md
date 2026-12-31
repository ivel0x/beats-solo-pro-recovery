# Beats Solo Pro USB recovery

**Flashing white, two faint taps on repeat, and nothing in Bluetooth settings?** This macOS tool checks for the specific startup problem that caused those symptoms on one pair of Beats Solo Pro (A1881).

On that pair, clearing a stuck firmware update state brought Bluetooth back in about three seconds. The repeating taps stopped. After unplugging, folding and reopening the headphones, the owner paired them with a phone and played audio. The firmware stayed at 4A394.

> [!IMPORTANT]
> **The one confirmed recovery was for `01 AE` using our original native macOS code.** The public [Mac utility](solo-pro) uses the same cleanup request with extra checks. We tested this release offline with simulated devices. All other eligible combinations, including every case with active slot `00`, require extra experimental consent.
>
> **[Python convenience script](solo_pro.py) — repair unverified on headphones.** We included it for people on Windows, Linux or macOS who want a no-compiler option. Our own Python testing has used simulations. [Python instructions](docs/python.md)

> [!WARNING]
> Both versions are experimental. A write could interrupt an update or leave the headphones unusable. There is no undo function. **Do not try either repair on working headphones.**

If a check stops or the hinge reading looks wrong, [run the read-only timing test and save a log](#usb-diagnostics-and-github-issues). If both chips consistently report closed while the cups are fully unfolded, see [When open cups report closed](#when-open-cups-report-closed).

## Native macOS utility

### Start with a read-only check

You need a Mac, Apple Command Line Tools and a Lightning cable that carries **data**. Charge the headphones first. Keep both cups unfolded and still. Connect only one Solo Pro. Close other headphone utilities and wait for any actual firmware update to finish.

1. On GitHub choose **Code → Download ZIP** and extract it, or clone the repository.
2. Open Terminal. Type `cd` followed by a space, drag the extracted folder into Terminal, then press Return.
3. If you don't have a compiler, run `xcode-select --install` and let the installer finish. [Apple's installation guide](https://developer.apple.com/documentation/xcode/installing-the-command-line-tools/)
4. Run the check and leave the headphones connected for up to about 80 seconds.

```sh
sh ./solo-pro --check
```

The launcher compiles the source locally. It needs no administrator privileges, Bluetooth permissions, third-party packages, Beats Updater or downloaded firmware. Running it without arguments also selects the read-only check.

### How to read the result

| What you see | What to do |
| --- | --- |
| `Matched the 01 AE case twice during startup.` | This matches the one confirmed case. Consider repair only if the headphones also fail to pair and make repeating taps. |
| `Potential match` | The same active slot and unexpected pending value appeared twice, for example `00 92`. We have no confirmed recovery for that combination. Review the extra risks below. |
| `No firmware selection pending.` | Leave the update state alone. A different issue may still prevent pairing. |
| `Controller reports closed (00)` | Keep both cups unfolded. Let the read-only check finish collecting audio data, then use `--diagnose` for a longer log. The standard repair stays blocked. |
| `Controller hinge timed out` | The hinge state is unknown. The check retries this read and can still collect audio data. Use `--diagnose` to look for delayed replies. |
| Changing selections, an unsupported build or a different update status | Stop. The readings do not meet the checks for this procedure. |
| Inconclusive or no supported USB interface | Check the model, use a data cable, connect directly to the Mac and unfold both cups. You can repeat the read-only check. |

A white LED alone is insufficient. Try ordinary pairing and the normal button reset first. **Skip the repair if your headphones are working.**

### Repair a matching pair on macOS

The change clears saved pending update and retry state on the audio chip. The program sends no firmware image, factory reset, controller restart or boot-mode change. The effect on other saved settings is uncertain.

```sh
sh ./solo-pro --repair
```

Let the checks finish. For a **potential match**, the unexpected value could have a meaning we missed. We also haven't verified whether slot `00` stays active across a restart. Only proceed if you accept these risks. Follow the prompts for your readings, pressing Return after each answer. Press Return alone at either prompt to cancel.

| Active slot and pending value | Terminal confirmation for one attempt |
| --- | --- |
| `01 AE` | `CLEAR AE` |
| `01 B7` (example) | `EXPERIMENTAL` then `CLEAR B7` |
| `00 92` (example) | `EXPERIMENTAL` then `CLEAR 00 92` |
| `00 AE` | `EXPERIMENTAL` then `CLEAR 00 AE` |

1. Leave the headphones connected and still. The tool checks the same device again and stops if either byte has changed. Allow up to about three minutes in total, excluding the prompts.
2. Wait for the result. **An acknowledgment alone does not establish recovery.** USB verification also requires three fast replies with the original active slot and pending value `FF`. For `00 92` all three must show `00 FF`. A slot change makes the outcome uncertain.
3. When the program finishes, unplug the cable, fold the cups for 10 seconds and reopen them near your phone. If needed, hold the left mode button for five seconds. Check pairing, playback in both ears and reconnection after folding.

If the result is uncertain, **do not repeat the repair**. Check whether the headphones now work and use only read-only checks for further USB diagnosis. Even a lost acknowledgment can follow a successful change. If the headphones have a garbled Bluetooth name, you can rename them in Settings once connected.

## Optional Python script · repair unverified on hardware

[One Python file](solo_pro.py) includes a terminal mode and an optional Tkinter window. With [uv](https://docs.astral.sh/uv/guides/scripts/) installed, run this from the repository folder for a read-only check.

```sh
uv run --no-build --python 3.12 --script solo_pro.py --check
```

Use `--gui` instead of `--check` for the window. This uses the prebuilt `hidapi` package. [Setup with standard Python, including Windows commands and limitations](docs/python.md).

## When open cups report closed

**Experimental, off by default, no confirmed recovery with this hinge reading.** One [Windows report](https://github.com/ivel0x/beats-solo-pro-recovery/issues/1#issuecomment-8240240586) showed both chips returning `00`, a stable `01 0C` selection and matching update status. A real hinge fault could still prevent pairing after cleanup. The tool cannot tell if the cups are physically open.

Consider this option only if both cups are **fully unfolded**, the headphones flash white, tap repeatedly and cannot pair, and both chips consistently report closed in the diagnostic log. Stop if any update is running. **The write could leave the headphones unusable.**

- **Python window** — Tick **Both cups are open but report closed (experimental)** and click **Check headphones**. This is read-only. If it finds a potential match, read the [Windows instructions](docs/python.md#when-open-cups-report-closed) before choosing **Review repair…**.
- **Terminal** — Add `--closed-hinge` to the read-only command, for example `sh ./solo-pro --check --closed-hinge` on macOS. If it reports a potential match and you accept the risks, replace `--check` with `--repair` and keep `--closed-hinge`. Add `--log` to save the report.

Leave the tool running if it says **Skipping this round**. A missed read discards that round. The next round starts with fresh hinge requests. Both chips must explicitly report `00` for a round to count. An open reply stops this mode. Each check can take up to 75 seconds.

The tool still reads both selection bytes, applies the usual limits and rechecks them after confirmation. All cases in this mode require experimental consent, even `01 AE`. The terminal asks for `EXPERIMENTAL` first. Both interfaces then ask for the phrase matching your readings, for example `CUPS OPEN CLEAR 01 0C`.

After one attempt, keep the cable connected until the result appears. If the hinges still report closed, three `01 FF` replies on slot `01` indicate that the pending value reads as cleared. The tool still reports an uncertain outcome. **Do not repeat the repair.** Save the log, unplug, fold for 10 seconds, reopen and test Bluetooth and audio.

## USB diagnostics and GitHub issues

Keep both cups unfolded and still. Close other USB tools. Allow about 90 seconds. Choose the command for the version you already installed, or use **Diagnose USB** in the Python window.

| Setup | Read-only timing test |
| --- | --- |
| Native macOS | `sh ./solo-pro --diagnose` |
| Windows PowerShell with the documented Python environment | `.\.venv\Scripts\python.exe solo_pro.py --diagnose` |
| Linux or macOS with the documented Python environment | `.venv/bin/python solo_pro.py --diagnose` |
| Python via uv on any platform | `uv run --no-build --python 3.12 --script solo_pro.py --diagnose` |

**USB report v2** records the controller and audio chip's hinge readings separately, including timeouts. Even when the controller reports closed, the test asks the audio chip for its version and current/pending selections. After confirming build 4A394, it also reads the update status in a separate round. A silent chip may leave some fields unavailable.

The test waits up to five seconds per read and flags controller replies beyond the normal 1.85-second limit. If the controller never reports open, the test still saves the readings and reports that standard repair is blocked. A closed reading from both chips can be normal when the cups are folded. **Diagnostic results cannot authorize a repair.** [How to interpret the readings](docs/technical-notes.md#reading-a-usb-log)

**To share a log**

1. In a terminal, `--diagnose` saves a new `solo-pro-*.txt` in the folder you ran it from. To capture a normal check, run `--check --log`. Logging is also available during an independently chosen repair. **Never repeat a repair to get a log.**
2. In the window, use **Save log…** after a run and choose a folder. Save before starting another run or closing the window.
3. Review the text file, then drag it into a [GitHub issue](https://github.com/ivel0x/beats-solo-pro-recovery/issues). Include the model, symptoms and OS. Tell us whether the cups were physically unfolded or folded for each file, especially if the reported position differs. If you already tried a repair, mention what happened to Bluetooth and audio after folding.

The tool never uploads anything. Logs include the tool mode, platform, relative timings, selected USB readings and result. They omit raw packets, serial numbers, Bluetooth addresses, device names, local file paths and anything typed at a confirmation prompt.

## What went wrong?

The audio chip reported current firmware selection `0x01` and pending selection `0xAE`. The startup code examined accepts `0x00` or `0x01` as targets, and treats `0xFF` as nothing pending. An invalid choice can lead to another restart. That would explain the brief bursts of USB replies and the failure to enter pairing mode.

The cleanup cleared the pending selection and also requested a reset of the retry count. We could read back the selection only. The original cause of the bad value is unknown. Other hardware and software faults can produce similar symptoms.

[Read the case report](docs/case-report.md) · [Review the protocol and safeguards](docs/technical-notes.md)

## Scope and testing

Both versions require the Solo Pro USB interface, controller **1.9.12**, audio **4A394**, the startup pattern and the recorded update status. The active slot (`00` or `01`) and pending byte (`02`–`FE`) must match across two reads before approval and a third read before cleanup. Neither tool clears a pending value of `00`, `01` or `FF`. There is no force option.

Run the native offline tests with a C11 compiler. The Python tests are separate and need only Python 3.10 or newer. Neither suite opens USB.

```sh
sh tests/run.sh
```

```sh
python3 -B -m unittest discover -s tests -p test_python.py
```

Independent community project. Apple and Beats have not endorsed it. The original code and documentation are available under the [MIT license](LICENSE).
