#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["hidapi==0.16.0"]
# ///
"""Guided USB check and experimental recovery for Beats Solo Pro A1881.

The original confirmed repair used native macOS code. This script has only
been tested offline by the maintainers. Read README.md first.
Run with --check (default), --diagnose, --gui or --repair. Requires Python 3.10+
and the prebuilt hidapi package. No native build tools required.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager

VERSION = "0.2.0-beta.1"
NOTICE = ("Experimental USB recovery for Solo Pro A1881. "
          "The one confirmed full recovery used the original Mac program.")
RISK = ("Only proceed if the headphones flash white, tap repeatedly and won't pair. "
        "Stop if anyone has already attempted this USB repair on this pair, "
        "with any version or computer. "
        "Close other USB tools. Stop if any update is running. "
        "One USB request changes saved update and retry state. It could "
        "leave the headphones unusable. There is no undo. "
        "Keep the cable connected until the result appears.")
UNCERTAIN = ("Repair outcome uncertain. Do not repeat the repair. "
             "Unplug, fold for 10 seconds, reopen and test pairing and audio. "
             "Use only read-only checks from here.")
SLOT_ZERO_WARNING = "We have not verified whether slot 00 stays active across a restart."
CLOSED_WARNING = ("Both chips report closed. Only continue if both cups are physically unfolded "
                  "and will stay that way. A hinge fault could still prevent pairing after cleanup.")
VERIFIED = ("USB checks passed. Do not repeat the repair. Unplug, fold for 10 seconds, reopen, "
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
READ_LIMIT = 1.85
DIAGNOSTIC_LIMIT = 5.0
PROBE_MS = (50, 25, 100)  # Version reads only. Never used to schedule cleanup.
TRACE_LABELS = {"controller": "controller_version", "open": "controller_hinge",
                "hinge": "audio_hinge", "version": "audio_version",
                "status": "update_status", "cleanup": "cleanup"}


class Stop(Exception):
    """A device, protocol, or timing prerequisite was not satisfied."""


class FoldedReadings(Stop):
    """Suggest another read-only check. No selection or timing carries over."""


class Unsupported(Stop):
    """These readings do not support this repair."""


class SetupRequired(Stop):
    """The Python USB dependency is unavailable or incompatible."""


class SessionBusy(Stop):
    """The reports and USB interface cannot be safely accessed together."""


REPORT_HEADER = "Solo Pro A1881 | USB report v3"
OUTCOME_FIELDS = ("Bluetooth pairs", "Both ears play", "Reconnects after folding", "Repeating taps stopped")
ANSWERS = ("Not tested", "Yes", "No")
ATTEMPT_STATES = {"armed", "uncertain", "verified"}
INTERRUPTED = ("A repair may have started. Its outcome is unknown. Do not repeat the repair. "
               "Test Bluetooth and use only read-only checks on this pair.")


def reports_folder():
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    return base / "Solo Pro Recovery" / "Reports"


def private_write(path, text):
    """Replace a complete report atomically. A failed update keeps the prior checkpoint."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, mode="wb", delete=False) as output:
            temp = Path(output.name)
            output.write(text.encode("utf-8"))
            output.flush()
            os.fsync(output.fileno())
        os.replace(temp, path)
        temp = None
        if os.name == "posix":
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


class Report:
    """Persist selected readings at safe checkpoints, never stdin or raw HID data."""

    def __init__(self, mode):
        self.mode = mode
        self.path = None
        self.state = "checking"
        self.saved = False
        self.attempted = False
        self.guidance = ""
        self.selection = None
        self.closed_hinge = False
        self.outcomes = [ANSWERS[0]] * len(OUTCOME_FIELDS)
        system = {"darwin": "macOS", "win32": "Windows", "linux": "Linux"}.get(sys.platform, "other")
        if sys.platform == "win32" and hasattr(sys, "getwindowsversion"):
            system += f" build {sys.getwindowsversion().build}"
        python = ".".join(map(str, sys.version_info[:3]))
        backend = "hidraw" if sys.platform.startswith("linux") else "hid"
        self.lines = [f"mode={mode} version={VERSION} platform={system} Python={python} backend={backend} expected_hidapi=0.16.0",
                      "Times are relative to session start. Durations are host round trips."]

    def text(self):
        lines = [REPORT_HEADER, f"state={self.state}"]
        if self.state == "armed":
            lines.append(INTERRUPTED)
        lines.extend(self.lines)
        if self.state in ATTEMPT_STATES:
            lines.append("Owner checks after unplugging")
            lines.extend(f"{key} = {value}" for key, value in zip(OUTCOME_FIELDS, self.outcomes))
        return "\n".join(lines) + "\n"

    def checkpoint(self, state):
        self.state = state
        self.saved = False
        try:
            if self.path is None:
                name = time.strftime("solo-pro-%Y%m%d-%H%M%S-") + os.urandom(5).hex() + ".txt"
                self.path = reports_folder() / name
            private_write(self.path, self.text())
        except (OSError, RuntimeError):
            return False
        self.saved = True
        return True

    @classmethod
    def load(cls, path):
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 512_000:
            raise ValueError("Unsupported report")
        lines = path.read_text(encoding="utf-8").splitlines()
        if (len(lines) < 3 or lines[0] != REPORT_HEADER or not lines[1].startswith("state=")):
            raise ValueError("Unsupported report")
        state = lines[1][6:]
        body = lines[2:]
        if body and body[0] == INTERRUPTED:
            body.pop(0)
        if not body or not body[0].startswith("mode="):
            raise ValueError("Missing report mode")
        report = cls(body[0].split()[0][5:])
        report.state, report.path, report.saved = state, path, True
        report.attempted = state in ATTEMPT_STATES
        if "Owner checks after unplugging" in body:
            i = body.index("Owner checks after unplugging")
            for n, key in enumerate(OUTCOME_FIELDS):
                for answer in ANSWERS:
                    if f"{key} = {answer}" in body[i+1:]:
                        report.outcomes[n] = answer
            body = body[:i]
        report.lines = body
        return report

    def save(self, directory="."):
        # Create a new file even if the user repeats the same test immediately.
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory,
                                         prefix="solo-pro-", suffix=".txt", delete=False) as output:
            output.write(self.text())
            return os.path.basename(output.name)


def report_history():
    try:
        paths = sorted(reports_folder().glob("solo-pro-*.txt"), reverse=True)
    except (OSError, RuntimeError):
        return
    for path in paths:
        try:
            yield Report.load(path)
        except (OSError, ValueError):
            continue


def selection_text(selection):
    current, pending = selection
    return f"{current:02X} {pending:02X}"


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


def session_lock_path():
    # A shell can set TMPDIR independently for each process. Always share the
    # same lock with other windows and, on macOS, NSTemporaryDirectory().
    name = "solo-pro-recovery.lock"
    if sys.platform == "darwin":
        # _CS_DARWIN_USER_TEMP_DIR in <unistd.h>, absent from Python's named keys.
        directory = os.confstr(65537)
        if not directory:
            raise OSError("No per-user temporary directory")
        return Path(directory) / name
    if sys.platform.startswith("linux"):
        return Path("/tmp") / f"solo-pro-recovery-{os.getuid()}.lock"
    if sys.platform == "win32":
        return reports_folder().parent.parent / name  # LocalAppData
    return Path(tempfile.gettempdir()) / name


