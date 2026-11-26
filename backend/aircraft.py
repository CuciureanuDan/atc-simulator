"""Aircraft model and departure state machine.

Internals are SI (m, m/s, s). Snapshots convert to knots / feet for display.
The aircraft never decides on its own to leave a stand, enter the runway or
take off: each of those steps needs a clearance from the tower.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

from .airport import Path
from .ground import CLEAR_DISTANCE, HOLD_DISTANCE, REQUEST_DISTANCE

if TYPE_CHECKING:
    from .simulation import Simulation

KT = 0.514444  # m/s per knot
FT = 0.3048    # m per foot


class State(str, Enum):
    PARKED = "PARKED"
    START_PENDING = "START_PENDING"
    PUSHBACK = "PUSHBACK"
    TAXIING = "TAXIING"
    HOLDING_SHORT = "HOLDING_SHORT"
    LINE_UP = "LINE_UP"
    TAKEOFF_ROLL = "TAKEOFF_ROLL"
    AIRBORNE = "AIRBORNE"
    EXITED = "EXITED"


AT_STAND = {State.PARKED, State.START_PENDING}
ON_GROUND = AT_STAND | {State.PUSHBACK, State.TAXIING, State.HOLDING_SHORT, State.LINE_UP, State.TAKEOFF_ROLL}


class Clearance(str, Enum):
    PUSH_AND_START = "PUSH_AND_START"   # gate: push back onto the taxiway
    TAXI = "TAXI"                       # parking: taxi out under own power
    CLEARED_TAKEOFF = "CLEARED_TAKEOFF"


@dataclass(frozen=True)
class Performance:
    """One generic medium jet (A320-like)."""
    type_code: str = "A320"
    pushback_speed: float = 4 * KT
    pushback_accel: float = 0.3      # m/s^2
    pushback_decel: float = 0.5      # m/s^2
    taxi_speed: float = 18 * KT
    lineup_speed: float = 8 * KT
    ground_accel: float = 0.6        # m/s^2
    ground_decel: float = 1.2        # m/s^2
    takeoff_accel: float = 2.0       # m/s^2
    rotate_speed: float = 140 * KT
    climb_speed: float = 180 * KT
    climb_accel: float = 1.0         # m/s^2
    climb_rate: float = 2000 * FT / 60  # m/s (2000 ft/min)
    follow_distance: float = 70.0    # m, minimum nose-to-nose spacing while taxiing


class Aircraft:
    def __init__(self, callsign: str, stand: str, stand_type: str, x: float, y: float,
                 heading: float, seq: int, perf: Performance | None = None):
        self.callsign = callsign
        self.stand = stand
        self.stand_type = stand_type        # "gate" -> pushback, "parking" -> taxi out
        self.seq = seq                      # spawn order; used as priority tie-breaker
        self.perf = perf or Performance()
        self.state = State.PARKED
        self.x, self.y = x, y
        self.heading = heading              # deg, 0 = north
        self.speed = 0.0                    # ground speed, m/s
        self.alt = 0.0                      # m above field
        self.path: Path | None = None
        self.s = 0.0                        # distance travelled along current path, m
        self.clearance: Clearance | None = None
        self.clearance_route: tuple[str, ...] | None = None
        self.waiting_for: str | None = None # node refused by ground control, if any
        self.standby_sent = False
        self.runway_vacated = False

    # --- tower interface ---------------------------------------------------

    def receive(self, clearance: Clearance, route: tuple[str, ...] | None = None) -> None:
        self.clearance = clearance
        self.clearance_route = route

    def request_start(self, sim: "Simulation") -> None:
        """Operator command: the aircraft may now ask to leave its stand."""
        if self.state is not State.PARKED:
            raise ValueError(f"{self.callsign} is not parked ({self.state.value})")
        self._transition(sim, State.START_PENDING)
        sim.tower.request_start(self)

    @property
    def occupies_runway(self) -> bool:
        if self.state in (State.LINE_UP, State.TAKEOFF_ROLL):
            return True
        return self.state is State.AIRBORNE and not self.runway_vacated

    # --- state machine -----------------------------------------------------

    def step(self, dt: float, sim: "Simulation", leader_gap: float | None) -> None:
        handler = {
            State.PARKED: lambda *_: None,
            State.START_PENDING: self._step_start_pending,
            State.PUSHBACK: self._step_pushback,
            State.TAXIING: self._step_taxiing,
            State.HOLDING_SHORT: self._step_holding_short,
            State.LINE_UP: self._step_line_up,
            State.TAKEOFF_ROLL: self._step_takeoff_roll,
            State.AIRBORNE: self._step_airborne,
            State.EXITED: lambda *_: None,
        }[self.state]
        handler(dt, sim, leader_gap)
        if self.state not in AT_STAND:
            self._release_behind(sim)

    def _step_start_pending(self, dt, sim, _gap) -> None:
        if self.clearance is Clearance.PUSH_AND_START:
            self._set_path(sim.airport.path(self.clearance_route))
            self._transition(sim, State.PUSHBACK)
        elif self.clearance is Clearance.TAXI:
            self._set_path(sim.airport.path(self.clearance_route))
            self._transition(sim, State.TAXIING)

    def _step_pushback(self, dt, sim, _gap) -> None:
        arrived = self._advance(dt, self.perf.pushback_speed, self.perf.pushback_accel,
                                self.perf.pushback_decel, stop_at_end=True)
        self.heading = (self.heading + 180.0) % 360.0      # moving tail first
        if arrived:
            route = sim.tower.request_taxi(self, from_node=self.path.node_ids[-1])
            self._set_path(sim.airport.path(route))
            self.heading = self.path.pose_at(0)[2]          # tug straightens the aircraft
            self._transition(sim, State.TAXIING)

    def _step_taxiing(self, dt, sim, leader_gap) -> None:
        gap = leader_gap
        block = self._reserve_ahead(sim)
        if block is not None:
            gap = block if gap is None else min(gap, block)
        arrived = self._advance(dt, self.perf.taxi_speed, self.perf.ground_accel,
                                self.perf.ground_decel, stop_at_end=True, leader_gap=gap)
        if arrived:
            self._transition(sim, State.HOLDING_SHORT)
            sim.tower.request_takeoff(self)

    def _step_holding_short(self, dt, sim, _gap) -> None:
        if self.clearance is Clearance.CLEARED_TAKEOFF:
            self._set_path(sim.airport.path(sim.airport.runway["lineup_route"]))
            self._transition(sim, State.LINE_UP)

    def _step_line_up(self, dt, sim, _gap) -> None:
        arrived = self._advance(dt, self.perf.lineup_speed, self.perf.ground_accel,
                                self.perf.ground_decel, stop_at_end=True)
        if arrived:
            self._set_path(sim.airport.path(sim.airport.runway["takeoff_route"]))
            self.heading = sim.airport.runway_heading
            self._transition(sim, State.TAKEOFF_ROLL)

    def _step_takeoff_roll(self, dt, sim, _gap) -> None:
        self._advance(dt, self.perf.rotate_speed * 1.2, self.perf.takeoff_accel,
                      self.perf.ground_decel, stop_at_end=False)
        if self.speed >= self.perf.rotate_speed or self.s >= self.path.length:
            self._transition(sim, State.AIRBORNE)

    def _step_airborne(self, dt, sim, _gap) -> None:
        self._fly_straight(dt, sim)
        if not self.runway_vacated and sim.airport.along_runway(self.x, self.y) >= sim.airport.runway_length:
            self.runway_vacated = True
            sim.tower.runway_vacated(self)
        if math.hypot(self.x, self.y) > sim.airport.exit_radius_m:
            sim.ground.release_all(self.callsign)
            self._transition(sim, State.EXITED)

    # --- ground reservations -----------------------------------------------

    def _reserve_ahead(self, sim: "Simulation") -> float | None:
        """Ask for the nodes within REQUEST_DISTANCE. Returns the free distance to
        the stop point in front of the first refused node, or None if all granted."""
        for node, d in self.path.nodes_ahead(self.s):
            if d > REQUEST_DISTANCE:
                break
            if not sim.airport.reservable(node):
                continue
            if not sim.ground.try_acquire(node, self.callsign):
                if self.waiting_for != node:
                    self.waiting_for = node
                    sim.log(self.callsign, f"Hold short of {node}, traffic {sim.ground.holder(node)}", kind="ground")
                return d - HOLD_DISTANCE
        if self.waiting_for is not None:
            sim.log(self.callsign, f"Continue taxi, {self.waiting_for} is clear", kind="ground")
            self.waiting_for = None
        return None

    def _release_behind(self, sim: "Simulation") -> None:
        ahead = {n for n, _ in self.path.nodes_ahead(self.s)} if self.path else set()
        for node in sim.ground.held_by(self.callsign):
            if node in ahead:
                continue
            n = sim.airport.nodes[node]
            if math.hypot(self.x - n.x, self.y - n.y) >= CLEAR_DISTANCE:
                sim.ground.release(node, self.callsign)

    # --- motion ------------------------------------------------------------

    def _set_path(self, path: Path) -> None:
        self.path = path
        self.s = 0.0

    def _advance(self, dt: float, v_target: float, accel: float, decel: float,
                 stop_at_end: bool, leader_gap: float | None = None) -> bool:
        """Move along the current path. Returns True once stopped at the path end."""
        assert self.path is not None
        remaining = self.path.length - self.s
        v_limit = v_target
        # v = sqrt(2 a d): the fastest speed from which we can still stop within d
        if stop_at_end:
            v_limit = min(v_limit, math.sqrt(2 * decel * max(0.0, remaining)))
        if leader_gap is not None:
            v_limit = min(v_limit, math.sqrt(2 * decel * max(0.0, leader_gap)))

        if self.speed < v_limit:
            self.speed = min(v_limit, self.speed + accel * dt)
        else:
            self.speed = max(v_limit, self.speed - decel * dt)

        step = self.speed * dt
        if leader_gap is not None:
            step = min(step, max(0.0, leader_gap))
        self.s = min(self.path.length, self.s + step)

        self.x, self.y, self.heading = self.path.pose_at(self.s)

        if stop_at_end and self.path.length - self.s < 0.5:
            self.s, self.speed = self.path.length, 0.0
            self.x, self.y, _ = self.path.pose_at(self.s)
            return True
        return False

    def _fly_straight(self, dt: float, sim: "Simulation") -> None:
        self.heading = sim.airport.runway_heading
        self.speed = min(self.perf.climb_speed, self.speed + self.perf.climb_accel * dt)
        self.alt += self.perf.climb_rate * dt
        ux, uy = sim.airport.runway_dir
        self.x += ux * self.speed * dt
        self.y += uy * self.speed * dt

    def _transition(self, sim: "Simulation", new: State) -> None:
        old, self.state = self.state, new
        sim.log(self.callsign, f"{old.value} → {new.value}", kind="state")

    # --- output ------------------------------------------------------------

    def to_dict(self) -> dict:
        return {
            "callsign": self.callsign,
            "type": self.perf.type_code,
            "state": self.state.value,
            "x": round(self.x, 1),
            "y": round(self.y, 1),
            "heading": round(self.heading, 1),
            "gs_kt": round(self.speed / KT),
            "alt_ft": round(self.alt / FT),
            "stand": self.stand,
            "stand_type": self.stand_type,
            "route": self.path.node_ids if self.path else [],
            "s": round(self.s, 1),
            "waiting_for": self.waiting_for,
            "clearance": self.clearance.value if self.clearance else None,
        }
