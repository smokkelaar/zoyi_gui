"""NET raw-sample receiver. JSONL stdout; STOP on stdin restores the scope.

Run as a module or by file path. The Python process exclusively owns the serial
port; the Qt frame pump is disconnected until this process has exited.
"""
import argparse
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sys
import threading
import time

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import serial
from plc_poc.capture_session import Scope, SETTINGS, parse_frame, parse_capture_info, restore_settings, write_json
from net_scanner.grid_analysis import analyze
from net_scanner.day_logger import GridDayLogger


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def emit(kind, **fields):
    fields.setdefault("timestamp", utc_now())
    print(json.dumps(dict(type=kind, **fields), allow_nan=False), flush=True)


class NetScope:
    """Preserve acquisition state, read one immutable raw frame at a time."""
    def __init__(self, scope, channel, output_dir):
        self.scope, self.channel, self.output_dir = scope, channel, Path(output_dir)
        self.original = {}
        self.initial_state = "STOP"
        self.modified = self.restored = False
        self.scale = None

    def prepare(self):
        s, c = self.scope, self.channel
        identity = s.line("*IDN?")
        if not identity.startswith("OpenOSC,"):
            raise ValueError("OpenOSC firmware required")
        caps = s.line("SYST:CAP?")
        if "CAPTURE" not in caps:
            raise ValueError("Capture-metadata firmware required (CP-PWM2 or NET1)")
        self.initial_state = s.line("TRIG:STAT?")
        if self.initial_state not in ("STOP", "RUN", "AUTO", "WAIT", "TD", "T.D"):
            raise ValueError("Cannot preserve acquisition run/stop state")
        original = {key: s.line(key + "?") for key in [*SETTINGS, "DEC:STAT"]}
        if any(value in ("", "NAN") for value in original.values()):
            raise ValueError("Cannot preserve all acquisition settings; no changes made")
        self.original = original
        write_json(self.output_dir / "original-settings.json",
                   dict(identity=identity, capabilities=caps, state=self.initial_state, settings=original))
        # Mark before the first command: even a partially applied command needs restoration.
        self.modified = True
        s.checked("STOP")
        s.checked("DEC:STAT 0")  # Decoder-owned records can otherwise delay raw acquisition.
        changes = [("ACQ:INT", 0), (f"CHAN{c}:DISP", 1), (f"CHAN{3-c}:DISP", 0),
                   (f"CHAN{c}:COUP", "DC"), ("TRIG:MODE", "EDGE"),
                   ("TRIG:EDGE:SOUR", f"CHAN{c}"), ("TRIG:SWE", "AUTO"),
                   ("ACQ:MDEP", 65536), ("ACQ:ROLL", 1), ("TIM:SCAL", 2)]
        # Keep physical voltage range, offset and probe ratio: no guessed mains scale.
        for key, value in changes:
            s.checked(f"{key} {value}")
        for cmd in ("WAV:MODE RAW", "WAV:FORM BYTE", "WAV:POIN 0", "WAV:POIN:MODE STR", "WAV:STAR 1"):
            s.checked(cmd)
        s.checked("RUN")
        expected = {key: s.line(key + "?") for key, _ in changes}
        if expected[f"CHAN{c}:COUP"] != "DC" or expected["ACQ:ROLL"] not in ("1", "ON"):
            raise ValueError("NET preset was not applied; stop native NET/recording/calibration first")
        if not math.isclose(float(expected["TIM:SCAL"]), 2) or int(expected["ACQ:MDEP"]) != 65536:
            raise ValueError("Unexpected timebase or record depth")
        write_json(self.output_dir / "applied-settings.json", expected)
        return identity

    def capture(self):
        s = self.scope
        s.send("WAV:SNAP")
        s.send(f"WAV:SOUR CHAN{self.channel}")
        # A rolling warm-up may not have published a sample yet.
        seq_text = s.line("WAV:SEQ?")
        if seq_text == "NAN":
            error = s.line("SYST:ERR?")
            if not (error.startswith("0,") or error.startswith("-230,")):
                raise ValueError("Scope not ready: " + error)
            return None
        pre = s.line("WAV:PRE?").split(",")
        if len(pre) != 10 or pre[0:2] != ["0", "0"]:
            raise ValueError("Expected unstrided raw BYTE preamble")
        count = int(pre[2])
        if not 1 <= count <= 65536:
            raise ValueError("Unexpected raw record length")
        s.checked("WAV:STOP " + str(count))
        # FRAM? explicitly refreshes the lease on running firmware. DATA? keeps
        # the same snapshot as PRE/SEQ/CAP, which is essential in rolling mode.
        data = s.block("WAV:DATA?")
        payload = (seq_text + ",1\nCHAN" + str(self.channel) + "," + ",".join(pre) + "\n").encode("ascii") + data
        sequence, channels = parse_frame(payload)
        if set(channels) != {self.channel} or sequence != int(seq_text):
            raise ValueError("Frame channel/sequence changed within a snapshot")
        ch = channels[self.channel]
        cap = parse_capture_info(s.line("WAV:CAP?"), sequence, ch)
        if not s.line("SYST:ERR?").startswith("0,"):
            raise ValueError("Scope reported an acquisition error")
        s.send("WAV:SNAP")  # Release the copied snapshot while the PC analyses it.
        scale = (ch["yinc"], ch["yorg"], ch["yref"], ch["sample_rate_hz"])
        if self.scale is not None and scale != self.scale:
            raise ValueError("Input scale/sample rate changed; begin a new NET session")
        self.scale = scale
        return np.frombuffer(ch["raw"], dtype=np.uint8).copy(), ch, cap

    def restore(self):
        if self.modified:
            restore_settings(self.scope, self.original, self.initial_state)
            self.scope.checked("DEC:STAT " + self.original["DEC:STAT"])
            self.restored = True


