"""Thermal plant: room plus emitter as a linear state-space system ``x' = A x + B w``, stepped exactly.

State ``x``: the emitter lag outputs (W, the last one is the power delivered to the air), the air temperature, then
the mass temperature (two-node room). Input ``w = [delayed signed heater command W, outdoor C, free gains W]``.
Between two input changes the solution is exact: with the eigen decomposition ``A = V diag(lam) V^-1`` and the steady
state ``xss = M w`` (``M = -A^-1 B``), ``x(t + h) = xss + V (exp(lam h) * V^-1 (x(t) - xss))``.
"""

from __future__ import annotations

import dataclasses

import numpy as np

from .emitter import CommandDelayLine, check_emitter
from .spec import EmitterSpec, RoomSpec


class ThermalPlant:
    def __init__(self, room: RoomSpec, emitter: EmitterSpec, sign: int) -> None:
        self.sign = sign
        self.catalog_room = room
        self.catalog_emitter = emitter
        self._build(room, emitter)
        self.x = np.zeros(self.A.shape[0])
        self.t = 0.0
        self.switch_on = False
        # Valve actuator: the opening (0..1) that feeds the heater; None for a switch actuator.
        self.valve_frac: float | None = None
        self.delay_line = CommandDelayLine(self.delay_s)
        self.last_step_energy_ws = 0.0
        # Hot-water cell: factor (flow x g) on the commands delivered after the pure delay (the steady history before
        # the start is not scaled); None: none (the delivered command is the one applied). ``last_heat_in_ws``: the
        # heat input to the emitter of the last step (W s), only tracked with a factor.
        self.delivery_factor: float | None = None
        self.last_heat_in_ws = 0.0

    def _build(self, room: RoomSpec, emitter: EmitterSpec) -> None:
        """The matrices of the room and its emitter (the state ``x`` and the delay line are not touched)."""
        check_emitter(emitter)
        self.room = room
        self.emitter = emitter
        self.power_w = float(room.heater_power_w)
        self.delay_s = float(emitter.delay_s)
        self.lags_s = [float(x) for x in emitter.lags_s]
        n = len(self.lags_s)
        self.n_heat = n
        two_node = room.kind == "two_node"
        if room.kind not in ("one_node", "two_node"):
            raise ValueError(f"unknown room kind '{room.kind}'")
        m = n + (2 if two_node else 1)
        a = [[0.0] * m for _ in range(m)]
        b = [[0.0] * 3 for _ in range(m)]
        for i, tau in enumerate(self.lags_s):
            a[i][i] = -1.0 / tau
            if i == 0:
                b[0][0] = 1.0 / tau
            else:
                a[i][i - 1] = 1.0 / tau
        h, air = n - 1, n
        if not two_node:
            c, k = float(room.air_capacity_j_per_c), float(room.air_outdoor_w_per_c)
            a[air][h], a[air][air] = 1.0 / c, -k / c
            b[air][1], b[air][2] = k / c, 1.0 / c
            self.k_eff = k
        else:
            ca, cm = float(room.air_capacity_j_per_c), float(room.mass_capacity_j_per_c)
            kam, kao, kmo = float(room.air_mass_w_per_c), float(room.air_outdoor_w_per_c), float(room.mass_outdoor_w_per_c)
            mass = n + 1
            a[air][h], a[air][air], a[air][mass] = 1.0 / ca, -(kam + kao) / ca, kam / ca
            a[mass][air], a[mass][mass] = kam / cm, -(kam + kmo) / cm
            b[air][1], b[air][2], b[mass][1] = kao / ca, 1.0 / ca, kmo / cm
            self.k_eff = kao + kam * kmo / (kam + kmo)   # steady air-to-outdoor conductance
        self.two_node = two_node
        self._air_idx = n
        self.A = np.array(a)
        self.B = np.array(b)
        lam, vec = np.linalg.eig(self.A)
        if np.max(np.abs(lam.imag)) > 1e-12:
            raise ValueError("complex eigenvalues are not expected")
        self.lam = lam.real
        self.V = vec.real
        self.Vinv = np.linalg.inv(self.V)
        self.M = -np.linalg.inv(self.A) @ self.B

    # -- plant change ------------------------------------------------------------------------------------------------
    def change(self, *, heater_power_factor: float = 1.0, emitter_lag_factor: float = 1.0,
               emitter_delay_factor: float = 1.0, loss_factor: float = 1.0) -> None:
        """A change of the plant now (a timed plant change). The factors are relative to the catalog plant and
        emitter: the heater power, the first-order lags of the emitter, its pure delay and the conductances to the
        outdoor (air and mass; the air-mass coupling is kept). The matrices are rebuilt; the state (emitter outputs,
        air, mass) and the delay line are kept, the commands still in the delay line deliver with the new power and
        arrive with the delay in force when they were applied (``CommandDelayLine``)."""
        room, emitter = self.catalog_room, self.catalog_emitter
        new_room = dataclasses.replace(
            room, heater_power_w=float(room.heater_power_w) * float(heater_power_factor),
            air_outdoor_w_per_c=float(room.air_outdoor_w_per_c) * float(loss_factor),
            mass_outdoor_w_per_c=(None if room.mass_outdoor_w_per_c is None
                                  else float(room.mass_outdoor_w_per_c) * float(loss_factor)))
        new_emitter = dataclasses.replace(
            emitter, delay_s=float(emitter.delay_s) * float(emitter_delay_factor),
            lags_s=tuple(float(x) * float(emitter_lag_factor) for x in emitter.lags_s))
        old_power = self.power_w
        self._build(new_room, new_emitter)
        self.delay_line.delay_s = self.delay_s
        if self.power_w != old_power:
            self.delay_line.scale(self.power_w / old_power)

    # -- read-outs -------------------------------------------------------------------------------------------------
    @property
    def air(self) -> float:
        return float(self.x[self._air_idx])

    @property
    def mass(self) -> float | None:
        return float(self.x[self._air_idx + 1]) if self.two_node else None

    @property
    def response_first_moment_s(self) -> float:
        """First moment of the emitter step response: delay + sum of the lags."""
        return self.delay_s + sum(self.lags_s)

    def model_truth(self) -> tuple[float, float]:
        """True (a, b) of the first-order model SmartPI learns: a in C/min at full power (signed by mode), b in 1/min."""
        ca = float(self.room.air_capacity_j_per_c)
        if not self.two_node:
            return self.sign * (60.0 * self.power_w / ca), 60.0 * float(self.room.air_outdoor_w_per_c) / ca
        return self.sign * (60.0 * self.power_w / ca), 60.0 * self.k_eff / ca

    def hold_power(self, setpoint: float, outdoor: float, gains_w: float) -> float:
        """Command share that holds the air at ``setpoint`` with the present mass temperature (signed by mode)."""
        room = self.room
        if not self.two_node:
            need = float(room.air_outdoor_w_per_c) * (setpoint - outdoor) - gains_w
        else:
            need = (float(room.air_outdoor_w_per_c) * (setpoint - outdoor)
                    + float(room.air_mass_w_per_c) * (setpoint - self.mass) - gains_w)
        return self.sign * need / (self.power_w * 1.0)

    def command_w(self) -> float:
        """Signed heater command (W) applied now: the switch state, or the valve opening."""
        if self.valve_frac is None:
            return self.sign * self.power_w * 1.0 if self.switch_on else 0.0
        return self.sign * self.power_w * 1.0 * self.valve_frac

    @property
    def heating(self) -> bool:
        """The actuator lets heat through now (switch on, or valve open)."""
        return self.switch_on if self.valve_frac is None else self.valve_frac > 0.0

    # -- dynamics --------------------------------------------------------------------------------------------------
    def init_steady(self, setpoint: float, outdoor: float, gains_w: float) -> None:
        """Place the room at steady state at ``setpoint``, the emitter delivering the holding power forever."""
        need = self.k_eff * (setpoint - outdoor) - gains_w
        self.x = self.M @ np.array([need, outdoor, gains_w])
        self.delay_line.reset(need)

    def step(self, dt: float, outdoor: float, gains_w: float) -> None:
        """Advance by ``dt`` with constant outdoor and gains; the command is the one applied now (delayed)."""
        if dt <= 0.0:
            return
        t0, t1 = self.t, self.t + dt
        line = self.delay_line
        line.note_step_start(t0, self.command_w())
        bounds = [t0, *line.cuts(t0, t1), t1]
        energy = 0.0
        heat_in = 0.0
        hi = self.n_heat - 1
        factor = self.delivery_factor
        for a_t, b_t in zip(bounds, bounds[1:]):
            h = b_t - a_t
            if h <= 0.0:
                continue
            w_d = line.delayed_command_at(a_t)
            if factor is not None:
                if not line.delivers_history(a_t):
                    w_d = w_d * factor
                heat_in += abs(w_d) * h
            xss = self.M @ np.array([w_d, outdoor, gains_w])
            z = self.Vinv @ (self.x - xss)
            e = np.exp(self.lam * h)
            energy += xss[hi] * h + float((self.V @ ((e - 1.0) / self.lam * z))[hi])
            self.x = xss + self.V @ (e * z)
        self.last_step_energy_ws = energy
        self.last_heat_in_ws = heat_in
        self.t = t1
