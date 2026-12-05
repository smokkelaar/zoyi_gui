"""NET analysis of one continuous raw capture; no joining of separate captures.

AM is percent peak, FM is millihertz peak, residual is volts peak. The 3--4 Hz
integrals are RMS. This is diagnostic processing, not a PMU or IEC flickermeter.
Only NumPy is needed. The analogue input must already have suitable isolation
and bandwidth limiting: software cannot remove aliasing that occurred at ADC.
"""
from dataclasses import dataclass, field, fields
from enum import IntFlag
import math
import numpy as np


class Quality(IntFlag):
    Clipped = 1
    Uncalibrated = 2
    AcCoupled = 4
    LowSignal = 8
    ShortWindow = 16
    TimingUnverified = 32
    InvalidInput = 64
    CarrierMissing = 128
    BandwidthLimited = 256
    Gap = 1 << 16
    Stale = 1 << 17
    InputChanged = 1 << 18
    Duplicate = 1 << 19


def json_safe(value):
    """Strict JSON: missing numeric data is null, never NaN/Infinity or zero."""
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if isinstance(value, np.ndarray):
        return json_safe(value.tolist())
    if isinstance(value, dict):
        return {key: json_safe(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [json_safe(item) for item in value]
    if isinstance(value, (float, np.floating)):
        return float(value) if math.isfinite(value) else None
    if isinstance(value, (int, np.integer, IntFlag)):
        return int(value)
    return value


@dataclass
class GridResult:
    valid: bool = False
    flags: int = 0
    sequence: int = 0
    timestamp_us: int = 0
    channel: int = 2
    samples: int = 0
    continuous: bool = True
    coupling: str = 'DC'
    calibrated: bool = True
    duration_seconds: float = 0.0
    sample_rate_hz: float = 0.0
    bin_hz: float = 0.0
    resolution_hz: float = 0.0
    fundamental_hz: float = math.nan
    rms_volts: float = math.nan
    volts_per_code: float = math.nan
    clipped_fraction: float = 0.0
    band_rms: np.ndarray = field(default_factory=lambda: np.full(3, np.nan))
    peak_hz: np.ndarray = field(default_factory=lambda: np.full(3, np.nan))
    peak_amplitude: np.ndarray = field(default_factory=lambda: np.full(3, np.nan))
    noise_floor: np.ndarray = field(default_factory=lambda: np.full(3, np.nan))
    spectra: np.ndarray = field(default_factory=lambda: np.full((3, 256), np.nan))
    frequencies_hz: np.ndarray = field(default_factory=lambda: np.linspace(0.0, 10.0, 256))

    @property
    def end_timestamp_us(self):
        if not self.sample_rate_hz > 0 or not math.isfinite(self.sample_rate_hz):
            return self.timestamp_us
        return self.timestamp_us + round(self.samples * 1e6 / self.sample_rate_hz)

    def to_dict(self):
        value = {item.name: getattr(self, item.name) for item in fields(self)}
        value['end_timestamp_us'] = self.end_timestamp_us
        value['quality'] = [flag.name for flag in Quality if self.flags & flag]
        return json_safe(value)


def _carrier(x, fs):
    # One rising zero crossing per excursion below the negative hysteresis.
    # Reject tiny noise crossings instead of interpreting them as extra cycles.
    below = np.maximum.accumulate(np.where(x < -0.12 * np.std(x), np.arange(len(x)), -1))
    edges = np.flatnonzero((x[:-1] <= 0) & (x[1:] > 0))
    if len(edges) < 10:
        return None
    armed = below[edges]
    edges = edges[np.r_[armed[0] >= 0, np.diff(armed) > 0]]
    if len(edges) < 10:
        return None
    positions = edges - x[edges] / (x[edges + 1] - x[edges])
    periods = np.diff(positions)
    typical = np.median(periods)
    f = fs / typical
    if not 45 <= f <= 55:
        return None
    # Missing crossings retain their cycle number rather than biasing the slope.
    cycles = np.rint((positions - positions[0]) / typical)
    for _ in range(2):
        c = cycles - np.mean(cycles)
        p = positions - np.mean(positions)
        slope = np.dot(c, p) / np.dot(c, c)
        error = p - slope * c
        good = np.abs(error - np.median(error)) < max(0.35 * typical, 6 * np.median(np.abs(error)))
        if np.all(good) or np.count_nonzero(good) < 10:
            break
        cycles, positions = cycles[good], positions[good]
    f = fs / slope
    return f if 45 <= f <= 55 else None


def _box4(x, length):
    # Exact four-boxcar FIR, valid samples only. No zero-filled edge transients.
    for _ in range(4):
        total = np.r_[0, np.cumsum(x, dtype=x.dtype)]
        x = (total[length:] - total[:-length]) / length
    return x


def _spectrum(x, fs, raw_fs, box_length, derivative=False):
    n = len(x)
    t = np.linspace(-1.0, 1.0, n)
    x = x - np.mean(x)
    x = x - t * (np.dot(x, t) / np.dot(t, t))
    window = np.hanning(n)
    total, power = np.sum(window), np.dot(window, window)
    nfft = 1 << (n - 1).bit_length()
    hz = np.fft.rfftfreq(nfft, 1.0 / fs)
    amplitude = 2 * np.abs(np.fft.rfft(x * window, nfft)) / total
    response = (np.sinc(hz * box_length / raw_fs) / np.sinc(hz / raw_fs)) ** 4
    if derivative:
        response *= np.sinc(2 * hz / fs)  # central-difference frequency response
    low = (hz >= 0.05) & (hz <= 10)
    amplitude[low] /= np.maximum(np.abs(response[low]), 1e-12)
    amplitude[~low] = 0
    bin_hz = fs / nfft
    resolution = fs * power / total ** 2
    weights = np.maximum(0, np.minimum(hz + bin_hz / 2, 4) - np.maximum(hz - bin_hz / 2, 3)) / bin_hz
    rms = math.sqrt(float(np.sum(amplitude ** 2 * weights) * total ** 2 / (2 * nfft * power)))
    k = int(np.argmax(amplitude))
    peak_hz, peak = hz[k], amplitude[k]
    if 0 < k < len(hz) - 1 and np.all(amplitude[k-1:k+2] > 0):
        left, mid, right = np.log(amplitude[k-1:k+2])
        curvature = left - 2 * mid + right
        if curvature < 0:
            delta = float(np.clip(0.5 * (left - right) / curvature, -0.5, 0.5))
            peak_hz += delta * bin_hz
            peak = math.exp(float(mid - 0.25 * (left - right) * delta))
    floor = amplitude[low & (np.abs(hz - peak_hz) > 3 * resolution)]
    display = np.interp(np.linspace(0, 10, 256), hz, amplitude)
    return display, rms, peak_hz, peak, float(np.median(floor)) if len(floor) else math.nan, bin_hz, resolution


def analyze(raw_codes, sample_rate_hz, *, volts_per_code, zero_code=127.5,
            timestamp_us=0, sequence=0, channel=2, calibrated=True,
            coupling='DC', continuous=True, timing_verified=False):
    """Analyse one raw BYTE window. volts_per_code already includes probe ratio.

    timestamps describe the first ADC sample in device uptime. Caller must give
    true sample rate and continuity; host receive time is not an ADC timestamp.
    10--65 s windows are supported, 20 s is the desktop default. Invalid inputs
    produce explicit quality flags and null metrics rather than fabricated data.
    """
    r = GridResult(sequence=int(sequence), timestamp_us=int(timestamp_us), channel=int(channel),
                   sample_rate_hz=float(sample_rate_hz), volts_per_code=float(volts_per_code),
                   continuous=bool(continuous), calibrated=bool(calibrated), coupling=str(coupling).upper())
    if not timing_verified:
        r.flags |= Quality.TimingUnverified
    if not calibrated or not np.isfinite(volts_per_code) or volts_per_code <= 0:
        r.flags |= Quality.Uncalibrated
    if r.coupling != 'DC':
        r.flags |= Quality.AcCoupled
    try:
        x = np.frombuffer(raw_codes, dtype=np.uint8).astype(float) if isinstance(raw_codes, (bytes, bytearray, memoryview)) else np.asarray(raw_codes, dtype=float)
    except (ValueError, TypeError):
        r.flags |= Quality.InvalidInput
        return r
    r.samples = x.size
    if not continuous:
        r.flags |= Quality.Gap | Quality.InvalidInput
        return r
    fs = r.sample_rate_hz
    if x.ndim != 1 or x.size < 1024 or not np.all(np.isfinite(x)) or not np.isfinite(fs) or fs < 500 or channel not in (1, 2):
        r.flags |= Quality.InvalidInput
        return r
    raw_duration = len(x) / fs
    if raw_duration < 10:
        r.flags |= Quality.ShortWindow
        return r
    if raw_duration > 65 or np.any((x < 0) | (x > 255)):
        r.flags |= Quality.InvalidInput
        return r
    r.clipped_fraction = float(np.mean((x <= 1) | (x >= 254)))
    if r.clipped_fraction > 0:
        r.flags |= Quality.Clipped
    x = x - np.mean(x)  # AC RMS includes harmonics; configured zero/DC does not.
    rms_codes = float(np.sqrt(np.mean(x ** 2)))
    if not r.flags & Quality.Uncalibrated:
        r.rms_volts = rms_codes * volts_per_code
    if rms_codes < 2:
        r.flags |= Quality.LowSignal
        return r
    carrier = _carrier(x, fs)
    if carrier is None:
        r.flags |= Quality.CarrierMissing
        return r
    t = np.arange(len(x)) / fs
    angle = 2 * np.pi * carrier * t
    sine, cosine = np.sin(angle), np.cos(angle)
    design = np.column_stack((sine, cosine, np.ones(len(x))))
    fit = np.linalg.lstsq(design, x, rcond=None)[0]
    if np.hypot(fit[0], fit[1]) < 8:
        r.flags |= Quality.CarrierMissing | Quality.LowSignal
        return r
    r.fundamental_hz = float(carrier)
    length = max(1, round(fs / 100))
    step = max(1, int(fs / 100))
    filtered = _box4(x * (cosine - 1j * sine), length)[::step]
    out_fs = fs / step
    magnitude = 2 * np.abs(filtered)
    if np.min(magnitude) < 2 or not np.all(np.isfinite(magnitude)):
        r.flags |= Quality.LowSignal
        return r
    amplitude = (magnitude / np.mean(magnitude) - 1) * 100
    frequency = np.gradient(np.unwrap(np.angle(filtered))) * out_fs / (2 * np.pi) * 1000
    residual = _box4(x - design @ fit, length)[::step]
    r.duration_seconds = len(filtered) / out_fs
    for metric, series in enumerate((amplitude, frequency, residual)):
        if metric == 2:
            if r.flags & (Quality.Uncalibrated | Quality.AcCoupled):
                continue
            series = series * volts_per_code
        values = _spectrum(series, out_fs, fs, length, derivative=metric == 1)
        r.spectra[metric], r.band_rms[metric], r.peak_hz[metric], r.peak_amplitude[metric], r.noise_floor[metric], r.bin_hz, r.resolution_hz = values
    r.valid = True
    return r
