import math
from pathlib import Path

import pytest

from backend.aircraft import AT_STAND, ON_GROUND, State
from backend.airport import Airport
from backend.simulation import Simulation

AIRPORT = Path(__file__).resolve().parent.parent / "backend" / "data" / "airport.json"
DT = 0.1


@pytest.fixture
def airport() -> Airport:
    return Airport.load(AIRPORT)


@pytest.fixture
def sim(airport: Airport) -> Simulation:
    return Simulation(airport)


def run(sim: Simulation, seconds: float, check=None, until=None) -> None:
    """Advance the simulation; stop early when `until(sim)` is true or nothing is left."""
    for _ in range(int(seconds / DT)):
        sim.step(DT)
        if check:
            check(sim)
        if until and until(sim):
            return
        if not sim.aircraft:
            return


def check_invariants(sim: Simulation) -> None:
    on_runway = [a.callsign for a in sim.aircraft.values() if a.occupies_runway]
    assert len(on_runway) <= 1, f"t={sim.t:.1f}: runway shared by {on_runway}"

    moving = [a for a in sim.aircraft.values() if a.state in ON_GROUND and a.state not in AT_STAND]
    for i, a in enumerate(moving):
        for b in moving[i + 1:]:
            d = math.hypot(a.x - b.x, a.y - b.y)
            assert d > 40, f"t={sim.t:.1f}: {a.callsign} and {b.callsign} only {d:.0f} m apart"

    for node, cs in sim.ground.owner.items():
        assert cs in sim.aircraft, f"t={sim.t:.1f}: {node} held by departed {cs}"

    for a in sim.aircraft.values():
        if a.state is State.LANDING_ROLL and not a.runway_vacated:
            assert sim.tower.runway_owner == a.callsign, f"t={sim.t:.1f}: {a.callsign} landed without the runway"

    # On the ground an aircraft only ever turns at a taxiway corner (90 degrees here);
    # a bigger jump between two ticks means it spun around in place.
    last = sim.__dict__.setdefault("_test_headings", {})
    now = {a.callsign: a.heading for a in sim.aircraft.values() if a.state in ON_GROUND}
    for cs, h in now.items():
        if cs in last:
            turn = abs((h - last[cs] + 180) % 360 - 180)
            assert turn <= 90.5, f"t={sim.t:.1f}: {cs} turned {turn:.0f} deg in one tick ({sim.aircraft[cs].state.value})"
    sim._test_headings = now

    finals = sorted(a.dist for a in sim.aircraft.values() if a.state is State.APPROACH)
    for d1, d2 in zip(finals, finals[1:]):
        assert d2 - d1 >= 5000, f"t={sim.t:.1f}: aircraft on final only {d2 - d1:.0f} m apart"
