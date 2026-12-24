"""The /comp pages. Changes are always form POSTs, so app.py's read-only "view as a lead" covers them."""
from itertools import zip_longest

from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, url_for

from . import carpool, inventory, logic, matches, packing, rooms, tba
from .host import main as m

bp = Blueprint("comp", __name__, url_prefix="/comp", template_folder="templates", static_folder="static",
               static_url_path="/static")

DAY_FIELDS = ("event_id", "type", "audience", "date", "starts", "ends", "departs")
# What a new competition starts with: Friday load-in and practice, then a weekend of matches.
USUAL_DAYS = [{"type": t, "audience": logic.AUDIENCE[t]} for t in ("load_in", "match", "match")]


@bp.context_processor
def comp_globals():
    me = m.current_member()
    return {"trip_edit": carpool.can_manage(me), "trip_directions": carpool.DIRECTIONS, "comp_edit": logic.can_edit(me), "comp_delete": logic.can_delete(me), "travel_labels": logic.TRAVEL, "day_types": logic.DAY_TYPES, "day_audience": logic.AUDIENCE,
            "dates_label": logic.dates_label}


def needs_attention(me, comp, trips, pack=None):
    """[(link, text)]"""
    out = [(url_for("comp.trips", comp_id=comp["id"]) + f"#trip-{t['id']}", text) for t, text in carpool.attention(me, trips)]
    if pack:
        out += [(url_for("comp.pack", comp_id=comp["id"]), text) for text in packing.attention(me, comp, pack)]
    return out


def show(comp, comps):
    me = m.current_member()
    shifts = logic.pit_shifts(comp) if comp else []
    plans = {d["event"]["id"]: m.get_rsvp(d["event"]["id"], me["id"]) for d in comp["days"] if d["event"]} if comp else {}
    upcoming = [s for s in shifts if s["status"] == "upcoming"]
    trips = carpool.list_trips(me, comp) if comp else []
    pack = packing.overview(me, comp) if comp else None
    inv = inventory.overview(me)
    return render_template(
        "comp/home.html", active="comp", comp=comp, comps=comps, plans=plans, today=m.today().isoformat(), shifts=shifts,
        rooms=rooms.overview(comp) if comp and comp["travel"] == "overnight" and rooms.can_manage(me) else None,
        trips=trips, pack=pack, inv=inv, games=matches.overview(comp) if comp else None, tba=tba.status(comp) if comp else None, attention=(needs_attention(me, comp, trips, pack) if comp else []) + [
            (url_for("comp.stock", view=view), text) for view, text in inventory.attention(me, inv)],
        on_now=[s for s in shifts if s["status"] == "now"],
        up_next=[s for s in upcoming if s["starts_at"] == upcoming[0]["starts_at"]],
        my_shifts=[s for s in shifts if s["member_id"] == me["id"]],
        pit_people=logic.pit_people(), shift_dates=logic.shift_dates(comp) if comp else [])


@bp.get("")
@m.require_role()
def home():
    comps = logic.list_competitions(m.current_member())
    return show(logic.current_competition(comps), comps)


@bp.get("/<int:comp_id>")
@m.require_role()
def detail(comp_id):
    me = m.current_member()
    return show(logic.get_competition(me, comp_id), logic.list_competitions(me))


@bp.get("/event/<int:event_id>")
@m.require_role()
def from_event(event_id):
    """From a dashboard event to its competition."""
    comp_id = logic.edit_id(event_id)
    if comp_id is None:
        abort(404)
    return redirect(url_for("comp.detail", comp_id=comp_id))


