"""Carpool rules, shared by the pages and the API. Functions that change something return (error or None, ...).

A trip belongs to one competition day. People's plans for that day's event say who is going; they are only read
here, never changed. Someone's row in comp_riders is a seat (car_id), their own ride (own_ride), or, if both are
empty, a seat they lost because the car was cancelled or got smaller.
"""
from datetime import date, timedelta

from flask import abort

from . import logic
from .host import main as m

DIRECTIONS = {"both": "There and back", "there": "There only", "back": "Back only"}
MAX_SEATS = 14


# ---------------------------------------------------------------- who can do what
def can_drive(person):
    """Adult mentors. Student mentors can't drive."""
    return m.has_role(person, "mentor") and not m.is_student_mentor(person)


def can_manage(me):
    """Captains add trips and can change any car or seat."""
    return m.has_role(me, "captain")


def can_edit_car(me, car):
    return can_manage(me) or (can_drive(me) and car["driver_id"] == me["id"])


def drivers():
    return [p for p in m.list_people() if can_drive(p)]


# ---------------------------------------------------------------- reading
def _load(row, comp, me, people):
    t = dict(row)
    day = next(d for d in comp["days"] if d["id"] == t["day_id"])
    event = m.db().execute("SELECT * FROM events WHERE id = ?", (day["event_id"],)).fetchone()
    # Blank means "the same as the day", so moving the day moves its trips too.
    t["date"], t["departs"] = t["date"] or day["date"], t["departs"] or day["departs"]
    t.update(direction_label=DIRECTIONS[t["direction"]], label=logic.day_label(t["date"]), day_type=day["type"],
             day_date=day["date"], past=t["date"] < m.today().isoformat(), missing=event is None,
             leadership=event is not None and event["audience"] == "leadership")
    plans = {r["member_id"]: r["response"] for r in m.db().execute(
        "SELECT member_id, response FROM rsvps WHERE event_id = ?", (day["event_id"],))}

    def person(pid):
        p = people[pid]
        return {"id": pid, "name": p["name"], "subteam": p["subteam"], "not_coming": plans.get(pid) == "not_coming"}

    riders = m.db().execute("SELECT * FROM comp_riders WHERE trip_id = ? ORDER BY joined_at, rowid", (t["id"],)).fetchall()
    t["cars"] = []
    for c in m.db().execute("SELECT * FROM comp_cars WHERE trip_id = ? ORDER BY id", (t["id"],)):
        c = dict(c)
        driver = person(c["driver_id"])
        c["leaves_at"] = c["leaves_at"] or t["departs"]
        c["driver"] = driver["name"]
        c["riders"] = [person(r["member_id"]) for r in riders if r["car_id"] == c["id"]]
        c["open"] = max(0, c["seats"] - len(c["riders"]))
        c["problem"] = "isn't coming" if driver["not_coming"] else "" if can_drive(people[c["driver_id"]]) else "can't drive any more"
        c["can_edit"] = can_edit_car(me, c)
        t["cars"].append(c)
    t["cars"].sort(key=lambda c: (c["leaves_at"], c["id"]))
    t["own"] = [person(r["member_id"]) for r in riders if r["own_ride"]]
    t["lost"] = [p for p in (person(r["member_id"]) for r in riders if not r["own_ride"] and not r["car_id"])
                 if not p["not_coming"]]
    settled = {c["driver_id"] for c in t["cars"]} | {r["member_id"] for r in riders if r["own_ride"] or r["car_id"]}
    expected = [r for r in people.values() if event and m.can_see(r, event)]
    # Adult mentors get themselves there, so they only count as needing a ride if they lost a seat.
    waiting = {r["id"] for r in expected if not can_drive(r)} | {p["id"] for p in t["lost"]}
    t["needs"] = [person(p) for p in people if p in waiting and p not in settled and plans.get(p) != "not_coming"]
    t["open"] = sum(c["open"] for c in t["cars"] if not c["problem"])

    mine = me["id"]
    t["my_car"] = next((c for c in t["cars"] if c["driver_id"] == mine or any(r["id"] == mine for r in c["riders"])), None)
    t["me"] = ("driving" if t["my_car"] and t["my_car"]["driver_id"] == mine else "seat" if t["my_car"]
               else "own" if any(p["id"] == mine for p in t["own"]) else "lost" if any(p["id"] == mine for p in t["lost"])
               else "needs" if any(p["id"] == mine for p in t["needs"]) else None)
    t["me_not_coming"] = plans.get(mine) == "not_coming"
    # Pickup details and names: people on the trip, adult mentors and captains.
    t["inside"] = bool(t["my_car"]) or can_drive(me) or can_manage(me)
    t["visible"] = t["inside"] or t["me"] in ("own", "lost") or bool(event and m.can_see(me, event))
    return t


