"""/api/comp: the same data and rules as the pages, with the app's bearer tokens and error format."""
from flask import Blueprint, jsonify, request

from . import carpool, logic, packing, rooms
from .host import main as m

bp = Blueprint("comp_api", __name__, url_prefix="/api/comp")
FIELDS = ("name", "venue", "address", "tba_event_key", "travel", "leave_at", "return_at", "notes")
EDITORS_ONLY = "Only captains, leadership and subteam leads can edit competitions."


def shift_json(s):
    return {"id": s["id"], "member_id": s["member_id"], "name": s["name"], "starts_at": s["starts_at"],
            "ends_at": s["ends_at"], "status": s["status"]}


def comp_json(c, full=True):
    out = {"id": c["id"], **{k: c[k] for k in FIELDS}, "status": c["status"], "first_day": c["first"],
           "last_day": c["last"], "updated_at": c["updated_at"],
           "days": [{"date": d["date"], "type": d["type"], "audience": d["audience"], "departs": d["departs"] or None, "event_missing": d["missing"],
                     "event": m.event_json(d["event"]) if d["event"] else None} for d in c["days"]]}
    if full:
        out["pit_shifts"] = [shift_json(s) for s in logic.pit_shifts(c)]
        out["pit_people"] = [{"id": p["id"], "name": p["name"]} for p in logic.pit_people()]
    return out


def body():
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


@bp.get("/competitions")
@m.api_auth
def competitions():
    return jsonify({"competitions": [comp_json(c, False) for c in logic.list_competitions(m.current_member())]})


@bp.get("/current")
@m.api_auth
def current():
    c = logic.current_competition(logic.list_competitions(m.current_member()))
    return jsonify({"competition": comp_json(c) if c else None})


@bp.get("/competitions/<int:comp_id>")
@m.api_auth
def competition(comp_id):
    return jsonify(comp_json(logic.get_competition(m.current_member(), comp_id)))


@bp.post("/competitions")
@m.api_auth
def competition_create():
    me = m.current_member()
    if not logic.can_edit(me):
        return m.api_error(403, EDITORS_ONLY)
    error, comp_id = logic.save_competition(me, body())
    return m.api_error(400, error) if error else competition_json(me, comp_id)


@bp.patch("/competitions/<int:comp_id>")
@m.api_auth
def competition_update(comp_id):
    me = m.current_member()
    if not logic.can_edit(me):
        return m.api_error(403, EDITORS_ONLY)
    c = logic.get_competition(me, comp_id)
    now = {**{k: c[k] for k in FIELDS},
           "days": [{k: d[k] for k in ("event_id", "type", "audience", "date", "starts", "ends", "departs")} for d in c["days"] if not d["missing"]]}
    error, _ = logic.save_competition(me, {**now, **body()}, c)
    return m.api_error(400, error) if error else competition_json(me, comp_id)


def competition_json(me, comp_id):
    return jsonify(comp_json(logic.get_competition(me, comp_id)))


@bp.delete("/competitions/<int:comp_id>")
@m.api_auth
def competition_delete(comp_id):
    me = m.current_member()
    if not logic.can_delete(me):
        return m.api_error(403, "Only captains can delete competitions.")
    logic.delete_competition(logic.get_competition(me, comp_id))
    return jsonify({"deleted": comp_id})


@bp.post("/competitions/<int:comp_id>/pit-shifts")
@m.api_auth
def pit_shift_create(comp_id):
    me, b = m.current_member(), body()
    if not logic.can_edit(me):
        return m.api_error(403, EDITORS_ONLY)
    c = logic.get_competition(me, comp_id)
    error, shift_id = logic.add_pit_shift(me, c, m.to_int(b.get("member_id")), b.get("starts_at"), b.get("ends_at"))
    if error:
        return m.api_error(400, error)
    return jsonify(shift_json(next(s for s in logic.pit_shifts(c) if s["id"] == shift_id)))