def edit_form(comp):
    """Show the form, or save it. Keeps what was typed if something needs fixing."""
    values, status = comp, 200
    days = [d for d in comp["days"] if not d["missing"]] if comp else []
    if request.method == "POST":
        f = request.form
        columns = [f.getlist(k) for k in DAY_FIELDS]
        days = [dict(zip(DAY_FIELDS, row)) for row in zip_longest(*columns, fillvalue="")]
        values = {k: f.get(k, "") for k in ("name", "venue", "address", "tba_event_key", "travel",
                                            "leave_at", "return_at", "notes")}
        me = m.current_member()
        error, comp_id = logic.save_competition(me, {**values, "days": days}, comp)
        if not error:
            flash("Competition saved." if comp else "Competition created. Its days are on the dashboard now.")
            saved = logic.get_competition(me, comp_id)
            stray = [s for s in logic.pit_shifts(saved) if s["starts_at"][:10] not in logic.shift_dates(saved)]
            if stray:
                flash(f"{len(stray)} pit shift{'s are' if len(stray) != 1 else ' is'} on a day that's no longer part of "
                      "this competition. Remove or replace them below.")
            return redirect(url_for("comp.detail", comp_id=comp_id))
        flash(error)
        status = 400
    return render_template("comp/form.html", active="comp", comp=comp, values=values or {}, days=days or USUAL_DAYS), status


@bp.route("/new", methods=["GET", "POST"])
@m.require_role(*m.LEADERSHIP_ROLES)
def new():
    return edit_form(None)


@bp.route("/<int:comp_id>/edit", methods=["GET", "POST"])
@m.require_role(*m.LEADERSHIP_ROLES)
def edit(comp_id):
    return edit_form(logic.get_competition(m.current_member(), comp_id))


@bp.post("/<int:comp_id>/delete")
@m.require_role("captain")
def delete(comp_id):
    comp = logic.get_competition(m.current_member(), comp_id)
    logic.delete_competition(comp)
    flash(f"Deleted {comp['name']}. It's off the dashboard too.")
    return redirect(url_for("comp.home"))


@bp.post("/<int:comp_id>/pit")
@m.require_role(*m.LEADERSHIP_ROLES)
def pit_add(comp_id):
    me, f = m.current_member(), request.form
    day = f.get("day", "")
    error, _ = logic.add_pit_shift(me, logic.get_competition(me, comp_id), m.to_int(f.get("member_id")),
                                   f"{day}T{f.get('start', '')}", f"{day}T{f.get('end', '')}")
    flash(error or "Pit shift added.")
    return redirect(url_for("comp.detail", comp_id=comp_id) + "#pit")


@bp.post("/pit/<int:shift_id>/delete")
@m.require_role(*m.LEADERSHIP_ROLES)
def pit_delete(shift_id):
    shift = logic.get_pit_shift(shift_id)
    logic.delete_pit_shift(shift)
    flash("Pit shift removed.")
    return redirect(url_for("comp.detail", comp_id=shift["competition_id"]) + "#pit")


# ---------------------------------------------------------------- carpool
def carpool_page(comp_id, message=None, trip_id=None):
    if message:
        flash(message)
    return redirect(url_for("comp.trips", comp_id=comp_id) + (f"#trip-{trip_id}" if trip_id else ""))


@bp.get("/<int:comp_id>/carpool")
@m.require_role()
def trips(comp_id):
    me = m.current_member()
    comp = logic.get_competition(me, comp_id)
    found = carpool.list_trips(me, comp)
    return render_template("comp/carpool.html", active="comp", comp=comp, trips=found, attention=needs_attention(me, comp, found),
                           drivers=carpool.drivers(), me_drives=carpool.can_drive(me), max_seats=carpool.MAX_SEATS,
                           trip_days=[d for d in comp["days"] if not d["missing"] and d["date"] >= m.today().isoformat()])


@bp.post("/<int:comp_id>/trips")
@m.require_role("captain")
def trip_add(comp_id):
    me = m.current_member()
    error, trip_id = carpool.save_trip(me, logic.get_competition(me, comp_id), request.form)
    return carpool_page(comp_id, error or "Trip added.", trip_id)


@bp.post("/trips/<int:trip_id>")
@m.require_role("captain")
def trip_edit(trip_id):
    me = m.current_member()
    trip, comp = carpool.get_trip(me, trip_id)
    error, _ = carpool.save_trip(me, comp, request.form, trip)
    return carpool_page(comp["id"], error or "Trip saved.", trip_id)


