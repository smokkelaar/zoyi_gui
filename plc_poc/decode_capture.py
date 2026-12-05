#!/usr/bin/env python3
"""One-shot, receive-only HomePlug PHY header decoder.

Input: little-endian float32 volts (.f32), complex64 reference data (.dat),
or zoyi_gui CSV. A valid header CRC is evidence of PHY reception only.
No payload, MAC, key recovery or ISO 15118 message decoding is performed.
"""

import argparse
import contextlib
import csv
import hashlib
import io
import json
import math
from pathlib import Path
import sys
import time

import numpy as np
from scipy.signal import butter, resample_poly, sosfiltfilt

TARGET_RATE = 75_000_000.0
MIN_HEADER_SAMPLES = 3456 + 2892 + 4446


class CaptureSource:
    REAL = 2
    COMPLEX = 1

    def __init__(self, path, samples, is_complex):
        self.filename = str(path)
        self.samples = samples
        self.is_complex = is_complex

    def read(self):
        return self.samples

    def getValueType(self):
        return self.COMPLEX if self.is_complex else self.REAL


def load_csv(path, channel):
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(line for line in f if not line.startswith("#"))
        names = reader.fieldnames or []
        value_col = f"ch{channel}_V"
        time_col = "time_s" if "time_s" in names else f"time{channel}_s"
        if value_col not in names or time_col not in names:
            raise ValueError(f"CSV needs columns {time_col} and {value_col}; got {names}")
        ts, vs = [], []
        for row in reader:
            # Missing/invalid samples cannot be silently removed: that changes timing.
            ts.append(float(row[time_col]))
            vs.append(float(row[value_col]))
    if len(ts) < 2:
        raise ValueError("capture has too few samples")
    delta = np.diff(np.asarray(ts, dtype=np.float64))
    spacing = float(np.median(delta))
    if not np.all(np.isfinite(delta)) or spacing <= 0 or np.any(delta <= 0):
        raise ValueError("CSV timestamps must be finite and strictly increasing")
    if np.max(np.abs(delta - spacing)) > spacing * 0.01:
        raise ValueError("CSV timestamps are not uniformly sampled (more than 1% jitter)")
    return np.asarray(vs, dtype=np.float64), 1.0 / spacing, False


def load_capture(path, rate, channel=1, fmt="auto"):
    path = Path(path)
    if path.suffix.lower() == ".csv":
        samples, rate, is_complex = load_csv(path, channel)
    else:
        if rate is None or not math.isfinite(rate) or rate <= 0:
            raise ValueError("--sample-rate must be a positive finite number for raw captures")
        if fmt == "auto":
            fmt = "c64" if path.suffix.lower() == ".dat" else "f32"
        dtype = np.dtype("<c8" if fmt == "c64" else "<f4")
        if path.stat().st_size % dtype.itemsize:
            raise ValueError("raw capture has a partial sample at the end")
        samples = np.fromfile(path, dtype=dtype)
        is_complex = fmt == "c64"
    if not math.isfinite(rate) or rate < 60_000_000:
        raise ValueError("sample rate must be at least 60 MSa/s for this receiver path")
    if not len(samples) or not np.all(np.isfinite(samples)):
        raise ValueError("capture is empty or contains non-finite samples")
    return samples, rate, is_complex


class HeaderAccepted(Exception):
    def __init__(self, header, iterations):
        self.header = header
        self.iterations = iterations


class HeaderRejected(ValueError):
    pass


def receive_header(path, samples, is_complex, decoder_dir):
    sys.path.insert(0, str(Path(decoder_dir).resolve()))
    # Compatibility with upstream's pre-NumPy-1.24 complex alias.
    if not hasattr(np, "complex"):
        np.complex = complex
    from hpgprx.HPAVrxphy import HPAVRXPHY
    from hpgprx.RXEnv import RXEnv
    from hpgprx.PPDU import AVFrameControl
    from hpgprx import config

    class SingleCaptureEnv(RXEnv):
        def updateCPO(self, cpo):
            # Upstream retains 90% of a prior capture's correction. A new one-shot
            # receiver has no prior estimate: use this capture's measured offset.
            self.cpoestimate = cpo

    class HeaderReceiver(HPAVRXPHY):
        attempts = 0

        def processHPAVFC(self, signal, turboiterations=0):
            bits = super().processHPAVFC(signal, turboiterations)
            self.attempts += 1
            header = AVFrameControl(bits)
            if header.isChecksumOk():
                # Stop before rx() can interpret or decode any payload.
                raise HeaderAccepted(header, turboiterations)
            if self.attempts >= len(config.turboiterations):
                raise HeaderRejected("frame-control CRC failed after all FEC attempts")
            return bits

    receiver = HeaderReceiver(rxenv=SingleCaptureEnv())
    try:
        receiver.rx(CaptureSource(path, samples, is_complex))
    except HeaderAccepted as accepted:
        return accepted.header, accepted.iterations
    raise HeaderRejected("no validated PHY header")


def json_value(value):
    if isinstance(value, (bytes, bytearray)):
        return value.hex()
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, dict):
        return {str(k): json_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, np.ndarray)):
        return [json_value(v) for v in value]
    return value


