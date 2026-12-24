"""Inventory and orders, shared by the pages and the API.

comp_items is what the team has. Its quantity only ever changes through _change(), which also writes comp_stock_log, so the
history always adds up. Everyone can add, use and ask for things; leadership edits items and moves orders along.
"""
import csv
import io
import re
from datetime import date, datetime, timedelta
from urllib.parse import urlsplit

from flask import abort

from . import logic
from .host import main as m

MAX = 99999
MAX_ROWS = 1000
MAX_CSV = 300_000  # characters
REASONS = {"new": "First count", "add": "Added", "use": "Used", "lost": "Lost", "count": "Counted", "arrived": "Order arrived",
           "pack_used": "Used at a competition", "pack_lost": "Lost at a competition", "undo": "Put back"}
HOW = {"use": "Used", "add": "Added", "lost": "Lost", "count": "Counted"}  # what people can say on an item
LEADERS_HOW = {"lost", "count"}
STATUS = {"needed": "To order", "ordered": "On order", "arrived": "Arrived"}
ONLY_EDITORS = "Only captains and leadership can change inventory items and orders."
ITEM_FIELDS = ("name", "category", "subteam", "unit", "location", "low_at", "link", "notes")
# Spreadsheet headings we understand, in lower case with punctuation as spaces.
COLUMNS = {
    "name": ("name", "item", "item name", "part", "part name"), "category": ("category", "type", "kind"),
    "subteam": ("subteam", "sub team", "team"),
    "quantity": ("quantity", "qty", "count", "amount", "on hand", "in stock", "stock", "how many", "have"),
    "unit": ("unit", "units"), "location": ("location", "storage", "storage location", "where", "bin", "shelf", "place"),
    "low_at": ("low at", "low stock", "low stock level", "minimum", "min", "reorder", "reorder at", "reorder level"),
    "link": ("link", "url", "supplier link", "vendor link"), "notes": ("notes", "note", "description", "comments", "comment")}


def can_edit(me):
    return logic.can_edit(me)


def _key(name, subteam):
    return name.lower(), subteam


# ---------------------------------------------------------------- reading
def list_items():
    """Every item, with whether it's running low and whether more is already on the way."""
    orders = {}
    for r in m.db().execute("SELECT item_id, status FROM comp_orders WHERE status != 'arrived' AND item_id IS NOT NULL"):
        if orders.get(r["item_id"]) != "ordered":
            orders[r["item_id"]] = r["status"]
    return [{**dict(r), "low": r["low_at"] is not None and r["quantity"] <= r["low_at"], "order": orders.get(r["id"])}
            for r in m.db().execute("SELECT * FROM comp_items ORDER BY name COLLATE NOCASE, id")]


def list_orders(me, where="1", args=()):
    rows = m.db().execute(f"""SELECT o.*, i.name AS item_name, i.unit AS item_unit, i.quantity AS have, i.subteam AS item_subteam,
                                     r.name AS requested_name, a.name AS arrived_name
                              FROM comp_orders o LEFT JOIN comp_items i ON i.id = o.item_id
                              LEFT JOIN members r ON r.id = o.requested_by LEFT JOIN members a ON a.id = o.arrived_by
                              WHERE {where} ORDER BY o.id""", args)
    out = []
    for r in rows:
        o = dict(r)
        if o["item_id"]:
            o["name"], o["subteam"] = o["item_name"], o["item_subteam"]
        o["can_delete"] = o["status"] != "arrived" and (can_edit(me) or o["status"] == "needed" and o["requested_by"] == me["id"])
        o["late"] = o["status"] == "ordered" and bool(o["expected_on"]) and o["expected_on"] < m.today().isoformat()
        out.append(o)
    return out


def overview(me):
    items, orders = list_items(), list_orders(me)
    arrived = sorted((o for o in orders if o["status"] == "arrived"), key=lambda o: o["arrived_at"], reverse=True)
    return {"items": items, "low": [i for i in items if i["low"]], "needed": [o for o in orders if o["status"] == "needed"],
            "ordered": [o for o in orders if o["status"] == "ordered"], "arrived": arrived[:30]}


