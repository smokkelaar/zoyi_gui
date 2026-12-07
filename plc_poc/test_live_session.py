"""Hardware-free checks of live ownership, restoration and decoder boundaries."""
import io
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import live_session as live


class FakeScope:
    def __init__(self, state='WAIT', fail_command=None):
        self.state = state
        self.fail_command = fail_command
        self.commands = []
        self.settings = {key: '0' for key in live.SETTINGS}
        self.settings.update({'ACQ:INT': '1', 'ACQ:MDEP': '524288',
                              'CHAN1:DISP': '1', 'CHAN2:DISP': '0',
                              'CHAN1:COUP': 'DC', 'CHAN2:COUP': 'DC',
                              'CHAN1:PROB': '10', 'CHAN2:PROB': '1',
                              'CHAN1:SCAL': '1', 'CHAN2:SCAL': '5',
                              'CHAN2:OFFS': '2', 'TRIG:SWE': 'NORM',
                              'TRIG:MODE': 'EDGE', 'TRIG:EDGE:SOUR': 'CHAN1',
                              'TRIG:EDGE:SLOP': 'POS', 'TRIG:EDGE:LEV': '18',
                              'TIM:SCAL': '1e-4'})
        self.original = self.settings.copy()

    def line(self, command):
        if command == '*IDN?': return 'OpenOSC,ZT703S,TEST,PLC-CAP1'
        if command == 'SYST:CAP?': return 'CAPTURE'
        if command == 'TRIG:STAT?': return self.state
        if command == 'ACQ:INT:STAT?': return self.settings['ACQ:INT'] + ',0'
        if command == 'ACQ:SRAT?': return '2e8'
        return self.settings[command[:-1]]

    def checked(self, command):
        self.commands.append(command)
        if command in ('STOP', 'RUN'):
            self.state = command
            return
        key, value = command.split(' ', 1)
        proposed = dict(self.settings, **{key: value})
        # Firmware rejects an interleave mode with both channels enabled.
        if proposed['ACQ:INT'] == '1' and (proposed['CHAN1:DISP'] != '1' or proposed['CHAN2:DISP'] != '0'):
            raise RuntimeError('invalid interleave/channel combination')
        if key == 'TRIG:EDGE:SOUR' and proposed[value + ':DISP'] != '1':
            raise RuntimeError('SCPI -221: trigger source must be enabled')
        if key == 'TRIG:EDGE:LEV':
            channel = proposed['TRIG:EDGE:SOUR']
            scale = float(proposed[channel + ':SCAL'])
            offset = float(proposed[channel + ':OFFS'])
            probe = float(proposed[channel + ':PROB'])
            if not (-4.88 * scale - offset) * probe <= float(value) <= (4.842 * scale - offset) * probe:
                raise RuntimeError('SCPI -222: explicit trigger voltage is outside ADC range')
        self.settings[key] = value
        if key.endswith(':DISP') and value == '0' and self.settings['TRIG:EDGE:SOUR'] == key[:-5]:
            self.settings['TRIG:EDGE:SOUR'] = 'CHAN2' if key.startswith('CHAN1') else 'CHAN1'
        if command == self.fail_command:
            self.fail_command = None
            raise TimeoutError('simulated lost acknowledgement after applying setting')


