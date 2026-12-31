# Beats Solo Pro USB recovery

**White light flashing, two faint taps on repeat, and nothing in Bluetooth settings?** This tool checks one possible cause on **Beats Solo Pro A1881** headphones. An unexpected saved firmware selection may be making the audio chip restart before it can pair.

**Start with a read-only check.** The guided Python window runs from source. You need Python and a Lightning **data** cable. No firmware download, installer for this tool or disassembly is needed.

> [!WARNING]
> **Experimental.** The optional repair changes a saved update setting and requests a reset of the retry count. It could interrupt an update or leave the headphones unusable. There is no undo. **Never attempt a repair on working headphones, during a firmware update or after a previous attempt on the same pair.** Try normal pairing and the button reset first.

## Get the window

[Open solo_pro.py](solo_pro.py) and choose **Download raw file** on GitHub. Keep the filename `solo_pro.py`. If you already use the Python tool, close it, replace that one file and run your usual `--gui` command.

**Windows** · Install [Python 3.12](https://www.python.org/downloads/windows/) with Tk and the Python launcher. In File Explorer, open the folder containing `solo_pro.py`, type `powershell` in the address bar and press Enter. Run these lines in order. Next time you only need the last one.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --only-binary=:all: hidapi==0.16.0
.\.venv\Scripts\python.exe solo_pro.py --gui
```

[macOS and Linux setup](docs/python.md#macos-and-linux) · [Setup help and terminal options](docs/python.md) · [Native macOS tool](docs/python.md#native-macos-tool)

## Use the window

The screenshots show simulated headphones. Your results may differ.

### 1. Check the headphones

Charge them first. Fully unfold both cups, connect a single pair directly to the computer and close other headphone utilities. Select **Check headphones** and keep the cable still. Allow about 75 seconds for each check.

If both chips repeatedly say the cups are folded, the window asks about their physical position. Choose **Yes, check again** only if they are already fully open. If you needed to unfold them, choose **Regular check**. Both choices are read-only.

<img src="docs/images/start.png" alt="Start screen with Check headphones and USB diagnostics" width="520">

### 2. Review a possible match

If you see **No update is pending** or **This repair doesn’t apply**, stop here. For an inconclusive result, check the cable and try **USB diagnostics**. Diagnostics cannot enable a repair.

**Review repair…** runs fresh checks before showing a decision. The tool reads the values itself. You can always cancel. Only if the symptoms match and you accept the risk, tick the box and select **Attempt repair once**. Leave the cups unfolded and cable connected until the result appears.

<img src="docs/images/consent.png" alt="Experimental repair warning for unfolded cups that still report closed. Cancel has focus and Attempt repair once is disabled until consent." width="470">

### 3. Test Bluetooth separately

**Setting cleared** means the USB checks passed. **Outcome uncertain** means the change may have happened, even if the reply was lost. **Do not repeat the repair in either case, or if the app closed during the attempt.**

Unplug, fold both cups for 10 seconds and reopen. Try pairing, play audio through both ears, then fold and reopen once more to check reconnection. Choose **Test Bluetooth** to save your answers locally. Leave anything you haven't checked as **Not tested**.

<img src="docs/images/playback.png" alt="Optional Bluetooth checklist with separate answers for pairing, both ears, reconnecting and the repeating taps" width="415">

## Find or share a report

Open **Details & reports** even after restarting the app. Select a run to preview it, **Copy report**, **Open reports folder** or **Delete**. If saving fails, copy the text before closing. Nothing uploads automatically. Reports omit device names, addresses, serial numbers, local paths and raw packets.

A report is optional when [opening a GitHub issue](https://github.com/ivel0x/beats-solo-pro-recovery/issues/new?template=usb-report.md). Review it first. The four Bluetooth and sound results help even if a report was lost. **Never repeat a repair for a log.**

## What has worked so far?

| Case | Evidence |
| --- | --- |
| [Original Mac recovery](docs/case-report.md) · `01 AE` | The original one-use Mac program cleared the setting. Bluetooth came back within seconds. Pairing and playback worked after folding and reopening, and the taps stopped. |
| [Windows report](https://github.com/ivel0x/beats-solo-pro-recovery/issues/1#issuecomment-8241290718) · `01 0C` | With an earlier tool, the owner reported that flashing stopped and the headphones stayed on. Both chips had reported folded cups. The [final log was lost](https://github.com/ivel0x/beats-solo-pro-recovery/issues/1#issuecomment-8242998106). Pairing and playback remain unconfirmed. |

This source beta has been tested with simulated devices. Neither current implementation performed the original repair. We have no success rate. The checks require controller **1.9.12**, audio **4A394** and consistent startup and update readings. The window offers repair only for active slot `01`. Slot `00` is diagnosis-only in the window because its behavior after restarting is unknown.

[Technical notes](docs/technical-notes.md) · [Offline tests and beta checklist](docs/testing.md) · [MIT license](LICENSE)

Independent community project. Apple and Beats have not endorsed it.