def attention(me, inv):
    """What leadership should sort out, as (view, text)."""
    if not can_edit(me):
        return []
    out = []
    n = sum(not i["order"] for i in inv["low"])
    if n:
        out.append(("low", f"{n} thing{' is' if n == 1 else 's are'} running low and not on order."))
    n = len(inv["needed"])
    if n:
        out.append(("order", f"{n} thing{'' if n == 1 else 's'} to order."))
    n = sum(o["late"] for o in inv["ordered"])
    if n:
        out.append(("coming", f"{n} order{' is' if n == 1 else 's are'} later than expected."))
    return out


def get_item(item_id):
    """One item, like list_items gives it."""
    return next((i for i in list_items() if i["id"] == item_id), None) or abort(404)


def get_order(me, order_id):
    return next(iter(list_orders(me, "o.id = ?", (order_id,))), None) or abort(404)


def history(item_id, limit=100):
    return [{**dict(r), "what": REASONS.get(r["reason"], r["reason"])} for r in m.db().execute(
        """SELECT l.*, p.name AS who FROM comp_stock_log l LEFT JOIN members p ON p.id = l.member_id
           WHERE l.item_id = ? ORDER BY l.id DESC LIMIT ?""", (item_id, limit))]


# ---------------------------------------------------------------- items
def _number(value):
    return m.to_int(str(value).replace(",", ""))


def _link(value):
    """A web address, '' for none, or None if it isn't one. Only http and https, so a link can't run anything."""
    value = str(value or "").strip()[:500]
    if not value:
        return ""
    if "://" not in value:
        value = "https://" + value
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    return value if parts.scheme in ("http", "https") and "." in parts.netloc and not re.search(r"[\s<>\"]", value) else None


def _item_fields(data):
    """(error, fields)"""
    f = {"name": logic._text(data, "name", 120), "category": logic._text(data, "category", 60), "subteam": logic._text(data, "subteam", 60),
         "unit": logic._text(data, "unit", 30), "location": logic._text(data, "location", 120), "notes": logic._text(data, "notes", 500),
         "link": _link(data.get("link")), "low_at": None}
    if not f["name"]:
        return "Give it a name.", None
    if f["subteam"] and f["subteam"] not in m.SUBTEAMS:
        return f"subteam must be blank (whole team) or one of: {', '.join(m.SUBTEAMS)}", None
    if f["link"] is None:
        return "The supplier link has to be a web address.", None
    if data.get("low_at") not in (None, ""):
        f["low_at"] = _number(data["low_at"])
        if f["low_at"] is None or not 0 <= f["low_at"] <= MAX:
            return f"The low level has to be a whole number from 0 to {MAX}.", None
    return None, f


def _first_count(data):
    n = 0 if data.get("quantity") in (None, "") else _number(data["quantity"])
    return n if n is not None and 0 <= n <= MAX else None


def _find(conn, name, subteam):
    return next((r["id"] for r in conn.execute("SELECT id, name FROM comp_items WHERE subteam = ?", (subteam,))
                 if r["name"].lower() == name.lower()), None)


