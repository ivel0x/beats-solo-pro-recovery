#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["hidapi==0.16.0"]
# ///
"""Optional Python port for Beats Solo Pro A1881. UNTESTED ON HEADPHONES.

The original successful repair used native macOS code. This independent
convenience script has only been tested offline. Read README.md first.
Run with --check (default), --gui or --repair. Requires Python 3.10+
and the prebuilt hidapi package. No native build tools required.
"""
from __future__ import annotations

import argparse
import os
import struct
import sys
import tempfile
import time
from contextlib import contextmanager

NOTICE = ("Python convenience port — UNTESTED ON HEADPHONES.\n"
          "The one confirmed repair used the original native macOS program.")
RISK = ("Only proceed if pairing fails and the headphones tap repeatedly. "
        "Close other USB tools. Stop if any update is running. "
        "One USB request changes saved update and retry state. It could "
        "leave the headphones unusable. There is no undo. "
        "Keep the cable connected until the result appears.")
UNCERTAIN = ("Repair outcome uncertain. Do not repeat the repair. "
             "Check pairing and audio. Use only read-only checks from here.")
SLOT_ZERO_WARNING = "We have not verified whether slot 00 stays active across a restart."
VERIFIED = ("USB checks passed. Unplug, fold for 10 seconds, reopen, "
            "then test Bluetooth pairing and audio.")
VID, PID = 0x290B, 0x0800
MCU_BUILD = bytes.fromhex("01 00 09 00 00 00 00 00 00 00 0C 00")
AUDIO_BUILD = bytes.fromhex("28 00 C0 96 33 B3 95 37 04 00 B5 00")
OBSERVED_SELECTION = (1, 0xAE)
MATCH, POSSIBLE = 2, 6
STATUS_FIELDS = {0: 0xDE, 1: 0, 2: 0, 17: 0, 18: 0, 19: 0, 20: 0, 21: 0xFF, 22: 0, 23: 0, 24: 0}
# All reads are fixed. The only state-changing report is pinned separately.
READS = {
    "controller": (0x0128, b"", 26),
    "open": (0x0432, b"", 1),
    "hinge": (0x1432, b"", 1),
    "version": (0x1128, b"", 26),
    "status": (0x1122, b"\xde\x00", 25),
}
CLEAR_SEQ = 0x6D
CLEAR_REPORT = bytes.fromhex("02 FF B2 0D 00 6D 22 11 DE 02 5F B9 4F C6").ljust(64, b"\0")
DELAYS = (.90, 1.40, 1.65, .73, 1.26, .95)


class Stop(Exception):
    """A device, protocol, or timing prerequisite was not satisfied."""


def selection_text(selection):
    current, pending = selection
    return f"{current:02X} {pending:02X}"


def confirmation_phrase(selection):
    current, pending = selection
    # Keep the existing slot 01 prompts. Slot 00 requires both bytes.
    return f"CLEAR {selection_text(selection)}" if current == 0 else f"CLEAR {pending:02X}"


def checksum(data):
    crc = 0
    for byte in data:
        crc ^= byte << 24
        for _ in range(8):
            crc = ((crc << 1) ^ (0x04C11DB7 if crc >> 31 else 0)) & 0xFFFFFFFF
    return struct.pack("<I", crc ^ 0xFFFFFFFF)


def read_report(kind, seq):
    if kind not in READS or not 1 <= seq <= 255 or seq == CLEAR_SEQ:
        raise Stop("Invalid read request.")
    command, payload, _ = READS[kind]
    frame = struct.pack("<2sHBH", b"\xff\xb2", 11 + len(payload), seq, command) + payload
    return (b"\x02" + frame + checksum(frame)).ljust(64, b"\0")


