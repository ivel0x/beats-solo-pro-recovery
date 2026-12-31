"""Offline tests for the optional port. The window test skips if Tk is unavailable."""
import io
import struct
import sys
import tempfile
import time
import unittest
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from itertools import product
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import solo_pro as app


def crc(data):
    # Polynomial division, independent of the script's bit loop.
    remainder = int.from_bytes(data, "big") << 32
    while remainder.bit_length() > 32:
        remainder ^= 0x104C11DB7 << (remainder.bit_length() - 33)
    return (remainder ^ 0xFFFFFFFF).to_bytes(4, "little")


def response(command, seq, payload, status=0):
    frame = struct.pack("<2sHBHB", b"\xff\xb2", 12 + len(payload), seq, command+1, status) + payload
    return b"\x02" + frame + crc(frame)


class SimulatedHeadset:
    """Clock and scripted responses for the original case and refusal paths."""

    def __init__(self, fault="", lookup=0, pending=0xAE, current=1, reports_closed=False):
        self.fault = fault
        self.reports_closed = reports_closed
        self.lookup = lookup
        self.current = current
        self.pending = pending
        self.time = 0.0
        self.confirmed = False
        self.writes = []
        self.reads = []
        self.sequences = set()
        self.opens = self.audio_hinges = 0
        self.offsets = []
        self.versions = self.statuses = self.proofs = 0
        self.cue = None
        self.events = []
        self.session = app.Session(self, self.check_same, self.events.append, self)

    def perf_counter(self):
        return self.time

    def sleep(self, seconds):
        self.time += seconds
        if self.statuses == 2 and seconds <= .051 and self.fault == "late":
            self.time += .25
        if self.statuses == 2 and seconds > 1 and self.fault == "expired":
            self.time += 20  # Stall while waiting for the final startup signal.

    def check_same(self):
        if self.fault == "swap" and self.confirmed:
            raise app.Stop("Different device.")
        if self.fault == "disconnected" and self.writes:
            raise OSError()
        if self.time == self.cue:  # Last lookup, immediately after the fresh zero.
            self.time += self.lookup
            if self.fault == "stale ack":
                self.reads.append((0, response(0x1122, 0x6d, b"\xde")))

    def confirm(self, selection, *, closed_hinge=False):
        if self.versions != 2 or self.statuses != 1 or self.writes:
            raise AssertionError("Approval offered too early")
        if selection != (self.current, self.pending) or not 2 <= self.pending <= 254:
            raise AssertionError("Approval for the wrong value")
        self.confirmed = True
        self.sleep(45)
        if self.fault == "cancel":
            return "cancel"
        if closed_hinge:
            return f"CUPS OPEN CLEAR {self.current:02X} {self.pending:02X}"
        return f"CLEAR 00 {self.pending:02X}" if self.current == 0 else f"CLEAR {self.pending:02X}"

    def write(self, tx):
        if len(tx) != 64 or tx[:3] != bytes.fromhex("02 FF B2"):
            raise AssertionError("Bad report")
        n = tx[3]
        if crc(tx[1:n-3]) != tx[n-3:n+1] or any(tx[n+1:]):
            raise AssertionError("Bad checksum or padding")
        seq, command = struct.unpack_from("<BH", tx, 5)
        if seq in self.sequences:
            raise AssertionError("Reused sequence")
        self.sequences.add(seq)
        fault = self.fault
        delay = .005
        payload = tx[8:n-3]
        if command == 0x0128:
            data = bytes.fromhex("01 00 09 00 00 00 00 00 00 00 0c 00") + bytes(14)
            if fault == "controller" or (fault == "controller changed" and self.confirmed):
                data = bytes(26)
        elif command == 0x0432:
            self.opens += 1
            if (fault == "timeout" or (fault == "first missing" and self.opens == 1) or
                    (fault == "intermittent" and self.opens in (8, 14)) or
                    (fault == "controller missing at cue" and self.statuses == 2)):
                return 64
            if fault == "late hinge":
                delay = 2.15
            closed = (fault in ("folded", "folded responsive", "folded silent", "no audio") or
                      fault == "both stay closed" or (self.reports_closed and not self.writes) or
                      (fault == "closed once" and self.opens == 1) or
                      (fault == "closed after approval" and self.confirmed) or
                      (fault == "closed before cleanup" and self.statuses == 2) or
                      (fault == "closed during verification" and self.writes))
            if ((fault == "open after approval" and self.confirmed) or
                    (fault == "open at cue" and self.statuses == 2)):
                closed = False
            data = b"\x00" if closed else b"\x01"
        elif command == 0x1432:
            self.audio_hinges += 1
            if (fault in ("silent", "folded silent", "no audio") or
                    (fault == "intermittent" and self.opens in (4, 9, 13)) or
                    (fault == "audio missing at cue" and self.statuses == 2)):
                return 64
            if (self.writes or fault in ("healthy", "responsive", "folded responsive") or
                    (fault == "audio open at cue" and self.statuses == 2)):
                data = b"\x00" if fault in ("closed after", "both stay closed") else b"\x01"
            else:
                delay = .413
                self.cue = self.time + delay
                data = b"\x00"
        elif command == 0x1128:
            if fault == "no audio" or (fault == "intermittent" and self.opens in (1, 3)):
                return 64
            data = bytes.fromhex("28 00 c0 96 33 b3 95 37 04 00 b5 00") + bytes(12)
            if fault == "firmware" or (fault == "firmware changed" and self.confirmed):
                data = bytes(24)
            if self.writes:
                self.proofs += 1
                delay = .3 if fault == "slow" else .006
                switched = fault == "slot after" or (fault == "slot last" and self.proofs == 3)
                current = 1 - self.current if switched else self.current
                data += bytes((current, self.pending if fault == "unchanged" else 0xFF))
            else:
                self.versions += 1
                if self.cue is not None:
                    self.offsets.append(round((self.time - self.cue)*1000))
                    if fault == "selective" and self.offsets[-1] == 100:
                        return 64
                    delay = .070
                if fault == "healthy" or (fault == "cleared" and self.confirmed):
                    data += bytes((self.current, 0xFF))
                elif (fault == "early change" and self.versions == 2) or (
                        fault == "late change" and self.confirmed):
                    data += bytes((self.current, 0xB7 if self.pending == 0xAE else 0xFE))
                elif (fault == "early slot" and self.versions == 2) or (
                        fault == "changed current" and self.confirmed):
                    data += bytes((1 - self.current, self.pending))
                elif isinstance(fault, bytes):
                    data += fault
                else:
                    data += bytes((self.current, self.pending))
        elif command == 0x1122 and payload == b"\xde\x00":
            if fault == "intermittent" and self.opens in (6, 11):
                return 64
            self.statuses += 1
            data = bytearray(25)
            data[0], data[21] = 0xde, 0xff
            if isinstance(fault, int) and self.confirmed:
                data[fault] ^= 1
            if fault == "different status":
                data[3], data[21] = 0xAF, 0xFE
            if fault == "status timeout":
                return 64
            delay = .276
        elif command == 0x1122 and payload == b"\xde\x02":
            if not self.confirmed or self.versions != 3 or self.statuses != 2 or self.writes:
                raise AssertionError("Invalid write authorization")
            if abs(self.time - self.cue - .050) > .001:
                raise AssertionError("Missed cue")
            self.writes.append(tx)
            if fault in ("missing ack", "stale ack"):
                return 64
            if fault == "failed transfer":
                raise OSError()
            if fault == "short transfer":
                return 12
            data = b"\x00" if fault == "wrong echo" else b"\xde"
            delay = .274
        else:
            raise AssertionError("Unexpected command")
        self.reads.append((delay, response(command, seq, data)))
        return len(tx)

    def read(self, limit, timeout):
        if not self.reads:
            if timeout:
                self.sleep(timeout / 1000)
            return []
        delay, frame = self.reads.pop(0)
        self.sleep(delay)
        return list(frame)