@bp.delete("/pit-shifts/<int:shift_id>")
@m.api_auth
def pit_shift_delete(shift_id):
    if not logic.can_edit(m.current_member()):
        return m.api_error(403, EDITORS_ONLY)
    logic.delete_pit_shift(logic.get_pit_shift(shift_id))
    return jsonify({"deleted": shift_id})


# ---------------------------------------------------------------- carpool
def trip_json(t):
    """Pickup details and names only for people on the trip, adult mentors and captains."""
    def people(rows):
        return [{"id": p["id"], "name": p["name"], "not_coming": p["not_coming"]} for p in rows]
    inside = t["inside"]
    manage = carpool.can_manage(m.current_member())
    return {"id": t["id"], "competition_id": t["competition_id"], "day_id": t["day_id"], "date": t["date"], "direction": t["direction"],
            "departs": t["departs"] or None, "finished": t["past"], "details_hidden": not inside,
            "meet_at": t["meet_at"] if inside else None, "my_ride": t["me"], "my_car_id": t["my_car"]["id"] if t["my_car"] else None,
            "cars": [{"id": c["id"], "driver_id": c["driver_id"], "driver": c["driver"], "seats": c["seats"], "open_seats": c["open"],
                      "leaves_at": c["leaves_at"] or None, "gear": c["gear"], "problem": c["problem"] or None,
                      "pickup": c["pickup"] if inside else None, "notes": c["notes"] if inside else None,
                      "riders": people(c["riders"]) if inside else None} for c in t["cars"]],
            "own_ride": people(t["own"]) if manage else None, "needs_ride": people(t["needs"]) if manage else None,
            "lost_seat": people(t["lost"]) if manage else None}


def trip_reply(trip_id):
    return jsonify(trip_json(carpool.get_trip(m.current_member(), trip_id)[0]))


@bp.get("/competitions/<int:comp_id>/trips")
@m.api_auth
def trips(comp_id):
    me = m.current_member()
    comp = logic.get_competition(me, comp_id)
    found = carpool.list_trips(me, comp)
    return jsonify({"trips": [trip_json(t) for t in found],
                    "days": [{"id": d["id"], "date": d["date"], "type": d["type"]} for d in comp["days"]],
                    "drivers": [{"id": p["id"], "name": p["name"]} for p in carpool.drivers()],
                    "needs_attention": [{"trip_id": t["id"], "text": text} for t, text in carpool.attention(me, found)]})


@bp.post("/competitions/<int:comp_id>/trips")
@m.api_auth
def trip_create(comp_id):
    me = m.current_member()
    if not carpool.can_manage(me):
        return m.api_error(403, "Only captains can add trips.")
    error, trip_id = carpool.save_trip(me, logic.get_competition(me, comp_id), body())
    return m.api_error(400, error) if error else trip_reply(trip_id)


@bp.patch("/trips/<int:trip_id>")
@m.api_auth
def trip_update(trip_id):
    me = m.current_member()
    if not carpool.can_manage(me):
        return m.api_error(403, "Only captains can edit trips.")
    trip, comp = carpool.get_trip(me, trip_id)
    data = {k: trip[k] for k in ("day_id", "direction", "date", "departs", "meet_at")}
    if "day_id" in body():  # moved to another day: its date and time too, unless they're sent
        data.update(date="", departs="")
    error, _ = carpool.save_trip(me, comp, {**data, **body()}, trip)
    return m.api_error(400, error) if error else trip_reply(trip_id)


@bp.delete("/trips/<int:trip_id>")
@m.api_auth
def trip_delete(trip_id):
    me = m.current_member()
    if not carpool.can_manage(me):
        return m.api_error(403, "Only captains can delete trips.")
    carpool.delete_trip(me, carpool.get_trip(me, trip_id)[0])
    return jsonify({"deleted": trip_id})


