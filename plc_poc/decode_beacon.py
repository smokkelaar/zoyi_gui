#!/usr/bin/env python3
"""Passive HomePlug Beacon decoder; publish payload fields only after CRC24 and CRC32.

Uses HPAVRXPHY only. It never invokes the upstream MAC/key-recovery pipeline.
This is a Beacon decoder, not an ISO 15118 application-message decoder.
"""
import argparse
import contextlib
from fractions import Fraction
import hashlib
import io
import json
import math
from pathlib import Path
import sys
import time

import numpy as np
from scipy.signal import butter, resample_poly, sosfiltfilt
from decode_capture import CaptureSource, TARGET_RATE, MIN_HEADER_SAMPLES, json_value, load_capture


class BeaconRejected(ValueError):
    pass


class IncompleteBeacon(BeaconRejected):
    pass


def accepted_payload(ppdu):
    """The only publication gate: neither an invalid header nor bad body leaks fields."""
    if not ppdu.avfc.isChecksumOk():
        raise BeaconRejected("frame-control CRC24 failed")
    if ppdu.avfc.delimtype != 0:
        raise BeaconRejected("validated header is not a Beacon")
    if ppdu.payload is None or not ppdu.payload.isChecksumOk():
        raise BeaconRejected("Beacon payload CRC32 failed")
    payload = ppdu.payload
    if len(payload.rawbits) != 136 * 8:
        raise BeaconRejected("unexpected Beacon payload bit count")
    from hpgprx.utils import bitsToBytes
    # Keep upstream names and raw bytes; do not guess meanings of unknown BMI types.
    fields = json_value(payload.fields)
    bmi = payload.bmi
    if len(bmi.be) != bmi.nbe:
        raise BeaconRejected("Beacon management entry count is inconsistent")
    management = []
    for hdr, length, data in bmi.be:
        if len(data) != length:
            raise BeaconRejected("Beacon management entry length is inconsistent")
        management.append(dict(type=int.from_bytes(hdr, "little"), length=length, data_hex=bytes(data).hex()))
    return dict(network_id_hex=bytes(payload.fields["nid"]).hex(), network_id_bits=54,
                source_tei=int.from_bytes(payload.fields["stei"], "little"),
                beacon_type=int(payload.fields["bt"]), fields=fields,
                management_entry_count=int(bmi.nbe), management_entries=management,
                raw_payload_hex=bytes(bitsToBytes(payload.rawbits)).hex(),
                raw_management_hex=bytes(bitsToBytes(bmi.rawbits)).hex())


def make_receiver(decoder_dir):
    sys.path.insert(0, str(Path(decoder_dir).resolve()))
    if not hasattr(np, "complex"):
        np.complex = complex
    from hpgprx.HPAVrxphy import HPAVRXPHY, Demodulator
    from hpgprx.RXEnv import RXEnv
    from hpgprx.PPDU import AVFrameControl
    from hpgprx import config

    class SingleCaptureEnv(RXEnv):
        def updateCPO(self, cpo):
            self.cpoestimate = cpo

    class BeaconReceiver(HPAVRXPHY):
        accepted_header = None
        header_attempts = 0
        header_iterations = None
        payload_iterations = None
        payload_cpo_mode = "tracking"

        def processHPAVFC(self, signal, turboiterations=0):
            bits = super().processHPAVFC(signal, turboiterations)
            self.header_attempts += 1
            header = AVFrameControl(bits)
            if header.isChecksumOk():
                self.accepted_header = header
                self.header_iterations = turboiterations
                if header.delimtype != 0:
                    raise BeaconRejected("validated header is not a Beacon")
            elif self.header_attempts >= len(config.turboiterations):
                raise BeaconRejected("frame-control CRC24 failed after all FEC attempts")
            return bits

        def processPayloadSymbol(self, signal, index, gi):
            if self.payload_cpo_mode == "tracking":
                return super().processPayloadSymbol(signal, index, gi)
            # rx() already corrected the whole packet using its repeated preamble.
            # The short payload CP can give a noisy residual estimate, whose phase
            # error grows with absolute packet position. This independent fallback
            # keeps the preamble estimate; it still needs both original checksums.
            cp, body = self.cphandler.removeCyclicPrefix(signal, gi)
            restored = self.cphandler.restoreCyclicPrefix(cp, body)
            return self.demod.demodulateSymbol(restored, self.rxenv, Demodulator.SECTION_PAYLOAD)

        def morePayload(self, payloadstart, offset, paysymi, gi, siglen):
            # Upstream silently skips incomplete symbols. Refuse incomplete captures
            # before FEC; a short body must never become a purported valid message.
            if payloadstart + offset + self.paySymLen(paysymi, gi) > siglen:
                raise IncompleteBeacon(f"capture ends inside Beacon payload symbol {paysymi + 1}")
            return True

        def processCompletePayload(self, symbols, mode, turboiterations=0):
            if self.accepted_header is None or len(symbols) != 6:
                raise IncompleteBeacon("Beacon requires a CRC-validated header and six complete OFDM symbols")
            self.payload_iterations = turboiterations
            return super().processCompletePayload(symbols, mode, turboiterations)

    return BeaconReceiver(rxenv=SingleCaptureEnv())


