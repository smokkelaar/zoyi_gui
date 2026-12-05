import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from batch_decode import metadata_for, summarize


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.path=self.root/"capture.f32";self.path.write_bytes(bytes(16))
    def tearDown(self):self.temp.cleanup()
    def test_collector_sidecar(self):
        self.path.with_suffix(".json").write_text(json.dumps({"samples":4,"sample_rate_hz":100e6}))
        meta,rate,sidecar=metadata_for(self.path);self.assertEqual(100e6,rate);self.assertTrue(sidecar.endswith("capture.json"))
    def test_gui_sidecar(self):
        Path(str(self.path)+".json").write_text(json.dumps({"samples":4,"sample_rate_hz":200e6,"schema":"zoyi-plc-capture-v1"}))
        meta,rate,sidecar=metadata_for(self.path);self.assertEqual(200e6,rate);self.assertTrue(sidecar.endswith(".f32.json"))
    def test_no_assumed_sample_rate(self):
        with self.assertRaises(ValueError):metadata_for(self.path)
        self.assertEqual(75e6,metadata_for(self.path,75e6)[1])
    def test_metadata_rate_wins_over_fallback(self):
        self.path.with_suffix(".json").write_text(json.dumps({"samples":4,"sample_rate_hz":100e6}))
        self.assertEqual(100e6,metadata_for(self.path,280e6)[1])
    def test_mismatched_length_rejected(self):
        self.path.with_suffix(".json").write_text(json.dumps({"samples":5,"sample_rate_hz":100e6}))
        with self.assertRaises(ValueError):metadata_for(self.path)
    def test_nonfinite_rate_rejected(self):
        with self.assertRaises(ValueError):metadata_for(self.path,float("nan"))
    def test_partial_float_rejected(self):
        self.path.write_bytes(bytes(15))
        with self.assertRaises(ValueError):metadata_for(self.path,100e6)
    def test_empty_summary_has_no_invented_rates(self):
        r={"captures":[]};summarize(r);self.assertEqual(0,r["summary"]["valid_headers"]);self.assertIsNone(r["summary"]["valid_headers_per_received_second"])
    def test_watchdog_retains_machine_readable_partial_report(self):
        output=self.root/"report.json"
        run=subprocess.run([sys.executable,str(Path(__file__).with_name("batch_decode.py")),str(self.path),
                            "--decoder-dir",str(self.root),"--output",str(output),"--max-seconds","0.001"],capture_output=True,timeout=10)
        self.assertEqual(124,run.returncode);r=json.loads(output.read_text());self.assertFalse(r["complete"]);self.assertTrue(r["watchdog_timeout"])


if __name__=="__main__":unittest.main(verbosity=2)