class BufferedCaptureTests(unittest.TestCase):
    def test_stage_identifies_busy_ram_and_rejects_stale_metadata(self):
        scope = Mock()
        cap = '1,123,1000,65536,200000000,1,1,0,120,1'
        for seq, error, expected in [('123','0,OK',True), ('NAN','-200,busy',False)]:
            scope.line.side_effect = [cap, seq, error]
            frame = live.stage_capture(scope, {})
            self.assertEqual(frame is not None, expected)
            if frame:
                self.assertEqual(frame['capture_metadata_csv'], cap)
        for seq, error in [('122','0,OK'), ('NAN','-221,wrong mode')]:
            scope.line.side_effect = [cap, seq, error]
            with self.assertRaises(RuntimeError):
                live.stage_capture(scope, {})

    def test_pipeline_order_and_final_drain(self):
        # Stop either after the next arm or immediately after staging the first capture.
        from contextlib import ExitStack
        for stop_at_stage, supports_buffer in ((False, True), (True, True), (False, False)):
            with self.subTest(stop_at_stage=stop_at_stage, supports_buffer=supports_buffer), ExitStack() as stack:
                root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
                stop = threading.Event()
                stack.enter_context(patch.object(live.threading, 'Event', return_value=stop))
                stack.enter_context(patch.object(live.threading, 'Thread'))
                stack.enter_context(patch.object(stop, 'wait', return_value=False))
                stack.enter_context(patch.object(live, 'drain_previous_reader'))
                stack.enter_context(patch.object(live.serial, 'Serial'))
                inst = stack.enter_context(patch.object(live, 'LiveScope')).return_value
                inst.capabilities = 'CAPTURE;RAWBUF' if supports_buffer else 'CAPTURE'
                inst.sample_rate = 200e6
                inst.prepare.return_value = 'OpenOSC'
                stack.enter_context(patch.object(live, 'publish_event', return_value=True))
                stack.enter_context(patch.object(live, 'DecoderQueue'))
                scope = stack.enter_context(patch.object(live, 'Scope')).return_value
                order = []
                frames = iter(['10', '11', '11'])
                def line(cmd):
                    if cmd == 'ACQ:FRAM?': return next(frames)
                    if cmd == 'TRIG:STAT?': return 'STOP'
                    if cmd == 'WAV:CAP?': return '1,11,1000,65536,200000000,1,1,0,120,1'
                    if cmd == 'WAV:BUFF:SAVE?':
                        order.append('stage')
                        if stop_at_stage: stop.set()
                        return '11'
                    return '0,OK'
                scope.line.side_effect = line
                scope.checked.side_effect = lambda cmd: order.append('arm') if cmd=='SING' else None
                scope.block.side_effect = lambda cmd: order.append(cmd) or b'samples'
                stack.enter_context(patch.object(live, 'snapshot', side_effect=lambda *a: order.append('direct') or b'samples'))
                def save(folder, count, payload, evidence, channel):
                    self.assertEqual(payload, b'samples')
                    self.assertEqual(evidence['overlap_armed'], supports_buffer and not stop_at_stage)
                    stop.set()
                    return dict(sequence=11, received_utc='test', sample_rate_hz=200e6, samples=65536, clipped_fraction=0)
                stack.enter_context(patch.object(live, 'save_frame', side_effect=save))
                stack.enter_context(patch.object(live.sys, 'argv', ['live', '--port','test','--decoder-dir',
                    str(root),'--output',str(root/'run'),'--trigger-level','0']))
                self.assertEqual(live.main(), 0)
                expected = ['arm', 'stage'] + ([] if stop_at_stage else ['arm']) + ['WAV:BUFF:DATA?']
                self.assertEqual(order, expected if supports_buffer else ['arm','direct'])
                inst.restore.assert_called_once()


