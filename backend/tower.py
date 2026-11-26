"""Tower controller.

Two shared resources are handed out here:
  * stand exits: a start request is approved only when the stand's exit node
    can be reserved (no traffic about to pass in front of the stand);
  * the runway: exclusive owner plus a FIFO departure queue.

The simulation runs in a single asyncio loop, so there is no real concurrency:
these "locks" are explicit owners and queues, mutated only between ticks.
That keeps the logic deterministic and testable.
"""
from __future__ import annotations

from collections import deque
from typing import TYPE_CHECKING, Callable

from .aircraft import Aircraft, Clearance, State

if TYPE_CHECKING:
    from .airport import Airport
    from .ground import GroundControl


class Tower:
    def __init__(self, airport: "Airport", ground: "GroundControl", log: Callable[..., None]):
        self.airport = airport
        self.ground = ground
        self.log = log
        self.rwy = airport.runway["id"].split("/")[0]   # departures use RWY 09
        self.hp = airport.holding_point
        self.runway_owner: str | None = None
        self.departure_queue: deque[str] = deque()
        self.start_queue: deque[str] = deque()

    # --- requests -------------------------------------------------------------

    def request_start(self, ac: Aircraft) -> None:
        """Operator released the aircraft: it now asks for pushback / taxi-out."""
        what = "pushback" if ac.stand_type == "gate" else "taxi"
        self.log(ac.callsign, f"At {ac.stand}, ready for {what}", kind="pilot")
        self.start_queue.append(ac.callsign)

    def request_taxi(self, ac: Aircraft, from_node: str) -> tuple[str, ...]:
        """After pushback: taxi clearance along the shortest route to the holding point."""
        route = self.airport.route(from_node, self.hp)
        self.log(ac.callsign, f"Taxi to {self.hp} via {' '.join(route[1:-1]) or 'direct'}, hold short runway {self.rwy}")
        return route

    def request_takeoff(self, ac: Aircraft) -> None:
        self.departure_queue.append(ac.callsign)
        if self.runway_owner is not None or len(self.departure_queue) > 1:
            self.log(ac.callsign, f"Hold short runway {self.rwy}, number {len(self.departure_queue)} for departure")

    def runway_vacated(self, ac: Aircraft) -> None:
        if self.runway_owner == ac.callsign:
            self.runway_owner = None
            self.log(ac.callsign, f"Runway {self.rwy} vacated", kind="info")

    # --- per-tick decisions -----------------------------------------------------

    def update(self, aircraft: dict[str, Aircraft]) -> None:
        self._process_starts(aircraft)
        self._process_runway(aircraft)

    def _process_starts(self, aircraft: dict[str, Aircraft]) -> None:
        # FIFO, but a blocked request does not block the ones behind it.
        for cs in list(self.start_queue):
            ac = aircraft.get(cs)
            if ac is None or ac.state is not State.START_PENDING:
                self.start_queue.remove(cs)
                continue
            exit_node = self.airport.exit_node(ac.stand)
            if not self.ground.try_acquire(exit_node, cs):
                if not ac.standby_sent:
                    ac.standby_sent = True
                    self.log(cs, f"Standby, traffic at {exit_node} ({self.ground.holder(exit_node)})")
                continue
            self.start_queue.remove(cs)
            if ac.stand_type == "gate":
                ac.receive(Clearance.PUSH_AND_START, (ac.stand, exit_node))
                self.log(cs, f"Push and start approved, face {self._push_direction(ac.stand)}")
            else:
                route = self.airport.route(ac.stand, self.hp)
                ac.receive(Clearance.TAXI, route)
                self.log(cs, f"Taxi to {self.hp} via {' '.join(route[1:-1])}, hold short runway {self.rwy}")

    def _process_runway(self, aircraft: dict[str, Aircraft]) -> None:
        while self.departure_queue and self.departure_queue[0] not in aircraft:
            self.departure_queue.popleft()
        if self.runway_owner is None and self.departure_queue:
            cs = self.departure_queue.popleft()
            self.runway_owner = cs
            aircraft[cs].receive(Clearance.CLEARED_TAKEOFF)
            self.log(cs, f"Runway {self.rwy}, cleared for takeoff")

    def _push_direction(self, stand: str) -> str:
        """Which way the nose will point after pushback (toward the holding point)."""
        route = self.airport.route(self.airport.exit_node(stand), self.hp)
        a, b = self.airport.nodes[route[0]], self.airport.nodes[route[1]]
        dx, dy = b.x - a.x, b.y - a.y
        return ("east" if dx > 0 else "west") if abs(dx) >= abs(dy) else ("north" if dy > 0 else "south")

    def to_dict(self) -> dict:
        return {
            "id": self.airport.runway["id"],
            "occupied_by": self.runway_owner,
            "queue": list(self.departure_queue),
            "start_queue": list(self.start_queue),
        }
