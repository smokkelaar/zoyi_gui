"""Lossless stopped-record collector for OpenOSC PLC experiments.

No capture is called a PLC packet here. Forced captures are explicitly marked.
The saved .frame payload and JSON preserve acquisition evidence for offline work.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import time

import numpy as np
import serial

MAX_BLOCK = 2_000_000
# Largest single-bank CH1 interleaved record on ZT703S (no split-history DMA).
CP_CAPTURE_DEPTH = 131072


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


class Scope:
    def __init__(self, port):
        self.port = port

    def send(self, command):
        self.port.write((command + '\n').encode('ascii'))

    def line(self, command):
        self.send(command)
        result = self.port.read_until(b'\n', 8192)
        if not result.endswith(b'\n'):
            raise TimeoutError(f'Incomplete reply to {command}: {result[:80]!r}')
        return result.decode('ascii').strip()

    def exact(self, count):
        result = bytearray()
        deadline = time.monotonic() + 30
        while len(result) < count:
            part = self.port.read(min(65536, count - len(result)))
            if not part or time.monotonic() > deadline:
                raise TimeoutError(f'Incomplete binary response ({len(result)}/{count})')
            result.extend(part)
        return bytes(result)

    def block(self, command):
        self.send(command)
        prefix = self.exact(2)
        if prefix[:1] != b'#' or prefix[1:2] not in b'123456789':
            raise ValueError(f'Not a definite-length block: {prefix!r}')
        digits = self.exact(int(prefix[1:2]))
        if not digits.isdigit():
            raise ValueError('Invalid binary size')
        count = int(digits)
        if not 1 <= count <= MAX_BLOCK:
            raise ValueError(f'Unsafe binary size: {count}')
        result = self.exact(count)
        if self.exact(1) != b'\n':
            raise ValueError('Missing block terminator')
        return result

    def checked(self, command):
        self.send(command)
        error = self.line('SYST:ERR?')
        if not error.startswith('0,'):
            raise RuntimeError(f'{command}: {error}')


def parse_frame(payload):
    """Strictly accept raw BYTE records; never envelope/stride substitutes."""
    head, rest = payload.split(b'\n', 1)
    seq, count = [int(x) for x in head.split(b',')]
    if count not in (1, 2):
        raise ValueError('Invalid channel count')
    channels = {}
    for _ in range(count):
        line, rest = rest.split(b'\n', 1)
        fields = line.decode('ascii').split(',')
        if len(fields) != 11 or fields[0] not in ('CHAN1', 'CHAN2'):
            raise ValueError('Invalid preamble')
        channel = int(fields[0][-1])
        if channel in channels or fields[1] != '0' or fields[2] != '0':
            raise ValueError('Expected unique raw BYTE channels')
        points = int(fields[3])
        xinc, xorig, xref, yinc, yorg, yref = map(float, fields[5:11])
        if not 1 <= points <= 524288 or not all(map(math.isfinite, (xinc, xorig, xref, yinc, yorg, yref))) or xinc <= 0 or yinc <= 0:
            raise ValueError('Invalid sample count or scale')
        channels[channel] = dict(points=points, sample_rate_hz=1 / xinc, xinc=xinc,
                                 xorig=xorig, xref=xref, yinc=yinc, yorg=yorg, yref=yref,
                                 preamble=line.decode('ascii'))
    expected = sum(c['points'] for c in channels.values())
    if len(rest) != expected:
        raise ValueError(f'Frame length mismatch: {len(rest)} != {expected}')
    offset = 0
    for c in channels.values():
        c['raw'] = rest[offset:offset+c['points']]
        offset += c['points']
    return seq, channels


def parse_capture_info(text, sequence, channel):
    fields = text.split(',')
    if len(fields) != 10:
        raise ValueError('Invalid WAV:CAP schema')
    values = list(map(int, fields))
    version, seq, stamp, count, numerator, denominator, triggered, forced, index, verified = values
    if version != 1 or seq != sequence or count != channel['points'] or min(values) < 0 or denominator == 0:
        raise ValueError('WAV:CAP does not match downloaded frame')
    if any(flag not in (0, 1) for flag in (triggered, forced, verified)) or index >= count:
        raise ValueError('Invalid capture flags/index')
    if not math.isclose(numerator / denominator, channel['sample_rate_hz'], rel_tol=1e-8):
        raise ValueError('Capture rate differs from preamble')
    return dict(schema=version, sequence=seq, scope_uptime_us=stamp, samples=count,
                sample_rate_hz=numerator/denominator, scope_triggered=bool(triggered),
                scope_forced=bool(forced), trigger_index=index, timing_verified=bool(verified))


def write_json(path, obj):
    path.write_text(json.dumps(obj, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def save_frame(folder, number, payload, evidence, channel):
    sequence, channels = parse_frame(payload)
    if channel not in channels:
        raise ValueError(f'CH{channel} missing from record')
    if 'capture_metadata_csv' in evidence:
        evidence['capture_metadata'] = parse_capture_info(evidence['capture_metadata_csv'], sequence, channels[channel])
    stem = f'{number:04d}_seq{sequence}'
    (folder / (stem + '.frame')).write_bytes(payload)
    c = channels[channel]
    raw = np.frombuffer(c['raw'], dtype=np.uint8)
    volts = (raw.astype(np.float32) - c['yorg'] - c['yref']) * c['yinc']
    f32 = folder / (stem + '.f32')
    volts.astype('<f4').tofile(f32)
    evidence.update(sequence=sequence, channel=channel, received_utc=utc_now(),
                    sample_rate_hz=c['sample_rate_hz'], samples=c['points'],
                    duration_s=c['points']/c['sample_rate_hz'],
                    minimum_v=float(volts.min()), maximum_v=float(volts.max()),
                    clipped_fraction=float(np.mean((raw == 0) | (raw == 255))),
                    payload_sha256=hashlib.sha256(payload).hexdigest(),
                    f32_sha256=hashlib.sha256(f32.read_bytes()).hexdigest(),
                    channels={str(k): {key: value for key, value in v.items() if key != 'raw'} for k,v in channels.items()},
                    claims='Raw scope capture only; not proof of PLC or ISO 15118 reception')
    write_json(folder / (stem + '.json'), evidence)
    return evidence


SETTINGS = ['TIM:SCAL', 'TRIG:POS', 'TRIG:SWE', 'TRIG:MODE', 'TRIG:EDGE:SOUR',
            'TRIG:EDGE:LEV', 'TRIG:EDGE:SLOP', 'TRIG:EDGE:NREJ', 'TRIG:WHEN',
            'TRIG:TIME:LOW', 'TRIG:TIME:UPP', 'ACQ:ROLL', 'ACQ:INT',
            'ACQ:MDEP', 'CHAN1:DISP', 'CHAN1:COUP', 'CHAN1:PROB', 'CHAN1:SCAL',
            'CHAN1:OFFS', 'CHAN2:DISP', 'CHAN2:COUP', 'CHAN2:PROB', 'CHAN2:SCAL', 'CHAN2:OFFS']


def fast_cp_rate(scope):
    active = scope.line('ACQ:INT:STAT?')
    if active != '1,0':
        raise ValueError(f'CH1 interleaving unavailable (scope status {active})')
    rate = float(scope.line('ACQ:SRAT?'))
    if not math.isfinite(rate) or rate < 180_000_000:
        raise ValueError(f'Fast CH1 acquisition unavailable ({rate / 1e6:g} MS/s)')
    return rate


def restore_settings(scope, original, initial_state):
    """Restore dependent settings in physical order, including implicit changes.

    Channel disable can move the trigger source; scale/probe/offset change the
    meaning of its ADC threshold. Restore those before assigning trigger volts.
    """
    scope.checked('STOP')
    def restore(key):
        value = original.get(key)
        if value is not None and value != 'NAN':
            scope.checked(f'{key} {value}')
    if original.get('ACQ:INT') in ('0', '1', 'AUTO'):
        scope.checked('ACQ:INT 0')
    # Never transiently disable the last input, even when switching CH1/CH2.
    for enabled in (True, False):
        for key in ('CHAN1:DISP', 'CHAN2:DISP'):
            if original.get(key) in ('0', '1') and (original[key] == '1') == enabled:
                restore(key)
    for channel in (1, 2):
        for field in ('COUP', 'PROB', 'SCAL', 'OFFS'):
            restore(f'CHAN{channel}:{field}')
    # Memory depth is per enabled channel, so allocation must already match.
    for key in ('TIM:SCAL', 'ACQ:ROLL', 'ACQ:MDEP', 'ACQ:INT',
                'TRIG:EDGE:SOUR', 'TRIG:MODE', 'TRIG:EDGE:SLOP',
                'TRIG:WHEN', 'TRIG:TIME:LOW', 'TRIG:TIME:UPP',
                'TRIG:EDGE:NREJ', 'TRIG:POS', 'TRIG:EDGE:LEV', 'TRIG:SWE'):
        restore(key)
    if initial_state != 'STOP':
        scope.checked('RUN')


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--port', required=True)
    ap.add_argument('--output', type=Path, required=True, help='New session directory (must not exist)')
    ap.add_argument('--mode', choices=['inspect', 'held', 'capture'], default='inspect')
    ap.add_argument('--channel', type=int, choices=[1, 2], default=1)
    ap.add_argument('--captures', type=int, default=20)
    ap.add_argument('--trigger-timeout', type=float, default=30)
    ap.add_argument('--force', action='store_true', help='Force after arming: transfer benchmark, NOT evidence of a PLC trigger')
    ap.add_argument('--preset', choices=['cp-negative'], help='Measured direct-BNC setup: AC, 2.5 V/div, offset -4.25 V, short negative pulse; temporarily replaces settings')
    ap.add_argument('--trigger-level', type=float, default=-5.2, help='Threshold volts for cp-negative; depends on CP duty/plateau')
    ap.add_argument('--depth', type=int, choices=[65536, 131072, 262144, 524288])
    ap.add_argument('--timebase', type=float, help='Seconds/div; actual sample rate is read back')
    args = ap.parse_args()
    if args.preset and args.channel != 1:
        ap.error("Connect CP to CH1 for interleaved capture")
    if args.captures < 1 or not math.isfinite(args.trigger_timeout) or args.trigger_timeout <= 0:
        ap.error('captures and timeout must be positive')
    if args.timebase is not None and (not math.isfinite(args.timebase) or not 1e-8 <= args.timebase <= 20):
        ap.error('timebase must be between 1e-8 and 20 s/div')
    if args.mode != 'capture' and (args.depth or args.timebase or args.force or args.preset):
        ap.error('Settings/force are allowed only in capture mode')
    if not math.isfinite(args.trigger_level):
        ap.error('trigger level must be finite')
    args.output.mkdir(parents=True, exist_ok=False)
    report = dict(started_utc=utc_now(), port=args.port, mode=args.mode, captures=[], errors=[],
                  expected_messages_per_second=None, loss_rate=None,
                  loss_note='Cannot infer missed messages from capture count without an independent reference.')
    report['requested'] = {key: str(value) if isinstance(value, Path) else value for key, value in vars(args).items()}
    modified = []
    with serial.Serial(args.port, 115200, timeout=3, write_timeout=3) as port:
        scope = Scope(port)
        try:
            report['identity'] = scope.line('*IDN?')
            if not report['identity'].startswith('OpenOSC,'):
                raise ValueError('Expected OpenOSC; refusing control')
            report['capabilities'] = scope.line('SYST:CAP?')
            report['initial_state'] = scope.line('TRIG:STAT?')
            report['settings'] = {key: scope.line(key + '?') for key in SETTINGS}
            report['status'] = scope.line('ACQ:STAT?')
            write_json(args.output / 'session.json', report)
            print(json.dumps({k:report[k] for k in ('identity','status','settings')}, indent=2), flush=True)
            if args.mode == 'inspect':
                return
            if args.mode == 'held' and report['initial_state'] != 'STOP':
                raise ValueError('Use HOLD/STOP first for held mode')
            scope.checked('STOP')
            changes = []
            if args.preset:
                changes = [('ACQ:INT', 0), (f'CHAN{args.channel}:DISP', 1),
                           (f'CHAN{3-args.channel}:DISP', 0), (f'CHAN{args.channel}:COUP', 'AC'),
                           (f'CHAN{args.channel}:PROB', 1), (f'CHAN{args.channel}:SCAL', 2.5),
                           (f'CHAN{args.channel}:OFFS', -4.25), ('TRIG:EDGE:SOUR', f'CHAN{args.channel}'),
                           ('TRIG:MODE', 'PULS'), ('TRIG:EDGE:SLOP', 'NEG'), ('TRIG:WHEN', 'LESS'),
                           ('TRIG:TIME:UPP', '500ns'), ('TRIG:EDGE:LEV', args.trigger_level),
                           ('TRIG:EDGE:NREJ', 0), ('ACQ:INT', 1)]
            changes += [('ACQ:MDEP', args.depth), ('TIM:SCAL', args.timebase)]
            for key, value in changes:
                if value is not None:
                    old = report['settings'][key]
                    if old == 'NAN':
                        raise ValueError(f'Cannot preserve {key}')
                    modified.append((key, old))
                    scope.checked(f'{key} {value}')
            for command in ['WAV:MODE RAW', 'WAV:FORM BYTE', 'WAV:POIN 0', 'WAV:POIN:MODE STR', 'WAV:STAR 1']:
                scope.checked(command)
            if args.preset:
                scope.checked('RUN')  # Analogue settings apply when acquisition starts.
                report['fast_ch1_rate_hz'] = fast_cp_rate(scope)
                time.sleep(2)  # Let AC coupling/gain settle before keeping records.
                scope.checked('STOP')
            report['applied_settings'] = scope.line('ACQ:SETT?')
            report['applied_status'] = scope.line('ACQ:STAT?')
            began = time.monotonic()
            for number in range(1, (1 if args.mode == 'held' else args.captures) + 1):
                before = scope.line('ACQ:FRAM?')
                armed = time.monotonic()
                force_sent = False
                if args.mode == 'capture':
                    scope.checked('SING')
                    if args.force:
                        time.sleep(.05)
                        if scope.line('TRIG:STAT?') != 'STOP':
                            try:
                                scope.checked('TFOR')
                                force_sent = True
                            except RuntimeError:
                                if scope.line('TRIG:STAT?') != 'STOP':
                                    raise
                    deadline = time.monotonic() + args.trigger_timeout
                    while True:
                        state = scope.line('TRIG:STAT?')
                        if state == 'STOP' and scope.line('ACQ:FRAM?') != before:
                            break
                        if time.monotonic() >= deadline:
                            raise TimeoutError('No new completed single capture before timeout')
                        time.sleep(.01)
                completed = time.monotonic()
                scope.send('WAV:SNAP')
                scope.send(f'WAV:SOUR CHAN{args.channel}')
                pre = scope.line('WAV:PRE?').split(',')
                if len(pre) != 10 or int(pre[2]) < 1:
                    raise ValueError('Invalid raw preamble')
                scope.checked(f'WAV:STOP {int(pre[2])}')
                started_read = time.monotonic()
                payload = scope.block('WAV:FRAM?')
                finished_read = time.monotonic()
                evidence = dict(armed_elapsed_s=armed-began, waiting_s=completed-armed,
                                transfer_s=finished_read-started_read, forced_by_collector=force_sent, force_requested=args.force,
                                trigger_proven=False)
                if 'CAPTURE' in report['capabilities']:
                    evidence['capture_metadata_csv'] = scope.line('WAV:CAP?')
                error = scope.line('SYST:ERR?')
                if not error.startswith('0,'):
                    raise RuntimeError('Capture failed validation: ' + error)
                saved = save_frame(args.output, number, payload, evidence, args.channel)
                saved['cycle_s'] = time.monotonic()-armed
                report['captures'].append(saved)
                write_json(args.output / 'session.json', report)
                print(f"Saved {number}: {saved['samples']} points, {saved['sample_rate_hz']/1e6:.2f} MS/s, "
                      f"{saved['duration_s']*1e3:.3f} ms, transfer {saved['transfer_s']:.3f}s, "
                      f"clip {saved['clipped_fraction']:.2%}", flush=True)
        except (Exception, KeyboardInterrupt) as exc:
            report['errors'].append(f'{type(exc).__name__}: {exc}')
            raise
        finally:
            if args.mode != 'inspect' and report.get('identity', '').startswith('OpenOSC,'):
                try:
                    restore_settings(scope, report['settings'], report.get('initial_state', 'STOP'))
                except Exception as exc:
                    report['errors'].append('Restore failed: ' + str(exc))
            report['finished_utc'] = utc_now()
            write_json(args.output / 'session.json', report)


if __name__ == '__main__':
    main()