@bp.post("/trips/<int:trip_id>/cars")
@m.api_auth
def car_create(trip_id):
    me = m.current_member()
    if not (carpool.can_manage(me) or carpool.can_drive(me)):
        return m.api_error(403, "Only adult mentors can drive.")
    error, _, _ = carpool.save_car(me, carpool.get_trip(me, trip_id)[0], body())
    return m.api_error(400, error) if error else trip_reply(trip_id)


@bp.patch("/cars/<int:car_id>")
@m.api_auth
def car_update(car_id):
    me = m.current_member()
    car, trip, _ = carpool.get_car(me, car_id)
    if not car["can_edit"]:
        return m.api_error(403, "Only the driver and captains can change this car.")
    data = {k: car[k] for k in ("seats", "leaves_at", "pickup", "gear", "notes")}
    error, _, _ = carpool.save_car(me, trip, {**data, **body()}, car)
    return m.api_error(400, error) if error else trip_reply(trip["id"])


@bp.delete("/cars/<int:car_id>")
@m.api_auth
def car_delete(car_id):
    me = m.current_member()
    car, trip, _ = carpool.get_car(me, car_id)
    if not car["can_edit"]:
        return m.api_error(403, "Only the driver and captains can cancel this car.")
    error = carpool.delete_car(me, car, trip)
    return m.api_error(400, error) if error else trip_reply(trip["id"])


@bp.put("/trips/<int:trip_id>/my-ride")
@m.api_auth
def my_ride(trip_id):
    return put_ride(trip_id, m.current_member()["id"])


@bp.put("/trips/<int:trip_id>/riders/<int:member_id>")
@m.api_auth
def rider(trip_id, member_id):
    if not carpool.can_manage(m.current_member()):
        return m.api_error(403, "Only captains can move other people.")
    return put_ride(trip_id, member_id)


def put_ride(trip_id, member_id):
    me, b = m.current_member(), body()
    trip, _ = carpool.get_trip(me, trip_id)
    car_id = m.to_int(b.get("car_id"))
    if b.get("car_id") is not None and not car_id:
        return m.api_error(400, "car_id must be a number.")
    error = carpool.set_ride(me, trip, member_id, car_id, b.get("own_ride") is True)
    return m.api_error(400, error) if error else trip_reply(trip_id)


# ---------------------------------------------------------------- rooms (captains only)
def rooms_json(comp_id):
    o = rooms.overview(logic.get_competition(m.current_member(), comp_id))

    def people(rows):
        return [{k: p[k] for k in ("id", "name", "adult", "not_coming")} for p in rows]
    return jsonify({"rooms": [{"id": r["id"], "name": r["name"], "capacity": r["capacity"], "open": r["open"], "notes": r["notes"],
                               "people": people(r["people"])} for r in o["rooms"]],
                    "no_room_yet": people(o["waiting"]), "staying_elsewhere": people(o["elsewhere"])})


@bp.get("/competitions/<int:comp_id>/rooms")
@m.api_auth
def room_list(comp_id):
    if not rooms.can_manage(m.current_member()):
        return m.api_error(403, rooms.ONLY_CAPTAINS)
    return rooms_json(comp_id)


@bp.post("/competitions/<int:comp_id>/rooms")
@m.api_auth
def room_create(comp_id):
    me = m.current_member()
    if not rooms.can_manage(me):
        return m.api_error(403, rooms.ONLY_CAPTAINS)
    error, _ = rooms.save_room(me, logic.get_competition(me, comp_id), body())
    return m.api_error(400, error) if error else rooms_json(comp_id)


@bp.patch("/rooms/<int:room_id>")
@m.api_auth
def room_update(room_id):
    me = m.current_member()
    if not rooms.can_manage(me):
        return m.api_error(403, rooms.ONLY_CAPTAINS)
    room, comp = rooms.get_room(me, room_id)
    error, _ = rooms.save_room(me, comp, {**{k: room[k] for k in ("name", "capacity", "notes")}, **body()}, room)
    return m.api_error(400, error) if error else rooms_json(comp["id"])


