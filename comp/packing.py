"""Packing lists, shared by the pages and the API.

comp_pack_template is the team's standard list. A competition gets its own copy in comp_pack_items, so changing one
never changes the other. Everyone can check things off; leadership edits the lists and says what was used or lost.
"""
import re

from flask import abort

from . import inventory, logic
from .host import main as m

HOME = {"home": "Back home", "used": "Used up", "lost": "Lost"}
MAX_LINES = 200


def can_edit(me):
    return logic.can_edit(me)


def _key(name, bin_):
    return name.lower(), bin_.lower()


# ---------------------------------------------------------------- reading
def standard_list():
    return [dict(r) for r in m.db().execute("SELECT * FROM comp_pack_template ORDER BY bin = '', bin COLLATE NOCASE, name COLLATE NOCASE")]


def _summary(name, items):
    return {"name": name, "items": items, "total": len(items), "packed": sum(i["packed"] for i in items),
            "unowned": sum(i["owner_id"] is None for i in items),
            "out": sum(i["packed"] for i in items), "back": sum(i["packed"] and bool(i["home"]) for i in items)}


def _group(items, key, blank):
    groups = {}
    for i in items:
        groups.setdefault(i[key] or "", []).append(i)
    return [_summary(k or blank, groups[k]) | {"key": k} for k in sorted(groups, key=lambda k: (k == "", k.lower()))]


def overview(me, comp):
    rows = m.db().execute("""SELECT i.*, o.name AS owner, p.name AS packed_name, h.name AS home_name FROM comp_pack_items i
                             LEFT JOIN members o ON o.id = i.owner_id LEFT JOIN members p ON p.id = i.packed_by
                             LEFT JOIN members h ON h.id = i.home_by WHERE i.competition_id = ?
                             ORDER BY i.name COLLATE NOCASE, i.id""", (comp["id"],))
    coming = logic.coming(comp) if can_edit(me) else {}
    items = []
    for r in rows:
        i = dict(r)
        i["packed"], i["mine"] = i["packed_at"] is not None, i["owner_id"] == me["id"]
        i["owner_away"] = i["owner_id"] is not None and coming.get(i["owner_id"]) is False
        items.append(i)
    # The Back home check starts with the competition; before that there's nothing to bring back.
    started = comp["status"] != "upcoming"
    return {**_summary("", items), "bins": _group(items, "bin", "No bin"), "owners": _group(items, "owner", "No owner yet"),
            "mine": _summary("", [i for i in items if i["mine"]]), "started": started}


def attention(me, comp, pack):
    """What `me` should sort out, as text."""
    if not can_edit(me) or not pack["total"]:
        return []
    out = []
    if comp["status"] != "past":
        n = sum(i["owner_id"] is None and not i["packed"] for i in pack["items"])
        if n:
            out.append(f"{n} thing{' has' if n == 1 else 's have'} nobody to pack {'it' if n == 1 else 'them'}.")
        away = sorted({i["owner"] for i in pack["items"] if i["owner_away"] and not i["packed"]})
        if away:
            out.append(f"{', '.join(away[:3])}{f' and {len(away) - 3} more' if len(away) > 3 else ''} "
                       f"{'has' if len(away) == 1 else 'have'} things to pack but {'is' if len(away) == 1 else 'are'} not coming.")
    else:
        n = pack["out"] - pack["back"]
        if n:
            out.append(f"{n} packed thing{' is' if n == 1 else 's are'} not checked back home.")
    return out


def get_item(item_id, table="comp_pack_items"):
    row = m.db().execute(f"SELECT * FROM {table} WHERE id = ?", (item_id,)).fetchone()
    if row is None:
        abort(404)
    return row


# ---------------------------------------------------------------- editing the lists
def read_lines(text):
    """One thing per line: 'Batteries', '6 x Batteries' or '6x Batteries' ('2x4 wood' is a name)."""
    out = []
    for line in str(text or "").splitlines():
        line = line.strip()
        found = re.fullmatch(r"(\d{1,4})\s*[x×]\s+(.+)", line, re.I)
        if line:
            out.append({"name": found[2], "quantity": int(found[1])} if found else {"name": line, "quantity": 1})
    return out


def _fields(data, comp):
    """(error, fields)"""
    name, quantity = logic._text(data, "name", 120), m.to_int(data.get("quantity") or 1)
    if not name:
        return "Give it a name.", None
    if quantity is None or not 1 <= quantity <= 9999:
        return "How many has to be 1 to 9999.", None
    fields = {"name": name, "quantity": quantity, "bin": logic._text(data, "bin", 60), "notes": logic._text(data, "notes", 300)}
    if comp:
        owner = m.to_int(data.get("owner_id")) if data.get("owner_id") else None
        if data.get("owner_id") and owner not in {p["id"] for p in m.list_people()}:
            return "Pick an owner on the roster.", None
        fields["owner_id"] = owner
    return None, fields


