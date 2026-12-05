# NET scanner — live desktop analysis and 24-hour logging

Open the Windows app's **… → NET scanner (1h scope / 24h PC)** panel.
The OpenOSC NET firmware provides up to one hour locally. This panel instead
receives raw samples over USB, analyses them on the PC and records up to 24 hours.
It does not analyse a screenshot or interpolate three-per-second DMM readings.

Use only a suitable isolated low-voltage representation of mains voltage.
Never connect a direct BNC cable to 230 V. Physical input limits and insulation
are unchanged by the software. An AC-AC transformer adapter may be useful for
exploratory amplitude/frequency monitoring, but its transfer function and scale
must be established separately.

## Use

1. Select the input and set its physical probe ratio, offset and V/div in the
   normal scope view. Use much of the ADC range without clipping.
2. Stop the scope's standalone NET panel, recordings and calibrations. Connect
   the scope to the app. Open **… → NET scanner (1h scope / 24h PC)**.
3. Choose CH1/CH2 and the voltage factor. Start a live session. The app creates a
   new output directory and gives its Python receiver exclusive access to USB.
   PLC capture and the normal waveform pump cannot use the port concurrently.
4. Allow roughly 20 seconds to fill a complete window. The spectrum updates
   about every two seconds; history is saved every 20 seconds.
5. Stop normally to save the final row and restore the acquisition settings.
   If USB disconnects, the log is retained but automatic restoration may fail;
   the app reports that failure instead of claiming restoration succeeded.

The **synthetic demo** runs without a scope. It must remain visibly labelled;
demo records and output metadata are explicitly marked as synthetic.

The receiver temporarily selects one channel, DC coupling, no interleave,
automatic edge acquisition, 2 s/div, 65536 points and rolling mode. The channel's
V/div, offset and physical probe factor are retained. The complete original
settings are saved in `original-settings.json` before the first change.

## Measurements

Three spectra span 0–10 Hz and distinguish different kinds of disturbance:

- **AM:** relative 50 Hz amplitude modulation, percent peak.
- **FM:** carrier-frequency modulation, millihertz peak.
- **Residual:** additive low-frequency voltage after carrier/DC removal, volts
  peak with the configured measurement factor.

The highlighted 3–4 Hz band's value is RMS. It is not the same quantity as a
spectral peak: a single contained sinusoid gives peak/sqrt(2). The approximately
20-second observation has around 0.075 Hz Hann equivalent noise bandwidth.
Zero-padding and display interpolation do not improve resolution. AC RMS voltage
includes sampled harmonics and excludes DC. Frequencies are based on the scope's
sample clock, not PC USB timing.

Carrier estimation and complex demodulation use NumPy. Each analysis receives
one complete raw capture: disconnected windows are never glued together for an
FFT. Source/scale changes terminate a session. Repeated frames do not increase
coverage or freshness. Missing deadlines generate invalid rows with empty/null
metrics, not zeros. Clipping, missing carrier, low signal, unverified timing and
acquisition gaps are visible quality flags.

At the default approximately 3.28 kS/s, analogue energy above about 1.64 kHz can
alias before any software filter. The sensor/analogue filter and hardware noise
floor therefore matter. The software is diagnostic, not a certified PMU,
flickermeter/Pst/Plt or a measurement of active/reactive power. A local spectral
peak does not identify its cause or predict a blackout.

## Transformer correction

The optional voltage factor is applied once to the scope preamble's volts/code.
Default 1 means the voltage referred through the physical probe already selected
on the instrument. A ratio inferred from a primary reference measurement is
`reference mains RMS / scope secondary RMS` under the same conditions. For
238.4 V / 10.20 V, enter approximately 23.37255. This is an end-to-end correction;
do not apply the same gain again in a separate probe factor. AM percentages and
frequency are unaffected by a constant voltage factor.

The factor is recorded in session metadata. It is not a traceable calibration,
does not validate the transformer's modulation response and does not change
firmware calibration. Simultaneous mains DMM and secondary scope measurements
on the same Zoyi have not been approved by this investigation: a digital
isolator is identified in a teardown, but complete inter-input isolation and its
working rating remain unverified. Use a suitable separate reference instrument
or separated measurements while accounting for mains drift.

## Output files and timestamps

- `session.json`: channel, requested duration, voltage factor and synthetic flag.
- `original-settings.json` / `applied-settings.json`: live receiver configuration.
- `measurements.csv`: every 20-second deadline, plus a partial final row.
- `spectra.jsonl`: spectra at those deadlines, with units and validity.
- `events.jsonl`: start, gaps, duplicates, quality changes and stop reason.

UTC and local timestamps include their timezone offset. Scheduled times are the
PC session's UTC anchor plus monotonic elapsed time. `received_utc` is host
receipt time; device-uptime sample timestamps are recorded separately. They do
not imply a synchronized UTC sample clock. Coverage counts the union of actual
sample intervals; the overlapping windows are not counted multiple times.

Normal operation saves spectra and statistics, not every raw waveform. Records
are appended/flushed and files are synchronized periodically. Existing files are
never overwritten. A crash leaves readable partial CSV/JSONL, but recent writes
can still be lost; there is no claim of transactional storage or guaranteed
24-hour endurance. Prevent PC sleep for an uninterrupted day run. A disconnect
or sleep gap remains visible in data rather than being hidden.

## Developer use

Dependencies: NumPy and pyserial, already used by the app's PLC backend.

```text
python -m net_scanner.live_session --port COM3 --channel 2 --output-dir NEW_FOLDER --duration 86400
python -m net_scanner.live_session --demo --output-dir NEW_DEMO_FOLDER --duration 30
python -m unittest discover -s tests -p "test_grid*.py" -v
```

Keep stdin open while running the worker; send `STOP` followed by a newline for
normal shutdown. EOF also stops it. JSONL stdout contains `status`, `measurement`
(latest full result), `row` (scheduled history entry), `error`, and `stopped`.
The GUI waits for serial closure before starting the process and reconnects only
after a successful restoration and process exit.

The native firmware and Python implementations are independently tested against
known synthetic signals, not against one another as a circular oracle. A
simulated day validates 4320 deadlines and coverage bookkeeping; it is not a
physical 24-hour test. USB/mains signal integrity and transformer performance
remain to be established on appropriate equipment.
