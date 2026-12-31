# Optional Python script

> [!IMPORTANT]
> **Python repair unverified on real headphones.** The successful recovery used our original native macOS code. This [Python script](../solo_pro.py) is a convenience port for people who prefer to skip compilation. Our tests use simulated replies. A [Windows user reported an early stop at the hinge check](https://github.com/ivel0x/beats-solo-pro-recovery/issues/1).

If you have a Mac, start with the [native macOS instructions](../README.md#native-macos-utility). If your headphones already work, leave them alone.

## What you need

- One Beats Solo Pro A1881 and a Lightning data cable. Charge the headphones, open both cups and close other USB utilities.
- The file `solo_pro.py`. It can run on its own outside the repository. Run the commands from its folder.
- Either [uv](https://docs.astral.sh/uv/guides/scripts/) or Python 3.10 or newer with pip. Python 3.12 is a good starting point.
- A prebuilt [hidapi 0.16.0](https://pypi.org/project/hidapi/0.16.0/) package for USB. The package contains native code. The installation commands below disallow building it from source. If no compatible wheel exists, installation stops.

The first setup may download Python and dependencies. The script itself works offline. No compiler, Apple updater or firmware file is needed.

## Option 1 · With uv

These commands work from the same folder as the script. Choose the read-only terminal check or the window. Both use the dependency listed in the file.

```sh
uv run --no-build --python 3.12 --script solo_pro.py --check
```

```sh
uv run --no-build --python 3.12 --script solo_pro.py --gui
```

## Option 2 · With Python and pip

Create a fresh local environment once. The [binary-only pip option](https://pip.pypa.io/en/stable/cli/pip_install/#cmdoption-only-binary) keeps setup compiler-free.

### Windows PowerShell

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --only-binary=:all: hidapi==0.16.0
.\.venv\Scripts\python.exe solo_pro.py --check
```

### Linux or macOS

```sh
python3 -m venv .venv
.venv/bin/python -m pip install --only-binary=:all: hidapi==0.16.0
.venv/bin/python solo_pro.py --check
```

Use `--gui` in the last line to open a window. The window requires Tkinter, which some Python distributions omit. The terminal version works without Tkinter.

Install the same `hidapi` package on all three platforms. The script imports `hid` on Windows and macOS and `hidraw` on Linux. The Linux backend needs to report the USB usage page before the tool opens the device.

- On Linux you may need permission to access the headset's `hidraw` interface. The tool makes no permission changes. Avoid broad permissions on all USB devices. See [HIDAPI's example rules](https://github.com/libusb/hidapi/blob/master/udev/69-hid.rules). The example device IDs belong to other products.
- On macOS the Python backend requests exclusive access. If the device will not open, close other USB utilities and try the [native read-only check](../README.md#start-with-a-read-only-check).

## Investigating a failed check

If you see “Both cups must stay open” or “Skipped all audio requests”, download the current `solo_pro.py`. Look for **USB report v2** in the saved file. Keep both cups physically open throughout the test. The tool records each chip's hinge reading and still tries the audio version query if the controller reports closed or times out. It reads update status after seeing audio build 4A394.

In the window, use **Diagnose USB**, wait for it to finish, then choose **Save log…** and select a folder. This exports the last run only. The log is useful even if the result says repair remains blocked. The timing test cannot enable **Review repair…**. Run **Check headphones** for a separate assessment.

In the terminal, replace `--check` with `--diagnose` in your original command. For example, with the Windows PowerShell setup above, run

```powershell
.\.venv\Scripts\python.exe solo_pro.py --diagnose
```

The test takes up to about 90 seconds and automatically saves a text log. To record a regular check, use `--check --log`. You can also add `--log` when running a repair for the first time. **Never repeat a repair to produce a log.** [Review and share the log](../README.md#usb-diagnostics-and-github-issues)

## When open cups report closed

Use this **experimental** option only for non-pairing Solo Pro headphones with white flashes and repeating taps, fully unfolded cups, and consistent `00` replies from **both** chips in the diagnostic log. No one has verified this repair on headphones with those hinge readings. A hinge fault could still prevent pairing. A write could interrupt an update or leave the headphones unusable. Stop if an update is running.

1. If you already have the window working, close it, replace just [solo_pro.py](../solo_pro.py) and reopen the window as before. Keep the cups fully unfolded and still.
2. Tick **Both cups are open but report closed (experimental)**. Click **Check headphones**. This step is read-only. If you see **Skipping this round**, keep the cups open and let the check finish. It can take up to 75 seconds. Changing the checkbox requires a fresh check.
3. For a **potential match**, verify that the two values match your earlier log. If you choose to proceed, select **Review repair…**. Read the warning and type the exact phrase shown. For example, a headset reporting `01 0C` asks for `CUPS OPEN CLEAR 01 0C`. The tool reads these bytes automatically. There is no setting to enter a different value.
4. Keep the cable connected until the program finishes. Click **Save log…** before closing the window or starting another check. Unplug, fold for 10 seconds, reopen and test pairing and playback.

If you prefer PowerShell, run `.\.venv\Scripts\python.exe solo_pro.py --check --closed-hinge` in the existing environment. For an approved attempt replace `--check` with `--repair --log`. The terminal asks for `EXPERIMENTAL` before the phrase shown.

**Do not repeat the repair.** Even after three readings of the original slot with pending `FF`, the tool will report an uncertain outcome if the hinges still read closed or the replies are slow. You can share the saved log and what happened with Bluetooth.

## Results and risks

The read-only check may take about 80 seconds. It requires the expected USB interface, report sizes, firmware, startup pattern and update status. Two timed readings must agree on both the active slot (`00` or `01`) and the pending byte (`02`–`FE`). A changing value, a pending target of `00` or `01`, no pending selection (`FF`) or an inconclusive result means **stop**.

In the terminal, exit code `2` means the read-only check matched `01 AE` with the controller reporting open, the only confirmed case. Code `6` means a **potential match**, including all eligible cases with the closed hinge option. Invalid arguments return `64`. See [all terminal exit codes](technical-notes.md#command-results).

**The repair is experimental and could leave the headphones unusable.** It changes saved update and retry state. There is no undo. Only consider it after reading the [case report](case-report.md) and [safeguards](technical-notes.md), if the headphones have the same symptoms and no real update is running.

In the window, select **Check headphones**. An exact or potential match enables **Review repair…**. In a terminal, replace `--check` with `--repair` in the command you used. The program checks again before asking for approval.

- For `01 AE` with the controller reporting open, type `CLEAR AE` to approve one attempt.
- With the closed hinge option, follow the [separate confirmation steps](#when-open-cups-report-closed) above.
- For a potential match with the controller reporting open, accept the extra warning in the window or type `EXPERIMENTAL` in the terminal. Then type the exact confirmation shown. For `01 B7` the phrase is `CLEAR B7`. For slot `00` include both bytes, such as `CLEAR 00 92` for `00 92`. We have no confirmed recovery for slot `00` and cannot say if it will stay active across a restart.
- Cancel or leave a prompt empty to decline. The tool stops if the selections change when it rechecks them.

After approval it rechecks the device and waits for a fresh startup signal. It uses the original open device handle and verifies the USB path. A slow device lookup can use up the [46–81 ms timing window](technical-notes.md#timing-and-outcome). If the timing check fails, the script stops before sending the cleanup.

The port can send one cleanup per attempt. Leave the cable in place until the result appears. Verification requires three fast readings of the original slot with pending `FF` (`00 FF` or `01 FF`). A slot change makes the outcome uncertain. If the result is uncertain, **do not repeat the repair**. Try normal pairing and audio after unplugging and folding. Only use read-only checks for further diagnosis.

## What we tested

The [offline tests](../tests/test_python.py) compare the report bytes with the original Mac procedure. They cover all 256 pending values on both slots with each hinge option, changes between readings, confirmation, terminal exit codes, backend selection, duplicate device listings, stray replies, expired update status, timing and failed verification. They need no HID library or connected device. The window tests use simulated headphones and skip automatically if Tk or a display is unavailable.

We exercised the window and log export on macOS with simulated USB replies. We also ran the terminal tests in a Linux x86-64 container. We simulated the coarse Windows clock. **We have not verified the Python repair on Windows or on physical headphones.**
