"""VT temperature helpers reproduced: exponential moving average and open-window slope.

Reproduced from Versatile Thermostat (``ema.py``, ``open_window_algorithm.py``): the EMA (half-life 300 s, max alpha
0.5, two decimals) runs on each indoor report, its value feeds the slope; the slope is checked for age at each control.
"""

from __future__ import annotations

import math


class VtEma:
    def __init__(self, halflife_s: float = 300.0, max_alpha: float = 0.5, precision: int = 2) -> None:
        self.cur = None
        self.last = None
        self.h, self.max_alpha, self.precision = halflife_s, max_alpha, precision

    def calc(self, x: float, ts: float) -> float:
        if self.cur is None:
            self.cur, self.last = x, ts
            return round(self.cur, self.precision)
        decay = ts - self.last
        if decay < 0:
            return round(self.cur, self.precision)
        alpha = min(1.0 - math.exp(math.log(0.5) * decay / self.h), self.max_alpha)
        self.cur = alpha * x + (1.0 - alpha) * self.cur
        self.last = ts
        return round(self.cur, self.precision)


class VtSlope:
    """Temperature slope in C/h (VT ``last_temperature_slope``)."""

    def __init__(self) -> None:
        self.last_slope = None
        self.last_dt = None
        self.last_temp = None
        self.nb = 0

    def add(self, temp: float, ts: float, store: bool = True):
        if self.last_dt is None or self.last_temp is None:
            self.last_dt, self.last_temp = ts, temp
            self.nb += 1
            return None
        lspe = self.last_slope
        dts = ts - self.last_dt
        if dts <= 0:
            return lspe
        new = (temp - self.last_temp) / (dts / 3600.0)
        if abs(new) > 120:
            return lspe
        self.last_slope = round(new, 2) if self.last_slope is None else round(0.2 * self.last_slope + 0.8 * new, 2)
        if store:
            self.last_dt = ts
        self.last_temp = temp
        self.nb += 1
        return self.last_slope

    def check_age(self, temp: float, now: float):
        if self.last_dt is None:
            return self.add(temp, now)
        if (now - self.last_dt) / 60.0 >= 30:
            return self.add(temp, now, False)
        return self.last_slope