def _change(conn, me, item_id, delta, reason, note="", merge=False):
    """The only place a quantity changes. Call it inside BEGIN IMMEDIATE. Returns False if there aren't enough."""
    row = conn.execute("UPDATE comp_items SET quantity = quantity + ? WHERE id = ? AND quantity + ? BETWEEN 0 AND ? RETURNING quantity",
                       (delta, item_id, delta, MAX)).fetchall()
    if not row:
        return False
    left = row[0][0]
    if merge:  # tapping + five times is one line of history, not five
        last = conn.execute("SELECT * FROM comp_stock_log WHERE item_id = ? ORDER BY id DESC LIMIT 1", (item_id,)).fetchone()
        recent = (datetime.fromisoformat(m.now()) - timedelta(minutes=10)).isoformat(timespec="seconds")
        if last and (last["member_id"], last["reason"], last["note"]) == (me["id"], reason, "") and last["at"] >= recent:
            conn.execute("UPDATE comp_stock_log SET change = change + ?, quantity = ?, at = ? WHERE id = ?", (delta, left, m.now(), last["id"]))
            return True
    conn.execute("INSERT INTO comp_stock_log (item_id, change, quantity, reason, note, member_id, at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                 (item_id, delta, left, reason, note, me["id"], m.now()))
    return True


def _insert(conn, me, fields, quantity, reason="new", note=""):
    f = {**fields, "created_by": me["id"], "created_at": m.now()}
    item_id = conn.execute(f"INSERT INTO comp_items ({', '.join(f)}) VALUES ({', '.join('?' * len(f))})", tuple(f.values())).lastrowid
    if quantity:
        _change(conn, me, item_id, quantity, reason, note)
    return item_id


def save_item(me, data, item=None):
    """Returns (error, item id). An existing item's quantity is changed with adjust() instead, so it's in the history."""
    if not can_edit(me):
        return ONLY_EDITORS, None
    error, fields = _item_fields(data)
    if error:
        return error, None
    count = _first_count(data)
    if not item and count is None:
        return f"How many has to be a whole number from 0 to {MAX}.", None
    with m.db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        same = _find(conn, fields["name"], fields["subteam"])
        if same and same != (item and item["id"]):
            return f"{fields['name']} is already in the inventory{' for ' + fields['subteam'] if fields['subteam'] else ''}.", None
        if not item:
            return None, _insert(conn, me, fields, count)
        conn.execute(f"UPDATE comp_items SET {', '.join(k + ' = ?' for k in fields)} WHERE id = ?", (*fields.values(), item["id"]))
        return None, item["id"]


def delete_item(me, item):
    if not logic.can_delete(me):
        return "Only captains can delete an item."
    with m.db() as conn:
        # Its orders stay, under the name it had.
        conn.execute("UPDATE comp_orders SET name = ?, subteam = ? WHERE item_id = ?", (item["name"], item["subteam"], item["id"]))
        conn.execute("DELETE FROM comp_items WHERE id = ?", (item["id"],))


def adjust(me, item, how, amount, note=""):
    """how: use, add, lost or count (amount is then what's really there). Returns an error or None."""
    if how not in HOW:
        return f"how must be one of: {', '.join(HOW)}"
    if how in LEADERS_HOW and not can_edit(me):
        return "Only captains and leadership can say something was lost or set the exact count."
    amount, note = _number(amount), str(note or "").strip()[:200]
    if amount is None or not (0 if how == "count" else 1) <= amount <= MAX:
        return "How many has to be a whole number" + ("." if how == "count" else ", 1 or more.")
    with m.db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        have = conn.execute("SELECT quantity FROM comp_items WHERE id = ?", (item["id"],)).fetchone()
        if have is None:
            return "That item was just deleted."
        delta = amount - have[0] if how == "count" else amount if how == "add" else -amount
        if not _change(conn, me, item["id"], delta, how, note, merge=how in ("use", "add") and not note):
            return f"That's more than {MAX}." if delta > 0 else f"There {'is' if have[0] == 1 else 'are'} only {have[0]} of {item['name']}." if have[0] else f"There's no {item['name']} left."


# ---------------------------------------------------------------- orders
def _order_fields(data):
    """(error, fields)"""
    f = {"quantity": 1 if data.get("quantity") in (None, "") else _number(data["quantity"]), "link": _link(data.get("link")), "notes": logic._text(data, "notes", 300),
         "expected_on": logic._text(data, "expected_on", 10)}
    if f["quantity"] is None or not 1 <= f["quantity"] <= MAX:
        return "How many has to be a whole number, 1 or more.", None
    if f["link"] is None:
        return "The link has to be a web address.", None
    if f["expected_on"]:
        try:
            f["expected_on"] = date.fromisoformat(f["expected_on"]).isoformat()
        except ValueError:
            return "The expected day has to be a date.", None
    return None, f


def ask(me, data):
    """Anyone can ask for more of an item (item_id) or something new (name, subteam). Returns (error, order id)."""
    error, f = _order_fields(data)
    if error:
        return error, None
    f["expected_on"] = ""
    name, subteam = logic._text(data, "name", 120), logic._text(data, "subteam", 60)
    if subteam and subteam not in m.SUBTEAMS:
        return f"subteam must be blank (whole team) or one of: {', '.join(m.SUBTEAMS)}", None
    with m.db() as conn:
        conn.execute("BEGIN IMMEDIATE")  # so tapping twice can't ask twice
        if data.get("item_id"):
            row = conn.execute("SELECT * FROM comp_items WHERE id = ?", (m.to_int(data["item_id"]),)).fetchone()
            if row is None:
                return "That item isn't in the inventory any more.", None
        elif not name:
            return "Say what you need.", None
        else:
            found = [r for r in conn.execute("SELECT * FROM comp_items") if r["name"].lower() == name.lower()]
            row = next((r for r in found if r["subteam"] == subteam), found[0] if len(found) == 1 and not subteam else None)
        if row:
            f.update(item_id=row["id"], name=row["name"], subteam=row["subteam"], link=f["link"] or row["link"])
        else:
            f.update(item_id=None, name=name, subteam=subteam)
        for o in conn.execute("SELECT item_id, name, subteam FROM comp_orders WHERE status = 'needed'"):
            if (row and o["item_id"] == row["id"]) or (not row and _key(o["name"], o["subteam"]) == _key(name, subteam)):
                return f"{f['name']} is already on the list to order.", None
        f.update(status="needed", requested_by=me["id"], requested_at=m.now())
        return None, conn.execute(f"INSERT INTO comp_orders ({', '.join(f)}) VALUES ({', '.join('?' * len(f))})", tuple(f.values())).lastrowid


def update_order(me, order, data):
    """Change the details, and with status move it between needed and ordered. Arrived is receive()."""
    if not can_edit(me):
        return ONLY_EDITORS
    if order["status"] == "arrived":
        return "That order already arrived."
    error, f = _order_fields(data)
    if error:
        return error
    status = data.get("status") or order["status"]
    if status not in ("needed", "ordered"):
        return "status must be needed or ordered."
    if status != order["status"]:
        f.update(status=status, ordered_by=me["id"] if status == "ordered" else None, ordered_at=m.now() if status == "ordered" else None)
    with m.db() as conn:
        if not conn.execute(f"UPDATE comp_orders SET {', '.join(k + ' = ?' for k in f)} WHERE id = ? AND status = ?",
                            (*f.values(), order["id"], order["status"])).rowcount:
            return "Someone just changed that order. Take another look."


def receive(me, order, quantity):
    """The order came: add what really arrived to the stock, exactly once. Returns (error, item id, whether the item is new)."""
    if not can_edit(me):
        return ONLY_EDITORS, None, False
    quantity = _number(quantity)
    if quantity is None or not 1 <= quantity <= MAX:
        return "How many has to be a whole number, 1 or more.", None, False
    with m.db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        o = conn.execute("SELECT * FROM comp_orders WHERE id = ?", (order["id"],)).fetchone()
        if o is None or o["status"] != "ordered":
            return "That was already marked as arrived." if o and o["status"] == "arrived" else "That isn't on order.", None, False
        item_id = o["item_id"] or _find(conn, o["name"], o["subteam"])
        new = item_id is None
        note = f"Ordered {o['quantity']}" if o["quantity"] != quantity else ""
        if new:
            item_id = _insert(conn, me, {"name": o["name"], "subteam": o["subteam"], "link": o["link"]}, quantity, "arrived", note)
        elif not _change(conn, me, item_id, quantity, "arrived", note):
            return f"That's more than {MAX}.", None, False
        conn.execute("UPDATE comp_orders SET status = 'arrived', item_id = ?, arrived_quantity = ?, arrived_by = ?, arrived_at = ? WHERE id = ?",
                     (item_id, quantity, me["id"], m.now(), o["id"]))
        return None, item_id, new


def delete_order(me, order):
    if order["status"] == "arrived":
        return "That order already arrived, so it stays in the history."
    if not order["can_delete"]:
        return "Only leadership can take this off the list."
    with m.db() as conn:
        if not conn.execute("DELETE FROM comp_orders WHERE id = ? AND status = ?", (order["id"], order["status"])).rowcount:
            return "Someone just changed that order. Take another look."


# ---------------------------------------------------------------- used or lost at a competition
def take(conn, me, item_id, amount, reason, note):
    """Lower the stock for something from a packing list. Call it inside BEGIN IMMEDIATE. Returns an error or None."""
    row = conn.execute("SELECT name, quantity FROM comp_items WHERE id = ?", (item_id,)).fetchone()
    if row is None:
        return "Pick something in the inventory."
    if amount is None or amount < 1:
        return "How many has to be a whole number, 1 or more."
    if not _change(conn, me, item_id, -amount, reason, note):
        return f"Inventory only has {row['quantity']} of {row['name']}, so nothing was changed."


def give_back(conn, me, item_id, amount, note):
    _change(conn, me, item_id, amount, "undo", note)


# ---------------------------------------------------------------- spreadsheet import
def decode(raw):
    """An uploaded file as text, or None if it isn't a text file (an .xlsx, for example)."""
    if b"\0" in raw or raw[:2] == b"PK":
        return None
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", "replace")


def read_csv(text):
    """Work out what an import would do, without changing anything. Returns (error, preview)."""
    text = str(text or "").lstrip("\ufeff").strip()
    if not text:
        return "Choose a file or paste some rows first.", None
    if len(text) > MAX_CSV:
        return "That file is too big. Split it into smaller ones.", None
    first = text.splitlines()[0]
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=max(",\t;", key=first.count))  # rows pasted from a sheet have tabs
    try:
        head = next(reader)
        rows = [(reader.line_num, r) for r in reader if any(c.strip() for c in r)]
    except csv.Error:
        return "That doesn't look like a CSV file.", None
    where, ignored = {}, []
    for at, title in enumerate(head):
        name = " ".join(re.sub(r"[^a-z0-9]+", " ", title.lower()).split())
        field = next((k for k, names in COLUMNS.items() if name in names), None)
        if field and field not in where:
            where[field] = at
        elif title.strip():
            ignored.append(title.strip()[:40])
    if "name" not in where:
        return "The first row has to be headings, with one called Name or Item.", None
    if len(rows) > MAX_ROWS:
        return f"Import up to {MAX_ROWS} rows at a time.", None
    have = {_key(i["name"], i["subteam"]) for i in list_items()}
    teams, seen, out = {t.lower(): t for t in m.SUBTEAMS}, set(), []
    for line, r in rows:
        data = {k: r[at].strip() if at < len(r) else "" for k, at in where.items()}
        notes = []
        team = data.get("subteam", "")
        if team:
            data["subteam"] = teams.get(team.lower(), "")
            if not data["subteam"] and team.lower() not in ("all", "everyone", "whole team"):
                notes.append(f"No subteam called {team[:30]}, so it's for the whole team")
        if _link(data.get("link")) is None:
            data["link"] = ""
            notes.append("The link isn't a web address, so it's left out")
        error, fields = _item_fields(data)
        quantity = _first_count(data)
        if not error and quantity is None:
            error = f"“{data['quantity'][:20]}” isn't a whole number"
        state = "problem" if error else "new"
        if not error:
            key = _key(fields["name"], fields["subteam"])
            if key in have or key in seen:
                state, notes = "skip", ["Already in the inventory" if key in have else "Listed twice in the file"]
            seen.add(key)
        out.append({"line": line, "name": data["name"][:120], "state": state, "note": error or ". ".join(notes), "fields": fields, "quantity": quantity})
    return None, {"rows": out, "columns": [(k, head[at].strip()) for k, at in where.items()], "ignored": ignored, "text": text,
                  **{s: sum(r["state"] == s for r in out) for s in ("new", "skip", "problem")}}


def import_csv(me, text):
    """Save the new rows. Returns (error, how many were added)."""
    if not can_edit(me):
        return ONLY_EDITORS, 0
    error, preview = read_csv(text)
    if error:
        return error, 0
    added = 0
    with m.db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        for r in preview["rows"]:
            # Checked again in here, so pressing Import twice adds everything once.
            if r["state"] == "new" and not _find(conn, r["fields"]["name"], r["fields"]["subteam"]):
                _insert(conn, me, r["fields"], r["quantity"], note="Imported")
                added += 1
    return None, added