@bp.delete("/rooms/<int:room_id>")
@m.api_auth
def room_delete(room_id):
    me = m.current_member()
    if not rooms.can_manage(me):
        return m.api_error(403, rooms.ONLY_CAPTAINS)
    room, comp = rooms.get_room(me, room_id)
    rooms.delete_room(me, room)
    return rooms_json(comp["id"])


@bp.put("/competitions/<int:comp_id>/room-people/<int:member_id>")
@m.api_auth
def room_place(comp_id, member_id):
    me, b = m.current_member(), body()
    if not rooms.can_manage(me):
        return m.api_error(403, rooms.ONLY_CAPTAINS)
    room_id = m.to_int(b.get("room_id"))
    if b.get("room_id") is not None and not room_id:
        return m.api_error(400, "room_id must be a number.")
    error = rooms.place(me, logic.get_competition(me, comp_id), [member_id], room_id, b.get("staying_elsewhere") is True)
    return m.api_error(400, error) if error else rooms_json(comp_id)


# ---------------------------------------------------------------- packing
PACK_FIELDS = ("name", "quantity", "bin", "notes")


def packing_json(comp_id):
    p = packing.overview(m.current_member(), logic.get_competition(m.current_member(), comp_id))

    def count(g):
        return {k: g[k] for k in ("name", "total", "packed", "unowned", "back")}
    return jsonify({"total": p["total"], "packed": p["packed"], "back": p["back"], "unowned": p["unowned"],
                    "bins": [count(g) for g in p["bins"]], "people": [count(g) for g in p["owners"]],
                    "items": [{"id": i["id"], **{k: i[k] for k in PACK_FIELDS}, "owner_id": i["owner_id"], "owner": i["owner"],
                               "packed": i["packed"], "packed_by": i["packed_name"], "home": i["home"] or None} for i in p["items"]]})


def standard_json():
    return jsonify({"items": [{k: i[k] for k in ("id", *PACK_FIELDS)} for i in packing.standard_list()]})


def pack_item(item_id):
    item = packing.get_item(item_id)
    return item, logic.get_competition(m.current_member(), item["competition_id"])


@bp.get("/competitions/<int:comp_id>/packing")
@m.api_auth
def pack(comp_id):
    return packing_json(comp_id)


@bp.post("/competitions/<int:comp_id>/packing")
@m.api_auth
def pack_add(comp_id):
    me, b = m.current_member(), body()
    if not packing.can_edit(me):
        return m.api_error(403, EDITORS_ONLY)
    comp = logic.get_competition(me, comp_id)
    error, _, _ = packing.copy_standard(me, comp) if b.get("from_standard_list") is True else packing.add(me, comp, _things(b))
    return m.api_error(400, error) if error else packing_json(comp_id)


def _things(b):
    items = b.get("items")
    return items if isinstance(items, list) and all(isinstance(i, dict) for i in items) else []


@bp.patch("/packing/<int:item_id>")
@m.api_auth
def pack_update(item_id):
    me = m.current_member()
    if not packing.can_edit(me):
        return m.api_error(403, EDITORS_ONLY)
    item, comp = pack_item(item_id)
    error = packing.update(me, item, {**{k: item[k] for k in (*PACK_FIELDS, "owner_id")}, **body()}, comp)
    return m.api_error(400, error) if error else packing_json(comp["id"])


@bp.delete("/packing/<int:item_id>")
@m.api_auth
def pack_delete(item_id):
    me = m.current_member()
    if not packing.can_edit(me):
        return m.api_error(403, EDITORS_ONLY)
    item, comp = pack_item(item_id)
    packing.delete(me, item, comp)
    return jsonify({"deleted": item_id})