@contextmanager
def session_lock():
    """Keep one owner of the USB interface and its reports, including idle windows."""
    fd = None
    try:
        try:
            fd = os.open(session_lock_path(), os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (OSError, ValueError, RuntimeError) as exc:
            raise SessionBusy("Keep the headphones connected if another copy is running. "
                              "Wait for it to finish and close it. If no other copy is open, "
                              "check your local folder permissions.") from exc
        yield
    finally:
        if fd is not None:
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
        raise Unsupported("The USB interface does not match the supported Solo Pro.")
    return path


def load_hid():
    try:
        if sys.platform.startswith("linux"):
            # The libusb backend can omit the usage page during enumeration.
            import hidraw as hid
        else:
            import hid
    except ImportError as exc:
        raise SetupRequired("Install the prebuilt hidapi package as shown in README.md.") from exc
    if getattr(hid, "version_str", lambda: None)() != "0.16.0":
        raise SetupRequired("Expected the hidapi 0.16.0 wheel. Check your Python environment.")
    return hid


@contextmanager
def usb_device():
    hid = load_hid()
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
        self.report = None
        self.stopping = None
        self.start = self.sent = self.now()
        self.retries = 0
        self.closed_hinge = False
        self.saw_open = False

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

    def record(self, kind, seq, start, end, result, data=None, cue=None, target=None):
        if self.report is None:
            return
        text = (f"+{start-self.start:.3f}s seq={seq:02X} {TRACE_LABELS[kind]} {result} "
                f"elapsed_ms={(end-start)*1000:.2f}")
        if cue is not None:
            text += f" target_ms={target} after_zero_ms={(start-cue)*1000:.2f}"
        if data is not None:
            if kind in ("open", "hinge"):
                text += f" value={data[0]:02X}"
            elif kind == "version" and data[:12] == AUDIO_BUILD:
                text += f" 4A394 current={data[24]:02X} pending={data[25]:02X}"
        self.report.lines.append(text)

    def check_canceled(self):
        # Finish verification if a request may already have gone out.
        if not self.attempted and self.stopping is not None and self.stopping.is_set():
            raise Stop("Window closed. Canceled before the settings request.")

    def read(self, kind, *, timeout=READ_LIMIT, cue=None, target=None):
        self.check_canceled()
        self.seq += 1
        if self.seq == CLEAR_SEQ:
            self.seq += 1
        report = read_report(kind, self.seq)
        self.discard_pending()
        start = self.now()
        self.sent = start
        try:
            if self.device.write(report) != len(report):
                raise Stop("Failed to send a complete status request.")
            data, at = self.receive(kind, self.seq, start + timeout)
        except (Stop, OSError, ValueError, AttributeError):
            self.record(kind, self.seq, start, self.now(), "failed", cue=cue, target=target)
            raise
        self.record(kind, self.seq, start, at, "timeout" if data is None else "ok", data, cue, target)
        return data, at

    def controller(self, timeout=READ_LIMIT):
        self.check_same()
        data, _ = self.read("controller", timeout=timeout)
        if data is None:
            raise Stop("Controller version timed out.")
        if data[:12] != MCU_BUILD:
            raise Unsupported("Could not verify controller 1.9.12.")
        self.log("Controller 1.9.12 verified.")

    def controller_hinge(self, timeout=READ_LIMIT):
        """Return the validated byte, or None on timeout. Never infer a position."""
        while True:
            self.check_same()
            data, _ = self.read("open", timeout=timeout)
            if data is not None or not self.retries:
                return data
            self.retries -= 1
            self.log("Controller hinge timed out after 1.85 s. Retrying the read.")
            self.clock.sleep(.25)

    def version(self, *, cue=None, timeout=READ_LIMIT):
        data, at = self.read("version", cue=cue, target=50, timeout=timeout)
        if data is None:
            return None, at
        if data[:12] != AUDIO_BUILD:
            raise Unsupported("Audio firmware differs from 4A394.")
        current, pending = data[24:26]
        self.log(f"Audio 4A394   ·   current 0x{current:02X}   ·   pending 0x{pending:02X}")
        return (current, pending), at

    def report_status(self, data):
        """Show the same limited set of fields in diagnostics and in the repair checks."""
        fields = []
        matches = True
        for i, expected in STATUS_FIELDS.items():
            fields.append(f"{i}={data[i]:02X}")
            if data[i] != expected:
                fields.append(f"(expected {expected:02X})")
                matches = False
        self.log("Update status (offset=value) " + " ".join(fields))
        return matches

    def diagnose(self):
        """Independent, read-only measurements. Never qualify a device for repair here."""
        self.log("Read-only USB test. Keep both cups unfolded for up to about 90 seconds.")
        self.log("Waiting up to 5 s per read. The normal read limit is 1.85 s.")
        self.clock.sleep(.38)
        self.controller(DIAGNOSTIC_LIMIT)
        self.measure_audio(self.now() + 75, full=True)
        return 0

    def measure_audio(self, end, *, full):
        # This path has no confirmation callback and never sets self.selection.
        timeout = DIAGNOSTIC_LIMIT if full else READ_LIMIT
        targets = PROBE_MS if full else (50,)
        opened = closed = missing = late = 0
        zeros = ones = audio_missing = both_closed = 0
        versions = version_reads = since_status = 0
        status_reads = status_replies = status_matches = 0
        first = None
        changed = False
        latencies = []
        hits = {ms: 0 for ms in targets}
        attempts = hits.copy()
        timed = 0
        self.log("Recording both hinge readings even if the controller reports closed. "
                 "Diagnostic data only. Repair is disabled.")
        for i in range(12 if full else 4):
            self.clock.sleep(DELAYS[i % len(DELAYS)])
            if self.now() >= end:
                break
            self.check_same()
            data, at = self.read("open", timeout=timeout)
            if data is None:
                missing += 1
                self.log(f"{i+1:02}. Controller hinge timeout ({timeout:g} s). State unknown.")
            else:
                elapsed = at - self.sent
                latencies.append(elapsed * 1000)
                late += int(elapsed > READ_LIMIT)
                opened += data[0]
                closed += 1 - data[0]
                state = "open (01)" if data[0] else "closed (00)"
                self.log(f"{i+1:02}. Controller reports {state} in {elapsed*1000:.1f} ms" +
                         (" (late)." if elapsed > READ_LIMIT else "."))

            # Use a separate round for status, and only after confirming 4A394.
            status = versions > 0 and (not status_reads or since_status >= len(targets))
            self.clock.sleep(.38)
            self.check_same()
            hinge, cue = self.read("hinge", timeout=timeout)
            zero = hinge == b"\x00"
            both_closed += int(zero and data == b"\x00")
            target = None
            if zero:
                zeros += 1
                target = 50 if status else targets[timed % len(targets)]
                if not status:
                    timed += 1
                    attempts[target] += 1
                self.wait_until(cue + target / 1000)
            else:
                ones += int(hinge == b"\x01")
                audio_missing += int(hinge is None)
                cue = None  # A timeout or 01 cannot be used for timing.
                self.check_same()

            kind = "status" if status else "version"
            data, _ = self.read(kind, timeout=timeout, cue=cue, target=target)
            if zero:
                prefix = (f"Audio hinge 00. {kind.capitalize()} read {(self.sent-cue)*1000:.1f} ms "
                          f"later (target {target} ms)")
            else:
                state = "timeout" if hinge is None else "01"
                prefix = f"Audio hinge {state}. Direct {kind} read"
            if status:
                status_reads += 1
                since_status = 0
                self.log(f"    {prefix} " + ("timed out." if data is None else "received a reply."))
                if data is not None:
                    status_replies += 1
                    status_matches += int(self.report_status(data))
                continue

            version_reads += 1
            since_status += 1
            if data is None:
                self.log(f"    {prefix} timed out.")
                continue
            if data[:12] != AUDIO_BUILD:
                raise Unsupported("Audio firmware differs from 4A394.")
            versions += 1
            if zero:
                hits[target] += 1
            pair = (data[24], data[25])
            if first is None:
                first = pair
            elif pair != first:
                changed = True
            self.log(f"    {prefix} returned 4A394 {selection_text(pair)}.")

        self.log(f"Controller hinge checks recorded {opened} open, {closed} closed, "
                 f"{missing} timeouts and {late} replies beyond 1.85 s.")
        if latencies:
            self.log(f"Controller replies took {min(latencies):.1f} to {max(latencies):.1f} ms.")
        self.log(f"Audio hinge checks recorded {zeros} zeros, {ones} ones and {audio_missing} timeouts.")
        self.log(f"Audio 4A394 replies {versions}/{version_reads}.")
        if changed:
            self.log("The observed current or pending selection changed between readings.")
        elif first is not None:
            self.log(f"Observed current/pending {selection_text(first)} on {versions} replies.")
        if status_reads:
            self.log(f"Update status replies {status_replies}/{status_reads}. "
                     f"{status_matches} matched the 11 reference fields.")
        else:
            self.log("No update status sample. This requires a 4A394 reply and a separate round.")
        if timed:
            self.log("Version replies per attempt after audio 00")
            for ms in targets:
                counts = f"{hits[ms]}/{attempts[ms]}" if attempts[ms] else "no samples"
                self.log(f"    {ms} ms target   {counts}")
        else:
            self.log("No timed version samples after audio 00.")
        # An empty pending byte (FF) still merits a fresh read-only check
        # when the cups report closed, particularly after a partial result.
        if (not full and not self.saw_open and not opened and not ones and both_closed >= 2
                and not changed and status_matches == status_replies
                and (first is None or (first[0] <= 1 and first[1] >= 2))):
            raise FoldedReadings("Both chips consistently reported closed. Confirm physical position "
                                 "before a separate check. Repair remains blocked.")
        if not opened:
            raise Stop("No confirmed open reading. Repair remains blocked.")
        self.log("Diagnostic observations only. No repair eligibility established.")

    def inspect(self, final=False, *, check_only=False):
        """Return None if clear, True on initial match, or a fresh cue time."""
        self.controller()
        matches = fast = 0
        required = 1 if final else 2
        expires = self.now() + 75
        status_at = None

        def read_limit():
            if not self.closed_hinge:
                return READ_LIMIT
            remaining = expires - self.now()
            if remaining <= 0:
                if status_at is not None:
                    raise Stop("The update status expired before a new startup reply.")
                raise Stop("The 75-second sampling period ended. Too few usable replies.")
            return min(READ_LIMIT, remaining)

        for i in range(26):
            delay = DELAYS[i % len(DELAYS)]
            if self.now() + (delay if self.closed_hinge else 0) >= expires:
                break
            if i and i % 5 == 0:
                self.log("Still waiting for the audio chip...")
            self.clock.sleep(delay)
            # Every continue discards the round. Never reuse its hinge replies.
            controller = self.controller_hinge(read_limit())
            if controller == b"\x01":
                self.saw_open = True
            if self.closed_hinge:
                if controller is None:
                    self.log("Controller hinge timed out. Skipping this round.")
                    continue
                if controller != b"\x00":
                    raise Stop("Controller reports open. Stop and use the regular check.")
            elif controller != b"\x01":
                reason = ("Controller hinge timed out after 1.85 s. Hinge state unknown. Run --diagnose."
                          if controller is None else
                          "Controller reports closed (00). Fully unfold both cups. If already open, run --diagnose.")
                if not check_only or final:
                    raise Stop(reason)
                self.log(reason)
                self.measure_audio(expires, full=False)
                raise Stop("Hinge state was unconfirmed during the check. Repair remains blocked.")
            self.clock.sleep(.38)
            start = self.now()
            hinge, at = self.read("hinge", timeout=read_limit())
            if hinge is None:
                if self.closed_hinge:
                    self.log("Audio hinge timed out. Skipping this round.")
                fast = 0
                continue
            zero = hinge == b"\x00"
            if self.closed_hinge and not zero:
                raise Stop("Audio chip reports open. The closed hinge readings no longer match.")
            fast = fast + 1 if not zero and at - start < .090 else 0
            if not zero and fast < 2:
                continue
            if zero and status_at is not None:
                if self.now() - status_at > 20 or self.now() >= expires:
                    raise Stop("The update status expired before a new startup reply.")
                return at
            self.wait_until(at + .050)
            if zero and matches == required:
                data, received_at = self.read("status", cue=at, target=50, timeout=read_limit())
                if data is None:
                    if self.closed_hinge:
                        self.log("Update status timed out. Skipping this round.")
                        continue
                    raise Stop("Update status is unavailable.")
                if not self.report_status(data):
                    raise Unsupported("Update status differs. Leave the update state alone.")
                self.log("Update status matches the original observation.")
                if not final:
                    return True
                status_at = received_at
                expires = min(expires, status_at + 20)
                continue
            selection, _ = self.version(cue=at if zero else None, timeout=read_limit())
            if selection is None:
                if zero:
                    if self.closed_hinge:
                        self.log("Audio version timed out. Skipping this round.")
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
                raise Unsupported("Requires current 00 or 01, pending 02-FE and the startup pattern.")
            if self.selection is None:
                self.selection = selection
            matches += 1
        else:
            if self.closed_hinge:
                raise Stop("Inconclusive after 26 rounds. Too few usable replies.")
        if self.closed_hinge:
            if status_at is not None:
                raise Stop("No fresh hinge pair before the update status deadline.")
            raise Stop("The 75-second sampling period ended. Too few usable replies.")
        raise Stop("Inconclusive. Too few usable startup replies.")

    def verify(self):
        self.controller()
        normal = True
        for index in range(4):
            self.clock.sleep(1.4)
            controller = self.controller_hinge()
            if controller is None:
                raise Stop("Controller hinge timed out during verification.")
            if controller != b"\x01":
                if not self.closed_hinge:
                    raise Stop("Controller reports closed during verification.")
                normal = False
            start = self.now()
            hinge, at = self.read("hinge")
            if hinge is None:
                return False
            if hinge != b"\x01" or at - start > .090:
                if not self.closed_hinge:
                    return False
                normal = False
            if index:
                self.wait_until(at + .050)
                start = self.now()
                selection, at = self.version(cue=at if hinge == b"\x00" else None)
                if selection is not None and selection[0] != self.selection[0]:
                    self.log(f"Active slot changed from {self.selection[0]:02X} to {selection[0]:02X}.")
                    return False
                if selection != (self.selection[0], 0xFF):
                    return False
                if at - start > .090:
                    if not self.closed_hinge:
                        return False
                    normal = False
        self.check_same()
        if not normal:
            self.log(f"Three {self.selection[0]:02X} FF readings. The pending value reads as cleared, "
                     "but the open hinge or timing checks failed.")
        return normal

    def run(self, confirm=None, *, closed_hinge=False):
        if self.attempted:
            raise Stop("This session already made an attempt.")
        self.closed_hinge = closed_hinge
        self.retries = 2 if confirm is None and not closed_hinge else 0
        if closed_hinge:
            self.log("Experimental hinge check. Both chips must report closed (00) while physically unfolded.")
            self.log("Incomplete rounds are skipped. Sampling for up to 75 seconds per check.")
        self.log("Checking for the startup fault. Keep both cups open.")
        self.clock.sleep(.38)
        if self.inspect(check_only=confirm is None) is None:
            return 0
        exact = self.selection == OBSERVED_SELECTION and not closed_hinge
        if exact:
            self.log("Matched the 01 AE case twice during startup.")
        else:
            self.log(f"Potential match. Read {selection_text(self.selection)} twice during startup.")
            self.log("Experimental. Only 01 AE with the controller reporting open has a confirmed recovery.")
            if self.selection[0] == 0:
                self.log(SLOT_ZERO_WARNING)
        if confirm is None:
            return MATCH if exact else POSSIBLE
        if closed_hinge:
            self.log(CLOSED_WARNING)
        if confirm(self.selection, closed_hinge=closed_hinge) is not True:
            self.log("Canceled.")
            return 5
        # Persist uncertainty before final sampling. No disk access between
        # the last hinge reply and the one possible settings request.
        if self.report is None:
            raise Stop("A local repair record is required.")
        if not self.report.checkpoint("armed"):
            self.report.guidance = "storage"
            raise Stop("Could not save the repair record. Check free space and folder permissions.")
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
        self.check_canceled()
        start = self.now()
        if self.attempted or not .046 <= start - cue <= .081:
            self.record("cleanup", CLEAR_SEQ, start, start, "blocked", cue=cue, target=50)
            raise Stop("Missed the timing window. No cleanup sent.")
        self.attempted = True
        ack = False
        try:
            if self.device.write(CLEAR_REPORT) == len(CLEAR_REPORT):
                data, _ = self.receive("cleanup", CLEAR_SEQ, self.now() + 3)
                ack = data == b"\xde"
        except (Stop, OSError, ValueError):
            pass  # A lost acknowledgment never authorizes a second request.
        self.record("cleanup", CLEAR_SEQ, start, self.now(), "ack" if ack else "uncertain",
                    cue=cue, target=50)
        self.log("Cleanup acknowledged." if ack else "No verified acknowledgment. No retry.")
        self.report.checkpoint("uncertain")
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


def run(log, confirm=None, *, on_match=None, diagnose=False, report=None, closed_hinge=False,
        stopping=None):
    if diagnose and (confirm is not None or closed_hinge):
        raise ValueError("Diagnostics cannot request a repair or use the closed hinge option.")

    if report is None:
        report = Report("diagnose" if diagnose else "repair" if confirm else "check")
    report.closed_hinge = closed_hinge

    def show(text):
        report.lines.append(text)
        log(text)

    session = None
    try:
        if not report.checkpoint("checking") and confirm is not None:
            report.guidance = "storage"
            raise Stop("Cannot save a local report. Check free space and folder permissions.")
        with usb_device() as (device, same):
            session = Session(device, same, show)
            session.report = report
            session.stopping = stopping
            result = session.diagnose() if diagnose else session.run(confirm, closed_hinge=closed_hinge)
            if not diagnose and result in (MATCH, POSSIBLE):
                report.selection = session.selection
                if on_match:
                    on_match(session.selection)
    except (Stop, OSError, ValueError, KeyboardInterrupt, AttributeError) as exc:
        if session and session.attempted:
            if isinstance(exc, Stop):
                show(str(exc))
            show(UNCERTAIN)
            result = 4
        else:
            if isinstance(exc, FoldedReadings):
                report.guidance = "folded"
            elif isinstance(exc, Unsupported):
                report.guidance = "unsupported"
            elif isinstance(exc, SetupRequired):
                report.guidance = "setup"
            if isinstance(exc, Stop):
                show(str(exc))
            elif isinstance(exc, KeyboardInterrupt):
                show("Canceled.")
            else:
                show("USB access failed. Check the cable, permissions and other USB applications.")
            result = 3 if session else 1
    report.attempted = bool(session and session.attempted)
    if not report.attempted:
        show("No settings change sent.")
    report.lines.append(f"exit={result}")
    state = ("verified" if result == 0 else "uncertain") if report.attempted else "no_write"
    if not report.checkpoint(state):
        log("Could not save the complete report. Copy it before closing.")
    return result


def prompt(selection, *, closed_hinge=False):
    print(RISK)
    if closed_hinge or selection != OBSERVED_SELECTION:
        print(f"No verified recovery for {selection_text(selection)} with these hinge readings.")
    try:
        return input("Type REPAIR to attempt once, or press Return to cancel > ").strip().casefold() == "repair"
    except EOFError:
        return False


def open_reports_folder():
    folder = reports_folder()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if sys.platform == "win32":
        os.startfile(str(folder))
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(folder)])


