"""Stage 3: arrivals (holding stack, approach, go-around, landing, taxi-in),
towing between gates and parking, mixed-mode runway."""
from backend.aircraft import AT_STAND, State
from conftest import check_invariants, run

ARRIVAL_FLOW = [State.HOLDING, State.APPROACH, State.LANDING_ROLL, State.TAXI_IN, State.PARKED]


def record_states(sim, callsign):
    seen = []

    def check(s):
        check_invariants(s)
        ac = s.aircraft.get(callsign)
        if ac and (not seen or seen[-1] != ac.state):
            seen.append(ac.state)
    return seen, check


def events(sim, callsign, text):
    return [e for e in sim.events if e["callsign"] == callsign and text in e["msg"]]


def test_arrival_lands_and_parks_at_a_gate(sim):
    ac = sim.spawn_arrival()
    assert sim.airport.stand_type(ac.dest_stand) == "gate"
    seen, check = record_states(sim, ac.callsign)
    check(sim)
    run(sim, 900, check, until=lambda s: ac.state is State.PARKED)
    assert seen == ARRIVAL_FLOW
    assert ac.stand_type == "gate" and ac.heading == sim.airport.parked_heading(ac.stand)
    assert sim.ground.holder(ac.stand) == ac.callsign


def test_arrival_uses_parking_when_gates_are_full(sim):
    for g in ("G1", "G2", "G3"):
        sim.spawn(stand=g)
    ac = sim.spawn_arrival()
    assert sim.airport.stand_type(ac.dest_stand) == "parking"
    run(sim, 900, check_invariants, until=lambda s: ac.state is State.PARKED)
    assert ac.state is State.PARKED and ac.stand_type == "parking"
    exit_node = sim.airport.nodes[sim.airport.exit_node(ac.stand)]
    assert exit_node.y > ac.y and ac.heading == 180.0        # nose-in, tail to the lane; no turn on the stand


def test_full_airport_holds_arrival_until_a_stand_frees(sim):
    parked = {stand: sim.spawn(stand=stand) for stand in sim.airport.stands}
    ac = sim.spawn_arrival()
    run(sim, 300, check_invariants)
    assert ac.state is State.HOLDING and ac.dest_stand is None

    sim.start(parked["G2"].callsign)
    run(sim, 2000, check_invariants, until=lambda s: ac.state is State.PARKED)
    assert ac.state is State.PARKED and ac.stand == "G2"


def test_holding_capacity_refuses_extra_arrivals(sim):
    for stand in sim.airport.stands:
        sim.spawn(stand=stand)
    cap = sim.airport.arrivals["holding_capacity"]
    for _ in range(cap):
        assert sim.handle_command({"type": "arrival"})["ok"]
    result = sim.handle_command({"type": "arrival"})
    assert not result["ok"] and "holding full" in result["error"]


def test_tow_without_free_stand_is_refused_and_aircraft_stays_usable(sim):
    for g in ("G1", "G2", "G3"):
        sim.spawn(stand=g)
    ac = sim.spawn(stand="P1")
    result = sim.handle_command({"type": "tow", "callsign": ac.callsign.lower()})
    assert not result["ok"] and result["callsign"] == ac.callsign and "no free gate" in result["error"]
    assert ac.state is State.PARKED and ac.dest_stand is None and not sim.tower.start_queue
    assert sim.handle_command({"type": "tow", "callsign": ac.callsign, "to": "parking"})["ok"]   # other type still works
    run(sim, 900, check_invariants, until=lambda s: ac.state is State.PARKED and ac.stand != "P1")
    assert ac.stand_type == "parking" and ac.stand != "P1"
    assert sim.handle_command({"type": "start", "callsign": ac.callsign})["ok"]


def test_go_around_when_runway_is_blocked(sim):
    ac = sim.spawn_arrival()
    sim.tower.runway_owner = "BLOCK"                        # something occupies the runway
    seen, check = record_states(sim, ac.callsign)
    check(sim)
    run(sim, 600, check, until=lambda s: ac.state is State.GO_AROUND)
    assert ac.state is State.GO_AROUND and events(sim, ac.callsign, "Go around")
    sim.tower.runway_owner = None
    run(sim, 1200, check, until=lambda s: ac.state is State.PARKED)
    assert seen == [State.HOLDING, State.APPROACH, State.GO_AROUND, State.HOLDING, State.APPROACH,
                    State.LANDING_ROLL, State.TAXI_IN, State.PARKED]