@bp.put("/packing/<int:item_id>/check")
@m.api_auth
def pack_check(item_id):
    me, b = m.current_member(), body()
    item, comp = pack_item(item_id)
    error = None
    if "home" in b:
        error = packing.set_home(me, comp, item, b["home"] or "")
    elif isinstance(b.get("packed"), bool):
        packing.set_packed(me, item, b["packed"])
    else:
        error = "Send packed (true or false) or home."
    return m.api_error(400, error) if error else packing_json(comp["id"])


@bp.get("/packing-list")
@m.api_auth
def pack_list():
    if not packing.can_edit(m.current_member()):
        return m.api_error(403, EDITORS_ONLY)
    return standard_json()


@bp.post("/packing-list")
@m.api_auth
def pack_list_add():
    me = m.current_member()
    if not packing.can_edit(me):
        return m.api_error(403, EDITORS_ONLY)
    error, _, _ = packing.add(me, None, _things(body()))
    return m.api_error(400, error) if error else standard_json()


@bp.patch("/packing-list/<int:item_id>")
@m.api_auth
def pack_list_update(item_id):
    me = m.current_member()
    if not packing.can_edit(me):
        return m.api_error(403, EDITORS_ONLY)
    item = packing.get_item(item_id, "comp_pack_template")
    error = packing.update(me, item, {**{k: item[k] for k in PACK_FIELDS}, **body()})
    return m.api_error(400, error) if error else standard_json()


@bp.delete("/packing-list/<int:item_id>")
@m.api_auth
def pack_list_delete(item_id):
    me = m.current_member()
    if not packing.can_edit(me):
        return m.api_error(403, EDITORS_ONLY)
    packing.delete(me, packing.get_item(item_id, "comp_pack_template"))
    return standard_json()


# ---------------------------------------------------------------- description
def _id(name):
    return {"name": name, "in": "path", "required": True, "schema": {"type": "integer"}}


def _body(required=()):
    when = {"type": ["string", "null"], "description": "YYYY-MM-DDTHH:MM, team time"}
    return {"type": "object", "required": list(required), "properties": {
        "name": {"type": "string", "description": "Also the title of its events"},
        "venue": {"type": "string"}, "address": {"type": "string"},
        "tba_event_key": {"type": ["string", "null"], "description": "The Blue Alliance event key, e.g. 2027casj"},
        "travel": {"type": "string", "enum": list(logic.TRAVEL)}, 
        "leave_at": {**when, "description": "Overnight only: leaving home"},
        "return_at": {**when, "description": "Overnight only: heading home"}, "notes": {"type": "string"},
        "days": {"type": "array", "description": "One per day. Each becomes an event on the dashboard. When updating, send every day: "
                                                  "ones left out are removed with their event and its plans", "items": {
            "type": "object", "required": ["date", "starts"], "properties": {
                "event_id": {"type": "integer", "description": "For a day that already exists. Leave out for a new day"},
                "type": {"type": "string", "enum": list(logic.DAY_TYPES), "default": "match", "description": "At most one load_in"},
                "audience": {"type": "string", "enum": list(m.AUDIENCES), "description":
                             "Who the day is for. Left out: leadership for load_in, all for match"},
                "date": {"type": "string", "format": "date"},
                "starts": {"type": "string", "description": "HH:MM"},
                "ends": {"type": "string", "description": "HH:MM, optional"},
                "departs": {"type": "string", "description": "HH:MM: leaving home, or the hotel if overnight"}}}}}}


RIDE = {"type": "object", "properties": {"car_id": {"type": ["integer", "null"]}, "own_ride": {"type": "boolean"}}}


def _trip(required=()):
    return {"type": "object", "required": list(required), "properties": {
        "day_id": {"type": "integer", "description": "One of the days in listTrips. Who is going comes from its event"},
        "direction": {"type": "string", "enum": list(carpool.DIRECTIONS), "default": "both"},
        "date": {"type": "string", "format": "date", "description": "Left out: the day's date"},
        "departs": {"type": "string", "description": "HH:MM. Blank: the day's leaving time"}, "meet_at": {"type": "string"}}}


