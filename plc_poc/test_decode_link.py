"""RF reference, MAC integrity/reassembly and passive AES regressions.

Reference IQ is the public MIT hpgp-emis-rx example-data recording; generated
test keys below are synthetic and never taken from the user's captures.
"""
import copy
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib

import numpy as np
from Crypto.Cipher import AES
from decode_link import LinkSession, checked_header, decode_link, _REVERSE


HERE = Path(__file__).resolve().parent
DECODER = HERE.parents[1] / 'hpgp-emis-rx'


def header(eks=15, source=1, snid=5):
    raw = bytearray(13)
    raw[0] = 1 | snid << 4
    raw[1:4] = bytes([source, 255, 2])
    raw[4] = eks << 4
    bits = ''.join(str((byte >> i) & 1) for byte in raw for i in range(8))
    crc = 0xffffff
    for bit in bits:
        feedback = (crc >> 23) ^ int(bit)
        crc = ((crc << 1) & 0xffffff) ^ (0x800063 if feedback else 0)
    return {'frame_control_bits': bits + f'{crc ^ 0xffffff:024b}', 'delimiter_type': 1}


def ethernet(body=b'\0\0RUNID123', kind=0x6064):
    return bytes.fromhex('ffffffffffff00112233445588e101') + struct.pack('<H', kind) + b'\0\0' + body


def mac(frame, kind=3):
    extra = b'\x11\x22\x33\x44' if kind in (2, 3) else b''
    body = extra + frame
    return struct.pack('<H', ((len(body) - 1) << 2) | kind) + body + struct.pack('<I', zlib.crc32(frame))


def block(body, ssn=0, boundary=True, offset=0, size=128, valid=True, key=None, fc=None, index=0):
    word = ssn | offset << 16 | int(valid) << 25 | 1 << 26 | int(boundary) << 27
    prefix = struct.pack('<I', word)
    body = body.ljust(size, b'\0')
    assert len(body) == size
    if key is not None:
        iv = checked_header(fc)['iv_prefix'] + bytes([index]) + prefix[:3]
        body = AES.new(key.translate(_REVERSE), AES.MODE_CBC, iv.translate(_REVERSE)).encrypt(body.translate(_REVERSE)).translate(_REVERSE)
    raw = prefix + body
    return {'raw_hex': (raw + struct.pack('<I', zlib.crc32(raw))).hex(), 'crc_ok': True, 'index': index}


def result(blocks, fc=None, source='fixture'):
    return {'header_crc_ok': True, 'header': fc or header(), 'phy_blocks': blocks, 'input': source}