def _decode_attempt(path, samples, is_complex, decoder_dir, payload_cpo):
    result = dict(status="no_valid_header", header_crc_ok=False, payload_crc_ok=False,
                  payload_decoded=False, header=None, beacon=None, error=None)
    receiver = None
    logs = io.StringIO()
    started = time.perf_counter()
    try:
        with contextlib.redirect_stdout(logs), contextlib.redirect_stderr(logs):
            receiver = make_receiver(decoder_dir)
            receiver.payload_cpo_mode = payload_cpo
            # Upstream corrects complex input in place. Every attempt must receive
            # pristine samples and a fresh RXEnv, never the first attempt's state.
            ppdu = receiver.rx(CaptureSource(path, samples.copy(), is_complex))
            beacon = accepted_payload(ppdu)
        result.update(status="valid_beacon", header_crc_ok=True, payload_crc_ok=True,
                      payload_decoded=True, beacon=beacon, payload_fec_iterations=receiver.payload_iterations)
    except IncompleteBeacon as exc:
        result.update(status="incomplete_payload", error=str(exc))
    except (ValueError, IndexError, FloatingPointError) as exc:
        result.update(status="no_valid_payload" if receiver and receiver.accepted_header else "no_valid_header", error=str(exc))
    except Exception as exc:
        result.update(status="error", error=f"{type(exc).__name__}: {exc}")
    if receiver and receiver.accepted_header:
        header = receiver.accepted_header
        result.update(header_crc_ok=True, header=dict(delimiter_type=int(header.delimtype),
                      type_name={0: "Beacon", 1: "Start-of-frame", 2: "SACK", 3: "RTS/CTS", 4: "Sound", 5: "Reverse-SOF"}.get(header.delimtype, "Reserved"),
                      snid_hex=bytes(header.snid).hex(), fields=json_value(header.variant.fields),
                      frame_control_bits="".join(str(int(b)) for b in header.rawbits),
                      fec_iterations=receiver.header_iterations))
        if header.delimtype != 0:
            result["status"] = "not_beacon"
    result.update(payload_cpo_mode=payload_cpo, decode_seconds=time.perf_counter() - started,
                  diagnostics=[s for s in logs.getvalue().splitlines() if s.startswith(("PPDU Start:", "Final Payload", "Final AV Frame", "WARN: Final"))])
    return result


