"""Airport graph, routing and path geometry.

All coordinates are in a local metric frame: x = east, y = north, meters.
Headings follow aviation convention: 0 = north, 90 = east, clockwise.
"""
from __future__ import annotations

import heapq
import json
import math
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path as FsPath

STAND_TYPES = ("gate", "parking")   # gate = contact stand with pushback, parking = remote taxi-out stand
GROUND_EDGE_KINDS = ("taxiway", "apron")


def heading_deg(dx: float, dy: float) -> float:
    """Aviation heading of a vector in the (east, north) frame."""
    return (90.0 - math.degrees(math.atan2(dy, dx))) % 360.0


@dataclass(frozen=True)
class Node:
    id: str
    x: float
    y: float
    type: str


class Path:
    """A polyline through graph nodes, addressed by distance s from its start."""

    def __init__(self, node_ids: list[str], points: list[tuple[float, float]]):
        if len(points) < 2:
            raise ValueError("a path needs at least two points")
        self.node_ids = node_ids
        self.points = points
        self.seg_lengths = [math.dist(a, b) for a, b in zip(points, points[1:])]
        self.length = sum(self.seg_lengths)
        self.node_s = [0.0]                       # path distance of every node
        for seg in self.seg_lengths:
            self.node_s.append(self.node_s[-1] + seg)

    def _locate(self, s: float) -> tuple[int, float]:
        s = max(0.0, min(s, self.length))
        for i, seg in enumerate(self.seg_lengths):
            if s <= seg or i == len(self.seg_lengths) - 1:
                return i, min(s, seg)
            s -= seg
        raise AssertionError("unreachable")

    def pose_at(self, s: float) -> tuple[float, float, float]:
        """(x, y, heading) at path distance s."""
        i, d = self._locate(s)
        (x0, y0), (x1, y1) = self.points[i], self.points[i + 1]
        seg = self.seg_lengths[i]
        t = d / seg if seg else 0.0
        return x0 + (x1 - x0) * t, y0 + (y1 - y0) * t, heading_deg(x1 - x0, y1 - y0)

    def nodes_ahead(self, s: float) -> list[tuple[str, float]]:
        """(node id, distance from s) for every node still in front of s."""
        return [(n, ns - s) for n, ns in zip(self.node_ids, self.node_s) if ns > s + 0.01]

    def distance_ahead(self, s_from: float, x: float, y: float, max_lateral: float) -> float | None:
        """Path distance from s_from to the point (x, y), if (x, y) lies on the
        remaining path (within max_lateral meters of it). None otherwise."""
        best: float | None = None
        for (x0, y0), (x1, y1), seg, start in zip(self.points, self.points[1:], self.seg_lengths, self.node_s):
            if start + seg <= s_from or seg == 0:
                continue
            ux, uy = (x1 - x0) / seg, (y1 - y0) / seg
            along = (x - x0) * ux + (y - y0) * uy
            if 0.0 <= along <= seg:
                lateral = abs((x - x0) * uy - (y - y0) * ux)
                s_point = start + along
                if lateral <= max_lateral and s_point > s_from + 1.0:
                    d = s_point - s_from
                    best = d if best is None else min(best, d)
        return best