class CaptureHealthTests(unittest.TestCase):
    def test_waveform_tail_drains_before_identity_query(self):
        port = Mock(in_waiting=36)
        port.reset_input_buffer.side_effect = lambda: setattr(port, 'in_waiting', 0)
        with patch.object(live.time, 'monotonic', side_effect=[0, .01, .02, .03, .04, .05, .18]), \
             patch.object(live.time, 'sleep'):
            live.drain_previous_reader(port)
        port.reset_input_buffer.assert_called_once_with()

    def test_both_plateaus_are_independent_of_pwm_duty_and_lane_offset(self):
        for duty in (.05, .266, .75):
            low = [100, 108] * 32
            high = [200, 208] * 32
            raw = bytes(low * (100 - int(duty * 100)) + high * int(duty * 100))
            channel = dict(raw=raw, yorg=0, yref=128, yinc=.1)
            lower, upper = live.plateau_levels(channel)
            self.assertAlmostEqual(-2.4, lower)
            self.assertAlmostEqual(7.6, upper)

    def test_calibration_uses_fresh_frames_and_skips_high_only_window(self):
        scope, event, stop = Mock(), Mock(), Mock()
        stop.wait.return_value = False
        scope.line.side_effect = ['10', '11', '11', '11', '12', '12', '12', '13', '13']
        frames = [(i, {1: dict(raw=bytes([code])*128, yorg=0, yref=128, yinc=.1)})
                  for i, code in [(11, 225), (12, 107), (13, 106)]]
        with patch.object(live, 'poll_trigger', return_value='STOP'), \
             patch.object(live, 'snapshot'), patch.object(live, 'parse_frame', side_effect=frames):
            calibration = live.measure_plateaus(scope, stop, event)
            self.assertAlmostEqual(-2.2, calibration[0]['low'])
            self.assertAlmostEqual(9.7, calibration[0]['high'])
            self.assertEqual(('NEG', -2.2, 38), live.trigger_settings('low', calibration, 1))
            self.assertEqual(('POS', 11.0, 20), live.trigger_settings('high', calibration, 0))
        event.assert_called_once()

    def test_flat_input_has_one_profile_and_high_trigger_stays_in_range(self):
        scope, event, stop = Mock(), Mock(), Mock()
        stop.wait.return_value = False
        scope.line.side_effect = ['10','11','11','11','12','12','12','13','13']
        ch = dict(raw=bytes([100])*128, yorg=0, yref=128, yinc=.1)
        with patch.object(live, 'poll_trigger', return_value='STOP'), \
             patch.object(live, 'snapshot'), patch.object(live, 'parse_frame', side_effect=[(i,{1:ch}) for i in (11,12,13)]):
            self.assertEqual({'low'}, set(live.measure_plateaus(scope, stop, event)[0]))
        self.assertEqual(('POS', 12.6, 20), live.trigger_settings('high', ({'high':12.5}, (-12.7,12.6)), 0))

    def test_comparator_limit_is_cached_and_other_errors_propagate(self):
        scope = Mock()
        def accept(command):
            level = float(command.split()[-1])
            if level > 15.5:
                raise RuntimeError(f'{command}: -222,"Data out of range"')
            scope.line.return_value = str(level)
        scope.checked.side_effect = accept
        bounds = [float('-inf'), float('inf')]
        v = live.set_trigger_voltage(scope, 19, bounds)
        self.assertTrue(15.45 <= v <= 15.5)
        scope.checked.reset_mock()
        self.assertEqual(v, live.set_trigger_voltage(scope, 20, bounds))
        scope.checked.assert_called_once()
        scope.checked.side_effect = TimeoutError('USB')
        with self.assertRaises(TimeoutError):
            live.set_trigger_voltage(scope, 14, bounds)

    def test_missing_trigger_reply_resynchronizes_after_late_reply(self):
        scope, event = Mock(), Mock()
        scope.line.side_effect = [TimeoutError(), 'STOP']
        scope.port.read_until.side_effect = [b'WAIT\n', b'OpenOSC,ZT703S,TEST,PLC-CAP1\n']
        self.assertEqual('STOP', live.poll_trigger(scope, event))
        scope.send.assert_called_once_with('*IDN?')
        self.assertEqual(2, scope.port.read_until.call_count)
        event.assert_called_once()

    def test_missing_scope_fails_after_bounded_wait(self):
        scope = Mock()
        scope.line.side_effect = TimeoutError()
        scope.port.read_until.return_value = b''
        with self.assertRaisesRegex(TimeoutError, 'recovering USB'):
            live.poll_trigger(scope, Mock())
        self.assertEqual(3, scope.port.read_until.call_count)

    def test_compact_depth_and_real_progress_replies(self):
        self.assertEqual(131072, live.CP_CAPTURE_DEPTH)
        health = live.CaptureHealth()
        self.assertIn('hardware error', health.observe('0,2354,0,11'))
        self.assertIsNone(health.observe('1,2355,4096,0'))
        for code in (9, 10):
            self.assertIn('checking recovery', health.observe(f'0,2356,0,{code}'))
        with self.assertRaisesRegex(RuntimeError, 'restoring settings'):
            health.observe('0,2357,0,11')
        with self.assertRaises(ValueError):
            health.observe('NAN')


