# Optional Python script

> [!IMPORTANT]
> **Untested on real headphones.** The successful recovery used our original native macOS code. This [Python script](../solo_pro.py) is a convenience port for people who prefer to skip compilation. It has only been exercised offline with simulated replies. USB detection, timing and repair on Windows, Linux and macOS are unverified.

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

## Results and risks

The read-only check may take about 80 seconds. A valid run needs the expected USB interface, report sizes and firmware, plus two timed readings of current `01` and pending `AE` and the matching update status. Seeing no pending selection, a different value or an inconclusive result means **stop**. A failure to detect the headset can also mean that your platform reports different USB properties.

In the terminal, exit code `2` means a read-only check matched the fault. Invalid arguments return `64`. See [all terminal exit codes](technical-notes.md#command-results).

**The repair is experimental and could leave the headphones unusable.** It changes saved update and retry state. There is no undo. Only consider it after reading the [case report](case-report.md) and [safeguards](technical-notes.md), if the headphones have the same symptoms and no real update is running.

In the window, select **Check headphones**. Only a matching result enables **Review repair…**. In a terminal, replace `--check` with `--repair` in the command you used. The program checks again and asks for `CLEAR AE` before continuing. Cancel or leave the prompt empty to decline.

After approval it rechecks the device and waits for a fresh startup signal. It uses the original open device handle and verifies the USB path. A slow device lookup can use up the [46–81 ms timing window](technical-notes.md#timing-and-outcome). If the timing check fails, the script stops before sending the cleanup.

The port can send one cleanup per attempt. Leave the cable in place until the result appears. If the result is uncertain, **do not repeat the repair**. Try normal pairing and audio after unplugging and folding. Only use read-only checks for further diagnosis.

## What we tested

The [offline tests](../tests/test_python.py) compare the report bytes with the original Mac procedure. They cover terminal exit codes, backend selection, duplicate device listings, stray replies, expired update status, timing and failed verification. They need no HID library or connected device. The window test uses a simulated result and skips automatically if Tk or a display is unavailable.

We ran offline tests on macOS and in a Linux x86-64 container. We simulated the coarse Windows clock and have not tested on Windows. **The Python port remains untested on physical headphones.**
