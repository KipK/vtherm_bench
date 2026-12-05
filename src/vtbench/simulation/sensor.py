"""Indoor temperature sensor (sampling, noise, quantisation, report rule) and outdoor reading."""

from __future__ import annotations

import hashlib
import math

import numpy as np

from .spec import SensorSpec

REPORT_CHANGE = "change"
REPORT_HEARTBEAT = "heartbeat"


def quantum_decimals(quantum_c: float) -> int:
    """Decimals of a reported value: those of the quantum, at least one (0.1 and 0.2 keep one, 0.01 needs two)."""
    return max(1, -math.floor(math.log10(quantum_c) + 1e-9))


def noise_generator(key: str) -> np.random.Generator:
    """Random stream of a run: seeded by the first 64 bits of sha256(key)."""
    return np.random.default_rng(int(hashlib.sha256(key.encode()).hexdigest()[:16], 16))


class IndoorSensor:
    def __init__(self, spec: SensorSpec, sampling_phase_s: float, noise_key: str) -> None:
        self.spec = spec
        self.quantum = float(spec.quantum_c)
        self.decimals = quantum_decimals(self.quantum)
        self.sampling_s = float(spec.sampling_s)
        self.sampling_phase_s = float(sampling_phase_s)
        self.heartbeat_s = float(spec.heartbeat_s)
        self.report_delta_c = float(spec.report_delta_c)
        self.min_interval_s = float(spec.min_interval_s)
        self.noise_half_width = float(spec.noise_half_width_c)
        self._rng = noise_generator(noise_key) if self.noise_half_width > 0.0 else None

    def quantise(self, value: float) -> float:
        return round(round(value / self.quantum) * self.quantum, self.decimals)

    def sample(self, air: float) -> float:
        """One internal sample: noise (one draw of the stream when the sensor is noisy), then quantisation."""
        hw = self.noise_half_width
        noise = float(self._rng.uniform(-hw, hw)) if self._rng is not None else 0.0
        return round(round((air + noise) / self.quantum) * self.quantum, self.decimals)

    def report(self, t: float, sample: float, last_value: float, last_time: float) -> str | None:
        """Whether the sample is reported now: as a change, as a heartbeat, or not at all (None)."""
        since = t - last_time
        delta = self.report_delta_c
        changed = (sample != last_value) and (delta <= 0.0 or abs(sample - last_value) >= delta - 1e-9)
        if changed and since >= self.min_interval_s - 1e-9:
            return REPORT_CHANGE
        if since >= self.heartbeat_s - 1e-9:
            return REPORT_HEARTBEAT
        return None


class OutdoorReading:
    """Outdoor temperature as the algorithm receives it."""

    def __init__(self, spec: SensorSpec) -> None:
        self.quantum = float(spec.outdoor_quantum_c)
        self.decimals = int(spec.outdoor_decimals)

    def __call__(self, value: float) -> float:
        return round(round(value / self.quantum) * self.quantum, self.decimals)
