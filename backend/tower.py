"""Tower controller: hands out stands, ground movements and the runway.

Resources and the rule for each:
  * stands: an arrival or a tow gets its destination stand before it moves
    (arrivals before they even start the approach);
  * leaving a stand: approved only when the first stretch of the route can be
    reserved (ground.py);
  * the runway: one user at a time, arrivals first. A departure is cleared
    only if the next arrival is far enough out; a landing only if the runway
    is free and its exit can be reserved, otherwise the arrival goes around.

The simulation runs in a single asyncio loop, so these "locks" are explicit
owners and queues mutated between ticks: deterministic and testable.
"""
from __future__ import annotations

from collections import deque
from typing import TYPE_CHECKING, Callable

from .aircraft import AT_STAND, ON_GROUND, Aircraft, Clearance, State

if TYPE_CHECKING:
    from .airport import Airport
    from .ground import GroundControl


class Tower:
    def __init__(self, airport: "Airport", ground: "GroundControl", log: Callable[..., None]):
        self.airport = airport
        self.ground = ground
        self.log = log
        self.cfg = airport.arrivals
        self.rwy = airport.runway["id"].split("/")[0]   # runway in use: 09, for departures and arrivals
        self.hp = airport.holding_point
        self.runway_owner: str | None = None
        self.departure_queue: deque[str] = deque()
        self.start_queue: deque[str] = deque()        # departures and tows waiting to leave a stand
        self.holding: deque[str] = deque()            # arrival holding stack, front = next to approach
        self._landing_owner = False                   # runway currently held by a landing aircraft

    # --- stands ------------------------------------------------------------------

    def free_stands(self, kind: str | None = None) -> list[str]:
        return [s for s in self.airport.stands
                if self.ground.holder(s) is None and (kind is None or self.airport.stand_type(s) == kind)]

    def _nearest(self, start: str, candidates: list[str], contraflow: bool = False) -> str | None:
        if not candidates:
            return None
        return min(candidates, key=lambda s: self.airport.route_length(self.airport.route(start, s, contraflow)))

    def pick_arrival_stand(self) -> str | None:
        """Gates first (passengers walk straight into the terminal), parking otherwise."""
        exit_ = self.airport.runway_exit
        return self._nearest(exit_, self.free_stands("gate")) or self._nearest(exit_, self.free_stands("parking"))

    # --- requests from the operator / aircraft -----------------------------------

    def request_start(self, ac: Aircraft) -> None:
        what = "pushback" if ac.stand_type == "gate" else "taxi"
        self.log(ac.callsign, f"At {ac.stand}, ready for {what}", kind="pilot")
        self.start_queue.append(ac.callsign)

    def request_tow(self, ac: Aircraft, kind: str) -> str:
        target = self._nearest(ac.stand, self.free_stands(kind), contraflow=True)
        if target is None:
            raise ValueError(f"no free {kind} stand")
        self.ground.try_acquire(target, ac.callsign)
        ac.dest_stand = target
        self.log(ac.callsign, f"Tow requested {ac.stand} to {target}", kind="pilot")
        self.start_queue.append(ac.callsign)
        return target

    def request_taxi(self, ac: Aircraft, from_node: str) -> tuple[str, ...]:
        route = self.airport.route(from_node, self.hp)
        self.log(ac.callsign, f"Taxi to {self.hp} via {' '.join(route[1:-1]) or 'direct'}, hold short runway {self.rwy}")
        return route

    def request_takeoff(self, ac: Aircraft) -> None:
        self.departure_queue.append(ac.callsign)
        ac.traffic_told = False
        if len(self.departure_queue) > 1 or (self.runway_owner is not None and not self._landing_owner):
            self.log(ac.callsign, f"Hold short runway {self.rwy}, number {len(self.departure_queue)} for departure")

    def accept_arrival(self, ac: Aircraft) -> None:
        self.holding.append(ac.callsign)
        self.log(ac.callsign, f"Inbound, holding number {len(self.holding)}", kind="pilot")

    def go_around(self, ac: Aircraft) -> None:
        reason = f"{self.runway_owner} on runway" if self.runway_owner else "runway exit occupied"
        self.log(ac.callsign, f"Go around, {reason}")

    def rejoin_holding(self, ac: Aircraft) -> None:
        self.holding.appendleft(ac.callsign)          # already has a stand: first in line
        self.log(ac.callsign, "Rejoined holding, number 1 for approach")

    def taxi_in_route(self, ac: Aircraft) -> tuple[str, ...]:
        route = self.airport.route(self.airport.runway_exit, ac.dest_stand)
        self.log(ac.callsign, f"Taxi to {ac.dest_stand} via {' '.join(route[1:-1])}")
        return route

    def runway_vacated(self, ac: Aircraft) -> None:
        if self.runway_owner == ac.callsign:
            self.runway_owner = None
            self.log(ac.callsign, f"Runway {self.rwy} vacated", kind="info")

    # --- per-tick decisions -------------------------------------------------------

    def update(self, aircraft: dict[str, Aircraft]) -> None:
        self._process_arrivals(aircraft)
        self._process_starts(aircraft)
        self._process_runway(aircraft)

    def _process_arrivals(self, aircraft: dict[str, Aircraft]) -> None:
        self.holding = deque(cs for cs in self.holding if cs in aircraft and aircraft[cs].state is State.HOLDING)
        for cs in self.holding:                        # stands handed out in holding order
            ac = aircraft[cs]
            if ac.dest_stand is None:
                stand = self.pick_arrival_stand()
                if stand is None:
                    break
                self.ground.try_acquire(stand, cs)
                ac.dest_stand = stand
                self.log(cs, f"Expect stand {stand}")
        if not self.holding:
            return
        head = aircraft[self.holding[0]]
        entry = self.cfg["entry_distance_m"]
        # distances on final, counting an aircraft cleared this tick as being at the entry point
        on_final = [a.dist if a.state is State.APPROACH else entry for a in aircraft.values()
                    if a.state is State.APPROACH or (a.state is State.HOLDING and a.clearance is Clearance.APPROACH)]
        spaced = all(d <= entry - self.cfg["spacing_m"] for d in on_final)
        if head.dest_stand is not None and spaced:
            self.holding.popleft()
            head.receive(Clearance.APPROACH)
            self.log(head.callsign, f"Cleared approach runway {self.rwy}")

    def _process_starts(self, aircraft: dict[str, Aircraft]) -> None:
        # FIFO, but a blocked request does not block the ones behind it.
        for cs in list(self.start_queue):
            ac = aircraft.get(cs)
            if ac is None or ac.state is not State.START_PENDING:
                self.start_queue.remove(cs)
                continue
            if ac.intent == "tow":
                route = self.airport.route(ac.stand, ac.dest_stand, True)
            elif ac.stand_type == "gate":
                route = (ac.stand, self.airport.exit_node(ac.stand))      # pushback only
            else:
                route = self.airport.route(ac.stand, self.hp)
            first_stretch = self.airport.block_from(route, 0)
            movers = [a for a in aircraft.values() if a.state in ON_GROUND and a.state not in AT_STAND]
            if not self.ground.try_acquire_stretch(first_stretch, cs, self.airport, movers):
                if not ac.standby_sent:
                    ac.standby_sent = True
                    blocker = (self.ground.blocker(first_stretch, cs)
                               or self.ground.edge_occupant(first_stretch, cs, self.airport, movers))
                    self.log(cs, f"Standby, traffic {blocker}")
                continue
            self.start_queue.remove(cs)
            if ac.intent == "tow":
                ac.receive(Clearance.TOW, route)
                self.log(cs, f"Tow approved to {ac.dest_stand} via {' '.join(route[1:-1])}")
            elif ac.stand_type == "gate":
                ac.receive(Clearance.PUSH_AND_START, route)
                self.log(cs, f"Push and start approved, face {self._push_direction(ac.stand)}")
            else:
                ac.receive(Clearance.TAXI, route)
                self.log(cs, f"Taxi to {self.hp} via {' '.join(route[1:-1])}, hold short runway {self.rwy}")

    def _process_runway(self, aircraft: dict[str, Aircraft]) -> None:
        # 1. Landing clearance: arrivals have priority.
        finals = sorted((a for a in aircraft.values() if a.state is State.APPROACH), key=lambda a: a.dist)
        nxt = next((a for a in finals if a.clearance is not Clearance.CLEARED_TO_LAND), None)
        if (nxt and nxt.dist <= self.cfg["landing_clearance_m"] and self.runway_owner is None
                and all(a.clearance is not Clearance.CLEARED_TO_LAND for a in finals)
                and self.ground.try_acquire(self.airport.runway_exit, nxt.callsign)):
            self.runway_owner = nxt.callsign
            nxt.receive(Clearance.CLEARED_TO_LAND)
            self.log(nxt.callsign, f"Runway {self.rwy}, cleared to land, vacate via {self.airport.runway_exit}")

        # 2. Departures fit between arrivals.
        owner = aircraft.get(self.runway_owner) if self.runway_owner else None
        self._landing_owner = owner is not None and owner.state in (State.APPROACH, State.LANDING_ROLL)
        while self.departure_queue and self.departure_queue[0] not in aircraft:
            self.departure_queue.popleft()
        if not self.departure_queue:
            return
        head = aircraft[self.departure_queue[0]]
        etas = [a.eta for a in finals if a.eta is not None]
        overhead = any(a.state is State.GO_AROUND and self.airport.along_runway(a.x, a.y) < self.airport.runway_length
                       for a in aircraft.values())
        landing_traffic = self._landing_owner or (etas and min(etas) < self.cfg["departure_gap_s"]) or overhead
        if landing_traffic and not head.traffic_told:
            head.traffic_told = True
            self.log(head.callsign, f"Hold short runway {self.rwy}, landing traffic")
        if self.runway_owner is not None or landing_traffic:
            return
        self.departure_queue.popleft()
        self.runway_owner = head.callsign
        head.receive(Clearance.CLEARED_TAKEOFF)
        self.log(head.callsign, f"Runway {self.rwy}, cleared for takeoff")

    def _push_direction(self, stand: str) -> str:
        route = self.airport.route(self.airport.exit_node(stand), self.hp)
        a, b = self.airport.nodes[route[0]], self.airport.nodes[route[1]]
        dx, dy = b.x - a.x, b.y - a.y
        return ("east" if dx > 0 else "west") if abs(dx) >= abs(dy) else ("north" if dy > 0 else "south")

    def to_dict(self, aircraft: dict[str, Aircraft]) -> dict:
        owner = aircraft.get(self.runway_owner) if self.runway_owner else None
        use = None
        if owner is not None:
            use = "landing" if owner.state in (State.APPROACH, State.LANDING_ROLL) else "departing"
        return {
            "id": self.airport.runway["id"],
            "occupied_by": self.runway_owner,
            "use": use,
            "queue": list(self.departure_queue),
            "start_queue": list(self.start_queue),
            "holding": list(self.holding),
            "holding_capacity": self.cfg["holding_capacity"],
        }
