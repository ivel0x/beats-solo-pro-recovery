#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["hidapi==0.16.0"]
# ///
"""Optional Python port for Beats Solo Pro A1881. REPAIR UNVERIFIED ON HEADPHONES.

The original successful repair used native macOS code. This independent
convenience script has only been tested offline by the maintainers. Read README.md first.
Run with --check (default), --diagnose, --gui or --repair. Requires Python 3.10+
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

NOTICE = ("Python repair — UNVERIFIED ON HEADPHONES.\n"
          "The one confirmed repair used the original native macOS program.")
RISK = ("Only proceed if pairing fails and the headphones tap repeatedly. "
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
READ_LIMIT = 1.85
DIAGNOSTIC_LIMIT = 5.0
PROBE_MS = (50, 25, 100)  # Version reads only. Never used to schedule cleanup.
TRACE_LABELS = {"controller": "controller_version", "open": "controller_hinge",
                "hinge": "audio_hinge", "version": "audio_version",
                "status": "update_status", "cleanup": "cleanup"}


class Stop(Exception):
    """A device, protocol, or timing prerequisite was not satisfied."""


class Report:
    """Collect tool messages and selected fields in memory, never stdin or raw HID data."""

    def __init__(self, mode):
        system = {"darwin": "macOS", "win32": "Windows", "linux": "Linux"}.get(sys.platform, "other")
        if sys.platform == "win32" and hasattr(sys, "getwindowsversion"):
            system += f" build {sys.getwindowsversion().build}"
        python = ".".join(map(str, sys.version_info[:3]))
        backend = "hidraw" if sys.platform.startswith("linux") else "hid"
        self.lines = ["Solo Pro A1881 | USB report v2",
                      f"mode={mode} platform={system} Python={python} backend={backend} expected_hidapi=0.16.0",
                      "Times are relative to session start. Durations are host round trips."]

    def save(self, directory="."):
        # Create a new file even if the user repeats the same test immediately.
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory,
                                         prefix="solo-pro-", suffix=".txt", delete=False) as output:
            output.write("\n".join(self.lines) + "\n")
            return os.path.basename(output.name)


def selection_text(selection):
    current, pending = selection
    return f"{current:02X} {pending:02X}"


def confirmation_phrase(selection, closed_hinge=False):
    if closed_hinge:
        return f"CUPS OPEN CLEAR {selection_text(selection)}"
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
        self.report = None
        self.start = self.sent = self.now()
        self.retries = 0
        self.closed_hinge = False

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

    def read(self, kind, *, timeout=READ_LIMIT, cue=None, target=None):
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
            raise Stop("Could not verify controller 1.9.12.")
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
            raise Stop("Audio firmware differs from 4A394.")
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
        zeros = ones = audio_missing = 0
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
                raise Stop("Audio firmware differs from 4A394.")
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
                    raise Stop("Update status differs. Leave the update state alone.")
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
                raise Stop("Requires current 00 or 01, pending 02-FE and the startup pattern.")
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
        expected = confirmation_phrase(self.selection, closed_hinge)
        if confirm(self.selection, closed_hinge=closed_hinge) != expected:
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


def run(log, confirm=None, *, on_match=None, diagnose=False, report=None, closed_hinge=False):
    if diagnose and (confirm is not None or closed_hinge):
        raise ValueError("Diagnostics cannot request a repair or use the closed hinge option.")

    def show(text):
        if report is not None:
            report.lines.append(text)
        log(text)

    session = None
    try:
        with usb_device() as (device, same):
            session = Session(device, same, show)
            session.report = report
            result = session.diagnose() if diagnose else session.run(confirm, closed_hinge=closed_hinge)
            if on_match and not diagnose and result in (MATCH, POSSIBLE):
                on_match(session.selection)
    except (Stop, OSError, ValueError, KeyboardInterrupt, AttributeError) as exc:
        if session and session.attempted:
            if isinstance(exc, Stop):
                show(str(exc))
            show(UNCERTAIN)
            result = 4
        else:
            if isinstance(exc, Stop):
                show(str(exc))
            elif isinstance(exc, KeyboardInterrupt):
                show("Canceled.")
            else:
                show("USB access failed. Check the cable, permissions and other USB applications.")
            result = 3 if session else 1
    if not session or not session.attempted:
        show("No settings change sent.")
    if report is not None:
        report.lines.append(f"exit={result}")
    return result


def prompt(selection, *, closed_hinge=False):
    print(RISK)
    try:
        if closed_hinge or selection != OBSERVED_SELECTION:
            answer = input(f"No verified recovery for {selection_text(selection)} with these hinge readings. "
                           "Type EXPERIMENTAL to continue, or Return to cancel > ")
            if answer != "EXPERIMENTAL":
                return ""
        return input(f"Type {confirmation_phrase(selection, closed_hinge)} to proceed once, or Return to cancel > ")
    except EOFError:
        return ""


def gui():
    # Tk stays on the main thread. Only the worker opens or talks to USB.
    import queue
    import threading
    import textwrap
    try:
        import tkinter as tk
        from tkinter import ttk, simpledialog, messagebox, filedialog
    except ImportError:
        print("Tkinter is missing. Use --check in a terminal or Python with Tk support.")
        return 1
    try:
        root = tk.Tk()
    except tk.TclError:
        print("Cannot open a window. Use --check in a terminal.")
        return 1
    root.title("Solo Pro recovery")
    root.minsize(660, 545)
    root.geometry("730x625")
    root.configure(background="#eff4f5")
    root.columnconfigure(0, weight=1)
    root.rowconfigure(4, weight=1)
    messages = queue.Queue()
    busy = False
    uncertain = False
    checked_match = None
    closed_option = tk.BooleanVar(master=root, value=False)
    last_report = None

    def label(row, text, size=12, bold=False, bg="#eff4f5", fg="#163548"):
        item = tk.Label(root, text=text, anchor="w", justify="left", fg=fg, bg=bg,
                        wraplength=540, font=("Helvetica", size, "bold" if bold else "normal"))
        item.grid(row=row, column=0, sticky="ew", padx=24, pady=6)
        return item

    label(0, "SOLO PRO    /    A1881      •      USB RECOVERY", 12, True).grid_configure(pady=(20, 0))
    label(1, NOTICE, 13, True, "#ffedc5", "#704000").configure(padx=12, pady=10)
    heading = label(2, "Ready to check", 22, True)
    label(3, "Keep both cups open. Start with Check headphones. If a check fails, "
             "Diagnose USB records hinge and firmware readings without changing settings.", 13)
    log = tk.Text(root, wrap="word", font=("Helvetica", 13), bg="#ffffff", fg="#193d4b",
                  padx=14, pady=12, height=9, width=58, state="disabled", relief="flat")
    log.grid(row=4, column=0, sticky="nsew", padx=24, pady=8)

    def option_changed():
        nonlocal checked_match
        checked_match = None
        repair.configure(state="disabled")
        heading.configure(text="Check headphones again" if last_report else "Ready to check")

    hinge_option = ttk.Checkbutton(root, variable=closed_option, command=option_changed,
                                   text="Both cups are open but report closed (experimental)")
    hinge_option.grid(row=5, column=0, sticky="w", padx=24, pady=(0, 8))
    progress = ttk.Progressbar(root, mode="indeterminate")
    progress.grid(row=6, column=0, sticky="ew", padx=24, pady=(0, 8))
    bar = tk.Frame(root, bg="#eff4f5")
    bar.grid(row=7, column=0, sticky="ew", padx=24, pady=(4, 20))
    check = ttk.Button(bar, text="Check headphones", command=lambda: start("check"))
    repair = ttk.Button(bar, text="Review repair…", state="disabled", command=lambda: start("repair"))
    diagnose = ttk.Button(bar, text="Diagnose USB", command=lambda: start("diagnose"))
    save = ttk.Button(bar, text="Save log…", state="disabled", command=lambda: save_log())
    check.pack(side="left")
    diagnose.pack(side="left", padx=8)
    save.pack(side="left")
    repair.pack(side="right")

    def show(text):
        log.configure(state="normal")
        log.insert("end", text + "\n")
        log.see("end")
        log.configure(state="disabled")

    def save_log():
        if busy or last_report is None:
            return
        directory = filedialog.askdirectory(parent=root, title="Choose a folder for the last USB log")
        if directory:
            try:
                name = last_report.save(directory)
                show(f"Saved {name} in the selected folder. Review it before sharing.")
            except OSError:
                show("Could not save the log. Choose a writable folder.")

    def request_confirmation(selection, *, closed_hinge):
        answer = queue.Queue()
        messages.put(("ask", (selection, closed_hinge, answer)))
        return answer.get()

    def worker(mode, closed_hinge):
        report = Report(mode)
        change = mode == "repair"
        try:
            code = run(lambda text: messages.put(("log", text)),
                       request_confirmation if change else None,
                       diagnose=mode == "diagnose", report=report, closed_hinge=closed_hinge,
                       on_match=lambda selection: messages.put(("match", (selection, closed_hinge))))
        except Exception:
            note = UNCERTAIN if change else "Check interrupted. No repair requested."
            messages.put(("log", note))
            code = 4 if change else 3
            report.lines.extend([note, f"exit={code}"])
        messages.put(("done", (mode, code, report)))

    def start(mode):
        nonlocal busy
        if busy or (mode == "repair" and (uncertain or repair.instate(["disabled"]))):
            return
        busy = True
        closed_hinge = mode != "diagnose" and closed_option.get()
        for button in (check, diagnose, save, repair, hinge_option):
            button.configure(state="disabled")
        heading.configure(text={"repair": "Checking before repair", "check": "Checking headphones",
                                "diagnose": "Collecting USB readings"}[mode])
        progress.start(12)
        threading.Thread(target=worker, args=(mode, closed_hinge)).start()

    def process():
        nonlocal busy, uncertain, checked_match, last_report
        while not messages.empty():
            kind, value = messages.get()
            if kind == "log":
                show(value)
            elif kind == "match":
                checked_match = value
            elif kind == "ask":
                selection, closed_hinge, reply = value
                answer = None
                try:
                    if (selection, closed_hinge) != checked_match:
                        show("The selection or hinge option changed since the window's check. Stopping.")
                        continue
                    if closed_hinge or selection != OBSERVED_SELECTION:
                        warning = (f"Selection {selection_text(selection)}. Our only confirmed recovery "
                                   "was 01 AE with the controller reporting open.")
                        if closed_hinge:
                            warning += "\n\n" + textwrap.fill(CLOSED_WARNING, 58)
                        if selection[0] == 0:
                            warning += f"\n\n{SLOT_ZERO_WARNING}"
                        if not messagebox.askokcancel(
                                "Experimental repair",
                                warning + "\n\nContinue to experimental repair confirmation?",
                                icon="warning", default="cancel", parent=root):
                            continue
                    answer = simpledialog.askstring("One experimental attempt",
                        NOTICE + "\n\n" + textwrap.fill(RISK, 58) +
                        f"\n\nType {confirmation_phrase(selection, closed_hinge)} to confirm.", parent=root)
                finally:
                    reply.put(answer)
            else:
                mode, value, last_report = value
                busy = False
                progress.stop()
                done = "Diagnostics complete" if mode == "diagnose" else "Checks complete"
                stopped = "Inconclusive readings" if mode == "diagnose" else "Check stopped"
                possible = "Potential match"
                if value == POSSIBLE and checked_match:
                    possible += " · " + selection_text(checked_match[0])
                heading.configure(text={0: done, 1: "Device unavailable",
                                        MATCH: "Exact match · 01 AE", 3: stopped,
                                        4: "Outcome uncertain", 5: "Canceled",
                                        POSSIBLE: possible}[value])
                check.configure(state="normal")
                diagnose.configure(state="normal")
                hinge_option.configure(state="normal")
                save.configure(state="normal")
                show("Save log… exports this run for a GitHub issue. Nothing is uploaded.")
                if value == 4:
                    uncertain = True
                if mode == "check" and value in (MATCH, POSSIBLE) and not uncertain:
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
    mode.add_argument("--diagnose", action="store_true",
                      help="read-only USB diagnostics and local GitHub issue log")
    mode.add_argument("--gui", action="store_true", help="open the optional Tkinter window")
    mode.add_argument("--repair", action="store_true",
                      help="confirm the selection and attempt one cleanup. "
                           "Only the original open 01 AE case skips the extra experimental prompt")
    parser.add_argument("--closed-hinge", action="store_true",
                        help="experimental check or repair when both cups are open but both chips report closed")
    parser.add_argument("--log", action="store_true",
                        help="save a new solo-pro-*.txt log in the current folder")
    args = parser.parse_args(argv)
    if args.closed_hinge and (args.diagnose or args.gui):
        parser.error("Use --closed-hinge with --check or --repair. In the window use the checkbox.")
    if args.gui:
        if args.log:
            parser.error("Use Save log in the window.")
        return gui()
    print(NOTICE, flush=True)
    mode_name = "diagnose" if args.diagnose else ("repair" if args.repair else "check")
    report = Report(mode_name) if args.log or args.diagnose else None
    if args.repair and not (sys.stdin.isatty() and sys.stdout.isatty()):
        note = "Repair requires an interactive terminal. No change sent."
        print(note)
        code = 5
        if report is not None:
            report.lines.extend([note, "exit=5"])
    else:
        code = run(lambda line: print(line, flush=True), prompt if args.repair else None,
                   diagnose=args.diagnose, report=report, closed_hinge=args.closed_hinge)
    if report is not None:
        try:
            name = report.save()
            print(f"Saved {name} in the current folder. Review before attaching to a GitHub issue.")
        except OSError:
            print("Could not save the log. Copy the report below instead.")
            print("\n".join(report.lines))
    return code


if __name__ == "__main__":
    sys.exit(main())