def list_trips(me, comp):
    """The competition's trips `me` may see, soonest first."""
    people = {p["id"]: p for p in m.list_people()}
    rows = m.db().execute("SELECT * FROM comp_trips WHERE competition_id = ?", (comp["id"],)).fetchall()
    trips = [t for t in (_load(r, comp, me, people) for r in rows) if t["visible"]]
    return sorted(trips, key=lambda t: (t["date"], t["direction"] == "back", t["departs"], t["id"]))


def get_trip(me, trip_id):
    """(trip, competition); 404 if it isn't there or isn't for `me`."""
    row = m.db().execute("SELECT competition_id FROM comp_trips WHERE id = ?", (trip_id,)).fetchone()
    if row is None:
        abort(404)
    comp = logic.get_competition(me, row[0])
    return next((t for t in list_trips(me, comp) if t["id"] == trip_id), None) or abort(404), comp


def get_car(me, car_id):
    """(car, trip, competition)"""
    row = m.db().execute("SELECT trip_id FROM comp_cars WHERE id = ?", (car_id,)).fetchone()
    if row is None:
        abort(404)
    trip, comp = get_trip(me, row[0])
    return next(c for c in trip["cars"] if c["id"] == car_id), trip, comp


def _names(people):
    names = [p["name"] for p in people]
    return ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")


def attention(me, trips):
    """What `me` should sort out: [(trip, text)]."""
    out = []
    for t in trips:
        if t["past"]:
            continue
        car, on = t["my_car"], f"on {t['label']}"
        if t["me"] == "lost":
            out.append((t, f"You lost your seat {on}. Pick another car."))
        if t["me"] == "seat" and car["problem"]:
            out.append((t, f"Your driver {on}, {car['driver']}, {car['problem']}. Pick another car."))
        if t["me"] == "seat" and t["me_not_coming"]:
            out.append((t, f"You said you're not coming {on}, but you still have a seat. Leave it so someone else can have it."))
        if t["me"] == "driving" and t["me_not_coming"]:
            out.append((t, f"You said you're not coming {on}, but you're still down to drive."))
        for c in t["cars"]:
            if not (can_manage(me) or c["driver_id"] == me["id"]):
                continue
            gone = [r for r in c["riders"] if r["not_coming"] and r["id"] != me["id"]]
            if gone:
                out.append((t, f"{_names(gone)} {'has' if len(gone) == 1 else 'have'} a seat with {c['driver']} {on} "
                               f"but {'is' if len(gone) == 1 else 'are'} not coming."))
            if c["problem"] and c["driver_id"] != me["id"] and c is not car:
                out.append((t, f"{c['driver']} {c['problem']} {on}. {len(c['riders'])} "
                               f"rider{' needs' if len(c['riders']) == 1 else 's need'} another car."))
        if can_manage(me):
            if t["missing"]:
                out.append((t, f"The day for the trip {on} was deleted from the dashboard. Edit the trip to pick another day, or delete it."))
            others = [p for p in t["lost"] if p["id"] != me["id"]]
            if others:
                out.append((t, f"{_names(others)} lost their seat {on}."))
            if t["needs"]:
                n = len(t["needs"])
                out.append((t, f"{n} {'person needs' if n == 1 else 'people need'} a ride {on}."))
    return out


