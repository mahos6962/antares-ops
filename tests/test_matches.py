"""Comp's matches, against a stand-in for The Blue Alliance. Nothing here goes online."""
import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

from tests import test_comp
from tests.test_comp import EDITORS, PEOPLE, A
from comp import tba

KEY = "2027test"
Base = test_comp.CompTest


def game(level, number, red, blue, score=(-1, -1), winner="", set_number=1, key=KEY, **times):
    return {"key": f"{key}_{level}{set_number}m{number}", "comp_level": level, "set_number": set_number, "match_number": number, "winning_alliance": winner, "event_key": key,
            "alliances": {c: {"score": s, "team_keys": [f"frc{t}" for t in teams], "surrogate_team_keys": [], "dq_team_keys": []} for c, teams, s in (("red", red, score[0]), ("blue", blue, score[1]))},
            "time": 1804000000 + number * 600, "predicted_time": None, "actual_time": None, **times}


class FakeTBA(BaseHTTPRequestHandler):
    answers, asked, fail = {}, [], None

    def do_GET(self):
        part = self.path.split("/")[-1] if self.path.endswith("rankings") else self.path.split("/")[-2]
        FakeTBA.asked.append((self.path, self.headers.get("X-TBA-Auth-Key"), self.headers.get("If-None-Match")))
        body = json.dumps(self.answers.get(part)).encode()
        tag = f'W/"{hash(body)}"'
        code = self.fail or (304 if self.headers.get("If-None-Match") == tag else 200)
        self.send_response(code)
        if code == 302:
            self.send_header("Location", "/elsewhere/matches/simple")
        self.send_header("ETag", tag)
        self.end_headers()
        if code == 200:
            self.wfile.write(b"not json" if self.answers.get("broken") else body)

    def log_message(self, *_args):
        pass