class LiveScopeTests(unittest.TestCase):
    def make_device(self, directory, scope):
        args = SimpleNamespace(output=Path(directory), channel=1, coupling='AC',
                               scale=2.5, offset=-4.25, trigger_level=-5.2, depth=262144)
        return live.LiveScope(scope, args)

    def test_restores_interleave_after_channels_and_depth(self):
        with tempfile.TemporaryDirectory() as directory:
            scope = FakeScope()
            device = self.make_device(directory, scope)
            device.prepare()
            self.assertEqual(200_000_000, device.sample_rate)
            self.assertEqual("1", scope.settings["ACQ:INT"])
            before_restore = len(scope.commands)
            device.restore()
            for key, value in scope.original.items():
                self.assertEqual(value, scope.settings[key], key)
            commands = scope.commands[before_restore:]
            self.assertEqual('STOP', commands[0])
            self.assertLess(commands.index('CHAN2:DISP 0'), commands.index('ACQ:INT 1'))
            self.assertLess(commands.index('ACQ:MDEP 524288'), commands.index('ACQ:INT 1'))
            self.assertLess(commands.index('CHAN1:DISP 1'), commands.index('TRIG:EDGE:SOUR CHAN1'))
            self.assertLess(commands.index('TRIG:EDGE:SOUR CHAN1'), commands.index('TRIG:EDGE:LEV 18'))
            self.assertEqual('RUN', commands[-1])
            self.assertTrue(device.restored)
            saved = json.loads((Path(directory)/'original-settings.json').read_text())
            self.assertEqual(scope.original, saved['settings'])

    def test_failure_to_reach_fast_rate_restores_original_ch2(self):
        with tempfile.TemporaryDirectory() as directory:
            scope = FakeScope()
            scope.settings.update({'ACQ:INT': '0', 'CHAN1:DISP': '0', 'CHAN2:DISP': '1',
                                   'TRIG:EDGE:SOUR': 'CHAN2', 'TRIG:EDGE:LEV': '0'})
            original = scope.settings.copy()
            read = scope.line
            device = self.make_device(directory, scope)
            with patch.object(scope, 'line', side_effect=lambda q: '1e8' if q == 'ACQ:SRAT?' else read(q)):
                with self.assertRaisesRegex(ValueError, '100 MS/s'):
                    device.prepare()
                device.restore()
            self.assertEqual(original, scope.settings)

    def test_partial_prepare_restores_setting_even_after_lost_ack(self):
        with tempfile.TemporaryDirectory() as directory:
            scope = FakeScope(state='STOP', fail_command='CHAN1:OFFS -4.25')
            device = self.make_device(directory, scope)
            with self.assertRaises(TimeoutError): device.prepare()
            self.assertEqual('-4.25', scope.settings['CHAN1:OFFS'])
            self.assertEqual('CHAN1', scope.settings['TRIG:EDGE:SOUR'])
            self.assertNotIn('TRIG:EDGE:SOUR', device.modified)
            self.assertNotIn('TRIG:EDGE:LEV', device.modified)
            # Changing the active channel/frontend can adjust its trigger implicitly,
            # even before prepare reaches the explicit source/level commands.
            scope.settings['TRIG:EDGE:LEV'] = '1.5'
            device.restore()
            for key, value in scope.original.items():
                self.assertEqual(value, scope.settings[key], key)
            self.assertNotIn('RUN', scope.commands)
            self.assertTrue(device.restored)

    def test_rejects_other_instrument_without_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            scope = FakeScope()
            device = self.make_device(directory, scope)
            with patch.object(scope, 'line', return_value='OtherScope'):
                with self.assertRaises(ValueError): device.prepare()
            device.restore()
            self.assertEqual([], scope.commands)

    def test_stop_command_and_parent_eof_both_release_owner(self):
        for text in ('  stop  \nignored\n', '', 'unknown command\n'):
            with self.subTest(text=text):
                stop = threading.Event()
                with patch.object(live.sys, 'stdin', io.StringIO(text)):
                    live.listen_stop(stop)
                self.assertTrue(stop.is_set())


