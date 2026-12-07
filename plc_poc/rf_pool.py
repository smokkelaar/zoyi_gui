"""Parallel stateless HomePlug RF decoding and ordered MAC/protocol delivery."""
from collections import deque
from dataclasses import dataclass
import json
import multiprocessing
import os
import sys
from pathlib import Path
import time

from decode_link import decode_link
from hlc_pipeline import HlcPipeline


def decode_rf(job, decoder_dir):
    return decode_link(job['path'], job['sample_rate_hz'], decoder_dir,
                       channel=job.get('channel', 2), highpass_hz=1_800_000)


def failure(message):
    return dict(status='error', error=str(message), header_crc_ok=False,
                payload_crc_ok=False, payload_decoded=False, beacon=None)


@dataclass
class Work:
    job: dict
    attempt: int = 0


class DecoderQueue:
    def __init__(self, decoder_dir, event, workers=None):
        self.decoder_dir, self.event = str(decoder_dir), event
        self.workers = workers or max(1, min(4, (os.cpu_count() or 2) - 1))
        self.waiting = deque()
        self.active = deque()
        self.pipeline = HlcPipeline(decoder_dir)
        self.pool = self.new_pool()
        self.last_job = None
        self.last_verified = {}
        self.valid = self.headers = self.messages = self.processed = self.errors = 0

    def new_pool(self):
        # spawn keeps the parent's USB handle and protocol state out of workers.
        context = multiprocessing.get_context('spawn')
        if sys.platform == 'win32' and Path(sys.executable).name.lower() == 'python.exe':
            windowless = Path(sys.executable).with_name('pythonw.exe')
            if windowless.is_file():
                context.set_executable(str(windowless))
        return context.Pool(self.workers)

    @property
    def pending(self):
        return len(self.active) + len(self.waiting)

    @property
    def deferred(self):
        return len(self.waiting)

    def submit(self, job):
        # Only small references wait here. Waveforms already reside on disk.
        self.waiting.append(Work(job))
        return True

    def dispatch(self):
        while self.waiting and len(self.active) < self.workers * 2:
            work = self.waiting.popleft()
            result = self.pool.apply_async(decode_rf, (work.job, self.decoder_dir))
            self.active.append((work, result, time.monotonic()))
            self.event('decode_start', path=work.job['path'], sequence=work.job['sequence'])

    def finish(self, job, rf):
        self.last_job = job
        fields = {k: job[k] for k in ('path', 'sequence', 'received_utc', 'trigger_plateau') if k in job}
        try:
            result, messages = self.pipeline.accept(job, rf)
        except Exception as exc:
            result, messages = failure(exc), []
        verified = (result.get('status') == 'valid_beacon' and result.get('header_crc_ok')
                    and result.get('payload_crc_ok') and result.get('payload_decoded') and
                    isinstance(result.get('beacon'), dict))
        kind = 'beacon' if verified else 'link'
        path = Path(job['path']).with_suffix('.' + kind + '.json')
        temp = path.with_suffix(path.suffix + '.tmp')
        temp.write_text(json.dumps(result, indent=2, allow_nan=False)+'\n', encoding='utf-8')
        temp.replace(path)
        self.processed += 1
        self.headers += bool(result.get('header_crc_ok'))
        self.valid += bool(verified)
        self.errors += result.get('status') == 'error'
        if result.get('header_crc_ok') and (result.get('payload_crc_ok') or result.get('status') == 'valid_control_header'):
            self.last_verified[job.get('trigger_plateau')] = time.monotonic()
        self.event(kind, result=result, **fields)
        for message in messages:
            self.messages += 1
            self.event('protocol', message=message, **fields)

    def poll(self):
        self.dispatch()
        while self.active:
            work, future, started = self.active[0]
            if not future.ready():
                if time.monotonic() - started < 90:
                    break
                # A worker may have died without completing its result. Retry the
                # outstanding waveforms in order, never the committed stream prefix.
                self.pool.terminate()
                self.pool.join()
                self.active.popleft()
                retry = [entry[0] for entry in self.active]
                self.active.clear()
                if work.attempt == 0:
                    work.attempt += 1
                    retry.insert(0, work)
                else:
                    self.finish(work.job, failure('RF decoder timed out twice'))
                self.waiting.extendleft(reversed(retry))
                self.event('warning', message='RF decoder timed out; restarting workers')
                self.pool = self.new_pool()
                break
            self.active.popleft()
            try:
                rf = future.get()
            except Exception as exc:
                rf = failure(exc)
            self.finish(work.job, rf)
        self.dispatch()

    def close(self):
        last_notice = float('-inf')
        try:
            while self.pending:
                if time.monotonic() - last_notice >= 1:
                    self.event('status', message=f'Finishing saved captures: {self.pending} remaining',
                               queued=self.pending, deferred=self.deferred)
                    last_notice = time.monotonic()
                self.poll()
                if self.pending:
                    time.sleep(.02)
            if self.last_job:
                for message in self.pipeline.flush():
                    self.messages += 1
                    self.event('protocol', path=self.last_job['path'], sequence=self.last_job['sequence'],
                               received_utc=self.last_job['received_utc'], message=message)
            self.pool.close()
        except BaseException:
            self.pool.terminate()
            raise
        finally:
            self.pool.join()