def confirm_once(root, closed_hinge, original):
    """Consent is modal. Only the explicit button can return True."""
    import tkinter as tk
    from tkinter import ttk
    window = tk.Toplevel(root, background="white")
    window.title("Review repair")
    window.transient(root)
    pane = ttk.Frame(window, padding=24, style="Card.TFrame")
    pane.pack(fill="both", expand=True)
    width = min(max(490, int(root.tk.call("tk", "scaling") * 380)), root.winfo_screenwidth() - 100)
    ttk.Label(pane, text="One experimental attempt", style="Title.TLabel",
              wraplength=width).pack(anchor="w")
    warning = ("This clears a saved update setting. It could interrupt an update or leave the headphones "
               "unusable. There is no undo. Keep the cable connected until the result appears.")
    if not original:
        warning += "\n\nWe have no confirmed full recovery for these readings."
    if closed_hinge:
        warning += "\n\n" + CLOSED_WARNING
    ttk.Label(pane, text=warning, wraplength=width, style="Text.TLabel").pack(anchor="w", pady=(12, 18))
    agreed = tk.BooleanVar(window, False)
    approved = False

    def attempt():
        nonlocal approved
        if agreed.get():
            approved = True
            window.destroy()

    def enable():
        send.configure(state="normal" if agreed.get() else "disabled")

    tk.Checkbutton(pane, text="My headphones flash white, tap repeatedly and won’t pair. Both cups are open. "
                   "No update is running. Nobody has tried this USB repair on this pair before, with any "
                   "version or computer. I accept the risk.", justify="left", wraplength=width-32,
                   font="TkDefaultFont", variable=agreed, anchor="w", command=enable,
                   background="white", activebackground="white", foreground="#172e37").pack(fill="x")
    row = ttk.Frame(pane, style="Card.TFrame")
    row.pack(fill="x", pady=(24, 0))
    cancel = ttk.Button(row, text="Cancel", style="Quiet.TButton", command=window.destroy, default="active")
    cancel.pack(side="left")
    send = ttk.Button(row, text="Attempt repair once", style="Caution.TButton",
                      command=attempt, state="disabled")
    send.pack(side="right", padx=(12, 0))
    window.bind("<Escape>", lambda event: window.destroy())
    window.bind("<Return>", lambda event: window.destroy())
    try:
        window.grab_set()
        cancel.focus_set()
        root.wait_window(window)
    finally:
        if window.winfo_exists():
            window.destroy()
    return approved