@bp.post("/trips/<int:trip_id>/delete")
@m.require_role("captain")
def trip_delete(trip_id):
    me = m.current_member()
    trip, comp = carpool.get_trip(me, trip_id)
    return carpool_page(comp["id"], carpool.delete_trip(me, trip) or "Trip deleted.")


@bp.post("/trips/<int:trip_id>/cars")
@m.require_role()
def car_add(trip_id):
    me = m.current_member()
    trip, comp = carpool.get_trip(me, trip_id)
    error, _, _ = carpool.save_car(me, trip, request.form)
    return carpool_page(comp["id"], error or "Car added.", trip_id)


@bp.post("/cars/<int:car_id>")
@m.require_role()
def car_edit(car_id):
    me = m.current_member()
    car, trip, comp = carpool.get_car(me, car_id)
    error, _, lost = carpool.save_car(me, trip, request.form, car)
    note = f" {lost} rider{' has' if lost == 1 else 's have'} lost their seat." if lost else ""
    return carpool_page(comp["id"], error or "Car saved." + note, trip["id"])


@bp.post("/cars/<int:car_id>/delete")
@m.require_role()
def car_delete(car_id):
    me = m.current_member()
    car, trip, comp = carpool.get_car(me, car_id)
    return carpool_page(comp["id"], carpool.delete_car(me, car, trip) or "Car cancelled.", trip["id"])


@bp.post("/trips/<int:trip_id>/ride")
@m.require_role()
def ride(trip_id):
    """One tap: car_id takes a seat, own=1 is "I have my own ride", neither leaves."""
    me, f = m.current_member(), request.form
    trip, comp = carpool.get_trip(me, trip_id)
    car_id, own = m.to_int(f.get("car_id")), f.get("own") == "1"
    error = carpool.set_ride(me, trip, me["id"], car_id, own)
    done = "You have a seat." if car_id else "Got it, you have your own ride." if own else "Done. You don't have a ride for this trip now."
    if f.get("next") == "home":
        flash(error or done)
        return redirect(url_for("comp.detail", comp_id=comp["id"]))
    return carpool_page(comp["id"], error or done, trip_id)


@bp.post("/trips/<int:trip_id>/assign")
@m.require_role("captain")
def ride_assign(trip_id):
    me, f = m.current_member(), request.form
    trip, comp = carpool.get_trip(me, trip_id)
    to = f.get("to", "")
    error = carpool.set_ride(me, trip, m.to_int(f.get("member_id")), m.to_int(to), to == "own") \
        if to in ("own", "none") or m.to_int(to) else "Pick where to put them."
    return carpool_page(comp["id"], error or "Saved.", trip_id)


@bp.get("/trips/<int:trip_id>/print")
@m.require_role()
def trip_print(trip_id):
    """A list per car: every car for captains, their own for drivers."""
    me = m.current_member()
    trip, comp = carpool.get_trip(me, trip_id)
    cars = [c for c in trip["cars"] if c["can_edit"]]
    if not cars and not carpool.can_manage(me):
        abort(403)
    return render_template("comp/print.html", active="comp", comp=comp, trip=trip, cars=cars)


# ---------------------------------------------------------------- rooms (captains only)
def rooms_page(comp_id, message):
    flash(message)
    return redirect(url_for("comp.room_list", comp_id=comp_id))


@bp.get("/<int:comp_id>/rooms")
@m.require_role("captain")
def room_list(comp_id):
    comp = logic.get_competition(m.current_member(), comp_id)
    if comp["travel"] != "overnight":
        flash("Rooms are only for overnight competitions.")
        return redirect(url_for("comp.detail", comp_id=comp_id))
    return render_template("comp/rooms.html", active="comp", comp=comp, max_people=rooms.MAX_PEOPLE, **rooms.overview(comp))


@bp.post("/<int:comp_id>/rooms")
@m.require_role("captain")
def room_add(comp_id):
    me = m.current_member()
    error, _ = rooms.save_room(me, logic.get_competition(me, comp_id), request.form)
    return rooms_page(comp_id, error or "Room added.")