def parse_reply(raw, kind, seq):
    if len(raw) > 64:
        raise Stop("Oversized USB report.")
    raw = bytes(raw)
    # The backend may include report ID 2 or return just the B2P frame.
    if raw and not raw.startswith((b"\x02", b"\xff\xb2")):
        return None  # Another HID report ID.
    frame = raw.removeprefix(b"\x02")
    if len(frame) < 5 or frame[:2] != b"\xff\xb2":
        raise Stop("Unexpected USB framing.")
    if frame[4] != seq:
        return None  # A delayed answer to an earlier read.
    if kind == "cleanup" and seq == CLEAR_SEQ:
        command, size = 0x1122, 1
    elif kind in READS and seq != CLEAR_SEQ:
        command, _, size = READS[kind]
    else:
        raise Stop("Unexpected USB request type.")
    length = int.from_bytes(frame[2:4], "little")
    if (length != size + 12 or length > len(frame)
            or int.from_bytes(frame[5:7], "little") != command + 1 or frame[7] != 0
            or frame[length-4:length] != checksum(frame[:length-4])):
        raise Stop("Invalid USB response or unsuccessful device status.")
    data = frame[8:length-4]
    if kind in ("cleanup", "status") and data[0] != 0xDE:
        raise Stop("Unexpected update response.")
    if kind in ("open", "hinge") and data[0] not in (0, 1):
        raise Stop("Unexpected hinge reading.")
    return data


def check_descriptor(raw):
    """Read HID short items. Report 2 must have 63 bytes in each direction."""
    # The report ID occupies the remaining byte of each 64-byte HID report.
    state = {}  # HID global items: size, report ID and count
    stack = []
    bits = {0x80: 0, 0x90: 0}
    pos = 0
    while pos < len(raw):
        tag = raw[pos]
        pos += 1
        width = (0, 1, 2, 4)[tag & 3]
        if tag == 0xFE or pos + width > len(raw):
            raise Stop("Unsupported HID descriptor.")
        value = int.from_bytes(raw[pos:pos+width], "little")
        pos += width
        key = tag & 0xFC
        if key in (0x74, 0x84, 0x94):
            state[key] = value
        elif key == 0xA4:
            stack.append(state.copy())
        elif key == 0xB4:
            if not stack:
                raise Stop("Invalid HID descriptor.")
            state = stack.pop()
        elif key in bits and state.get(0x84) == 2:
            bits[key] += state.get(0x74, 0) * state.get(0x94, 0)
    if stack or any(n != 63 * 8 for n in bits.values()):
        raise Stop("Could not confirm the two 64-byte HID reports.")


