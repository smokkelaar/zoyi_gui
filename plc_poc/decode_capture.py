#!/usr/bin/env python3
"""One-shot, receive-only HPGP PHY experiment for zoyi_gui scope captures.

Input may be little-endian float32 volts (.f32, as written by zoyi_gui) or a
complex64 capture from the upstream decoder's published example data (.dat).
This intentionally invokes only HPAVRXPHY; its MAC/key-recovery code is not used.
"""

import argparse
import contextlib
import csv
import io
import os
import sys
import time

import numpy as np
from scipy.signal import resample_poly

TARGET_RATE = 75_000_000.0


class CaptureSource:
    REAL = 2
    COMPLEX = 1

    def __init__(self, path, samples, is_complex):
        self.filename = path
        self.samples = samples
        self.is_complex = is_complex

    def read(self):
        return self.samples

    def getValueType(self):
        return self.COMPLEX if self.is_complex else self.REAL


def load_csv(path, channel):
    with open(path, newline="", encoding="utf-8-sig") as f:
        lines = (line for line in f if not line.startswith("#"))
        reader = csv.DictReader(lines)
        names = reader.fieldnames or []
        value_col = f"ch{channel}_V"
        time_col = "time_s" if "time_s" in names else f"time{channel}_s"
        if value_col not in names or time_col not in names:
            raise ValueError(f"CSV needs columns {time_col} and {value_col}; got {names}")
        ts, vs = [], []
        for row in reader:
            try:
                ts.append(float(row[time_col]))
                vs.append(float(row[value_col]))
            except (TypeError, ValueError):
                continue
    if len(ts) < 2:
        raise ValueError("capture has too few samples")
    # Median spacing avoids trigger alignment precision affecting the rate.
    rate = 1.0 / float(np.median(np.diff(np.asarray(ts, dtype=np.float64))))
    return np.asarray(vs, dtype=np.float64), rate, False


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--input", required=True, help="zoyi_gui CSV, raw .f32, or reference .dat")
    ap.add_argument("--sample-rate", type=float, help="Hz; required for .f32 and .dat")
    ap.add_argument("--channel", type=int, choices=(1, 2), default=1)
    ap.add_argument("--format", choices=("auto", "f32", "c64"), default="auto")
    ap.add_argument("--decoder-dir", required=True, help="path to hpgp-emis-rx checkout")
    args = ap.parse_args()

    path = os.path.abspath(args.input)
    if path.lower().endswith(".csv"):
        samples, rate, is_complex = load_csv(path, args.channel)
    else:
        if not args.sample_rate or args.sample_rate <= 0:
            ap.error("--sample-rate is required for raw captures")
        fmt = args.format
        if fmt == "auto":
            fmt = "c64" if path.lower().endswith(".dat") else "f32"
        dtype = np.dtype("<c8" if fmt == "c64" else "<f4")
        samples = np.fromfile(path, dtype=dtype)
        rate = args.sample_rate
        is_complex = fmt == "c64"

    if len(samples) < 4096:
        raise ValueError(f"capture too short ({len(samples)} samples); need a complete HPGP preamble/header")
    if rate < 60_000_000:
        raise ValueError(f"sample rate {rate/1e6:.2f} MSa/s is too low for this receiver path")

    samples = np.asarray(samples, dtype=np.complex128 if is_complex else np.float64)
    samples = samples - np.mean(samples)
    peak = float(np.max(np.abs(samples)))
    if peak == 0:
        raise ValueError("capture is silent")
    samples /= peak
    if abs(rate - TARGET_RATE) / TARGET_RATE > 1e-8:
        from fractions import Fraction
        ratio = Fraction(TARGET_RATE / rate).limit_denominator(4096)
        samples = resample_poly(samples, ratio.numerator, ratio.denominator)
    duration = len(samples) / TARGET_RATE

    sys.path.insert(0, os.path.abspath(args.decoder_dir))
    # Upstream decoder predates NumPy 1.24, where np.complex was removed.
    if not hasattr(np, "complex"):
        np.complex = complex
    from hpgprx.HPAVrxphy import HPAVRXPHY

    src = CaptureSource(path, samples, is_complex)
    started = time.perf_counter()
    logs = io.StringIO()
    try:
        with contextlib.redirect_stdout(logs):
            ppdu = HPAVRXPHY().rx(src)
        avfc = ppdu.avfc
        with contextlib.redirect_stdout(logs):
            good = avfc.isChecksumOk()
        elapsed = time.perf_counter() - started
        kind = {0: "Beacon", 1: "Start-of-frame", 2: "SACK", 3: "RTS/CTS",
                4: "Sound", 5: "Reverse-SOF"}.get(avfc.delimtype, "unknown")
        print(f"Capture: {len(samples)} samples at 75 MSa/s ({duration*1e3:.3f} ms)")
        print(f"Preamble/header: {kind}; frame-control CRC: {'OK' if good else 'FAILED'}")
        if avfc.delimtype == 1:
            fields = avfc.variant.fields
            print(f"SNID: {bytes(avfc.snid).hex()}  FL_AV: {fields.get('fl_av')}  TMI_AV: {fields.get('tmi_av')}")
        print(f"PC decode time: {elapsed:.3f} s")
        print("This prototype decodes the PHY header only; it does not produce ISO 15118 messages.")
        if not good:
            print("No valid frame header. Try another trigger position/capture; RF coupling and preprocessing matter.")
        # Surface concise receiver breadcrumbs instead of its very verbose debug dump.
        for line in logs.getvalue().splitlines():
            if line.startswith("PPDU Start:"):
                print(line)
    except Exception as exc:
        print(f"Decode failed: {type(exc).__name__}: {exc}")
        elapsed = time.perf_counter() - started
        print(f"PC processing time before failure: {elapsed:.3f} s")
        raise SystemExit(2)


if __name__ == "__main__":
    main()
