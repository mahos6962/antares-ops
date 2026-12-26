"""Signing in and out: a session has to really end, even for someone who kept a copy of the cookie."""
import time
import unittest
from unittest import mock

from tests.test_comp import A  # sets up the throwaway database first
from dashboard import auth


@mock.patch.object(auth, "EMAIL_LOGIN", True)
class SessionTest(unittest.TestCase):
    def setUp(self):
        self.c = A.connect()
        self.c.execute("DELETE FROM members")
        self.add("captain", "captain")
        self.add("member")

    def tearDown(self):
        self.c.close()

    def add(self, name, roles=""):
        i = self.c.execute("INSERT INTO members (name, email, roles) VALUES (?, ?, ?)",
                           (name, f"{name}@test.invalid", roles)).lastrowid
        self.c.commit()
        return i

    def sign_in(self, name, client=None):
        client = client or A.app.test_client()
        self.assertEqual(client.post("/login", data={"email": f"{name}@test.invalid"}).location, "/")
        return client

    def copy(self, client):
        """Another browser with the same cookie."""
        other = A.app.test_client()
        other.set_cookie("session", client.get_cookie("session").value)
        return other

    def signed_in(self, client):
        r = client.get("/api-access")
        self.assertIn((r.status_code, r.location), ((200, None), (302, "/login")))
        return r.status_code == 200

    def count(self):
        return self.c.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]

    def test_logging_out_ends_copies_of_the_cookie_but_not_other_browsers(self):
        phone, laptop = self.sign_in("member"), self.sign_in("member")
        stolen = self.copy(phone)
        self.assertTrue(self.signed_in(stolen))
        phone.get("/logout")
        self.assertFalse(self.signed_in(phone))
        self.assertFalse(self.signed_in(stolen))
        self.assertTrue(self.signed_in(laptop))

    def test_a_removed_members_cookie_never_becomes_the_next_member(self):
        old = self.add("leaver")
        leaver, captain = self.sign_in("leaver"), self.sign_in("captain")
        captain.post(f"/roster/{old}/delete")
        self.assertFalse(self.signed_in(leaver))
        self.assertEqual(self.add("newcaptain", "captain"), old)  # SQLite gives out the same id again
        self.assertFalse(self.signed_in(leaver))
        self.assertTrue(self.signed_in(self.sign_in("newcaptain")))

    def test_sessions_end_after_30_days_even_if_used(self):
        client, start = self.sign_in("member"), time.time()
        with mock.patch.object(auth.time, "time", return_value=start + 29 * 86400):
            self.assertTrue(self.signed_in(client))
            kept = self.copy(client)  # the cookie was just renewed, so only the server's own limit ends it
        with mock.patch.object(auth.time, "time", return_value=start + 30 * 86400 + 5):
            self.assertFalse(self.signed_in(kept))
            self.sign_in("captain")
        self.assertEqual(self.count(), 1)  # signing in clears out expired ones

    def test_signing_in_again_replaces_the_session(self):
        client = self.sign_in("member")
        stolen = self.copy(client)
        self.sign_in("captain", client)
        self.assertFalse(self.signed_in(stolen))
        self.assertEqual(self.count(), 1)

    def test_old_cookies_made_up_ids_and_stored_hashes_dont_work(self):
        member = self.c.execute("SELECT id FROM members").fetchone()[0]
        self.sign_in("member")
        stored = self.c.execute("SELECT id_hash FROM sessions").fetchone()[0]
        for values in ({"member_id": member}, {"sid": "made-up"}, {"sid": stored}):
            client = A.app.test_client()
            with client.session_transaction() as s:
                s.update(values)
            self.assertFalse(self.signed_in(client), values)


if __name__ == "__main__":
    unittest.main()
