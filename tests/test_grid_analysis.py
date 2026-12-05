"""Synthetic engineering signals exercise measured outcomes, not DSP internals."""
import json
import math
import unittest
import numpy as np
from net_scanner.grid_analysis import analyze, Quality


class GridAnalysisTests(unittest.TestCase):
    fs = 3276.8

    def capture(self, duration=20, carrier=50, am=0, fm=0, additive=0, frequency=3.5,
                drift=0, harmonics=0, noise=0, gain=100, offset=128):
        t = np.arange(round(self.fs*duration)) / self.fs
        phase = 2*np.pi*(carrier*t + drift*(t*t/(2*duration)-t/2))
        if fm:
            phase -= fm/frequency*np.cos(2*np.pi*frequency*t)
        x = offset + gain*(1+am*np.sin(2*np.pi*frequency*t))*np.sin(phase)
        x += additive*np.sin(2*np.pi*frequency*t)
        x += harmonics*np.sin(3*phase+.3)
        if noise:
            x += np.random.default_rng(42).normal(0,noise,len(t))
        return np.clip(np.round(x),0,255).astype(np.uint8)

    def run_signal(self, raw=None, **settings):
        return analyze(self.capture() if raw is None else raw, self.fs,
                       volts_per_code=1, timing_verified=True, **settings)

    def assert_peak(self, result, metric, hz, amplitude, relative=.06):
        self.assertTrue(result.valid, result.to_dict()['quality'])
        self.assertAlmostEqual(result.peak_hz[metric], hz, delta=.025)
        self.assertAlmostEqual(result.peak_amplitude[metric], amplitude, delta=amplitude*relative)

    def test_pure_quantized_50_hz(self):
        r=self.run_signal()
        self.assertTrue(r.valid)
        self.assertAlmostEqual(r.fundamental_hz,50,delta=.001)
        self.assertAlmostEqual(r.rms_volts,100/math.sqrt(2),delta=.1)
        self.assertLess(r.band_rms[0],.05)
        self.assertLess(r.band_rms[1],1.5)
        self.assertLess(r.band_rms[2],.05)

    def test_am(self):
        r=self.run_signal(self.capture(am=.02))
        self.assert_peak(r,0,3.5,2)
        self.assertAlmostEqual(r.band_rms[0],math.sqrt(2),delta=.06)

    def test_fm(self):
        r=self.run_signal(self.capture(fm=.03))
        self.assert_peak(r,1,3.5,30)
        self.assertAlmostEqual(r.band_rms[1],30/math.sqrt(2),delta=1)

    def test_additive_low_frequency(self):
        r=self.run_signal(self.capture(additive=2))
        self.assert_peak(r,2,3.5,2)
        self.assertAlmostEqual(r.band_rms[2],math.sqrt(2),delta=.06)

    def test_drifting_carrier_harmonics_quantization(self):
        r=self.run_signal(self.capture(drift=.4,harmonics=10,noise=.5))
        self.assertTrue(r.valid)
        self.assertLess(r.band_rms[0],.08)
        self.assertLess(r.band_rms[1],2)
        self.assertLess(r.band_rms[2],.08)

    def test_clipping_is_explicit(self):
        r=self.run_signal(self.capture(gain=180))
        self.assertTrue(r.flags & Quality.Clipped)
        self.assertGreater(r.clipped_fraction,.1)

    def test_low_and_wrong_carriers(self):
        self.assertFalse(self.run_signal(np.full(65536,128,np.uint8)).valid)
        for hz in (10,100):
            r=self.run_signal(self.capture(carrier=hz))
            self.assertFalse(r.valid)
            self.assertTrue(r.flags & Quality.CarrierMissing)

    def test_calibration_and_coupling(self):
        for options,flag in [({'calibrated':False},Quality.Uncalibrated),({'coupling':'AC'},Quality.AcCoupled)]:
            r=self.run_signal(self.capture(am=.02),**options)
            self.assertTrue(r.valid)
            self.assertTrue(r.flags & flag)
            self.assertTrue(np.all(np.isnan(r.spectra[2])))
            value=r.to_dict()
            self.assertIs(value['valid'],True)
            json.dumps(value,allow_nan=False)
            self.assertIsNone(value['band_rms'][2])

    def test_timing_and_continuity(self):
        r=analyze(self.capture(),self.fs,volts_per_code=1)
        self.assertTrue(r.flags & Quality.TimingUnverified)
        r=self.run_signal(continuous=False)
        self.assertFalse(r.valid)
        self.assertTrue(r.flags & Quality.Gap)
        self.assertEqual(r.samples,65536)

    def test_window_resolution(self):
        r=self.run_signal(self.capture(duration=2))
        self.assertFalse(r.valid)
        self.assertTrue(r.flags & Quality.ShortWindow)
        r=self.run_signal(self.capture(duration=10,am=.02))
        self.assertAlmostEqual(r.resolution_hz,.15,delta=.005)
        self.assertLess(r.bin_hz,r.resolution_hz)

    def test_slow_iberian_am_mode(self):
        r=self.run_signal(self.capture(duration=60,am=.01,frequency=.2))
        self.assert_peak(r,0,.2,1)
        self.assertAlmostEqual(r.resolution_hz,.025,delta=.001)

    def test_slow_iberian_fm_mode(self):
        r=self.run_signal(self.capture(duration=60,fm=.05,frequency=.63))
        self.assert_peak(r,1,.63,50)

    def test_mixed_off_bin_and_probe_ratio(self):
        raw=self.capture(carrier=49.85,am=.01,fm=.03,additive=2,frequency=3.37,offset=135)
        r=analyze(raw,self.fs,volts_per_code=2.5,channel=2,timing_verified=True)
        self.assert_peak(r,0,3.37,1)
        self.assert_peak(r,1,3.37,30)
        self.assert_peak(r,2,3.37,5)
        self.assertAlmostEqual(r.rms_volts,100/math.sqrt(2)*2.5,delta=.5)


if __name__ == '__main__':
    unittest.main()
