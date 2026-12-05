import io
import json
from pathlib import Path
import tempfile
import unittest
import numpy as np
import capture_session as c


def frame(raw=b'\x00\x80\xff\x0a', kind=0, xinc='1e-8'):
    return f'42,1\nCHAN2,0,{kind},4,1,{xinc},-1e-8,0,0.1,0,128\n'.encode() + raw


class FakeSerial:
    def __init__(self, data):
        self.data = io.BytesIO(data)
        self.writes = []
    def write(self, data): self.writes.append(data)
    def read(self, n): return self.data.read(min(n, 3))


class CaptureTests(unittest.TestCase):
    def test_partial_binary_reads_and_embedded_newline(self):
        payload = frame()
        port = FakeSerial(b'#9' + f'{len(payload):09d}'.encode() + payload + b'\n')
        self.assertEqual(payload, c.Scope(port).block('WAV:FRAM?'))
        self.assertEqual([b'WAV:FRAM?\n'], port.writes)
    def test_reject_short_binary(self):
        with self.assertRaises(TimeoutError): c.Scope(FakeSerial(b'#14abc')).block('WAV:FRAM?')
    def test_raw_scaling_and_archival_fidelity(self):
        with tempfile.TemporaryDirectory() as d:
            evidence = {'capture_metadata_csv': '1,42,9876543210,4,100000000,1,1,0,1,1'}
            info = c.save_frame(Path(d), 1, frame(), evidence, 2)
            self.assertEqual(100e6, info['sample_rate_hz'])
            self.assertEqual(.5, info['clipped_fraction'])
            self.assertEqual(frame(), next(Path(d).glob('*.frame')).read_bytes())
            np.testing.assert_allclose(np.fromfile(next(Path(d).glob('*.f32')), dtype='<f4'), [-12.8, 0, 12.7, -11.8], atol=1e-6)
            meta = json.loads(next(Path(d).glob('*.json')).read_text())
            self.assertEqual(9876543210, meta['capture_metadata']['scope_uptime_us'])
            self.assertFalse(meta['capture_metadata']['scope_forced'])
    def test_reject_non_raw_invalid_and_truncated_frames(self):
        for value in (frame(kind=1), frame(xinc='nan'), frame(xinc='0'), frame()[:-1], frame()+b'X'):
            with self.subTest(value=value):
                with self.assertRaises(ValueError): c.parse_frame(value)
    def test_reject_unmatched_metadata(self):
        _, channels = c.parse_frame(frame())
        for csv in ('1,41,0,4,100000000,1,1,0,1,1', '1,42,0,4,200000000,1,1,0,1,1',
                    '1,42,0,4,100000000,1,2,0,1,1', '1,42,0,4,100000000,0,1,0,1,1'):
            with self.assertRaises(ValueError): c.parse_capture_info(csv, 42, channels[2])


if __name__ == '__main__': unittest.main()