class Protocol(unittest.TestCase):
    def test_known_reports(self):
        self.assertEqual(app.read_report("status", 0x6b),
                         bytes.fromhex("02 ff b2 0d 00 6b 22 11 de 00 a8 ce 23 7d").ljust(64, b"\0"))
        self.assertEqual(app.CLEAR_REPORT,
                         bytes.fromhex("02 ff b2 0d 00 6d 22 11 de 02 5f b9 4f c6").ljust(64, b"\0"))
        for name, seq in [("cleanup", 1), ("status", 0x6d), ("other", 1), ("status", 0)]:
            with self.assertRaises(app.Stop):
                app.read_report(name, seq)

    def test_reply(self):
        good = response(0x1122, 0x6d, b"\xde")
        for raw in [good, good[1:], good.ljust(64, b"\x00")]:
            self.assertEqual(app.parse_reply(raw, "cleanup", 0x6d), b"\xde")
        self.assertIsNone(app.parse_reply(response(0x1122, 4, b"\xde"), "cleanup", 0x6d))
        self.assertIsNone(app.parse_reply(b"\x03" + good[1:], "cleanup", 0x6d))
        bad = [b"\x02garbage", response(0x1122, 0x6d, b"\xde", 3), response(0x1128, 0x6d, b"\xde"),
               response(0x1122, 0x6d, b"\x00"), good[:-1] + bytes([good[-1]^1])]
        for raw in bad + [good[:n] for n in range(len(good))]:
            with self.assertRaises(app.Stop):
                app.parse_reply(raw, "cleanup", 0x6d)

    def test_descriptor(self):
        desc = bytes.fromhex("06 00 FF 09 01 A1 01 85 02 75 08 95 3F 81 02 91 02 C0")
        app.check_descriptor(desc)
        for raw in (b"", desc[:8], desc.replace(b"\x3f", b"\x40"), desc[:-3], b"\xb4"):
            with self.assertRaises(app.Stop):
                app.check_descriptor(raw)

    def test_device_match(self):
        item = dict(path=b"usb", vendor_id=0x290b, product_id=0x0800, bus_type=1,
                    product_string="Solo Pro", manufacturer_string="Beats Electronics",
                    usage_page=0xff00)
        hid = SimpleNamespace(HID_API_BUS_USB=1, enumerate=lambda v, p: [item])
        self.assertEqual(app.find_headset(hid), b"usb")
        other_usage = dict(item, usage_page=1)
        for rows in [[item, item.copy()], [item, other_usage], [other_usage, item]]:
            hid.enumerate = lambda v, p: rows
            self.assertEqual(app.find_headset(hid), b"usb")
        invalid_rows = [[], [item, dict(item, path=b"other")],
                        [item, dict(other_usage, path=b"other")],
                        [item, dict(item, product_string="Other")], [other_usage]]
        for invalid in invalid_rows + [[dict(item, **{key: None})] for key in item]:
            hid.enumerate = lambda v, p: invalid
            with self.assertRaises(app.Stop):
                app.find_headset(hid)


