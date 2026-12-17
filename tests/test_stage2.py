"""Stage 2: aircraft wait on stands until released; every stand is left by
pushback; node reservations keep taxiing traffic apart."""
import math

from backend.aircraft import State
from conftest import check_invariants, run

GATE_FLOW = [State.PARKED, State.START_PENDING, State.PUSHBACK, State.TAXIING, State.HOLDING_SHORT,
             State.LINE_UP, State.TAKEOFF_ROLL, State.AIRBORNE]
PARKING_FLOW = GATE_FLOW


def record_states(sim, callsign):
    seen = []

    def check(s):
        check_invariants(s)
        ac = s.aircraft.get(callsign)
        if ac and (not seen or seen[-1] != ac.state):
            seen.append(ac.state)
    return seen, check


def test_routes_are_shortest_and_avoid_runway(airport):
    assert airport.route("G1", "HP_A") == ("G1", "TW_1", "TW_W", "HP_A")
    for stand in airport.stands:
        route = airport.route(stand, "HP_A")
        assert route[0] == stand and route[-1] == "HP_A"
        assert not any(airport.nodes[n].type == "runway" for n in route)


def test_parked_aircraft_never_move_on_their_own(sim):
    g, p = sim.spawn(stand="G2"), sim.spawn(stand="P3")
    before = [(a.x, a.y) for a in (g, p)]
    run(sim, 600)
    assert [a.state for a in (g, p)] == [State.PARKED, State.PARKED]
    assert [(a.x, a.y) for a in (g, p)] == before
    assert sim.ground.owner == {"G2": g.callsign, "P3": p.callsign}


def test_gate_departure_pushes_back(sim):
    ac = sim.spawn(stand="G1")
    seen, check = record_states(sim, ac.callsign)
    run(sim, 1, check)
    sim.start(ac.callsign)
    run(sim, 900, check)
    assert seen == GATE_FLOW


def test_parking_departure_pushes_back(sim):
    ac = sim.spawn(stand="P2")
    seen, check = record_states(sim, ac.callsign)
    run(sim, 1, check)
    sim.start(ac.callsign)
    parked_heading = ac.heading
    run(sim, 900, check, until=lambda s: ac.state is State.TAXIING)
    assert ac.heading != parked_heading            # pushed out tail first, then turned onto the lane
    run(sim, 900, check)
    assert seen == PARKING_FLOW


def test_pushback_waits_for_passing_traffic(sim):
    taxiing = sim.spawn(stand="P1")
    gate = sim.spawn(stand="G3")
    sim.start(taxiing.callsign)
    run(sim, 600, check_invariants, until=lambda s: s.ground.holder("TW_3") == taxiing.callsign)
    assert sim.ground.holder("TW_3") == taxiing.callsign

    sim.start(gate.callsign)
    run(sim, 1)
    assert gate.state is State.START_PENDING
    assert any("Standby" in e["msg"] and e["callsign"] == gate.callsign for e in sim.events)

    run(sim, 600, check_invariants, until=lambda s: gate.state is State.PUSHBACK)
    assert gate.state is State.PUSHBACK
    tw3 = sim.airport.nodes["TW_3"]
    assert math.hypot(taxiing.x - tw3.x, taxiing.y - tw3.y) >= 50


def test_full_airport_departs_without_conflict_or_deadlock(sim):
    for stand in sim.airport.stands:
        sim.spawn(stand=stand)
    result = sim.handle_command({"type": "start_all"})
    assert result["ok"] and len(result["started"]) == len(sim.airport.stands)

    run(sim, 1500, check_invariants)

    assert not sim.aircraft, f"stuck: {[a.to_dict() for a in sim.aircraft.values()]}"
    assert sim.ground.owner == {}
    takeoffs = [e for e in sim.events if "cleared for takeoff" in e["msg"]]
    assert len(takeoffs) == len(sim.airport.stands)


def test_command_validation(sim):
    ac = sim.spawn(stand="G1")
    assert not sim.handle_command({"type": "spawn", "stand": "G1"})["ok"]
    assert not sim.handle_command({"type": "spawn", "stand": "X9"})["ok"]
    assert not sim.handle_command({"type": "start", "callsign": "NOPE1"})["ok"]
    assert sim.handle_command({"type": "start", "callsign": ac.callsign.lower()})["ok"]
    assert not sim.handle_command({"type": "start", "callsign": ac.callsign})["ok"]   # already started
    for stand in sim.airport.stands[1:]:
        sim.spawn(stand=stand)
    assert not sim.handle_command({"type": "spawn"})["ok"]                            # airport full
    assert not sim.handle_command({"type": "bogus"})["ok"]
