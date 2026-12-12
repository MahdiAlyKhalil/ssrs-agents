"""Local accounts + role-based access. Passwords: PBKDF2-SHA256 (stdlib), sessions: signed cookie."""
import hashlib
import hmac
import os
import re
import secrets
import time

from fastapi import Request
from fastapi.responses import RedirectResponse, PlainTextResponse

from . import db
from .config import DATA

ROLES = ["viewer", "member", "approver", "admin"]
RANK = {r: i for i, r in enumerate(ROLES)}
PUBLIC = re.compile(r"^/(login|logout|setup|static/)")

# first matching rule wins: (method or *, path regex, minimum role)
RULES = [
    ("POST", r"^/account", "viewer"),
    ("*", r"^/(users|new-agent|sqllog|usage)", "admin"),     # sqllog shows what everyone asks
    ("*", r"^/agents/\d+/", "admin"),         # chats with the other agents are technical logs; people use /chat
    ("POST", r"^/(library/reindex|reportusage/sync)", "admin"),
    ("POST", r"^/approvals/", "approver"),
    ("POST", r"^/publishing/", "approver"),
    ("POST", r"^/(knowledge|scorecard)/", "approver"),
    ("POST", r".*", "member"),
    ("*", r".*", "viewer"),
]
_fails = {}


def secret_key():
    p = DATA / "secret.key"
    if not p.exists():
        p.write_text(secrets.token_hex(32))
    return p.read_text().strip()


def hash_pw(pw, salt=None):
    salt = salt or secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), 300_000).hex()
    return f"pbkdf2${salt}${h}"


def check_pw(pw, stored):
    try:
        _, salt, h = stored.split("$")
    except ValueError:
        return False
    return hmac.compare_digest(hash_pw(pw, salt).split("$")[2], h)


def user_count():
    return db.one("select count(*) n from users")["n"]


def create_user(username, password, role, display=""):
    username = username.strip().lower()
    if not re.fullmatch(r"[a-z0-9._-]{2,40}", username):
        raise ValueError("Username: 2-40 chars, letters/digits/._-")
    if len(password) < 10:
        raise ValueError("Password must be at least 10 characters")
    if role not in ROLES:
        raise ValueError("Bad role")
    if db.one("select id from users where username=?", (username,)):
        raise ValueError("User already exists")
    return db.x("insert into users(username,display,pw_hash,role,created) values(?,?,?,?,?)",
                (username, display or username, hash_pw(password), role, db.now()))


def login(username, password):
    """Returns (user or None, error)."""
    username = username.strip().lower()
    f = _fails.get(username, (0, 0))
    if f[0] >= 5 and time.time() - f[1] < 120:
        return None, "Too many failed attempts. Wait 2 minutes."
    u = db.one("select * from users where username=? and active=1", (username,))
    if not u or not check_pw(password, u["pw_hash"]):
        _fails[username] = (f[0] + 1, time.time())
        return None, "Wrong username or password."
    _fails.pop(username, None)
    db.x("update users set last_login=? where id=?", (db.now(), u["id"]))
    return u, ""


def required_role(method, path):
    for m, rx, role in RULES:
        if (m == "*" or m == method) and re.search(rx, path):
            return role
    return "admin"


def can(user, role):
    return bool(user) and RANK[user["role"]] >= RANK[role]


def _is_local(request):
    return request.client and request.client.host in ("127.0.0.1", "::1")


async def middleware(request: Request, call_next):
    path = request.url.path
    request.state.user = None
    if PUBLIC.match(path):
        if path.startswith("/setup") and (user_count() > 0 or not _is_local(request)):
            return RedirectResponse("/login")
        return await call_next(request)
    if user_count() == 0:
        return RedirectResponse("/setup" if _is_local(request) else "/login")
    uid = request.session.get("uid")
    u = db.one("select * from users where id=? and active=1", (uid,)) if uid else None
    if not u or request.session.get("pwv") != u["pw_hash"][-12:]:   # password change logs out other sessions
        request.session.clear()
        if request.headers.get("HX-Request"):
            return PlainTextResponse("login required", status_code=401, headers={"HX-Redirect": "/login"})
        return RedirectResponse(f"/login?next={path}")
    request.state.user = u
    need = required_role(request.method, path)
    if not can(u, need):
        return PlainTextResponse(f"Forbidden: needs role '{need}' (you are '{u['role']}')", status_code=403)
    return await call_next(request)


def start_session(request, u):
    request.session.clear()
    request.session["uid"] = u["id"]
    request.session["pwv"] = u["pw_hash"][-12:]