def owner_checks(parent, report):
    """User-observed outcomes are kept separate from USB verification."""
    import tkinter as tk
    from tkinter import messagebox, ttk
    window = tk.Toplevel(parent)
    window.title("Test Bluetooth")
    window.transient(parent)
    pane = ttk.Frame(window, padding=22, style="Card.TFrame")
    pane.pack(fill="both", expand=True)
    ttk.Label(pane, text="Test Bluetooth", style="Title.TLabel").grid(row=0, columnspan=2, sticky="w")
    ttk.Label(pane, wraplength=450, style="Text.TLabel",
              text="Unplug the cable. Fold both cups for 10 seconds, reopen and try pairing. "
                   "Play audio, then fold and reopen once more. These answers stay in your local report."
              ).grid(row=1, columnspan=2, sticky="w", pady=(8, 18))
    fields = []
    for i, label in enumerate(OUTCOME_FIELDS):
        ttk.Label(pane, text=label, style="Text.TLabel").grid(row=2+i, column=0, sticky="w", pady=5)
        box = ttk.Combobox(pane, values=ANSWERS, state="readonly", width=12)
        box.set(report.outcomes[i])
        box.grid(row=2+i, column=1, sticky="e", padx=(12, 0))
        fields.append(box)

    def save():
        report.outcomes = [box.get() for box in fields]
        if not report.checkpoint(report.state):
            messagebox.showwarning("Report not saved", "Copy the report before closing. "
                                   "Check free space and folder permissions.", parent=window)
        window.destroy()

    ttk.Button(pane, text="Cancel", style="Quiet.TButton", command=window.destroy).grid(
        row=6, column=0, sticky="w", pady=(18, 0))
    ttk.Button(pane, text="Save answers", style="Action.TButton", command=save).grid(
        row=6, column=1, sticky="e", pady=(18, 0))
    window.bind("<Escape>", lambda event: window.destroy())
    window.grab_set()
    fields[0].focus_set()
    parent.wait_window(window)


