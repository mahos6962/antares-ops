"""Signing in, who the current person is, "view as", and what protects pages and the API.

Pages use @require_role(...), API endpoints use @api_auth. Another way to sign in belongs here.
"""
import base64
import hashlib
import json
import secrets
import time
import urllib.parse
import urllib.request
from datetime import datetime
from functools import wraps

from flask import abort, flash, g, redirect, render_template, request, session, url_for

import env
from env import GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, PUBLIC_URL
from .api import api_error
from .core import app, log, now
from .database import db
from .roles import has_role


def real_member():
    """Whoever is signed in, ignoring any 'view as' preview."""
    if "real_me" not in g:
        sid = session.get("sid")
        g.real_me = db().execute(
            "SELECT m.* FROM sessions s JOIN members m ON m.id = s.member_id WHERE s.id_hash = ? AND s.expires_at > ?",
            (hash_token(sid), int(time.time()))).fetchone() if sid else None
    return g.real_me


def lead_members():
    return [m for m in db().execute("SELECT * FROM members ORDER BY name") if has_role(m, "lead")]


def preview():
    """A captain's 'view as' mode: None, or (kind, label, member row).

    member / leadership keep the captain's own account but with only that role, so they
    can still RSVP as themselves. lead shows exactly what one subteam lead sees, using
    that lead's account, and is read-only.
    """
    real = real_member()
    view = session.get("view")
    if not view or not has_role(real, "captain"):
        return None
    if view in ("member", "leadership"):
        me = dict(real)
        me["roles"] = "" if view == "member" else "leadership"
        return (view, "a member" if view == "member" else "a leadership member", me)
    if view.startswith("lead:") and view[5:].isdigit():
        lead = db().execute("SELECT * FROM members WHERE id = ?", (int(view[5:]),)).fetchone()
        if lead is not None and has_role(lead, "lead"):
            return ("lead", lead["name"], lead)
    session.pop("view", None)
    return None


def current_member():
    """The member whose view is shown: the signed-in member, or who a captain is previewing."""
    if "me" not in g:
        p = preview()
        g.me = p[2] if p else real_member()
    return g.me


@app.before_request
def read_only_lead_preview():
    """Viewing as a subteam lead can't change anything on their behalf."""
    if request.method != "POST" or request.endpoint in ("view_as", "logout", "login", "google_login", "google_callback") \
            or request.path.startswith("/api/"):
        return None
    p = preview()
    if p and p[0] == "lead":
        flash(f"You're viewing as {p[1]}, which is read-only. Go back to captain view to make changes.")
        back = request.referrer or ""
        return redirect(back if back.startswith(request.host_url) else url_for("index"))
    return None


def require_role(*roles):
    def deco(view):
        @wraps(view)
        def wrapper(*args, **kwargs):
            me = current_member()
            if me is None:
                return redirect(url_for("login"))
            if roles and not has_role(me, *roles):
                abort(403)
            return view(*args, **kwargs)
        return wrapper
    return deco


def hash_token(token):
    return hashlib.sha256(token.encode()).hexdigest()


# Google sign-in (OpenID Connect, authorization-code flow). Set GOOGLE_CLIENT_ID and
# GOOGLE_CLIENT_SECRET to turn it on; then only Google accounts whose email is on the
# roster get in. ALLOW_EMAIL_LOGIN=1 allows email-only logins (bypassing auth), so
# use that only in a development environment.
# Not setting GOOGLE_CLIENT_* nor ALLOW_EMAIL_LOGIN will block all web access
# (API tokens are on a different authentication path)
GOOGLE_ON = bool(GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET)
EMAIL_LOGIN = env.ALLOW_EMAIL_LOGIN
GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
if not GOOGLE_ON:
    if EMAIL_LOGIN:
        log.warning("Google sign-in is off (GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET not set); "
                "anyone can sign in as any roster email.")
    else:
        log.warning("No logins possible - both Google and email-only are disabled.")