@contextmanager
def session_lock():
    """Prevent two local copies from testing or changing the same headset."""
    name = "solo-pro-recovery.lock"
    if sys.platform.startswith("linux"):
        name = f"solo-pro-recovery-{os.getuid()}.lock"
    fd = os.open(os.path.join(tempfile.gettempdir(), name),
                 os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise Stop("Cannot take the session lock. Close other copies.") from exc
        yield
    finally:
        os.close(fd)


def find_headset(hid):
    devices = hid.enumerate(VID, PID)
    # HIDAPI can list multiple usages of the same path. Count every path
    # before matching the usage page so a second device still blocks repair.
    path = devices[0].get("path") if devices else None
    if not path or any(info.get("path") != path for info in devices):
        raise Stop("Connect exactly one Solo Pro with a Lightning data cable. "
                   "On Linux also check hidraw permissions.")
    expected = dict(vendor_id=VID, product_id=PID, product_string="Solo Pro",
                    manufacturer_string="Beats Electronics", bus_type=hid.HID_API_BUS_USB)
    if (any(info.get(k) != v for info in devices for k, v in expected.items())
            or not any(info.get("usage_page") == 0xFF00 for info in devices)):
        raise Stop("The USB interface does not match the supported Solo Pro.")
    return path


def load_hid():
    try:
        if sys.platform.startswith("linux"):
            # The libusb backend can omit the usage page during enumeration.
            import hidraw as hid
        else:
            import hid
    except ImportError as exc:
        raise Stop("Install the prebuilt hidapi package as shown in README.md.") from exc
    if getattr(hid, "version_str", lambda: None)() != "0.16.0":
        raise Stop("Expected the hidapi 0.16.0 wheel. Check your Python environment.")
    return hid


@contextmanager
def usb_device():
    hid = load_hid()
    with session_lock():
        path = find_headset(hid)
        device = hid.device()
        device.open_path(path)
        try:
            descriptor = device.get_report_descriptor()
            if not descriptor:
                raise Stop("HID report sizes are unavailable. Stopping.")
            check_descriptor(bytes(descriptor))
            # Untimed reads must return immediately when the input queue is empty.
            # receive() always passes a positive timeout for the actual reply.
            if device.set_nonblocking(1) != 0:
                raise Stop("Cannot check for queued USB reports safely.")

            def check_same():
                # Never re-open, even on the same path. The original handle must work.
                if find_headset(hid) != path:
                    raise Stop("USB device changed or disconnected.")

            yield device, check_same
        finally:
            device.close()


class Session:
    """One open handle, one confirmation and at most one clean-up attempt."""

    def __init__(self, device, check_same, log, clock=time):
        self.device = device
        self.check_same = check_same
        self.log = log
        self.clock = clock
        self.seq = 0x20
        self.attempted = False
        self.selection = None  # First eligible pair, retained through verification.

    def now(self):
        # On Windows before Python 3.13, monotonic() can tick in ~16 ms steps.
        return self.clock.perf_counter()

    def wait_until(self, when):
        left = when - self.now()
        if left > 0:
            self.clock.sleep(left)

    def discard_pending(self):
        # Anything already queued predates the request, even if its sequence
        # matches. Stop on continuous traffic instead of waiting indefinitely.
        for _ in range(64):
            if not self.device.read(64, 0):
                return
        raise Stop("Too many queued USB reports. Close other USB tools.")

    def receive(self, kind, seq, deadline):
        while (left := deadline - self.now()) > 0:
            raw = self.device.read(64, max(1, int(left * 1000)))
            at = self.now()
            if at > deadline:
                break
            if raw:
                data = parse_reply(raw, kind, seq)
                if data is not None:
                    return data, at
        return None, self.now()

    def read(self, kind):
        self.seq += 1
        if self.seq == CLEAR_SEQ:
            self.seq += 1
        report = read_report(kind, self.seq)
        self.discard_pending()
        deadline = self.now() + 1.85
        if self.device.write(report) != len(report):
            raise Stop("Failed to send a complete status request.")
        return self.receive(kind, self.seq, deadline)

    def controller(self):
        self.check_same()
        data, _ = self.read("controller")
        if not data or data[:12] != MCU_BUILD:
            raise Stop("Could not verify controller 1.9.12.")
        self.log("Controller 1.9.12 verified.")

    def require_open(self):
        self.check_same()
        if self.read("open")[0] != b"\x01":
            raise Stop("Both cups must stay open. Check the USB connection.")

    def version(self):
        data, at = self.read("version")
        if data is None:
            return None, at
        if data[:12] != AUDIO_BUILD:
            raise Stop("Audio firmware differs from 4A394.")
        current, pending = data[24:26]
        self.log(f"Audio 4A394   ·   current 0x{current:02X}   ·   pending 0x{pending:02X}")
        return (current, pending), at

    def inspect(self, final=False):
        """Return None if clear, True on initial match, or a fresh cue time."""
        self.controller()
        matches = fast = 0
        required = 1 if final else 2
        expires = self.now() + 75
        status_at = None
        for i in range(26):
            if self.now() >= expires:
                break
            if i and i % 5 == 0:
                self.log("Still waiting for the audio chip...")
            self.clock.sleep(DELAYS[i % len(DELAYS)])
            self.require_open()
            self.clock.sleep(.38)
            start = self.now()
            hinge, at = self.read("hinge")
            if hinge is None:
                fast = 0
                continue
            zero = hinge == b"\x00"
            fast = fast + 1 if not zero and at - start < .090 else 0
            if not zero and fast < 2:
                continue
            if zero and status_at is not None:
                if self.now() - status_at > 20 or self.now() >= expires:
                    raise Stop("The update status expired before a new startup reply.")
                return at
            self.wait_until(at + .050)
            if zero and matches == required:
                data, status_at = self.read("status")
                if not data:
                    raise Stop("Update status is unavailable.")
                fields = []
                differs = False
                for i, expected in STATUS_FIELDS.items():
                    fields.append(f"{i}={data[i]:02X}")
                    if data[i] != expected:
                        fields.append(f"(expected {expected:02X})")
                        differs = True
                self.log("Update status (offset=value) " + " ".join(fields))
                if differs:
                    raise Stop("Update status differs. Leave the update state alone.")
                self.log("Update status matches the original observation.")
                if not final:
                    return True
                expires = min(expires, status_at + 20)
                continue
            selection, _ = self.version()
            if selection is None:
                if zero:
                    continue
                raise Stop("No audio version reply.")
            current, pending = selection
            if self.selection is not None and selection != self.selection:
                raise Stop(f"Selection changed from {selection_text(self.selection)} to "
                           f"{selection_text(selection)}. Stopping.")
            if selection in ((0, 255), (1, 255)):
                self.log("Nothing pending. This repair does not apply.")
                return None
            if current not in (0, 1) or not 0x02 <= pending <= 0xFE or not zero:
                raise Stop("Requires current 00 or 01, pending 02-FE and the startup pattern.")
            if self.selection is None:
                self.selection = selection
            matches += 1
        raise Stop("Inconclusive. Too few usable startup replies.")

    def verify(self):
        self.controller()
        for index in range(4):
            self.clock.sleep(1.4)
            self.require_open()
            start = self.now()
            hinge, at = self.read("hinge")
            if hinge != b"\x01" or at - start > .090:
                return False
            if index:
                self.wait_until(at + .050)
                start = self.now()
                selection, at = self.version()
                if selection is not None and selection[0] != self.selection[0]:
                    self.log(f"Active slot changed from {self.selection[0]:02X} to {selection[0]:02X}.")
                    return False
                if selection != (self.selection[0], 0xFF) or at - start > .090:
                    return False
        self.check_same()
        return True

    def run(self, confirm=None):
        if self.attempted:
            raise Stop("This session already made an attempt.")
        self.log("Checking for the startup fault. Keep both cups open.")
        self.clock.sleep(.38)
        if self.inspect() is None:
            return 0
        exact = self.selection == OBSERVED_SELECTION
        if exact:
            self.log("Matched the 01 AE case twice during startup.")
        else:
            self.log(f"Potential match. Read {selection_text(self.selection)} twice during startup.")
            self.log("Experimental. Only 01 AE has a confirmed recovery.")
            if self.selection[0] == 0:
                self.log(SLOT_ZERO_WARNING)
        if confirm is None:
            return MATCH if exact else POSSIBLE
        if confirm(self.selection) != confirmation_phrase(self.selection):
            self.log("Canceled.")
            return 5
        self.log("Rechecking the same headphones before any change...")
        cue = self.inspect(final=True)
        if cue is None:
            return 0
        # Never construct a write from a user value or retry it on an error.
        if (len(CLEAR_REPORT) != 64 or CLEAR_REPORT[:10] != bytes.fromhex("02 FF B2 0D 00 6D 22 11 DE 02")
                or CLEAR_REPORT[10:14] != checksum(CLEAR_REPORT[1:10]) or any(CLEAR_REPORT[14:])):
            raise Stop("Cleanup report validation failed.")
        self.check_same()
        self.wait_until(cue + .050)
        self.discard_pending()
        if self.attempted or not .046 <= self.now() - cue <= .081:
            raise Stop("Missed the timing window. No cleanup sent.")
        self.attempted = True
        ack = False
        try:
            if self.device.write(CLEAR_REPORT) == len(CLEAR_REPORT):
                data, _ = self.receive("cleanup", CLEAR_SEQ, self.now() + 3)
                ack = data == b"\xde"
        except (Stop, OSError, ValueError):
            pass  # A lost acknowledgment never authorizes a second request.
        self.log("Cleanup acknowledged." if ack else "No verified acknowledgment. No retry.")
        self.log("Waiting nine seconds before read-only verification...")
        self.clock.sleep(9)
        confirmed = self.verify()
        if confirmed and ack:
            self.log(f"Three {self.selection[0]:02X} FF readings with the original active slot.")
            self.log(VERIFIED)
            return 0
        if confirmed:
            self.log(f"Three {self.selection[0]:02X} FF readings, but receipt is uncertain.")
        self.log(UNCERTAIN)
        return 4


def run(log, confirm=None, *, on_match=None):
    session = None
    try:
        with usb_device() as (device, same):
            session = Session(device, same, log)
            result = session.run(confirm)
            if on_match and result in (MATCH, POSSIBLE):
                on_match(session.selection)
    except (Stop, OSError, ValueError, KeyboardInterrupt, AttributeError) as exc:
        if session and session.attempted:
            log(UNCERTAIN)
            return 4
        if isinstance(exc, Stop):
            log(str(exc))
        elif isinstance(exc, KeyboardInterrupt):
            log("Canceled.")
        else:
            log("USB access failed. Check the cable, permissions and other USB applications.")
        result = 3 if session else 1
    if not session or not session.attempted:
        log("No settings change sent.")
    return result


def prompt(selection):
    print(RISK)
    try:
        if selection != OBSERVED_SELECTION:
            answer = input(f"No verified recovery for {selection_text(selection)}. "
                           "Type EXPERIMENTAL to continue, or Return to cancel > ")
            if answer != "EXPERIMENTAL":
                return ""
        return input(f"Type {confirmation_phrase(selection)} to proceed once, or Return to cancel > ")
    except EOFError:
        return ""


def gui():
    # Tk stays on the main thread. Only the worker opens or talks to USB.
    import queue
    import threading
    import textwrap
    try:
        import tkinter as tk
        from tkinter import ttk, simpledialog, messagebox
    except ImportError:
        print("Tkinter is missing. Use --check in a terminal or Python with Tk support.")
        return 1
    try:
        root = tk.Tk()
    except tk.TclError:
        print("Cannot open a window. Use --check in a terminal.")
        return 1
    root.title("Solo Pro recovery")
    root.minsize(610, 500)
    root.geometry("660x550")
    root.configure(background="#eff4f5")
    root.columnconfigure(0, weight=1)
    root.rowconfigure(4, weight=1)
    messages = queue.Queue()
    busy = False
    uncertain = False
    checked_selection = None

    def label(row, text, size=12, bold=False, bg="#eff4f5", fg="#163548"):
        item = tk.Label(root, text=text, anchor="w", justify="left", fg=fg, bg=bg,
                        wraplength=540, font=("Helvetica", size, "bold" if bold else "normal"))
        item.grid(row=row, column=0, sticky="ew", padx=24, pady=6)
        return item

    label(0, "SOLO PRO    /    A1881      •      USB RECOVERY", 12, True).grid_configure(pady=(20, 0))
    label(1, NOTICE, 13, True, "#ffedc5", "#704000").configure(padx=12, pady=10)
    heading = label(2, "Ready to check", 22, True)
    label(3, "Connect one charged Solo Pro via USB. Leave both cups open. "
             "The first check is read-only and may take about 80 seconds.", 13)
    log = tk.Text(root, wrap="word", font=("Helvetica", 13), bg="#ffffff", fg="#193d4b",
                  padx=14, pady=12, height=9, width=58, state="disabled", relief="flat")
    log.grid(row=4, column=0, sticky="nsew", padx=24, pady=8)
    bar = tk.Frame(root, bg="#eff4f5")
    bar.grid(row=5, column=0, sticky="ew", padx=24, pady=(4, 20))
    progress = ttk.Progressbar(bar, mode="indeterminate", length=125)
    progress.pack(side="left", padx=(0, 10), fill="x", expand=True)
    check = ttk.Button(bar, text="Check headphones", command=lambda: start(False))
    repair = ttk.Button(bar, text="Review repair…", state="disabled", command=lambda: start(True))
    repair.pack(side="right")
    check.pack(side="right", padx=8)

    def show(text):
        log.configure(state="normal")
        log.insert("end", text + "\n")
        log.see("end")
        log.configure(state="disabled")

    def request_confirmation(selection):
        answer = queue.Queue()
        messages.put(("ask", (selection, answer)))
        return answer.get()

    def worker(change):
        try:
            code = run(lambda text: messages.put(("log", text)),
                       request_confirmation if change else None,
                       on_match=lambda selection: messages.put(("match", selection)))
        except Exception:
            messages.put(("log", UNCERTAIN if change else "Check interrupted. No repair requested."))
            code = 4 if change else 3
        messages.put(("done", code))

    def start(change):
        nonlocal busy
        if busy or (change and (uncertain or repair.instate(["disabled"]))):
            return
        busy = True
        check.configure(state="disabled")
        repair.configure(state="disabled")
        heading.configure(text="Checking before repair" if change else "Checking headphones")
        progress.start(12)
        threading.Thread(target=worker, args=(change,)).start()

    def process():
        nonlocal busy, uncertain, checked_selection
        while not messages.empty():
            kind, value = messages.get()
            if kind == "log":
                show(value)
            elif kind == "match":
                checked_selection = value
            elif kind == "ask":
                selection, reply = value
                answer = None
                try:
                    if selection != checked_selection:
                        show("The firmware selection changed since the window's check. Stopping.")
                        continue
                    if selection != OBSERVED_SELECTION:
                        warning = (f"No verified recovery for {selection_text(selection)}. "
                                   "Our only confirmed case was 01 AE.")
                        if selection[0] == 0:
                            warning += f"\n\n{SLOT_ZERO_WARNING}"
                        if not messagebox.askokcancel(
                                "Untested firmware selection",
                                warning + "\n\nContinue to experimental repair confirmation?",
                                icon="warning", default="cancel", parent=root):
                            continue
                    answer = simpledialog.askstring("One experimental attempt",
                        NOTICE + "\n\n" + textwrap.fill(RISK, 58) +
                        f"\n\nType {confirmation_phrase(selection)} to confirm.", parent=root)
                finally:
                    reply.put(answer)
            else:
                busy = False
                progress.stop()
                heading.configure(text={0: "Checks complete", 1: "Device unavailable",
                                        MATCH: "Exact match · 01 AE", 3: "Check stopped",
                                        4: "Outcome uncertain", 5: "Canceled",
                                        POSSIBLE: "Potential match · experimental"}[value])
                check.configure(state="normal")
                if value == 4:
                    uncertain = True
                if value in (MATCH, POSSIBLE) and not uncertain:
                    repair.configure(state="normal")
                    show("Review the risks before considering repair.")
        root.after(80, process)

    def close():
        if busy:
            show("Wait for this check to finish before closing.")
        else:
            root.destroy()

    root.protocol("WM_DELETE_WINDOW", close)
    if root.tk.call("tk", "windowingsystem") == "aqua":
        # The application menu and Command-Q bypass WM_DELETE_WINDOW on macOS.
        root.createcommand("::tk::mac::Quit", close)
    root.after(80, process)
    root.mainloop()
    return 0


class ArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        # argparse normally exits with 2, reserved here for a matching check.
        self.print_usage(sys.stderr)
        self.exit(64, f"{self.prog}: error: {message}\n")


def main(argv=None):
    parser = ArgumentParser(description=NOTICE, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="read-only check (default)")
    mode.add_argument("--gui", action="store_true", help="open the optional Tkinter window")
    mode.add_argument("--repair", action="store_true",
                      help="confirm the selection and attempt one cleanup. "
                           "All matches except 01 AE require an extra experimental opt-in")
    args = parser.parse_args(argv)
    if args.gui:
        return gui()
    print(NOTICE, flush=True)
    if args.repair and not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("Repair requires an interactive terminal. No change sent.")
        return 5
    return run(lambda line: print(line, flush=True), prompt if args.repair else None)


if __name__ == "__main__":
    sys.exit(main())