def reports_window(parent, current, on_delete):
    import tkinter as tk
    from tkinter import ttk, messagebox
    from tkinter.scrolledtext import ScrolledText
    items = [current] if current else []
    items.extend(old for old in report_history() if not current or old.path != current.path)
    window = tk.Toplevel(parent)
    window.transient(parent)
    window.title("Details and reports")
    window.rowconfigure(2, weight=1)
    window.columnconfigure(0, weight=1)
    pane = ttk.Frame(window, padding=18, style="Card.TFrame")
    pane.grid(row=2, column=0, sticky="nsew")
    pane.columnconfigure(0, weight=1)
    pane.rowconfigure(2, weight=1)
    picker = ttk.Combobox(pane, state="readonly", width=50)
    picker.grid(row=0, sticky="ew")
    status = ttk.Label(pane, style="Text.TLabel", text="Review before sharing. Nothing uploads automatically.")
    status.grid(row=1, sticky="w", pady=9)
    preview = ScrolledText(pane, width=73, height=19, wrap="word", font="TkFixedFont",
                           relief="solid", borderwidth=1, padx=10, pady=10)
    preview.grid(row=2, sticky="nsew")
    actions = ttk.Frame(pane, style="Card.TFrame")
    actions.grid(row=3, sticky="ew", pady=(12, 0))

    def show(event=None):
        item = items[picker.current()] if items else None
        preview.configure(state="normal")
        preview.delete("1.0", "end")
        preview.insert("end", item.text() if item else "Reports appear here after your first check.")
        preview.configure(state="disabled")
        status.configure(text="Review before sharing. Nothing uploads automatically."
                         if not item or item.saved else "Unsaved report. Copy it before closing.")
        copy.configure(state="normal" if item else "disabled")
        delete.configure(state="normal" if item and item.path else "disabled")
        outcomes.configure(state="normal" if item and item.attempted else "disabled")

    def refresh():
        picker.configure(values=[f"{r.mode.capitalize()}  ·  {r.path.name if r.path else 'Unsaved'}"
                                 for r in items])
        if items:
            picker.current(0)
        else:
            picker.set("")
        show()

    def copy_text():
        window.clipboard_clear()
        window.clipboard_append(preview.get("1.0", "end-1c"))
        status.configure(text="Report copied. Paste it only where you want to share it.")

    def remove():
        item = items[picker.current()]
        if not messagebox.askyesno("Delete this local report?",
                "This cannot be undone. Removing a report does not undo any repair. "
                "Do not repeat an attempted repair.", parent=window, default="no"):
            return
        try:
            item.path.unlink(missing_ok=True)
        except OSError:
            status.configure(text="Could not delete that file. Check folder permissions.")
            return
        items.remove(item)
        on_delete(item)
        refresh()

    def browse():
        try:
            open_reports_folder()
        except (OSError, RuntimeError):
            status.configure(text="Could not open the folder. You can still copy the report.")

    def record():
        owner_checks(window, items[picker.current()])
        window.grab_set()
        show()

    picker.bind("<<ComboboxSelected>>", show)
    copy = ttk.Button(actions, text="Copy report", style="Action.TButton", command=copy_text)
    copy.pack(side="left")
    ttk.Button(actions, text="Open reports folder", style="Quiet.TButton", command=browse).pack(
        side="left", padx=6)
    outcomes = ttk.Button(actions, text="Test Bluetooth", style="Quiet.TButton", command=record)
    outcomes.pack(side="left")
    delete = ttk.Button(actions, text="Delete", style="Quiet.TButton", command=remove)
    delete.pack(side="right", padx=(6, 0))
    refresh()
    window.bind("<Escape>", lambda event: window.destroy())
    window.grab_set()
    picker.focus_set()
    parent.wait_window(window)


