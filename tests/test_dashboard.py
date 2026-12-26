"""Checks on how the dashboard is put together."""
import ast
import os
import pathlib
import subprocess
import sys
import unittest

from tests.test_comp import A  # sets up the throwaway database first

FOLDER = pathlib.Path(__file__).parent.parent / "dashboard"


class DashboardTest(unittest.TestCase):
    def test_session_cookie_is_secure_only_when_the_public_url_is_https(self):
        code = "from dashboard import app; print(app.config['SESSION_COOKIE_SECURE'])"  # settings are read once, so start fresh
        for url, secure in (("https://dashboard.example.org", "True"), ("http://localhost:8000", "False"), ("", "False")):
            out = subprocess.run([sys.executable, "-c", code], cwd=FOLDER.parent, env={**os.environ, "PUBLIC_URL": url},
                                 capture_output=True, text=True, check=True).stdout
            self.assertEqual(out.strip(), secure, url)

    def test_app_wont_start_without_a_secret_key(self):
        for key in ("", "  "):
            run = subprocess.run([sys.executable, "-c", "import dashboard"], cwd=FOLDER.parent,
                                 env={**os.environ, "SECRET_KEY": key}, capture_output=True, text=True)
            self.assertNotEqual(run.returncode, 0)
            self.assertIn("SECRET_KEY is not set", run.stderr)

    def test_every_api_route_is_described(self):
        spec = A.app.test_client().get("/api/openapi.json").json["paths"]
        have = {(p, k.upper()) for p, ops in spec.items() for k in ops}
        real = {(r.rule.replace("<int:", "{").replace(">", "}"), v) for r in A.app.url_map.iter_rules()
                if r.rule.startswith("/api/") and not r.rule.startswith("/api/comp/") and r.rule != "/api/openapi.json"
                for v in r.methods - {"HEAD", "OPTIONS"}}
        self.assertEqual(have, real)

    def test_no_import_loops_and_every_file_is_loaded(self):
        uses = {}
        for f in FOLDER.glob("*.py"):
            found = [n for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))) if isinstance(n, ast.ImportFrom) and n.level == 1]
            uses[f.stem] = {n.module for n in found if n.module} | {a.name for n in found if not n.module for a in n.names}
        loaded, todo = set(), ["__init__"]
        while todo:
            name = todo.pop()
            if name not in loaded:
                loaded.add(name)
                todo += uses[name]
        self.assertEqual(loaded, set(uses))
        while uses:  # keep taking away files that need nothing that's left
            free = [name for name, needs in uses.items() if not needs & set(uses)]
            self.assertTrue(free, f"These import each other in a loop: {sorted(uses)}")
            for name in free:
                del uses[name]


if __name__ == "__main__":
    unittest.main()