def add(me, comp, things):
    """Add things to a competition's list, or to the standard list if `comp` is None. All of them or none.
    Ones already there (same name and bin) are skipped. Returns (error, how many were added, how many were skipped)."""
    if not can_edit(me):
        return "Only captains and leadership can edit packing lists.", 0, 0
    if not things:
        return "Write at least one thing.", 0, 0
    if len(things) > MAX_LINES:
        return f"Add up to {MAX_LINES} at a time.", 0, 0
    ready = []
    for t in things:
        error, fields = _fields(t, comp)
        if error:
            return error, 0, 0
        ready.append(fields)
    table, where, args = ("comp_pack_items", "WHERE competition_id = ?", (comp["id"],)) if comp else ("comp_pack_template", "", ())
    added = 0
    with m.db() as conn:
        conn.execute("BEGIN IMMEDIATE")  # so tapping twice can't add everything twice
        have = {_key(*r) for r in conn.execute(f"SELECT name, bin FROM {table} {where}", args)}
        for f in ready:
            if _key(f["name"], f["bin"]) in have:
                continue
            have.add(_key(f["name"], f["bin"]))
            if comp:
                f = {**f, "competition_id": comp["id"]}
            conn.execute(f"INSERT INTO {table} ({', '.join(f)}) VALUES ({', '.join('?' * len(f))})", tuple(f.values()))
            added += 1
    return None, added, len(ready) - added


def copy_standard(me, comp):
    """Copy the standard list into a competition; things already there are left alone."""
    things = [{k: i[k] for k in ("name", "quantity", "bin", "notes")} for i in standard_list()]
    if can_edit(me) and not things:
        return "The standard list is empty.", 0, 0
    return add(me, comp, things)


def update(me, item, data, comp=None):
    if not can_edit(me):
        return "Only captains and leadership can edit packing lists."
    error, fields = _fields(data, comp)
    if error:
        return error
    table = "comp_pack_items" if comp else "comp_pack_template"
    with m.db() as conn:
        conn.execute(f"UPDATE {table} SET {', '.join(k + ' = ?' for k in fields)} WHERE id = ?", (*fields.values(), item["id"]))


def delete(me, item, comp=None):
    if not can_edit(me):
        return "Only captains and leadership can edit packing lists."
    with m.db() as conn:
        conn.execute(f"DELETE FROM {'comp_pack_items' if comp else 'comp_pack_template'} WHERE id = ?", (item["id"],))


def assign_bin(me, comp, bin_, owner_id):
    """Give everything in a bin that has no owner to one person. Returns (error, how many)."""
    if not can_edit(me):
        return "Only captains and leadership can choose who packs.", 0
    if owner_id not in {p["id"] for p in m.list_people()}:
        return "Pick someone on the roster.", 0
    with m.db() as conn:
        return None, conn.execute("UPDATE comp_pack_items SET owner_id = ? WHERE competition_id = ? AND bin = ? AND owner_id IS NULL",
                                  (owner_id, comp["id"], bin_)).rowcount


# ---------------------------------------------------------------- checking things off
def set_packed(me, item, packed):
    """Anyone can. Unpacking something also clears whether it came home. Says who did it first, not last. Returns an error or None."""
    with m.db() as conn:
        if packed:
            conn.execute("UPDATE comp_pack_items SET packed_by = ?, packed_at = ? WHERE id = ? AND packed_at IS NULL",
                         (me["id"], m.now(), item["id"]))
        elif not conn.execute("UPDATE comp_pack_items SET packed_by = NULL, packed_at = NULL, home = '', home_by = NULL, home_at = NULL "
                              "WHERE id = ? AND home NOT IN ('used', 'lost')", (item["id"],)).rowcount:
            return "That was marked used or lost. Undo that first."


def set_home(me, comp, item, home, stock_item_id=None, amount=None):
    """home: 'home' (anyone), 'used' or 'lost' (leadership), or '' to undo. Used or lost can also take `amount` off an
    inventory item; undoing puts it back. Returns an error or None."""
    if home and home not in HOME:
        return f"home must be one of: {', '.join(HOME)}"
    if comp["status"] == "upcoming":
        return "The competition hasn't started yet."
    if "used" in (home, item["home"]) or "lost" in (home, item["home"]):
        if not can_edit(me):
            return "Only captains and leadership can say something was used or lost."
    if stock_item_id is not None and home not in ("used", "lost"):
        return "Only used or lost things come off the inventory."
    conn = m.db()
    conn.execute("BEGIN IMMEDIATE")
    error, taken = None, amount if stock_item_id is not None else 0
    now = conn.execute("SELECT * FROM comp_pack_items WHERE id = ?", (item["id"],)).fetchone()
    if now is None or now["packed_at"] is None or now["home"] != item["home"]:
        error = "That just changed. Take another look."
    else:
        if now["stock_taken"] and now["stock_item_id"]:
            inventory.give_back(conn, me, now["stock_item_id"], now["stock_taken"], comp["name"])
        if stock_item_id is not None:
            error = inventory.take(conn, me, stock_item_id, amount, "pack_" + home, comp["name"])
    if error:
        conn.rollback()
        return error
    conn.execute("UPDATE comp_pack_items SET home = ?, home_by = ?, home_at = ?, stock_item_id = ?, stock_taken = ? WHERE id = ?",
                 (home, me["id"] if home else None, m.now() if home else None, stock_item_id, taken, item["id"]))
    conn.commit()