@bp.post("/rooms/<int:room_id>")
@m.require_role("captain")
def room_edit(room_id):
    me = m.current_member()
    room, comp = rooms.get_room(me, room_id)
    error, _ = rooms.save_room(me, comp, request.form, room)
    return rooms_page(comp["id"], error or "Room saved.")


@bp.post("/rooms/<int:room_id>/delete")
@m.require_role("captain")
def room_delete(room_id):
    me = m.current_member()
    room, comp = rooms.get_room(me, room_id)
    return rooms_page(comp["id"], rooms.delete_room(me, room) or f"Room {room['name']} deleted.")


@bp.post("/<int:comp_id>/rooms/place")
@m.require_role("captain")
def room_place(comp_id):
    me, f = m.current_member(), request.form
    to = f.get("to", "")
    if to not in ("elsewhere", "none") and not m.to_int(to):
        return rooms_page(comp_id, "Pick a room.")
    error = rooms.place(me, logic.get_competition(me, comp_id), [m.to_int(p) for p in f.getlist("people")],
                        m.to_int(to), to == "elsewhere")
    return rooms_page(comp_id, error or "Saved.")


# ---------------------------------------------------------------- packing
def added(error, new, skipped):
    if error:
        return error
    return f"Added {new}." + (f" {skipped} {'was' if skipped == 1 else 'were'} already on the list." if skipped else "")


@bp.get("/<int:comp_id>/packing")
@m.require_role()
def pack(comp_id):
    me = m.current_member()
    comp = logic.get_competition(me, comp_id)
    found, standard = packing.overview(me, comp), packing.standard_list()
    have = {packing._key(i["name"], i["bin"]) for i in found["items"]}
    return render_template("comp/packing.html", active="comp", comp=comp, pack=found, people=m.list_people(), standard=standard,
                           by="person" if request.args.get("by") == "person" else "bin", home_labels=packing.HOME,
                           stock=inventory.list_items() if packing.can_edit(me) and comp["status"] != "upcoming" else [],
                           missing=sum(packing._key(i["name"], i["bin"]) not in have for i in standard),
                           bin_names=sorted({i["bin"] for i in [*found["items"], *standard] if i["bin"]}))


def pack_page(comp_id, message=None, item_id=None, by=None):
    if message:
        flash(message)
    return redirect(url_for("comp.pack", comp_id=comp_id, by="person" if by == "person" else None) + (f"#item-{item_id}" if item_id else ""))


@bp.post("/<int:comp_id>/packing")
@m.require_role(*m.LEADERSHIP_ROLES)
def pack_add(comp_id):
    me, f = m.current_member(), request.form
    things = [{**t, "bin": f.get("bin", ""), "owner_id": f.get("owner_id")} for t in packing.read_lines(f.get("lines"))]
    result = packing.add(me, logic.get_competition(me, comp_id), things)
    if not result[0] and f.get("standard"):
        packing.add(me, None, things)
    return pack_page(comp_id, added(*result))


@bp.post("/<int:comp_id>/packing/copy")
@m.require_role(*m.LEADERSHIP_ROLES)
def pack_copy(comp_id):
    me = m.current_member()
    error, new, _ = packing.copy_standard(me, logic.get_competition(me, comp_id))
    return pack_page(comp_id, error or f"Added {new} from the standard list.")


@bp.post("/<int:comp_id>/packing/assign")
@m.require_role(*m.LEADERSHIP_ROLES)
def pack_assign(comp_id):
    me, f = m.current_member(), request.form
    error, n = packing.assign_bin(me, logic.get_competition(me, comp_id), f.get("bin", ""), m.to_int(f.get("owner_id")))
    return pack_page(comp_id, error or f"Saved for {n} thing{'' if n == 1 else 's'}.")


@bp.post("/packing/<int:item_id>")
@m.require_role(*m.LEADERSHIP_ROLES)
def pack_edit(item_id):
    me, item = m.current_member(), packing.get_item(item_id)
    comp = logic.get_competition(me, item["competition_id"])
    return pack_page(comp["id"], packing.update(me, item, request.form, comp) or "Saved.", item_id)


