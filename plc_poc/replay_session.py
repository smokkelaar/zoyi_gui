"""Replay Ethernet PCAP/PCAPNG or saved protocol JSONL to the GUI; no hardware I/O."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import threading

from pcap_reader import packets, CaptureError

MAX_LINE = 1 << 20


def iso_time(seconds):
    try:
        return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="microseconds")
    except (ValueError, OverflowError, OSError, TypeError):
        return None


def protocol_records(path, session_factory=None, stop=None):
    """Yield source packet index and events; malformed packets never become messages."""
    path = Path(path)
    if path.suffix.lower() == ".jsonl":
        with path.open("r", encoding="utf-8-sig") as stream:
            number = 0
            while True:
                line = stream.readline(MAX_LINE + 1)
                if not line or (stop and stop.is_set()):
                    return
                number += 1
                if len(line) > MAX_LINE:
                    raise CaptureError(f"JSONL line {number} exceeds the limit")
                if not line.strip():
                    continue
                value = json.loads(line)
                if not isinstance(value, dict) or value.get("type") != "protocol":
                    continue
                message = value.get("message")
                if not isinstance(message, dict) or not isinstance(message.get("protocol"), str):
                    raise CaptureError(f"Invalid protocol event at line {number}")
                # This is explicitly a replay of saved interpretation, not a new
                # CRC or RF verification. Do not execute recorded file paths.
                stamp = value.get("received_utc") or value.get("timestamp")
                if isinstance(stamp, str):
                    parsed = datetime.fromisoformat(stamp.replace('Z', '+00:00'))
                    if parsed.tzinfo is None:
                        raise CaptureError(f"Missing timestamp offset at line {number}")
                else:
                    stamp = iso_time(message.get('timestamp'))
                    if stamp is None:
                        raise CaptureError(f"No valid recorded timestamp at line {number}")
                yield number, dict(message), stamp
        return
    if session_factory is None:
        from hlc_protocols import ProtocolSession
        session_factory = ProtocolSession
    sessions = {}
    number, last_times = 0, {}
    for number, packet in enumerate(packets(path), 1):
        if stop and stop.is_set():
            break
        stamp = iso_time(packet.timestamp)
        if stamp is None:
            raise CaptureError('Packet timestamp is outside the supported calendar range')
        last_times[packet.interface] = packet.timestamp
        if packet.error:
            yield number, dict(protocol="Capture", name="Incomplete / unsupported packet", status="unsupported",
                summary=packet.error, timestamp=packet.timestamp,
                details=dict(captured_bytes=len(packet.data), original_bytes=packet.wire_length)), iso_time(packet.timestamp)
            continue
        if packet.interface not in sessions:
            if len(sessions) >= 64:
                raise CaptureError("Too many independent capture interfaces/sections")
            sessions[packet.interface] = session_factory()
        for message in sessions[packet.interface].feed_ethernet(packet.data, packet.timestamp):
            yield number, message, iso_time(packet.timestamp)
    for interface, session in sessions.items():
        for message in session.flush(last_times[interface]):
            yield number, message, iso_time(last_times[interface])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--demo", action="store_true", help="Label synthetic demonstration input")
    args = parser.parse_args(argv)
    source = args.input.resolve()
    if not source.is_file():
        parser.error("input file does not exist")
    args.output.mkdir(parents=True, exist_ok=False)
    stop = threading.Event()
    def listen():
        for line in sys.stdin:
            if line.strip().upper() == "STOP":
                stop.set()
                return
        # A detached command-line replay may have no stdin; it should still run.
    threading.Thread(target=listen, daemon=True).start()
    failed, count, number = False, 0, 0
    with (args.output / "events.jsonl").open("w", encoding="utf-8") as log:
        def emit(kind, **fields):
            value = dict(type=kind, replay=True, demo=args.demo, source_file=str(source),
                         timestamp=datetime.now(timezone.utc).isoformat(timespec="milliseconds"), **fields)
            encoded = json.dumps(value, allow_nan=False)
            log.write(encoded + "\n")
            log.flush()
            print(encoded, flush=True)
        try:
            emit("status", message=("Synthetic demo" if args.demo else "Offline replay") +
                 ": reading saved packets; no scope or network adapter is used")
            for number, message, stamp in protocol_records(source, stop=stop):
                emit("protocol", message=message, received_utc=stamp, sequence=number, path=str(source))
                count += 1
            emit("status", message=f"Replay finished: {count} protocol messages; original file unchanged")
        except (Exception, KeyboardInterrupt) as exc:
            failed = True
            try:
                emit("error", message=f"{type(exc).__name__}: {exc}")
            except (OSError, ValueError):
                pass
        finally:
            try:
                emit("stopped", restored=False, failed=failed, captured=number, messages=count,
                     path=str(args.output), cancelled=stop.is_set())
            except (OSError, ValueError):
                failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
