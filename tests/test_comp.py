"""Comp tests. Run them all: python -m unittest discover -s tests -t .
They use a throwaway database with made-up people, never the real one."""
import os
import tempfile
import time
import unittest
from datetime import timedelta

_dir = tempfile.mkdtemp()
os.environ.update(DB_PATH=os.path.join(_dir, "test.db"), SEED_DIR=_dir, CAPTAIN_EMAILS="", SMTP_HOST="",
                  SECRET_KEY="test", GOOGLE_CLIENT_ID="", GOOGLE_CLIENT_SECRET="")

import app as A  # noqa: E402

PEOPLE = {"member": "", "other": "", "leadership": "leadership", "lead": "lead", "mentor": "mentor", "captain": "captain"}
EDITORS = {"leadership", "lead", "captain"}


class CompTest(unittest.TestCase):
    def setUp(self):
        self.c = A.connect()
        for t in ("comp_tba", "comp_matches", "comp_teams", "comp_stock_log", "comp_orders", "comp_items", "comp_pack_items", "comp_pack_template", "comp_room_people", "comp_rooms", "comp_riders", "comp_cars", "comp_trips", "comp_pit_shifts", "comp_days", "comp_competitions", "events", "members"):
            self.c.execute(f"DELETE FROM {t}")
        self.ids = {}
        for name, roles in PEOPLE.items():
            self.ids[name] = self.c.execute("INSERT INTO members (name, email, subteam, roles) VALUES (?, ?, 'Build', ?)",
                                            (f"Test {name}", f"{name}@test.invalid", roles)).lastrowid
            self.c.execute("INSERT INTO api_tokens (member_id, token_hash, created_at) VALUES (?, ?, ?)",
                           (self.ids[name], A.hash_token(name), A.now()))
            self.session(name)
        self.c.commit()

    def tearDown(self):
        self.c.close()

    # helpers
    def session(self, name):
        """Lets web() sign in as them."""
        self.c.execute("INSERT INTO sessions (id_hash, member_id, expires_at) VALUES (?, ?, ?)",
                       (A.hash_token("sid-" + name), self.ids[name], int(time.time()) + 3600))

    def event(self, days, kind="competition", audience="all", title="Test Regional"):
        d = (A.today() + timedelta(days=days)).isoformat()
        i = self.c.execute("INSERT INTO events (title, kind, starts_at, ends_at, audience) VALUES (?, ?, ?, ?, ?)",
                           (title, kind, d + "T08:00", d + "T18:00", audience)).lastrowid
        self.c.commit()
        return i, d

    def web(self, who, view=None):
        cl = A.app.test_client()
        if who:
            with cl.session_transaction() as s:
                s["sid"] = "sid-" + who
                if view:
                    s["view"] = view
        return cl

    def api(self, who, method, path, body=None):
        return A.app.test_client().open("/api/comp" + path, method=method, json=body,
                                        headers={"Authorization": f"Bearer {who}"})

    def day(self, offset, **extra):
        return {"date": (A.today() + timedelta(days=offset)).isoformat(), "starts": "08:00", "ends": "18:00", **extra}

    def make(self, *offsets, **extra):
        """Returns (competition, [(event id, date)])."""
        self.n = getattr(self, "n", 0) + 1
        r = self.api("captain", "POST", "/competitions", {"name": f"Test Regional {self.n}",
                                                          "days": [self.day(o) for o in offsets], **extra})
        self.assertEqual(r.status_code, 200, r.json)
        return r.json, [(d["event"]["id"], d["date"]) for d in r.json["days"]]

    def form(self, *days, **extra):
        rows = [{"event_id": "", "type": "match", "departs": "", **d} for d in days]
        return {"name": "Form Regional", **{k: [r[k] for r in rows] for k in ("event_id", "type", "date", "starts", "ends", "departs")}, **extra}

    def one(self, sql, *args):
        return self.c.execute(sql, args).fetchone()

    def count(self, table):
        return self.c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    # ---- permissions
    def test_signed_out(self):
        for p in ("/comp", "/comp/1", "/comp/new"):
            self.assertIn("/login", self.web(None).get(p).headers.get("Location", ""), p)
        self.assertEqual(self.api("wrong", "GET", "/current").status_code, 401)

    def test_everyone_can_view(self):
        comp, _ = self.make(3, 4)
        for who in PEOPLE:
            for p in ("/comp", f"/comp/{comp['id']}"):
                self.assertEqual(self.web(who).get(p).status_code, 200)
            self.assertEqual(self.api(who, "GET", "/current").json["competition"]["id"], comp["id"])

    def test_who_can_edit(self):
        for who in PEOPLE:
            ok = who in EDITORS
            comp, _ = self.make(3)
            w = self.web(who)
            self.assertEqual(w.get("/comp/new").status_code, 200 if ok else 403, who)
            self.assertEqual(w.get(f"/comp/{comp['id']}/edit").status_code, 200 if ok else 403, who)
            self.assertEqual(w.post("/comp/new", data=self.form(self.day(5), name=f"By {who}")).status_code, 302 if ok else 403, who)
            self.assertEqual(w.post(f"/comp/{comp['id']}/pit", data={}).status_code, 302 if ok else 403, who)
            self.assertEqual(self.api(who, "PATCH", f"/competitions/{comp['id']}", {"venue": "X"}).status_code,
                             200 if ok else 403, who)
            self.assertEqual(self.api(who, "POST", "/competitions", {"name": f"Api {who}", "days": [self.day(6)]}).status_code,
                             200 if ok else 403, who)
            home = w.get(f"/comp/{comp['id']}").get_data(as_text=True)
            self.assertEqual("+ New competition" in home, ok, who)

    def test_only_captains_delete(self):
        for who in PEOPLE:
            for how in ("web", "api"):
                comp, _ = self.make(3)
                r = self.web(who).post(f"/comp/{comp['id']}/delete") if how == "web" else \
                    self.api(who, "DELETE", f"/competitions/{comp['id']}")
                gone = self.c.execute("SELECT 1 FROM comp_competitions WHERE id = ?", (comp["id"],)).fetchone() is None
                self.assertEqual(gone, who == "captain", (who, how, r.status_code))

    def test_view_as(self):
        comp, evs = self.make(3)
        lead_view = self.web("captain", f"lead:{self.ids['lead']}")
        self.assertEqual(lead_view.get("/comp").status_code, 200)
        day = evs[0][1]
        lead_view.post(f"/comp/{comp['id']}/pit",
                       data={"member_id": self.ids["lead"], "day": day, "start": "09:00", "end": "10:00"})
        lead_view.post(f"/comp/{comp['id']}/edit", data=self.form(self.day(3, event_id=evs[0][0]), venue="Changed"))
        self.assertEqual(self.count("comp_pit_shifts"), 0)
        self.assertEqual(self.c.execute("SELECT venue FROM comp_competitions").fetchone()[0], "")
        as_member = self.web("captain", "member")
        self.assertEqual(as_member.get("/comp/new").status_code, 403)
        self.assertNotIn("+ New competition", as_member.get("/comp").get_data(as_text=True))

    # ---- choosing and linking
    def test_current_then_next_then_latest(self):
        def current():
            return self.api("member", "GET", "/current").json["competition"]
        self.assertIsNone(current())
        self.assertIn("No competitions yet", self.web("member").get("/comp").get_data(as_text=True))
        self.make(-30)
        old, _ = self.make(-20)
        self.assertEqual((current()["id"], current()["status"]), (old["id"], "past"))
        self.make(40)
        soon, _ = self.make(10)
        self.assertEqual(current()["id"], soon["id"])
        now, _ = self.make(-1, 1)  # between two days still counts as on
        self.assertEqual((current()["id"], current()["status"]), (now["id"], "now"))

    def test_days_become_events(self):
        thursday = next(i for i in range(1, 8) if (A.today() + timedelta(days=i)).weekday() == 3)
        self.c.execute("INSERT INTO recurring_excuses (member_id, weekdays, starts_on, reason, created_at) VALUES (?, '3', ?, 'Sick', 'x')",
                       (self.ids["other"], A.today().isoformat()))
        self.c.commit()
        r = self.web("lead").post("/comp/new", data=self.form(self.day(thursday, departs="06:30"), self.day(thursday + 1, ends=""),
                                                              venue="Test Arena", notes="Bring lunch"))
        self.assertEqual(r.status_code, 302)
        rows = [dict(e) for e in self.c.execute("SELECT * FROM events ORDER BY starts_at")]
        self.assertEqual([(e["title"], e["kind"], e["audience"], e["location"], e["description"]) for e in rows],
                         [("Form Regional", "competition", "all", "Test Arena", t + "Full details are on the Comp page.")
                          for t in ("Leave at 6:30 AM. ", "")])
        r = self.web("member").get(f"/comp/event/{rows[0]['id']}")
        self.assertIn("/comp/", r.headers["Location"])
        self.assertIn("Bring lunch", self.web("member").get(r.headers["Location"]).get_data(as_text=True))
        self.assertEqual((rows[0]["starts_at"][10:], rows[0]["ends_at"][10:], rows[1]["ends_at"]), ("T08:00", "T18:00", None))
        self.assertEqual(self.web("member").get("/").get_data(as_text=True).count(">Form Regional</a>"), 2)
        # a recurring excuse covers the new day, like any new event
        self.assertEqual([x[0] for x in self.c.execute("SELECT event_id FROM rsvps")], [rows[0]["id"]])
        self.c.execute("DELETE FROM recurring_excuses")
        self.c.commit()

    def test_usual_weekend(self):
        page = self.web("lead").get("/comp/new").get_data(as_text=True)
        self.assertEqual((page.count('class="comp-dayrow"'), page.count('value="load_in" selected')), (3, 1))
        self.web("lead").post("/comp/new", data=self.form(self.day(3, type="load_in", starts="15:15"), self.day(4), self.day(5)))
        self.assertEqual([tuple(e) for e in self.c.execute("SELECT title, audience FROM events ORDER BY starts_at")],
                         [("Form Regional: load-in & practice", "leadership"), ("Form Regional", "all"), ("Form Regional", "all")])
        for who in PEOPLE:  # load-in is only for leadership, on the dashboard and on Comp
            sees = who in EDITORS
            self.assertEqual("load-in &amp; practice</a>" in self.web(who).get("/").get_data(as_text=True), sees, who)
            page = self.web(who).get("/comp").get_data(as_text=True)
            self.assertEqual("3:15 PM" in page, sees, who)
            self.assertEqual((page.count("For <strong>leadership only"), page.count("For <strong>everyone")), (1, 2), who)
            days = self.api(who, "GET", "/current").json["competition"]["days"]
            self.assertEqual([d["type"] for d in days], ["load_in", "match", "match"])
            self.assertEqual(days[0]["event"] is not None, sees)

    def test_who_each_day_is_for(self):
        lead = self.web("lead")
        lead.post("/comp/new", data=self.form(self.day(3, type="load_in"), self.day(4), self.day(5), audience=["all", "leadership", ""]))
        have = lambda: [tuple(r) for r in self.c.execute(
            "SELECT d.type, e.audience FROM comp_days d JOIN events e ON e.id = d.event_id ORDER BY e.starts_at")]
        chosen = [("load_in", "all"), ("match", "leadership"), ("match", "all")]
        self.assertEqual(have(), chosen)
        comp = self.api("captain", "GET", "/current").json["competition"]
        self.assertEqual([d["audience"] for d in comp["days"]], ["all", "leadership", "all"])
        self.assertIsNone(self.api("member", "GET", "/current").json["competition"]["days"][1]["event"])
        self.assertIn('value="leadership" selected', lead.get(f"/comp/{comp['id']}/edit").get_data(as_text=True))
        self.api("captain", "PATCH", f"/competitions/{comp['id']}", {"venue": "Gym"})  # other changes keep it
        self.assertEqual(have(), chosen)
        bad = self.api("captain", "POST", "/competitions", {"name": "Bad", "days": [self.day(9, audience="parents")]})
        self.assertEqual(bad.status_code, 400)

    def test_double_save_makes_one(self):
        w = self.web("captain")
        w.post("/comp/new", data=self.form(self.day(3)))
        w.post("/comp/new", data=self.form(self.day(3)))
        self.assertEqual((self.count("comp_competitions"), self.count("events")), (1, 1))

    def test_editing_keeps_plans(self):
        comp, evs = self.make(3, 4)
        self.api_plan("member", evs[0][0])
        w = self.web("captain")
        r = w.post(f"/comp/{comp['id']}/edit", data=self.form(self.day(5, event_id=evs[0][0], starts="07:00"),
                                                              self.day(4, event_id=evs[1][0]), self.day(6), name="Renamed"))
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.count("events"), 3)
        self.assertEqual({t[0] for t in self.c.execute("SELECT title FROM events")}, {"Renamed"})
        self.assertEqual(self.one("SELECT starts_at FROM events WHERE id = ?", evs[0][0])[0], self.day(5)["date"] + "T07:00")
        self.assertEqual(self.one("SELECT response FROM rsvps WHERE event_id = ?", evs[0][0])[0], "not_coming")
        self.api("lead", "PATCH", f"/competitions/{comp['id']}", {"venue": "Only this"})  # other fields and days stay
        self.assertEqual((self.count("events"), self.count("rsvps")), (3, 1))

    def api_plan(self, who, event_id):
        A.app.test_client().put(f"/api/events/{event_id}/rsvp", headers={"Authorization": f"Bearer {who}"},
                                json={"response": "not_coming", "reason": "Sick"})

    def test_removing_days(self):
        comp, evs = self.make(3, 4)
        self.api_plan("member", evs[1][0])  # saying you can't come isn't attendance being taken
        keep = [self.day(3, event_id=evs[0][0])]
        self.assertEqual(self.api("lead", "PATCH", f"/competitions/{comp['id']}", {"days": keep}).status_code, 200)
        self.assertEqual([e[0] for e in self.c.execute("SELECT id FROM events")], [evs[0][0]])
        self.c.execute("INSERT INTO attendance (event_id, member_id, status, verified_by, updated_at) VALUES (?, ?, 'present', ?, 'x')",
                       (evs[0][0], self.ids["member"], self.ids["captain"]))
        self.c.commit()
        r = self.api("captain", "PATCH", f"/competitions/{comp['id']}", {"name": "No", "days": [self.day(9)]})
        self.assertEqual(r.status_code, 400)
        self.assertEqual((self.count("events"), self.count("attendance")), (1, 1))
        self.assertNotEqual(self.one("SELECT name FROM comp_competitions")[0], "No")

    def test_cannot_take_over_other_events(self):
        meeting, _ = self.event(3, kind="meeting", title="Leave me alone")
        comp, _ = self.make(5)
        _, other = self.make(6)
        for i in (meeting, other[0][0], 99999, "x"):
            for path, method in (("/competitions", "POST"), (f"/competitions/{comp['id']}", "PATCH")):
                self.assertEqual(self.api("captain", method, path, {"name": "Z", "days": [self.day(8, event_id=i)]}).status_code, 400)
        self.assertEqual(self.one("SELECT title FROM events WHERE id = ?", meeting)[0], "Leave me alone")
        self.assertEqual(self.count("events"), 3)

    def test_checks_and_keeps_typing(self):
        ok = self.day(3)
        for bad in ({"tba_event_key": "casj"}, {"travel": "fly"}, {"days": [{**ok, "type": "party"}]},
                    {"travel": "overnight", "leave_at": "soon"}, {"travel": "overnight", "leave_at": "2027-03-05"},
                    {"days": [self.day(3, type="load_in"), self.day(4, type="load_in")]}, {"name": " "},
                    {"travel": "overnight", "leave_at": "2027-03-05T10:00", "return_at": "2027-03-04T10:00"},
                    {"days": []}, {"days": "x"}, {"days": [1]}, {"days": [{}]}, {"days": [{**ok, "departs": "25:00"}]},
                    {"days": [{**ok, "starts": ""}]}, {"days": [{**ok, "ends": "07:00"}]}, {"days": [ok, ok]}):
            r = self.api("captain", "POST", "/competitions", {"name": "Bad", "days": [ok], **bad})
            self.assertEqual(r.status_code, 400, bad)
        r = self.web("captain").post("/comp/new", data=self.form(self.day(3, departs="06:15"), self.day(4),
                                                                venue="Kept <b>venue</b>", tba_event_key="nope"))
        page = r.get_data(as_text=True)
        self.assertEqual(r.status_code, 400)
        self.assertIn("Kept &lt;b&gt;venue&lt;/b&gt;", page)
        self.assertIn('value="06:15"', page)
        self.assertEqual(page.count('class="comp-dayrow"'), 2)
        self.assertEqual((self.count("comp_competitions"), self.count("events")), (0, 0))

    def test_tba_key_used_once(self):
        a, _ = self.make(3, tba_event_key="2027CASJ")
        self.assertEqual(a["tba_event_key"], "2027casj")
        self.assertEqual(self.api("captain", "POST", "/competitions", {"name": "B", "days": [self.day(4)],
                                                                      "tba_event_key": "2027casj"}).status_code, 400)
        self.assertEqual(self.count("events"), 1)
        self.assertEqual(self.api("captain", "PATCH", f"/competitions/{a['id']}", {"venue": "V"}).status_code, 200)

    def test_travel(self):
        comp, evs = self.make(3, 4, travel="overnight", leave_at="2027-03-04T15:00", return_at="2027-03-07T19:00")
        page = self.web("member").get("/comp").get_data(as_text=True)
        self.assertIn("Stay overnight", page)
        self.assertIn("Leave home", page)
        r = self.api("lead", "PATCH", f"/competitions/{comp['id']}", {
            "travel": "daily", "days": [self.day(3, event_id=evs[0][0], departs="06:30"), self.day(4, event_id=evs[1][0])]})
        self.assertEqual((r.json["leave_at"], r.json["return_at"]), (None, None))
        page = self.web("member").get("/comp").get_data(as_text=True)
        self.assertIn("Leave at 6:30 AM", page)
        self.assertNotIn("Leave home", page)

    # ---- the rest of the app is untouched
    def test_other_events_not_changed(self):
        i, _ = self.event(3, kind="build meeting")
        self.api_plan("member", i)
        def existing():
            return [[tuple(r) for r in self.c.execute(f"SELECT * FROM {t}")] for t in ("events", "rsvps", "attendance", "members")]
        before = existing()
        comp, _ = self.make(3, 4)
        self.api("captain", "PATCH", f"/competitions/{comp['id']}", {"name": "M"})
        self.api("captain", "DELETE", f"/competitions/{comp['id']}")
        self.assertEqual(existing(), before)  # its own events are gone, everything else is as it was

    def test_which_events_are_edited_on_comp(self):
        import comp as C
        meeting, _ = self.event(3, kind="meeting")
        comp, evs = self.make(5)
        with A.app.test_request_context():
            self.assertEqual(C.edit_url(evs[0][0]), f"/comp/{comp['id']}/edit")
            self.assertIsNone(C.edit_url(meeting))

    def test_competitions_only_added_on_comp(self):
        cap = self.web("captain")
        page = cap.get("/events/new").get_data(as_text=True)
        self.assertNotIn('value="competition"', page)
        self.assertIn('value="workshop"', page)
        form = {"title": "Test event", "kind": "competition", "starts_at": self.day(4)["date"] + "T08:00", "audience": "all"}
        cap.post("/events/new", data=form)
        self.assertEqual(self.count("events"), 0)
        cap.post("/events/new", data={**form, "kind": "workshop"})
        self.assertEqual(self.count("events"), 1)

    def test_competition_events_edit_and_link_to_comp(self):
        comp, evs = self.make(5)
        meeting, _ = self.event(3, kind="meeting")
        cap = self.web("captain")
        r = cap.get(f"/events/{evs[0][0]}/edit")
        self.assertEqual((r.status_code, r.location), (302, f"/comp/{comp['id']}/edit"))
        self.assertEqual(cap.get(f"/events/{meeting}/edit").status_code, 200)
        link = "Open on the Comp page"
        self.assertIn(link, self.web("member").get(f"/events/{evs[0][0]}").get_data(as_text=True))
        self.assertNotIn(link, self.web("member").get(f"/events/{meeting}").get_data(as_text=True))

    def test_student_mentor_and_mentor_labels(self):
        self.c.execute("UPDATE members SET grade = '12' WHERE id = ?", (self.ids["mentor"],))
        self.c.execute("INSERT INTO members (name, email, subteam, roles) VALUES ('Test adult', 'adult@test.invalid', '', 'mentor')")
        self.c.commit()
        student = self.one("SELECT * FROM members WHERE id = ?", self.ids["mentor"])
        adult = self.one("SELECT * FROM members WHERE name = 'Test adult'")
        self.assertEqual((A.standing(student), A.standing(adult)), ("Student Mentor", "Mentor"))
        for who, path in (("member", "/people"), ("lead", "/roster")):
            page = self.web(who).get(path).get_data(as_text=True)
            self.assertIn(">student mentor</span>", page, path)
            self.assertIn(">mentor</span>", page, path)

    def test_deleting_a_linked_event_still_works(self):
        comp, evs = self.make(3, 4)
        self.assertEqual(self.web("captain").post(f"/events/{evs[0][0]}/delete").status_code, 302)
        self.assertEqual(self.count("events"), 1)
        got = self.api("member", "GET", f"/competitions/{comp['id']}").json
        self.assertEqual([d["event_missing"] for d in got["days"]], [True, False])
        self.assertEqual(got["days"][0]["date"], evs[0][1])
        self.assertIn("was deleted", self.web("captain").get("/comp").get_data(as_text=True))
        self.assertNotIn("was deleted", self.web("member").get("/comp").get_data(as_text=True))
        self.web("captain").post(f"/events/{evs[1][0]}/delete")  # none left
        self.assertEqual(self.web("member").get("/comp").status_code, 200)

    def test_removing_a_member_still_works(self):
        comp, evs = self.make(3)
        day = evs[0][1]
        self.api("lead", "PATCH", f"/competitions/{comp['id']}", {"venue": "V"})
        self.api("captain", "POST", f"/competitions/{comp['id']}/pit-shifts",
                 {"member_id": self.ids["lead"], "starts_at": f"{day}T09:00", "ends_at": f"{day}T10:00"})
        self.assertEqual(self.web("captain").post(f"/roster/{self.ids['lead']}/delete").status_code, 302)
        self.assertEqual(self.count("members"), len(PEOPLE) - 1)
        self.assertEqual((self.count("comp_pit_shifts"), self.count("comp_competitions")), (0, 1))
        self.assertEqual(self.web("member").get("/comp").status_code, 200)

    def test_event_made_leadership_only_is_hidden(self):
        _, evs = self.make(3)
        self.c.execute("UPDATE events SET audience = 'leadership', title = 'Secret' WHERE id = ?", (evs[0][0],))
        self.c.commit()
        self.assertIsNone(self.api("member", "GET", "/current").json["competition"]["days"][0]["event"])
        self.assertNotIn(f"/events/{evs[0][0]}", self.web("member").get("/comp").get_data(as_text=True))

    # ---- pit contact
    def test_pit_rules(self):
        comp, evs = self.make(3, days=[self.day(2, type="load_in"), self.day(3)])
        load_in, day = evs[0][1], evs[1][1]
        def add(who, a, b, d=day):
            return self.api("lead", "POST", f"/competitions/{comp['id']}/pit-shifts",
                            {"member_id": self.ids[who], "starts_at": f"{d}T{a}", "ends_at": f"{d}T{b}"}).status_code
        for who in PEOPLE:
            self.assertEqual(add(who, "09:00", "10:00"), 200 if who in EDITORS else 400, who)  # overlapping people is fine
        self.assertEqual(add("lead", "09:30", "10:30"), 400)  # same person twice
        self.assertEqual(add("lead", "10:00", "11:00"), 200)  # back to back
        self.assertEqual(add("lead", "13:00", "12:00"), 400)
        self.assertEqual(add("lead", "16:00", "17:00", load_in), 200)
        self.assertEqual(add("lead", "16:00", "17:00", "2020-01-01"), 400)
        self.assertEqual(add("lead", "", ""), 400)

    def test_pit_now_and_my_jobs(self):
        comp, evs = self.make(0)
        day = evs[0][1]
        page = self.web("lead").get("/comp").get_data(as_text=True)
        self.assertIn("anyone in leadership", page)
        self.assertIn("Nothing for you right now", page)
        self.api("captain", "POST", f"/competitions/{comp['id']}/pit-shifts",
                 {"member_id": self.ids["lead"], "starts_at": f"{day}T00:00", "ends_at": f"{day}T23:59"})
        page = self.web("member").get("/comp").get_data(as_text=True)
        self.assertIn("Find <strong>Test lead</strong>", page)
        self.assertIn("Nothing for you right now", page)
        self.assertNotIn("Remove", page)
        self.assertNotIn("Nothing for you right now", self.web("lead").get("/comp").get_data(as_text=True))
        shift = self.c.execute("SELECT id FROM comp_pit_shifts").fetchone()[0]
        self.assertEqual(self.web("member").post(f"/comp/pit/{shift}/delete").status_code, 403)
        self.assertEqual(self.api("mentor", "DELETE", f"/pit-shifts/{shift}").status_code, 403)
        self.assertEqual(self.api("lead", "DELETE", f"/pit-shifts/{shift}").status_code, 200)

    # ---- carpool
    def adult(self, name="Test adult"):
        i = self.c.execute("INSERT INTO members (name, email, roles) VALUES (?, ?, 'mentor')", (name, name.replace(" ", ".") + "@test.invalid")).lastrowid
        self.c.execute("INSERT INTO api_tokens (member_id, token_hash, created_at) VALUES (?, ?, ?)", (i, A.hash_token(name), A.now()))
        self.ids[name] = i
        self.session(name)
        self.c.commit()
        return i

    def trip(self, seats=2, type="match", **car):
        """(comp, trip as a captain sees it, car id) with one adult driving"""
        self.c.execute("UPDATE members SET grade = 12 WHERE id = ?", (self.ids["mentor"],))
        self.c.commit()
        if "Test adult" not in self.ids:
            self.adult()
        comp, _ = self.make(3, days=[self.day(3, type=type, departs="06:45")])
        day = self.api("captain", "GET", f"/competitions/{comp['id']}/trips").json["days"][0]["id"]
        r = self.api("captain", "POST", f"/competitions/{comp['id']}/trips", {"day_id": day, "meet_at": "SECRET LOT"})
        self.assertEqual(r.status_code, 200, r.json)
        r = self.api("Test adult", "POST", f"/trips/{r.json['id']}/cars", {"seats": seats, "pickup": "SECRET CORNER", **car})
        self.assertEqual(r.status_code, 200, r.json)
        return comp, r.json, r.json["cars"][0]["id"]

    def take(self, who, trip, car):
        return self.api(who, "PUT", f"/trips/{trip['id']}/my-ride", {"car_id": car})

    def see(self, trip, who="captain"):
        found = self.api(who, "GET", f"/competitions/{trip['competition_id']}/trips").json
        return next((t for t in found["trips"] if t["id"] == trip["id"]), None), [a["text"] for a in found["needs_attention"]]

    def test_carpool_who_can_drive(self):
        comp, trip, _ = self.trip()
        self.adult("Test adult2")
        for who in [*PEOPLE, "Test adult2"]:  # the mentor here is a 12th grader
            ok = who == "Test adult2"
            r = self.api(who, "POST", f"/trips/{trip['id']}/cars", {"seats": 3})
            self.assertEqual(r.status_code, 200 if ok else 400 if who == "captain" else 403, who)
            self.web(who).post(f"/comp/trips/{trip['id']}/cars", data={"seats": "3"})
            self.assertEqual(self.count("comp_cars"), 2 if ok else 1, who)
        for pid, code in ((self.ids["mentor"], 400), (self.ids["Test adult2"], 400), (self.adult("Test adult3"), 200)):
            self.assertEqual(self.api("captain", "POST", f"/trips/{trip['id']}/cars", {"seats": 3, "driver_id": pid}).status_code, code)

    def test_carpool_permissions(self):
        comp, trip, car = self.trip()
        self.adult("Test adult2")
        day = {"day_id": trip["day_id"], "direction": "back"}
        for who in (*PEOPLE, "Test adult2"):
            w, boss = self.web(who), who == "captain"
            self.assertEqual(w.post(f"/comp/{comp['id']}/trips", data=day).status_code, 302 if boss else 403, who)
            self.assertEqual(w.post(f"/comp/trips/{trip['id']}", data={**day, "direction": "both"}).status_code, 302 if boss else 403, who)
            self.assertEqual(w.post(f"/comp/trips/{trip['id']}/assign", data={"member_id": self.ids["other"], "to": "none"}).status_code, 302 if boss else 403)
            self.assertEqual(w.get(f"/comp/trips/{trip['id']}/print").status_code, 200 if boss else 403, who)
            self.assertEqual(self.api(who, "PUT", f"/trips/{trip['id']}/riders/{self.ids['other']}", {}).status_code, 200 if boss else 403)
            self.assertEqual(self.api(who, "PATCH", f"/cars/{car}", {"seats": 2}).status_code, 200 if boss else 403, who)
            if not boss:
                w.post(f"/comp/cars/{car}/delete")
                self.assertEqual(self.api(who, "DELETE", f"/cars/{car}").status_code, 403)
                self.assertEqual(self.api(who, "DELETE", f"/trips/{trip['id']}").status_code, 403)
                self.assertEqual(w.post(f"/comp/trips/{trip['id']}/delete").status_code, 403)
                self.assertEqual(self.count("comp_cars"), 1, who)
        self.assertEqual(self.web("Test adult").get(f"/comp/trips/{trip['id']}/print").status_code, 200)
        self.assertEqual(self.api("Test adult", "PATCH", f"/cars/{car}", {"seats": 4}).status_code, 200)
        self.assertEqual(self.web(None).get(f"/comp/{comp['id']}/carpool").status_code, 302)
        self.assertEqual(self.web("captain", f"lead:{self.ids['lead']}").post(f"/comp/trips/{trip['id']}/ride", data={"car_id": car}).status_code, 302)
        self.assertEqual(self.count("comp_riders"), 0)  # "view as a lead" is read-only

    def test_carpool_seats(self):
        comp, trip, car = self.trip(seats=1)
        self.adult("Test adult2")
        car2 = next(c["id"] for c in self.api("Test adult2", "POST", f"/trips/{trip['id']}/cars", {"seats": 1}).json["cars"] if c["id"] != car)
        self.assertEqual(self.take("member", trip, car).json["my_ride"], "seat")
        self.assertEqual(self.take("member", trip, car).status_code, 200)  # tapped twice
        self.assertEqual(self.take("other", trip, car).status_code, 400)  # full
        self.assertEqual(self.api("captain", "PUT", f"/trips/{trip['id']}/riders/{self.ids['other']}", {"car_id": car}).status_code, 400)
        self.assertEqual(self.take("member", trip, car2).status_code, 200)  # switching frees the first seat
        self.assertEqual(self.take("other", trip, car).status_code, 200)
        self.assertEqual(self.count("comp_riders"), 2)
        self.assertEqual(self.take("Test adult2", trip, car).status_code, 400)  # driving
        self.web("member").post(f"/comp/trips/{trip['id']}/ride", data={"own": "1"})
        self.assertEqual(self.see(trip, "member")[0]["my_ride"], "own")
        self.web("member").post(f"/comp/trips/{trip['id']}/ride")
        self.assertEqual(self.see(trip, "member")[0]["my_ride"], "needs")

    def test_carpool_simultaneous_claims(self):
        import threading
        comp, trip, car = self.trip(seats=2)
        who = ["member", "other", "leadership", "lead", "mentor", "captain"]
        gate, codes = threading.Barrier(len(who)), []

        def go(w):
            gate.wait()
            codes.append(self.take(w, trip, car).status_code)
        threads = [threading.Thread(target=go, args=(w,)) for w in who]
        [t.start() for t in threads], [t.join() for t in threads]
        self.assertEqual(sorted(codes), [200, 200, 400, 400, 400, 400])
        self.assertEqual(self.count("comp_riders"), 2)

    def test_carpool_lost_seats(self):
        comp, trip, car = self.trip(seats=2)
        self.take("member", trip, car), self.take("other", trip, car)
        self.web("Test adult").post(f"/comp/cars/{car}", data={"seats": "1"})  # last in loses their seat
        self.assertEqual((self.see(trip, "member")[0]["my_ride"], self.see(trip, "other")[0]["my_ride"]), ("seat", "lost"))
        self.assertTrue(any("You lost your seat" in x for x in self.see(trip, "other")[1]))
        self.assertTrue(any("Test other lost their seat" in x for x in self.see(trip)[1]))
        self.assertIn("You lost your seat", self.web("other").get("/comp").get_data(as_text=True))
        self.api("Test adult", "DELETE", f"/cars/{car}")
        self.assertEqual(self.see(trip, "member")[0]["my_ride"], "lost")
        # a driver taken off the roster is the same as a cancelled car
        comp, trip, car = self.trip()
        self.take("member", trip, car)
        self.web("captain").post(f"/roster/{self.ids['Test adult']}/delete")
        self.assertEqual(self.see(trip, "member")[0]["my_ride"], "lost")

    def test_carpool_plans(self):
        comp, trip, car = self.trip()
        event = comp["days"][0]["event"]["id"]
        self.assertIn("Test member", [p["name"] for p in self.see(trip)[0]["needs_ride"]])
        self.assertNotIn("Test adult", [p["name"] for p in self.see(trip)[0]["needs_ride"]])
        self.take("member", trip, car)
        no = {"response": "not_coming", "reason": "Sick"}
        for who in ("member", "other", "Test adult"):
            self.assertEqual(A.app.test_client().put(f"/api/events/{event}/rsvp", json=no, headers={"Authorization": f"Bearer {who}"}).status_code, 200)
        t, notes = self.see(trip)
        self.assertNotIn("Test other", [p["name"] for p in t["needs_ride"]])
        self.assertTrue(any("Test member has a seat" in x for x in notes) and any("Test adult isn't coming" in x for x in notes), notes)
        self.assertEqual(self.take("other", trip, car).status_code, 400)
        self.assertEqual(self.take("lead", trip, car).status_code, 400)  # no driver
        self.assertEqual(self.count("rsvps"), 3)  # plans are only read

    def test_carpool_privacy(self):
        comp, trip, car = self.trip(notes="SECRET NOTE")
        self.take("other", trip, car)
        for who in (*PEOPLE, "Test adult"):  # a student mentor counts as a member
            inside = who in ("other", "captain", "Test adult")
            for page in (f"/comp/{comp['id']}/carpool", "/comp"):
                self.assertFalse(not inside and "SECRET" in self.web(who).get(page).get_data(as_text=True), (who, page))
            self.assertEqual("SECRET CORNER" in self.web(who).get(f"/comp/{comp['id']}/carpool").get_data(as_text=True), inside, who)
            text = self.api(who, "GET", f"/competitions/{comp['id']}/trips").get_data(as_text=True)
            self.assertEqual(("SECRET" in text, "Test other" in text), (inside, inside), who)

    def test_carpool_leadership_day(self):
        comp, trip, car = self.trip(type="load_in")
        for who in (*PEOPLE, "Test adult"):
            sees = who in EDITORS or who == "Test adult"
            self.assertEqual(self.see(trip, who)[0] is not None, sees, who)
            if who != "Test adult":
                self.assertEqual(self.take(who, trip, car).status_code in (200, 400), sees, who)
        self.assertEqual({p["name"] for p in self.see(trip)[0]["needs_ride"]} - {"Test captain", "Test lead", "Test leadership"}, set())

    def test_carpool_follows_the_day(self):
        comp, trip, car = self.trip()
        event, new = comp["days"][0]["event"]["id"], self.day(5, event_id=comp["days"][0]["event"]["id"], departs="07:30")
        self.api("captain", "PATCH", f"/competitions/{comp['id']}", {"days": [new]})
        t = self.see(trip)[0]
        self.assertEqual((t["date"], t["departs"], t["cars"][0]["leaves_at"]), (new["date"], "07:30", "07:30"))
        r = self.api("captain", "PATCH", f"/competitions/{comp['id']}", {"days": [self.day(6)]})
        self.assertIn("carpool trip", r.json["error"]["message"])
        self.assertEqual(self.api("captain", "POST", f"/competitions/{comp['id']}/trips", {"day_id": trip["day_id"]}).status_code, 400)  # already there
        # the day's event is deleted on the dashboard: the trip stays until a captain moves it
        self.web("captain").post(f"/events/{event}/delete")
        self.api("captain", "PATCH", f"/competitions/{comp['id']}", {"days": [self.day(6)]})
        t, notes = self.see(trip)
        self.assertTrue(any("was deleted from the dashboard" in x for x in notes))
        day = next(d["id"] for d in self.api("captain", "GET", f"/competitions/{comp['id']}/trips").json["days"] if d["id"] != trip["day_id"])
        r = self.api("captain", "PATCH", f"/trips/{trip['id']}", {"day_id": day})
        self.assertEqual((r.status_code, r.json.get("date"), len(r.json.get("cars", []))), (200, self.day(6)["date"], 1), r.json)
        self.assertEqual(self.api("captain", "DELETE", f"/competitions/{comp['id']}").status_code, 200)
        self.assertEqual([self.count(x) for x in ("comp_trips", "comp_cars", "comp_riders")], [0, 0, 0])

    # ---- rooms
    def test_rooms_only_captains(self):
        comp, _ = self.make(3, travel="overnight")
        cid = comp["id"]
        self.adult()
        room = self.api("captain", "POST", f"/competitions/{cid}/rooms", {"name": "SECRET214", "capacity": 2}).json["rooms"][0]["id"]
        who_in = {"people": self.ids["member"], "to": room}
        self.assertEqual(self.web("captain").post(f"/comp/{cid}/rooms/place", data=who_in).status_code, 302)
        for who in (*PEOPLE, "Test adult"):
            ok = who == "captain"
            w = self.web(who)
            self.assertEqual(w.get(f"/comp/{cid}/rooms").status_code, 200 if ok else 403, who)
            self.assertEqual("Open rooms" in w.get("/comp").get_data(as_text=True), ok, who)
            self.assertEqual(self.api(who, "GET", f"/competitions/{cid}/rooms").status_code, 200 if ok else 403, who)
            for path in ("/comp", f"/comp/{cid}/carpool", f"/api/comp/competitions/{cid}"):
                self.assertNotIn("SECRET214", w.get(path, headers={"Authorization": f"Bearer {who}"}).get_data(as_text=True))
            if ok:
                continue
            for path in (f"/comp/{cid}/rooms", f"/comp/rooms/{room}", f"/comp/rooms/{room}/delete", f"/comp/{cid}/rooms/place"):
                self.assertEqual(w.post(path, data={"name": "x", "capacity": "2", **who_in}).status_code, 403, (who, path))
            for method, path in (("POST", f"/competitions/{cid}/rooms"), ("PATCH", f"/rooms/{room}"), ("DELETE", f"/rooms/{room}"),
                                 ("PUT", f"/competitions/{cid}/room-people/{self.ids[who]}")):
                self.assertEqual(self.api(who, method, path, {"room_id": room}).status_code, 403, (who, path))
        self.assertEqual(self.web("captain", "member").get(f"/comp/{cid}/rooms").status_code, 403)  # viewing as a member
        self.assertEqual((self.count("comp_rooms"), self.count("comp_room_people")), (1, 1))

    def test_rooms_filling(self):
        comp, evs = self.make(3, 4, travel="overnight")
        base = f"/competitions/{comp['id']}"
        def put(who, **b):
            return self.api("captain", "PUT", f"{base}/room-people/{self.ids[who]}", b)
        a = self.api("captain", "POST", f"{base}/rooms", {"name": "214", "capacity": 2}).json["rooms"][0]["id"]
        self.assertEqual(self.api("captain", "POST", f"{base}/rooms", {"name": "214", "capacity": 2}).status_code, 400)
        b = self.api("captain", "POST", f"{base}/rooms", {"name": "215", "capacity": 1}).json["rooms"][1]["id"]
        w = self.web("captain")
        w.post(f"/comp/{comp['id']}/rooms/place", data={"to": a, "people": [self.ids[x] for x in ("member", "other", "lead")]})
        self.assertEqual(self.count("comp_room_people"), 0)  # too many: nobody is added
        w.post(f"/comp/{comp['id']}/rooms/place", data={"to": a, "people": [self.ids["member"], self.ids["other"]]})
        self.assertEqual(put("lead", room_id=a).status_code, 400)
        self.assertEqual(put("member", room_id=a).status_code, 200)  # already there
        r = put("member", room_id=b).json  # moving frees the first room
        self.assertEqual([x["open"] for x in r["rooms"]], [1, 0])
        self.assertEqual(self.api("captain", "PATCH", f"/rooms/{b}", {"capacity": 0}).status_code, 400)
        r = put("lead", staying_elsewhere=True).json
        self.assertEqual([p["name"] for p in r["staying_elsewhere"]], ["Test lead"])
        self.assertEqual({p["name"] for p in r["no_room_yet"]}, {"Test captain", "Test leadership", "Test mentor"})
        # needs a room unless they're missing every day
        for i, (event, _) in enumerate(evs):
            A.app.test_client().put(f"/api/events/{event}/rsvp", json={"response": "not_coming", "reason": "Sick"}, headers={"Authorization": "Bearer mentor"})
            left = [p["name"] for p in self.api("captain", "GET", f"{base}/rooms").json["no_room_yet"]]
            self.assertEqual("Test mentor" in left, i == 0)
        r = self.api("captain", "DELETE", f"/rooms/{b}").json
        self.assertIn("Test member", [p["name"] for p in r["no_room_yet"]])
        self.adult()
        put("Test adult", room_id=a)
        self.assertIn("Adults and students", w.get(f"/comp/{comp['id']}/rooms").get_data(as_text=True))
        # rooms from another competition, and competitions people drive to each day
        other, _ = self.make(10)
        self.assertEqual(self.api("captain", "PUT", f"/competitions/{other['id']}/room-people/{self.ids['member']}", {"room_id": a}).status_code, 400)
        self.assertEqual(self.api("captain", "POST", f"/competitions/{other['id']}/rooms", {"name": "1", "capacity": 2}).status_code, 400)
        self.assertEqual(w.get(f"/comp/{other['id']}/rooms").status_code, 302)
        self.assertEqual(w.post(f"/roster/{self.ids['other']}/delete").status_code, 302)
        self.api("captain", "DELETE", base)
        self.assertEqual((self.count("comp_rooms"), self.count("comp_room_people")), (0, 0))

    # ---- packing
    def packed(self, comp, who="captain"):
        return self.api(who, "GET", f"/competitions/{comp['id']}/packing").json

    def item(self, comp, name):
        return next(i for i in self.packed(comp)["items"] if i["name"] == name)

    def test_packing_permissions(self):
        comp, _ = self.make(0)
        cid = comp["id"]
        self.api("captain", "POST", f"/competitions/{cid}/packing", {"items": [{"name": "Drill"}, {"name": "Tape"}]})
        self.api("captain", "POST", "/packing-list", {"items": [{"name": "Std"}]})
        drill, std = self.item(comp, "Drill")["id"], self.api("captain", "GET", "/packing-list").json["items"][0]["id"]
        for who in PEOPLE:
            ok, w = who in EDITORS, self.web(who)
            want = 302 if ok else 403
            self.assertEqual(w.get(f"/comp/{cid}/packing").status_code, 200)
            self.assertEqual("+ Add" in w.get(f"/comp/{cid}/packing").get_data(as_text=True), ok, who)
            self.assertEqual(w.get("/comp/packing-list").status_code, 200 if ok else 403)
            for path, data in ((f"/comp/{cid}/packing", {"lines": who}), (f"/comp/{cid}/packing/copy", {}), (f"/comp/packing/{drill}", {"name": "Drill", "quantity": 1}),
                               (f"/comp/{cid}/packing/assign", {"bin": "", "owner_id": self.ids["member"]}), ("/comp/packing-list", {"lines": who}),
                               (f"/comp/packing-list/{std}", {"name": "Std", "quantity": 1}), ("/comp/packing/999/delete", {}) if not ok else (f"/comp/packing/{drill}", {"name": "Drill"})):
                self.assertEqual(w.post(path, data=data).status_code, want, (who, path))
            for method, path, b in (("POST", f"/competitions/{cid}/packing", {"items": [{"name": who}]}), ("PATCH", f"/packing/{drill}", {"bin": "A"}),
                                    ("GET", "/packing-list", None), ("POST", "/packing-list", {"items": [{"name": who}]}), ("PATCH", f"/packing-list/{std}", {"bin": "A"})):
                self.assertEqual(self.api(who, method, path, b).status_code, 200 if ok else 403, (who, path))
            if not ok:
                self.assertEqual(self.api(who, "DELETE", f"/packing/{drill}").status_code, 403)
                self.assertEqual(self.api(who, "DELETE", f"/packing-list/{std}").status_code, 403)
            # anyone can check things off; only leadership says used or lost
            check = f"/packing/{drill}/check"
            for b, code in (({"packed": True}, 200), ({"home": "home"}, 200), ({"home": None}, 200), ({"home": "lost"}, 200 if ok else 400)):
                self.assertEqual(self.api(who, "PUT", check, b).status_code, code, (who, b))
            if ok:  # used or lost has to be undone before unpacking, so nobody can quietly clear it
                self.assertEqual(self.api("member", "PUT", check, {"packed": False}).status_code, 400)
                self.api(who, "PUT", check, {"home": None})
            self.assertEqual(self.api(who, "PUT", check, {"packed": False}).status_code, 200)
        self.api("captain", "PUT", check, {"packed": True}), self.api("captain", "PUT", check, {"home": "used"})
        self.assertEqual(self.api("member", "PUT", check, {"home": ""}).status_code, 400)  # nor undo it
        self.assertEqual(self.web(None).post(f"/comp/packing/{drill}/check", data={"packed": "0"}).status_code, 302)
        self.web("captain", f"lead:{self.ids['lead']}").post(f"/comp/packing/{drill}/check", data={"packed": "0"})
        self.assertEqual(self.item(comp, "Drill")["home"], "used")

    def test_packing_standard_list(self):
        one, _ = self.make(3)
        two, _ = self.make(10)
        lead = self.web("lead")
        lead.post("/comp/packing-list", data={"lines": "6 x Batteries\n\n2x4 wood\nDrill", "bin": "Cart"})
        lead.post("/comp/packing-list", data={"lines": "drill", "bin": "cart"})  # already there
        have = {(i["name"], i["quantity"], i["bin"]) for i in self.api("lead", "GET", "/packing-list").json["items"]}
        self.assertEqual(have, {("Batteries", 6, "Cart"), ("2x4 wood", 1, "Cart"), ("Drill", 1, "Cart")})
        lead.post(f"/comp/{one['id']}/packing", data={"lines": "Drill", "bin": "Cart", "owner_id": self.ids["member"]})
        for _ in range(2):  # copying again adds nothing
            lead.post(f"/comp/{one['id']}/packing/copy")
        self.assertEqual((self.packed(one)["total"], self.item(one, "Drill")["owner"]), (3, "Test member"))
        lead.post(f"/comp/{two['id']}/packing/copy")
        self.api("lead", "PATCH", f"/packing/{self.item(one, 'Batteries')['id']}", {"quantity": 9})  # copies are separate
        self.assertEqual((self.item(two, "Batteries")["quantity"], self.packed(two)["packed"]), (6, 0))
        self.assertIn(6, [i["quantity"] for i in self.api("lead", "GET", "/packing-list").json["items"]])
        lead.post(f"/comp/{two['id']}/packing", data={"lines": "Flag", "standard": "1"})
        self.assertEqual(self.count("comp_pack_template"), 4)
        self.assertEqual(self.api("lead", "POST", f"/competitions/{one['id']}/packing", {"items": [{"name": "Ok"}, {"name": ""}]}).status_code, 400)
        self.assertEqual(self.packed(one)["total"], 3)  # all or none
        self.api("captain", "DELETE", f"/competitions/{one['id']}")
        self.assertEqual((self.count("comp_pack_items"), self.count("comp_pack_template")), (4, 4))

    def test_packing_progress_and_home(self):
        comp, evs = self.make(3)
        path = f"/competitions/{comp['id']}/packing"
        self.api("lead", "POST", path, {"items": [{"name": "Drill", "bin": "Cart", "owner_id": self.ids["member"]}, {"name": "Saw", "bin": "Cart"},
                                                  {"name": "Flag"}]})
        self.assertIn("2 things have nobody to pack them", self.web("lead").get("/comp").get_data(as_text=True))
        page = self.web("member").get("/comp").get_data(as_text=True)
        self.assertIn("Pack your things", page)
        self.assertNotIn("nobody to pack", page)
        self.web("lead").post(f"/comp/{comp['id']}/packing/assign", data={"bin": "Cart", "owner_id": self.ids["other"]})
        self.assertEqual([self.item(comp, x)["owner"] for x in ("Drill", "Saw", "Flag")], ["Test member", "Test other", None])
        drill = self.item(comp, "Drill")["id"]
        self.assertEqual(self.api("member", "PUT", f"/packing/{drill}/check", {"home": "home"}).status_code, 400)  # not started
        self.web("other").post(f"/comp/packing/{drill}/check", data={"packed": "1"})
        self.web("member").post(f"/comp/packing/{drill}/check", data={"packed": "1"})  # tapped by two people
        d = self.packed(comp)
        self.assertEqual((self.item(comp, "Drill")["packed_by"], d["packed"]), ("Test other", 1))
        self.assertEqual([(b["name"], b["packed"], b["total"]) for b in d["bins"]], [("Cart", 1, 2), ("No bin", 0, 1)])
        self.assertNotIn("Pack your things", self.web("member").get("/comp").get_data(as_text=True))
        # someone who isn't coming still has something to pack
        A.app.test_client().put(f"/api/events/{evs[0][0]}/rsvp", json={"response": "not_coming", "reason": "Sick"}, headers={"Authorization": "Bearer other"})
        self.assertIn("Test other has things to pack but is not coming", self.web("captain").get("/comp").get_data(as_text=True))
        # afterwards
        past = (A.today() - timedelta(days=2)).isoformat()
        self.c.execute("UPDATE events SET starts_at = ?, ends_at = ?", (past + "T08:00", past + "T18:00"))
        self.c.commit()
        self.assertIn("1 packed thing is not checked back home", self.web("lead").get("/comp").get_data(as_text=True))
        self.assertIn("Bring your things back home", self.web("member").get("/comp").get_data(as_text=True))
        self.assertEqual(self.api("lead", "PUT", f"/packing/{self.item(comp, 'Saw')['id']}/check", {"home": "home"}).status_code, 400)  # never packed
        self.web("member").post(f"/comp/packing/{drill}/check", data={"home": "home"})
        self.assertNotIn("Bring your things", self.web("member").get("/comp").get_data(as_text=True))
        self.api("member", "PUT", f"/packing/{drill}/check", {"packed": False})
        self.assertIsNone(self.item(comp, "Drill")["home"])
        self.web("captain").post(f"/roster/{self.ids['member']}/delete")
        self.assertIsNone(self.item(comp, "Drill")["owner_id"])

    # ---- inventory
    def stock(self, name="Zip ties", quantity=10, **extra):
        r = self.api("captain", "POST", "/inventory", {"name": name, "quantity": quantity, **extra})
        self.assertEqual(r.status_code, 200, r.json)
        return r.json["id"]

    def left(self, item_id):
        """The quantity, after checking the history adds up to it."""
        q = self.one("SELECT quantity FROM comp_items WHERE id = ?", item_id)[0]
        self.assertEqual(q, self.one("SELECT COALESCE(SUM(change), 0) FROM comp_stock_log WHERE item_id = ?", item_id)[0])
        last = self.one("SELECT quantity FROM comp_stock_log WHERE item_id = ? ORDER BY id DESC", item_id)
        self.assertEqual(q, last[0] if last else 0)
        return q

    def test_inventory_permissions(self):
        for who in PEOPLE:
            ok, w = who in EDITORS, self.web(who)
            want, code = (302 if ok else 403), (200 if ok else 403)
            i = self.stock(f"Thing {who}")
            for view in ("", "?view=low", "?view=order", "?view=coming", "?view=nope"):
                self.assertEqual(w.get("/comp/inventory" + view).status_code, 200)
            page = w.get(f"/comp/inventory/{i}").get_data(as_text=True)
            self.assertEqual(("Counted them all" in page, "Delete this item" in page), (ok, who == "captain"))
            self.assertEqual("+ Add item" in w.get("/comp/inventory").get_data(as_text=True), ok)
            # anyone: use, add, ask
            for how, c in (("use", 200), ("add", 200), ("lost", 200 if ok else 400), ("count", 200 if ok else 400)):
                self.assertEqual(self.api(who, "POST", f"/inventory/{i}/stock", {"how": how, "amount": 2}).status_code, c, (who, how))
            self.assertEqual(w.post(f"/comp/inventory/{i}/stock", data={"how": "use", "amount": 1, "from": "list"}).status_code, 302)
            o = self.api(who, "POST", "/orders", {"item_id": i, "quantity": 3}).json["id"]
            # leadership: edit, import, orders
            self.assertEqual(w.post("/comp/inventory", data={"name": f"By {who}"}).status_code, want)
            self.assertEqual(w.post(f"/comp/inventory/{i}", data={"name": f"Thing {who}"}).status_code, want)
            self.assertEqual(w.get("/comp/inventory/import").status_code, code)
            self.assertEqual(w.post("/comp/inventory/import", data={"csv": f"name\nCsv {who}", "save": "1"}).status_code, want)
            self.assertEqual(self.api(who, "POST", "/inventory", {"name": f"Api {who}"}).status_code, code)
            self.assertEqual(self.api(who, "PATCH", f"/inventory/{i}", {"unit": "ft"}).status_code, code)
            self.assertEqual(self.api(who, "POST", "/inventory/import", {"csv": "name\nX"}).status_code, code)
            self.assertEqual(self.api(who, "PATCH", f"/orders/{o}", {"status": "ordered"}).status_code, code)
            if not ok:
                self.assertEqual(w.post(f"/comp/orders/{o}", data={"quantity": 1, "status": "ordered"}).status_code, 403)
                self.api("captain", "PATCH", f"/orders/{o}", {"status": "ordered"})
                self.assertEqual(self.api(who, "DELETE", f"/orders/{o}").status_code, 403)  # their own, but it's ordered now
            self.assertEqual(self.api(who, "POST", f"/orders/{o}/arrived").status_code, code)
            if not ok:
                self.assertEqual(w.post(f"/comp/orders/{o}/arrived", data={"quantity": 1}).status_code, 403)
            # captains: delete
            self.assertEqual(self.api(who, "DELETE", f"/inventory/{i}").status_code, 200 if who == "captain" else 403)
            self.assertEqual(w.post(f"/comp/inventory/{self.stock('Del ' + who)}/delete").status_code, 302 if who == "captain" else 403)
        i = self.stock()
        o = self.api("member", "POST", "/orders", {"name": "Glue"}).json["id"]
        self.assertEqual(self.api("other", "DELETE", f"/orders/{o}").status_code, 403)
        self.assertEqual(self.api("member", "DELETE", f"/orders/{o}").status_code, 200)  # changed their mind
        self.assertIn("/login", self.web(None).post(f"/comp/inventory/{i}/stock", data={"how": "use", "amount": 1}).headers["Location"])
        self.web("captain", f"lead:{self.ids['lead']}").post(f"/comp/inventory/{i}/stock", data={"how": "use", "amount": 1})
        self.assertEqual(self.left(i), 10)

    def test_inventory_counts_and_history(self):
        i = self.stock(quantity=3, low_at=1)
        w = self.web("member")
        for how in ("use", "use", "use", "use"):  # the fourth has nothing left to use
            w.post(f"/comp/inventory/{i}/stock", data={"how": how, "amount": 1, "from": "list"})
        self.assertEqual(self.left(i), 0)
        self.assertEqual(len(self.api("member", "GET", f"/inventory/{i}").json["history"]), 2)  # taps in a row are one line
        self.assertEqual(self.api("member", "POST", f"/inventory/{i}/stock", {"how": "use", "amount": 1}).status_code, 400)
        self.api("other", "POST", f"/inventory/{i}/stock", {"how": "add", "amount": 5, "note": "Found a box"})
        self.assertEqual(self.api("member", "POST", f"/inventory/{i}/stock", {"how": "use", "amount": 6}).status_code, 400)
        for bad in (0, -1, "x", None, 1.5, 100000):
            self.assertEqual(self.api("member", "POST", f"/inventory/{i}/stock", {"how": "add", "amount": bad}).status_code, 400, bad)
        self.api("lead", "POST", f"/inventory/{i}/stock", {"how": "count", "amount": 2})
        self.assertEqual(self.left(i), 2)
        h = self.api("member", "GET", f"/inventory/{i}").json["history"]
        self.assertEqual([(x["change"], x["quantity"], x["reason"]) for x in h], [(-3, 2, "count"), (5, 5, "add"), (-3, 0, "use"), (3, 3, "new")])
        self.assertEqual((h[1]["who"], h[1]["note"]), ("Test other", "Found a box"))
        self.assertEqual(self.api("lead", "PATCH", f"/inventory/{i}", {"quantity": 50}).status_code, 400)
        # rules for items
        for b in ({"name": ""}, {"name": "zip TIES"}, {"name": "A", "subteam": "Nope"}, {"name": "A", "link": "javascript:alert(1)"}, {"name": "A", "low_at": -1}, {"name": "A", "quantity": "x"}):
            self.assertEqual(self.api("lead", "POST", "/inventory", b).status_code, 400, b)
        self.assertEqual(self.api("lead", "PATCH", f"/inventory/{i}", {"link": "example.com/x"}).json["link"], "https://example.com/x")
        self.web("captain").post(f"/roster/{self.ids['other']}/delete")
        self.assertIn("Someone", self.web("member").get(f"/comp/inventory/{i}").get_data(as_text=True))

    def test_running_low_and_orders(self):
        i = self.stock(quantity=2, low_at=2)
        self.stock("Never low", 0)
        low = lambda: [x["name"] for x in self.api("member", "GET", "/inventory").json["items"] if x["running_low"]]  # noqa: E731
        self.assertEqual(low(), ["Zip ties"])
        self.assertIn("1 thing is running low and not on order", self.web("lead").get("/comp").get_data(as_text=True))  # with no competitions too
        self.assertNotIn("running low and not", self.web("member").get("/comp").get_data(as_text=True))
        o = self.api("member", "POST", "/orders", {"name": "zip ties", "quantity": 20}).json  # found by name
        self.assertEqual((o["item_id"], o["status"]), (i, "needed"))
        self.assertEqual(self.api("other", "POST", "/orders", {"item_id": i}).status_code, 400)  # already asked for
        home = self.web("lead").get("/comp").get_data(as_text=True)
        self.assertNotIn("running low and not", home)
        self.assertIn("1 thing to order.", home)
        path = f"/orders/{o['id']}"
        self.assertEqual(self.api("lead", "POST", path + "/arrived").status_code, 400)  # not ordered yet
        late = (A.today() - timedelta(days=1)).isoformat()
        self.web("lead").post("/comp" + path, data={"quantity": 25, "expected_on": late, "status": "ordered"})
        self.assertIn("1 order is later than expected", self.web("lead").get("/comp").get_data(as_text=True))
        for _ in range(2):  # both tap Arrived: it only counts once
            self.web("lead").post(f"/comp{path}/arrived", data={"quantity": 24})
        self.assertEqual((self.left(i), low()), (26, []))
        self.assertEqual(self.api("captain", "DELETE", path).status_code, 400)
        self.assertEqual(self.api("lead", "PATCH", path, {"status": "needed"}).status_code, 400)
        # something new becomes an item when it arrives, and keeps its order if the item is deleted
        n = self.api("member", "POST", "/orders", {"name": "Loctite", "subteam": A.SUBTEAMS[0], "quantity": 2, "link": "example.com"}).json["id"]
        self.assertEqual(self.api("member", "POST", "/orders", {"name": "loctite", "subteam": A.SUBTEAMS[0]}).status_code, 400)
        self.api("lead", "PATCH", f"/orders/{n}", {"status": "ordered"})
        got = self.api("lead", "POST", f"/orders/{n}/arrived").json
        new = self.api("lead", "GET", f"/inventory/{got['item_id']}").json
        self.assertEqual((new["name"], new["quantity"], new["subteam"], new["link"]), ("Loctite", 2, A.SUBTEAMS[0], "https://example.com"))
        self.api("captain", "PATCH", f"/inventory/{new['id']}", {"name": "Blue Loctite"})
        self.api("captain", "DELETE", f"/inventory/{new['id']}")
        self.assertIn("Blue Loctite", [x["name"] for x in self.api("lead", "GET", "/inventory").json["orders"]])

    def test_two_people_at_once(self):
        from threading import Thread
        i = self.stock(quantity=5)
        o = self.api("lead", "POST", "/orders", {"item_id": i, "quantity": 7}).json["id"]
        self.api("lead", "PATCH", f"/orders/{o}", {"status": "ordered"})
        codes = []
        jobs = [Thread(target=lambda: codes.append(self.api("lead", "POST", f"/orders/{o}/arrived").status_code)) for _ in range(6)]
        [t.start() for t in jobs], [t.join() for t in jobs]
        self.assertEqual((sorted(codes), self.left(i)), ([200] + [400] * 5, 12))
        codes.clear()
        jobs = [Thread(target=lambda: codes.append(self.api("member", "POST", f"/inventory/{i}/stock", {"how": "use", "amount": 2}).status_code)) for _ in range(8)]
        [t.start() for t in jobs], [t.join() for t in jobs]
        self.assertEqual((codes.count(200), self.left(i)), (6, 0))

    def test_import(self):
        import io
        self.stock("Drill")
        text = f"Item,Qty,Team,Shelf,Min,Price,Link\nHex keys,\"1,200\",{A.SUBTEAMS[0].lower()},Drawer 2,5,$3,example.com\ndrill,1,,,,,\nBolts,lots,,,,,\nTape,,Nope,,,,not a link\ntape,3,,,,,\n,4,,,,,\n"
        w = self.web("lead")
        r = w.post("/comp/inventory/import", data={"file": (io.BytesIO(b"\xef\xbb\xbf" + text.encode()), "stock.csv")}, content_type="multipart/form-data")
        page = r.get_data(as_text=True)
        self.assertIn("2 to add · 2 skipped · 2 with a problem", page)
        self.assertIn("Not used: Price", page)
        self.assertNotIn("Viewing as", page)
        self.assertEqual(self.count("comp_items"), 1)  # looking changes nothing
        r = self.api("lead", "POST", "/inventory/import", {"csv": text}).json
        self.assertEqual([x["state"] for x in r["rows"]], ["new", "skip", "problem", "new", "skip", "problem"])
        for _ in range(2):  # pressing it twice adds them once
            w.post("/comp/inventory/import", data={"csv": text, "save": "1"})
        items = {x["name"]: x for x in self.api("lead", "GET", "/inventory").json["items"]}
        self.assertEqual(set(items), {"Drill", "Hex keys", "Tape"})
        k = items["Hex keys"]
        self.assertEqual((k["quantity"], k["subteam"], k["location"], k["low_at"], k["link"]), (1200, A.SUBTEAMS[0], "Drawer 2", 5, "https://example.com"))
        self.assertEqual((self.left(k["id"]), items["Tape"]["subteam"]), (1200, ""))
        self.assertEqual(self.api("lead", "POST", "/inventory/import", {"csv": "Name\tQty\nPasted\t4", "save": True}).json["added"], 1)
        for bad in ("", "Color,Size\nred,1", "name\n" + "x\n" * 1001):
            self.assertEqual(self.api("lead", "POST", "/inventory/import", {"csv": bad}).status_code, 400)
        r = w.post("/comp/inventory/import", data={"file": (io.BytesIO(b"PK\x03\x04\0\0"), "stock.xlsx")}, content_type="multipart/form-data")
        self.assertIn("CSV file", r.get_data(as_text=True))

    def test_packing_takes_from_inventory_once(self):
        comp, _ = self.make(0)
        i = self.stock("Batteries", 8)
        self.api("lead", "POST", f"/competitions/{comp['id']}/packing", {"items": [{"name": "Batteries", "quantity": 6}]})
        p = self.item(comp, "Batteries")["id"]
        check, form = f"/packing/{p}/check", {"home": "used", "stock_item_id": i, "stock_taken": 6}
        self.api("member", "PUT", check, {"packed": True})
        self.assertEqual(self.left(i), 8)  # packing changes nothing
        self.assertEqual(self.api("member", "PUT", check, form).status_code, 400)
        self.assertEqual(self.api("lead", "PUT", check, {**form, "stock_taken": 9}).status_code, 400)  # more than there is
        self.assertEqual(self.api("lead", "PUT", check, {**form, "home": "home"}).status_code, 400)
        self.assertEqual((self.left(i), self.item(comp, "Batteries")["home"]), (8, None))
        for _ in range(2):  # twice is still once
            self.web("lead").post(f"/comp/packing/{p}/check", data=form)
        self.assertEqual((self.left(i), self.item(comp, "Batteries")["stock_taken"]), (2, 6))
        self.assertIn("6 off inventory", self.web("member").get(f"/comp/{comp['id']}/packing").get_data(as_text=True))
        self.web("lead").post(f"/comp/packing/{p}/check", data={"home": ""})
        self.assertEqual((self.left(i), self.item(comp, "Batteries")["stock_taken"]), (8, 0))
        self.api("lead", "PUT", check, {"home": "lost"})  # without touching the inventory
        self.assertEqual(self.left(i), 8)
        self.api("lead", "PUT", check, {"home": None}), self.api("lead", "PUT", check, form)
        self.api("captain", "DELETE", f"/inventory/{i}")
        self.assertEqual(self.api("lead", "PUT", check, {"home": None}).status_code, 200)

    def test_openapi_covers_every_route(self):
        spec = self.api("member", "GET", "/openapi.json").json["paths"]
        have = {(p, k.upper()) for p, ops in spec.items() for k in ops}
        real = {(r.rule.replace("<int:", "{").replace("<", "{").replace(">", "}"), v) for r in A.app.url_map.iter_rules()
                if r.rule.startswith("/api/comp/") and not r.rule.endswith("openapi.json") for v in r.methods - {"HEAD", "OPTIONS"}}
        self.assertEqual(have, real)


if __name__ == "__main__":
    unittest.main()
