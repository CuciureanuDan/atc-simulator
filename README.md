# ATC simulation

Simulator de trafic la sol: avioane parcate la porți sau în parcare, plecate la comanda operatorului, rulare cu rezervare de intersecții, pistă ca resursă exclusivă, afișaj tip radar de sol în browser.

## Rulare

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn backend.main:app --port 8000               # http://localhost:8000
SIM_SPEED=4 uvicorn backend.main:app --port 8000   # 4x timp simulat
pytest -q
```

Variabile: `SIM_SPEED` (întreg, pași de fizică per tick), `SIM_HZ` (default 10), `AIRPORT_FILE`, `LOG_LEVEL`.

```bash
curl -s -X POST localhost:8000/api/spawn -H 'content-type: application/json' -d '{"stand":"P2"}'
curl -s -X POST localhost:8000/api/start/ROT301
curl -s -X POST localhost:8000/api/start_all
curl -s localhost:8000/api/state | jq '.reservations'
```

## Structură

```
backend/
  data/airport.json   graful: noduri în metri, muchii, porți (gate), parcare (parking), terminal
  airport.py          graf, Dijkstra, Path (polilinie parcursă după distanță)
  ground.py           rezervarea exclusivă a nodurilor (intersecții, standuri, holding point)
  aircraft.py         Aircraft + FSM, profil de performanță
  tower.py            aprobarea plecărilor de pe stand + pista (owner + coadă FIFO)
  simulation.py       step(dt) determinist, comenzi, distanțare, snapshot
  main.py             FastAPI: /ws, /api/*, frontend static
frontend/             Canvas + panou turn (fără build, fără dependențe)
tests/                acceptanța etapelor 1–2
```

## FSM

```
PARKED ──(operator: Start)──► START_PENDING ──(turn: nodul de ieșire e liber)──┬─ gate:    PUSHBACK ─► TAXIING
                                                                              └─ parking: TAXIING
TAXIING ─► HOLDING_SHORT ─► LINE_UP ─► TAKEOFF_ROLL ─► AIRBORNE ─► EXITED
```

## Protocol WebSocket `/ws`

Server → client: `airport` o dată, apoi `snapshot` la fiecare tick (`aircraft`, `runway`, `reservations`, `events`).
Client → server: `{"type":"spawn","stand"?,"callsign"?}`, `{"type":"start","callsign"}`, `{"type":"start_all"}`; fiecare primește `ack`.

## Rezervarea nodurilor

- Un avion cere nodul următor când e la 120 m de el; dacă e ocupat, se oprește la 60 m înainte.
- Eliberează nodul când a trecut 50 m de el (coada e în afara intersecției).
- Standul e rezervat cât timp avionul e parcat; plecarea e aprobată doar când nodul de ieșire al standului poate fi rezervat.
- Fără deadlock în acest layout: toate rutele merg spre holding point, deci fiecare muchie e folosită într-un singur sens.

## Limitări

- Doar plecări, doar pista 09. Traficul în dublu sens (sosiri) ar cere și blocare direcțională pe muchii.
- Decolarea e aprobată automat când pista e liberă; nu există separare în timp între decolări.