class Transport(unittest.TestCase):
    def test_backends(self):
        modules = {name: SimpleNamespace(version_str=lambda: "0.16.0")
                   for name in ("hid", "hidraw")}
        with patch.dict(sys.modules, modules):
            for platform, name in [("linux", "hidraw"), ("win32", "hid"), ("darwin", "hid")]:
                with patch.object(sys, "platform", platform):
                    self.assertIs(app.load_hid(), modules[name])
            with patch.object(sys, "platform", "linux"), patch.dict(sys.modules, hidraw=None):
                with self.assertRaises(app.Stop):
                    app.load_hid()  # Do not fall back to libusb.

    def test_nonblocking_required(self):
        hid = Mock()
        device = hid.device.return_value
        device.get_report_descriptor.return_value = bytes.fromhex("85 02 75 08 95 3F 81 02 91 02")
        device.set_nonblocking.return_value = -1
        with patch.object(app, "load_hid", return_value=hid), \
             patch.object(app, "session_lock", nullcontext), \
             patch.object(app, "find_headset", return_value=b"usb"):
            with self.assertRaisesRegex(app.Stop, "queued"):
                with app.usb_device():
                    self.fail("Opened with blocking reads")
        device.set_nonblocking.assert_called_once_with(1)
        device.write.assert_not_called()
        device.close.assert_called_once()

    def test_stray_reports(self):
        unit = SimulatedHeadset()
        # Even a valid reply with the next sequence is stale before the request.
        unit.reads.append((0, response(0x0432, 0x21, b"\x00")))
        self.assertEqual(unit.session.read("open")[0], b"\x01")
        unit.reads.extend([(.001, b"\x03other"), (.002, response(0x0432, 0x21, b"\x00")),
                           (.003, response(0x0432, 0x22, b"\x01"))])
        self.assertEqual(unit.session.receive("open", 0x22, unit.time + 1)[0], b"\x01")
        unit.reads.append((.001, b"\x02garbage"))
        with self.assertRaises(app.Stop):
            unit.session.receive("open", 0x23, unit.time + 1)

    def test_continuous_traffic_stops_before_send(self):
        unit = SimulatedHeadset()
        unit.reads = [(0, b"\x03other")] * 100
        with self.assertRaisesRegex(app.Stop, "queued"):
            unit.session.read("open")
        self.assertFalse(unit.sequences)


class Sessions(unittest.TestCase):
    def test_windows_clock(self):
        class WindowsHeadset(SimulatedHeadset):
            def monotonic(self):
                return int(self.time * 64) / 64  # 15.625 ms ticks on older Windows Python.

        for phase in range(8):
            for lookup in (0, .008, .019, .030):
                with self.subTest(phase=phase, lookup=lookup):
                    unit = WindowsHeadset(lookup=lookup)
                    unit.time = phase / 512
                    # The simulated write checks real elapsed time within 1 ms.
                    self.assertEqual(unit.session.run(unit.confirm), 0)
                    self.assertEqual(unit.writes, [app.CLEAR_REPORT])

    def test_slow_final_lookup(self):
        unit = SimulatedHeadset(lookup=.090)
        with self.assertRaisesRegex(app.Stop, "timing window"):
            unit.session.run(unit.confirm)
        self.assertFalse(unit.writes)

    def test_expired_status(self):
        unit = SimulatedHeadset("expired")
        with self.assertRaisesRegex(app.Stop, "status expired"):
            unit.session.run(unit.confirm)
        self.assertEqual(unit.statuses, 2)
        self.assertFalse(unit.writes)

    def test_read_only(self):
        for fault, outcome in [("", 2), ("healthy", 0)]:
            unit = SimulatedHeadset(fault)
            self.assertEqual(unit.session.run(), outcome)
            self.assertFalse(unit.writes)

    def test_confirmed(self):
        unit = SimulatedHeadset()
        self.assertEqual(unit.session.run(unit.confirm), 0)
        self.assertEqual(unit.proofs, 3)
        with self.assertRaises(app.Stop):
            unit.session.run(unit.confirm)
        self.assertEqual(unit.writes, [app.CLEAR_REPORT])

    def test_all_pending_values(self):
        for current, pending, repair in product(range(2), range(256), (False, True)):
            with self.subTest(current=current, pending=pending, repair=repair):
                unit = SimulatedHeadset(current=current, pending=pending)
                if pending in (0, 1):
                    with self.assertRaises(app.Stop):
                        unit.session.run(unit.confirm if repair else None)
                else:
                    result = unit.session.run(unit.confirm if repair else None)
                    if pending == 0xFF or repair:
                        self.assertEqual(result, 0)
                    else:
                        exact = (current, pending) == (1, 0xAE)
                        self.assertEqual(result, 2 if exact else 6)
                        self.assertIn("Matched the 01 AE" if exact else "Potential match",
                                      "\n".join(unit.events))
                approved = repair and 2 <= pending <= 254
                self.assertEqual(unit.confirmed, approved)
                self.assertEqual(unit.writes, [app.CLEAR_REPORT] if approved else [])
                if approved:
                    self.assertEqual(unit.proofs, 3)
                    self.assertIn(f"Three {current:02X} FF readings", "\n".join(unit.events))

    def test_selection_must_stay_the_same(self):
        for current, pending in [(0, 0x92), (0, 0xAE), (1, 0xAE), (1, 0xB7)]:
            for fault in ("early change", "early slot", "late change", "changed current", "cleared"):
                with self.subTest(current=current, pending=pending, fault=fault):
                    unit = SimulatedHeadset(fault, current=current, pending=pending)
                    with self.assertRaisesRegex(app.Stop, "Selection changed"):
                        unit.session.run(unit.confirm)
                    self.assertEqual(unit.confirmed, not fault.startswith("early"))
                    self.assertFalse(unit.writes)

    def test_verification_requires_original_slot(self):
        for current in (0, 1):
            for fault, proofs in [("slot after", 1), ("slot last", 3)]:
                with self.subTest(current=current, fault=fault):
                    unit = SimulatedHeadset(fault, current=current, pending=0x92)
                    self.assertEqual(unit.session.run(unit.confirm), 4)
                    self.assertEqual(unit.writes, [app.CLEAR_REPORT])
                    self.assertEqual(unit.proofs, proofs)
                    self.assertIn("Active slot changed", "\n".join(unit.events))
                    self.assertIn(app.UNCERTAIN, unit.events)

    def test_untested_value_requires_matching_approval(self):
        for current, pending, answers in [
                (1, 0xB7, ("CLEAR AE", "CLEAR b7", "CLEAR B7 ", "EXPERIMENTAL", None)),
                (0, 0x92, ("CLEAR 92", "CLEAR 01 92", "CLEAR 00 AE", "CLEAR 00 92 ", None)),
                (0, 0xAE, ("CLEAR AE", "CLEAR 00 ae"))]:
            for answer in answers:
                with self.subTest(current=current, pending=pending, answer=answer):
                    unit = SimulatedHeadset(current=current, pending=pending)
                    self.assertEqual(unit.session.run(lambda selection, **kwargs: answer), 5)
                    self.assertFalse(unit.writes)

    def test_status_diagnostics(self):
        unit = SimulatedHeadset("different status", pending=0xB7)
        with self.assertRaisesRegex(app.Stop, "status differs"):
            unit.session.run()
        text = "\n".join(unit.events)
        self.assertIn(" 21=FE (expected FF)", text)
        self.assertNotIn(" 3=", text)
        self.assertFalse(unit.writes)

    def test_no_changes(self):
        faults = ["healthy", "controller", "controller changed", "firmware", "firmware changed",
                  "folded", "silent", "responsive", "swap", "late", "status timeout",
                  "cancel", b"\x02\xae", b"\xff\x92", b"\x01\x00", b"\x01\x01",
                  0, 1, 2, *range(17, 25)]
        for fault in faults:
            with self.subTest(fault=fault):
                unit = SimulatedHeadset(fault)
                if fault in ("cancel", "healthy"):
                    self.assertEqual(unit.session.run(unit.confirm), 5 if fault == "cancel" else 0)
                else:
                    with self.assertRaises(app.Stop):
                        unit.session.run(unit.confirm)
                self.assertFalse(unit.writes)

    def test_no_retry(self):
        for fault in ["missing ack", "stale ack", "wrong echo", "failed transfer", "short transfer",
                      "slow", "unchanged", "closed after", "disconnected"]:
            with self.subTest(fault=fault):
                unit = SimulatedHeadset(fault)
                if fault == "disconnected":
                    with self.assertRaises(OSError):
                        unit.session.run(unit.confirm)
                else:
                    self.assertEqual(unit.session.run(unit.confirm), 4)
                self.assertEqual(unit.writes, [app.CLEAR_REPORT])


