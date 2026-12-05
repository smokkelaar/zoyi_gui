#!/usr/bin/env python3
"""Reference and negative validation. Each decoder subprocess has a 30 s timeout.

Run: python plc_poc/test_decode_capture.py --decoder-dir ../hpgp-emis-rx
Optional: --report build/plc-decoder-validation.json
Reference files remain in the upstream MIT-licensed repository.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

import numpy as np
from scipy.signal import resample_poly

HERE = Path(__file__).resolve().parent
PARSER = argparse.ArgumentParser()
PARSER.add_argument("--decoder-dir", type=Path, default=HERE.parents[1] / "hpgp-emis-rx")
PARSER.add_argument("--report", type=Path)
OPTIONS, TEST_ARGS = PARSER.parse_known_args()
RESULTS = []
EV_NAME = "HPGP-EVCharge-SLAC-Marden2019_736_0.42945175.dat"
BEACON_NAME = "HPAV-Beacon-Devon2018_0_0.000000.dat"


class DecoderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.references = OPTIONS.decoder_dir.resolve() / "example-data"
        cls.ev = np.fromfile(cls.references / EV_NAME, dtype="<c8")
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def run_decoder(self, path, rate=75_000_000, expected="valid_header", highpass_hz=0):
        sidecar = self.root / "last-result.json"
        args = [sys.executable, str(HERE / "decode_capture.py"), "--input", str(path),
                "--sample-rate", str(rate), "--decoder-dir", str(OPTIONS.decoder_dir.resolve()),
                "--json", "--json-output", str(sidecar), "--highpass-hz", str(highpass_hz)]
        started = time.perf_counter()
        run = subprocess.run(args, capture_output=True, text=True, timeout=30)
        result = json.loads(run.stdout)
        RESULTS.append(dict(case=self.id(), process_seconds=time.perf_counter() - started,
                            exit_code=run.returncode, result=result))
        self.assertEqual(expected, result["status"], result)
        self.assertEqual(result, json.loads(sidecar.read_text(encoding="utf-8")))
        self.assertFalse(result["payload_decoded"])
        self.assertFalse(result["iso15118_decoded"])
        if expected == "valid_header":
            self.assertEqual(0, run.returncode)
            self.assertTrue(result["header_crc_ok"])
            self.assertEqual(128, len(result["header"]["frame_control_bits"]))
            self.assertEqual(hashlib.sha256(Path(path).read_bytes()).hexdigest(), result["input_sha256"])
        else:
            self.assertNotEqual(0, run.returncode)
            self.assertIsNot(result["header_crc_ok"], True)
            self.assertIsNone(result["header"])
        return result

    def write_real(self, name, samples):
        path = self.root / (name + ".f32")
        np.asarray(samples, dtype="<f4").tofile(path)
        return path

    def test_ev_reference_has_valid_sof_header(self):
        r = self.run_decoder(self.references / EV_NAME)
        self.assertEqual(1, r["header"]["delimiter_type"])
        self.assertEqual("0a", r["header"]["snid_hex"])
        self.assertEqual(337, r["header"]["fields"]["fl_av"])

    def test_beacon_reference_has_valid_header(self):
        r = self.run_decoder(self.references / BEACON_NAME)
        self.assertEqual(0, r["header"]["delimiter_type"])

    def test_real_waveform_path(self):
        r = self.run_decoder(self.write_real("real-ev", self.ev.real))
        self.assertEqual(1, r["header"]["delimiter_type"])
        self.assertEqual(337, r["header"]["fields"]["fl_av"])

    def test_real_waveform_with_cp_highpass(self):
        path = self.write_real("real-ev-highpass", self.ev.real)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        r = self.run_decoder(path, highpass_hz=1_800_000)
        self.assertEqual(337, r["header"]["fields"]["fl_av"])
        self.assertEqual(1_800_000, r["preprocessing"]["highpass_hz"])
        self.assertEqual(digest, hashlib.sha256(path.read_bytes()).hexdigest())

    def test_simulated_280_msps_resampling_path(self):
        # Upsampling a known recording tests software, NOT physical 280 MSa/s reception.
        r = self.run_decoder(self.write_real("simulated280", resample_poly(self.ev.real, 56, 15)), 280_000_000)
        self.assertEqual(337, r["header"]["fields"]["fl_av"])

    def test_noise_is_never_reported_as_valid_header(self):
        for seed in range(3):
            with self.subTest(seed=seed):
                noise = np.random.default_rng(seed).normal(size=len(self.ev))
                self.run_decoder(self.write_real(f"noise-{seed}", noise), expected="no_valid_header")

    def test_silence_rejected(self):
        self.run_decoder(self.write_real("silence", np.zeros(len(self.ev))), expected="invalid_input")

    def test_truncated_capture_rejected(self):
        self.run_decoder(self.write_real("truncated", self.ev.real[:10000]), expected="invalid_input")

    def test_corrupted_header_has_no_valid_crc(self):
        damaged = self.ev.real.copy()
        # Preserve the preamble, replace the frame control area with unrelated noise.
        damaged[5869 + 3456:5869 + 10794] = np.random.default_rng(42).normal(0, np.std(damaged), 7338)
        self.run_decoder(self.write_real("damaged-header", damaged), expected="no_valid_header")

    def test_nonfinite_rate_returns_machine_readable_error(self):
        self.run_decoder(self.write_real("bad-rate", self.ev.real), float("nan"), expected="invalid_input")


if __name__ == "__main__":
    program = unittest.main(argv=[sys.argv[0]] + TEST_ARGS, exit=False, verbosity=2)
    if OPTIONS.report:
        OPTIONS.report.parent.mkdir(parents=True, exist_ok=True)
        OPTIONS.report.write_text(json.dumps(dict(tests_run=program.result.testsRun,
            successful=program.result.wasSuccessful(), cases=RESULTS), indent=2, allow_nan=False) + "\n", encoding="utf-8")
    raise SystemExit(0 if program.result.wasSuccessful() else 1)