class RecoveryWindow:
    """Tk lives on the main thread. Only the worker ever opens a USB device."""

    def __init__(self, root):
        import queue
        import tkinter as tk
        from tkinter import font, ttk
        self.root = root
        self.messages = queue.Queue()
        self.stopping = threading.Event()
        self.thread = None
        self.busy = False
        self.match = None       # Only from a completed, eligible read-only check.
        self.dismissed = set()  # Attempts explicitly identified as belonging to other headphones.
        self.dialog_failed = False
        self.attempted = False  # Never offer a second attempt in this window.
        history = report_history()
        self.last = next(history, None)
        self.previous = self.last if self.last and self.last.attempted else next(
            (r for r in history if r.attempted), None)
        self.page = "start"
        root.title("Solo Pro Recovery")
        root.configure(background="#eff4f5")
        root.columnconfigure(0, weight=1)
        root.rowconfigure(1, weight=1)
        family = font.nametofont("TkDefaultFont").actual("family")
        style = ttk.Style(root)
        if "clam" in style.theme_names():
            style.theme_use("clam")
        dark, teal, muted = "#122e39", "#00695e", "#46616a"
        style.configure("Card.TFrame", background="white")
        for name, size, weight, color in (
                ("Title", 19, "bold", dark), ("Text", 12, "normal", dark),
                ("Note", 11, "normal", muted), ("Step", 10, "bold", teal)):
            style.configure(f"{name}.TLabel", background="white", foreground=color,
                            font=(family, size, weight))
        for name, bg, fg, active in (
                ("Action", teal, "white", "#005349"),
                ("Quiet", "#e9eff0", dark, "#dae6e7"),
                ("Caution", "#993b25", "white", "#782c19")):
            key = f"{name}.TButton"
            style.configure(key, font=(family, 11, "bold"), background=bg, foreground=fg,
                            borderwidth=1, relief="flat", padding=(12, 9), focuscolor=fg)
            style.map(key, background=[("disabled", "#edf1f2"), ("active", active)],
                      foreground=[("disabled", "#73868b")])
        style.configure("USB.Horizontal.TProgressbar", background=teal,
                        troughcolor="#e3edef", borderwidth=0, thickness=6)

        top = tk.Frame(root, bg="#eff4f5")
        top.grid(row=0, sticky="ew", padx=23, pady=(18, 12))
        mark = tk.Canvas(top, width=46, height=44, highlightthickness=0, background="#eff4f5")
        mark.create_arc(6, 4, 40, 40, start=0, extent=180, style="arc", outline=teal, width=4)
        for x in (7, 35):
            mark.create_line(x, 21, x, 31, width=4, fill=teal, capstyle="round")
            mark.create_line(x + (5 if x == 7 else -5), 22, x + (5 if x == 7 else -5), 35,
                             width=6, fill=dark, capstyle="round")
        mark.pack(side="left")
        tk.Label(top, text="Solo Pro Recovery", font=(family, 15, "bold"),
                 background="#eff4f5", foreground=dark).pack(side="left", padx=(8, 0))
        self.details = ttk.Button(top, text="Details & reports", style="Quiet.TButton", command=self.reports)
        self.details.pack(side="right")

        card = ttk.Frame(root, style="Card.TFrame", padding=(26, 23))
        card.grid(row=1, sticky="nsew", padx=24, pady=4)
        card.columnconfigure(0, weight=1)
        card.rowconfigure(3, weight=1)
        self.step = ttk.Label(card, style="Step.TLabel")
        self.step.grid(row=0, sticky="w")
        self.title = ttk.Label(card, style="Title.TLabel", wraplength=545)
        self.title.grid(row=1, sticky="ew", pady=(10, 12))
        self.body = ttk.Label(card, style="Text.TLabel", justify="left", wraplength=545)
        self.body.grid(row=2, sticky="ew")
        self.note = ttk.Label(card, style="Note.TLabel", wraplength=545, justify="left")
        self.note.grid(row=3, sticky="sew", pady=(20, 16))
        self.progress = ttk.Progressbar(card, mode="indeterminate", style="USB.Horizontal.TProgressbar")
        self.progress.grid(row=4, sticky="ew", pady=(4, 14))
        row = ttk.Frame(card, style="Card.TFrame")
        row.grid(row=5, sticky="ew")
        self.primary = ttk.Button(row, style="Action.TButton")
        self.primary.pack(side="left")
        self.other = ttk.Button(row, style="Quiet.TButton")
        self.other.pack(side="left", padx=(10, 0))
        self.footer = tk.Label(root, text="Reports stay on this computer. Nothing uploads automatically.",
                               font=(family, 10), background="#eff4f5", foreground=muted, anchor="w",
                               wraplength=540, justify="left")
        self.footer.grid(row=2, sticky="ew", padx=25, pady=(10, 18))

        def wrap(event):
            for label in (self.title, self.body, self.note, self.footer):
                label.configure(wraplength=max(280, event.width - 55))
        card.bind("<Configure>", wrap)
        root.protocol("WM_DELETE_WINDOW", self.close)
        if root.tk.call("tk", "windowingsystem") == "aqua":
            root.createcommand("::tk::mac::Quit", self.close)
        self.home()
        root.update_idletasks()
        root.minsize(min(root.winfo_screenwidth()-32, max(565, top.winfo_reqwidth()+50)),
                     min(root.winfo_screenheight()-80, max(470, root.winfo_reqheight())))
        preferred = max(665, top.winfo_reqwidth()+60, int(root.tk.call("tk", "scaling") * 450))
        root.geometry(f"{min(root.winfo_screenwidth()-32, preferred)}x"
                      f"{min(root.winfo_screenheight()-80, max(525, root.winfo_reqheight()+28))}")
        self.timer = root.after(60, self.process)

    def show(self, page, step, title, body, note, action=None, other=None):
        self.page = page
        self.step.configure(text=step)
        self.title.configure(text=title)
        self.body.configure(text=body)
        self.note.configure(text=note)
        for button, item in ((self.primary, action), (self.other, other)):
            button.pack_forget()
            if item:
                button.configure(text=item[0], command=item[1], state="normal")
                button.pack(side="left", padx=(0, 10))
        self.details.configure(state="disabled" if self.busy else "normal")
        if self.busy:
            self.progress.grid()
            self.progress.start(15)
        else:
            self.progress.stop()
            self.progress.grid_remove()
            if action:
                self.primary.focus_set()

    def home(self):
        self.match = None
        if self.previous:
            self.last = self.previous
            self.show("previous", "PREVIOUS ATTEMPT", "Check Bluetooth before anything else",
                      "An earlier repair attempt is on file. Do not repeat it on that pair.\n\n"
                      "Unplug, fold for 10 seconds, reopen and test pairing and sound. "
                      "You can still run a read-only USB check.",
                      "Open Details & reports for the saved result. Nothing will resume automatically.",
                      ("Test Bluetooth", self.bluetooth), ("Check only", self.check))
            return
        self.show("start", "BEATS SOLO PRO   /   A1881", "Check your headphones",
                  "For headphones that flash white, tap repeatedly and won’t pair.\n\n"
                  "1.  Charge them and unfold both cups.\n"
                  "2.  Connect one pair with a Lightning data cable.\n"
                  "3.  Close other headphone utilities.",
                  "The check is read-only. An experimental repair is available only for matching readings.",
                  ("Check headphones", self.check), ("USB diagnostics", self.diagnose))

    def check(self):
        self.start("check")

    def diagnose(self):
        self.start("diagnose")

    def review(self):
        if self.match and not self.previous and not self.attempted:
            self.start("repair", self.match[1])

    def start(self, mode, closed=False):
        if self.busy or self.stopping.is_set():
            return
        if mode == "repair":
            if (not self.match or self.match[0][0] != 1 or self.match[1] != closed or
                    self.attempted or self.previous):
                return
            self.previous = next((r for r in report_history()
                                  if r.attempted and r.path not in self.dismissed), None)
            if self.previous:
                self.home()
                return
            self.dialog_failed = False
        else:
            self.match = None
        self.busy = True
        title = {"check": "Checking your headphones", "repair": "Rechecking before repair",
                 "diagnose": "Collecting USB readings"}[mode]
        self.show("busy", "USB CONNECTION", title,
                  "Keep both cups open and the cable connected. The audio chip can take several tries to answer.",
                  "No change without your approval." if mode == "repair" else
                  "Read-only diagnostics · about 90 seconds" if mode == "diagnose" else
                  "Read-only check · up to 75 seconds")
        self.thread = threading.Thread(target=self.worker, args=(mode, closed))
        self.thread.start()

    def shutdown(self):
        # Ctrl+C or an unexpected mainloop exit can bypass the window's close
        # handler. Hold the session lock until the worker finishes its report.
        self.stopping.set()
        if self.thread is None or self.thread.ident is None:
            return
        # A second Ctrl+C must not interrupt join and release a live session.
        previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
        try:
            self.thread.join()
        finally:
            signal.signal(signal.SIGINT, previous)

    def worker(self, mode, closed):
        import queue
        report = Report(mode)

        def ask(selection, *, closed_hinge):
            reply = queue.Queue(maxsize=1)
            self.messages.put(("confirm", (selection, closed_hinge, reply)))
            while not self.stopping.is_set():
                try:
                    return reply.get(timeout=.1) and not self.stopping.is_set()
                except queue.Empty:
                    continue
            return False

        try:
            code = run(lambda text: self.messages.put(("log", text)),
                       ask if mode == "repair" else None,
                       diagnose=mode == "diagnose", report=report, closed_hinge=closed,
                       stopping=self.stopping)
        except Exception:
            # An exception after arming can hide an attempted write.
            possible = report.state in ATTEMPT_STATES
            report.attempted = possible
            code = 4 if possible else 3
            report.lines.extend([UNCERTAIN if possible else "Check interrupted. No change sent.", f"exit={code}"])
            report.checkpoint("uncertain" if possible else "no_write")
        self.messages.put(("done", (code, report)))

    def process(self):
        try:
            self.handle_messages()
        finally:
            self.timer = self.root.after(60, self.process)

    def handle_messages(self):
        while not self.messages.empty():
            kind, value = self.messages.get()
            if kind == "log":
                if "Skipping this round" in value:
                    self.note.configure(text="A reply was missed. Waiting for fresh readings…")
                elif value.startswith("Waiting nine seconds"):
                    self.title.configure(text="Checking the result")
                    self.note.configure(text="One request sent. Do not disconnect or repeat the repair.")
            elif kind == "confirm":
                selection, closed, reply = value
                accepted = False
                try:
                    if self.match == (selection, closed) and selection[0] == 1 and not self.attempted:
                        accepted = confirm_once(self.root, closed, selection == OBSERVED_SELECTION and not closed)
                        if accepted:
                            self.title.configure(text="Waiting for a fresh startup reply")
                            self.note.configure(text="Keep the cable connected until the result appears.")
                    else:
                        self.note.configure(text="The readings changed since the check. Stopping.")
                except KeyboardInterrupt:
                    accepted = False
                    self.stopping.set()
                    self.root.quit()
                except Exception:
                    # A broken dialog must release the waiting worker without consent.
                    accepted = False
                    self.dialog_failed = True
                finally:
                    reply.put(accepted)
            else:
                self.busy = False
                self.finish(*value)

    def finish(self, code, report):
        self.last, self.match = report, None
        self.footer.configure(text="Saved locally. Open Details & reports to review or share a copy."
                              if report.saved else "Report not saved. Copy it from Details & reports before closing.")
        check = ("Check again", self.check)
        details = ("Details & reports", self.reports)
        if report.attempted:
            self.attempted = True
            self.previous = report
            verified = report.state == "verified"
            self.show("result", "USB RESULT", "Setting cleared" if verified else "Outcome uncertain",
                      ("The saved update setting reads as cleared. Bluetooth still needs to be tested."
                       if verified else "A repair request may have taken effect. The full USB checks did not pass.") +
                      "\n\nUnplug, fold the cups for 10 seconds, reopen and try pairing. Test both ears.",
                      "Do not repeat the repair. You can record the results in this report.",
                      ("Test Bluetooth", self.bluetooth), ("Check only", self.check))
        elif report.guidance == "storage" or (report.mode == "repair" and not report.saved):
            self.show("storage", "NO CHANGE SENT", "Couldn’t save the repair record",
                      "Make sure your account has space and permission to save local reports.",
                      "A read-only check is still available.", check, details)
        elif report.guidance == "unsupported":
            self.show("unsupported", "NO CHANGE SENT", "This repair doesn’t apply",
                      "The model, firmware or saved update state did not match the supported problem.",
                      "Open the report to see which check stopped.", details, check)
        elif report.guidance == "setup":
            self.show("setup", "SETUP NEEDED", "Install the Python USB package",
                      "This copy of Python needs the hidapi package. Follow the setup instructions "
                      "in the README, then reopen this window with the same Python environment.",
                      "No headphones were accessed.", details)
        elif code == 1:
            self.show("connection", "NO CHANGE SENT", "Couldn’t reach the headphones",
                      "Use a Lightning data cable and connect one Solo Pro directly. Close other USB tools, "
                      "then check again.", "If that doesn’t help, open the report for setup and permission errors.",
                      check, details)
        elif report.mode == "diagnose":
            self.show("diagnosed", "READ-ONLY DIAGNOSTICS", "USB report ready" if code == 0 else "Partial USB report",
                      "You can review these readings or share a copy. Diagnostics cannot authorize a repair.",
                      "Keep both cups open for a separate check.", details, ("Check headphones", self.check))
        elif report.guidance == "folded":
            self.show("hinges", "CHECK THE CUPS", "Are both cups fully open?",
                      "Both chips repeatedly reported folded cups. If the cups are already open, "
                      "we can check that condition separately. A physical hinge fault may still prevent pairing.",
                      "Both options are read-only. If the cups are folded, unfold them and use the regular check.",
                      ("Yes, check again", lambda: self.start("check", True)), ("Regular check", self.check))
        elif code == 0:
            self.show("clear", "NO CHANGE SENT", "No update is pending",
                      "The setting this repair clears is already empty. There’s nothing to change.",
                      "If pairing still fails, the headphones may have a different problem.", details, check)
        elif code in (MATCH, POSSIBLE) and report.selection:
            if report.selection[0] != 1:
                self.show("diagnosis", "DIAGNOSIS ONLY", "This configuration needs more evidence",
                          "An unexpected update setting was found. We haven’t verified that the same firmware "
                          "will stay active after a restart on this configuration.",
                          "Guided repair is unavailable. You can share a copy of the report.", details, check)
            elif self.attempted or self.previous:
                self.show("protected", "READ-ONLY RESULT", "A previous attempt is on file",
                          "Do not repeat the repair on the same headphones. Use the saved report and test Bluetooth.",
                          "This app stores no device identifiers.", details,
                          ("Different pair…", self.different_pair) if not self.attempted else None)
            elif not report.saved:
                self.show("storage", "NO CHANGE SENT", "Report could not be saved",
                          "Check your disk space and folder permissions before continuing.",
                          "Copy this report before checking again.", details, check)
            else:
                self.match = (report.selection, report.closed_hinge)
                self.show("match", "READ-ONLY RESULT", "Possible repair found",
                          "A saved update setting may be preventing startup. Clearing it helped one pair reconnect."
                          + ("\n\nBoth chips still report folded cups. A hinge fault may remain."
                             if report.closed_hinge else ""),
                          "Experimental. A failed repair could leave the headphones unusable. Review the risks first.",
                          ("Review repair…", self.review), check)
        elif code == 5 and self.dialog_failed:
            self.show("canceled", "NO CHANGE SENT", "Couldn’t show the confirmation",
                      "The repair was canceled. No settings change was sent.",
                      "Close other dialogs and run a new read-only check.", check, details)
        elif code == 5:
            self.show("canceled", "NO CHANGE SENT", "Repair canceled",
                      "Approval was declined or the readings changed. The headphones were left alone.",
                      "Run a new read-only check before reviewing a repair.", check, details)
        else:
            self.show("inconclusive", "NO CHANGE SENT", "Couldn’t confirm the problem",
                      "Keep the cups open and the cable still. You can repeat the read-only check "
                      "or collect a longer diagnostic report.",
                      "Open Details & reports to see what stopped the check.", check,
                      ("USB diagnostics", self.diagnose))

    def different_pair(self):
        from tkinter import messagebox
        if self.attempted or not messagebox.askyesno("Different headphones?",
                "Only continue for another pair that has never had a repair attempt. "
                "Have you connected a different pair?", parent=self.root, default="no"):
            return
        self.dismissed.update(r.path for r in report_history() if r.attempted)
        self.previous = None
        self.check()

    def bluetooth(self):
        if self.previous and not self.busy:
            owner_checks(self.root, self.previous)
            self.last = self.previous
            self.footer.configure(text="Answers saved in the local report." if self.last.saved
                                  else "Couldn’t save answers. Copy the report before closing.")

    def reports(self):
        def deleted(item):
            if self.previous and item.path == self.previous.path:
                self.previous.path = None
                self.previous.saved = False
            if self.last == item:
                self.last = None
                self.footer.configure(text="Report deleted from this computer.")
        if not self.busy:
            reports_window(self.root, self.last, deleted)

    def close(self):
        if self.busy:
            self.note.configure(text="Wait for this check to finish before closing.")
        else:
            self.root.after_cancel(self.timer)
            self.root.destroy()