class Diagnostics(unittest.TestCase):
    def test_hinge_retries_are_for_check_timeouts_only(self):
        for fault, repair, count, message in [
                ("folded", False, 5, "Repair remains blocked"),
                ("timeout", False, 7, "Repair remains blocked"),
                ("late hinge", False, 7, "Repair remains blocked"),
                ("folded", True, 1, "reports closed"),
                ("first missing", True, 1, "timed out")]:
            with self.subTest(fault=fault, repair=repair):
                unit = SimulatedHeadset(fault)
                with self.assertRaisesRegex(app.Stop, message):
                    unit.session.run(unit.confirm if repair else None)
                self.assertEqual(unit.opens, count)
                self.assertEqual(unit.audio_hinges, 0 if repair else 4)
                self.assertEqual(unit.statuses, 0 if repair else 2)
                self.assertFalse(unit.writes)
                self.assertFalse(unit.confirmed)
        unit = SimulatedHeadset("first missing")
        self.assertEqual(unit.session.run(), app.MATCH)
        self.assertEqual(unit.opens, 4)
        self.assertFalse(unit.writes)

    def test_probe_schedule(self):
        unit = SimulatedHeadset("selective")
        unit.session.report = app.Report("diagnose")
        self.assertEqual(unit.session.diagnose(), 0)
        self.assertEqual(unit.offsets, [50, 25, 100]*3)
        self.assertEqual(unit.statuses, 3)
        self.assertFalse(unit.writes)
        self.assertIsNone(unit.session.selection)
        for line in ["50 ms target   3/3", "25 ms target   3/3", "100 ms target   0/3"]:
            self.assertIn(line, "\n".join(unit.events))
        self.assertIn("target_ms=100 after_zero_ms=100.00", "\n".join(unit.session.report.lines))

    def test_diagnostics_never_offer_repair(self):
        for fault, code, result in [
                ("timeout", 3, "Controller hinge timeout"), ("folded", 3, "12 closed"),
                ("late hinge", 0, "12 replies beyond 1.85 s"),
                ("silent", 0, "Audio hinge timeout"), ("healthy", 0, "No timed version"),
                ("no audio", 3, "No update status sample"),
                ("different status", 0, "21=FE (expected FF)"),
                ("early change", 0, "changed between readings"),
                ("status timeout", 0, "Update status replies 0/3"),
                ("firmware", 3, "differs"), ("controller", 3, "Could not verify")]:
            unit = SimulatedHeadset(fault)
            session_type = app.Session
            events = []
            matched = Mock()
            with self.subTest(fault=fault), \
                 patch.object(app, "usb_device", return_value=nullcontext((unit, unit.check_same))), \
                 patch.object(app, "Session", lambda d, same, log: session_type(d, same, log, d)):
                self.assertEqual(app.run(events.append, on_match=matched, diagnose=True), code)
                self.assertIn(result, "\n".join(events))
                self.assertFalse(unit.writes)
                self.assertLess(unit.time, 91)
                matched.assert_not_called()
                if fault in ("controller", "healthy", "silent", "no audio"):
                    self.assertFalse(unit.offsets)
                if fault in ("controller", "firmware", "no audio"):
                    self.assertEqual(unit.statuses, 0)
                else:
                    self.assertGreater(unit.statuses, 0)
        with self.assertRaises(ValueError):
            app.run(print, Mock(), diagnose=True)

    def test_closed_hinge_reports_observations_only(self):
        for fault, full in product(("folded", "folded responsive", "folded silent", "closed once"),
                                   (True, False)):
            with self.subTest(fault=fault, full=full):
                unit = SimulatedHeadset(fault)
                session_type = app.Session
                report = app.Report("diagnose" if full else "check")
                match = Mock()
                with patch.object(app, "usb_device", return_value=nullcontext((unit, unit.check_same))), \
                     patch.object(app, "Session", lambda d, same, log: session_type(d, same, log, d)):
                    code = app.run(unit.events.append, diagnose=full, report=report, on_match=match)
                self.assertEqual(code, 0 if full and fault == "closed once" else 3)
                match.assert_not_called()
                self.assertFalse(unit.writes)
                log = "\n".join(report.lines)
                self.assertIn("controller_hinge ok elapsed_ms=5.00 value=00", log)
                self.assertIn("audio_hinge", log)
                self.assertIn("current=01 pending=AE", log)
                self.assertIn("update_status ok", log)
                self.assertIn("21=FF", log)
                self.assertNotIn("Matched the 01 AE", log)
                self.assertNotIn("Potential match", log)
                self.assertNotIn("cleanup", log)
                if fault in ("folded responsive", "folded silent"):
                    self.assertIn("Direct version read", log)
                    self.assertIn("Direct status read", log)
                    self.assertNotIn("after_zero_ms=", log)

    def test_repair_stops_if_controller_closes(self):
        for fault in ("closed after approval", "closed before cleanup"):
            unit = SimulatedHeadset(fault)
            with self.assertRaisesRegex(app.Stop, "reports closed"):
                unit.session.run(unit.confirm)
            self.assertTrue(unit.confirmed)
            self.assertEqual(unit.audio_hinges, unit.opens - 1)
            self.assertFalse(unit.writes)
        unit = SimulatedHeadset("closed during verification")
        with self.assertRaisesRegex(app.Stop, "reports closed"):
            unit.session.run(unit.confirm)
        self.assertEqual(unit.writes, [app.CLEAR_REPORT])
        self.assertFalse(unit.proofs)

    def test_closed_hinge_uses_existing_selection_range(self):
        for current, pending, repair in product(range(2), range(256), (False, True)):
            with self.subTest(current=current, pending=pending, repair=repair):
                unit = SimulatedHeadset(current=current, pending=pending, reports_closed=True)
                confirm = unit.confirm if repair else None
                if pending in (0, 1):
                    with self.assertRaises(app.Stop):
                        unit.session.run(confirm, closed_hinge=True)
                else:
                    result = unit.session.run(confirm, closed_hinge=True)
                    self.assertEqual(result, 0 if pending == 255 or repair else app.POSSIBLE)
                approved = repair and 2 <= pending <= 254
                self.assertEqual(unit.confirmed, approved)
                self.assertEqual(unit.writes, [app.CLEAR_REPORT] if approved else [])
                self.assertNotIn("Matched the 01 AE", "\n".join(unit.events))

    def test_closed_hinge_requires_explicit_consistent_readings(self):
        for fault in ("timeout", "late hinge", "silent", "responsive", "early change",
                      "controller", "firmware", "early slot", "different status", "status timeout",
                      "firmware changed", "controller changed", "changed current", "late change", "swap",
                      "open after approval", "open at cue", "controller missing at cue", "audio open at cue",
                      "audio missing at cue", "expired", "late", *app.STATUS_FIELDS):
            with self.subTest(fault=fault):
                unit = SimulatedHeadset(fault, pending=0x0C, reports_closed=True)
                with self.assertRaises(app.Stop):
                    unit.session.run(unit.confirm, closed_hinge=True)
                self.assertFalse(unit.writes)
                if "cue" in str(fault):
                    self.assertTrue(unit.confirmed)
        for closed in (True, False):
            unit = SimulatedHeadset(pending=0x0C, reports_closed=closed)
            with self.assertRaises(app.Stop):
                unit.session.run(unit.confirm, closed_hinge=not closed)
            self.assertFalse(unit.confirmed)
            self.assertFalse(unit.writes)
        with self.assertRaises(ValueError):
            app.run(print, closed_hinge=True, diagnose=True)

    def test_closed_hinge_skips_incomplete_rounds(self):
        # First four rounds reproduce the Windows check. Later replies are simulated.
        for repair in (False, True):
            unit = SimulatedHeadset("intermittent", pending=0x0C, reports_closed=True)
            report = unit.session.report = app.Report("repair" if repair else "check")
            code = unit.session.run(unit.confirm if repair else None, closed_hinge=True)
            self.assertEqual(code, 0 if repair else app.POSSIBLE)
            self.assertEqual(unit.writes, [app.CLEAR_REPORT] if repair else [])
            self.assertEqual(unit.versions, 3 if repair else 2)
            self.assertEqual(unit.statuses, 2 if repair else 1)
            self.assertEqual(unit.opens, 19 if repair else 7)
            requests = [line.split()[2:4] for line in report.lines if line.startswith("+")]
            self.assertEqual(requests[11:13], [["audio_hinge", "timeout"], ["controller_hinge", "ok"]])
            for i, (name, outcome) in enumerate(requests):
                if outcome == "timeout":
                    self.assertEqual(requests[i+1][0], "controller_hinge")
                if name in ("update_status", "cleanup"):
                    self.assertEqual(requests[i-2:i], [["controller_hinge", "ok"], ["audio_hinge", "ok"]])
            self.assertTrue(all(offset == 50 for offset in unit.offsets))

    def test_closed_hinge_timeouts_are_bounded(self):
        unit = SimulatedHeadset("first missing", pending=0x0C, reports_closed=True)
        self.assertEqual(unit.session.run(closed_hinge=True), app.POSSIBLE)
        self.assertEqual((unit.opens, unit.audio_hinges), (4, 3))
        for fault in ("timeout", "silent", "no audio", "status timeout",
                      "controller missing at cue", "audio missing at cue"):
            with self.subTest(fault=fault):
                unit = SimulatedHeadset(fault, pending=0x0C, reports_closed=True)
                unit.session.report = app.Report("repair")
                with self.assertRaises(app.Stop):
                    unit.session.run(unit.confirm, closed_hinge=True)
                self.assertFalse(unit.writes)
                self.assertEqual(unit.confirmed, "cue" in fault)
                self.assertGreater(sum(" timeout " in line for line in unit.session.report.lines), 1)
                self.assertLessEqual(unit.opens, 26 + (3 if unit.confirmed else 0))
                self.assertLess(unit.time, 80 if unit.confirmed else 76)

    def test_closed_hinge_confirmation_and_verification(self):
        for answer in ("CLEAR 0C", "CUPS OPEN CLEAR 00 0C", "CUPS OPEN CLEAR 01 AE", None):
            unit = SimulatedHeadset(pending=0x0C, reports_closed=True)
            self.assertEqual(unit.session.run(lambda *a, **kw: answer, closed_hinge=True), 5)
            self.assertFalse(unit.writes)
        for fault in ("both stay closed", "closed after", "slow", "slot last", "unchanged",
                      "missing ack", "failed transfer", "wrong echo"):
            with self.subTest(fault=fault):
                unit = SimulatedHeadset(fault, pending=0x0C, reports_closed=True)
                self.assertEqual(unit.session.run(unit.confirm, closed_hinge=True), 4)
                self.assertEqual(unit.writes, [app.CLEAR_REPORT])
                text = "\n".join(unit.events)
                self.assertIn(app.UNCERTAIN, text)
                self.assertNotIn(app.VERIFIED, text)
                if fault in ("both stay closed", "closed after", "slow"):
                    self.assertEqual(unit.proofs, 3)
                    self.assertIn("Three 01 FF readings", text)
                with self.assertRaises(app.Stop):
                    unit.session.run(unit.confirm, closed_hinge=True)
                self.assertEqual(len(unit.writes), 1)

    def test_log_output_and_privacy(self):
        with tempfile.TemporaryDirectory() as folder:
            for mode, code in [("diagnose", 0), ("check", 6), ("repair", 0)]:
                unit = SimulatedHeadset(current=0, pending=0x92)
                report = app.Report(mode)
                session_type = app.Session
                with patch.object(app, "usb_device", return_value=nullcontext((unit, unit.check_same))), \
                     patch.object(app, "Session", lambda d, same, log: session_type(d, same, log, d)):
                    self.assertEqual(app.run(unit.events.append, unit.confirm if mode=="repair" else None,
                                             diagnose=mode=="diagnose", report=report), code)
                name = report.save(folder)
                text = (Path(folder) / name).read_text(encoding="utf-8")
                self.assertIn("mode=" + mode, text)
                self.assertIn("exit=" + str(code), text)
                self.assertIn("current=00 pending=92", text)
                self.assertIn("controller_hinge ok elapsed_ms=5.00 value=01", text)
                self.assertNotIn("CLEAR", text)
                self.assertNotIn(folder, text)
                self.assertEqual("cleanup ack" in text, mode=="repair")
                self.assertEqual(len(unit.writes), int(mode=="repair"))
            self.assertEqual(len(list(Path(folder).glob("solo-pro-*.txt"))), 3)

    def test_cli_diagnostic_always_saves_even_if_open_fails(self):
        for args, count in [(["--check"], 0), (["--log"], 1), (["--diagnose"], 1)]:
            with self.subTest(args=args), redirect_stdout(io.StringIO()) as captured, \
                 patch.object(app, "usb_device", side_effect=OSError("private-device-path")), \
                 patch.object(app.Report, "save", side_effect=PermissionError()):
                self.assertEqual(app.main(args), 1)
                self.assertEqual(captured.getvalue().count("USB report v2"), count)
                self.assertNotIn("private-device-path", captured.getvalue())