@bp.post("/packing/<int:item_id>/delete")
@m.require_role(*m.LEADERSHIP_ROLES)
def pack_delete(item_id):
    me, item = m.current_member(), packing.get_item(item_id)
    comp = logic.get_competition(me, item["competition_id"])
    return pack_page(comp["id"], packing.delete(me, item, comp) or f"{item['name']} is off the list.")


@bp.post("/packing/<int:item_id>/check")
@m.require_role()
def pack_check(item_id):
    """packed=1 or 0, or home=home, used, lost or blank. Used or lost can come off an inventory item too."""
    me, item, f = m.current_member(), packing.get_item(item_id), request.form
    comp, error = logic.get_competition(me, item["competition_id"]), None
    if "home" in f:
        error = packing.set_home(me, comp, item, f["home"], *((m.to_int(f["stock_item_id"]) or 0, m.to_int(f.get("stock_taken"))) if f.get("stock_item_id") else ()))
    elif f.get("packed") in ("0", "1"):
        error = packing.set_packed(me, item, f["packed"] == "1")
    return pack_page(comp["id"], error, item_id, f.get("by"))


@bp.get("/packing-list")
@m.require_role(*m.LEADERSHIP_ROLES)
def pack_list():
    items = packing.standard_list()
    return render_template("comp/pack_list.html", active="comp", comp=None, items=items, bin_names=sorted({i["bin"] for i in items if i["bin"]}))


@bp.post("/packing-list")
@m.require_role(*m.LEADERSHIP_ROLES)
def pack_list_add():
    f = request.form
    flash(added(*packing.add(m.current_member(), None, [{**t, "bin": f.get("bin", "")} for t in packing.read_lines(f.get("lines"))])))
    return redirect(url_for("comp.pack_list"))


@bp.post("/packing-list/<int:item_id>")
@m.require_role(*m.LEADERSHIP_ROLES)
def pack_list_edit(item_id):
    flash(packing.update(m.current_member(), packing.get_item(item_id, "comp_pack_template"), request.form) or "Saved.")
    return redirect(url_for("comp.pack_list"))


@bp.post("/packing-list/<int:item_id>/delete")
@m.require_role(*m.LEADERSHIP_ROLES)
def pack_list_delete(item_id):
    item = packing.get_item(item_id, "comp_pack_template")
    flash(packing.delete(m.current_member(), item) or f"{item['name']} is off the standard list.")
    return redirect(url_for("comp.pack_list"))


# ---------------------------------------------------------------- inventory
VIEWS = {"have": "Have", "low": "Running low", "order": "To order", "coming": "Coming"}


def stock_page(message=None, view=None, item_id=None):
    """Back to the list, or to one item."""
    if message:
        flash(message)
    if item_id:
        return redirect(url_for("comp.stock_item", item_id=item_id))
    return redirect(url_for("comp.stock", view=view if view in VIEWS and view != "have" else None))


def pick_lists(items):
    return {k: sorted({i[k] for i in items if i[k]}, key=str.lower) for k in ("category", "location")}


@bp.get("/inventory")
@m.require_role()
def stock():
    inv = inventory.overview(m.current_member())
    view = request.args.get("view")
    return render_template("comp/inventory.html", active="comp", inv=inv, view=view if view in VIEWS else "have", views=VIEWS,
                           lists=pick_lists(inv["items"]), counts={"have": len(inv["items"]), "low": len(inv["low"]),
                                                                  "order": len(inv["needed"]), "coming": len(inv["ordered"])})


@bp.post("/inventory")
@m.require_role(*m.LEADERSHIP_ROLES)
def stock_add():
    error, _ = inventory.save_item(m.current_member(), request.form)
    return stock_page(error or f"Added {request.form['name'].strip()}.")


@bp.get("/inventory/<int:item_id>")
@m.require_role()
def stock_item(item_id):
    me, item = m.current_member(), inventory.get_item(item_id)
    return render_template("comp/item.html", active="comp", item=item, history=inventory.history(item_id), lists=pick_lists(inventory.list_items()),
                           orders=inventory.list_orders(me, "o.item_id = ? AND o.status != 'arrived'", (item_id,)), status=inventory.STATUS)


