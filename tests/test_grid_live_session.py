"""NET serial ownership/restore and immutable rolling-snapshot checks. No USB."""
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from net_scanner.live_session import NetScope, listen_stop, main
from plc_poc.capture_session import SETTINGS


class FakeScope:
    def __init__(self):
        self.settings = {key: "1" for key in SETTINGS}
        self.settings["DEC:STAT"] = "1"
        self.settings.update({"TIM:SCAL": "0.001", "TRIG:SWE": "AUTO", "TRIG:MODE": "PULS",
            "TRIG:EDGE:SOUR": "CHAN1", "TRIG:EDGE:SLOP": "NEG", "TRIG:WHEN": "LESS",
            "ACQ:INT": "AUTO", "ACQ:ROLL": "0", "ACQ:MDEP": "262144",
            "CHAN1:COUP": "AC", "CHAN2:COUP": "DC", "CHAN2:PROB": "10", "CHAN2:SCAL": "5"})
        self.commands = []
        self.identity = "OpenOSC,ZT703S,0,0.23.4"
        self.seq = 5
        self.yinc = .1
        self.data = bytes(range(256)) * 256
        self.fail = None
        self.count = 65536
        self.cap_sequence = None

    def checked(self, cmd):
        self.commands.append(cmd)
        if self.fail == cmd:
            self.fail = None
            raise RuntimeError("Injected command failure")
        if " " in cmd:
            key, value = cmd.split(" ", 1)
            if key in self.settings:
                self.settings[key] = value

    def send(self, cmd):
        self.commands.append(cmd)

    def line(self, cmd):
        self.commands.append(cmd)
        if cmd == "*IDN?": return self.identity
        if cmd == "SYST:CAP?": return "DATA=WAVE;CAPTURE"
        if cmd == "TRIG:STAT?": return "RUN"
        if cmd == "SYST:ERR?": return "0,No error"
        if cmd == "WAV:SEQ?": return str(self.seq)
        if cmd == "WAV:PRE?": return f"0,0,{self.count},1,0.00030517578125,0,0,{self.yinc},0,127.5"
        if cmd == "WAV:CAP?":
            seq = self.seq if self.cap_sequence is None else self.cap_sequence
            return f"1,{seq},100000000,{self.count},16384,5,0,0,0,1"
        return self.settings.get(cmd.rstrip("?"), "NAN")

    def block(self, cmd):
        self.commands.append(cmd)
        if cmd != "WAV:DATA?": raise AssertionError("FRAM? refreshes rolling lease")
        return self.data


class NetLiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.scope = FakeScope()
        self.device = NetScope(self.scope, 2, self.temp.name)

    def test_preset_preserves_voltage_range_probe_and_restores_all_settings(self):
        before = self.scope.settings.copy()
        self.device.prepare()
        for field in ("PROB", "SCAL", "OFFS"):
            self.assertEqual(self.scope.settings["CHAN2:"+field], before["CHAN2:"+field])
        self.assertEqual(self.scope.settings["ACQ:MDEP"], "65536")
        self.device.restore()
        self.assertEqual(self.scope.settings, before)
        self.assertIn("RUN", self.scope.commands)
        self.assertEqual(self.scope.commands[-1], "DEC:STAT 1")
        self.assertTrue(self.device.restored)

    def test_wrong_device_does_not_change_any_setting(self):
        self.scope.identity = "Other,Instrument"
        with self.assertRaises(ValueError): self.device.prepare()
        self.assertEqual(self.scope.commands, ["*IDN?"])
        self.assertFalse(self.device.modified)

    def test_partial_preset_failure_can_restore_original_settings(self):
        before = self.scope.settings.copy()
        self.scope.fail = "CHAN1:DISP 0"
        with self.assertRaises(RuntimeError): self.device.prepare()
        self.device.restore()
        self.assertEqual(self.scope.settings, before)

    def test_raw_data_uses_one_snapshot_with_matching_timing(self):
        self.device.prepare()
        raw, ch, cap = self.device.capture()
        self.assertEqual(len(raw), 65536)
        self.assertEqual(cap["sequence"], 5)
        self.assertEqual(cap["scope_uptime_us"], 100000000)
        self.assertAlmostEqual(ch["sample_rate_hz"], 3276.8)
        self.assertNotIn("WAV:FRAM?", self.scope.commands)
        self.assertLess(self.scope.commands.index("WAV:DATA?"), self.scope.commands.index("WAV:CAP?"))

    def test_truncated_data_and_wrong_sequence_rejected(self):
        self.device.prepare()
        self.scope.data = self.scope.data[:-1]
        with self.assertRaises(ValueError): self.device.capture()
        self.scope.data += b"\x00"
        self.scope.cap_sequence = 6
        with self.assertRaises(ValueError): self.device.capture()

    def test_scale_change_cannot_mix_voltage_history(self):
        self.device.prepare()
        self.device.capture()
        self.scope.yinc *= 2
        with self.assertRaisesRegex(ValueError, "scale/sample rate changed"):
            self.device.capture()

    def test_parent_pipe_close_and_stop_request_set_event(self):
        for text in ("", "STOP\n"):
            stop = threading.Event()
            with patch("sys.stdin", io.StringIO(text)):
                listen_stop(stop)
            self.assertTrue(stop.is_set())

    def test_capture_error_in_main_still_restores_and_closes_port(self):
        calls = []
        class FakePort:
            def close(self): calls.append("port closed")
        class FailedDevice:
            restored = False
            def __init__(self, *args): pass
            def prepare(self): return "OpenOSC,ZT703S"
            def capture(self): raise OSError("USB disconnected")
            def restore(self): calls.append("restored"); self.restored = True
        class NoThread:
            def __init__(self, *args, **kwargs): pass
            def start(self): pass
        output = Path(self.temp.name) / "session"
        stream = io.StringIO()
        with patch("net_scanner.live_session.serial.Serial", return_value=FakePort()), \
             patch("net_scanner.live_session.NetScope", FailedDevice), \
             patch("net_scanner.live_session.threading.Thread", NoThread), patch("sys.stdout", stream):
            self.assertEqual(main(["--port", "FAKE", "--output-dir", str(output), "--duration", "2"]), 1)
        self.assertEqual(calls, ["restored", "port closed"])
        last = json.loads(stream.getvalue().splitlines()[-1])
        self.assertEqual(last["type"], "stopped")
        self.assertTrue(last["restored"])
        self.assertTrue(last["failed"])

    def test_capture_finishing_after_session_deadline_closes_cleanly(self):
        class NoThread:
            def __init__(self, *args, **kwargs): pass
            def start(self): pass
        output = Path(self.temp.name) / "deadline-session"
        stream = io.StringIO()
        # A capture starts at zero but completes after the two-second session.
        # Finalization must not move the logger clock back to the deadline.
        with patch("net_scanner.live_session.threading.Thread", NoThread), \
             patch("net_scanner.live_session.time.monotonic", side_effect=[0, 0, 0, 2.5, 3, 3]), \
             patch("sys.stdout", stream):
            self.assertEqual(main(["--demo", "--output-dir", str(output), "--duration", "2"]), 0)
        events = [json.loads(line) for line in stream.getvalue().splitlines()]
        self.assertFalse(any(e["type"] == "error" for e in events))
        self.assertEqual(events[-1]["type"], "stopped")
        self.assertFalse(events[-1]["failed"])
        self.assertTrue(events[-1]["summary"]["complete"])
        self.assertEqual(events[-1]["summary"]["rows"], 1)


if __name__ == "__main__":
    unittest.main()