def decode_beacon(path, sample_rate, decoder_dir, channel=1, fmt="auto", highpass_hz=0,
                  payload_cpo="auto"):
    path = Path(path).resolve()
    started = time.perf_counter()
    result = dict(schema_version=1, input=str(path), input_sha256=None, status="invalid_input",
                  header_crc_ok=False, payload_crc_ok=False, payload_decoded=False,
                  iso15118_decoded=False, header=None, beacon=None, error=None)
    try:
        samples, rate, is_complex = load_capture(path, sample_rate, channel, fmt)
        if payload_cpo not in ("auto", "tracking", "preamble"):
            raise ValueError("payload CPO mode must be auto, tracking, or preamble")
        if not math.isfinite(highpass_hz) or not 0 <= highpass_hz < min(rate, TARGET_RATE) / 2:
            raise ValueError("highpass cutoff must be finite, nonnegative, and below Nyquist")
        result.update(input_sha256=hashlib.sha256(path.read_bytes()).hexdigest(), sample_rate_hz=rate,
                      samples=len(samples), preprocessing=dict(highpass_hz=highpass_hz, highpass_order=4 if highpass_hz else 0,
                      highpass_zero_phase=bool(highpass_hz), dc_removed=True, peak_normalized=True))
        samples = np.asarray(samples, dtype=np.complex128 if is_complex else np.float64)
        samples -= np.mean(samples)
        if highpass_hz:
            samples = sosfiltfilt(butter(4, highpass_hz, btype="highpass", fs=rate, output="sos"), samples)
        peak = float(np.max(np.abs(samples)))
        if not peak:
            raise ValueError("capture is silent")
        samples /= peak
        if abs(rate - TARGET_RATE) / TARGET_RATE > 1e-8:
            ratio = Fraction(TARGET_RATE / rate).limit_denominator(4096)
            samples = resample_poly(samples, ratio.numerator, ratio.denominator)
        if len(samples) < MIN_HEADER_SAMPLES:
            raise ValueError("capture is too short for a complete PHY header")
        result.update(decoder_rate_hz=TARGET_RATE, decoder_samples=len(samples))
    except (OSError, ValueError, TypeError, KeyError) as exc:
        result.update(error=str(exc), decode_seconds=time.perf_counter() - started)
        return result
    first_mode = "tracking" if payload_cpo == "auto" else payload_cpo
    selected = _decode_attempt(path, samples, is_complex, decoder_dir, first_mode)
    attempts = [selected]
    # At most two complete attempts; do not retry noise, truncated recordings or
    # another delimiter type. Failed alternatives never replace validated fields.
    if payload_cpo == "auto" and selected["status"] == "no_valid_payload" and selected["header_crc_ok"]:
        alternate = _decode_attempt(path, samples, is_complex, decoder_dir, "preamble")
        attempts.append(alternate)
        if alternate["status"] == "valid_beacon":
            selected = alternate
    result.update(selected)
    result.update(decode_seconds=time.perf_counter() - started, decode_attempt_count=len(attempts),
                  decode_attempts=[{key: a[key] for key in ("payload_cpo_mode", "status", "header_crc_ok", "payload_crc_ok", "decode_seconds")} for a in attempts])
    return result


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--input", type=Path, required=True)
    ap.add_argument("--sample-rate", type=float)
    ap.add_argument("--decoder-dir", type=Path, required=True)
    ap.add_argument("--channel", type=int, choices=(1, 2), default=1)
    ap.add_argument("--format", choices=("auto", "f32", "c64"), default="auto")
    ap.add_argument("--highpass-hz", type=float, default=0)
    ap.add_argument("--payload-cpo", choices=("auto", "tracking", "preamble"), default="auto",
                    help="auto: retry one complete CRC24-valid Beacon using preamble-only phase correction")
    ap.add_argument("--json", action="store_true", help="compatibility flag; stdout is always JSON")
    ap.add_argument("--json-output", type=Path)
    args = ap.parse_args()
    result = decode_beacon(args.input, args.sample_rate, args.decoder_dir, args.channel, args.format, args.highpass_hz, args.payload_cpo)
    encoded = json.dumps(result, sort_keys=True, allow_nan=False)
    if args.json_output:
        args.json_output.parent.mkdir(parents=True, exist_ok=True)
        args.json_output.write_text(encoded + "\n", encoding="utf-8")
    print(encoded)
    return 0 if result["status"] == "valid_beacon" else 1


if __name__ == "__main__":
    raise SystemExit(main())
