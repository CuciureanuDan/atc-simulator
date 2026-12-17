"""Aircraft model and state machine (departures, arrivals, tows).

Internals are SI (m, m/s, s). Snapshots convert to knots / feet for display.
The aircraft never decides on its own to leave a stand, start an approach,
land, enter the runway or take off: each of those steps needs a clearance.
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
VACATED_OFFSET = 90.0   # m from the runway centreline: past the exit's holding position


class State(str, Enum):
    # on a stand
    PARKED = "PARKED"
    START_PENDING = "START_PENDING"   # released by the operator, waiting for approval
    # departure
    PUSHBACK = "PUSHBACK"
    TAXIING = "TAXIING"
    HOLDING_SHORT = "HOLDING_SHORT"
    LINE_UP = "LINE_UP"
    TAKEOFF_ROLL = "TAKEOFF_ROLL"
    AIRBORNE = "AIRBORNE"
    EXITED = "EXITED"
    # arrival
    HOLDING = "HOLDING"               # in the holding stack, waiting for a stand or for spacing
    APPROACH = "APPROACH"
    GO_AROUND = "GO_AROUND"
    LANDING_ROLL = "LANDING_ROLL"
    TAXI_IN = "TAXI_IN"
    # repositioning
    TOWING = "TOWING"


AT_STAND = {State.PARKED, State.START_PENDING}
INBOUND_AIR = {State.HOLDING, State.APPROACH, State.GO_AROUND}
ON_GROUND = AT_STAND | {State.PUSHBACK, State.TAXIING, State.HOLDING_SHORT, State.LINE_UP,
                        State.TAKEOFF_ROLL, State.LANDING_ROLL, State.TAXI_IN, State.TOWING}
FOLLOWING = {State.TAXIING, State.TAXI_IN, State.TOWING}   # keep distance to the aircraft ahead


class Clearance(str, Enum):
    PUSH_AND_START = "PUSH_AND_START"   # gate: push back onto the taxiway
    TAXI = "TAXI"                       # parking: taxi out under own power
    TOW = "TOW"                         # move to another stand behind a tug
    CLEARED_TAKEOFF = "CLEARED_TAKEOFF"
    APPROACH = "APPROACH"               # leave the holding stack, fly the final approach
    CLEARED_TO_LAND = "CLEARED_TO_LAND"


@dataclass(frozen=True)
class Performance:
    """One generic medium jet (A320-like)."""
    type_code: str = "A320"
    pushback_speed: float = 4 * KT
    pushback_accel: float = 0.3      # m/s^2
    pushback_decel: float = 0.5
    tow_speed: float = 8 * KT
    tow_accel: float = 0.3
    tow_decel: float = 0.6
    taxi_speed: float = 18 * KT
    lineup_speed: float = 8 * KT
    ground_accel: float = 0.6
    ground_decel: float = 1.2
    takeoff_accel: float = 2.0
    rotate_speed: float = 140 * KT
    climb_speed: float = 180 * KT
    climb_accel: float = 1.0
    climb_rate: float = 2000 * FT / 60  # m/s
    approach_speed: float = 135 * KT
    landing_decel: float = 1.8       # m/s^2 on the landing roll
    exit_speed: float = 20 * KT      # speed held from the end of braking to the runway exit
    go_around_speed: float = 160 * KT
    holding_alt: float = 5000 * FT
    follow_distance: float = 70.0    # m, minimum nose-to-nose spacing while taxiing


class Aircraft:
    def __init__(self, callsign: str, seq: int, x: float, y: float, heading: float,
                 state: State = State.PARKED, stand: str | None = None, stand_type: str | None = None,
                 alt: float = 0.0, perf: Performance | None = None):
        self.callsign = callsign
        self.seq = seq                      # creation order; used as priority tie-breaker
        self.perf = perf or Performance()
        self.state = state
        self.stand = stand                  # stand the aircraft is parked on (None when not on a stand)
        self.stand_type = stand_type
        self.dest_stand: str | None = None  # stand assigned to an arrival or a tow
        self.intent: str | None = None      # "depart" or "tow" while START_PENDING
        self.x, self.y = x, y
        self.heading = heading
        self.speed = 0.0
        self.alt = alt
        self.dist = 0.0                     # distance to the threshold while on approach
        self.path: Path | None = None
        self.s = 0.0
        self.reverse_until = 0.0            # tows from a gate: tail first until this path distance
        self.clearance: Clearance | None = None
        self.clearance_route: tuple[str, ...] | None = None
        self.waiting_for: str | None = None
        self.standby_sent = False
        self.traffic_told = False
        self.runway_vacated = False

    # --- tower interface ---------------------------------------------------

    def receive(self, clearance: Clearance, route: tuple[str, ...] | None = None) -> None:
        self.clearance = clearance
        self.clearance_route = route

    def request_start(self, sim: "Simulation", intent: str = "depart") -> None:
        """Operator command: the aircraft may now ask to leave its stand."""
        if self.state is not State.PARKED:
            raise ValueError(f"{self.callsign} is not parked ({self.state.value})")
        self.intent = intent
        self.standby_sent = False
        self._transition(sim, State.START_PENDING)

    @property
    def occupies_runway(self) -> bool:
        if self.state in (State.LINE_UP, State.TAKEOFF_ROLL):
            return True
        return self.state in (State.AIRBORNE, State.LANDING_ROLL) and not self.runway_vacated

    @property
    def eta(self) -> float | None:
        """Seconds to the threshold, for aircraft on final."""
        return self.dist / self.speed if self.state is State.APPROACH and self.speed > 0 else None

    # --- state machine -----------------------------------------------------

    def step(self, dt: float, sim: "Simulation", leader_gap: float | None) -> None:
        handler = {
            State.START_PENDING: self._step_start_pending,
            State.PUSHBACK: self._step_pushback,
            State.TAXIING: self._step_taxiing,
            State.HOLDING_SHORT: self._step_holding_short,
            State.LINE_UP: self._step_line_up,
            State.TAKEOFF_ROLL: self._step_takeoff_roll,
            State.AIRBORNE: self._step_airborne,
            State.HOLDING: self._step_holding,
            State.APPROACH: self._step_approach,
            State.GO_AROUND: self._step_go_around,
            State.LANDING_ROLL: self._step_landing_roll,
            State.TAXI_IN: self._step_taxi_in,
            State.TOWING: self._step_towing,
        }.get(self.state)
        if handler:
            handler(dt, sim, leader_gap)
        if self.state in ON_GROUND - AT_STAND or self.state is State.AIRBORNE:
            self._release_behind(sim)

    # stand -> movement ------------------------------------------------------

    def _step_start_pending(self, dt, sim, _gap) -> None:
        if self.clearance in (Clearance.PUSH_AND_START, Clearance.TAXI, Clearance.TOW):
            self._set_path(sim.airport.path(self.clearance_route))
            if self.clearance is Clearance.PUSH_AND_START:
                self._transition(sim, State.PUSHBACK)
            elif self.clearance is Clearance.TAXI:
                self._transition(sim, State.TAXIING)
            else:
                from_gate = self.stand_type == "gate"
                self.reverse_until = self.path.node_s[1] if from_gate else 0.0
                self._transition(sim, State.TOWING)
            self.stand, self.stand_type = None, None

    def _step_pushback(self, dt, sim, _gap) -> None:
        arrived = self._advance(dt, self.perf.pushback_speed, self.perf.pushback_accel,
                                self.perf.pushback_decel, stop_at_end=True)
        self.heading = (self.heading + 180.0) % 360.0      # moving tail first
        if arrived:
            route = sim.tower.request_taxi(self, from_node=self.path.node_ids[-1])
            self._set_path(sim.airport.path(route))
            self.heading = self.path.pose_at(0)[2]          # tug straightens the aircraft
            self._transition(sim, State.TAXIING)

    # departure ---------------------------------------------------------------

    def _step_taxiing(self, dt, sim, gap) -> None:
        if self._taxi(dt, sim, gap, self.perf.taxi_speed, self.perf.ground_accel, self.perf.ground_decel):
            self._transition(sim, State.HOLDING_SHORT)
            sim.tower.request_takeoff(self)

    def _step_holding_short(self, dt, sim, _gap) -> None:
        if self.clearance is Clearance.CLEARED_TAKEOFF:
            self._set_path(sim.airport.path(sim.airport.runway["lineup_route"]))
            self.runway_vacated = False      # the flag may still be set from this aircraft's landing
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
        self._fly_straight(dt, sim, self.perf.climb_speed)
        if not self.runway_vacated and sim.airport.along_runway(self.x, self.y) >= sim.airport.runway_length:
            self.runway_vacated = True
            sim.tower.runway_vacated(self)
        if math.hypot(self.x, self.y) > sim.airport.exit_radius_m:
            sim.ground.release_all(self.callsign)
            self._transition(sim, State.EXITED)

    # arrival -------------------------------------------------------------------

    def _step_holding(self, dt, sim, _gap) -> None:
        if self.clearance is Clearance.APPROACH:
            self.dist = sim.airport.arrivals["entry_distance_m"]
            self.speed = self.perf.approach_speed
            self.heading = sim.airport.runway_heading
            self._place_on_final(sim)
            self._transition(sim, State.APPROACH)

    def _step_approach(self, dt, sim, _gap) -> None:
        self.dist -= self.speed * dt
        self._place_on_final(sim)
        cfg, tdz = sim.airport.arrivals, sim.airport.runway["touchdown_m"]
        if self.clearance is not Clearance.CLEARED_TO_LAND and self.dist <= cfg["decision_m"]:
            self.clearance = None
            self._transition(sim, State.GO_AROUND)
            sim.tower.go_around(self)
        elif self.dist <= -tdz:
            self.alt = 0.0
            self._set_path(sim.airport.path(sim.airport.runway["landing_route"]))
            self.s = tdz
            self.runway_vacated = False
            self._transition(sim, State.LANDING_ROLL)

    def _step_go_around(self, dt, sim, _gap) -> None:
        self._fly_straight(dt, sim, self.perf.go_around_speed)
        if sim.airport.along_runway(self.x, self.y) > sim.airport.runway_length + 2000:
            fix = sim.airport.arrivals["holding_fix"]
            self.x, self.y, self.alt, self.speed = fix["x"], fix["y"], self.perf.holding_alt, 0.0
            self._transition(sim, State.HOLDING)
            sim.tower.rejoin_holding(self)

    def _step_landing_roll(self, dt, sim, _gap) -> None:
        self.speed = max(self.perf.exit_speed, self.speed - self.perf.landing_decel * dt)
        self.s = min(self.path.length, self.s + self.speed * dt)
        self.x, self.y, self.heading = self.path.pose_at(self.s)
        if not self.runway_vacated and sim.airport.off_runway_axis(self.x, self.y) > VACATED_OFFSET:
            self.runway_vacated = True
            sim.tower.runway_vacated(self)
        if self.s >= self.path.length:
            route = sim.tower.taxi_in_route(self)
            self._set_path(sim.airport.path(route))
            self._transition(sim, State.TAXI_IN)

    def _step_taxi_in(self, dt, sim, gap) -> None:
        if self._taxi(dt, sim, gap, self.perf.taxi_speed, self.perf.ground_accel, self.perf.ground_decel):
            self._park(sim, f"Parked at {self.dest_stand}")

    # repositioning ------------------------------------------------------------

    def _step_towing(self, dt, sim, gap) -> None:
        arrived = self._taxi(dt, sim, gap, self.perf.tow_speed, self.perf.tow_accel, self.perf.tow_decel)
        if self.s < self.reverse_until:
            self.heading = (self.heading + 180.0) % 360.0   # leaving a gate tail first
        if arrived:
            self._park(sim, f"Tow complete, parked at {self.dest_stand}")

    def _park(self, sim: "Simulation", msg: str) -> None:
        self.stand, self.dest_stand = self.dest_stand, None
        self.stand_type = sim.airport.stand_type(self.stand)
        self.heading = sim.airport.parked_heading(self.stand)   # parking stands: turn on the stand
        self.speed, self.clearance, self.intent = 0.0, None, None
        sim.log(self.callsign, msg, kind="info")
        self._transition(sim, State.PARKED)

    # --- ground reservations -----------------------------------------------

    def _reserve_ahead(self, sim: "Simulation") -> float | None:
        """Ask for what lies within REQUEST_DISTANCE: single nodes on one-way
        taxiways, whole stretches before two-way or contraflow sections.
        Returns the free distance to the stop point, or None if all granted."""
        route = self.path.node_ids
        for i, node, d in self.path.nodes_ahead(self.s):
            if d > REQUEST_DISTANCE:
                break
            nodes = sim.airport.block_from(route, i)
            if nodes and not sim.ground.try_acquire_stretch(nodes, self.callsign, sim.airport, sim.ground_movers()):
                if self.waiting_for != node:
                    self.waiting_for = node
                    blocker = (sim.ground.blocker(nodes, self.callsign)
                               or sim.ground.edge_occupant(nodes, self.callsign, sim.airport, sim.ground_movers()))
                    what = node if len(nodes) == 1 else f"{node} ({'-'.join(nodes[1:])})"
                    sim.log(self.callsign, f"Hold short of {what}, traffic {blocker}", kind="ground")
                return d - HOLD_DISTANCE
        if self.waiting_for is not None:
            sim.log(self.callsign, f"Continue, {self.waiting_for} is clear", kind="ground")
            self.waiting_for = None
        return None

    def _release_behind(self, sim: "Simulation") -> None:
        ahead = {n for _, n, _ in self.path.nodes_ahead(self.s)} if self.path else set()
        for node in sim.ground.held_by(self.callsign):
            if node in ahead or node == self.dest_stand:
                continue
            n = sim.airport.nodes[node]
            if math.hypot(self.x - n.x, self.y - n.y) >= CLEAR_DISTANCE:
                sim.ground.release(node, self.callsign)

    # --- motion ------------------------------------------------------------

    def _set_path(self, path: Path) -> None:
        self.path = path
        self.s = 0.0

    def _taxi(self, dt, sim, leader_gap, v_target, accel, decel) -> bool:
        gap = leader_gap
        block = self._reserve_ahead(sim)
        if block is not None:
            gap = block if gap is None else min(gap, block)
        return self._advance(dt, v_target, accel, decel, stop_at_end=True, leader_gap=gap)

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

    def _fly_straight(self, dt: float, sim: "Simulation", target_speed: float) -> None:
        self.heading = sim.airport.runway_heading
        self.speed = min(target_speed, self.speed + self.perf.climb_accel * dt)
        self.alt += self.perf.climb_rate * dt
        ux, uy = sim.airport.runway_dir
        self.x += ux * self.speed * dt
        self.y += uy * self.speed * dt

    def _place_on_final(self, sim: "Simulation") -> None:
        self.x, self.y = sim.airport.on_final(self.dist)
        glide = math.tan(math.radians(sim.airport.runway["glide_slope_deg"]))
        self.alt = max(0.0, (self.dist + sim.airport.runway["touchdown_m"]) * glide)

    def _transition(self, sim: "Simulation", new: State) -> None:
        old, self.state = self.state, new
        sim.log(self.callsign, f"{old.value} → {new.value}", kind="state")

    # --- output ------------------------------------------------------------

    def to_dict(self) -> dict:
        eta = self.eta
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
            "dest_stand": self.dest_stand,
            "intent": self.intent,
            "route": self.path.node_ids if self.path and self.state in ON_GROUND else [],
            "s": round(self.s, 1),
            "dist_m": round(self.dist) if self.state is State.APPROACH else None,
            "eta_s": round(eta) if eta is not None else None,
            "waiting_for": self.waiting_for,
            "clearance": self.clearance.value if self.clearance else None,
        }