@bp.post("/inventory/<int:item_id>")
@m.require_role(*m.LEADERSHIP_ROLES)
def stock_edit(item_id):
    error, _ = inventory.save_item(m.current_member(), request.form, inventory.get_item(item_id))
    return stock_page(error or "Saved.", item_id=item_id)


@bp.post("/inventory/<int:item_id>/delete")
@m.require_role("captain")
def stock_delete(item_id):
    item = inventory.get_item(item_id)
    return stock_page(inventory.delete_item(m.current_member(), item) or f"{item['name']} is out of the inventory.")


@bp.post("/inventory/<int:item_id>/stock")
@m.require_role()
def stock_change(item_id):
    """+ and - on a card (from=list), or an amount typed on the item's page."""
    f, item = request.form, inventory.get_item(item_id)
    error = inventory.adjust(m.current_member(), item, f.get("how"), f.get("amount"), f.get("note"))
    if f.get("from") == "list":
        return stock_page(error, f.get("view"))
    return stock_page(error or "Saved.", item_id=item_id)


@bp.route("/inventory/import", methods=["GET", "POST"])
@m.require_role(*m.LEADERSHIP_ROLES)
def stock_import():
    """Choose a file or paste, look at what would happen, then save. Nothing is stored until then."""
    preview, status = None, 200
    if request.method == "POST":
        f, file = request.form, request.files.get("file")
        if f.get("save"):
            error, n = inventory.import_csv(m.current_member(), f.get("csv"))
            if not error:
                return stock_page(f"Added {n} item{'' if n == 1 else 's'}.")
        else:
            text = inventory.decode(file.read(inventory.MAX_CSV * 4)) if file and file.filename else f.get("csv")
            error, preview = inventory.read_csv(text) if text is not None else ("That isn't a CSV file. In your spreadsheet, choose Download or Save as, then CSV.", None)
        if error:
            flash(error)
            status = 400
    return render_template("comp/import.html", active="comp", plan=preview), status  # base.html has its own "preview"


@bp.post("/orders")
@m.require_role()
def order_add():
    f = request.form
    error, _ = inventory.ask(m.current_member(), f)
    item_id = m.to_int(f.get("back"))
    return stock_page(error or "It's on the list to order.", f.get("view") if error else "order", item_id)


@bp.post("/orders/<int:order_id>")
@m.require_role(*m.LEADERSHIP_ROLES)
def order_edit(order_id):
    me = m.current_member()
    order = inventory.get_order(me, order_id)
    error = inventory.update_order(me, order, request.form)
    return stock_page(error or "Saved.", "order" if order["status"] == "needed" else "coming")


@bp.post("/orders/<int:order_id>/arrived")
@m.require_role(*m.LEADERSHIP_ROLES)
def order_arrived(order_id):
    me = m.current_member()
    order = inventory.get_order(me, order_id)
    error, item_id, new = inventory.receive(me, order, request.form.get("quantity"))
    if new:
        return stock_page(f"{order['name']} is in the inventory now. Say where it's kept with Edit.", item_id=item_id)
    return stock_page(error or f"Added to {order['name']}.", "coming")


@bp.post("/orders/<int:order_id>/delete")
@m.require_role()
def order_delete(order_id):
    me = m.current_member()
    order = inventory.get_order(me, order_id)
    return stock_page(inventory.delete_order(me, order) or f"{order['name']} is off the list.", "order" if order["status"] == "needed" else "coming")


# ---------------------------------------------------------------- matches and teams
def match_page(comp, name, **more):
    return render_template(f"comp/{name}.html", active="comp", comp=comp, tba=tba.status(comp), tba_on=tba.configured(), us=matches.US,
                           typed_levels=matches.TYPED_LEVELS, **more)