class MatchTest(unittest.TestCase):
    # the helpers from the other Comp tests, without running those again
    setUp_base, web, api, day, one, count, session = Base.setUp, Base.web, Base.api, Base.day, Base.one, Base.count, Base.session
    tearDown = Base.tearDown

    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), FakeTBA)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.patches = [mock.patch.object(tba, "BASE", f"http://127.0.0.1:{cls.server.server_port}/api/v3"), mock.patch("env.TBA_API_KEY", "test-key")]
        [p.start() for p in cls.patches]

    @classmethod
    def tearDownClass(cls):
        [p.stop() for p in cls.patches]
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.setUp_base()
        FakeTBA.asked, FakeTBA.fail = [], None
        FakeTBA.answers = {
            "teams": [{"key": f"frc{n}", "nickname": f"Team {n}", "name": "x", "city": "San Jose", "state_prov": "CA"} for n in (6962, 254, 1678, 971, 100, 8)],
            "matches": [game("qm", 1, (6962, 254, 8), (1678, 971, 100), (50, 40), "red"), game("qm", 2, (254, 8, 971), (1678, 6962, 100)), game("qm", 10, (8, 971, 100), (254, 1678, 6962))],
            "rankings": {"rankings": [{"team_key": "frc254", "rank": 1, "record": {"wins": 1, "losses": 0, "ties": 0}}, {"team_key": "frc6962", "rank": 2, "record": {"wins": 1, "losses": 0, "ties": 0}}]}}
        r = self.api("captain", "POST", "/competitions", {"name": "Test", "tba_event_key": KEY, "days": [self.day(0)]})
        self.comp = r.json
        self.id = r.json["id"]
        self.base = f"/competitions/{self.id}"

    def sync(self):
        """One update, right now."""
        self.c.execute("INSERT OR IGNORE INTO comp_tba (competition_id, event_key) VALUES (?, ?)", (self.id, KEY)), self.c.commit()
        tba.update(self.id, KEY)

    def wait(self):
        for _ in range(100):
            if not any(t.name.startswith("Thread") and t._target is tba.update for t in threading.enumerate() if hasattr(t, "_target")):
                return
            time.sleep(.05)
        self.fail("the update didn't finish")

    def look(self):
        """Open the list like someone would, then wait for the update that starts."""
        self.web("member").get(f"/comp/{self.id}/matches/live")
        self.wait()
        return self.found()

    def found(self, show="all"):
        with mock.patch.object(tba, "start"):
            return self.api("member", "GET", f"{self.base}/matches?show={show}").json

    def named(self, name):
        return next(x for x in self.found()["matches"] if x["name"] == name)

    def test_saves_and_shows(self):
        got = self.look()
        self.assertEqual([x["name"] for x in got["matches"]], ["Qual 1", "Qual 2", "Qual 10"])  # not 1, 10, 2
        self.assertEqual((got["matches"][0]["our_result"], got["matches"][0]["winner"], got["error"]), ("won", "red", None))
        self.assertEqual(got["our_next_match_id"], got["matches"][1]["id"])
        self.assertEqual([len(self.found(s)["matches"]) for s in ("ours", "upcoming", "played")], [3, 2, 1])
        teams = self.api("member", "GET", self.base + "/teams").json["teams"]
        self.assertEqual([t["team"] for t in teams], ["254", "6962", "8", "100", "971", "1678"])  # by rank, then number
        self.assertEqual((teams[5]["losses"], teams[5]["name"]), (1, "Team 1678"))  # counted from matches when there's no ranking
        w = self.web("member")
        pages = [f"/comp/{self.id}", f"/comp/{self.id}/matches", f"/comp/{self.id}/matches?show=ours", f"/comp/{self.id}/teams", f"/comp/{self.id}/teams/frc254", f"/comp/matches/{got['matches'][0]['id']}"]
        for p in pages:
            r = w.get(p)
            self.assertEqual(r.status_code, 200, p)
            self.assertIn("Updated just now", r.get_data(as_text=True), p)
            self.assertNotIn("test-key", r.get_data(as_text=True))
        self.assertIn("Our next match", w.get(pages[0]).get_data(as_text=True))
        self.assertEqual(w.get(f"/comp/{self.id}/teams/9999").status_code, 404)
        self.assertEqual({k for _, k, _ in FakeTBA.asked}, {"test-key"})

    def test_only_asks_when_its_time(self):
        for _ in range(5):
            self.look()
        self.assertEqual(len(FakeTBA.asked), 3)  # five looks, one update
        self.assertEqual(self.api("lead", "POST", self.base + "/matches/update").json["started"], False)
        self.c.execute("UPDATE comp_tba SET tried_at = tried_at - 121"), self.c.commit()
        self.look()
        self.assertEqual((len(FakeTBA.asked), all(tag for _, _, tag in FakeTBA.asked[3:])), (6, True))  # and says what it has
        self.assertEqual(len(self.found()["matches"]), 3)  # 304 keeps everything
        self.c.execute("UPDATE comp_tba SET tried_at = tried_at - 20"), self.c.commit()
        self.assertEqual(self.api("lead", "POST", self.base + "/matches/update").json["started"], True)
        self.wait()
        # nobody waits for The Blue Alliance, and many people at once start one update
        self.c.execute("UPDATE comp_tba SET tried_at = 0"), self.c.commit()
        FakeTBA.asked.clear()
        jobs = [threading.Thread(target=lambda: self.web("member").get(f"/comp/{self.id}/matches/live")) for _ in range(8)]
        [t.start() for t in jobs], [t.join() for t in jobs]
        self.wait()
        self.assertEqual(len(FakeTBA.asked), 3)

    def test_problems_keep_what_was_saved(self):
        self.sync()
        before = self.found()["matches"]
        for code, text in ((500, "Couldn't reach"), (401, "didn't accept the API key"), (404, "no event called"), (302, "Couldn't reach")):
            FakeTBA.fail = code
            self.sync()
            got = self.found()
            self.assertIn(text, got["error"])
            self.assertEqual(got["matches"], before)
        self.assertFalse([p for p, _, _ in FakeTBA.asked if "elsewhere" in p])  # our key isn't sent wherever a redirect points
        FakeTBA.fail = None
        good = FakeTBA.answers["matches"]
        for bad in ({"Error": "x"}, [{"key": "a"}], [game("zz", 1, (1,), (2,))], [None]):
            FakeTBA.answers["matches"] = bad
            self.sync()
            self.assertEqual((self.found()["matches"], bool(self.found()["error"])), (before, True), bad)
        FakeTBA.answers["broken"] = True
        self.c.execute("UPDATE comp_tba SET etags = '{}'"), self.c.commit()
        self.sync()
        with mock.patch.object(tba, "BASE", "http://127.0.0.1:1"):
            self.sync()
        self.assertIn("last saved data", self.web("member").get(f"/comp/{self.id}/matches").get_data(as_text=True))
        FakeTBA.answers = {**{k: v for k, v in FakeTBA.answers.items() if k != "broken"}, "matches": good, "rankings": None}
        self.sync()
        self.assertEqual((self.found()["matches"], self.found()["error"]), (before, None))

    def test_updates_never_erase_what_people_typed(self):
        add = self.api("lead", "POST", self.base + "/matches", {"number": 2, "red": ["6962", "frc5"], "blue": "254, 9b"})  # before the schedule is out
        self.assertEqual(add.status_code, 200, add.json)
        self.api("lead", "POST", self.base + "/matches", {"level": "pm", "number": 1, "red": [6962]})
        self.api("lead", "PUT", self.base + "/teams/254", {"name": "Poofs"})
        self.api("lead", "PUT", self.base + "/teams/7777", {"name": "Walk-in"})
        self.sync()
        q2 = self.named("Qual 2")
        self.assertEqual((q2["id"], q2["red"], q2["blue"], q2["on_tba"], q2["scheduled_at"] is not None), (add.json["id"], ["6962", "5"], ["254", "9B"], True, True))
        self.assertIn("Changed by hand", self.web("member").get(f"/comp/matches/{q2['id']}").get_data(as_text=True))
        # correct a score, then The Blue Alliance changes everything
        q1 = self.named("Qual 1")["id"]
        self.assertEqual(self.api("lead", "PATCH", f"/matches/{q1}", {"red_score": 39}).json["typed"], ["blue_score", "red_score"])
        FakeTBA.answers["matches"] = [game("qm", 1, (6962, 254, 3), (1678, 971, 100), (70, 60), "red")]
        FakeTBA.answers["teams"] = FakeTBA.answers["teams"][:3]
        self.sync()
        x = self.named("Qual 1")
        self.assertEqual((x["red_score"], x["blue_score"], x["winner"], x["red"]), (39, 40, "blue", ["6962", "254", "3"]))  # only the score was typed
        self.assertEqual({n["name"] for n in self.found()["matches"]}, {"Practice 1", "Qual 1", "Qual 2"})  # Qual 10 is hidden
        self.assertEqual(self.count("comp_matches"), 4)  # but not deleted
        teams = {t["team"]: t["name"] for t in self.api("member", "GET", self.base + "/teams").json["teams"]}
        self.assertEqual((teams["254"], teams["7777"]), ("Poofs", "Walk-in"))
        self.web("lead").post(f"/comp/matches/{q1}", data={"reset": "1"})
        x = self.named("Qual 1")
        self.assertEqual((x["red_score"], x["winner"], x["typed"]), (70, "red", []))
        self.api("lead", "PUT", self.base + "/teams/254", {"name": ""})
        self.assertEqual(self.api("member", "GET", self.base + "/teams/254").json["name"], "Team 254")
        # another event key: the old event's matches go away, typed ones stay
        self.api("captain", "PATCH", self.base, {"tba_event_key": "2027other"})
        self.assertEqual({n["name"] for n in self.found()["matches"]}, {"Practice 1", "Qual 2"})
        self.sync()  # an update for the old key that finishes late changes nothing
        self.assertEqual({n["name"] for n in self.found()["matches"]}, {"Practice 1", "Qual 2"})
        self.assertIsNone(self.found()["updated_seconds_ago"])

    def test_who_can_do_what(self):
        self.sync()
        q1 = self.named("Qual 1")["id"]
        for i, who in enumerate(PEOPLE):
            ok, cap, w = who in EDITORS, who == "captain", self.web(who)
            code, want = (200 if ok else 403), (302 if ok else 403)
            for p in ("matches", "teams", "teams/254", "matches/live"):
                self.assertEqual(w.get(f"/comp/{self.id}/{p}").status_code, 200)
            page = w.get(f"/comp/{self.id}/matches").get_data(as_text=True)
            self.assertEqual(("+ Add match" in page, "Update now" in page), (ok, ok))
            self.assertEqual(self.api(who, "POST", self.base + "/matches", {"number": 50 + i}).status_code, code)
            self.assertEqual(self.api(who, "PATCH", f"/matches/{q1}", {}).status_code, code)
            self.assertEqual(self.api(who, "PUT", self.base + f"/teams/{50 + i}", {}).status_code, code)
            self.assertEqual(self.api(who, "POST", self.base + "/matches/update").status_code, code)
            self.assertEqual(w.post(f"/comp/{self.id}/matches", data={"level": "f", "number": 1 + i}).status_code, want)
            self.assertEqual(w.post(f"/comp/matches/{q1}", data={"reset": "1"}).status_code, want)
            self.assertEqual(w.post(f"/comp/{self.id}/teams", data={"team": str(80 + i)}).status_code, want)
            self.assertEqual(w.post(f"/comp/{self.id}/matches/update").status_code, want)
            mine = self.api("captain", "POST", self.base + "/matches", {"number": 90 + i}).json["id"]
            self.api("captain", "PUT", self.base + "/teams/4000", {})
            self.assertEqual(w.post(f"/comp/matches/{mine}/delete").status_code, 302 if cap else 403)
            self.assertEqual(w.post(f"/comp/{self.id}/teams/4000/delete").status_code, 302 if cap else 403)
            self.assertEqual(self.api(who, "DELETE", f"/matches/{q1}").status_code, 400 if cap else 403)  # it's on The Blue Alliance
            self.assertEqual(self.api(who, "DELETE", self.base + "/teams/254").status_code, 400 if cap else 403)
        self.wait()
        for p in (f"/comp/{self.id}/matches", f"/comp/matches/{q1}", f"/comp/{self.id}/teams"):
            self.assertIn("/login", self.web(None).get(p).headers["Location"])

    def test_typing_rules_and_names(self):
        for bad in ({"number": 0}, {"number": None}, {"number": 1, "level": "xx"}, {"number": 1, "red": "abc"}, {"number": 1, "red": "1 2 3 4 5"}, {"number": 1, "red": "254", "blue": "254"},
                    {"number": 1, "red_score": 5}, {"number": 1, "red_score": -1, "blue_score": 2}, {"number": 1, "scheduled_at": "noon"}):
            self.assertEqual(self.api("lead", "POST", self.base + "/matches", bad).status_code, 400, bad)
        self.assertEqual(self.count("comp_matches"), 0)
        self.assertEqual(self.api("lead", "POST", self.base + "/matches", {"level": "sf", "number": 5, "red": "6962", "blue": "254", "red_score": 9, "blue_score": 9}).json["our_result"], "tied")
        self.assertEqual(self.api("lead", "POST", self.base + "/matches", {"level": "sf", "number": 5}).status_code, 400)
        self.assertEqual(self.api("lead", "PUT", self.base + "/teams/hello", {}).status_code, 400)
        self.assertEqual(self.api("captain", "DELETE", self.base + "/teams/254").status_code, 400)  # it's in a match
        FakeTBA.answers["matches"] += [game("sf", 1, (6962,), (8,), set_number=5), game("sf", 2, (6962,), (8,), set_number=6), game("f", 2, (6962,), (8,))]
        self.sync()
        self.assertEqual([x["name"] for x in self.found()["matches"]][3:], ["Playoff 5", "Playoff 6 replay 1", "Final 2"])
        self.assertEqual(self.api("captain", "DELETE", self.base).status_code, 200)
        self.assertEqual([self.count(t) for t in ("comp_matches", "comp_teams", "comp_tba")], [0, 0, 0])

    def test_without_a_key_or_event(self):
        with mock.patch("env.TBA_API_KEY", ""):
            self.look()
            self.assertIn("TBA_API_KEY", self.web("lead").get(f"/comp/{self.id}/matches").get_data(as_text=True))
            self.assertNotIn("TBA_API_KEY", self.web("member").get(f"/comp/{self.id}/matches").get_data(as_text=True))
            self.assertEqual(self.api("lead", "POST", self.base + "/matches/update").status_code, 400)
        self.api("captain", "PATCH", self.base, {"tba_event_key": ""})
        self.look()
        self.assertEqual(FakeTBA.asked, [])
        self.assertEqual(self.api("lead", "POST", self.base + "/matches", {"number": 1, "red": "6962"}).status_code, 200)
        self.assertIn("Our next match", self.web("member").get(f"/comp/{self.id}").get_data(as_text=True))


del Base  # or its tests would run here again

if __name__ == "__main__":
    unittest.main()