class Airport:
    def __init__(self, raw: dict):
        self.raw = raw
        self.name: str = raw["name"]
        self.nodes: dict[str, Node] = {
            nid: Node(nid, float(n["x"]), float(n["y"]), n["type"]) for nid, n in raw["nodes"].items()
        }
        self.edges: list[dict] = raw["edges"]
        self.runway: dict = raw["runway"]
        self.buildings: list[dict] = raw.get("buildings", [])
        self.exit_radius_m: float = float(raw.get("exit_radius_m", 6000))

        self.adjacency: dict[str, list[tuple[str, float, str]]] = {nid: [] for nid in self.nodes}
        for e in self.edges:
            a, b = e["from"], e["to"]
            if a not in self.nodes or b not in self.nodes:
                raise ValueError(f"edge {a}-{b} references an unknown node")
            d = math.dist((self.nodes[a].x, self.nodes[a].y), (self.nodes[b].x, self.nodes[b].y))
            self.adjacency[a].append((b, d, e["kind"]))
            self.adjacency[b].append((a, d, e["kind"]))

        thr, end = self.nodes[self.runway["threshold"]], self.nodes[self.runway["end"]]
        self.runway_length = math.dist((thr.x, thr.y), (end.x, end.y))
        self.runway_heading = heading_deg(end.x - thr.x, end.y - thr.y)
        self.runway_dir = ((end.x - thr.x) / self.runway_length, (end.y - thr.y) / self.runway_length)
        self.runway_threshold = (thr.x, thr.y)
        self.holding_point: str = self.runway["holding_point"]
        self._validate()

    @classmethod
    def load(cls, path: str | FsPath) -> "Airport":
        with open(path, encoding="utf-8") as f:
            return cls(json.load(f))

    # --- queries -----------------------------------------------------------------

    @property
    def stands(self) -> list[str]:
        return [nid for nid, n in self.nodes.items() if n.type in STAND_TYPES]

    def stand_type(self, stand: str) -> str:
        return self.nodes[stand].type

    def exit_node(self, stand: str) -> str:
        """The taxiway-side node a stand connects to."""
        return self.adjacency[stand][0][0]

    def reservable(self, node: str) -> bool:
        """Runway nodes belong to the tower's runway lock, not to ground reservations."""
        return self.nodes[node].type != "runway"

    @lru_cache(maxsize=None)
    def route(self, start: str, goal: str) -> tuple[str, ...]:
        """Shortest ground route (Dijkstra) over taxiway/apron edges.
        Runway nodes and other stands are never used as intermediate nodes."""
        dist = {start: 0.0}
        prev: dict[str, str] = {}
        heap = [(0.0, start)]
        while heap:
            d, u = heapq.heappop(heap)
            if u == goal:
                break
            if d > dist[u]:
                continue
            for v, w, kind in self.adjacency[u]:
                if kind not in GROUND_EDGE_KINDS:
                    continue
                if v != goal and (self.nodes[v].type == "runway" or self.nodes[v].type in STAND_TYPES):
                    continue
                nd = d + w
                if nd < dist.get(v, math.inf):
                    dist[v], prev[v] = nd, u
                    heapq.heappush(heap, (nd, v))
        if goal not in dist:
            raise ValueError(f"no ground route from {start} to {goal}")
        out = [goal]
        while out[-1] != start:
            out.append(prev[out[-1]])
        return tuple(reversed(out))

    def path(self, node_ids) -> Path:
        node_ids = list(node_ids)
        return Path(node_ids, [(self.nodes[n].x, self.nodes[n].y) for n in node_ids])

    def along_runway(self, x: float, y: float) -> float:
        """Distance past the threshold, measured along the runway axis."""
        tx, ty = self.runway_threshold
        return (x - tx) * self.runway_dir[0] + (y - ty) * self.runway_dir[1]

    # --- validation & output ------------------------------------------------------

    def _validate(self) -> None:
        edge_set = {frozenset((e["from"], e["to"])) for e in self.edges}
        for name in ("lineup_route", "takeoff_route"):
            route = self.runway[name]
            for a, b in zip(route, route[1:]):
                if frozenset((a, b)) not in edge_set:
                    raise ValueError(f"{name}: no edge between {a} and {b}")
        for stand in self.stands:
            if len(self.adjacency[stand]) != 1:
                raise ValueError(f"stand {stand} must connect to exactly one node")
            self.route(stand, self.holding_point)    # raises if unreachable

    def to_dict(self) -> dict:
        """Static layout sent to clients once, on connect."""
        return {
            "name": self.name,
            "nodes": {nid: {"x": n.x, "y": n.y, "type": n.type} for nid, n in self.nodes.items()},
            "edges": self.edges,
            "buildings": self.buildings,
            "runway": {
                "id": self.runway["id"],
                "width_m": self.runway["width_m"],
                "threshold": self.runway["threshold"],
                "end": self.runway["end"],
                "holding_point": self.holding_point,
            },
        }
