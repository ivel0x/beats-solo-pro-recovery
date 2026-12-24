# Beats Solo Pro USB recovery

**Flashing white, two faint taps on repeat, and nothing in Bluetooth settings?** This macOS tool checks for the specific startup problem that caused those symptoms on one pair of Beats Solo Pro (A1881).

On that pair, clearing a stuck firmware update state brought Bluetooth back in about three seconds. The repeating taps stopped. After unplugging, folding and reopening the headphones, the owner paired them with a phone and played audio. The firmware stayed at 4A394.

> [!IMPORTANT]
> **The one successful repair used our original native macOS code.** The public [Mac utility](solo-pro) uses the same cleanup request with extra checks. We tested this release offline with simulated devices.
>
> **[Python convenience script](solo_pro.py) — untested on headphones.** We included it for people on Windows, Linux or macOS who want a no-compiler option. All Python checks so far have used simulations. [Python instructions](docs/python.md)

> [!WARNING]
> Both versions are experimental. A write could interrupt an update or leave the headphones unusable. There is no undo function. **Do not try either repair on working headphones.**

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
| `Matched the 01 AE case twice during startup.` | Read the repair section below if the headphones also fail to pair and make repeating taps. |
| `No firmware selection pending.` | Leave the update state alone. A different issue may still prevent pairing. |
| Different selection, firmware or update status | Stop. This tool has evidence for only one combination. |
| Inconclusive or no supported USB interface | Check the model, use a data cable, connect directly to the Mac and unfold both cups. You can repeat the read-only check. |

A white LED alone is insufficient. Try ordinary pairing and the normal button reset first. **Skip the repair if your headphones are working.**

### Repair a matching pair on macOS

The change clears saved pending update and retry state on the audio chip. The program sends no firmware image, factory reset, controller restart or boot-mode change. The effect on other saved settings is uncertain.

```sh
sh ./solo-pro --repair
```

1. Let the checks finish. Only a matching pair gets a prompt. Type `CLEAR AE` and press Return to approve one attempt, or press Return alone to cancel.
2. Leave the headphones connected and still. The tool checks the same device again and waits for the next startup window. Allow up to about three minutes in total, excluding the prompt.
3. Wait for the result. **An acknowledgment alone does not establish recovery.** The program also looks for three fast replies with the pending value cleared to `0xFF`.
4. When the program finishes, unplug the cable, fold the cups for 10 seconds and reopen them near your phone. If needed, hold the left mode button for five seconds. Check pairing, playback in both ears and reconnection after folding.

If the result is uncertain, **do not repeat the repair**. Check whether the headphones now work and use only `--check` for further USB diagnosis. Even a lost acknowledgment can follow a successful change. If the headphones have a garbled Bluetooth name, you can rename them in Settings once connected.

## Optional Python script · untested on hardware

[One Python file](solo_pro.py) includes a terminal mode and an optional Tkinter window. With [uv](https://docs.astral.sh/uv/guides/scripts/) installed, run this from the repository folder for a read-only check.

```sh
uv run --no-build --python 3.12 --script solo_pro.py --check
```

Use `--gui` instead of `--check` for the window. This uses the prebuilt `hidapi` package. [Setup with standard Python, including Windows commands and limitations](docs/python.md).

## What went wrong?

The audio chip reported current firmware selection `0x01` and pending selection `0xAE`. The startup code examined accepts `0x00` or `0x01` as targets, and treats `0xFF` as nothing pending. An invalid choice can lead to another restart. That would explain the brief bursts of USB replies and the failure to enter pairing mode.

The cleanup cleared the pending selection and also requested a reset of the retry count. We could read back the selection only. The original cause of the bad value is unknown. Other hardware and software faults can produce similar symptoms.

[Read the case report](docs/case-report.md) · [Review the protocol and safeguards](docs/technical-notes.md)

## Scope and testing

The repair requires the Solo Pro USB interface, controller **1.9.12**, audio **4A394**, repeated **01 AE** readings during startup and the recorded update status. Other Beats models, builds and pending values are unsupported. There is no force option.

Run the native offline tests with a C11 compiler. The Python tests are separate and need only Python 3.10 or newer. Neither suite opens USB.

```sh
sh tests/run.sh
```

```sh
python3 -B -m unittest discover -s tests -p test_python.py
```

If you report a result, include the model, firmware numbers, current and pending values, symptoms and whether pairing survived a fold cycle. Omit serial numbers, Bluetooth addresses, personal device names and full system reports.

Independent community project. Apple and Beats have not endorsed it. The original code and documentation are available under the [MIT license](LICENSE).