@bp.get("/<int:comp_id>/matches")
@m.require_role()
def match_list(comp_id):
    comp = logic.get_competition(m.current_member(), comp_id)
    show_ = request.args.get("show")
    show_ = show_ if show_ in matches.SHOW else "all"
    found = matches.list_matches(comp)
    return match_page(comp, "matches", matches=matches.list_matches(comp, show_), show=show_, shows=matches.SHOW, total=len(found), next=matches.next_match(found))


@bp.get("/<int:comp_id>/matches/live")
@m.require_role()
def match_live(comp_id):
    """Open pages ask this every so often. It answers right away and, if the saved data is getting old, starts an update."""
    comp = logic.get_competition(m.current_member(), comp_id)
    tba.start(comp)
    return jsonify(tba.status(comp))


@bp.post("/<int:comp_id>/matches/update")
@m.require_role(*m.LEADERSHIP_ROLES)
def match_update(comp_id):
    comp = logic.get_competition(m.current_member(), comp_id)
    if not tba.start(comp, ask=True):
        flash("It was just updated. Try again in a few seconds." if tba.configured() and comp["tba_event_key"] else "The Blue Alliance isn't set up for this competition yet.")
    return redirect(url_for("comp.match_list", comp_id=comp_id))


@bp.post("/<int:comp_id>/matches")
@m.require_role(*m.LEADERSHIP_ROLES)
def match_add(comp_id):
    me = m.current_member()
    error, match_id = matches.add_match(me, logic.get_competition(me, comp_id), request.form)
    flash(error or "Match added.")
    return redirect(url_for("comp.match_list", comp_id=comp_id) + ("" if error else f"#match-{match_id}"))


@bp.get("/matches/<int:match_id>")
@m.require_role()
def match(match_id):
    x, comp = matches.get_match(m.current_member(), match_id)
    return match_page(comp, "match", x=x, teams={t["team"]: t for t in matches.list_teams(comp)})


@bp.post("/matches/<int:match_id>")
@m.require_role(*m.LEADERSHIP_ROLES)
def match_edit(match_id):
    me = m.current_member()
    x, _ = matches.get_match(me, match_id)
    flash(matches.update_match(me, x, {} if request.form.get("reset") else request.form) or "Saved.")
    return redirect(url_for("comp.match", match_id=match_id))


@bp.post("/matches/<int:match_id>/delete")
@m.require_role("captain")
def match_delete(match_id):
    me = m.current_member()
    x, comp = matches.get_match(me, match_id)
    error = matches.delete_match(me, x)
    flash(error or f"{x['name']} is off the list.")
    return redirect(url_for("comp.match", match_id=match_id) if error else url_for("comp.match_list", comp_id=comp["id"]))


@bp.get("/<int:comp_id>/teams")
@m.require_role()
def team_list(comp_id):
    comp = logic.get_competition(m.current_member(), comp_id)
    return match_page(comp, "teams", teams=matches.list_teams(comp))


@bp.post("/<int:comp_id>/teams")
@m.require_role(*m.LEADERSHIP_ROLES)
def team_save(comp_id):
    """Add a team, or change the name of one."""
    me, f = m.current_member(), request.form
    error, team_ = matches.save_team(me, logic.get_competition(me, comp_id), f.get("team"), f.get("name"))
    flash(error or "Saved.")
    return redirect(url_for("comp.team_list", comp_id=comp_id) if error else url_for("comp.team", comp_id=comp_id, team=team_))


@bp.get("/<int:comp_id>/teams/<team>")
@m.require_role()
def team(comp_id, team):
    comp = logic.get_competition(m.current_member(), comp_id)
    t, found = matches.get_team(comp, team)
    return match_page(comp, "team", t=t, matches=found, side_result=matches.side_result)


@bp.post("/<int:comp_id>/teams/<team>/delete")
@m.require_role("captain")
def team_delete(comp_id, team):
    me = m.current_member()
    comp = logic.get_competition(me, comp_id)
    t, _ = matches.get_team(comp, team)
    error = matches.delete_team(me, comp, t)
    flash(error or f"{t['team']} is off the list.")
    return redirect(url_for("comp.team", comp_id=comp_id, team=t["team"]) if error else url_for("comp.team_list", comp_id=comp_id))