def gui():
    try:
        import tkinter as tk
    except ImportError:
        print("Tkinter is missing. Use --check in a terminal or Python with Tk support.")
        return 1
    try:
        root = tk.Tk()
    except tk.TclError:
        print("Cannot open a window. Use --check in a terminal.")
        return 1
    from tkinter import messagebox
    root.withdraw()
    while True:
        try:
            # An armed record in another live process must never be mistaken
            # for an interrupted attempt. Load history only once we own the lock.
            with session_lock():
                root.deiconify()
                ui = RecoveryWindow(root)
                try:
                    root.mainloop()
                except KeyboardInterrupt:
                    print("Interrupted. Keep the headphones connected until this tool exits. "
                          "Check the saved report before doing anything else.")
                    return 130
                finally:
                    ui.shutdown()
                return 0
        except SessionBusy as exc:
            if not messagebox.askretrycancel("Can't open Solo Pro Recovery", str(exc), parent=root):
                root.destroy()
                return 1


class ArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        # argparse normally exits with 2, reserved here for a matching check.
        self.print_usage(sys.stderr)
        self.exit(64, f"{self.prog}: error: {message}\n")


def main(argv=None):
    parser = ArgumentParser(description=NOTICE, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="read-only check (default)")
    mode.add_argument("--diagnose", action="store_true",
                      help="read-only USB diagnostics and local GitHub issue log")
    mode.add_argument("--gui", action="store_true", help="open the optional Tkinter window")
    mode.add_argument("--repair", action="store_true",
                      help="review the readings and confirm one experimental cleanup")
    parser.add_argument("--closed-hinge", action="store_true",
                        help="experimental check or repair when both cups are open but both chips report closed")
    parser.add_argument("--log", action="store_true",
                        help="also save a copy in the current folder. All runs save locally")
    args = parser.parse_args(argv)
    if args.closed_hinge and (args.diagnose or args.gui):
        parser.error("Use --closed-hinge with --check or --repair. The window checks the hinges automatically.")
    if args.gui:
        if args.log:
            parser.error("The window saves locally. Open Details & reports to copy a report.")
        return gui()
    try:
        with session_lock():
            return terminal(args)
    except SessionBusy as exc:
        print(exc)
        return 1