class LinkTests(unittest.TestCase):
    def test_turbo_matches_reference_on_noisy_blocks(self):
        from turbo_fec import turbo_decode
        from contextlib import redirect_stdout
        import io
        import numpy as np
        with patch.object(sys, 'path', [str(DECODER), *sys.path]), redirect_stdout(io.StringIO()):
            from hpgprx.HPAVrxphy import FECDecoder
            rng = np.random.default_rng(42)
            for size in (16, 136, 520):
                info, parity = rng.normal(size=(2, size*8))
                expected = FECDecoder().turboDecode(info, parity, size, 2)
                np.testing.assert_array_equal(turbo_decode(info, parity, size, 2), expected)

    def test_public_slac_iq_to_ethernet_with_icv(self):
        path = DECODER / 'example-data/HPGP-EVCharge-SLAC-Marden2019_736_0.42945175.dat'
        decoded = decode_link(path, 75_000_000, DECODER)
        self.assertEqual(decoded['status'], 'valid_sof')
        self.assertTrue(decoded['header_crc_ok'] and decoded['payload_crc_ok'])
        session = LinkSession()
        frames = session.accept(decoded)
        self.assertEqual(len(frames), 1)
        raw = bytes.fromhex(frames[0]['data_hex'])
        self.assertEqual(len(raw), 109)
        self.assertEqual(raw[15:17], b'\x7d\x60')
        self.assertTrue(frames[0]['mac_icv_ok'])
        self.assertTrue(session.nmks)
        self.assertFalse(decoded['network_key_available'])  # NMK is not the data NEK.

    def test_public_beacon_payload_unchanged(self):
        path = DECODER / 'example-data/HPAV-Beacon-Devon2018_0_0.000000.dat'
        decoded = decode_link(path, 75_000_000, DECODER)
        self.assertEqual(decoded['status'], 'valid_beacon')
        self.assertTrue(decoded['payload_crc_ok'])
        self.assertEqual(len(decoded['beacon']['raw_payload_hex']), 272)
        self.assertEqual(LinkSession().accept(decoded), [])

    def test_truncated_reference_never_emits_message(self):
        path = DECODER / 'example-data/HPGP-EVCharge-SLAC-Marden2019_736_0.42945175.dat'
        values = np.fromfile(path, dtype='<c8')
        with tempfile.TemporaryDirectory() as directory:
            truncated = Path(directory) / 'short.dat'
            values[:len(values) // 2].tofile(truncated)
            decoded = decode_link(truncated, 75_000_000, DECODER)
            self.assertFalse(decoded['payload_crc_ok'])
            self.assertEqual(LinkSession().accept(decoded), [])

    def test_phy_and_frame_control_checksums_gate_fields(self):
        valid = result([block(mac(ethernet()))])
        corrupted = copy.deepcopy(valid)
        raw = bytearray.fromhex(corrupted['phy_blocks'][0]['raw_hex'])
        raw[20] ^= 1
        corrupted['phy_blocks'][0]['raw_hex'] = raw.hex()
        self.assertEqual(LinkSession().accept(corrupted), [])
        invalid_header = copy.deepcopy(valid)
        invalid_header['header']['frame_control_bits'] = '0' * 128
        self.assertEqual(LinkSession().accept(invalid_header), [])

    def test_mac_icv_gate_even_with_valid_phy_crc(self):
        message = bytearray(mac(ethernet()))
        message[-1] ^= 4
        decoded = result([block(message)])
        self.assertEqual(LinkSession().accept(decoded), [])
        self.assertTrue(any('ICV failed' in x for x in decoded['link_diagnostics']))

    def test_ats_and_multiple_mac_frames(self):
        one, two = ethernet(), ethernet(b'another!', 0x6076)
        decoded = result([block(mac(one, 2) + mac(two, 1))])
        frames = LinkSession().accept(decoded)
        self.assertEqual([x['data_hex'] for x in frames], [one.hex(), two.hex()])

    def test_consecutive_segments_and_ssn_wrap(self):
        frame = ethernet(bytes(range(240)))
        message = mac(frame)
        session = LinkSession()
        first = result([block(message[:128], ssn=65535)], source='first')
        self.assertEqual(session.accept(first), [])
        second = result([block(message[128:256], ssn=0, boundary=False)], source='second')
        self.assertEqual(session.accept(second), [])
        third = result([block(message[256:], ssn=1, boundary=False)], source='third')
        frames = session.accept(third)
        self.assertEqual(frames[0]['data_hex'], frame.hex())
        self.assertEqual(frames[0]['source_inputs'], ['first', 'second', 'third'])
        self.assertEqual(session.accept(copy.deepcopy(third)), [])

    def test_gaps_and_other_senders_never_join(self):
        frame = ethernet(b'x' * 160)
        message = mac(frame)
        for following in (result([block(message[128:], ssn=2, boundary=False)]),
                          result([block(message[128:], ssn=1, boundary=False)], header(source=2))):
            session = LinkSession()
            session.accept(result([block(message[:128])]))
            self.assertEqual(session.accept(following), [])
        fresh = result([block(mac(ethernet()), ssn=8)])
        self.assertEqual(len(session.accept(fresh)), 1)

    def test_boundary_completes_old_then_starts_new(self):
        first, second = ethernet(b'x' * 120), ethernet()
        message = mac(first)
        session = LinkSession()
        self.assertEqual(session.accept(result([block(message[:128])])), [])
        rest = message[128:]
        decoded = result([block(rest + mac(second), ssn=1, offset=len(rest))])
        self.assertEqual([x['data_hex'] for x in session.accept(decoded)], [first.hex(), second.hex()])

    def test_empty_invalid_offset_and_bounded_streams(self):
        self.assertEqual(LinkSession().accept(result([block(mac(ethernet()), valid=False)])), [])
        self.assertEqual(LinkSession().accept(result([block(mac(ethernet()), offset=129)])), [])
        session = LinkSession(max_streams=2)
        for source in range(8):
            session.accept(result([block(mac(ethernet(b'x' * 200))[:128])], header(source=source)))
        self.assertEqual(len(session.streams), 2)

    def test_aes_phy_missing_correct_and_wrong_key(self):
        key = bytes(range(16)); fc = header(eks=1)
        decoded = result([block(mac(ethernet()), key=key, fc=fc)], fc)
        self.assertEqual(LinkSession().accept(copy.deepcopy(decoded)), [])
        frames = LinkSession(key).accept(copy.deepcopy(decoded))
        self.assertEqual(frames[0]['data_hex'], ethernet().hex())
        self.assertEqual(LinkSession(b'\x55' * 16).accept(copy.deepcopy(decoded)), [])

    def _key_exchange(self, corrupt=False, key_type=2):
        nmk, nek, nid = bytes(range(16)), bytes(range(16, 32)), b'NETWORK'
        match = bytearray(90); match[2:4] = b'\x56\0'; match[66:73] = nid; match[74:90] = nmk
        session = LinkSession()
        session.accept(result([block(mac(ethernet(match, 0x607d)))]))
        protocol = b'\x01\x12\x34\x02'
        confirm = bytes([0, key_type]) + b'\x01\0\0\0' + b'\x02\0\0\0' + nid + b'\x01' + protocol + nek
        inner = ethernet(confirm, 0x600d)
        crc = zlib.crc32(inner) ^ int(corrupt)
        plain = b'abc' + inner + struct.pack('<I', crc) + protocol
        plain += b'\0' * ((-len(plain) - 1) % 16) + b'\x03'
        iv = bytes(range(32, 48))
        encrypted = AES.new(nmk, AES.MODE_CBC, iv).encrypt(plain)
        outer = ethernet(b'\x01\0' + protocol + iv + struct.pack('<H', len(inner)) + encrypted, 0x6006)
        decoded = result([block(mac(outer), ssn=1, size=512)])
        frames = session.accept(decoded)
        return session, frames, nek

    def test_verified_slac_exchange_supplies_nek(self):
        session, frames, nek = self._key_exchange()
        self.assertEqual(len(frames), 2)
        self.assertTrue(frames[1]['encapsulated_crc_ok'])
        self.assertEqual(session.neks[(5, 1)], nek)
        fc = header(eks=1)
        decoded = result([block(mac(ethernet()), key=nek, fc=fc)], fc)
        self.assertEqual(len(session.accept(decoded)), 1)

    def test_bad_encrypted_inner_crc_does_not_supply_key(self):
        session, frames, _ = self._key_exchange(corrupt=True)
        self.assertEqual(len(frames), 1)
        self.assertEqual(session.neks, {})

    def test_membership_key_cannot_be_mistaken_for_data_key(self):
        session, frames, _ = self._key_exchange(key_type=1)
        self.assertEqual(len(frames), 2)
        self.assertEqual(session.neks, {})


if __name__ == '__main__':
    unittest.main()