def listen_stop(stop):
    for line in sys.stdin:
        if line.strip().upper() == "STOP":
            stop.set()
            return
    stop.set()  # Closed parent pipe: never leave an orphan driving the instrument.


def publish_rows(logger, synthetic):
    for row in logger.drain_rows():
        emit("row", row=row, synthetic=synthetic)


def demo_capture(index):
    fs = 3276.8
    stamp = index * 2_000_000
    t = np.arange(65536) / fs + stamp / 1e6
    x = 100 * (1 + .02 * np.cos(2*np.pi*3.5*t)) * np.cos(2*np.pi*50*t + .03/3.5*np.sin(2*np.pi*3.5*t))
    x += .5*np.cos(2*np.pi*3.5*t)
    raw = np.clip(np.rint(x + 127.5), 0, 255).astype(np.uint8)
    return raw, dict(sample_rate_hz=fs, yinc=.1, yorg=0, yref=127.5), dict(
        scope_uptime_us=stamp, sequence=index+1, timing_verified=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port")
    ap.add_argument("--channel", type=int, choices=(1, 2), default=2)
    ap.add_argument("--output-dir", type=Path, required=True)
    ap.add_argument("--duration", type=float, default=86400)
    ap.add_argument("--voltage-factor", type=float, default=1)
    ap.add_argument("--demo", action="store_true", help="Synthetic data; no hardware")
    a = ap.parse_args(argv)
    if not a.demo and not a.port:
        ap.error("--port required for live measurements")
    if not math.isfinite(a.duration) or not 1 <= a.duration <= 86400:
        ap.error("duration must be 1..86400 seconds")
    if not math.isfinite(a.voltage_factor) or not .001 <= a.voltage_factor <= 10000:
        ap.error("voltage factor must be 0.001..10000")
    a.output_dir.mkdir(parents=True, exist_ok=False)
    stop = threading.Event()
    threading.Thread(target=listen_stop, args=(stop,), daemon=True).start()
    logger = device = port = None
    failed = False
    count = 0
    start = time.monotonic()
    last_sequence = None
    last_end = None
    last_result = None
    warm_at = -10
    summary = {}
    try:
        write_json(a.output_dir / "session.json", dict(started_utc=utc_now(), channel=a.channel,
                   voltage_factor=a.voltage_factor, duration_s=a.duration, synthetic=a.demo,
                   timestamp_basis="PC receipt UTC and device capture uptime, not synchronized UTC samples"))
        if not a.demo:
            emit("status", message="Opening scope and preserving settings", output_dir=str(a.output_dir))
            port = serial.Serial(a.port, 115200, timeout=3, write_timeout=3)
            device = NetScope(Scope(port), a.channel, a.output_dir)
            identity = device.prepare()
            emit("status", message="Filling continuous 20-second history", identity=identity)
        else:
            emit("status", message="SYNTHETIC DEMO — no scope measurements", synthetic=True)
        start = time.monotonic()
        logger = GridDayLogger(a.output_dir, start_utc=utc_now(), interval_s=min(20, a.duration), duration_s=a.duration)
        next_capture = start + (0 if a.demo else .5)
        while not stop.is_set():
            now = time.monotonic()
            elapsed = now - start
            if elapsed >= a.duration:
                break
            if now < next_capture:
                stop.wait(min(.2, next_capture-now))
                continue
            next_capture = now + 2
            capture = demo_capture(count) if a.demo else device.capture()
            if capture is None:
                logger.tick(elapsed)
                publish_rows(logger, a.demo)
                continue
            raw, ch, cap = capture
            received = utc_now()
            elapsed = time.monotonic() - start
            fs = ch["sample_rate_hz"]
            stamp = cap["scope_uptime_us"]
            end = stamp + len(raw) / fs * 1e6
            seq = cap["sequence"]
            if seq == last_sequence or (last_end is not None and end <= last_end):
                if last_result is not None:
                    logger.record(last_result, elapsed, received_utc=received)
                else:
                    logger.tick(elapsed)
                publish_rows(logger, a.demo)
                emit("status", message="Waiting for fresh samples; repeated frame ignored",
                     summary=logger.summary(elapsed))
                continue
            continuous = last_end is None or stamp <= last_end + 2e6/fs
            last_sequence, last_end = seq, end
            if len(raw) < 62000 or len(raw)/fs < 19:
                logger.tick(elapsed)
                publish_rows(logger, a.demo)
                if elapsed-warm_at >= 2:
                    emit("status", message=f"Filling history: {len(raw)/fs:.1f} / 20 seconds",
                         summary=logger.summary(elapsed))
                    warm_at = elapsed
                continue
            result = analyze(raw, fs, volts_per_code=ch["yinc"]*a.voltage_factor,
                zero_code=ch["yorg"]+ch["yref"], timestamp_us=stamp, sequence=seq, channel=a.channel,
                calibrated=True, coupling="DC", continuous=continuous, timing_verified=cap["timing_verified"])
            last_result = result
            logger.record(result, elapsed, received_utc=received)
            publish_rows(logger, a.demo)
            count += 1
            emit("measurement", result=result.to_dict(), summary=logger.summary(elapsed),
                 synthetic=a.demo, received_utc=received, voltage_factor=a.voltage_factor)
    except (Exception, KeyboardInterrupt) as exc:
        failed = True
        try:
            emit("error", message=f"{type(exc).__name__}: {exc}")
        except (OSError, ValueError):
            pass
    finally:
        # A USB transfer may finish beyond the requested deadline. Keep the
        # logger's monotonic clock moving forward; it clips row deadlines itself.
        elapsed = max(0, time.monotonic()-start)
        if device:
            try:
                device.restore()
            except Exception as exc:
                failed = True
                try: emit("error", message="Scope restore failed after disconnection/error: " + str(exc))
                except OSError: pass
        if port:
            port.close()
        if logger:
            try:
                logger.close(elapsed, reason="error" if failed else "completed" if elapsed >= a.duration else "stopped")
                publish_rows(logger, a.demo)
                summary = logger.summary(elapsed)
            except Exception as exc:
                failed = True
                try: emit("error", message="Log finalization failed: " + str(exc))
                except OSError: pass
        try:
            emit("stopped", restored=bool(a.demo or (device and device.restored)), failed=failed,
                 captured=count, output_dir=str(a.output_dir), summary=summary, synthetic=a.demo)
        except OSError:
            pass
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
