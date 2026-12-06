"""VT cycle scheduler, switch path, with applied-command receipts.

Reproduces ``versatile_thermostat/cycle_scheduler.py`` at 5898669 for one switch underlying and minimal on/off delays:
a cycle is started with an on percent; the switch is on for ``int(on_percent * cycle)`` seconds; at the cycle end the
pending request is replayed (``is_repeat``); a start without force only replaces the pending request while a cycle
with an on time runs (an idle 0 % cycle is replaced at once when the request changes); a cancel closes the running
cycle with its realised power (``on_cycle_completed``). Each started cycle calls the cycle start callbacks (on and
off seconds, realised on share, mode), then emits a ``CYCLE_START`` receipt, in VT's order.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable, NamedTuple

from ..clock import run_coroutine
from ..event_queue import Priority

if TYPE_CHECKING:  # pragma: no cover
    from ..run import Simulation

_NO_ALTERATION: frozenset = frozenset()


class CommandRequest(NamedTuple):
    """VT ``_CommandRequest``."""

    request_id: int | None = None
    requested_on_percent: float = 0.0
    alterations: frozenset = _NO_ALTERATION


_IDLE = (None, 0, 0, 0.0)   # (hvac mode, on s, off s, realised on share)


def calculate_cycle_times(on_percent: float, cycle_min: float, min_on: int = 0, min_off: int = 0):
    """VT ``calculate_cycle_times`` (int truncation kept). Returns (on s, off s, forced by the minimal delays)."""
    min_on = min_on if min_on is not None else 0
    min_off = min_off if min_off is not None else 0
    on_percent = max(0.0, min(1.0, on_percent))
    cycle_sec = cycle_min * 60
    on_time_sec = on_percent * cycle_sec
    forced_by_timing = False
    if on_time_sec > 0 and on_time_sec < min_on:
        on_time_sec = 0
        forced_by_timing = True
    off_time_sec = cycle_sec - on_time_sec
    if on_time_sec < cycle_sec and off_time_sec < min_off:
        on_time_sec = cycle_sec
        off_time_sec = 0
        forced_by_timing = True
    return int(on_time_sec), int(off_time_sec), forced_by_timing


class CycleScheduler:
    is_valve_mode = False

    def __init__(self, sim: "Simulation", cycle_min: float, hvac_off: Any, min_on: int = 0, min_off: int = 0) -> None:
        from vtherm_api.command_receipt import AppliedCommandReceipt, CommandAlteration, CommandReceiptKind

        self._receipt_cls, self._alteration, self._receipt_kind = AppliedCommandReceipt, CommandAlteration, CommandReceiptKind
        self.sim = sim
        self.hvac_off = hvac_off
        self.cycle_min = cycle_min
        self.cycle_sec = cycle_min * 60.0
        self.min_activation_delay = min_on
        self.min_deactivation_delay = min_off
        self.start_callbacks: list[Callable] = []
        self.end_callbacks: list[Callable] = []
        self.receipt_callbacks: list[Callable] = []
        self.gen = 0
        self.running = False
        self.start_time = None
        self.pending = _IDLE                # VT _current_* (repeat parameters)
        self.active = _IDLE                 # VT _active_* (cycle physically executed)
        self.request = CommandRequest()     # VT _current_request
        self.cycle_start_mono = None
        self.state_on_time = None           # None: 0 % or 100 % cycle (no switch edge)

    # -- registration ----------------------------------------------------------------------------------------------
    def register_cycle_start_callback(self, cb: Callable) -> None:
        """``cb(on_time_sec=..., off_time_sec=..., on_percent=..., hvac_mode=...)`` returns a coroutine."""
        self.start_callbacks.append(cb)

    def register_cycle_end_callback(self, cb: Callable) -> None:
        """``cb(e_eff=..., elapsed_ratio=..., cycle_duration_min=...)`` returns a coroutine."""
        self.end_callbacks.append(cb)

    def register_command_receipt_callback(self, cb: Callable) -> None:
        """``cb(receipt)`` returns a coroutine."""
        self.receipt_callbacks.append(cb)

    # -- requests --------------------------------------------------------------------------------------------------
    def _request_for(self, on_percent: float, request_id, from_cycle_end: bool) -> CommandRequest:
        if from_cycle_end:
            return self.request     # the automatic restart replays the request of the ending cycle
        requested = max(0.0, min(1.0, on_percent))
        if request_id is not None and request_id == self.request.request_id:
            alterations = self.request.alterations
        else:
            alterations = _NO_ALTERATION
        return CommandRequest(request_id, requested, alterations)

    def _set_pending(self, req: tuple, request: CommandRequest) -> None:
        self.pending = req
        self.request = request

    def _fire_receipt(self, mode, on, off, applied, request: CommandRequest, is_repeat: bool = False,
                      kind: str = "CYCLE_START") -> None:
        if not self.receipt_callbacks:
            return
        receipt = self._receipt_cls(
            kind=getattr(self._receipt_kind, kind),
            request_id=request.request_id,
            hvac_mode=str(mode),
            requested_on_percent=request.requested_on_percent,
            applied_on_percent=applied,
            on_time_sec=int(on),
            off_time_sec=int(off),
            cycle_duration_sec=self.cycle_sec,
            cycle_start_monotonic=self.cycle_start_mono,
            monotonic=self.sim.clock.monotonic(),
            is_repeat=is_repeat,
            alterations=request.alterations,
        )
        for cb in list(self.receipt_callbacks):
            run_coroutine(cb(receipt))

    def _fire_start(self, mode, on, off, realized: float) -> None:
        """VT ``_fire_cycle_start_callbacks``: the realised on share, so that learners see the applied power."""
        for cb in self.start_callbacks:
            run_coroutine(cb(on_time_sec=on, off_time_sec=off, on_percent=realized, hvac_mode=mode))

    def _fire_end(self, e_eff: float, ratio: float) -> None:
        for cb in self.end_callbacks:
            run_coroutine(cb(e_eff=e_eff, elapsed_ratio=ratio, cycle_duration_min=self.cycle_sec / 60.0))

    # -- VT start_cycle --------------------------------------------------------------------------------------------
    def start_cycle(self, mode, on_percent: float, force: bool = False, _from_cycle_end: bool = False,
                    *, request_id: int | None = None) -> None:
        base = self._request_for(on_percent, request_id, _from_cycle_end)
        on, off, forced = calculate_cycle_times(on_percent, self.cycle_min,
                                                self.min_activation_delay, self.min_deactivation_delay)
        alterations = base.alterations
        if forced:
            alterations = alterations | {self._alteration.MIN_ON_OFF}
        request = CommandRequest(base.request_id, base.requested_on_percent, alterations)
        realized = on / self.cycle_sec if self.cycle_sec > 0 else 0.0
        req = (mode, on, off, realized)
        if self.running and not force:
            if self.active[1] > 0:
                self._set_pending(req, request)
                return
            a = self.active
            if a[0] == mode and a[1] == on and a[2] == off and abs(a[3] - realized) <= 1e-9:
                self._set_pending(req, request)
                return
            self.sim.counters["idle_cycle_replaced"] += 1
        self.cancel()
        self._set_pending(req, request)
        self.active = req
        self.cycle_start_mono = self.sim.clock.monotonic()
        self._fire_start(mode, on, off, realized)
        self._fire_receipt(mode, on, off, realized, request, is_repeat=_from_cycle_end)
        self._start_switch(mode, on, realized)

    def _start_switch(self, mode, on: int, realized: float) -> None:
        sim = self.sim
        t = sim.clock.t
        self.start_time = t
        self.running = True
        if mode == self.hvac_off or on <= 0:
            sim.plant.switch_on = False
            self.state_on_time = None
        elif on >= self.cycle_sec:
            sim.plant.switch_on = True
            self.state_on_time = None
        else:
            self.state_on_time = self.cycle_sec * realized
            sim.plant.switch_on = True
            sim.queue.push(t + self.state_on_time, Priority.SWITCH_EDGE, "switch_edge", self.gen)
        sim.queue.push(t + self.cycle_sec, Priority.CYCLE_END, "cycle_end", self.gen)
        sim.recorder.cycle_open(t)

    def realized_e_eff(self, elapsed: float) -> float:
        if elapsed <= 0:
            return 0.0
        if self.state_on_time is None:
            return 1.0 if self.active[1] >= self.cycle_sec else 0.0
        t_on = min(self.state_on_time, elapsed)
        return max(0.0, min(1.0, t_on / elapsed))

    def cancel(self) -> None:
        was_running = self.running
        self.gen += 1
        self.running = False
        t = self.sim.clock.t
        # HA timers never fire early: absorb float noise of the simulated clock.
        elapsed = round(t - self.start_time, 6) if self.start_time is not None else 0.0
        if was_running and elapsed > 1.0:
            e_eff = self.realized_e_eff(elapsed)
            ratio = min(1.0, elapsed / self.cycle_sec)
            self._fire_end(e_eff, ratio)
            self.sim.recorder.cycle_close(t, e_eff, ratio >= 1.0)
        elif was_running:
            self.sim.recorder.cycle_close(t, None, False)
        self._reset_cycle_state()
        self._set_pending(_IDLE, CommandRequest())
        self.active = _IDLE
        self.start_time = None
        self.cycle_start_mono = None

    def _reset_cycle_state(self) -> None:
        self.state_on_time = None

    # -- events ----------------------------------------------------------------------------------------------------
    def on_switch_edge(self, gen: int) -> None:
        if gen == self.gen and self.running:
            self.sim.plant.switch_on = False

    def on_cycle_end(self, gen: int) -> None:
        """VT ``_on_master_cycle_end``: replay the pending request."""
        if gen != self.gen or not self.running:
            return
        mode, _on, _off, pct = self.pending
        self.start_cycle(mode, pct, force=True, _from_cycle_end=True)


class ValveCycleScheduler(CycleScheduler):
    """VT cycle scheduler, valve path (``cycle_scheduler.py`` at 5898669: ``start_cycle`` valve branch,
    ``apply_valve_update``, ``_update_running_valve_cycle``, ``_start_cycle_valve``, the valve trace and its realised
    power).

    Each command is resolved by the thermostat's valve command filter (``ValveCommand.apply_valve_command_percent``:
    the opening VT retains, as a ratio); the retained opening is applied to the valve at once, also inside a running
    master cycle, whose window is kept for the cycle callbacks. Cycle seconds are diagnostic only: the minimal on/off
    delays never alter a valve command. The realised power of a cycle is the time-weighted retained opening over the
    cycle (valve trace).
    """

    is_valve_mode = True

    def __init__(self, sim: "Simulation", cycle_min: float, hvac_off: Any, valve, min_on: int = 0,
                 min_off: int = 0) -> None:
        super().__init__(sim, cycle_min, hvac_off, min_on, min_off)
        self.valve = valve                  # ``ValveCommand`` of the thermostat (resolver and valve)
        self.trace: list[tuple[float, float]] = []   # VT _valve_cycle_trace: (offset s, opening ratio)

    def _resolve(self, on_percent: float, force: bool = False) -> tuple[float, bool]:
        """VT ``_resolve_valve_on_percent`` with the over_valve resolver."""
        requested = max(0.0, min(1.0, float(on_percent)))
        retained = max(0.0, min(1.0, float(self.valve.apply_valve_command_percent(requested, force=force))))
        return retained, abs(retained - round(requested * 100) / 100) > 1e-9

    def start_cycle(self, mode, on_percent: float, force: bool = False, _from_cycle_end: bool = False,
                    *, request_id: int | None = None) -> None:
        base = self._request_for(on_percent, request_id, _from_cycle_end)
        alterations = base.alterations
        on_percent, retained = self._resolve(on_percent, force=force)
        if retained:
            alterations = alterations | {self._alteration.VALVE_RETAINED}
        on, off, _forced = calculate_cycle_times(on_percent, self.cycle_min,
                                                 self.min_activation_delay, self.min_deactivation_delay)
        request = CommandRequest(base.request_id, base.requested_on_percent, alterations)
        realized = on_percent
        if self.running and not force:
            self._update_running(mode, on, off, realized, request)
            return
        self.cancel()
        self._set_pending((mode, on, off, realized), request)
        self.active = (mode, on, off, realized)
        self.cycle_start_mono = self.sim.clock.monotonic()
        self._fire_start(mode, on, off, realized)
        self._fire_receipt(mode, on, off, realized, request, is_repeat=_from_cycle_end)
        self._start_valve()

    def apply_valve_update(self, mode, on_percent: float) -> None:
        """VT ``apply_valve_update``: a deferred recomputation of the thermostat, never tagged (no request id)."""
        requested = max(0.0, min(1.0, float(on_percent)))
        on_percent, retained = self._resolve(on_percent)
        request = CommandRequest(None, requested,
                                 frozenset({self._alteration.VALVE_RETAINED}) if retained else _NO_ALTERATION)
        on, off, _forced = calculate_cycle_times(on_percent, self.cycle_min,
                                                 self.min_activation_delay, self.min_deactivation_delay)
        realized = on_percent
        self._set_pending((mode, on, off, realized), request)
        self.sim.counters["valve_deferred_update"] += 1
        if self.running:
            self._update_running(mode, on, off, realized, request)
            return
        self.active = (mode, on, off, realized)
        self._apply_valve()
        self._fire_receipt(mode, on, off, realized, request, kind="UPDATE")

    def _update_running(self, mode, on, off, pct: float, request: CommandRequest) -> None:
        """VT ``_update_running_valve_cycle``: the master-cycle window is kept."""
        self._set_pending((mode, on, off, pct), request)
        self.active = (mode, on, off, pct)
        self._apply_valve()
        self._append_trace(pct)
        self._fire_receipt(mode, on, off, pct, request, kind="UPDATE")

    def _apply_valve(self) -> None:
        """VT ``_apply_valve_command``: the valve takes the thermostat's retained opening."""
        self.valve.set_valve_open_percent()

    def _start_valve(self) -> None:
        sim = self.sim
        t = sim.clock.t
        self.start_time = t
        self._apply_valve()
        self.trace = [(0.0, max(0.0, min(1.0, self.pending[3])))]
        self.running = True
        sim.queue.push(t + self.cycle_sec, Priority.CYCLE_END, "cycle_end", self.gen)
        sim.recorder.cycle_open(t)

    def _append_trace(self, pct: float) -> None:
        if self.start_time is None:
            self.trace = [(0.0, max(0.0, min(1.0, pct)))]
            return
        applied = max(0.0, min(1.0, pct))
        if self.trace:
            last_offset, last_pct = self.trace[-1]
            if abs(last_pct - applied) <= 1e-9:
                return
        else:
            last_offset = 0.0
        offset = min(max(0.0, self.sim.clock.t - self.start_time), self.cycle_sec)
        offset = max(offset, last_offset)
        self.trace.append((offset, applied))

    def realized_e_eff(self, elapsed: float) -> float:
        if elapsed <= 0:
            return 0.0
        if not self.trace:
            return max(0.0, min(1.0, self.active[3]))
        weighted = 0.0
        for idx, (start, pct) in enumerate(self.trace):
            if start >= elapsed:
                break
            end = elapsed
            if idx + 1 < len(self.trace):
                end = min(self.trace[idx + 1][0], elapsed)
            if end > start:
                weighted += (end - start) * pct
        return max(0.0, min(1.0, weighted / elapsed))

    def _reset_cycle_state(self) -> None:
        super()._reset_cycle_state()
        self.trace = []

    def on_switch_edge(self, gen: int) -> None:  # pragma: no cover - a valve cycle has no switch edge
        raise RuntimeError("a valve cycle has no switch edge")