class CommandLine(unittest.TestCase):
    def test_closed_hinge_commands(self):
        for args, code, answers in [
                (["--closed-hinge"], 6, []),
                (["--check", "--closed-hinge"], 6, []),
                (["--repair"], 3, []),
                (["--repair", "--closed-hinge"], 5, ["CLEAR 0C"]),
                (["--repair", "--closed-hinge"], 5, ["EXPERIMENTAL", "CLEAR 0C"]),
                (["--repair", "--closed-hinge"], 4, ["EXPERIMENTAL", "CUPS OPEN CLEAR 01 0C"])]:
            unit = SimulatedHeadset("both stay closed", pending=0x0C)
            terminal = io.StringIO()
            terminal.isatty = lambda: True
            session_type = app.Session

            def answer(question):
                if question.startswith("Type CUPS OPEN CLEAR"):
                    unit.confirmed = True
                return answers.pop(0)

            with self.subTest(args=args, code=code), patch.object(sys, "stdin", terminal), \
                 redirect_stdout(terminal), patch("builtins.input", side_effect=answer), \
                 patch.object(app, "usb_device", return_value=nullcontext((unit, unit.check_same))), \
                 patch.object(app, "Session", lambda d, same, log: session_type(d, same, log, d)):
                self.assertEqual(app.main(args), code)
                self.assertFalse(answers)
                self.assertEqual(len(unit.writes), int(code == 4))

    def test_closed_hinge_always_requires_extra_consent(self):
        for pair in [(1, 0xAE), (1, 0x0C), (0, 0x92)]:
            expected = f"CUPS OPEN CLEAR {pair[0]:02X} {pair[1]:02X}"
            with redirect_stdout(io.StringIO()), patch("builtins.input", side_effect=["EXPERIMENTAL", expected]) as ask:
                self.assertEqual(app.prompt(pair, closed_hinge=True), expected)
                self.assertIn("EXPERIMENTAL", ask.call_args_list[0].args[0])
                self.assertIn(expected, ask.call_args_list[1].args[0])

    def test_dynamic_prompt(self):
        for selection, answers, expected in [
                ((1, 0xAE), ["CLEAR AE"], "CLEAR AE"),
                ((1, 0xB7), ["CLEAR B7"], ""),
                ((1, 0xB7), ["EXPERIMENTAL", "CLEAR B7"], "CLEAR B7"),
                ((1, 2), ["EXPERIMENTAL", "CLEAR 02"], "CLEAR 02"),
                ((0, 0xAE), ["CLEAR 00 AE"], ""),
                ((0, 0x92), ["CLEAR 00 92"], ""),
                ((0, 0x92), ["EXPERIMENTAL", "CLEAR 00 92"], "CLEAR 00 92")]:
            with self.subTest(answers=answers), redirect_stdout(io.StringIO()), \
                 patch("builtins.input", side_effect=answers) as ask:
                self.assertEqual(app.prompt(selection), expected)
                if expected:
                    self.assertIn(expected, ask.call_args.args[0])
                self.assertEqual(ask.call_count, len(answers))

    def test_usage_and_help(self):
        for args, code in [(["--chekc"], 64), (["--repair", "--check"], 64),
                           (["--diagnose", "--closed-hinge"], 64), (["--gui", "--closed-hinge"], 64),
                           (["--diagnose", "--repair"], 64), (["--gui", "--log"], 64),
                           (["--rep"], 64), (["--help"], 0)]:
            with self.subTest(args=args), patch.object(app, "usb_device") as usb:
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()), \
                     self.assertRaises(SystemExit) as result:
                    app.main(args)
                self.assertEqual(result.exception.code, code)
                usb.assert_not_called()

    def test_noninteractive_repair(self):
        with patch.object(app, "usb_device") as usb, redirect_stdout(io.StringIO()):
            self.assertEqual(app.main(["--repair"]), 5)
            usb.assert_not_called()

    def test_results(self):
        for args, fault, code in [([], "", 2), (["--check"], "healthy", 0),
                                  (["--check"], b"\x01\xb7", 6),
                                  (["--check"], b"\x00\x92", 6),
                                  (["--check"], "controller", 3), (["--repair"], "cancel", 5),
                                  (["--repair"], "missing ack", 4), (["--repair"], "", 0)]:
            unit = SimulatedHeadset(fault)
            terminal = io.StringIO()
            terminal.isatty = lambda: True
            with self.subTest(args=args, fault=fault), patch.object(sys, "stdin", terminal), \
                 redirect_stdout(terminal), patch.object(app, "prompt", unit.confirm), \
                 patch.object(app, "usb_device", return_value=nullcontext((unit, unit.check_same))), \
                 patch.object(app, "Session", return_value=unit.session):
                self.assertEqual(app.main(args), code)
                self.assertEqual(len(unit.writes), int(args == ["--repair"] and code in (0, 4)))
        with patch.object(app, "usb_device", side_effect=app.Stop()), redirect_stdout(io.StringIO()):
            self.assertEqual(app.main(["--check"]), 1)


