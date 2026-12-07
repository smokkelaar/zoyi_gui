#!/usr/bin/env python3
"""Passive, checksum-gated HomePlug RF and MAC receiver.

PHY uses the MIT-licensed hpgp-emis-rx receiver. MAC framing, PB reassembly
and AES input ordering follow HomePlug AV 1.1 sections 4.3, 4.4.2, 5.4.5
and 7.10.6 (public specification hosted by ETSI). No active traffic is sent.
Only complete Ethernet frames with a valid MAC ICV leave LinkSession.
"""
import argparse
from collections import OrderedDict
import contextlib
from fractions import Fraction
import hashlib
import io
import json
import math
from pathlib import Path
import sys
import time
import zlib

import numpy as np


class Rejected(ValueError):
    pass


class Incomplete(Rejected):
    pass


def crc_ok(data):
    return len(data) >= 4 and zlib.crc32(data[:-4]) == int.from_bytes(data[-4:], 'little')


def checked_header(header):
    bits = header.get('frame_control_bits', '') if isinstance(header, dict) else ''
    if len(bits) != 128 or any(c not in '01' for c in bits):
        raise Rejected('missing raw frame-control bits')
    crc = 0xffffff
    for bit in bits[:104]:
        feedback = (crc >> 23) ^ int(bit)
        crc = ((crc << 1) & 0xffffff) ^ (0x800063 if feedback else 0)
    if (crc ^ 0xffffff) != int(bits[104:], 2):
        raise Rejected('frame-control CRC24 failed at MAC input')
    raw = bytes(sum(int(bits[i + j]) << j for j in range(8)) for i in range(0, 128, 8))
    if raw[0] & 7 != 1:
        raise Rejected('PHY blocks require a SOF header')
    return dict(snid=raw[0] >> 4, source_tei=raw[1], destination_tei=raw[2],
                link_id=raw[3], encryption_key_select=raw[4] >> 4,
                connectionless=(raw[11] >> 1) & 1, iv_prefix=raw[1:13])


def make_receiver(decoder_dir):
    directory = str(Path(decoder_dir).resolve())
    if directory not in sys.path:
        sys.path.insert(0, directory)
    if not hasattr(np, 'complex'):
        np.complex = complex
    from hpgprx.HPAVrxphy import HPAVRXPHY, Demodulator
    from hpgprx.RXEnv import RXEnv
    from hpgprx.PPDU import AVFrameControl, Payload
    from hpgprx import config

    class CaptureEnv(RXEnv):
        def updateCPO(self, cpo):
            self.cpoestimate = cpo

    class Receiver(HPAVRXPHY):
        accepted_header = None
        header_attempts = 0
        header_iterations = None
        payload_iterations = None
        payload_cpo_mode = 'tracking'
        blocks = None

        def processHPAVFC(self, signal, turboiterations=0):
            bits = super().processHPAVFC(signal, turboiterations)
            self.header_attempts += 1
            header = AVFrameControl(bits)
            if header.isChecksumOk():
                self.accepted_header = header
                self.header_iterations = turboiterations
                if header.delimtype == 1:
                    mode = header.getRoboMode()
                    if mode not in (0, 1, 2):
                        raise Rejected('SOF tone map is not a supported Green PHY ROBO mode')
                    if not 1 <= header.getSymbolCount() <= 128:
                        raise Rejected('SOF symbol count is outside receiver bounds')
                    if int.from_bytes(header.variant.fields['pbsz'], 'little') != int(mode == 2):
                        raise Rejected('SOF PHY-block size disagrees with its Green PHY ROBO mode')
            elif self.header_attempts >= len(config.turboiterations):
                raise Rejected('frame-control CRC24 failed after all FEC attempts')
            return bits

        def morePayload(self, start, offset, index, gi, length):
            if start + offset + self.paySymLen(index, gi) > length:
                raise Incomplete(f'capture ends inside payload symbol {index + 1}')
            return True

        def processPayloadSymbol(self, signal, index, gi):
            if self.payload_cpo_mode == 'tracking':
                return super().processPayloadSymbol(signal, index, gi)
            cp, body = self.cphandler.removeCyclicPrefix(signal, gi)
            restored = self.cphandler.restoreCyclicPrefix(cp, body)
            return self.demod.demodulateSymbol(restored, self.rxenv, Demodulator.SECTION_PAYLOAD)

        def processCompletePayload(self, symbols, mode, turboiterations=0):
            if self.accepted_header is None:
                raise Rejected('payload has no validated header')
            self.payload_iterations = turboiterations
            if self.accepted_header.delimtype == 0:
                if len(symbols) != 6:
                    raise Incomplete('Beacon requires six complete symbols')
                return super().processCompletePayload(symbols, mode, turboiterations)
            # Each ROBO FEC block occupies an integer number of OFDM symbols.
            # Upstream decodes only one PB and silently discards additional PBs.
            # Its descrambler starts at zero; correct that to the continuous
            # MPDU scrambler state for the second and later blocks.
            symbols_per_block = {0: 19, 1: 10, 2: 6}[mode]
            block_bytes = 136 if mode == 2 else 520
            block_count = len(symbols) // symbols_per_block
            if not block_count or len(symbols) % symbols_per_block:
                raise Rejected('SOF length is not a supported whole ROBO PHY-block layout')
            if self.blocks is not None:
                return self.blocks[0].rawbits
            mask = self.paypostproc.unscramble(np.zeros(block_count * block_bytes * 8, dtype=np.uint8))
            mask = np.asarray(mask, dtype=np.uint8)
            self.blocks = []
            for index in range(block_count):
                chunk = symbols[index * symbols_per_block:(index + 1) * symbols_per_block]
                for iterations in config.turboiterations:
                    bits = np.asarray(super().processCompletePayload(chunk, mode, iterations), dtype=np.uint8)
                    first = index * block_bytes * 8
                    bits = bits ^ mask[:len(bits)] ^ mask[first:first + len(bits)]
                    block = Payload(1, bits)
                    if block.isChecksumOk():
                        break
                self.blocks.append(block)
            return self.blocks[0].rawbits

    from turbo_fec import turbo_decode
    receiver = Receiver(rxenv=CaptureEnv())
    receiver.decoder.turboDecode = turbo_decode
    return receiver