def _thing(owner, required=()):
    fields = {"name": {"type": "string"}, "quantity": {"type": "integer", "minimum": 1, "default": 1}, "bin": {"type": "string"},
              "notes": {"type": "string"}}
    if owner:
        fields["owner_id"] = {"type": ["integer", "null"], "description": "Who packs it"}
    return {"type": "object", "required": list(required), "properties": fields}


def _things_schema(owner):
    return {"type": "array", "maxItems": packing.MAX_LINES, "items": _thing(owner, ["name"])}


def _room(required=()):
    return {"type": "object", "required": list(required), "properties": {
        "name": {"type": "string"}, "capacity": {"type": "integer", "minimum": 1, "maximum": rooms.MAX_PEOPLE}, "notes": {"type": "string"}}}


def _car(required=()):
    return {"type": "object", "required": list(required), "properties": {
        "driver_id": {"type": "integer", "description": "Captains adding a car: an adult mentor"},
        "seats": {"type": "integer", "minimum": 1, "maximum": carpool.MAX_SEATS, "description": "For riders, not counting the driver"},
        "leaves_at": {"type": "string", "description": "HH:MM. Blank: the trip's time"}, "pickup": {"type": "string"},
        "gear": {"type": "string", "description": "Room for gear"}, "notes": {"type": "string"}}}