# ---------------------------------------------------------------- trips
def save_trip(me, comp, data, trip=None):
    """Create a trip, or update `trip`. data: day_id, direction, date, departs, meet_at."""
    if not can_manage(me):
        return "Only captains can edit trips.", None
    day = next((d for d in comp["days"] if d["id"] == m.to_int(data.get("day_id"))), None)
    if day is None or day["missing"]:
        return "Pick one of the competition's days.", None
    direction = data.get("direction") or "both"
    if direction not in DIRECTIONS:
        return f"direction must be one of: {', '.join(DIRECTIONS)}", None
    try:
        on = date.fromisoformat(str(data.get("date") or day["date"]).strip()).isoformat()
        departs = logic._clock(data.get("departs"))
    except ValueError:
        return "The trip needs a date, and its time must be HH:MM.", None
    if abs(date.fromisoformat(on) - date.fromisoformat(day["date"])) > timedelta(days=3):
        return f"The trip has to be within 3 days of {logic.day_label(day['date'])}.", None
    if on < m.today().isoformat():
        return "That date is in the past.", None
    fields = {"day_id": day["id"], "direction": direction, "date": "" if on == day["date"] else on,
              "departs": "" if departs == day["departs"] else departs, "meet_at": logic._text(data, "meet_at", 300)}
    with m.db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT 1 FROM comp_trips WHERE day_id = ? AND direction = ? AND date = ? AND departs = ? AND id != ?",
                        (day["id"], direction, fields["date"], fields["departs"], trip["id"] if trip else 0)).fetchone():
            return "That trip is already here.", None  # e.g. Save was tapped twice
        if trip:
            conn.execute(f"UPDATE comp_trips SET {', '.join(k + ' = ?' for k in fields)} WHERE id = ?",
                         (*fields.values(), trip["id"]))
            return None, trip["id"]
        fields.update(competition_id=comp["id"], created_by=me["id"], created_at=m.now())
        return None, conn.execute(f"INSERT INTO comp_trips ({', '.join(fields)}) VALUES ({', '.join('?' * len(fields))})",
                                  tuple(fields.values())).lastrowid


def delete_trip(me, trip):
    if not can_manage(me):
        return "Only captains can delete trips."
    with m.db() as conn:
        conn.execute("DELETE FROM comp_trips WHERE id = ?", (trip["id"],))


# ---------------------------------------------------------------- cars
def save_car(me, trip, data, car=None):
    """Offer a car, or update `car`. data: driver_id (captains, new cars only), seats, leaves_at, pickup, gear, notes.
    Returns (error, car id, how many riders lost their seat)."""
    if trip["past"]:
        return "That trip is over.", None, 0
    if car:
        if not can_edit_car(me, car):
            return "Only the driver and captains can change this car.", None, 0
        driver_id = car["driver_id"]
    else:
        driver_id = (m.to_int(data.get("driver_id")) if can_manage(me) else None) or me["id"]
        if driver_id not in {p["id"] for p in drivers()}:
            return ("Pick an adult mentor to drive." if can_manage(me) else "Only adult mentors can drive."), None, 0
    seats = m.to_int(data.get("seats"))
    if seats is None or not 1 <= seats <= MAX_SEATS:
        return f"Seats for riders has to be 1 to {MAX_SEATS}, not counting the driver.", None, 0
    try:
        leaves = logic._clock(data.get("leaves_at"))
    except ValueError:
        return "The leaving time must be HH:MM.", None, 0
    fields = {"seats": seats, "leaves_at": "" if leaves == trip["departs"] else leaves,
              "pickup": logic._text(data, "pickup", 300), "gear": logic._text(data, "gear", 200),
              "notes": logic._text(data, "notes", 1000)}
    with m.db() as conn:
        conn.execute("BEGIN IMMEDIATE")  # nobody can take a seat while this is checked and saved
        if car:
            conn.execute(f"UPDATE comp_cars SET {', '.join(k + ' = ?' for k in fields)} WHERE id = ?",
                         (*fields.values(), car["id"]))
            # Fewer seats than riders: the last ones in lose theirs.
            lost = conn.execute("""UPDATE comp_riders SET car_id = NULL WHERE rowid IN (SELECT rowid FROM comp_riders
                                   WHERE car_id = ? ORDER BY joined_at, rowid LIMIT -1 OFFSET ?)""", (car["id"], seats)).rowcount
            return None, car["id"], lost
        if conn.execute("SELECT 1 FROM comp_cars WHERE trip_id = ? AND driver_id = ?", (trip["id"], driver_id)).fetchone():
            return "They already have a car on this trip.", None, 0
        if conn.execute("SELECT 1 FROM comp_riders WHERE trip_id = ? AND member_id = ? AND car_id IS NOT NULL",
                        (trip["id"], driver_id)).fetchone():
            return "They have a seat in another car on this trip. Leave that seat first.", None, 0
        conn.execute("DELETE FROM comp_riders WHERE trip_id = ? AND member_id = ?", (trip["id"], driver_id))
        fields.update(trip_id=trip["id"], driver_id=driver_id, created_at=m.now())
        return None, conn.execute(f"INSERT INTO comp_cars ({', '.join(fields)}) VALUES ({', '.join('?' * len(fields))})",
                                  tuple(fields.values())).lastrowid, 0


