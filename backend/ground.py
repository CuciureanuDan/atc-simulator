"""Ground control: exclusive reservation of graph nodes (intersections, stands,
holding point, runway exit).

Rules, enforced by Aircraft and Tower:
  * On a one-way taxiway, nodes are reserved one at a time: an aircraft asks
    for the next node when it is REQUEST_DISTANCE away and, if refused, stops
    HOLD_DISTANCE before it.
  * Before entering a two-way stretch (stand stub, parking lane) or running
    against a one-way taxiway (tows), the whole stretch, including the node
    where it rejoins one-way flow, is reserved at once or not at all. Like a
    single-track railway: nobody can meet head-on in a stretch they own whole.
  * A stretch is only granted if no other aircraft is physically on its edges
    (on a long one-way edge an aircraft can sit between two nodes it no longer
    or not yet holds; a tow running the other way must not meet it).
  * A node is released once the aircraft is CLEAR_DISTANCE past it.
  * A stand is held by the aircraft parked on it, and by an arrival or tow
    from the moment that stand is assigned to it.

Why this cannot deadlock: one-way taxiways only lead toward the holding point
or into a two-way stretch, so waiting on them never forms a circle; and an
aircraft never waits while holding part of a two-way stretch.
"""
from __future__ import annotations

import math
from typing import Iterable

REQUEST_DISTANCE = 120.0  # m before a node: ask for it (enough to stop from taxi speed if refused)
HOLD_DISTANCE = 60.0      # m before a refused node: where the aircraft waits
CLEAR_DISTANCE = 50.0     # m past a node: ~fuselage length + half a taxiway width
EDGE_TOLERANCE = 15.0     # m from an edge's centreline: counts as being on that edge


class GroundControl:
    def __init__(self) -> None:
        self.owner: dict[str, str] = {}

    def try_acquire(self, node: str, callsign: str) -> bool:
        return self.try_acquire_all([node], callsign)

    def try_acquire_all(self, nodes: list[str], callsign: str) -> bool:
        """All-or-nothing: either every node becomes ours, or none changes."""
        if any(self.owner.get(n, callsign) != callsign for n in nodes):
            return False
        for n in nodes:
            self.owner[n] = callsign
        return True

    def try_acquire_stretch(self, nodes: list[str], callsign: str, airport, others: Iterable) -> bool:
        """try_acquire_all for a multi-node stretch, refused while another aircraft
        is on one of its edges. `others` = aircraft moving on the ground."""
        if len(nodes) > 1 and self.edge_occupant(nodes, callsign, airport, others):
            return False
        return self.try_acquire_all(nodes, callsign)

    def edge_occupant(self, nodes: list[str], callsign: str, airport, others: Iterable) -> str | None:
        segs = [(airport.nodes[a], airport.nodes[b]) for a, b in zip(nodes, nodes[1:])]
        for ac in others:
            if ac.callsign == callsign:
                continue
            for a, b in segs:
                length = math.hypot(b.x - a.x, b.y - a.y)
                ux, uy = (b.x - a.x) / length, (b.y - a.y) / length
                along = (ac.x - a.x) * ux + (ac.y - a.y) * uy
                lateral = abs((ac.x - a.x) * uy - (ac.y - a.y) * ux)
                if -EDGE_TOLERANCE <= along <= length + EDGE_TOLERANCE and lateral <= EDGE_TOLERANCE:
                    return ac.callsign
        return None

    def blocker(self, nodes: list[str], callsign: str) -> str | None:
        """Who holds the first node in `nodes` that is not ours (for messages)."""
        for n in nodes:
            cs = self.owner.get(n)
            if cs is not None and cs != callsign:
                return cs
        return None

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