def test_departure_waits_for_landing_traffic(sim):
    dep = sim.spawn(stand="G1")
    arr = sim.spawn_arrival()
    sim.start(dep.callsign)
    run(sim, 1200, check_invariants, until=lambda s: dep.callsign not in s.aircraft and arr.state is State.PARKED)
    vacated = events(sim, arr.callsign, "vacated")[0]["t"]
    cleared = events(sim, dep.callsign, "cleared for takeoff")[0]["t"]
    assert events(sim, dep.callsign, "landing traffic")
    assert cleared >= vacated


def test_tow_gate_to_parking_and_back(sim):
    ac = sim.spawn(stand="G2")
    seen, check = record_states(sim, ac.callsign)
    check(sim)
    sim.tow(ac.callsign)                                     # default: to the other stand type
    target = ac.dest_stand
    assert sim.airport.stand_type(target) == "parking"
    run(sim, 1500, check, until=lambda s: ac.state is State.PARKED)
    assert ac.stand == target and sim.ground.holder("G2") is None
    assert seen == [State.PARKED, State.START_PENDING, State.TOWING, State.PARKED]

    sim.tow(ac.callsign, "gate")
    run(sim, 1500, check_invariants, until=lambda s: ac.state is State.PARKED)
    assert ac.stand_type == "gate" and ac.heading == sim.airport.parked_heading(ac.stand)


def test_busy_mixed_traffic_settles_without_deadlock(sim):
    for stand in ("G1", "G3", "P2", "P4"):
        sim.spawn(stand=stand)
    for _ in range(3):
        sim.spawn_arrival()
    sim.start("ROT301")                                      # G1
    sim.start("TVS303")                                      # P2
    run(sim, 400, check_invariants)
    sim.tow("WZZ302")                                        # G3 -> parking (P2 is free by now)
    run(sim, 300, check_invariants)
    sim.handle_command({"type": "arrival"})
    sim.handle_command({"type": "start_all"})
    run(sim, 3000, check_invariants,
        until=lambda s: all(a.state is State.PARKED for a in s.aircraft.values()) and not s.tower.holding)

    states = {a.callsign: a.state for a in sim.aircraft.values()}
    assert all(st is State.PARKED for st in states.values()), states
    parked_stands = {a.stand: a.callsign for a in sim.aircraft.values()}
    assert sim.ground.owner == parked_stands


def test_new_command_validation(sim):
    ac = sim.spawn(stand="G1")
    sim.start(ac.callsign)
    assert not sim.handle_command({"type": "tow", "callsign": ac.callsign})["ok"]      # already leaving
    assert not sim.handle_command({"type": "tow", "callsign": "NOPE1"})["ok"]
    b = sim.spawn(stand="G2")
    assert not sim.handle_command({"type": "tow", "callsign": b.callsign, "to": "hangar"})["ok"]
    assert not sim.handle_command({"type": "arrival", "callsign": "x"})["ok"]


def test_random_traffic_never_deadlocks(sim):
    """20 minutes of random arrivals, departures and tows, then no new commands:
    everything must end parked (or holding because every stand is taken)."""
    import random
    rnd = random.Random(21)
    for stand in rnd.sample(sim.airport.stands, 4):
        sim.spawn(stand=stand)
    while sim.t < 1200:
        run(sim, rnd.uniform(10, 40), check_invariants)
        parked = [a for a in sim.aircraft.values() if a.state is State.PARKED]
        r = rnd.random()
        if r < 0.15:
            sim.handle_command({"type": "arrival"})
        elif r < 0.3 and parked:
            sim.start(rnd.choice(parked).callsign)
        elif parked:
            sim.handle_command({"type": "tow", "callsign": rnd.choice(parked).callsign})

    def settled(s):
        full = not s.tower.free_stands()
        return all(a.state is State.PARKED or (a.state is State.HOLDING and full) for a in s.aircraft.values())

    run(sim, 3600, check_invariants, until=settled)
    assert settled(sim), [(a.callsign, a.state.value, a.waiting_for) for a in sim.aircraft.values()]