def google_redirect_uri():
    path = url_for("google_callback")
    return PUBLIC_URL + path if PUBLIC_URL else url_for("google_callback", _external=True)


def google_exchange(code):
    """Trade the authorization code for Google's ID token claims (a dict)."""
    body = urllib.parse.urlencode({"code": code, "client_id": GOOGLE_CLIENT_ID,
                                   "client_secret": GOOGLE_CLIENT_SECRET,
                                   "redirect_uri": google_redirect_uri(),
                                   "grant_type": "authorization_code"}).encode()
    req = urllib.request.Request(GOOGLE_TOKEN_URL, data=body,
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=10) as res:
        id_token = json.load(res)["id_token"]
    # The token came straight from Google over TLS in exchange for our client secret,
    # so (per OpenID Connect Core 3.1.3.7) its claims can be read without checking the signature.
    payload = id_token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


def google_claims_error(claims, nonce):
    """Why these ID token claims can't be trusted, or None if they're fine."""
    if claims.get("iss") not in ("accounts.google.com", "https://accounts.google.com"):
        return "issuer"
    aud = claims.get("aud")
    if aud != GOOGLE_CLIENT_ID and not (isinstance(aud, list) and GOOGLE_CLIENT_ID in aud):
        return "audience"
    if not nonce or claims.get("nonce") != nonce:
        return "nonce"
    if int(claims.get("exp", 0)) < datetime.now().timestamp():
        return "expired"
    if claims.get("email_verified") not in (True, "true"):
        return "unverified email"
    return None


def sign_in(member):
    """Start a session. It's kept in the database, so signing out or removing the member really ends it.
    It lasts PERMANENT_SESSION_LIFETIME from now, however often it's used."""
    sign_out()
    sid, at = secrets.token_urlsafe(32), int(time.time())
    db().execute("DELETE FROM sessions WHERE expires_at <= ?", (at,))
    db().execute("INSERT INTO sessions (id_hash, member_id, expires_at) VALUES (?, ?, ?)",
                 (hash_token(sid), member["id"], at + int(app.permanent_session_lifetime.total_seconds())))
    db().commit()
    session.permanent = True
    session["sid"] = sid


def sign_out():
    if session.get("sid"):
        db().execute("DELETE FROM sessions WHERE id_hash = ?", (hash_token(session["sid"]),))
        db().commit()
    session.clear()


# ---------------------------------------------------------------- sign-in and tokens
@app.route("/login", methods=["GET", "POST"])
def login():
    """Sign in with Google (when configured), or with a roster email for local testing."""
    if request.method == "GET":
        return render_template("login.html", google_on=GOOGLE_ON, email_login=EMAIL_LOGIN)
    if not EMAIL_LOGIN:
        flash("Sign in with your Google account.")
        return redirect(url_for("login"))
    email = request.form.get("email", "").strip().lower()
    member = db().execute("SELECT * FROM members WHERE email = ?", (email,)).fetchone()
    if member is None:
        flash("That email isn't on the team roster. Ask a captain to add you.")
        return render_template("login.html", email=email, google_on=GOOGLE_ON, email_login=EMAIL_LOGIN), 403
    sign_in(member)
    return redirect(url_for("index"))


@app.get("/login/google")
def google_login():
    if not GOOGLE_ON:
        abort(404)
    session["google_state"] = secrets.token_urlsafe(24)
    session["google_nonce"] = secrets.token_urlsafe(24)
    return redirect(GOOGLE_AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": GOOGLE_CLIENT_ID, "redirect_uri": google_redirect_uri(), "response_type": "code",
        "scope": "openid email profile", "state": session["google_state"], "nonce": session["google_nonce"],
        "prompt": "select_account"}))