def delete_car(me, car, trip):
    """Its riders stay on the trip without a seat, so they and the captains are told."""
    if not can_edit_car(me, car):
        return "Only the driver and captains can cancel this car."
    if trip["past"]:
        return "That trip is over."
    with m.db() as conn:
        conn.execute("DELETE FROM comp_cars WHERE id = ?", (car["id"],))


# ---------------------------------------------------------------- seats
def set_ride(me, trip, member_id, car_id=None, own=False):
    """Put someone in a car, or note that they have their own ride, or (neither) clear it. Returns an error or None.
    People do this for themselves; captains can do it for anyone."""
    you = member_id == me["id"]
    if not you and not can_manage(me):
        return "Only captains can move other people."
    if trip["past"]:
        return "That trip is over."
    person = m.db().execute("SELECT * FROM members WHERE id = ?", (member_id,)).fetchone()
    if person is None:
        return "Pick someone on the roster."
    who = "You" if you else person["name"]
    day = m.db().execute("SELECT e.* FROM comp_days d JOIN events e ON e.id = d.event_id WHERE d.id = ?", (trip["day_id"],)).fetchone()
    if car_id or own:
        if not can_drive(person) and not (day and m.can_see(person, day)):
            return f"{who} {'are' if you else 'is'} not part of that day."
        plan = m.get_rsvp(day["id"], member_id) if day else None
        if plan and plan["response"] == "not_coming":
            return "You said you're not coming that day. Change your plan first." if you else f"{who} is not coming that day."
    with m.db() as conn:
        conn.execute("BEGIN IMMEDIATE")  # one at a time, so two taps can't share the last seat
        if conn.execute("SELECT 1 FROM comp_cars WHERE trip_id = ? AND driver_id = ?", (trip["id"], member_id)).fetchone():
            return f"{who} {'are' if you else 'is'} driving on this trip."
        if car_id:
            car = conn.execute("SELECT * FROM comp_cars WHERE id = ? AND trip_id = ?", (car_id, trip["id"])).fetchone()
            if car is None:
                return "That car was cancelled. Pick another one."
            if any(c["id"] == car["id"] and c["problem"] for c in trip["cars"]):
                return "That car has no driver right now. Pick another one."
            now_in = conn.execute("SELECT member_id FROM comp_riders WHERE car_id = ?", (car_id,)).fetchall()
            if member_id in {r[0] for r in now_in}:
                return None  # tapped twice
            if len(now_in) >= car["seats"]:
                return "That car just filled up. Pick another one."
        conn.execute("DELETE FROM comp_riders WHERE trip_id = ? AND member_id = ?", (trip["id"], member_id))
        if car_id or own:
            conn.execute("INSERT INTO comp_riders (trip_id, member_id, car_id, own_ride, joined_at) VALUES (?, ?, ?, ?, ?)",
                         (trip["id"], member_id, car_id or None, 0 if car_id else 1, m.now()))
    return None
