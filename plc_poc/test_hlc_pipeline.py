import copy
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from hlc_pipeline import HlcPipeline, capture_time
import live_session


class PipelineTests(unittest.TestCase):
    def job(self):
        return dict(path='record.f32',sample_rate_hz=100e6,sequence=12,
                    received_utc='2026-12-05T12:00:00.123+01:00',channel=2)
    def test_timestamp_requires_timezone_and_preserves_receipt(self):
        self.assertEqual(capture_time(self.job()),1796468400.123)
        for value in (None,'not a date','2026-12-05T12:00:00'):
            with self.assertRaises(ValueError):capture_time(dict(received_utc=value))
    def make(self,result,frames):
        class Link:
            def __init__(self):self.calls=0
            def accept(self,result):self.calls+=1;return copy.deepcopy(frames)
        class Protocols:
            def __init__(self):self.seen=[]
            def feed_ethernet(self,data,stamp):
                self.seen.append((data,stamp))
                return [dict(protocol='ISO15118-2',name='SessionSetupReq',status='decoded',
                             timestamp=stamp,summary='EV session',details={})]
        self.link,self.protocols=Link(),Protocols()
        return HlcPipeline('dependency',lambda *a,**k:copy.deepcopy(result),self.link,self.protocols)
    def test_only_mac_and_header_checked_frames_reach_protocol_layer(self):
        for header in (False,True):
            for icv in (False,True):
                pipeline=self.make(dict(header_crc_ok=header,status='valid_sof'),
                                   [dict(data_hex='aabb',mac_icv_ok=icv)])
                result,events=pipeline.process(self.job())
                self.assertEqual(bool(self.protocols.seen),header and icv)
                self.assertEqual(result['iso15118_decoded'],header and icv)
                if header and icv:
                    self.assertTrue(events[0]['reception']['mac_icv_ok'])
    def test_state_persists_across_captures_and_beacon_never_becomes_protocol(self):
        pipeline=self.make(dict(header_crc_ok=True,status='valid_beacon'),[])
        for _ in range(2):
            result,events=pipeline.process(self.job())
            self.assertEqual(events,[])
        self.assertEqual(self.link.calls,2)
        self.assertEqual(self.protocols.seen,[])
    def test_missing_key_and_partial_payload_are_diagnostics(self):
        pipeline=self.make(dict(header_crc_ok=True,status='valid_sof',link_status='encrypted_missing_key',
            link_diagnostics=['Network key not captured'],header={'type_name':'Start-of-frame'}),[])
        result,events=pipeline.process(self.job())
        self.assertEqual(events[0]['protocol'],'HomePlug')
        self.assertEqual(events[0]['status'],'encrypted')
        self.assertFalse(result['iso15118_decoded'])
    def test_worker_emits_completion_then_protocol_and_preserves_result(self):
        with tempfile.TemporaryDirectory() as directory:
            job=self.job();job['path']=str(Path(directory)/'capture.f32')
            result=dict(status='valid_sof',header_crc_ok=True,payload_crc_ok=True,payload_decoded=True)
            event=dict(protocol='SLAC',name='CM_SLAC_PARM.REQ',status='decoded')
            class Pipeline:
                def __init__(self,*args):pass
                def process(self,*args):return dict(result),[event]
                def flush(self):return []
            output=io.StringIO()
            with patch('hlc_pipeline.HlcPipeline',Pipeline),patch('sys.stdin',io.StringIO(json.dumps(job)+'\n')),patch('sys.stdout',output):
                live_session.decoder_worker('dependency')
            values=[json.loads(line)for line in output.getvalue().splitlines()]
            self.assertEqual([v['type']for v in values],['worker_ready','decode_start','link','protocol'])
            self.assertEqual(values[-1]['message']['name'],'CM_SLAC_PARM.REQ')
            self.assertEqual(json.loads(Path(job['path']).with_suffix('.link.json').read_text()),result)


if __name__=='__main__':unittest.main()