def header_json(receiver):
    from decode_capture import json_value
    header = receiver.accepted_header
    if header is None:
        return None
    fields = json_value(header.variant.fields)
    bits = ''.join(str(int(x)) for x in header.rawbits)
    return dict(delimiter_type=int(header.delimtype),
                type_name={0: 'Beacon', 1: 'Start-of-frame', 2: 'SACK', 3: 'RTS/CTS', 4: 'Sound', 5: 'Reverse-SOF'}.get(header.delimtype, 'Reserved'),
                snid_hex=bytes(header.snid).hex(), fields=fields,
                frame_control_bits=bits, fec_iterations=receiver.header_iterations)


def physical_blocks(receiver):
    from hpgprx.utils import bitsToBytes
    header = receiver.accepted_header
    def field(name):
        value = header.variant.fields[name]
        return value if isinstance(value, int) else int.from_bytes(value, 'little')
    blocks = []
    for index, block in enumerate(receiver.blocks or []):
        if not block.isChecksumOk():
            continue
        raw = bytes(bitsToBytes(block.rawbits))
        if not crc_ok(raw):
            continue
        word = int.from_bytes(raw[:4], 'little')
        blocks.append(dict(index=index, crc_ok=True, size=len(raw), raw_hex=raw.hex(),
                           ssn=word & 65535, mfbo=(word >> 16) & 511,
                           valid=bool(word & (1 << 25)), management=bool(word & (1 << 26)),
                           boundary=bool(word & (1 << 27)), oldest=bool(word & (1 << 28)),
                           source_tei=field('stei'), destination_tei=field('dtei'),
                           link_id=field('lid'), connectionless=field('clst'),
                           encryption_key_select=field('eks'),
                           snid=int.from_bytes(header.snid, 'little'),
                           iv_prefix_hex=bytes(bitsToBytes(header.variant.rawbits)).hex()))
    return blocks