class FailingSink(io.StringIO):
    def __init__(self, operation, error):
        super().__init__()
        self.operation, self.error = operation, error

    def write(self, text):
        if self.operation == 'write': raise self.error
        return super().write(text)

    def flush(self):
        if self.operation == 'flush': raise self.error
        return super().flush()


class EventOutputTests(unittest.TestCase):
    def test_healthy_sinks_receive_same_event(self):
        stdout, log = io.StringIO(), io.StringIO()
        with patch.object(live.sys, 'stdout', stdout):
            self.assertTrue(live.publish_event('status', log, message='Restoring settings'))
        emitted, saved = json.loads(stdout.getvalue()), json.loads(log.getvalue())
        self.assertEqual(emitted, saved)
        self.assertEqual('status', saved['type'])
        self.assertEqual('Restoring settings', saved['message'])
        self.assertIn('timestamp', saved)

    def test_closed_parent_stdout_preserves_disk_log_without_raising(self):
        for operation in ('write', 'flush'):
            for error in (BrokenPipeError('parent gone'), ValueError('closed stream')):
                with self.subTest(operation=operation, error=type(error).__name__):
                    log = io.StringIO()
                    stdout = FailingSink(operation, error)
                    with patch.object(live.sys, 'stdout', stdout):
                        self.assertFalse(live.publish_event('status', log, message='Restoring settings'))
                    self.assertEqual('Restoring settings', json.loads(log.getvalue())['message'])

    def test_disk_log_failure_preserves_parent_event_without_raising(self):
        for operation in ('write', 'flush'):
            for error in (OSError('disk full'), ValueError('closed stream')):
                with self.subTest(operation=operation, error=type(error).__name__):
                    stdout = io.StringIO()
                    log = FailingSink(operation, error)
                    with patch.object(live.sys, 'stdout', stdout):
                        self.assertFalse(live.publish_event('stopped', log, restored=True))
                    self.assertTrue(json.loads(stdout.getvalue())['restored'])

    def test_both_failed_sinks_do_not_interrupt_cleanup(self):
        stdout = FailingSink('write', BrokenPipeError('parent gone'))
        log = FailingSink('write', OSError('disk full'))
        with patch.object(live.sys, 'stdout', stdout):
            self.assertFalse(live.publish_event('status', log, message='Restoring settings'))


class FakeProcess:
    def __init__(self):
        self.stdin, self.stdout, self.stderr = io.StringIO(), io.StringIO(), io.StringIO()
        self.returncode = None
    def poll(self): return self.returncode
    def wait(self, timeout=None): self.returncode = 0; return 0


class HeldThread:
    instances = []
    def __init__(self, target, args=(), **kwargs):
        self.target, self.args = target, args
        self.instances.append(self)
    def start(self): pass
    def run(self): self.target(*self.args)


