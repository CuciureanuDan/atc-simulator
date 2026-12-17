# ATC simulation

Simulator de aeroport: sosiri cu holding, apropiere, go-around și aterizare; plecări cu pushback de pe orice stand; tractare între porți și parcare; rezervarea căilor de rulare; pista folosită pe rând de sosiri și plecări. Afișaj tip radar de sol în browser.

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
curl -s -X POST localhost:8000/api/spawn -H 'content-type: application/json' -d '{"stand":"G2"}'
curl -s -X POST localhost:8000/api/arrival
curl -s -X POST localhost:8000/api/start/ROT301
curl -s -X POST 'localhost:8000/api/tow/ROT301?to=parking'
curl -s localhost:8000/api/state | jq '.runway, .reservations'
```

## Structură

```
backend/
  data/airport.json   graf (noduri în metri, muchii cu sens unic), porți, parcare, parametri sosiri
  airport.py          graf, Dijkstra cu sens unic, porțiuni de rezervat dintr-odată, geometria pistei
  ground.py           rezervarea nodurilor: nod cu nod sau porțiune întreagă, all-or-nothing
  aircraft.py         Aircraft + FSM (plecare, sosire, tractare), profil de performanță
  tower.py            standuri, holding, aprobări de plecare/tractare, pista (sosiri au prioritate)
  simulation.py       step(dt) determinist, comenzi, distanțare, snapshot
  main.py             FastAPI: /ws, /api/*, frontend static
frontend/             Canvas + panou turn (fără build, fără dependențe)
tests/                acceptanța etapelor 2–3, inclusiv trafic aleator fără deadlock
```

## FSM

```
Plecare:   PARKED → START_PENDING → PUSHBACK → TAXIING → HOLDING_SHORT → LINE_UP → TAKEOFF_ROLL → AIRBORNE → EXITED
Sosire:    HOLDING → APPROACH → LANDING_ROLL → TAXI_IN → PARKED
                         └─→ GO_AROUND → HOLDING (primul la rând, își păstrează standul)
Tractare:  PARKED → START_PENDING → TOWING → PARKED (alt stand)
```

## Reguli

- Toate standurile (porți și parcare) sunt nose-in: avionul intră cu fața și iese cu coada, prin pushback sau tractare. Nu se întoarce niciodată pe stand.
- Standul se alocă înainte de apropiere (întâi porți, apoi parcare). Fără stand liber: holding, max 3. Holding plin: sosirea e refuzată.
- Distanță minimă de 6 km între avioanele pe finală.
- Aterizare: aprobată la 5 km dacă pista e liberă și ieșirea `TW_E` poate fi rezervată; altfel go-around la 1,5 km.
- Decolare: doar dacă următoarea sosire e la peste 120 s de prag.
- Calea `TW_E → … → HP_A` are sens unic (vest). Standurile, banda parcării și tractările contra sensului se rezervă ca porțiune întreagă, iar doar dacă nimeni nu e fizic pe ea.

## Limitări

- O singură pistă și un singur sens (09). Fără vânt, fără combustibil în holding, fără separare de turbulență de siaj.
- O tractare contra sensului poate aștepta mult dacă traficul spre vest nu se oprește (fără prioritate pentru cererile în așteptare).