def terminal(args):
    print(NOTICE, flush=True)
    mode_name = "diagnose" if args.diagnose else ("repair" if args.repair else "check")
    report = Report(mode_name)
    if args.repair and not (sys.stdin.isatty() and sys.stdout.isatty()):
        note = "Repair requires an interactive terminal. No change sent."
        print(note)
        code = 5
        report.lines.extend([note, "exit=5"])
        report.checkpoint("no_write")
    else:
        if args.repair and any(old.attempted for old in report_history()):
            print("A previous attempt is on file. Do not repeat the repair on that pair.")
        code = run(lambda line: print(line, flush=True), prompt if args.repair else None,
                   diagnose=args.diagnose, report=report, closed_hinge=args.closed_hinge)
    if report.saved:
        if sys.platform == "win32":
            folder = r"%LOCALAPPDATA%\Solo Pro Recovery\Reports"
        elif sys.platform == "darwin":
            folder = "~/Library/Application Support/Solo Pro Recovery/Reports"
        else:
            base = "$XDG_STATE_HOME" if os.environ.get("XDG_STATE_HOME") else "~/.local/state"
            folder = base + "/Solo Pro Recovery/Reports"
        print(f"Local report saved in {folder} as {report.path.name}")
    elif not (args.log or args.diagnose):
        print(report.text())
    if args.log or args.diagnose:
        try:
            name = report.save()
            print(f"Saved {name} in the current folder. Review before attaching to a GitHub issue.")
        except OSError:
            print("Could not save the log. Copy the report below instead.")
            print(report.text())
    return code


if __name__ == "__main__":
    sys.exit(main())
