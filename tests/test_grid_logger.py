import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest
import numpy as np
from net_scanner.day_logger import GridDayLogger
from net_scanner.grid_analysis import GridResult, Quality


def result(end_s, sequence=None, **changes):
    r=GridResult(valid=True, sequence=int(end_s) if sequence is None else sequence,
                 timestamp_us=round((end_s-20)*1e6), samples=65536, sample_rate_hz=3276.8,
                 duration_seconds=19.96, resolution_hz=.0752, volts_per_code=1,
                 rms_volts=230, fundamental_hz=50,
                 band_rms=np.array([1.4,21.2,1.4]),peak_hz=np.array([3.5]*3),
                 peak_amplitude=np.array([2,30,2]),noise_floor=np.array([.01,.2,.01]),
                 spectra=np.zeros((3,256)))
    for key,value in changes.items():
        setattr(r,key,value)
    return r


class GridLoggerTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.path=Path(self.temp.name)
        self.logger=None

    def tearDown(self):
        if self.logger and not self.logger.closed:
            self.logger.close()
        self.temp.cleanup()

    def make(self, **kw):
        self.logger=GridDayLogger(self.path,start_utc=datetime(2026,12,5,12,0,tzinfo=timezone.utc),**kw)
        return self.logger

    def rows(self):
        with (self.path/'measurements.csv').open() as stream:
            return list(csv.DictReader(stream))

    def test_complete_day_bounded_4320_rows_and_overlap_coverage(self):
        log=self.make(save_spectra=False)
        # 43,191 overlapping 20-second observations; no wall-clock waiting.
        for elapsed in range(20,86401,2):
            self.assertTrue(log.record(result(elapsed),elapsed))
            if elapsed % 20 == 0:
                emitted=log.drain_rows()
                self.assertEqual(len(emitted),1)
                self.assertTrue(emitted[0]['valid'])
        log.close(86400,'duration_complete')
        rows=self.rows()
        self.assertEqual(len(rows),4320)
        self.assertEqual(float(rows[-1]['elapsed_s']),86400)
        self.assertEqual(rows[-1]['utc'],'2026-12-06T12:00:00.000+00:00')
        self.assertAlmostEqual(log.summary()['covered_s'],86400)
        self.assertAlmostEqual(log.summary()['coverage_pct'],100)
        self.assertEqual(log.summary()['gaps'],0)
        self.assertTrue(log.summary()['complete'])
        self.assertFalse((self.path/'diagnostic-raw').exists())

    def test_duplicate_does_not_create_new_coverage_or_freshness(self):
        log=self.make()
        log.record(result(20),20)
        self.assertFalse(log.record(result(20),40))
        log.close(40)
        rows=self.rows()
        self.assertEqual(rows[1]['valid'],'0')
        self.assertEqual(rows[1]['rms_v'],'')
        self.assertTrue(int(rows[1]['flags']) & Quality.Stale)
        self.assertTrue(int(rows[1]['flags']) & Quality.Duplicate)
        self.assertAlmostEqual(log.summary()['covered_s'],20)
        events=[json.loads(line) for line in (self.path/'events.jsonl').read_text().splitlines()]
        self.assertIn('duplicate',[x['type'] for x in events])

    def test_transport_duplicate_without_repeating_dsp(self):
        log=self.make()
        log.record(result(20),20)
        log.note_duplicate(40,sequence=20)
        log.close(40)
        self.assertEqual(log.summary()['duplicates'],1)
        self.assertEqual(self.rows()[1]['valid'],'0')

    def test_delayed_capture_cannot_backfill_missing_rows(self):
        log=self.make()
        log.record(result(60),60)
        log.close(60)
        rows=self.rows()
        self.assertEqual([x['valid'] for x in rows],['0','0','1'])
        emitted=log.drain_rows()
        self.assertIsNone(emitted[0]['band_rms'][0])
        self.assertIs(emitted[-1]['valid'],True)
        self.assertNotIn('spectra',emitted[-1])

    def test_gap_intervals_not_concatenated_and_coverage_honest(self):
        log=self.make()
        log.record(result(20),20)
        log.record(result(60),60)
        log.close(60)
        self.assertEqual(log.summary()['gaps'],1)
        self.assertAlmostEqual(log.summary()['coverage_pct'],100*40/60)
        rows=self.rows()
        self.assertEqual(rows[1]['valid'],'0')
        self.assertEqual(rows[2]['valid'],'1')

    def test_discontinuous_input_and_source_changes(self):
        log=self.make()
        log.record(result(20),20)
        self.assertFalse(log.record(result(40,continuous=False),40))
        self.assertFalse(log.record(result(60,volts_per_code=2),60))
        log.close(60)
        rows=self.rows()
        self.assertEqual([x['valid'] for x in rows],['1','0','0'])
        self.assertTrue(int(rows[-1]['flags']) & Quality.InputChanged)

    def test_interrupted_files_remain_readable_and_restart_cannot_overwrite(self):
        log=self.make()
        log.record(result(20),20,received_utc='2026-12-05T12:00:20Z')
        # Simulate process loss after a flushed row, without normal close trailer.
        for stream in log._files:
            stream.close()
        log.closed=True
        self.assertEqual(self.rows()[0]['valid'],'1')
        self.assertEqual(len((self.path/'spectra.jsonl').read_text().splitlines()),1)
        for line in (self.path/'spectra.jsonl').read_text().splitlines():
            item=json.loads(line)
            self.assertEqual(np.shape(item['spectra']),(3,256))
        with self.assertRaises(FileExistsError):
            GridDayLogger(self.path)
        self.assertEqual(len(self.rows()),1)

    def test_partial_final_row_short_demo_and_monotonic_clock(self):
        log=self.make(duration_s=8)
        log.tick(5)
        with self.assertRaises(ValueError):
            log.tick(4)
        log.close(8,'completed')
        self.assertEqual(len(self.rows()),1)
        self.assertEqual(float(self.rows()[0]['elapsed_s']),8)
        self.assertFalse(log.drain_rows()[0]['valid'])
        log.close(10)

    def test_opt_in_raw_and_explicit_nulls(self):
        log=self.make(save_raw=True)
        r=result(20,calibrated=False,flags=int(Quality.Uncalibrated),rms_volts=float('nan'))
        r.band_rms[2]=np.nan
        log.record(r,20,raw=bytes([0,1,2]))
        log.close(20)
        self.assertEqual(len(list((self.path/'diagnostic-raw').iterdir())),1)
        self.assertEqual(self.rows()[0]['residual_band_rms_v'],'')
        json.dumps(log.drain_rows(),allow_nan=False)


if __name__ == '__main__':
    unittest.main()
