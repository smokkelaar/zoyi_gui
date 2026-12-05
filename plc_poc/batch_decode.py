#!/usr/bin/env python3
"""Decode saved scope files in one persistent worker, with a wall-clock watchdog.

Accepts collector <stem>.json and GUI <capture>.f32.json metadata. Original
captures remain unchanged. A valid header CRC does not validate ISO15118 payload.
"""
import argparse
from collections import Counter
from datetime import datetime
import json
import math
from pathlib import Path
import subprocess
import sys
import time


def metadata_for(path, fallback_rate=None):
    path = Path(path)
    sidecar = next((p for p in (Path(str(path) + ".json"), path.with_suffix(".json")) if p.is_file()), None)
    meta = json.loads(sidecar.read_text(encoding="utf-8-sig")) if sidecar else {}
    rate = meta.get("sample_rate_hz", fallback_rate)
    if not isinstance(rate, (int, float)) or not math.isfinite(rate) or rate <= 0:
        raise ValueError("capture has no positive finite sample_rate_hz; supply metadata or --sample-rate")
    if path.stat().st_size % 4:
        raise ValueError("float32 file ends with a partial sample")
    if "samples" in meta and meta["samples"] != path.stat().st_size // 4:
        raise ValueError("metadata sample count does not match float32 file")
    return meta, float(rate), str(sidecar) if sidecar else None


def write_report(path, report):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temp.replace(path)


def summarize(report):
    rows = report["captures"]
    good = [r for r in rows if r["result"]["status"] == "valid_header"]
    stamps = []
    for r in rows:
        try: stamps.append(datetime.fromisoformat(r["received_utc"].replace("Z", "+00:00")))
        except (ValueError, TypeError, KeyError): pass
    span = (max(stamps) - min(stamps)).total_seconds() if len(stamps) > 1 else None
    summary = dict(processed=len(rows), valid_headers=len(good),
                   valid_unique_raw_captures=len({r["result"]["input_sha256"] for r in good}),
                   valid_fraction=len(good) / len(rows) if rows else 0,
                   counts_by_type=dict(Counter(r["result"]["header"]["type_name"] for r in good)),
                   counts_by_snid=dict(Counter(r["result"]["header"]["snid_hex"] for r in good)),
                   status_counts=dict(Counter(r["result"]["status"] for r in rows)),
                   received_time_span_seconds=span,
                   valid_headers_per_received_second=len(good)/span if span and span > 0 else None,
                   stored_signal_seconds=sum(r["result"].get("samples",0)/r["result"]["sample_rate_hz"] for r in rows if r["result"].get("sample_rate_hz")),
                   timing_note="PC receipt span, not a measured continuous RF-observation interval")
    report["summary"] = summary


def worker(args):
    from decode_capture import decode_capture
    paths = sorted({str(p.resolve()) for item in args.inputs for p in
                    (Path(item).glob("*.f32") if Path(item).is_dir() else [Path(item)])})
    if not paths:
        raise ValueError("no capture files selected")
    if len(paths) > args.max_files:
        raise ValueError(f"{len(paths)} files exceed --max-files {args.max_files}; select a smaller set or raise the bound")
    started=time.perf_counter()
    report=dict(schema_version=1, complete=False, inputs=args.inputs, highpass_hz=args.highpass_hz,
                captures=[], claim="Verified PHY headers only; no payload, sender attribution or ISO15118 message proof")
    write_report(args.output,report)
    for name in paths:
        path=Path(name);meta={};sidecar=None
        try:
            meta,rate,sidecar=metadata_for(path,args.sample_rate)
            result=decode_capture(path,rate,args.decoder_dir,highpass_hz=args.highpass_hz)
            expected=meta.get("f32_sha256")
            if expected and result.get("input_sha256") and expected.lower()!=result["input_sha256"].lower():
                result.update(status="invalid_input",header_crc_ok=None,header=None,error="metadata SHA256 does not match saved samples")
        except (OSError,ValueError,TypeError) as exc:
            result=dict(status="invalid_input",input=str(path),error=str(exc),header_crc_ok=None,header=None)
        row=dict(file=str(path),metadata=sidecar,sequence=meta.get("sequence"),received_utc=meta.get("received_utc"),
                 capture_metadata=meta.get("capture_metadata"),result=result)
        report["captures"].append(row);summarize(report);report["elapsed_seconds"]=time.perf_counter()-started
        write_report(args.output,report)
        if result["status"]=="valid_header":
            print(f"VALID {path.name}: {result['header']['type_name']} SNID={result['header']['snid_hex']}",flush=True)
    report["complete"]=True;summarize(report);write_report(args.output,report)
    print(json.dumps(report["summary"],indent=2),flush=True)
    return 0


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("inputs",nargs="+",help="capture files or directories (not recursive)")
    ap.add_argument("--decoder-dir",required=True)
    ap.add_argument("--output",required=True,type=Path)
    ap.add_argument("--sample-rate",type=float,help="fallback only for captures without rate metadata")
    ap.add_argument("--highpass-hz",type=float,default=1_800_000)
    ap.add_argument("--max-files",type=int,default=500)
    ap.add_argument("--max-seconds",type=float,default=60)
    ap.add_argument("--worker",action="store_true",help=argparse.SUPPRESS)
    args=ap.parse_args()
    if args.max_files<1 or not math.isfinite(args.max_seconds) or args.max_seconds<=0:
        ap.error("bounds must be positive finite values")
    if args.worker:return worker(args)
    proc=subprocess.Popen([sys.executable,str(Path(__file__).resolve()),*sys.argv[1:],"--worker"])
    try:return proc.wait(timeout=args.max_seconds)
    except subprocess.TimeoutExpired:
        proc.kill();proc.wait()
        report=json.loads(args.output.read_text()) if args.output.exists() else {"captures":[]}
        report.update(complete=False,watchdog_timeout=True,max_seconds=args.max_seconds)
        summarize(report);write_report(args.output,report)
        print(f"Batch watchdog expired; partial results retained in {args.output}",file=sys.stderr)
        return 124


if __name__=="__main__":
    raise SystemExit(main())
