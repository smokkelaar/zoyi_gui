"""Capture import tests independent of decoder availability and serial hardware."""
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest

from pcap_reader import packets, CaptureError, MAX_BLOCK
from replay_session import protocol_records

ETHER = bytes.fromhex('ffffffffffff02000000000188e1') + bytes(46)


def classic(endian='<', nano=False, wire=None, network=1):
    magic = 0xa1b23c4d if nano else 0xa1b2c3d4
    head = struct.pack(endian+'IHHiiII', magic, 2, 4, 0, 0, 65535, network)
    packet = struct.pack(endian+'IIII', 42, 250000000 if nano else 250000, len(ETHER), wire or len(ETHER))
    return head + packet + ETHER


def block(kind, body, endian='<'):
    body += bytes((-len(body)) % 4)
    length = len(body)+12
    return struct.pack(endian+'II', kind, length)+body+struct.pack(endian+'I', length)


def section(endian='<', second_interface=False):
    shb = block(0x0a0d0d0a, struct.pack(endian+'IHHq', 0x1a2b3c4d, 1, 0, -1), endian)
    opts = struct.pack(endian+'HH',9,1)+b'\x09\0\0\0'+struct.pack(endian+'HHq',14,8,2)
    idb = block(1,struct.pack(endian+'HHI',1,0,65535)+opts,endian)
    epb = block(6,struct.pack(endian+'IIIII',int(second_interface),0,1000000000,len(ETHER),len(ETHER))+ETHER,endian)
    return shb + idb + (idb if second_interface else b'') + epb


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
    def tearDown(self): self.temp.cleanup()
    def write(self,data,name='capture.pcap'):
        path=self.root/name;path.write_bytes(data);return path
    def test_micro_and_nanosecond_endian_variants(self):
        for endian in ('<','>'):
            for nano in (False,True):
                result=list(packets(self.write(classic(endian,nano))))
                self.assertEqual(len(result),1)
                self.assertEqual(result[0].timestamp,42.25)
                self.assertEqual(result[0].data,ETHER)
                self.assertFalse(result[0].error)
    def test_truncated_snapshot_and_wrong_linktype_never_reach_parser(self):
        for data in (classic(wire=200),classic(network=101)):
            self.assertTrue(list(packets(self.write(data)))[0].error)
            def refuse(): raise AssertionError('must not construct parser for invalid packet')
            records=list(protocol_records(self.write(data),refuse))
            self.assertEqual(records[0][1]['protocol'],'Capture')
            self.assertEqual(records[0][1]['status'],'unsupported')
    def test_incomplete_files_fail_without_partial_packet(self):
        data=classic()
        for length in (0,3,7,23,25,len(data)-1):
            with self.subTest(length=length),self.assertRaises(CaptureError):
                list(packets(self.write(data[:length])))
    def test_inconsistent_or_excessive_lengths_fail(self):
        data=bytearray(classic());struct.pack_into('<I',data,32,1<<30)
        with self.assertRaises(CaptureError):list(packets(self.write(data)))
        data=section()+struct.pack('<III',6,MAX_BLOCK+4,0)
        with self.assertRaises(CaptureError):list(packets(self.write(data)))
    def test_pcapng_sections_interfaces_endian_and_time_options(self):
        result=list(packets(self.write(section('<',True)+section('>'))))
        self.assertEqual([x.timestamp for x in result],[3.,3.])
        self.assertEqual([x.interface for x in result],[(0,1),(1,0)])
        self.assertEqual([x.data for x in result],[ETHER,ETHER])
    def test_ng_length_trailer_and_interface_validation(self):
        data=bytearray(section());data[-1]^=1
        with self.assertRaises(CaptureError):list(packets(self.write(data)))
        data=section()+block(6,struct.pack('<IIIII',8,0,0,0,0))
        with self.assertRaises(CaptureError):list(packets(self.write(data)))
    def test_replay_does_not_mix_interfaces_or_sections(self):
        instances=[]
        class Session:
            def __init__(self):self.id=len(instances);instances.append(self)
            def feed_ethernet(self,frame,stamp):
                return [dict(protocol='Test',name='Packet',summary=str(self.id),timestamp=stamp)]
            def flush(self,stamp):return []
        records=list(protocol_records(self.write(section()+section()),Session))
        self.assertEqual(len(instances),2)
        self.assertEqual([r[1]['summary'] for r in records],['0','1'])
        self.assertTrue(records[0][2].startswith('1970-01-01T00:00:03.'))
    def test_jsonl_replays_only_protocol_messages_as_data(self):
        events=[dict(type='error',message='saved warning'),dict(type='protocol',received_utc='2026-12-05T00:00:00Z',
            message=dict(protocol='SLAC',name='CM_SLAC_PARM.REQ',details={'path':'untrusted.exe'}))]
        path=self.write(('\n'.join(map(json.dumps,events))+'\n').encode(),'events.jsonl')
        records=list(protocol_records(path))
        self.assertEqual(len(records),1)
        self.assertEqual(records[0][1]['name'],'CM_SLAC_PARM.REQ')
        self.assertEqual(records[0][2],events[1]['received_utc'])
    def test_jsonl_line_bound(self):
        with self.assertRaises(CaptureError):list(protocol_records(self.write(b'x'*(1048577),'events.jsonl')))

    def test_partial_stream_is_reported_at_end_of_file(self):
        class Session:
            def feed_ethernet(self,frame,stamp):return []
            def flush(self,stamp):return [dict(protocol='TCP',name='Incomplete message',status='partial',timestamp=stamp)]
        records=list(protocol_records(self.write(classic()),Session))
        self.assertEqual(len(records),1)
        self.assertEqual(records[0][1]['status'],'partial')
        self.assertEqual(records[0][1]['timestamp'],42.25)


if __name__=='__main__':unittest.main()
