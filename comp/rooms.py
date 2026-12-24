"""Hotel rooms for overnight competitions, shared by the pages and the API. Captains only, to see as well as change."""
from flask import abort

from . import carpool, logic
from .host import main as m

MAX_PEOPLE = 12
ONLY_CAPTAINS = "Only captains can see and change rooms."


def can_manage(me):
    return m.has_role(me, "captain")


def overview(comp):
    """Everyone's room. Someone needs one if they're coming to at least one day of the competition."""
    events = [d["event"] for d in comp["days"] if d["event"]]
    away = {(r["event_id"], r["member_id"]) for e in events for r in m.db().execute(
        "SELECT event_id, member_id FROM rsvps WHERE event_id = ? AND response = 'not_coming'", (e["id"],))}
    placed = {r["member_id"]: r["room_id"] for r in m.db().execute(
        "SELECT member_id, room_id FROM comp_room_people WHERE competition_id = ?", (comp["id"],))}
    people = []
    for p in m.list_people():
        coming = any(m.can_see(p, e) and (e["id"], p["id"]) not in away for e in events)
        if coming or p["id"] in placed:
            people.append({"id": p["id"], "name": p["name"], "subteam": p["subteam"], "adult": carpool.can_drive(p),
                           "not_coming": not coming})
    rooms = [dict(r) for r in m.db().execute("SELECT * FROM comp_rooms WHERE competition_id = ? ORDER BY name COLLATE NOCASE",
                                             (comp["id"],))]
    for r in rooms:
        r["people"] = [p for p in people if placed.get(p["id"]) == r["id"]]
        r["open"] = r["capacity"] - len(r["people"])
        r["mixed"] = len({p["adult"] for p in r["people"]}) > 1
    return {"rooms": rooms, "waiting": [p for p in people if p["id"] not in placed],
            "elsewhere": [p for p in people if p["id"] in placed and placed[p["id"]] is None],
            "total": len(people), "beds_open": sum(r["open"] for r in rooms)}


def get_room(me, room_id):
    """(room, competition)"""
    row = m.db().execute("SELECT * FROM comp_rooms WHERE id = ?", (room_id,)).fetchone()
    if row is None:
        abort(404)
    return row, logic.get_competition(me, row["competition_id"])


def save_room(me, comp, data, room=None):
    """Add a room, or update `room`. data: name, capacity, notes. Returns (error or None, id)."""
    if not can_manage(me):
        return ONLY_CAPTAINS, None
    if comp["travel"] != "overnight":
        return "Rooms are only for overnight competitions.", None
    name, capacity = logic._text(data, "name", 60), m.to_int(data.get("capacity"))
    if not name:
        return "Give the room a name or number.", None
    if capacity is None or not 1 <= capacity <= MAX_PEOPLE:
        return f"A room fits 1 to {MAX_PEOPLE} people.", None
    fields = {"name": name, "capacity": capacity, "notes": logic._text(data, "notes", 500)}
    with m.db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT 1 FROM comp_rooms WHERE competition_id = ? AND name = ? COLLATE NOCASE AND id != ?",
                        (comp["id"], name, room["id"] if room else 0)).fetchone():
            return f"There's already a room called {name}.", None
        if room:
            if _count(conn, room["id"]) > capacity:
                return "More people than that are in the room. Move someone out first.", None
            conn.execute("UPDATE comp_rooms SET name = ?, capacity = ?, notes = ? WHERE id = ?", (*fields.values(), room["id"]))
            return None, room["id"]
        return None, conn.execute("INSERT INTO comp_rooms (name, capacity, notes, competition_id, created_by, created_at) "
                                  "VALUES (?, ?, ?, ?, ?, ?)", (*fields.values(), comp["id"], me["id"], m.now())).lastrowid


def _count(conn, room_id):
    return conn.execute("SELECT COUNT(*) FROM comp_room_people WHERE room_id = ?", (room_id,)).fetchone()[0]


def delete_room(me, room):
    """Everyone in it goes back to having no room yet."""
    if not can_manage(me):
        return ONLY_CAPTAINS
    with m.db() as conn:
        conn.execute("DELETE FROM comp_rooms WHERE id = ?", (room["id"],))


def place(me, comp, member_ids, room_id=None, elsewhere=False):
    """Put people in a room, or note that they're staying elsewhere, or (neither) take them out. All of them or none."""
    if not can_manage(me):
        return ONLY_CAPTAINS
    if comp["travel"] != "overnight":
        return "Rooms are only for overnight competitions."
    ids = set(member_ids)
    if not ids or not ids <= {p["id"] for p in m.list_people()}:
        return "Pick someone on the roster."
    with m.db() as conn:
        conn.execute("BEGIN IMMEDIATE")  # two captains can't overfill a room at the same moment
        if room_id:
            room = conn.execute("SELECT * FROM comp_rooms WHERE id = ? AND competition_id = ?", (room_id, comp["id"])).fetchone()
            if room is None:
                return "That room was deleted. Pick another one."
            inside = {r[0] for r in conn.execute("SELECT member_id FROM comp_room_people WHERE room_id = ?", (room_id,))}
            if len(inside | ids) > room["capacity"]:
                left = room["capacity"] - len(inside)
                return f"{room['name']} has room for {left} more." if left > 0 else f"{room['name']} is full."
        for i in ids:
            conn.execute("DELETE FROM comp_room_people WHERE competition_id = ? AND member_id = ?", (comp["id"], i))
            if room_id or elsewhere:
                conn.execute("INSERT INTO comp_room_people (competition_id, member_id, room_id) VALUES (?, ?, ?)",
                             (comp["id"], i, room_id or None))
    return None