def decode_capture(path, sample_rate, decoder_dir, channel=1, fmt="auto", highpass_hz=0.0):
    path = Path(path).resolve()
    result = dict(schema_version=1, status="invalid_input", input=str(path),
                  input_sha256=None, sample_rate_hz=sample_rate if sample_rate is not None and math.isfinite(sample_rate) else None, samples=0,
                  header_crc_ok=None, header=None, payload_decoded=False,
                  iso15118_decoded=False, decode_seconds=0.0, error=None)
    started = time.perf_counter()
    logs = io.StringIO()
    try:
        samples, rate, is_complex = load_capture(path, sample_rate, channel, fmt)
        if not math.isfinite(highpass_hz) or highpass_hz < 0 or highpass_hz >= min(rate, TARGET_RATE) / 2:
            raise ValueError("highpass cutoff must be finite, nonnegative and below input/decoder Nyquist")
        result["preprocessing"] = dict(dc_removed=True, peak_normalized=True, highpass_hz=highpass_hz,
                                        highpass_order=4 if highpass_hz else 0,
                                        highpass_zero_phase=bool(highpass_hz))
        result.update(input_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                      sample_rate_hz=rate, samples=len(samples), duration_ms=1000 * len(samples) / rate,
                      input_format="c64" if is_complex else "f32")
        samples = np.asarray(samples, dtype=np.complex128 if is_complex else np.float64)
        samples -= np.mean(samples)
        if highpass_hz:
            # This removes the CP fundamental, not the broadband energy of CP edges.
            # Filter a derived copy only; the captured input file stays unchanged.
            sos = butter(4, highpass_hz, btype="highpass", fs=rate, output="sos")
            samples = sosfiltfilt(sos, samples)
        peak = float(np.max(np.abs(samples)))
        if peak == 0:
            raise ValueError("capture is silent")
        samples /= peak
        if abs(rate - TARGET_RATE) / TARGET_RATE > 1e-8:
            from fractions import Fraction
            ratio = Fraction(TARGET_RATE / rate).limit_denominator(4096)
            samples = resample_poly(samples, ratio.numerator, ratio.denominator)
        result.update(decoder_rate_hz=TARGET_RATE, decoder_samples=len(samples))
        if len(samples) < MIN_HEADER_SAMPLES:
            raise ValueError(f"capture too short: need at least {MIN_HEADER_SAMPLES} samples at 75 MSa/s for a full preamble/header")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        result["error"] = str(exc)
        result["decode_seconds"] = time.perf_counter() - started
        return result

    try:
        # Includes import-time prints and checksum diagnostics: JSON stdout stays clean.
        with contextlib.redirect_stdout(logs), contextlib.redirect_stderr(logs):
            header, iterations = receive_header(path, samples, is_complex, decoder_dir)
        names = {0: "Beacon", 1: "Start-of-frame", 2: "SACK", 3: "RTS/CTS",
                 4: "Sound", 5: "Reverse-SOF"}
        result.update(status="valid_header", header_crc_ok=True,
                      header=dict(delimiter_type=int(header.delimtype),
                                  type_name=names.get(header.delimtype, "Reserved"),
                                  snid_hex=bytes(header.snid).hex(),
                                  fields=json_value(header.variant.fields),
                                  frame_control_bits="".join(str(int(b)) for b in header.rawbits),
                                  fec_iterations=iterations))
    except (ValueError, IndexError, FloatingPointError) as exc:
        result.update(status="no_valid_header", header_crc_ok=False, error=str(exc))
    except Exception as exc:
        result.update(status="error", error=f"{type(exc).__name__}: {exc}")
    result["decode_seconds"] = time.perf_counter() - started
    result["diagnostics"] = [line for line in logs.getvalue().splitlines() if line.startswith("PPDU Start:")]
    return result


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--input", required=True, help="zoyi_gui CSV, raw .f32, or reference .dat")
    ap.add_argument("--sample-rate", type=float, help="Hz; required for .f32 and .dat")
    ap.add_argument("--channel", type=int, choices=(1, 2), default=1)
    ap.add_argument("--format", choices=("auto", "f32", "c64"), default="auto")
    ap.add_argument("--decoder-dir", required=True, help="path to hpgp-emis-rx checkout")
    ap.add_argument("--highpass-hz", type=float, default=0.0, help="optional CP suppression cutoff; 0 disables, e.g. 1800000")
    ap.add_argument("--json", action="store_true", help="emit exactly one JSON result to stdout")
    ap.add_argument("--json-output", type=Path, help="also save the JSON result to this file")
    args = ap.parse_args()
    result = decode_capture(args.input, args.sample_rate, args.decoder_dir, args.channel, args.format, args.highpass_hz)
    encoded = json.dumps(result, allow_nan=False, sort_keys=True)
    if args.json_output:
        args.json_output.parent.mkdir(parents=True, exist_ok=True)
        args.json_output.write_text(encoded + "\n", encoding="utf-8")
    if args.json:
        print(encoded)
    else:
        print(f"Capture: {result['samples']} samples; status: {result['status']}")
        if result["header_crc_ok"]:
            print(f"Preamble/header: {result['header']['type_name']}; frame-control CRC: OK")
            print(f"SNID: {result['header']['snid_hex']}; fields: {result['header']['fields']}")
        else:
            print(f"No validated frame header: {result['error']}")
        print(f"PC decode time: {result['decode_seconds']:.3f} s")
        print("PHY header only; payload and ISO 15118 messages are not decoded.")
        for line in result.get("diagnostics", []):
            print(line)
    return 0 if result["status"] == "valid_header" else 1 if result["status"] == "no_valid_header" else 2


if __name__ == "__main__":
    raise SystemExit(main())
