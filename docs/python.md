# Setup and terminal options

The [guided window](../README.md) and Python terminal commands are in one file, [solo_pro.py](../solo_pro.py). Run commands from its folder. Use Python 3.10 or newer with Tk for the window. The CLI works without Tk. Python 3.12 is the reference version for these instructions.

Install [hidapi 0.16.0](https://pypi.org/project/hidapi/0.16.0/) in the same environment that runs the script. The commands below request prebuilt packages, so you don't need a compiler. Setup may download dependencies. The tool itself works offline.

## Windows

Follow the [PowerShell setup](../README.md#get-the-window). If `py -3.12` is unavailable, check that the launcher and Python 3.12 are installed. If you have another supported Python with Tk, use its interpreter to create the virtual environment. There is no need to activate it. In the same folder, the window starts with

```powershell
.\.venv\Scripts\python.exe solo_pro.py --gui
```

## macOS and Linux

Open Terminal in the folder containing the downloaded file and run

```sh
python3 -m venv .venv
.venv/bin/python -m pip install --only-binary=:all: hidapi==0.16.0
.venv/bin/python solo_pro.py --gui
```

Next time, run only the last line. If Tk is missing, install the Tk package for your Python distribution or use the read-only terminal check.

- **macOS** · Python requests exclusive access to the headset. Close other utilities. The [native tool](#native-macos-tool) is another way to run a read-only check.
- **Linux** · The script uses the `hidraw` backend supplied by `hidapi`. You may need permission for the headset’s specific `hidraw` interface. Avoid granting general USB access. [HIDAPI’s example rules](https://github.com/libusb/hidapi/blob/master/udev/69-hid.rules) use IDs for other devices.
- **All platforms** · A charging light or connection sound alone doesn't prove that the USB interface opened. Try a direct connection, a known data cable and only one pair of Solo Pro headphones. If a prebuilt package is unavailable, try a supported Python version and architecture.

Open one copy at a time. The window reserves access to reports and USB while it is open. Wait until a running check or repair finishes, then close the window before switching to the terminal or starting another copy.

If you use [uv](https://docs.astral.sh/uv/guides/scripts/), one command can use the dependency declared in the script on any of these platforms.

```sh
uv run --no-build --python 3.12 --script solo_pro.py --gui
```

## Native macOS tool

Download the whole repository with **Code → Download ZIP** and extract it. In Terminal type `cd` and a space, drag in the extracted folder, then press Return. If you need [Apple Command Line Tools](https://developer.apple.com/documentation/xcode/installing-the-command-line-tools/), run `xcode-select --install` and let the installer finish.

```sh
sh ./solo-pro --check
```

This launcher builds the included Mac sources in a temporary folder on each run. It needs no Python, third-party USB packages, Beats Updater or downloaded firmware. The original successful Mac repair used a one-use program. This implementation adds checks around the same fixed request.

## Terminal commands

For Python, replace `--gui` in your launch command with the options below. On the Mac launcher, replace `--check`. With no options both tools make a read-only check.

| Option | Purpose |
| --- | --- |
| `--check` | Look for the startup pattern, firmware and update state. A match still requires new readings before repair. |
| `--diagnose` | Collect read-only timing and hinge data for up to about 90 seconds. This cannot authorize a repair. It also exports a copy to the current folder. |
| `--log` | Add a second copy of the terminal report in the current folder. |
| `--closed-hinge` | Only with `--check` or `--repair`. Requires **both** chips to report closed while the cups are physically fully unfolded. A hinge fault could remain. |
| `--repair` | Recheck one pair and ask for permission in an interactive terminal. No change is sent without approval. |

### Decide whether to stop

Read the [warnings](../README.md) and [technical limits](technical-notes.md) first. A check result of `2` means the readings match the original `01 AE` case with the controller reporting open. Result `6` is a potential match. A different pending value could have a meaning we missed. Neither result proves the repair is appropriate. **Stop if the headphones work, an update is running, or a repair may have been attempted on this pair.**

The guided window limits repair to slot `01`. The advanced terminal tools still recognize slots `00` and `01`. We have no confirmed recovery with active slot `00` and cannot say which slot will be active after restarting. The [exit code table](technical-notes.md#command-results) covers other results.

For a matching pair with the symptoms and no previous attempt, `--repair` repeats the checks. With both chips reporting closed, the separate `--closed-hinge` check must match that physical situation. Press Return alone to cancel. To approve a single attempt, type `repair` in any capitalization and press Return. The tool checks the selected values and timing again. It cannot force a change. No hex input is needed.

Keep the cable connected until the result appears. A missing reply, interrupted attempt or changed slot leaves the outcome uncertain. **Do not repeat a repair.** Follow the [Bluetooth checks](../README.md#3-test-bluetooth-separately).

## Where reports are saved

Both tools save local text reports automatically. The window can display the native Mac reports too. Use **Details & reports** to preview, copy or delete a report. On a shared computer, keep the report private until you have reviewed it.

| Platform | Folder |
| --- | --- |
| Windows | `%LOCALAPPDATA%\Solo Pro Recovery\Reports` |
| macOS | `~/Library/Application Support/Solo Pro Recovery/Reports` |
| Linux | `$XDG_STATE_HOME/Solo Pro Recovery/Reports` or `~/.local/state/Solo Pro Recovery/Reports` |

If the computer can't save a local repair record, repair is blocked. Read-only checks still work. Copy an unsaved report before closing. The tools store no device identifiers, so an earlier attempt on this computer can trigger a warning for a different pair. Only choose **Different pair…** if you actually connected another pair with no previous attempt. Deleting a report removes its reminder and cannot undo anything on the headphones.