def attempt(path, samples, is_complex, decoder_dir, cpo):
    from decode_capture import CaptureSource
    from decode_beacon import accepted_payload as accepted_beacon
    result = dict(status='no_valid_header', header_crc_ok=False, payload_crc_ok=False,
                  payload_decoded=False, header=None, beacon=None, phy_blocks=[],
                  ethernet_frames=[], error=None)
    receiver = None
    logs = io.StringIO()
    started = time.perf_counter()
    try:
        with contextlib.redirect_stdout(logs), contextlib.redirect_stderr(logs):
            receiver = make_receiver(decoder_dir)
            receiver.payload_cpo_mode = cpo
            ppdu = receiver.rx(CaptureSource(path, samples.copy(), is_complex))
            if ppdu.avfc.delimtype == 0:
                result.update(status='valid_beacon', header_crc_ok=True, payload_crc_ok=True,
                              payload_decoded=True, beacon=accepted_beacon(ppdu))
            elif ppdu.avfc.delimtype == 1:
                blocks = physical_blocks(receiver)
                all_ok = len(blocks) == len(receiver.blocks or []) and bool(blocks)
                result.update(status='valid_sof' if all_ok else 'partial_phy_blocks' if blocks else 'no_valid_payload',
                              phy_blocks=blocks, payload_crc_ok=all_ok, payload_decoded=bool(blocks),
                              phy_block_count=len(receiver.blocks or []))
            else:
                result.update(status='unsupported_payload' if ppdu.avfc.delimtype == 5 else 'valid_control_header')
                if ppdu.avfc.delimtype in (4, 5):
                    result['error'] = 'Sound/Reverse-SOF payload is not decoded; only the CRC-validated header is shown'
    except Incomplete as exc:
        result.update(status='incomplete_payload', error=str(exc))
    except (ValueError, IndexError, FloatingPointError) as exc:
        result.update(status='no_valid_payload' if receiver and receiver.accepted_header else 'no_valid_header', error=str(exc))
    except Exception as exc:
        result.update(status='error', error=f'{type(exc).__name__}: {exc}')
    if receiver and receiver.accepted_header:
        result.update(header_crc_ok=True, header=header_json(receiver))
    result.update(payload_cpo_mode=cpo, decode_seconds=time.perf_counter() - started,
                  diagnostics=[s for s in logs.getvalue().splitlines() if s.startswith(('PPDU Start:', 'Final Payload', 'Final AV Frame', 'WARN: Final'))])
    return result


def decode_link(path, sample_rate, decoder_dir, channel=1, fmt='auto', highpass_hz=0, payload_cpo='auto'):
    """Stateless RF decode; pass the result to one persistent LinkSession."""
    # Windows numerical DLLs initialize native standard streams. Load them only
    # in the RF workers, away from the USB owner and its GUI control pipe.
    from scipy.signal import butter, resample_poly, sosfiltfilt
    from decode_capture import TARGET_RATE, MIN_HEADER_SAMPLES, load_capture
    path = Path(path).resolve()
    started = time.perf_counter()
    result = dict(schema_version=2, input=str(path), input_sha256=None, status='invalid_input',
                  header_crc_ok=False, payload_crc_ok=False, payload_decoded=False,
                  iso15118_decoded=False, header=None, beacon=None, phy_blocks=[], ethernet_frames=[], error=None)
    try:
        samples, rate, is_complex = load_capture(path, sample_rate, channel, fmt)
        if payload_cpo not in ('auto', 'tracking', 'preamble'):
            raise ValueError('invalid phase-correction mode')
        if not math.isfinite(highpass_hz) or not 0 <= highpass_hz < min(rate, TARGET_RATE) / 2:
            raise ValueError('invalid high-pass cutoff')
        result.update(input_sha256=hashlib.sha256(path.read_bytes()).hexdigest(), sample_rate_hz=rate,
                      samples=len(samples), preprocessing=dict(highpass_hz=highpass_hz,
                      highpass_order=4 if highpass_hz else 0, highpass_zero_phase=bool(highpass_hz),
                      dc_removed=True, peak_normalized=True))
        samples = np.asarray(samples, dtype=np.complex128 if is_complex else np.float64)
        samples -= np.mean(samples)
        if highpass_hz:
            samples = sosfiltfilt(butter(4, highpass_hz, btype='highpass', fs=rate, output='sos'), samples)
        peak = float(np.max(np.abs(samples)))
        if not peak:
            raise ValueError('capture is silent')
        samples /= peak
        if abs(rate - TARGET_RATE) / TARGET_RATE > 1e-8:
            ratio = Fraction(TARGET_RATE / rate).limit_denominator(4096)
            samples = resample_poly(samples, ratio.numerator, ratio.denominator)
        if len(samples) < MIN_HEADER_SAMPLES:
            raise ValueError('capture is too short for a complete PHY header')
        result.update(decoder_rate_hz=TARGET_RATE, decoder_samples=len(samples))
    except (OSError, ValueError, TypeError, KeyError) as exc:
        result.update(error=str(exc), decode_seconds=time.perf_counter() - started)
        return result
    selected = attempt(path, samples, is_complex, decoder_dir, 'tracking' if payload_cpo == 'auto' else payload_cpo)
    attempts = [selected]
    if payload_cpo == 'auto' and selected['header_crc_ok'] and selected['status'] in ('no_valid_payload', 'partial_phy_blocks'):
        alternate = attempt(path, samples, is_complex, decoder_dir, 'preamble')
        attempts.append(alternate)
        if alternate['payload_crc_ok'] or len(alternate['phy_blocks']) > len(selected['phy_blocks']):
            selected = alternate
    result.update(selected)
    result.update(decode_seconds=time.perf_counter() - started, decode_attempt_count=len(attempts),
                  decode_attempts=[{key: a[key] for key in ('payload_cpo_mode', 'status', 'header_crc_ok', 'payload_crc_ok', 'decode_seconds')} for a in attempts])
    return result