@app.get("/auth/google/callback")
def google_callback():
    if not GOOGLE_ON:
        abort(404)
    state, nonce = session.pop("google_state", None), session.pop("google_nonce", None)
    if request.args.get("error"):
        flash("Google sign-in was cancelled.")
        return redirect(url_for("login"))
    if not state or not secrets.compare_digest(request.args.get("state", ""), state) or not request.args.get("code"):
        flash("That sign-in link expired. Please try again.")
        return redirect(url_for("login"))
    try:
        claims = google_exchange(request.args["code"])
    except Exception:  # network trouble, a reused code, a bad secret...
        log.exception("Google token exchange failed")
        flash("Couldn't reach Google to finish signing in. Please try again.")
        return redirect(url_for("login"))
    problem = google_claims_error(claims, nonce)
    if problem:
        log.warning("Rejected Google ID token: %s", problem)
        flash("Google sign-in couldn't be verified. Please try again.")
        return redirect(url_for("login"))
    email = claims.get("email", "").strip().lower()
    member = db().execute("SELECT * FROM members WHERE email = ?", (email,)).fetchone()
    if member is None:
        flash(f"{email} isn't on the team roster. Sign in with the Google account for your roster email, "
              "or ask a captain to add you.")
        return redirect(url_for("login"))
    sign_in(member)
    return redirect(url_for("index"))


@app.get("/logout")
def logout():
    sign_out()
    return redirect(url_for("login"))


@app.post("/view")
def view_as():
    """Captains preview the app as a member, a leadership member, or a given subteam lead."""
    if not has_role(real_member(), "captain"):
        abort(403)
    kind = request.form.get("as", "")
    if kind in ("member", "leadership"):
        session["view"] = kind
    elif kind == "lead":
        lead_id = request.form.get("lead_id", "")
        if not any(str(m["id"]) == lead_id for m in lead_members()):
            flash("Pick a subteam lead to view as.")
            return redirect(request.referrer or url_for("index"))
        session["view"] = f"lead:{lead_id}"
    else:
        session.pop("view", None)
    return redirect(url_for("index"))


def list_people():
    return db().execute("SELECT * FROM members ORDER BY name").fetchall()


@app.get("/api-access")
@require_role()
def api_access():
    tokens = db().execute("SELECT * FROM api_tokens WHERE member_id = ? ORDER BY created_at DESC",
                          (current_member()["id"],)).fetchall()
    return render_template("api_access.html", tokens=tokens, new_token=session.pop("new_token", None),
                           active="api")


@app.get("/profile")
def profile():  # old link
    return redirect(url_for("api_access"))


@app.post("/profile/tokens")
@require_role()
def token_create():
    token = "ant_" + secrets.token_urlsafe(32)
    label = request.form.get("label", "").strip()[:60] or "MCP"
    db().execute("INSERT INTO api_tokens (member_id, token_hash, label, created_at) VALUES (?, ?, ?, ?)",
                 (current_member()["id"], hash_token(token), label, now()))
    db().commit()
    session["new_token"] = token  # shown once on the next page load
    return redirect(url_for("api_access"))


@app.post("/profile/tokens/<int:token_id>/delete")
@require_role()
def token_delete(token_id):
    db().execute("DELETE FROM api_tokens WHERE id = ? AND member_id = ?", (token_id, current_member()["id"]))
    db().commit()
    flash("Token revoked.")
    return redirect(url_for("api_access"))


def api_auth(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        header = request.headers.get("Authorization", "")
        token = header[7:].strip() if header.lower().startswith("bearer ") else ""
        row = db().execute(
            "SELECT m.*, t.id AS token_id FROM api_tokens t JOIN members m ON m.id = t.member_id "
            "WHERE t.token_hash = ?", (hash_token(token),)).fetchone() if token else None
        if row is None:
            return api_error(401, "Missing or invalid bearer token. Create one on the API page (/api-access).")
        db().execute("UPDATE api_tokens SET last_used_at = ? WHERE id = ?", (now(), row["token_id"]))
        db().commit()
        g.me = row
        return view(*args, **kwargs)
    return wrapper
