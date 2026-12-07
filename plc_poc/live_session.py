"""Live OpenOSC PLC / HLC monitor. JSONL stdout; send STOP on stdin to restore and exit.

One serial owner, bounded asynchronous decoding, all captures retained on disk.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import queue
import sys
import threading
import time
import numpy as np
import serial
from capture_session import CP_CAPTURE_DEPTH, Scope, SETTINGS, parse_frame, save_frame, write_json, restore_settings, fast_cp_rate

MAX_WORKER_LINE = 1024 * 1024
# Offset from the measured low plateau in volts, pretrigger in percent.
# Short records need both the beginning of the preamble and the last symbol.
BEACON_TUNINGS = ((1.0, 20), (0.0, 38), (0.6, 25), (1.3, 20), (-0.2, 38))
HIGH_TUNINGS = ((1.3, 20), (.9, 20), (1.6, 32), (.5, 25), (1.1, 38))
PLATEAU_WAIT = .75
WORKER_TYPES = {'worker_ready', 'decode_start', 'beacon', 'link', 'protocol', 'error', 'worker_diagnostic'}


def emit(kind, **fields):
    fields.setdefault('timestamp', datetime.now(timezone.utc).isoformat(timespec='milliseconds'))
    print(json.dumps(dict(type=kind, **fields), allow_nan=False), flush=True)


def publish_event(kind, log, **data):
    """A disconnected GUI or full log disk must never prevent scope restoration."""
    data.setdefault('timestamp', datetime.now(timezone.utc).isoformat(timespec='milliseconds'))
    success = True
    try:
        emit(kind, **data)
    except (OSError, ValueError):
        success = False
    try:
        log.write(json.dumps(dict(type=kind, **data), allow_nan=False)+'\n')
        log.flush()
    except (OSError, ValueError):
        success = False
    return success


def decoder_worker(decoder_dir):
    from hlc_pipeline import HlcPipeline
    pipeline = HlcPipeline(decoder_dir)
    print(json.dumps(dict(type='worker_ready')), flush=True)
    last_job = None
    for line in sys.stdin:
        job = json.loads(line)
        last_job = job
        print(json.dumps(dict(type='decode_start', path=job['path'], sequence=job['sequence'])), flush=True)
        try:
            result, messages = pipeline.process(job)
        except Exception as exc:
            result = dict(status='error', error=str(exc), header_crc_ok=False, payload_crc_ok=False, payload_decoded=False, beacon=None)
            messages = []
        kind = 'beacon' if result.get('status') == 'valid_beacon' else 'link'
        write_json(Path(job['path']).with_suffix('.beacon.json' if kind == 'beacon' else '.link.json'), result)
        print(json.dumps(dict(type=kind, path=job['path'], sequence=job['sequence'],
                         received_utc=job['received_utc'], trigger_plateau=job.get('trigger_plateau'),
                         result=result), allow_nan=False), flush=True)
        for message in messages:
            print(json.dumps(dict(type='protocol', path=job['path'], sequence=job['sequence'],
                received_utc=job['received_utc'], message=message), allow_nan=False), flush=True)
    if last_job:
        for message in pipeline.flush():
            print(json.dumps(dict(type='protocol', path=last_job['path'], sequence=last_job['sequence'],
                received_utc=last_job['received_utc'], message=message), allow_nan=False), flush=True)


class DecoderQueue:
    def __init__(self, decoder_dir, event=emit):
        self.decoder_dir, self.event = str(decoder_dir), event
        self.active_at = None
        self.pending = self.deferred = self.valid = self.headers = self.messages = 0
        self.last_verified = {}
        self.start()
    def start(self):
        import subprocess
        self.results = queue.Queue(maxsize=128)
        self.worker_fault = threading.Event()
        self.start_at = time.monotonic()
        self.ready = False
        self.process = subprocess.Popen([sys.executable, str(Path(__file__).resolve()),
            '--decoder-worker', '--decoder-dir', self.decoder_dir], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        # A restarted worker must not receive late output from the old reader.
        results = self.results
        fault = self.worker_fault
        def read_output(stream, errors=False):
            while True:
                try:
                    line = stream.readline(MAX_WORKER_LINE + 1)
                    if not line: return
                    if len(line) > MAX_WORKER_LINE: raise ValueError('Worker line exceeds limit')
                    value = json.loads(line) if not errors else dict(type='worker_diagnostic', message=line.strip())
                    if not isinstance(value, dict) or value.get('type') not in WORKER_TYPES:
                        raise ValueError('Invalid decoder event')
                    if value['type'] in ('beacon', 'link') and not isinstance(value.get('result'), dict):
                        raise ValueError('Invalid capture result')
                    if value['type'] == 'protocol' and not isinstance(value.get('message'), dict):
                        raise ValueError('Invalid protocol result')
                    results.put_nowait(value)
                except (ValueError, TypeError, OSError, queue.Full):
                    fault.set()
                    return
        threading.Thread(target=read_output,args=(self.process.stdout,),daemon=True).start()
        threading.Thread(target=read_output,args=(self.process.stderr,True),daemon=True).start()
    def submit(self, job):
        if self.pending >= 4 or self.process.poll() is not None:
            self.deferred += 1
            return False
        self.process.stdin.write(json.dumps(job)+'\n');self.process.stdin.flush()
        self.pending += 1
        return True
    def poll(self, check=True):
        while True:
            try: value = self.results.get_nowait()
            except queue.Empty: break
            kind = value.pop('type')
            if kind == 'worker_ready':
                self.ready = True
                continue
            if kind == 'decode_start': self.active_at = time.monotonic()
            elif kind in ('beacon', 'link'):
                self.pending = max(0, self.pending-1)
                self.active_at = None
                result = value.get('result', {})
                self.headers += bool(result.get('header_crc_ok'))
                self.valid += bool(kind == 'beacon' and result.get('header_crc_ok') and result.get('payload_crc_ok') and result.get('payload_decoded'))
                if result.get('header_crc_ok') and (result.get('payload_crc_ok') or result.get('status') == 'valid_control_header'):
                    self.last_verified[value.get('trigger_plateau')] = time.monotonic()
            elif kind == 'protocol':
                self.messages += 1
            self.event(kind, **value)
        timed_out = self.active_at and time.monotonic()-self.active_at > 45
        startup_failed = not self.ready and time.monotonic()-self.start_at > 30
        if check and (timed_out or startup_failed or self.worker_fault.is_set() or self.process.poll() is not None):
            self.event('error', message='Decoder stopped, exceeded output limits or timed out; raw captures retained; restarting protocol session')
            self.deferred += self.pending
            self.pending = 0
            self.close()
            self.active_at = None
            self.start()
    def close(self):
        import subprocess
        if self.process.stdin and not self.process.stdin.closed: self.process.stdin.close()
        try: self.process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            try: self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill();self.process.wait(timeout=2)
        self.poll(check=False)
        self.deferred += self.pending
        self.pending = 0


class LiveScope:
    def __init__(self, scope, args):
        self.scope, self.args = scope, args
        self.modified = []
        self.original = {}
        self.initial_state = 'STOP'
        self.restored = False
    def prepare(self):
        s, a = self.scope, self.args
        identity = s.line('*IDN?')
        if not identity.startswith('OpenOSC,'): raise ValueError('Expected OpenOSC; refusing scope control')
        self.capabilities = s.line('SYST:CAP?')
        if 'CAPTURE' not in self.capabilities: raise ValueError('Install CP-PWM2 / PLC-CAP1 firmware with capture metadata first')
        self.initial_state = s.line('TRIG:STAT?')
        self.original = {key:s.line(key+'?') for key in SETTINGS}
        write_json(a.output/'original-settings.json', dict(identity=identity, capabilities=self.capabilities,
                   settings=self.original, state=self.initial_state))
        s.checked('STOP')
        changes = [('ACQ:INT',0),(f'CHAN{a.channel}:DISP',1),(f'CHAN{3-a.channel}:DISP',0),
                   (f'CHAN{a.channel}:COUP',a.coupling),(f'CHAN{a.channel}:PROB',1),
                   (f'CHAN{a.channel}:SCAL',a.scale),(f'CHAN{a.channel}:OFFS',a.offset),
                   ('TRIG:EDGE:SOUR',f'CHAN{a.channel}'),('TRIG:MODE','PULS'),('TRIG:EDGE:SLOP','NEG'),
                   ('TRIG:WHEN','LESS'),('TRIG:TIME:UPP','500ns'),('TRIG:EDGE:LEV',a.trigger_level or 0),
                   ('TRIG:EDGE:NREJ',0),('TRIG:POS',38),('ACQ:MDEP',a.depth),('TIM:SCAL','1e-6'),('ACQ:INT',1)]
        for key,value in changes:
            if self.original[key]=='NAN': raise ValueError('Cannot preserve '+key)
            self.modified.append(key)
            s.checked(f'{key} {value}')
        s.checked('RUN')
        self.sample_rate = fast_cp_rate(s)
        for command in ('WAV:MODE RAW','WAV:FORM BYTE','WAV:POIN 0','WAV:POIN:MODE STR','WAV:STAR 1'):
            s.checked(command)
        return identity
    def restore(self):
        if not self.original: return
        restore_settings(self.scope, self.original, self.initial_state)
        self.restored = True


class CaptureHealth:
    # ACQ:PROG? returns active, sequence, words, DataStatus. Firmware retries
    # transient faults, so give it two more status polls before restoring.
    FAULTS = {9: 'capture timeout', 10: 'capture overflow', 11: 'capture hardware error'}

    def __init__(self):
        self.consecutive_faults = 0

    def observe(self, progress):
        fields = progress.split(',')
        if len(fields) != 4:
            raise ValueError(f'Invalid ACQ:PROG? response: {progress}')
        fault = self.FAULTS.get(int(fields[3]))
        if not fault:
            self.consecutive_faults = 0
            return None
        self.consecutive_faults += 1
        if self.consecutive_faults >= 3:
            raise RuntimeError(f'Repeated scope {fault}; stopping live capture and restoring settings')
        return f'Scope {fault}; checking recovery'


def poll_trigger(scope, event):
    try:
        return scope.line('TRIG:STAT?')
    except TimeoutError:
        event('status', message='Waiting for USB; synchronizing with scope')
    # A late trigger reply can precede the identity. Drain through this
    # distinct response before requesting another status on the same stream.
    scope.send('*IDN?')
    for _ in range(3):
        reply = scope.port.read_until(b'\n', 8192)
        if reply.endswith(b'\n') and b'OpenOSC,' in reply:
            return scope.line('TRIG:STAT?')
    raise TimeoutError('Scope did not respond while recovering USB trigger status')


def drain_previous_reader(port):
    # Qt may close the port with the tail of a waveform still in flight.
    # Wait for a quiet interval before sending this session's first query.
    last_data = time.monotonic()
    deadline = last_data + 2
    while time.monotonic() - last_data < .15:
        if port.in_waiting:
            port.reset_input_buffer()
            last_data = time.monotonic()
        if time.monotonic() >= deadline:
            raise TimeoutError('USB waveform stream did not become idle')
        time.sleep(.015)


def snapshot(scope, channel):
    scope.send('WAV:SNAP')
    scope.send(f'WAV:SOUR CHAN{channel}')
    pre = scope.line('WAV:PRE?').split(',')
    if len(pre) != 10:
        raise ValueError('Invalid raw preamble')
    scope.checked('WAV:STOP ' + str(int(pre[2])))
    return scope.block('WAV:FRAM?')


def check_transfer(scope):
    error = scope.line('SYST:ERR?')
    if not error.startswith('0,'):
        raise RuntimeError(error)


def stage_capture(scope, evidence):
    scope.send('WAV:SNAP')
    cap = scope.line('WAV:CAP?')
    sequence = scope.line('WAV:BUFF:SAVE?')
    error = scope.line('SYST:ERR?')
    if sequence == 'NAN' and error.startswith('-200,'):
        return None  # The image viewer owns the staging RAM. The ADC still holds this frame.
    if not error.startswith('0,') or not sequence.isdecimal() or cap.split(',')[1:2] != [sequence]:
        raise RuntimeError(f'Could not stage matching frame ({sequence}, {cap}, {error})')
    return dict(evidence, capture_metadata_csv=cap)


def plateau_levels(channel):
    # Average complete groups across both ADC lanes and several RF cycles.
    # The lower quantile then selects the low PWM plateau despite the duty.
    codes = np.frombuffer(channel['raw'], dtype=np.uint8)
    groups = codes[:len(codes) // 64 * 64].reshape(-1, 64)
    if not len(groups):
        raise ValueError('Calibration record too short')
    codes = np.percentile(groups.mean(axis=1), [10, 99])
    return (codes - channel['yorg'] - channel['yref']) * channel['yinc']


def measure_plateaus(scope, stop, event):
    scope.checked('STOP')
    levels = []
    for delay in (.027, .043, .059):
        before = scope.line('ACQ:FRAM?')
        scope.checked('SING')
        if stop.wait(delay):
            return None
        if poll_trigger(scope, event) != 'STOP':
            try:
                scope.checked('TFOR')
            except RuntimeError:
                if poll_trigger(scope, event) != 'STOP':
                    raise
        deadline = time.monotonic() + 4
        while poll_trigger(scope, event) != 'STOP' or scope.line('ACQ:FRAM?') == before:
            if stop.wait(.02):
                return None
            if time.monotonic() >= deadline:
                raise TimeoutError('No fresh CH1 frame for trigger calibration')
        sequence, channels = parse_frame(snapshot(scope, 1))
        if str(sequence) != scope.line('ACQ:FRAM?') or str(sequence) == before or 1 not in channels:
            raise ValueError('Stale or missing CH1 calibration waveform')
        channel = channels[1]
        levels.append(plateau_levels(channel))
    low, high = float(min(v[0] for v in levels)), float(max(v[1] for v in levels))
    plateaus = {'low': low}
    if high - low > max(2, 12 * channel['yinc']):
        plateaus['high'] = high
    zero = channel['yorg'] + channel['yref']
    limits = ((1-zero)*channel['yinc'], (254-zero)*channel['yinc'])
    event('status', message='CH1 calibrated: ' + ', '.join(f'{k} {v:.1f} V' for k,v in plateaus.items()),
          calibration_plateaus_v=plateaus)
    return plateaus, limits


def trigger_settings(plateau, calibration, index):
    levels, (minimum, maximum) = calibration
    tunings = HIGH_TUNINGS if plateau == 'high' else BEACON_TUNINGS
    offset, position = tunings[index % len(tunings)]
    level = min(maximum, max(minimum, round(levels[plateau] + offset, 1)))
    return ('POS' if plateau == 'high' else 'NEG'), level, position


def set_trigger_voltage(scope, requested, bounds):
    level = min(bounds[1], max(bounds[0], requested))
    try:
        scope.checked(f'TRIG:EDGE:LEV {level:g}')
    except RuntimeError as exc:
        if ': -222,' not in str(exc):
            raise
        # The comparator and the exported interleaved record can have
        # different rails. Find the nearest accepted setting within one code.
        good, bad = 0., level
        scope.checked('TRIG:EDGE:LEV 0')
        while abs(bad - good) > .05:
            mid = (bad + good) / 2
            try:
                scope.checked(f'TRIG:EDGE:LEV {mid:g}')
                good = mid
            except RuntimeError as inner:
                if ': -222,' not in str(inner):
                    raise
                bad = mid
        bounds[int(level > 0)] = good
        scope.checked(f'TRIG:EDGE:LEV {good:g}')
    return float(scope.line('TRIG:EDGE:LEV?'))


def listen_stop(stop):
    for line in sys.stdin:
        if line.strip().upper() == 'STOP':
            stop.set()
            return
    stop.set()  # Parent disappeared: release the instrument instead of running orphaned.


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--port',required=True)
    ap.add_argument('--channel',type=int,choices=(1,),default=1)
    ap.add_argument('--output',type=Path,required=True)
    ap.add_argument('--decoder-dir',type=Path,required=True)
    ap.add_argument('--depth',type=int,choices=(65536,131072,262144,524288),default=CP_CAPTURE_DEPTH)
    ap.add_argument('--scale',type=float,choices=(1,2,2.5,5,10),default=2.5)
    ap.add_argument('--offset',type=float,default=-4.25)
    ap.add_argument('--coupling',choices=('AC','DC'),default='AC')
    ap.add_argument('--trigger-level',type=float,help='Fixed volts; default measures the low CP plateau automatically')
    ap.add_argument('--no-buffer', action='store_true', help='Download before rearming (comparison mode)')
    ap.add_argument('--seconds',type=float,default=0,help='Optional bounded session; 0 means until Stop')
    a=ap.parse_args()
    import math
    if not all(math.isfinite(x) for x in (a.offset,a.seconds)) or (a.trigger_level is not None and not math.isfinite(a.trigger_level)) or a.seconds<0:
        ap.error('settings must be finite and seconds nonnegative')
    if not a.decoder_dir.is_dir(): ap.error('receiver dependency directory missing')
    a.output.mkdir(parents=True,exist_ok=False)
    stop=threading.Event()
    threading.Thread(target=listen_stop,args=(stop,),daemon=True).start()
    decoder=None; device=None; port=None; count=0; failed=False
    began=time.monotonic()
    log=(a.output/'events.jsonl').open('w',encoding='utf-8')
    def event(kind,**data):
        nonlocal failed
        if not publish_event(kind, log, **data):
            failed = True
            stop.set()
    pending = None
    last_capture_status = 0.0
    def record(payload, evidence):
        nonlocal count, last_capture_status
        trigger = {key: evidence[key] for key in ('trigger_plateau', 'trigger_level_v',
                                                  'trigger_slope', 'trigger_position_percent')}
        metadata=save_frame(a.output,count+1,payload,evidence,a.channel)
        count+=1
        path=a.output/f"{count:04d}_seq{metadata['sequence']}.f32"
        queued=decoder.submit(dict(path=str(path),sequence=metadata['sequence'],
            received_utc=metadata['received_utc'],sample_rate_hz=metadata['sample_rate_hz'],channel=a.channel,**trigger))
        event('capture',path=str(path),sequence=metadata['sequence'],received_utc=metadata['received_utc'],
              sample_rate_hz=metadata['sample_rate_hz'],samples=metadata['samples'],clipped_fraction=metadata['clipped_fraction'],
              buffered=evidence['buffered'], overlap_armed=evidence['overlap_armed'], transfer_s=evidence['transfer_s'],
              queued=queued,captured=count,queue_depth=decoder.pending,deferred=decoder.deferred,**trigger)
        # A continuously triggered stream can skip the waiting-status branch entirely.
        now = time.monotonic()
        if now - last_capture_status >= 1:
            mode = 'buffered USB' if evidence['buffered'] else 'sequential USB'
            event('status', message=f"CH1 {metadata['sample_rate_hz']/1e6:g} MS/s - {mode}",
                  captured=count, queued=decoder.pending, deferred=decoder.deferred)
            last_capture_status = now
    def drain(overlap):
        nonlocal pending
        if pending is None:
            return
        evidence, pending = pending, None
        started = time.monotonic()
        payload = scope.block('WAV:BUFF:DATA?')
        evidence.update(transfer_s=time.monotonic()-started, buffered=True, overlap_armed=overlap)
        check_transfer(scope)
        record(payload, evidence)
    try:
        event('status',message='Opening scope and saving settings',path=str(a.output))
        port=serial.Serial(a.port,115200,timeout=3,write_timeout=3)
        drain_previous_reader(port)
        scope=Scope(port);device=LiveScope(scope,a)
        identity=device.prepare()
        event('status',message=f'CH1 {device.sample_rate/1e6:g} MS/s - settling analogue input',identity=identity)
        stop.wait(2)
        scope.checked('STOP')
        decoder=DecoderQueue(a.decoder_dir,event)
        buffered = not a.no_buffer and ';RAWBUF' in device.capabilities and a.depth <= 131072
        if buffered:
            scope.checked('WAV:BUFF:CLE')
            scope.checked(f'WAV:STOP {a.depth}')
        event('status', message='CH1 capture during USB transfer enabled' if buffered else
              'CH1 sequential USB capture', buffered=buffered)
        automatic = a.trigger_level is None
        indices = {'low': 0, 'high': 0}
        plateau = 'low'
        calibration = None
        next_check = 0
        applied = None
        first_arm = True
        health = CaptureHealth()
        bounds = [float('-inf'), float('inf')]
        use_history = {'low': False, 'high': False}
        while not stop.is_set() and (not a.seconds or time.monotonic()-began<a.seconds):
            decoder.poll()
            now = time.monotonic()
            if automatic and now >= next_check:
                stale = [p for p in indices if now - decoder.last_verified.get(p, float('-inf')) >= 16]
                if calibration is None or stale:
                    if calibration is not None:
                        for p in stale:
                            indices[p] += 1
                    drain(False)
                    calibration = measure_plateaus(scope, stop, event)
                    if calibration is None:
                        break
                next_check = time.monotonic() + 16
            if automatic:
                if plateau not in calibration[0]:
                    plateau = 'low'
                slope, level, position = trigger_settings(plateau, calibration, indices[plateau])
                if use_history[plateau]:
                    position = 78
                if (slope, level, position) != applied:
                    scope.checked(f'TRIG:EDGE:SLOP {slope}')
                    actual_level = set_trigger_voltage(scope, level, bounds)
                    scope.checked(f'TRIG:POS {position}')
                    applied = (slope, level, position)
                level = actual_level
            else:
                slope, level, position = 'NEG', a.trigger_level, 38
            if first_arm:
                write_json(a.output/'applied-settings.json',dict(settings=scope.line('ACQ:SETT?'), status=scope.line('ACQ:STAT?')))
                first_arm = False
            trigger = dict(trigger_plateau=plateau, trigger_level_v=level,
                           trigger_slope=slope, trigger_position_percent=position)
            before=scope.line('ACQ:FRAM?');armed=time.monotonic()
            scope.checked('SING')
            drain(True)
            last_status=0
            ready = False
            while not stop.is_set():
                decoder.poll()
                if a.seconds and time.monotonic()-began>=a.seconds: stop.set();break
                state=poll_trigger(scope, event)
                if state=='STOP' and scope.line('ACQ:FRAM?')!=before:
                    ready = True
                    break
                if automatic and (time.monotonic() >= next_check or
                                  ('high' in calibration[0] and time.monotonic()-armed >= PLATEAU_WAIT)):
                    break
                if time.monotonic()-last_status>=1:
                    progress = scope.line('ACQ:PROG?')
                    fault = health.observe(progress)
                    message = fault or f'CH1 {device.sample_rate/1e6:g} MS/s - {plateau} plateau, {slope} pulse at {level:g} V'
                    event('status',message=message,capture_progress=progress,captured=count,queued=decoder.pending,
                          deferred=decoder.deferred,valid_beacons=decoder.valid,protocol_messages=decoder.messages,**trigger)
                    last_status=time.monotonic()
                stop.wait(.02)
            if stop.is_set(): break
            if automatic:
                use_history[plateau] = not use_history[plateau]
                if 'high' in calibration[0]:
                    plateau = 'high' if plateau == 'low' else 'low'
            if not ready:
                scope.checked('STOP')
                continue
            health = CaptureHealth()
            completed=time.monotonic()
            evidence = dict(armed_elapsed_s=armed-began, waiting_s=completed-armed,
                            forced_by_collector=False, trigger_proven=False, **trigger)
            if buffered:
                pending = stage_capture(scope, evidence)
                if pending is not None:
                    continue
            started = time.monotonic()
            payload = snapshot(scope, a.channel)
            evidence.update(capture_metadata_csv=scope.line('WAV:CAP?'), buffered=False,
                            overlap_armed=False, transfer_s=time.monotonic()-started)
            check_transfer(scope)
            record(payload, evidence)
            decoder.poll()
    except (Exception,KeyboardInterrupt) as exc:
        failed=True
        event('error',message=f'{type(exc).__name__}: {exc}')
    finally:
        event('status',message='Stopping and restoring scope settings')
        if pending is not None:
            try: drain(False)
            except Exception as exc:
                failed=True;event('error',message='Final buffered transfer failed: '+str(exc))
        if device:
            try: device.restore()
            except Exception as exc:
                failed=True;event('error',message='Scope restore failed: '+str(exc))
        if port: port.close()
        if decoder: decoder.close()
        event('stopped',restored=bool(device and device.restored),captured=count,path=str(a.output),failed=failed)
        log.close()
    return int(failed)


if __name__=='__main__':
    if '--decoder-worker' in sys.argv:
        worker_parser=argparse.ArgumentParser()
        worker_parser.add_argument('--decoder-worker',action='store_true')
        worker_parser.add_argument('--decoder-dir',required=True)
        decoder_worker(worker_parser.parse_args().decoder_dir)
    else:
        raise SystemExit(main())
