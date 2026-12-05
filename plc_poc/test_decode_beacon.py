#!/usr/bin/env python3
"""Beacon reference/negative checks, each decoder subprocess limited to 45 seconds."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import numpy as np

HERE=Path(__file__).resolve().parent
parser=argparse.ArgumentParser()
parser.add_argument('--decoder-dir',type=Path,default=HERE.parents[1]/'hpgp-emis-rx')
parser.add_argument('--report',type=Path)
OPTIONS,REST=parser.parse_known_args()
RESULTS=[]

class BeaconTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.references=OPTIONS.decoder_dir.resolve()/'example-data'
        cls.reference=cls.references/'HPAV-Beacon-Devon2018_0_0.000000.dat'
        cls.samples=np.fromfile(cls.reference,dtype='<c8')
        cls.temp=tempfile.TemporaryDirectory()
        cls.directory=Path(cls.temp.name)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def decode(self,path,rate=75_000_000,highpass=0,payload_cpo='auto'):
        out=self.directory/'last-result.json'
        p=subprocess.run([sys.executable,str(HERE/'decode_beacon.py'),'--input',str(path),
            '--sample-rate',str(rate),'--decoder-dir',str(OPTIONS.decoder_dir.resolve()),
            '--highpass-hz',str(highpass),'--payload-cpo',payload_cpo,'--json-output',str(out)],capture_output=True,text=True,timeout=45)
        self.assertTrue(p.stdout,p.stderr)
        r=json.loads(p.stdout)
        self.assertEqual(r,json.loads(out.read_text(encoding='utf-8')))
        self.assertFalse(r['iso15118_decoded'])
        self.assertLessEqual(r.get('decode_attempt_count',0),2)
        if r['status']=='valid_beacon':
            self.assertEqual(0,p.returncode)
            self.assertTrue(r['header_crc_ok'])
            self.assertTrue(r['payload_crc_ok'])
            self.assertTrue(r['payload_decoded'])
            self.assertEqual(136,len(bytes.fromhex(r['beacon']['raw_payload_hex'])))
        else:
            self.assertNotEqual(0,p.returncode)
            self.assertFalse(r['payload_decoded'])
            self.assertIsNone(r['beacon'])
        RESULTS.append(dict(case=self.id(),result=r))
        return r

    def capture(self,name,samples):
        path=self.directory/(name+'.dat')
        np.asarray(samples,dtype='<c8').tofile(path)
        return path

    def test_reference_has_both_valid_crcs_and_expected_network(self):
        r=self.decode(self.reference)
        self.assertEqual('valid_beacon',r['status'])
        self.assertEqual('4aebf08cf22d08',r['beacon']['network_id_hex'])
        self.assertEqual(1,r['beacon']['source_tei'])
        self.assertEqual(5,r['beacon']['management_entry_count'])
        self.assertEqual([1,2,3,6,255],[e['type'] for e in r['beacon']['management_entries']])
        self.assertEqual(1,r['decode_attempt_count'])
        self.assertEqual('tracking',r['payload_cpo_mode'])

    def test_bad_cp_phase_estimate_uses_independent_crc_gated_fallback(self):
        samples=self.samples.copy()
        # Corrupt only redundant samples that the receiver replaces from the CP.
        # This disturbs the CP-based phase estimate, while leaving the actual
        # recoverable symbol intact. A second attempt must use pristine IQ data.
        for symbol in range(6):
            end=4327+10794+(symbol+1)*3639
            samples[end-567:end]*=np.exp(0.4j)
        path=self.capture('bad-cp-phase',samples)
        baseline=self.decode(path,payload_cpo='tracking')
        self.assertTrue(baseline['header_crc_ok'])
        self.assertEqual('no_valid_payload',baseline['status'])
        recovered=self.decode(path)
        self.assertEqual('valid_beacon',recovered['status'])
        self.assertEqual(2,recovered['decode_attempt_count'])
        self.assertEqual('preamble',recovered['payload_cpo_mode'])
        self.assertEqual(['no_valid_payload','valid_beacon'],[a['status'] for a in recovered['decode_attempts']])
        reference=self.decode(self.reference,payload_cpo='preamble')
        self.assertEqual(reference['beacon']['raw_payload_hex'],recovered['beacon']['raw_payload_hex'])

    def test_truncated_body_keeps_header_but_never_publishes_beacon(self):
        r=self.decode(self.capture('short-body',self.samples[:20000]))
        self.assertTrue(r['header_crc_ok'])
        self.assertEqual('incomplete_payload',r['status'])
        self.assertEqual(1,r['decode_attempt_count'])

    def test_corrupted_body_rejects_payload_even_when_header_passes(self):
        samples=self.samples.copy()
        payload_start=4327+10794 # Known reference preamble plus complete headers.
        rng=np.random.default_rng(42)
        samples[payload_start:]=rng.normal(0,np.std(samples),len(samples)-payload_start)
        r=self.decode(self.capture('bad-body',samples))
        self.assertTrue(r['header_crc_ok'])
        self.assertEqual('no_valid_payload',r['status'])
        self.assertFalse(r['payload_crc_ok'])
        self.assertEqual(2,r['decode_attempt_count'])
        self.assertTrue(all(not a['payload_crc_ok'] for a in r['decode_attempts']))

    def test_corrupted_header_never_reaches_payload(self):
        samples=self.samples.copy()
        rng=np.random.default_rng(42)
        start=4327+3456
        end=4327+10794
        samples[start:end]=rng.normal(0,np.std(samples),end-start)
        r=self.decode(self.capture('bad-header',samples))
        self.assertEqual('no_valid_header',r['status'])
        self.assertFalse(r['header_crc_ok'])
        self.assertEqual(1,r['decode_attempt_count'])

    def test_non_beacon_valid_header_does_not_run_payload_decoder(self):
        r=self.decode(self.references/'HPGP-EVCharge-SLAC-Marden2019_736_0.42945175.dat')
        self.assertTrue(r['header_crc_ok'])
        self.assertEqual('not_beacon',r['status'])
        self.assertEqual(1,r['header']['delimiter_type'])
        self.assertEqual(1,r['decode_attempt_count'])

    def test_silence_rejected(self):
        r=self.decode(self.capture('silence',np.zeros(40000)))
        self.assertEqual('invalid_input',r['status'])

    def test_noise_rejected(self):
        r=self.decode(self.capture('noise',np.random.default_rng(17).normal(size=40000)))
        self.assertEqual('no_valid_header',r['status'])

if __name__=='__main__':
    program=unittest.main(argv=[sys.argv[0]]+REST,exit=False,verbosity=2)
    if OPTIONS.report:
        OPTIONS.report.parent.mkdir(parents=True,exist_ok=True)
        OPTIONS.report.write_text(json.dumps(dict(tests_run=program.result.testsRun,
            successful=program.result.wasSuccessful(),cases=RESULTS),indent=2,allow_nan=False)+'\n',encoding='utf-8')
    raise SystemExit(0 if program.result.wasSuccessful() else 1)