class DecoderQueueTests(unittest.TestCase):
    def setUp(self):
        HeldThread.instances = []
        self.processes, self.events = [], []
        def popen(*args, **kwargs):
            process = FakeProcess()
            self.processes.append(process)
            return process
        self.patches = [patch('subprocess.Popen', side_effect=popen),
                        patch.object(live.threading, 'Thread', HeldThread)]
        for item in self.patches: item.start()
        self.decoder = live.DecoderQueue('test-decoder', lambda kind, **data: self.events.append((kind, data)))
    def tearDown(self):
        self.decoder.close()
        for item in reversed(self.patches): item.stop()
    def job(self, sequence=1):
        return dict(path='capture.f32', sequence=sequence, sample_rate_hz=100e6, received_utc='test')

    def test_bounded_queue_defers_without_sending_fifth_job(self):
        for sequence in range(4): self.assertTrue(self.decoder.submit(self.job(sequence)))
        self.assertFalse(self.decoder.submit(self.job(4)))
        sent = [json.loads(line) for line in self.processes[0].stdin.getvalue().splitlines()]
        self.assertEqual(list(range(4)), [job['sequence'] for job in sent])
        self.assertEqual(4, self.decoder.pending)
        self.assertEqual(1, self.decoder.deferred)

    def test_only_complete_crc_valid_result_increments_valid_count(self):
        variants = [dict(header_crc_ok=True, payload_crc_ok=False, payload_decoded=False),
                    dict(header_crc_ok=True, payload_crc_ok=True, payload_decoded=False),
                    dict(header_crc_ok=True, payload_crc_ok=True, payload_decoded=True)]
        for sequence, result in enumerate(variants):
            self.decoder.submit(self.job(sequence))
            self.decoder.results.put(dict(type='beacon', result=result, sequence=sequence))
        self.decoder.poll()
        self.assertEqual(3, self.decoder.headers)
        self.assertEqual(1, self.decoder.valid)
        self.assertEqual(0, self.decoder.pending)

    def test_dead_worker_restarts_and_old_reader_cannot_inject_new_results(self):
        old_results = self.decoder.results
        old_reader = HeldThread.instances[0]
        old_reader.args[0].write('{"type":"beacon","sequence":999,"result":{}}\n')
        old_reader.args[0].seek(0)
        self.decoder.submit(self.job())
        self.processes[0].returncode = 1
        self.decoder.poll()
        self.assertEqual(2, len(self.processes))
        self.assertEqual(0, self.decoder.pending)
        self.assertEqual(1, self.decoder.deferred)
        old_reader.run()  # A delayed reader completes after the replacement starts.
        self.assertTrue(self.decoder.results.empty())
        self.assertEqual(999, old_results.get_nowait()['sequence'])
        self.assertTrue(any(kind == 'error' for kind, _ in self.events))

    def test_worker_that_never_becomes_ready_is_restarted(self):
        self.decoder.submit(self.job())
        with patch.object(live.time, 'monotonic', return_value=self.decoder.start_at + 31):
            self.decoder.poll()
        self.assertEqual(2, len(self.processes))
        self.assertEqual(1, self.decoder.deferred)
        self.assertEqual(0, self.decoder.pending)
        self.assertTrue(any(kind == 'error' for kind, _ in self.events))

    def test_link_completes_capture_but_protocol_events_do_not_count_as_beacons(self):
        self.decoder.submit(self.job())
        self.decoder.results.put(dict(type='link',result=dict(header_crc_ok=True,payload_crc_ok=True,payload_decoded=True)))
        for _ in range(3):self.decoder.results.put(dict(type='protocol',message=dict(protocol='SLAC')))
        self.decoder.poll()
        self.assertEqual(self.decoder.pending,0)
        self.assertEqual(self.decoder.headers,1)
        self.assertEqual(self.decoder.valid,0)
        self.assertEqual(self.decoder.messages,3)

    def test_malformed_worker_objects_are_rejected_and_restarted(self):
        stream=self.processes[0].stdout
        stream.write('[1,2,3]\n');stream.seek(0)
        HeldThread.instances[0].run()
        self.assertTrue(self.decoder.worker_fault.is_set())
        self.decoder.poll()
        self.assertEqual(len(self.processes),2)

    def test_worker_lines_and_event_queue_are_bounded(self):
        for output in ('x'*(live.MAX_WORKER_LINE+1),'{"type":"worker_ready"}\n'*129):
            stream=self.processes[-1].stdout
            stream.write(output);stream.seek(0)
            HeldThread.instances[-2].run()
            self.assertTrue(self.decoder.worker_fault.is_set())
            self.assertLessEqual(self.decoder.results.qsize(),128)
            self.decoder.poll()


if __name__ == '__main__': unittest.main()
