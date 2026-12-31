# Testing the source beta

## Offline regression tests

Use the repository root. Neither suite opens a USB device. The Python tests redirect all automatic reports to temporary folders. The native tests use a temporary build and also exercise report storage on macOS.

```sh
python3 -B -m unittest discover -s tests -p test_python.py
sh tests/run.sh
```

On Windows use `py -3.12 -B -m unittest discover -s tests -p test_python.py`. No HID library is needed for the simulations. Window tests skip if Tk or a display is unavailable. For headless Linux with Tk and Xvfb, prefix the Python command with `xvfb-run -a`.

The [shared cases](../tests/cases.tsv) specify the expected check result, terminal repair result and number of settings requests for both implementations. The Windows case models both chips remaining closed. The intermittent case models replies resuming. Both post-write sequences are hypothetical. The [Mac measurements](case-report.md) came from an earlier program.

The suites also exercise changes during approval, missed deadlines, a stale update status, a missing acknowledgment and disconnects. The Python storage tests interrupt an attempt and simulate failed saves. Passing simulations cannot establish USB timing, physical device compatibility or a success rate.

## Try the window without headphones

From the source tree, run `python3 -B tests/preview.py windows` or `py -3.12 -B tests/preview.py windows`. This separate test harness substitutes simulated USB responses and a temporary reports folder. It requires Tk. There is no need to connect anything. Close the window and choose **Yes** to reopen with the same simulated history. Choose **No** to discard it.

Try `original`, `windows`, `healthy`, `slot-zero` and `lost-ack`. Check that a user can tell when to stop, cancel a proposed change, recognize an uncertain result and find their report after reopening. A simulated result is never evidence of a real repair.

## Before wider promotion

- [ ] Try the documented source setup on a clean Windows 11 standard account. Check Tk, the USB library, keyboard navigation, larger text, report retrieval and an unwritable report directory.
- [ ] Have five first-time users follow the simulated cases without coaching. Record confusing steps, especially any suggestion to repeat a repair.
- [ ] Run a physical **read-only** check on a supported pair. Do not test a repair on working headphones.
- [ ] Obtain a voluntary report from a matching faulty pair with this version, including USB readback, pairing, audio in both ears, reconnection after folding and whether the taps stopped.
- [ ] If a credible new failure follows a change, pause promotion and investigate using read-only reports. Never ask someone to repeat a repair for evidence.