class Window(unittest.TestCase):
    def setUp(self):
        try:
            import tkinter as tk
        except ImportError:
            self.skipTest("Tkinter unavailable")
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("No display available")
        root.withdraw()
        self.addCleanup(root.destroy)
        self.root = root

    def finish(self, check):
        deadline = time.perf_counter() + 3
        while check.instate(["disabled"]):
            self.assertLess(time.perf_counter(), deadline, "Window did not finish")
            self.root.update()
            time.sleep(.005)

    def test_closed_hinge_checkbox(self):
        import tkinter as tk
        from tkinter import messagebox, simpledialog, ttk, filedialog
        root = self.root
        session_type = app.Session
        units = iter([SimulatedHeadset(fault, pending=0x0C, reports_closed=True) for fault in (
            "both stay closed", "both stay closed", "intermittent", "intermittent",
            "both stay closed", "both stay closed")])
        active = None

        def next_device():
            nonlocal active
            active = next(units)
            return nullcontext((active, active.check_same))

        def confirm(title, question, parent):
            self.assertIn("CUPS OPEN CLEAR 01 0C", question)
            return active.confirm((1, 0x0C), closed_hinge=True)

        def exercise_window():
            option = next(w for w in root.winfo_children() if isinstance(w, ttk.Checkbutton))
            bar = next(w for w in root.winfo_children() if isinstance(w, tk.Frame))
            check, repair, diagnose, save = [w for w in bar.winfo_children() if isinstance(w, ttk.Button)]
            self.assertTrue(option.instate(["!selected"]))
            check.invoke()
            self.finish(check)
            self.assertTrue(repair.instate(["disabled"]))
            option.invoke()
            diagnose.invoke()
            self.finish(check)
            self.assertTrue(repair.instate(["disabled"]))
            self.assertFalse(active.writes)

            check.invoke()
            self.assertTrue(option.instate(["disabled"]))
            self.finish(check)
            self.assertEqual(active.opens, 7)
            self.assertTrue(any(w.cget("text") == "Potential match · 01 0C"
                                for w in root.winfo_children() if isinstance(w, tk.Label)))
            self.assertTrue(repair.instate(["!disabled"]))
            self.assertFalse(active.writes)
            option.invoke()
            option.invoke()
            self.assertTrue(repair.instate(["disabled"]))
            check.invoke()
            self.finish(check)
            self.assertTrue(repair.instate(["!disabled"]))
            consent.assert_not_called()
            repair.invoke()
            self.finish(check)
            self.assertIn("physically unfolded", consent.call_args.args[1])
            self.assertEqual(consent.call_args.kwargs["default"], "cancel")
            typed.assert_called_once()
            self.assertEqual(active.writes, [app.CLEAR_REPORT])
            self.assertTrue(repair.instate(["disabled"]))
            save.invoke()
            report, = Path(folder).glob("solo-pro-*.txt")
            contents = report.read_text(encoding="utf-8")
            for phrase in ("mode=repair", "Experimental hinge check", "current=01 pending=0C",
                           "Three 01 FF readings", "Do not repeat", "exit=4"):
                self.assertIn(phrase, contents)
            self.assertNotIn("CUPS OPEN CLEAR", contents)
            self.assertEqual(contents.count(" cleanup ack "), 1)
            check.invoke()
            self.finish(check)
            self.assertTrue(repair.instate(["disabled"]))

        with (tempfile.TemporaryDirectory() as folder,
              patch.object(filedialog, "askdirectory", return_value=folder),
              patch.object(tk, "Tk", return_value=root),
              patch.object(root, "mainloop", exercise_window),
              patch.object(app, "usb_device", next_device),
              patch.object(app, "Session", lambda d, same, log: session_type(d, same, log, d)),
              patch.object(messagebox, "askokcancel", return_value=True) as consent,
              patch.object(simpledialog, "askstring", side_effect=confirm) as typed):
            self.assertEqual(app.gui(), 0)

    def test_review_close_and_uncertain_result(self):
        import tkinter as tk
        from tkinter import messagebox, simpledialog, ttk, filedialog
        root = self.root

        # Exercise the real worker, checks, queue and consent logic with fake USB.
        units = iter([SimulatedHeadset(), SimulatedHeadset("folded"), SimulatedHeadset("folded"),
                      SimulatedHeadset(), SimulatedHeadset("cancel"),
                      SimulatedHeadset(pending=0xB7), SimulatedHeadset(pending=0xFE),
                      SimulatedHeadset(current=0, pending=0x92), SimulatedHeadset(pending=0x92),
                      SimulatedHeadset(pending=0xB7), SimulatedHeadset(pending=0xB7),
                      SimulatedHeadset(current=0, pending=0x92),
                      SimulatedHeadset("missing ack", current=0, pending=0x92),
                      SimulatedHeadset()])
        active = None
        session_type = app.Session

        def next_device():
            nonlocal active
            active = next(units)
            return nullcontext((active, active.check_same))

        def confirm(title, question, parent):
            if "CLEAR AE" in question:
                return active.confirm((1, 0xAE))
            if "CLEAR 00 92" in question:
                return active.confirm((0, 0x92))
            return None

        def exercise_window():
            bar = next(w for w in root.winfo_children() if isinstance(w, tk.Frame))
            check, repair, diagnose, save = [w for w in bar.winfo_children() if isinstance(w, ttk.Button)]
            log = next(w for w in root.winfo_children() if isinstance(w, tk.Text))

            def finish():
                self.finish(check)

            self.assertTrue(repair.instate(["disabled"]))
            self.assertTrue(save.instate(["disabled"]))
            check.invoke()
            finish()
            self.assertTrue(repair.instate(["!disabled"]))
            diagnose.invoke()
            self.assertTrue(save.instate(["disabled"]))
            finish()
            self.assertTrue(repair.instate(["disabled"]))
            self.assertFalse(active.writes)
            save.invoke()
            report, = Path(folder).glob("solo-pro-*.txt")
            contents = report.read_text(encoding="utf-8")
            self.assertIn("mode=diagnose", contents)
            self.assertIn("12 closed", contents)
            self.assertIn("current=01 pending=AE", contents)
            self.assertIn("Update status replies 3/3", contents)
            self.assertNotIn("Matched the 01 AE", contents)
            self.assertNotIn(folder, contents)
            check.invoke()
            finish()
            self.assertTrue(repair.instate(["disabled"]))
            self.assertEqual(active.statuses, 2)
            self.assertFalse(active.writes)
            # The original case goes straight to the value-specific prompt.
            check.invoke()
            finish()
            repair.invoke()
            finish()
            consent.assert_not_called()
            typed.assert_called_once()
            self.assertIn("CLEAR AE", typed.call_args.args[1])
            self.assertFalse(active.writes)
            typed.reset_mock()

            # Changing either byte between the window's check and review cancels.
            for _ in range(2):
                check.invoke()
                finish()
                self.assertTrue(repair.instate(["!disabled"]))
                repair.invoke()
                finish()
                self.assertIn("changed since", log.get("1.0", "end"))
                consent.assert_not_called()
                typed.assert_not_called()
                self.assertFalse(active.writes)

            # Declining experimental consent skips the typed confirmation.
            check.invoke()
            finish()
            repair.invoke()
            finish()
            self.assertEqual(consent.call_count, 1)
            self.assertIn("01 B7", consent.call_args.args[1])
            self.assertNotIn(app.SLOT_ZERO_WARNING, consent.call_args.args[1])
            typed.assert_not_called()
            self.assertFalse(active.writes)

            check.invoke()
            finish()
            repair.invoke()
            commands = [root.protocol("WM_DELETE_WINDOW")]
            if root.tk.call("tk", "windowingsystem") == "aqua":
                commands.append("::tk::mac::Quit")
            for command in commands:
                root.tk.call(command)
            finish()
            text = log.get("1.0", "end")
            self.assertEqual(text.count("Wait for this check"), len(commands))
            self.assertIn(app.UNCERTAIN, text)
            self.assertIn("Three 00 FF readings", text)
            self.assertIn("00 92", consent.call_args.args[1])
            self.assertIn(app.SLOT_ZERO_WARNING, consent.call_args.args[1])
            self.assertEqual(consent.call_args.kwargs["default"], "cancel")
            self.assertIn("CLEAR 00 92", typed.call_args.args[1])
            self.assertEqual(active.writes, [app.CLEAR_REPORT])
            typed.assert_called_once()
            check.invoke()
            finish()
            self.assertTrue(repair.instate(["disabled"]))

        with (tempfile.TemporaryDirectory() as folder,
              patch.object(filedialog, "askdirectory", return_value=folder),
              patch.object(tk, "Tk", return_value=root),
              patch.object(root, "mainloop", exercise_window),
              patch.object(app, "usb_device", next_device),
              patch.object(app, "Session", lambda d, same, log: session_type(d, same, log, d)),
              patch.object(messagebox, "askokcancel", side_effect=[False, True]) as consent,
              patch.object(simpledialog, "askstring", side_effect=confirm) as typed):
            self.assertEqual(app.gui(), 0)


if __name__ == "__main__":
    unittest.main()
