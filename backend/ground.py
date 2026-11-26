"""Ground control: exclusive reservation of graph nodes (intersections, stands,
holding point).

Rules, enforced by Aircraft:
  * Before reaching a node, an aircraft must hold it. It asks when the node is
    REQUEST_DISTANCE ahead; if refused, it stops HOLD_DISTANCE before the node.
  * A node is released once the aircraft is CLEAR_DISTANCE past it (the tail
    is clear of the intersection).
  * A stand is held by the aircraft parked on it; pushback / taxi-out needs the
    stand's exit node first.

Deadlock: in this layout every route flows toward the holding point, so each
edge is only ever used in one direction and a circular wait cannot form.
Two-way traffic (arrivals) would also need directional edge locks.
"""
from __future__ import annotations

REQUEST_DISTANCE = 120.0  # m before a node: ask for it (enough to stop from taxi speed if refused)
HOLD_DISTANCE = 60.0      # m before a refused node: where the aircraft waits
CLEAR_DISTANCE = 50.0     # m past a node: ~fuselage length + half a taxiway width


class GroundControl:
    def __init__(self) -> None:
        self.owner: dict[str, str] = {}

    def try_acquire(self, node: str, callsign: str) -> bool:
        current = self.owner.get(node)
        if current is None:
            self.owner[node] = callsign
            return True
        return current == callsign

    def holder(self, node: str) -> str | None:
        return self.owner.get(node)

    def held_by(self, callsign: str) -> list[str]:
        return [n for n, cs in self.owner.items() if cs == callsign]

    def release(self, node: str, callsign: str) -> None:
        if self.owner.get(node) == callsign:
            del self.owner[node]

    def release_all(self, callsign: str) -> None:
        for n in self.held_by(callsign):
            del self.owner[n]

    def to_dict(self) -> dict[str, str]:
        return dict(self.owner)