_REVERSE = bytes(int(f'{i:08b}'[::-1], 2) for i in range(256))


def decrypt_phy(body, key, iv):
    """HomePlug PBB AES uses LSB-first octets (AV 1.1 section 5.4.5)."""
    from Crypto.Cipher import AES
    if len(key) != 16 or len(iv) != 16 or len(body) % 16:
        raise Rejected('invalid PHY AES lengths')
    return AES.new(key.translate(_REVERSE), AES.MODE_CBC, iv.translate(_REVERSE)).decrypt(body.translate(_REVERSE)).translate(_REVERSE)


def mme_parts(frame):
    """Return MMTYPE and body for unfragmented MMV1 Ethernet management."""
    if len(frame) < 19:
        return None
    offset = 12
    if frame[offset:offset + 2] == b'\x81\x00':
        offset += 4
    if frame[offset:offset + 2] != b'\x88\xe1' or len(frame) < offset + 7:
        return None
    if frame[offset + 2] != 1 or frame[offset + 5:offset + 7] != b'\0\0':
        return None
    return int.from_bytes(frame[offset + 3:offset + 5], 'little'), frame[offset + 7:]


class LinkSession:
    """Bounded per-session PB reassembly and optional passive network decryption.

    accept(result) returns list[{data_hex, mac_icv_ok, source_inputs, ...}]
    and sets result.ethernet_frames/link_status/link_diagnostics. Never reuse
    this object across separate capture sessions. Keys are not printed.
    """
    def __init__(self, nek=None, max_streams=32, max_frame_bytes=4096):
        self.nek = bytes.fromhex(nek) if isinstance(nek, str) else nek
        if self.nek is not None and len(self.nek) != 16:
            raise ValueError('NEK must contain exactly 16 bytes')
        self.max_streams = max_streams
        self.max_frame_bytes = max_frame_bytes
        self.streams = OrderedDict()
        self.nmks = {}
        self.neks = {}

    def _learn(self, ethernet, snid, diagnostics):
        parts = mme_parts(ethernet)
        if parts is None:
            return []
        kind, body = parts
        if kind == 0x607d and len(body) == 90 and body[0:2] == b'\0\0' and body[2:4] == b'\x56\0':
            # SLAC_MATCH.CNF with no SLAC security; fields follow qca/slac.h.
            nid, key = body[66:73], body[74:90]
            if self.nmks.get(snid) != (nid, key):
                self.nmks[snid] = (nid, key)
                self.neks = {k: v for k, v in self.neks.items() if k[0] != snid}
                diagnostics.append('SLAC network membership key observed in validated match confirmation')
            return []
        if kind != 0x6006 or len(body) < 40 or body[0] != 1 or body[2] > 3 or snid not in self.nmks:
            return []
        # NMK encrypted management payload, not application TLS.
        from Crypto.Cipher import AES
        nid, nmk = self.nmks[snid]
        encrypted = body[24:]
        if len(encrypted) % 16:
            diagnostics.append('Encrypted management payload has invalid AES length')
            return []
        plain = AES.new(nmk, AES.MODE_CBC, body[6:22]).decrypt(encrypted)
        filler = plain[-1]
        length = int.from_bytes(body[22:24], 'little')
        end = filler + length
        if filler > 15 or length < 19 or end + 8 >= len(plain) or len(plain) - (end + 9) > 15:
            diagnostics.append('Encrypted management payload failed length validation')
            return []
        inner = plain[filler:end]
        if zlib.crc32(inner) != int.from_bytes(plain[end:end + 4], 'little') or plain[end + 4:end + 8] != body[2:6]:
            diagnostics.append('Encrypted management payload failed CRC/protocol validation')
            return []
        content = mme_parts(inner)
        if content and content[0] == 0x600d:
            key_body = content[1]
            # AV 1.1 table 11-83: 0x01 is NMK, 0x02 is NEK.
            if len(key_body) == 38 and key_body[:2] == b'\0\x02' and key_body[10:17] == nid and key_body[17] < 8 and key_body[18:22] == body[2:6]:
                self.neks[(snid, key_body[17])] = key_body[22:38]
                diagnostics.append('Network encryption key observed in verified encrypted key confirmation')
        return [dict(data_hex=inner.hex(), mac_icv_ok=True, encapsulated_crc_ok=True,
                     encapsulation='CM_ENCRYPTED_PAYLOAD.IND', source_inputs=[])]

    def _extract(self, stream, diagnostics):
        frames = []
        while len(stream['data']) >= 2:
            word = int.from_bytes(stream['data'][:2], 'little')
            kind, length = word & 3, (word >> 2) + 1
            if kind == 0:
                stream['data'].clear()
                break
            extra = 4 if kind in (2, 3) else 0
            if length < extra + 14 or length + 6 > self.max_frame_bytes:
                stream['data'].clear()
                diagnostics.append('MAC length rejected; waiting for a new frame boundary')
                break
            if len(stream['data']) < length + 6:
                break
            raw = bytes(stream['data'][:length + 6])
            del stream['data'][:length + 6]
            ethernet = raw[2 + extra:2 + length]
            if zlib.crc32(ethernet) != int.from_bytes(raw[2 + length:], 'little'):
                stream['data'].clear()
                diagnostics.append('MAC ICV failed; no Ethernet fields published')
                break
            frames.append(dict(data_hex=ethernet.hex(), mac_icv_ok=True, mac_frame_type=kind,
                               source_inputs=list(stream['sources'])))
        if not stream['data']:
            stream['sources'].clear()
        return frames

    def accept(self, result):
        frames, diagnostics = [], []
        result['ethernet_frames'] = frames
        result['link_diagnostics'] = diagnostics
        result['link_status'] = 'no_verified_phy_blocks'
        if not result.get('header_crc_ok'):
            return frames
        if not result.get('phy_blocks'):
            return frames
        try:
            header = checked_header(result.get('header'))
        except (ValueError, TypeError) as exc:
            diagnostics.append(str(exc))
            result['link_status'] = 'link_rejected'
            return frames
        for pb in result.get('phy_blocks', [])[:32]:
            try:
                raw = bytes.fromhex(pb['raw_hex'])
                if pb.get('crc_ok') is not True or len(raw) not in (136, 520) or not crc_ok(raw):
                    raise Rejected('PHY block CRC or length failed')
                word = int.from_bytes(raw[:4], 'little')
                if not word & (1 << 25):
                    continue
                ssn, offset, boundary = word & 65535, (word >> 16) & 511, bool(word & (1 << 27))
                snid, eks = header['snid'], header['encryption_key_select']
                body = raw[4:-4]
                if boundary and offset >= len(body):
                    raise Rejected('PHY MAC boundary is outside the block')
                if eks != 15:
                    key = self.neks.get((snid, eks), self.nek)
                    if key is None:
                        result['link_status'] = 'encrypted_missing_key'
                        diagnostics.append('Encrypted HomePlug data: network encryption key not available')
                        continue
                    iv = header['iv_prefix'] + bytes([int(pb['index'])]) + raw[:3]
                    body = decrypt_phy(body, key, iv)
                stream_key = (snid, header['source_tei'], header['destination_tei'],
                              header['link_id'], bool(word & (1 << 26)), header['connectionless'], eks)
                if stream_key not in self.streams:
                    if len(self.streams) >= self.max_streams:
                        self.streams.popitem(last=False)
                    self.streams[stream_key] = dict(data=bytearray(), sources=[], last=None, digest=None)
                stream = self.streams[stream_key]
                self.streams.move_to_end(stream_key)
                digest = hashlib.sha256(body).digest()
                if ssn == stream['last'] and digest == stream['digest']:
                    continue
                consecutive = stream['last'] is not None and ssn == (stream['last'] + 1) % 65536
                if not consecutive:
                    if stream['data']:
                        diagnostics.append('Missing/reordered PHY segment: partial MAC frame discarded')
                    stream['data'].clear()
                    stream['sources'].clear()
                stream['last'], stream['digest'] = ssn, digest
                source = result.get('input', '')
                if source and source not in stream['sources']:
                    stream['sources'].append(source)
                if boundary:
                    if stream['data']:
                        stream['data'].extend(body[:offset])
                        frames.extend(self._extract(stream, diagnostics))
                        if stream['data']:
                            diagnostics.append('MAC boundary disagrees with partial frame length')
                    stream['data'] = bytearray(body[offset:])
                    stream['sources'] = [source] if source else []
                    frames.extend(self._extract(stream, diagnostics))
                elif consecutive and stream['data']:
                    stream['data'].extend(body)
                    frames.extend(self._extract(stream, diagnostics))
                else:
                    diagnostics.append('PHY continuation received without its MAC beginning')
                result['link_status'] = 'ethernet_decoded' if frames else 'waiting_for_mac_frame'
                # Learn only from checksum-verified frames, including a key exchange
                # that happens before another PB in the same captured MPDU.
                for frame in list(frames):
                    if frame.get('_learned'):
                        continue
                    frame['_learned'] = True
                    nested = self._learn(bytes.fromhex(frame['data_hex']), snid, diagnostics)
                    for child in nested:
                        child['source_inputs'] = frame['source_inputs']
                    frames.extend(nested)
            except (ValueError, KeyError, TypeError, ImportError) as exc:
                diagnostics.append(str(exc))
                result['link_status'] = 'link_rejected'
        for frame in frames:
            frame.pop('_learned', None)
        result['network_key_available'] = self.nek is not None or bool(self.neks)
        return frames


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, required=True)
    parser.add_argument('--sample-rate', type=float)
    parser.add_argument('--decoder-dir', type=Path, required=True)
    parser.add_argument('--channel', type=int, choices=(1, 2), default=1)
    parser.add_argument('--format', choices=('auto', 'f32', 'c64'), default='auto')
    parser.add_argument('--highpass-hz', type=float, default=0)
    parser.add_argument('--payload-cpo', choices=('auto', 'tracking', 'preamble'), default='auto')
    parser.add_argument('--nek', help='Optional 16-byte network key in hexadecimal; never logged')
    parser.add_argument('--json', action='store_true')
    parser.add_argument('--json-output', type=Path)
    args = parser.parse_args()
    result = decode_link(args.input, args.sample_rate, args.decoder_dir, args.channel,
                         args.format, args.highpass_hz, args.payload_cpo)
    LinkSession(args.nek).accept(result)
    encoded = json.dumps(result, sort_keys=True, allow_nan=False)
    if args.json_output:
        args.json_output.parent.mkdir(parents=True, exist_ok=True)
        args.json_output.write_text(encoded + '\n', encoding='utf-8')
    print(encoded)
    return 0 if result['header_crc_ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