@bp.get("/openapi.json")
def openapi():
    op = m._op
    return jsonify({
        "openapi": "3.1.0",
        "info": {"title": "Antares 6962 Comp API", "version": "1.0",
                 "description": "Competitions, pit shifts, carpool, rooms and packing. Same bearer tokens as /api/openapi.json."},
        "servers": [{"url": request.host_url.rstrip("/")}],
        "paths": {
            "/api/comp/current": {"get": op(
                "The competition happening now, or else the next, or else the most recent (null if none)",
                "getCurrentCompetition")},
            "/api/comp/competitions": {
                "get": op("List every competition, soonest first", "listCompetitions"),
                "post": op("Create a competition and an event for each day (captains, leadership and subteam leads)",
                           "createCompetition", body=_body(["name", "days"]))},
            "/api/comp/competitions/{comp_id}": {
                "get": op("One competition with its days and pit shifts", "getCompetition", [_id("comp_id")]),
                "patch": op("Change a competition; fields left out stay the same", "updateCompetition",
                            [_id("comp_id")], body=_body()),
                "delete": op("Delete a competition and its events, with their plans and attendance (captains)", "deleteCompetition", [_id("comp_id")])},
            "/api/comp/competitions/{comp_id}/pit-shifts": {"post": op(
                "Give someone in leadership a pit contact shift, on one of the competition's days", "addPitShift",
                [_id("comp_id")], body={"type": "object", "required": ["member_id", "starts_at", "ends_at"],
                                        "properties": {"member_id": {"type": "integer"},
                                                       "starts_at": {"type": "string"}, "ends_at": {"type": "string"}}})},
            "/api/comp/pit-shifts/{shift_id}": {"delete": op("Remove a pit shift", "deletePitShift", [_id("shift_id")])},
            "/api/comp/competitions/{comp_id}/trips": {
                "get": op("Carpool trips with their cars, who can drive, and what needs attention. Pickup details are only for "
                          "people on the trip, adult mentors and captains", "listTrips", [_id("comp_id")]),
                "post": op("Add a carpool trip for one of the competition's days (captains)", "createTrip", [_id("comp_id")],
                           body=_trip(["day_id"]))},
            "/api/comp/trips/{trip_id}": {
                "patch": op("Change a trip; fields left out stay the same (captains)", "updateTrip", [_id("trip_id")], body=_trip()),
                "delete": op("Delete a trip with its cars and seats (captains)", "deleteTrip", [_id("trip_id")])},
            "/api/comp/trips/{trip_id}/cars": {"post": op(
                "Offer a car (adult mentors), or add one for a driver (captains)", "offerCar", [_id("trip_id")], body=_car(["seats"]))},
            "/api/comp/cars/{car_id}": {
                "patch": op("Change a car (its driver and captains). Fewer seats than riders: the last ones in lose theirs",
                            "updateCar", [_id("car_id")], body=_car()),
                "delete": op("Cancel a car; its riders are told they lost their seat", "cancelCar", [_id("car_id")])},
            "/api/comp/trips/{trip_id}/my-ride": {"put": op(
                "Take a seat (car_id), say you have your own ride (own_ride), or leave (neither)", "setMyRide",
                [_id("trip_id")], body=RIDE)},
            "/api/comp/trips/{trip_id}/riders/{member_id}": {"put": op(
                "The same for someone else (captains)", "assignRide", [_id("trip_id"), _id("member_id")], body=RIDE)},
            "/api/comp/competitions/{comp_id}/rooms": {
                "get": op("Hotel rooms and who has none yet (captains)", "listRooms", [_id("comp_id")]),
                "post": op("Add a room to an overnight competition (captains)", "createRoom", [_id("comp_id")], body=_room(["name", "capacity"]))},
            "/api/comp/rooms/{room_id}": {
                "patch": op("Change a room (captains)", "updateRoom", [_id("room_id")], body=_room()),
                "delete": op("Delete a room; its people have no room again (captains)", "deleteRoom", [_id("room_id")])},
            "/api/comp/competitions/{comp_id}/room-people/{member_id}": {"put": op(
                "Put someone in a room (room_id), say they're staying elsewhere, or take them out (neither) (captains)", "placeInRoom",
                [_id("comp_id"), _id("member_id")], body={"type": "object", "properties": {
                    "room_id": {"type": ["integer", "null"]}, "staying_elsewhere": {"type": "boolean"}}})},
            "/api/comp/competitions/{comp_id}/packing": {
                "get": op("The packing list, with progress by bin and person", "getPackingList", [_id("comp_id")]),
                "post": op("Add things to pack, or copy the standard list in; ones already there are skipped (leadership)", "addToPackingList",
                           [_id("comp_id")], body={"type": "object", "properties": {
                               "items": _things_schema(True), "from_standard_list": {"type": "boolean"}}})},
            "/api/comp/packing/{item_id}": {
                "patch": op("Change a thing to pack, or who packs it (leadership)", "updatePackingItem", [_id("item_id")], body=_thing(True)),
                "delete": op("Take something off a packing list (leadership)", "deletePackingItem", [_id("item_id")])},
            "/api/comp/packing/{item_id}/check": {"put": op(
                "Check something off (anyone): packed true or false, or home once the competition starts. used and lost are for leadership",
                "checkPackingItem", [_id("item_id")], body={"type": "object", "properties": {
                    "packed": {"type": "boolean"}, "home": {"type": ["string", "null"], "enum": [*packing.HOME, None]}}})},
            "/api/comp/packing-list": {
                "get": op("The standard packing list that competitions start from (leadership)", "getStandardPackingList"),
                "post": op("Add to the standard list (leadership)", "addToStandardPackingList",
                           body={"type": "object", "required": ["items"], "properties": {"items": _things_schema(False)}})},
            "/api/comp/packing-list/{item_id}": {
                "patch": op("Change something on the standard list (leadership)", "updateStandardItem", [_id("item_id")], body=_thing(False)),
                "delete": op("Take something off the standard list (leadership)", "deleteStandardItem", [_id("item_id")])},
        },
        "components": {"securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"}}, "responses": {"Error": {
            "description": "Error", "content": {"application/json": {"schema": {"type": "object", "properties": {
                "error": {"type": "object", "properties": {"status": {"type": "integer"},
                                                            "message": {"type": "string"}}}}}}}}}}})
