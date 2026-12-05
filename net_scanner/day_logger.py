"""Append-only desktop NET log, using host UTC/local and monotonic elapsed time.

No input captures are concatenated. Each row describes a single observation;
missed deadlines remain missing. Files are flushed every row and fsynced each
minute; a crash leaves ordinary readable CSV/JSONL, without claiming zero loss.
"""
import csv
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
from .grid_analysis import GridResult, Quality, json_safe


def _utc(value=None):
    value = value or datetime.now(timezone.utc)
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError('UTC reference must be timezone aware')
    return value.astimezone(timezone.utc)


class GridDayLogger:
    MAX_SECONDS = 86400
    COLUMNS = ['utc', 'local_time', 'elapsed_s', 'logged_elapsed_s', 'received_utc',
               'valid', 'flags', 'quality', 'sequence', 'channel', 'window_start_uptime_us',
               'window_end_uptime_us', 'samples', 'sample_rate_hz', 'analysis_duration_s',
               'resolution_hz', 'covered_s', 'coverage_pct', 'gaps', 'duplicates',
               'rms_v', 'fundamental_hz', 'volts_per_code', 'clipped_fraction'] + [
                   name for prefix, unit in [('am', 'pct'), ('fm', 'mhz'), ('residual', 'v')]
                   for name in (f'{prefix}_band_rms_{unit}', f'{prefix}_peak_hz',
                                f'{prefix}_peak_{unit}', f'{prefix}_noise_{unit}')]

    def __init__(self, output_dir, *, start_utc=None, interval_s=20, duration_s=86400,
                 save_spectra=True, save_raw=False):
        if not math.isfinite(duration_s) or not 1 <= duration_s <= self.MAX_SECONDS:
            raise ValueError('Session duration must be 1..86400 seconds')
        if not math.isfinite(interval_s) or not 1 <= interval_s <= self.MAX_SECONDS:
            raise ValueError('Invalid log interval')
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.start_utc = _utc(start_utc)
        self.interval_s, self.duration_s = float(interval_s), float(duration_s)
        self.save_raw = bool(save_raw)
        self.closed = False
        self.rows = self.gaps = self.duplicates = 0
        self.covered_us = 0
        self.last = None
        self.last_received_elapsed = -math.inf
        self.last_received_utc = ''
        self.last_end = self.last_start = None
        self.last_key = self.signature = None
        self.pending_flags = 0
        self.next_row = self.interval_s
        self.last_row = self.elapsed_s = self.last_sync = 0.0
        self._files = []
        self._rows_ready = []
        try:
            self.csv_file = self._open('measurements.csv')
            self.events = self._open('events.jsonl')
            self.spectra_file = self._open('spectra.jsonl') if save_spectra else None
            self.writer = csv.DictWriter(self.csv_file, fieldnames=self.COLUMNS, lineterminator='\n')
            self.writer.writeheader()
            self._event('started', 0, duration_s=self.duration_s, interval_s=self.interval_s,
                        units={'am':'percent', 'fm':'millihertz', 'residual':'volts'},
                        spectrum='sine peak', band='3..4 Hz RMS', timestamps='host UTC + local with offset; device sample uptime')
            self._flush(sync=True)
        except Exception:
            for stream in self._files:
                stream.close()
            raise

    def _open(self, name):
        stream = (self.output_dir / name).open('x', encoding='utf-8', newline='')
        self._files.append(stream)
        return stream

    def _check_time(self, elapsed_s):
        value = float(elapsed_s)
        if not math.isfinite(value) or value < self.elapsed_s:
            raise ValueError('Elapsed clock must be finite and monotonic')
        self.elapsed_s = value
        return min(value, self.duration_s)

    def _event(self, kind, elapsed_s, **data):
        # Explicit origin: scheduled timestamps are start UTC + monotonic elapsed.
        value = dict(type=kind, utc=(self.start_utc + timedelta(seconds=elapsed_s)).isoformat(), elapsed_s=elapsed_s, **data)
        self.events.write(json.dumps(json_safe(value), allow_nan=False, separators=(',', ':')) + '\n')

    def _flush(self, sync=False):
        for stream in self._files:
            stream.flush()
            if sync:
                os.fsync(stream.fileno())

    def record(self, result: GridResult, elapsed_s, *, received_utc=None, raw=None):
        """Observe an entire raw window and write any due 20-second rows.

        Return False for duplicates, discontinuous or changed-source captures.
        Their occurrence is retained in events/counts; stale/missing rows never
        reuse a result outside the ±deadline tolerance. Repeated raw windows do
        not increase coverage or update the last-fresh reception time.
        """
        if self.closed:
            raise RuntimeError('Logger is closed')
        elapsed = self._check_time(elapsed_s)
        if elapsed_s > self.duration_s:
            self.tick(elapsed_s)
            return False
        received = _utc(received_utc)
        start, end = result.timestamp_us, result.end_timestamp_us
        key = (result.sequence, start, end)
        signature = (result.channel, result.sample_rate_hz, result.volts_per_code if math.isfinite(result.volts_per_code) else None,
                     result.coupling, result.calibrated)
        accepted = True
        if not result.continuous or result.flags & Quality.Gap:
            self.gaps += 1
            self.pending_flags |= int(Quality.Gap)
            self._event('gap', elapsed, reason='capture not continuous', sequence=result.sequence)
            self.last = None
            accepted = False
        elif self.last_key == key or (self.last_end is not None and end <= self.last_end):
            self.duplicates += 1
            self.pending_flags |= int(Quality.Duplicate)
            self._event('duplicate', elapsed, sequence=result.sequence, window_start_uptime_us=start)
            accepted = False
        elif self.signature is not None and signature != self.signature:
            self.pending_flags |= int(Quality.InputChanged)
            self._event('input_changed', elapsed, sequence=result.sequence)
            # Do not let a valid old result stand in for the new configuration.
            self.last = None
            accepted = False
        elif end <= start or result.samples <= 0 or result.timestamp_us < 0:
            self.pending_flags |= int(Quality.InvalidInput)
            self._event('invalid_capture', elapsed, sequence=result.sequence)
            accepted = False
        if accepted:
            tolerance = max(3, round(2e6 / result.sample_rate_hz))
            gap = self.last_end is not None and (start > self.last_end + tolerance or start < self.last_start)
            if gap:
                self.gaps += 1
                self.pending_flags |= int(Quality.Gap)
                self._event('gap', elapsed, reason='nonoverlapping sample interval or capture restart',
                            previous_end_us=self.last_end, window_start_uptime_us=start)
            lower = max(start, self.last_end) if self.last_end is not None else start
            self.covered_us += max(0, end - lower)
            self.last_start, self.last_end, self.last_key, self.signature = start, end, key, signature
            self.last, self.last_received_elapsed = result, float(elapsed_s)
            self.last_received_utc = received.isoformat(timespec='milliseconds')
            self.pending_flags |= int(result.flags)
            if raw is not None and self.save_raw:
                raw_dir = self.output_dir / 'diagnostic-raw'
                raw_dir.mkdir(exist_ok=True)
                name = f'{result.timestamp_us:020d}-{result.sequence:010d}.u8'
                # Opt-in only: normal day logging never stores raw windows.
                payload = raw if isinstance(raw, (bytes, bytearray)) else bytes(raw)
                with (raw_dir / name).open('xb') as stream:
                    stream.write(payload)
        self.tick(elapsed_s)
        return accepted

    def tick(self, elapsed_s):
        """Call also on transport timeouts: elapsed time alone creates gap rows."""
        if self.closed:
            return
        elapsed = self._check_time(elapsed_s)
        while self.next_row <= elapsed and self.next_row <= self.duration_s:
            self._row(self.next_row, float(elapsed_s))
            self.next_row += self.interval_s
        if elapsed_s - self.last_sync >= 60:
            self._flush(sync=True)
            self.last_sync = float(elapsed_s)

    def note_duplicate(self, elapsed_s, sequence=None):
        """Record an unchanged transport frame without recomputing its FFT."""
        if self.closed:
            raise RuntimeError('Logger is closed')
        elapsed = self._check_time(elapsed_s)
        self.duplicates += 1
        self.pending_flags |= int(Quality.Duplicate)
        self._event('duplicate', elapsed, sequence=sequence)
        self.tick(elapsed_s)

    def _row(self, deadline, logged):
        r = self.last
        current = r is not None and deadline - 5 <= self.last_received_elapsed <= deadline + 3 and logged - self.last_received_elapsed <= 5
        valid = bool(current and r.valid)
        flags = self.pending_flags | (int(r.flags) if r else 0) | (0 if current else int(Quality.Stale))
        stamp = self.start_utc + timedelta(seconds=deadline)
        row = dict(utc=stamp.isoformat(timespec='milliseconds'), local_time=stamp.astimezone().isoformat(timespec='milliseconds'),
                   elapsed_s=deadline, logged_elapsed_s=logged, received_utc=self.last_received_utc,
                   valid=int(valid), flags=flags, quality='|'.join(flag.name for flag in Quality if flags & flag),
                   sequence=r.sequence if r else '', channel=r.channel if r else '',
                   window_start_uptime_us=r.timestamp_us if r else '', window_end_uptime_us=r.end_timestamp_us if r else '',
                   samples=r.samples if r else '', sample_rate_hz=r.sample_rate_hz if r else '',
                   analysis_duration_s=r.duration_seconds if r else '', resolution_hz=r.resolution_hz if r else '',
                   covered_s=self.covered_us / 1e6, coverage_pct=self.summary(logged)['coverage_pct'],
                   gaps=self.gaps, duplicates=self.duplicates,
                   rms_v=r.rms_volts if valid else None, fundamental_hz=r.fundamental_hz if valid else None,
                   volts_per_code=r.volts_per_code if r else None, clipped_fraction=r.clipped_fraction if r else None)
        for i, (prefix, unit) in enumerate([('am','pct'), ('fm','mhz'), ('residual','v')]):
            row.update({f'{prefix}_band_rms_{unit}':r.band_rms[i] if valid else None,
                        f'{prefix}_peak_hz':r.peak_hz[i] if valid else None,
                        f'{prefix}_peak_{unit}':r.peak_amplitude[i] if valid else None,
                        f'{prefix}_noise_{unit}':r.noise_floor[i] if valid else None})
        self.writer.writerow(json_safe(row))
        event = (r if r is not None else GridResult()).to_dict()
        event.pop('spectra', None)
        event.pop('frequencies_hz', None)
        event.update(valid=valid, flags=flags, quality=[flag.name for flag in Quality if flags & flag],
                     elapsed_s=deadline, logged_elapsed_s=logged, utc=row['utc'], local_time=row['local_time'],
                     coverage_pct=row['coverage_pct'], gaps=self.gaps, duplicates=self.duplicates)
        if not valid:
            event.update(rms_volts=None, fundamental_hz=None,
                         band_rms=[None]*3, peak_hz=[None]*3, peak_amplitude=[None]*3, noise_floor=[None]*3)
        self._rows_ready.append(event)
        if self.spectra_file is not None:
            data = dict(utc=row['utc'], elapsed_s=deadline, logged_elapsed_s=logged, valid=valid, flags=flags,
                        sequence=r.sequence if r else None, units=['percent_peak','millihertz_peak','volts_peak'],
                        frequencies_hz=r.frequencies_hz if valid else None, spectra=r.spectra if valid else None)
            self.spectra_file.write(json.dumps(json_safe(data), allow_nan=False, separators=(',', ':')) + '\n')
        self.rows += 1
        self.last_row = deadline
        self.pending_flags = 0
        self._flush()

    def summary(self, elapsed_s=None):
        elapsed = max(0, min(self.duration_s, self.elapsed_s if elapsed_s is None else float(elapsed_s)))
        return dict(elapsed_s=elapsed, coverage_pct=min(100.0, self.covered_us / (elapsed * 1e4)) if elapsed else 0.0,
                    covered_s=self.covered_us / 1e6, gaps=self.gaps, duplicates=self.duplicates, rows=self.rows,
                    complete=elapsed >= self.duration_s, output_dir=str(self.output_dir))

    def drain_rows(self):
        """New scheduled rows for GUI history, bounded to this day's row count."""
        rows, self._rows_ready = self._rows_ready, []
        return rows

    def close(self, elapsed_s=None, reason='stopped'):
        if self.closed:
            return
        elapsed_s = self.elapsed_s if elapsed_s is None else elapsed_s
        try:
            self.tick(elapsed_s)
            elapsed = min(float(elapsed_s), self.duration_s)
            if elapsed > self.last_row:
                self._row(elapsed, float(elapsed_s))
            self._event('stopped', elapsed, reason=reason, summary=self.summary(elapsed))
            self._flush(sync=True)
        finally:
            self.closed = True
            for stream in self._files:
                stream.close()
