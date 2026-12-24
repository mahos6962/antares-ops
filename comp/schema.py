"""Comp's own tables. They point at members and events.

Every link to an existing table must be ON DELETE CASCADE or SET NULL: otherwise deleting a
member or event in the rest of the app would start failing.
"""
SCHEMA = """
CREATE TABLE IF NOT EXISTS comp_competitions (
    id            INTEGER PRIMARY KEY,
    name          TEXT NOT NULL,
    venue         TEXT NOT NULL DEFAULT '',
    address       TEXT NOT NULL DEFAULT '',
    tba_event_key TEXT UNIQUE,                    -- The Blue Alliance, e.g. 2027casj
    travel        TEXT NOT NULL DEFAULT 'daily' CHECK (travel IN ('daily', 'overnight')),
    leave_at      TEXT,                           -- overnight only: leaving home, YYYY-MM-DDTHH:MM team time
    return_at     TEXT,                           -- overnight only: heading home
    notes         TEXT NOT NULL DEFAULT '',
    created_by    INTEGER REFERENCES members(id) ON DELETE SET NULL,
    created_at    TEXT NOT NULL,
    updated_by    INTEGER REFERENCES members(id) ON DELETE SET NULL,
    updated_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS comp_days (            -- the events that make up a competition, one per day
    id             INTEGER PRIMARY KEY,
    competition_id INTEGER NOT NULL REFERENCES comp_competitions(id) ON DELETE CASCADE,
    event_id       INTEGER UNIQUE REFERENCES events(id) ON DELETE SET NULL,  -- NULL: the event was deleted
    day_on         TEXT NOT NULL,                 -- YYYY-MM-DD when linked, used if the event goes away
    type           TEXT NOT NULL DEFAULT 'match', -- load_in | match. Who it's for is the event's audience
    departs        TEXT NOT NULL DEFAULT ''       -- HH:MM, leaving home (daily) or the hotel (overnight)
);
CREATE INDEX IF NOT EXISTS comp_days_competition ON comp_days (competition_id);
CREATE TABLE IF NOT EXISTS comp_pit_shifts (
    id             INTEGER PRIMARY KEY,
    competition_id INTEGER NOT NULL REFERENCES comp_competitions(id) ON DELETE CASCADE,
    member_id      INTEGER NOT NULL REFERENCES members(id) ON DELETE CASCADE,
    starts_at      TEXT NOT NULL,                 -- YYYY-MM-DDTHH:MM
    ends_at        TEXT NOT NULL,
    created_by     INTEGER REFERENCES members(id) ON DELETE SET NULL,
    created_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS comp_pit_shifts_competition ON comp_pit_shifts (competition_id, starts_at);
CREATE TABLE IF NOT EXISTS comp_trips (           -- carpool
    id             INTEGER PRIMARY KEY,
    competition_id INTEGER NOT NULL REFERENCES comp_competitions(id) ON DELETE CASCADE,
    day_id         INTEGER NOT NULL REFERENCES comp_days(id) ON DELETE CASCADE,  -- its event says who is going
    direction      TEXT NOT NULL DEFAULT 'both' CHECK (direction IN ('both', 'there', 'back')),
    date           TEXT NOT NULL DEFAULT '',      -- YYYY-MM-DD, blank: the same as the day
    departs        TEXT NOT NULL DEFAULT '',      -- HH:MM, blank: the same as the day
    meet_at        TEXT NOT NULL DEFAULT '',
    created_by     INTEGER REFERENCES members(id) ON DELETE SET NULL,
    created_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS comp_trips_competition ON comp_trips (competition_id);
CREATE TABLE IF NOT EXISTS comp_cars (
    id         INTEGER PRIMARY KEY,
    trip_id    INTEGER NOT NULL REFERENCES comp_trips(id) ON DELETE CASCADE,
    driver_id  INTEGER NOT NULL REFERENCES members(id) ON DELETE CASCADE,
    seats      INTEGER NOT NULL CHECK (seats > 0),  -- for riders, not counting the driver
    leaves_at  TEXT NOT NULL DEFAULT '',          -- HH:MM, blank: the same as the trip
    pickup     TEXT NOT NULL DEFAULT '',
    gear       TEXT NOT NULL DEFAULT '',
    notes      TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE (trip_id, driver_id)
);
CREATE TABLE IF NOT EXISTS comp_riders (          -- one row per person per trip, so nobody can be in two cars
    trip_id   INTEGER NOT NULL REFERENCES comp_trips(id) ON DELETE CASCADE,
    member_id INTEGER NOT NULL REFERENCES members(id) ON DELETE CASCADE,
    car_id    INTEGER REFERENCES comp_cars(id) ON DELETE SET NULL,
    own_ride  INTEGER NOT NULL DEFAULT 0,         -- no car and no own ride: they lost their seat
    joined_at TEXT NOT NULL,
    PRIMARY KEY (trip_id, member_id)
);
CREATE INDEX IF NOT EXISTS comp_riders_car ON comp_riders (car_id);
CREATE TABLE IF NOT EXISTS comp_rooms (           -- hotel rooms, overnight competitions only
    id             INTEGER PRIMARY KEY,
    competition_id INTEGER NOT NULL REFERENCES comp_competitions(id) ON DELETE CASCADE,
    name           TEXT NOT NULL,
    capacity       INTEGER NOT NULL CHECK (capacity > 0),
    notes          TEXT NOT NULL DEFAULT '',
    created_by     INTEGER REFERENCES members(id) ON DELETE SET NULL,
    created_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS comp_rooms_competition ON comp_rooms (competition_id);
CREATE TABLE IF NOT EXISTS comp_room_people (     -- one row per person, so nobody can be in two rooms
    competition_id INTEGER NOT NULL REFERENCES comp_competitions(id) ON DELETE CASCADE,
    member_id      INTEGER NOT NULL REFERENCES members(id) ON DELETE CASCADE,
    room_id        INTEGER REFERENCES comp_rooms(id) ON DELETE CASCADE,  -- NULL: staying elsewhere
    PRIMARY KEY (competition_id, member_id)
);
CREATE INDEX IF NOT EXISTS comp_room_people_room ON comp_room_people (room_id);
CREATE TABLE IF NOT EXISTS comp_pack_template (   -- the standard packing list
    id       INTEGER PRIMARY KEY,
    name     TEXT NOT NULL,
    quantity INTEGER NOT NULL DEFAULT 1,
    bin      TEXT NOT NULL DEFAULT '',
    notes    TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS comp_pack_items (      -- one competition's own list
    id             INTEGER PRIMARY KEY,
    competition_id INTEGER NOT NULL REFERENCES comp_competitions(id) ON DELETE CASCADE,
    name           TEXT NOT NULL,
    quantity       INTEGER NOT NULL DEFAULT 1,
    bin            TEXT NOT NULL DEFAULT '',
    notes          TEXT NOT NULL DEFAULT '',
    owner_id       INTEGER REFERENCES members(id) ON DELETE SET NULL,  -- who packs it
    packed_by      INTEGER REFERENCES members(id) ON DELETE SET NULL,
    packed_at      TEXT,                          -- NULL: not packed
    home           TEXT NOT NULL DEFAULT '' CHECK (home IN ('', 'home', 'used', 'lost')),
    home_by        INTEGER REFERENCES members(id) ON DELETE SET NULL,
    home_at        TEXT,
    stock_item_id  INTEGER REFERENCES comp_items(id) ON DELETE SET NULL,  -- used or lost: what it was taken off
    stock_taken    INTEGER NOT NULL DEFAULT 0     -- and how many, so undo can put them back
);
CREATE INDEX IF NOT EXISTS comp_pack_items_competition ON comp_pack_items (competition_id);
CREATE TABLE IF NOT EXISTS comp_items (           -- inventory
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL,
    category   TEXT NOT NULL DEFAULT '',
    subteam    TEXT NOT NULL DEFAULT '',          -- blank: whole team
    quantity   INTEGER NOT NULL DEFAULT 0 CHECK (quantity >= 0),  -- only inventory._change() touches this
    unit       TEXT NOT NULL DEFAULT '',
    location   TEXT NOT NULL DEFAULT '',
    low_at     INTEGER,                           -- running low at or below this; NULL: never
    link       TEXT NOT NULL DEFAULT '',
    notes      TEXT NOT NULL DEFAULT '',
    created_by INTEGER REFERENCES members(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS comp_stock_log (       -- every change to a quantity
    id        INTEGER PRIMARY KEY,
    item_id   INTEGER NOT NULL REFERENCES comp_items(id) ON DELETE CASCADE,
    change    INTEGER NOT NULL,
    quantity  INTEGER NOT NULL,                   -- how many there were afterwards
    reason    TEXT NOT NULL,                      -- see inventory.REASONS
    note      TEXT NOT NULL DEFAULT '',
    member_id INTEGER REFERENCES members(id) ON DELETE SET NULL,
    at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS comp_stock_log_item ON comp_stock_log (item_id, id);
CREATE TABLE IF NOT EXISTS comp_orders (
    id               INTEGER PRIMARY KEY,
    item_id          INTEGER REFERENCES comp_items(id) ON DELETE SET NULL,  -- NULL: not in the inventory yet
    name             TEXT NOT NULL,
    subteam          TEXT NOT NULL DEFAULT '',
    quantity         INTEGER NOT NULL CHECK (quantity > 0),
    link             TEXT NOT NULL DEFAULT '',
    notes            TEXT NOT NULL DEFAULT '',
    status           TEXT NOT NULL DEFAULT 'needed' CHECK (status IN ('needed', 'ordered', 'arrived')),
    expected_on      TEXT NOT NULL DEFAULT '',    -- YYYY-MM-DD
    requested_by     INTEGER REFERENCES members(id) ON DELETE SET NULL,
    requested_at     TEXT NOT NULL,
    ordered_by       INTEGER REFERENCES members(id) ON DELETE SET NULL,
    ordered_at       TEXT,
    arrived_quantity INTEGER,
    arrived_by       INTEGER REFERENCES members(id) ON DELETE SET NULL,
    arrived_at       TEXT
);
CREATE INDEX IF NOT EXISTS comp_orders_item ON comp_orders (item_id);
CREATE TABLE IF NOT EXISTS comp_matches (         -- see matches.py for how the two kinds of columns fit together
    id             INTEGER PRIMARY KEY,
    competition_id INTEGER NOT NULL REFERENCES comp_competitions(id) ON DELETE CASCADE,
    level          TEXT NOT NULL,                 -- pm, qm, ef, qf, sf (playoffs) or f, as on The Blue Alliance
    set_number     INTEGER NOT NULL,
    number         INTEGER NOT NULL,
    event_key      TEXT NOT NULL DEFAULT '',      -- The Blue Alliance event the next columns came from; blank: it isn't there
    key            TEXT,
    red            TEXT NOT NULL DEFAULT '',      -- team numbers, comma-separated
    blue           TEXT NOT NULL DEFAULT '',
    scheduled_at   TEXT,                          -- YYYY-MM-DDTHH:MM team time, like the next two
    predicted_at   TEXT,
    actual_at      TEXT,
    red_score      INTEGER,                       -- NULL: not played
    blue_score     INTEGER,
    winner         TEXT NOT NULL DEFAULT '',
    typed          TEXT NOT NULL DEFAULT '{}',    -- what people typed, as JSON. Wins over the columns above; updates never touch it
    by_hand        INTEGER NOT NULL DEFAULT 0,    -- someone added this match here
    UNIQUE (competition_id, level, set_number, number)
);
CREATE TABLE IF NOT EXISTS comp_teams (
    competition_id INTEGER NOT NULL REFERENCES comp_competitions(id) ON DELETE CASCADE,
    team           TEXT NOT NULL,                 -- 6962, or 6962B at some off-season events
    event_key      TEXT NOT NULL DEFAULT '',
    name           TEXT NOT NULL DEFAULT '',
    city           TEXT NOT NULL DEFAULT '',
    rank           INTEGER,
    wins           INTEGER,
    losses         INTEGER,
    ties           INTEGER,
    typed_name     TEXT NOT NULL DEFAULT '',
    by_hand        INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (competition_id, team)
);
CREATE TABLE IF NOT EXISTS comp_tba (             -- when each competition was last updated. Times are Unix seconds
    competition_id INTEGER PRIMARY KEY REFERENCES comp_competitions(id) ON DELETE CASCADE,
    event_key      TEXT NOT NULL,
    tried_at       INTEGER NOT NULL DEFAULT 0,
    done_at        INTEGER NOT NULL DEFAULT 0,
    ok_at          INTEGER NOT NULL DEFAULT 0,
    error          TEXT NOT NULL DEFAULT '',
    etags          TEXT NOT NULL DEFAULT '{}'     -- so The Blue Alliance only sends what changed
);
"""


def create(m):
    conn = m.connect()
    conn.executescript(SCHEMA)
    if "load_in_at" in [r[1] for r in conn.execute("PRAGMA table_info(comp_competitions)")]:
        conn.execute("ALTER TABLE comp_competitions DROP COLUMN load_in_at")  # load-in is one of the days now
    if "type" not in [r[1] for r in conn.execute("PRAGMA table_info(comp_days)")]:
        conn.execute("ALTER TABLE comp_days ADD COLUMN type TEXT NOT NULL DEFAULT 'match'")
        # Until now only load-in could be leadership only.
        conn.execute("UPDATE comp_days SET type = 'load_in' WHERE event_id IN (SELECT id FROM events WHERE audience = 'leadership')")
    if "stock_taken" not in [r[1] for r in conn.execute("PRAGMA table_info(comp_pack_items)")]:
        conn.execute("ALTER TABLE comp_pack_items ADD COLUMN stock_item_id INTEGER REFERENCES comp_items(id) ON DELETE SET NULL")
        conn.execute("ALTER TABLE comp_pack_items ADD COLUMN stock_taken INTEGER NOT NULL DEFAULT 0")
    conn.commit()
    conn.close()
