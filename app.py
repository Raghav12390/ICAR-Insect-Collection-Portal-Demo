import os, io, re, csv, time, math, sqlite3, uuid, zipfile, tempfile, secrets, mimetypes
from datetime import datetime, timedelta
from functools import wraps
from urllib.parse import urlparse
from werkzeug.security import generate_password_hash, check_password_hash
import json
from ann_export import image_size, render_annotated, build_coco, build_yolo, csv_rows
from flask import (Flask, g, render_template, request, redirect, url_for, session,
                   flash, jsonify, send_from_directory, send_file, abort, Response)

BASE = os.path.dirname(os.path.abspath(__file__))
UPLOAD = os.path.join(BASE, "uploads")
THUMBS = os.path.join(UPLOAD, "thumbs")
LOGS = os.path.join(BASE, "logs")
DB = os.path.join(BASE, "pestdb.sqlite3")
ALLOWED = {"jpg", "jpeg", "png", "webp"}
PER_PAGE = 24
ZIP_MAX = 500
CLASS_COLORS = ["#e6194b", "#3cb44b", "#4363d8", "#f58231", "#911eb4", "#00a6a6",
                "#d4a000", "#f032e6", "#7a9a01", "#9a6324", "#ff6f91", "#2a9df4"]

def persistent_secret(filename, make):
    """Create a random secret once and keep it in a file, so sessions survive restarts."""
    path = os.path.join(BASE, filename)
    if os.path.exists(path):
        v = open(path, encoding="utf-8").read().strip()
        if v:
            return v
    v = make()
    open(path, "w", encoding="utf-8").write(v)
    return v

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY") or persistent_secret("secret.key", lambda: secrets.token_hex(32))
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024 * 1024  # 1 GB per upload batch
app.permanent_session_lifetime = timedelta(days=14)
app.config["SESSION_COOKIE_SECURE"] = os.environ.get("HTTPS") == "1"      # set HTTPS=1 when served over https
if os.environ.get("TRUST_PROXY") == "1":                                   # set TRUST_PROXY=1 behind IIS / nginx / Caddy
    from werkzeug.middleware.proxy_fix import ProxyFix
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
mimetypes.add_type("application/manifest+json", ".webmanifest")
PREVIEWS = os.path.join(UPLOAD, "previews")
PREVIEW_PX = 1600            # longest side of the reduced-size photo that every member can view
MEMBERS_CAN_EDIT_ALL = os.environ.get("MEMBERS_CAN_EDIT_ALL") == "1"
os.makedirs(THUMBS, exist_ok=True)
os.makedirs(PREVIEWS, exist_ok=True)

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, email TEXT UNIQUE NOT NULL,
  password_hash TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS images(
  id INTEGER PRIMARY KEY AUTOINCREMENT, serial_no TEXT UNIQUE, file_name TEXT NOT NULL,
  original_name TEXT, uploaded_by INTEGER NOT NULL REFERENCES users(id), uploaded_at TEXT NOT NULL,
  crop TEXT, pest_species TEXT, life_stage TEXT, location TEXT, collected_date TEXT, notes TEXT);
CREATE TABLE IF NOT EXISTS annotations(
  id INTEGER PRIMARY KEY AUTOINCREMENT, image_id INTEGER NOT NULL REFERENCES images(id) ON DELETE CASCADE,
  annotator_id INTEGER NOT NULL REFERENCES users(id), label TEXT NOT NULL,
  x REAL, y REAL, w REAL, h REAL, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_ann_image ON annotations(image_id);
CREATE INDEX IF NOT EXISTS idx_img_user ON images(uploaded_by);
CREATE TABLE IF NOT EXISTS specimens(
  id INTEGER PRIMARY KEY AUTOINCREMENT, catalog_no TEXT UNIQUE,
  scientific_name TEXT NOT NULL, vernacular_name TEXT, order_name TEXT, family TEXT, associated_taxa TEXT,
  life_stage TEXT, sex TEXT, individual_count INTEGER, recorded_by TEXT, event_date TEXT, sampling_protocol TEXT,
  country TEXT, state_province TEXT, county TEXT, locality TEXT,
  decimal_latitude REAL, decimal_longitude REAL, elevation REAL,
  identified_by TEXT, date_identified TEXT, occurrence_remarks TEXT,
  created_by INTEGER NOT NULL REFERENCES users(id), created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_spec_name ON specimens(scientific_name);
CREATE TABLE IF NOT EXISTS download_requests(
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL REFERENCES users(id), reason TEXT,
  status TEXT NOT NULL DEFAULT 'pending', created_at TEXT NOT NULL, decided_by INTEGER, decided_at TEXT);
CREATE TABLE IF NOT EXISTS download_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL REFERENCES users(id),
  what TEXT, detail TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS classes(
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE COLLATE NOCASE,
  color TEXT NOT NULL, created_at TEXT);
"""

def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB, timeout=30)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db

@app.teardown_appcontext
def close_db(_):
    d = g.pop("db", None)
    if d:
        d.close()

with sqlite3.connect(DB, timeout=30) as _c:
    _c.execute("PRAGMA journal_mode=WAL")
    _c.executescript(SCHEMA)
    if "specimen_id" not in [r[1] for r in _c.execute("PRAGMA table_info(images)")]:
        _c.execute("ALTER TABLE images ADD COLUMN specimen_id INTEGER REFERENCES specimens(id)")
    _c.execute("CREATE INDEX IF NOT EXISTS idx_img_spec ON images(specimen_id)")
    # accounts: older versions only stored a name; add the columns needed for real logins
    _ucols = [r[1] for r in _c.execute("PRAGMA table_info(users)")]
    for _n, _d in (("username", "TEXT"), ("role", "TEXT DEFAULT 'member'"), ("status", "TEXT DEFAULT 'active'"),
                   ("can_download", "INTEGER DEFAULT 0"), ("can_annotate", "INTEGER DEFAULT 0"), ("must_change", "INTEGER DEFAULT 0"), ("last_login", "TEXT")):
        if _n not in _ucols:
            _c.execute(f"ALTER TABLE users ADD COLUMN {_n} {_d}")
    _taken = {r[0] for r in _c.execute("SELECT username FROM users WHERE username IS NOT NULL AND username<>''")}
    for _id, _name in _c.execute("SELECT id, name FROM users WHERE username IS NULL OR username=''").fetchall():
        _u = re.sub(r"[^a-z0-9]+", ".", _name.lower()).strip(".") or f"user{_id}"
        if _u in _taken:
            _u = f"{_u}{_id}"
        _taken.add(_u)
        _c.execute("UPDATE users SET username=?, role='member', status='active' WHERE id=?", (_u, _id))
    _c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_username ON users(username)")
    # label classes: every label that already exists on a box becomes a class with a fixed colour
    _have = {r[0].lower() for r in _c.execute("SELECT name FROM classes")}
    for (_lab,) in _c.execute("SELECT label FROM annotations GROUP BY label COLLATE NOCASE ORDER BY MIN(id)").fetchall():
        if _lab and _lab.lower() not in _have:
            _c.execute("INSERT OR IGNORE INTO classes(name,color,created_at) VALUES(?,?,?)",
                       (_lab, CLASS_COLORS[len(_have) % len(CLASS_COLORS)], datetime.now().isoformat()))
            _have.add(_lab.lower())

# ---------- accounts: password login, roles, download permission ----------
SESSION_VERSION = 2
FAILS = {}
USER_RE = re.compile(r"^[a-z0-9._-]{3,30}$")

@app.before_request
def load_user():
    g.user = None
    if request.endpoint in (None, "static"):
        return
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):       # refuse forms posted from other websites
        origin = request.headers.get("Origin") or request.headers.get("Referer")
        if origin and urlparse(origin).netloc != request.host:
            abort(403)
    uid = session.get("uid")
    if not uid:
        return
    u = (db().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
         if session.get("v") == SESSION_VERSION else None)
    if u and u["status"] == "active" and u["password_hash"]:
        g.user = u
    else:
        session.clear()
        return
    if u["must_change"] and request.endpoint not in ("account", "logout"):
        return redirect(url_for("account"))

def may_download(u):
    return bool(u and u["status"] == "active" and (u["role"] == "admin" or u["can_download"]))

def may_annotate(u):
    return bool(u and u["status"] == "active" and (u["role"] == "admin" or u["can_annotate"]))

def may_edit(u, owner_id):
    """Administrators, the person who added the record, or everyone if MEMBERS_CAN_EDIT_ALL=1."""
    return bool(u and u["status"] == "active" and (u["role"] == "admin" or MEMBERS_CAN_EDIT_ALL or owner_id == u["id"]))

@app.after_request
def security_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    return resp

_WARN = re.compile(r"cannot|can't|not |wrong|too many|must|please|only |needs|could not|do not|already|error|nothing|at least|disabled|waiting|no photos|denied|looks wrong|used", re.I)

def flash_kind(msg):
    """Amber for things that need attention, green for confirmations."""
    return "" if _WARN.search(msg or "") else "ok"

@app.context_processor
def inject_user():
    u = g.get("user")
    pending = 0
    if u and u["role"] == "admin":
        pending = (db().execute("SELECT COUNT(*) FROM users WHERE status='pending'").fetchone()[0] +
                   db().execute("SELECT COUNT(*) FROM download_requests WHERE status='pending'").fetchone()[0])
    return dict(me=u, is_admin=bool(u and u["role"] == "admin"), can_download=may_download(u), can_annotate=may_annotate(u),
                pending_count=pending, flash_kind=flash_kind)

def login_required(f):
    @wraps(f)
    def wrapper(*a, **kw):
        if not g.get("user"):
            nxt = request.full_path.rstrip("?") if request.method == "GET" else url_for("specimens")
            return redirect(url_for("login", next=nxt))
        return f(*a, **kw)
    return wrapper

def admin_required(f):
    @wraps(f)
    @login_required
    def wrapper(*a, **kw):
        if g.user["role"] != "admin":
            abort(403)
        return f(*a, **kw)
    return wrapper

def download_required(f):
    """Downloads need permission from the PI / an administrator, and every download is logged."""
    @wraps(f)
    @login_required
    def wrapper(*a, **kw):
        if not may_download(g.user):
            flash("Downloading data needs approval from the PI or an administrator. You can ask for it here.")
            return redirect(url_for("request_download"))
        detail = request.full_path.rstrip("?")
        if request.method == "POST":
            detail += f" ({len(request.form.getlist('ids'))} photos selected)"
        db().execute("INSERT INTO download_log(user_id, what, detail, created_at) VALUES(?,?,?,?)",
                     (g.user["id"], request.endpoint, detail[:300], datetime.now().isoformat()))
        db().commit()
        return f(*a, **kw)
    return wrapper

def safe_next(n):
    return n if n and n.startswith("/") and not n.startswith("//") else url_for("specimens")

def csv_safe(v):
    """Stop spreadsheet programs from running user-typed text such as =HYPERLINK(...) as a formula."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v

def csv_row(row):
    return [csv_safe(x) for x in row]

def xl_sanitize(wb):
    """openpyxl turns any text starting with '=' into a live formula; force such cells back to plain text."""
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for c in row:
                if c.data_type == "f":
                    c.data_type = "s"

def too_many(key):
    now = time.time()
    FAILS[key] = [t for t in FAILS.get(key, []) if now - t < 600]
    return len(FAILS[key]) >= 5

def check_new_account(name, username, pw, pw2):
    errs = []
    if len(name) < 2:
        errs.append("Please enter your full name.")
    if not USER_RE.match(username):
        errs.append("Username must be 3 to 30 characters: small letters, numbers, dot, dash or underscore.")
    if len(pw) < 8:
        errs.append("Password must be at least 8 characters.")
    if pw != pw2:
        errs.append("The two passwords do not match.")
    return errs

def start_session(u):
    session.clear()
    session.update(uid=u["id"], name=u["name"], v=SESSION_VERSION)
    session.permanent = True
    db().execute("UPDATE users SET last_login=? WHERE id=?", (datetime.now().isoformat(), u["id"]))
    db().commit()

def admin_exists():
    return db().execute("SELECT COUNT(*) FROM users WHERE role='admin' AND status='active' AND password_hash<>''").fetchone()[0] > 0

@app.route("/welcome")
def welcome_old():
    return redirect(url_for("login"))

@app.route("/login", methods=["GET", "POST"])
def login():
    if g.user:
        return redirect(url_for("specimens"))
    if not admin_exists():
        return redirect(url_for("setup"))
    if request.method == "POST":
        ident = request.form.get("username", "").strip().lower()
        pw = request.form.get("password", "")
        key = f"{ident}|{request.remote_addr}"
        if too_many(key):
            flash("Too many wrong attempts. Please wait 10 minutes and try again.")
        else:
            u = db().execute("SELECT * FROM users WHERE lower(username)=? OR lower(email)=?", (ident, ident)).fetchone()
            ok = bool(u and u["password_hash"] and check_password_hash(u["password_hash"], pw))
            if not ok:
                FAILS.setdefault(key, []).append(time.time())
                flash("Wrong username or password.")
            elif u["status"] == "pending":
                flash("Your account is waiting for approval by an administrator.")
            elif u["status"] != "active":
                flash("This account has been disabled. Please contact an administrator.")
            else:
                FAILS.pop(key, None)
                start_session(u)
                return redirect(safe_next(request.args.get("next", "")))
    return render_template("login.html")

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))

@app.route("/setup", methods=["GET", "POST"])
def setup():
    """First start only: create the first administrator (allowed only on the server computer itself)."""
    if admin_exists():
        return redirect(url_for("login"))
    if request.remote_addr not in ("127.0.0.1", "::1"):
        return render_template("error.html", title="Setup not finished",
                               msg="The first administrator must be created on the server computer itself. "
                                   "Ask the lab in-charge to open http://localhost on that computer.", tech=""), 403
    errors = []
    if request.method == "POST":
        name = " ".join(request.form.get("name", "").split())[:60]
        username = request.form.get("username", "").strip().lower()
        pw, pw2 = request.form.get("password", ""), request.form.get("password2", "")
        errors = check_new_account(name, username, pw, pw2)
        old = db().execute("SELECT * FROM users WHERE lower(username)=?", (username,)).fetchone()
        if old and old["password_hash"]:
            errors.append("That username is already used.")
        if not errors:
            now = datetime.now().isoformat()
            if old:      # an account created by the older name-only version: take it over, keeping its photos
                db().execute("UPDATE users SET name=?, password_hash=?, role='admin', status='active', can_download=1, must_change=0 WHERE id=?",
                             (name, generate_password_hash(pw), old["id"]))
                uid = old["id"]
            else:
                uid = db().execute("INSERT INTO users(name,email,password_hash,created_at,username,role,status,can_download) VALUES(?,?,?,?,?,?,?,?)",
                                   (name, f"{username}@local", generate_password_hash(pw), now, username, "admin", "active", 1)).lastrowid
            db().commit()
            start_session(db().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone())
            flash("Administrator account created. You are logged in.")
            return redirect(url_for("admin"))
    return render_template("setup.html", errors=errors, f=request.form)

@app.route("/register", methods=["GET", "POST"])
def register():
    if g.user:
        return redirect(url_for("specimens"))
    errors = []
    if request.method == "POST":
        name = " ".join(request.form.get("name", "").split())[:60]
        username = request.form.get("username", "").strip().lower()
        email = request.form.get("email", "").strip().lower()
        pw, pw2 = request.form.get("password", ""), request.form.get("password2", "")
        errors = check_new_account(name, username, pw, pw2)
        if email and "@" not in email:
            errors.append("The email address looks wrong.")
        if not errors and db().execute("SELECT 1 FROM users WHERE lower(username)=? OR lower(email)=?",
                                       (username, email or f"{username}@local")).fetchone():
            errors.append("That username or email is already used.")
        if not errors:
            db().execute("INSERT INTO users(name,email,password_hash,created_at,username,role,status,can_download) VALUES(?,?,?,?,?,?,?,?)",
                         (name, email or f"{username}@local", generate_password_hash(pw), datetime.now().isoformat(),
                          username, "member", "pending", 0))
            db().commit()
            flash("Account created. An administrator must approve it before you can log in.")
            return redirect(url_for("login"))
    return render_template("register.html", errors=errors, f=request.form)

@app.route("/account", methods=["GET", "POST"])
@login_required
def account():
    if request.method == "POST":
        cur, new, new2 = (request.form.get(k, "") for k in ("current", "new", "new2"))
        if not check_password_hash(g.user["password_hash"], cur):
            flash("Your current password is not correct.")
        elif len(new) < 8:
            flash("The new password must be at least 8 characters.")
        elif new != new2:
            flash("The two new passwords do not match.")
        elif new == cur:
            flash("Please choose a different password from the old one.")
        else:
            db().execute("UPDATE users SET password_hash=?, must_change=0 WHERE id=?", (generate_password_hash(new), g.user["id"]))
            db().commit()
            flash("Password changed.")
            return redirect(url_for("specimens"))
    return render_template("account.html", forced=bool(g.user["must_change"]))

@app.route("/request-download", methods=["GET", "POST"])
@login_required
def request_download():
    if may_download(g.user):
        flash("You already have permission to download.")
        return redirect(url_for("specimens"))
    pending = db().execute("SELECT * FROM download_requests WHERE user_id=? AND status='pending'", (g.user["id"],)).fetchone()
    if request.method == "POST" and not pending:
        reason = request.form.get("reason", "").strip()[:500]
        if len(reason) < 5:
            flash("Please write a short reason, for example: for my thesis chapter on whiteflies.")
        else:
            db().execute("INSERT INTO download_requests(user_id, reason, created_at) VALUES(?,?,?)",
                         (g.user["id"], reason, datetime.now().isoformat()))
            db().commit()
            flash("Your request was sent to the PI and the administrators.")
        return redirect(url_for("request_download"))
    last = db().execute("SELECT * FROM download_requests WHERE user_id=? ORDER BY id DESC LIMIT 1", (g.user["id"],)).fetchone()
    return render_template("request_download.html", pending=pending, last=last)

@app.route("/admin")
@admin_required
def admin():
    users = db().execute("""SELECT u.*, (SELECT COUNT(*) FROM images i WHERE i.uploaded_by=u.id) AS n_photos FROM users u
                            ORDER BY (u.status='pending') DESC, (u.role='admin') DESC, lower(u.name)""").fetchall()
    reqs = db().execute("""SELECT r.*, u.name, u.username FROM download_requests r JOIN users u ON u.id=r.user_id
                           WHERE r.status='pending' ORDER BY r.id""").fetchall()
    log = db().execute("""SELECT l.*, u.name, u.username FROM download_log l JOIN users u ON u.id=l.user_id
                          ORDER BY l.id DESC LIMIT 100""").fetchall()
    return render_template("admin.html", users=users, reqs=reqs, log=log)

@app.route("/admin/user/new", methods=["POST"])
@admin_required
def admin_user_new():
    name = " ".join(request.form.get("name", "").split())[:60]
    username = request.form.get("username", "").strip().lower()
    pw = request.form.get("password", "")
    errs = check_new_account(name, username, pw, pw)
    if not errs and db().execute("SELECT 1 FROM users WHERE lower(username)=? OR lower(email)=?", (username, f"{username}@local")).fetchone():
        errs.append("That username is already used.")
    if errs:
        for e in errs:
            flash(e)
        return redirect(url_for("admin"))
    role = "admin" if request.form.get("role") == "admin" else "member"
    db().execute("INSERT INTO users(name,email,password_hash,created_at,username,role,status,can_download,must_change) VALUES(?,?,?,?,?,?,?,?,1)",
                 (name, f"{username}@local", generate_password_hash(pw), datetime.now().isoformat(), username, role, "active",
                  1 if (request.form.get("can_download") or role == "admin") else 0))
    db().commit()
    flash(f"Account '{username}' created. They must change the password when they first log in.")
    return redirect(url_for("admin"))

@app.route("/admin/user/<int:uid>/<action>", methods=["POST"])
@admin_required
def admin_user(uid, action):
    u = db().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    if not u:
        abort(404)
    if uid == g.user["id"] and action in ("disable", "demote", "revoke", "reject"):
        flash("You cannot do that to your own account.")
        return redirect(url_for("admin"))
    if action == "approve" and u["status"] == "pending":
        db().execute("UPDATE users SET status='active' WHERE id=?", (uid,))
        flash(f"{u['name']} approved. They can log in now.")
    elif action == "reject" and u["status"] == "pending":
        db().execute("DELETE FROM users WHERE id=?", (uid,))
        flash("Request rejected and removed.")
    elif action == "disable":
        db().execute("UPDATE users SET status='disabled' WHERE id=?", (uid,))
        flash(f"{u['name']} can no longer log in.")
    elif action == "enable" and u["password_hash"]:
        db().execute("UPDATE users SET status='active' WHERE id=?", (uid,))
        flash(f"{u['name']} can log in again.")
    elif action == "archive":
        if u["role"] == "admin":
            flash("Demote this administrator before archiving the account.")
        elif u["status"] == "archived":
            flash("This account is already archived.")
        else:
            db().execute("UPDATE users SET status='archived' WHERE id=?", (uid,))
            flash(f"{u['name']}'s account was archived. Their photos and annotations were preserved.")
    elif action == "restore":
        if u["status"] == "archived":
            db().execute("UPDATE users SET status='active' WHERE id=?", (uid,))
            flash(f"{u['name']}'s account was restored.")
        else:
            flash("This account is not archived.")
    elif action == "delete":
        if uid == g.user["id"]:
            flash("You cannot permanently delete your own account.")
        elif u["role"] == "admin":
            flash("Demote this administrator before permanently deleting the account.")
        else:
            # Never delete research records or break their ownership/annotation links.
            linked_photos = db().execute(
                "SELECT COUNT(*) FROM images WHERE uploaded_by=?", (uid,)
            ).fetchone()[0]
            linked_annotations = db().execute(
                "SELECT COUNT(*) FROM annotations WHERE annotator_id=?", (uid,)
            ).fetchone()[0]
            linked_specimens = db().execute(
                "SELECT COUNT(*) FROM specimens WHERE created_by=?", (uid,)
            ).fetchone()[0]
            if linked_photos or linked_annotations or linked_specimens:
                flash(
                    f"Cannot permanently delete {u['name']}: this account is linked to "
                    f"{linked_photos} uploaded photo(s), {linked_annotations} annotation(s), "
                    f"and {linked_specimens} specimen record(s). Archive the account instead "
                    "so research records remain intact."
                )
            else:
                # Remove only account-related request/audit rows; research data is never deleted.
                db().execute("DELETE FROM download_requests WHERE user_id=?", (uid,))
                db().execute("DELETE FROM download_log WHERE user_id=?", (uid,))
                db().execute("UPDATE download_requests SET decided_by=NULL WHERE decided_by=?", (uid,))
                db().execute("DELETE FROM users WHERE id=?", (uid,))
                flash(f"Account '{u['name']}' was permanently deleted. Research files and records were not touched.")
    elif action == "grant":
        db().execute("UPDATE users SET can_download=1 WHERE id=?", (uid,))
        flash(f"{u['name']} may now download data.")
    elif action == "revoke":
        db().execute("UPDATE users SET can_download=0 WHERE id=?", (uid,))
        flash(f"Download permission removed for {u['name']}.")
    elif action == "annotate":
        db().execute("UPDATE users SET can_annotate=1 WHERE id=?", (uid,))
        flash(f"{u['name']} can now annotate images.")
    elif action == "unannotate":
        db().execute("UPDATE users SET can_annotate=0 WHERE id=?", (uid,))
        flash(f"Annotation permission removed for {u['name']}.")
    elif action == "promote":
        db().execute("UPDATE users SET role='admin', can_download=1 WHERE id=?", (uid,))
        flash(f"{u['name']} is now an administrator.")
    elif action == "demote":
        db().execute("UPDATE users SET role='member' WHERE id=?", (uid,))
        flash(f"{u['name']} is now a normal member.")
    elif action == "reset":
        pw = request.form.get("new_password", "")
        if len(pw) < 8:
            flash("The new password must be at least 8 characters.")
        else:
            db().execute("UPDATE users SET password_hash=?, must_change=1 WHERE id=?", (generate_password_hash(pw), uid))
            flash(f"Password set for {u['name']}. They must change it when they log in.")
    else:
        flash("Nothing was changed.")
    db().commit()
    return redirect(url_for("admin"))

@app.route("/admin/request/<int:rid>/<action>", methods=["POST"])
@admin_required
def admin_request(rid, action):
    r = db().execute("SELECT * FROM download_requests WHERE id=?", (rid,)).fetchone()
    if not r or r["status"] != "pending" or action not in ("approve", "deny"):
        flash("That request was already handled.")
        return redirect(url_for("admin"))
    db().execute("UPDATE download_requests SET status=?, decided_by=?, decided_at=? WHERE id=?",
                 ("approved" if action == "approve" else "denied", g.user["id"], datetime.now().isoformat(), rid))
    if action == "approve":
        db().execute("UPDATE users SET can_download=1 WHERE id=?", (r["user_id"],))
    db().commit()
    flash("Download permission granted." if action == "approve" else "Request denied.")
    return redirect(url_for("admin"))

# ---------- search & filters ----------
SORTS = {"new": "i.id DESC", "old": "i.id ASC", "serial": "i.serial_no ASC",
         "ann": "n_ann DESC, i.id DESC", "crop": "i.crop COLLATE NOCASE ASC, i.id DESC",
         "who": "u.name COLLATE NOCASE ASC, i.id DESC"}
KEYMAP = {"by": "u.name", "crop": "i.crop", "pest": "i.pest_species", "stage": "i.life_stage",
          "loc": "i.location", "serial": "i.serial_no", "note": "i.notes"}
FILTER_LABELS = {"by": "Uploaded by", "crop": "Crop", "pest": "Pest", "stage": "Stage",
                 "ann": "Annotated", "label": "Label", "from": "From", "to": "To"}
TEXT_COLS = ("i.serial_no", "i.crop", "i.pest_species", "i.life_stage", "i.location",
             "i.notes", "i.original_name", "u.name")

def build_filters(args):
    where, params = [], []
    for term in args.get("q", "").split():
        key, _, val = term.partition(":")
        if val and key.lower() in KEYMAP:               # e.g. by:raghav crop:cotton
            where.append(f"{KEYMAP[key.lower()]} LIKE ?")
            params.append(f"%{val}%")
        else:                                            # plain word: match anywhere
            where.append("(" + " OR ".join(f"{c} LIKE ?" for c in TEXT_COLS) + ")")
            params += [f"%{term}%"] * len(TEXT_COLS)
    for key, col in (("by", "u.name"), ("crop", "i.crop"), ("pest", "i.pest_species"),
                     ("stage", "i.life_stage")):
        v = args.get(key, "").strip()
        if v:
            where.append(f"{col} = ? COLLATE NOCASE")
            params.append(v)
    if args.get("ann") == "yes":
        where.append("EXISTS (SELECT 1 FROM annotations an WHERE an.image_id=i.id)")
    elif args.get("ann") == "no":
        where.append("NOT EXISTS (SELECT 1 FROM annotations an WHERE an.image_id=i.id)")
    if args.get("label"):
        where.append("EXISTS (SELECT 1 FROM annotations an WHERE an.image_id=i.id AND an.label LIKE ?)")
        params.append(f"%{args['label']}%")
    if args.get("from"):
        where.append("substr(i.uploaded_at,1,10) >= ?")
        params.append(args["from"])
    if args.get("to"):
        where.append("substr(i.uploaded_at,1,10) <= ?")
        params.append(args["to"])
    return ("WHERE " + " AND ".join(where)) if where else "", params

def distinct(sql):
    return [r[0] for r in db().execute(sql).fetchall()]

# ---------- gallery ----------
@app.route("/photos")
@login_required
def gallery():
    args = {k: v.strip() for k, v in request.args.items()
            if v.strip() and k not in ("page", "uploaded")}
    sort = args.get("sort") if args.get("sort") in SORTS else "new"
    try:
        page = max(int(request.args.get("page", 1)), 1)
    except ValueError:
        page = 1
    where, params = build_filters(args)
    total = db().execute(
        f"SELECT COUNT(*) FROM images i JOIN users u ON u.id=i.uploaded_by {where}", params).fetchone()[0]
    rows = db().execute(
        f"""WITH numbered AS (SELECT id, ROW_NUMBER() OVER (ORDER BY id) AS pos FROM images)
            SELECT i.*, u.name AS uploader, n.pos,
              (SELECT COUNT(*) FROM annotations an WHERE an.image_id=i.id) AS n_ann
            FROM images i JOIN users u ON u.id=i.uploaded_by JOIN numbered n ON n.id=i.id
            {where} ORDER BY {SORTS[sort]} LIMIT ? OFFSET ?""",
        params + [PER_PAGE, (page - 1) * PER_PAGE]).fetchall()
    chips = []
    for key, label in (("q", "Search"),) + tuple(FILTER_LABELS.items()):
        if args.get(key):
            rest = {k: v for k, v in args.items() if k != key}
            chips.append((f"{label}: {args[key]}", url_for("gallery", **rest)))
    opts = {
        "by": distinct("SELECT DISTINCT u.name FROM users u JOIN images i ON i.uploaded_by=u.id ORDER BY u.name COLLATE NOCASE"),
        "crop": distinct("SELECT DISTINCT crop FROM images WHERE crop<>'' ORDER BY crop COLLATE NOCASE"),
        "pest": distinct("SELECT DISTINCT pest_species FROM images WHERE pest_species<>'' ORDER BY pest_species COLLATE NOCASE"),
        "stage": distinct("SELECT DISTINCT life_stage FROM images WHERE life_stage<>'' ORDER BY life_stage COLLATE NOCASE"),
    }
    top_people = db().execute("""SELECT u.name, COUNT(*) c FROM images i JOIN users u ON u.id=i.uploaded_by
                                 GROUP BY u.id ORDER BY c DESC LIMIT 8""").fetchall()
    top_pests = db().execute("""SELECT pest_species, COUNT(*) c FROM images WHERE pest_species<>''
                                GROUP BY pest_species COLLATE NOCASE ORDER BY c DESC LIMIT 8""").fetchall()
    stats = db().execute("""SELECT (SELECT COUNT(*) FROM images) photos,
                                   (SELECT COUNT(DISTINCT image_id) FROM annotations) annotated,
                                   (SELECT COUNT(*) FROM annotations) boxes,
                                   (SELECT COUNT(DISTINCT uploaded_by) FROM images) people""").fetchone()
    return render_template("gallery.html", rows=rows, args=args, sort=sort, page=page,
                           pages=max((total + PER_PAGE - 1) // PER_PAGE, 1), total=total,
                           chips=chips, opts=opts, top_people=top_people, top_pests=top_pests,
                           stats=stats, just=request.args.get("uploaded"),
                           filt_open=any(args.get(k) for k in FILTER_LABELS))

# ---------- files: preview, thumbnail, original ----------
def derivative(name, folder, max_px, quality):
    """Path of a reduced-size JPEG copy of an upload (made once, then reused). None if it cannot be made."""
    src = os.path.join(UPLOAD, name)
    dst = os.path.join(folder, name.rsplit(".", 1)[0] + ".jpg")
    if os.path.exists(dst):
        return dst
    if not os.path.isfile(src):
        return None
    tmp = f"{dst}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        from PIL import Image, ImageOps
        with Image.open(src) as im:
            im.draft("RGB", (max_px, max_px))                  # fast decode for big JPEGs; ignored for other formats
            im = ImageOps.exif_transpose(im)
            im.thumbnail((max_px, max_px))
            if im.mode in ("RGBA", "LA", "P"):
                im = im.convert("RGBA")
                flat = Image.new("RGB", im.size, "white")
                flat.paste(im, mask=im.split()[-1])
                im = flat
            else:
                im = im.convert("RGB")
            im.save(tmp, "JPEG", quality=quality, optimize=True)
        os.replace(tmp, dst)
        return dst
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return None

def remove_upload_files(file_name):
    stem = file_name.rsplit(".", 1)[0]
    for path in (os.path.join(UPLOAD, file_name), os.path.join(THUMBS, stem + ".jpg"), os.path.join(PREVIEWS, stem + ".jpg")):
        try:
            os.remove(path)
        except OSError:
            pass

def send_derivative(name, folder, max_px, quality):
    name = os.path.basename(name)
    path = derivative(name, folder, max_px, quality)
    if not path:
        if os.path.isfile(os.path.join(UPLOAD, name)) and may_download(g.user):
            return send_from_directory(UPLOAD, name)        # Pillow unavailable: only download-approved users get the original
        abort(404)
    resp = send_from_directory(folder, os.path.basename(path), max_age=60 * 60 * 24 * 30)
    resp.cache_control.private = True
    return resp

@app.route("/photo/<name>")
@login_required
def photo(name):
    """Reduced-size photo (max 1600 px) shown on the photo page. Every approved member may view it."""
    return send_derivative(name, PREVIEWS, PREVIEW_PX, 82)

@app.route("/thumb/<name>")
@login_required
def thumb(name):
    return send_derivative(name, THUMBS, 520, 78)

@app.route("/uploads/<path:name>")
@download_required
def uploaded(name):
    """Full-resolution originals: only for people the PI / an administrator has approved (and it is logged)."""
    return send_from_directory(UPLOAD, name)

@app.route("/download/<int:iid>")
@download_required
def download(iid):
    row = db().execute("SELECT * FROM images WHERE id=?", (iid,)).fetchone()
    if not row:
        abort(404)
    ext = row["file_name"].rsplit(".", 1)[-1]
    return send_from_directory(UPLOAD, row["file_name"], as_attachment=True,
                               download_name=f"{row['serial_no']}.{ext}")

@app.route("/download.zip", methods=["GET", "POST"])
@download_required
def download_zip():
    base = "SELECT i.*, u.name AS uploader FROM images i JOIN users u ON u.id=i.uploaded_by "
    if request.method == "POST":
        ids = [int(x) for x in request.form.getlist("ids") if x.isdigit()][:ZIP_MAX]
        if not ids:
            flash("Select at least one photo first.")
            return redirect(url_for("gallery"))
        rows = db().execute(base + f"WHERE i.id IN ({','.join('?' * len(ids))}) ORDER BY i.id", ids).fetchall()
    else:
        args = {k: v.strip() for k, v in request.args.items() if v.strip()}
        where, params = build_filters(args)
        rows = db().execute(base + where + " ORDER BY i.id LIMIT ?", params + [ZIP_MAX]).fetchall()
    tmp = tempfile.TemporaryFile()
    meta = io.StringIO()
    w = csv.writer(meta)
    w.writerow(["serial_no", "file", "crop", "pest_species", "life_stage", "location",
                "collected_date", "notes", "uploaded_by", "uploaded_at"])
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED) as z:
        for r in rows:
            arc = f"{r['serial_no']}.{r['file_name'].rsplit('.', 1)[-1]}"
            path = os.path.join(UPLOAD, r["file_name"])
            if os.path.exists(path):
                z.write(path, arc)
            w.writerow(csv_row([r["serial_no"], arc, r["crop"], r["pest_species"], r["life_stage"],
                        r["location"], r["collected_date"], r["notes"], r["uploader"], r["uploaded_at"]]))
        z.writestr("metadata.csv", meta.getvalue())
    tmp.seek(0)
    return send_file(tmp, mimetype="application/zip", as_attachment=True,
                     download_name=f"pest_photos_{datetime.now():%Y%m%d_%H%M}.zip")

# ---------- single image: view, share, annotate, edit, delete ----------
@app.route("/image/<int:iid>")
@login_required
def image(iid):
    row = db().execute("""SELECT i.*, u.name AS uploader FROM images i
                          JOIN users u ON u.id=i.uploaded_by WHERE i.id=?""", (iid,)).fetchone()
    if not row:
        abort(404)
    prev_id = db().execute("SELECT MAX(id) FROM images WHERE id<?", (iid,)).fetchone()[0]
    next_id = db().execute("SELECT MIN(id) FROM images WHERE id>?", (iid,)).fetchone()[0]
    share_url = site_url() + url_for("by_serial", serial=row["serial_no"])
    spec = (db().execute("SELECT id, catalog_no, scientific_name FROM specimens WHERE id=?", (row["specimen_id"],)).fetchone()
            if row["specimen_id"] else None)
    return render_template("image.html", image=row, prev_id=prev_id, next_id=next_id, share_url=share_url, spec=spec,
                           can_edit=may_edit(g.user, row["uploaded_by"]))

@app.route("/image/by-serial/<serial>")
@login_required
def by_serial(serial):
    row = db().execute("SELECT id FROM images WHERE serial_no=?", (serial.upper(),)).fetchone()
    if not row:
        abort(404)
    return redirect(url_for("image", iid=row["id"]))

@app.route("/image/<int:iid>/edit", methods=["GET", "POST"])
@login_required
def edit_image(iid):
    row = db().execute("SELECT * FROM images WHERE id=?", (iid,)).fetchone()
    if not row:
        abort(404)
    if not may_edit(g.user, row["uploaded_by"]):
        flash("Only the person who added this photo, or an administrator, can edit its details.")
        return redirect(url_for("image", iid=iid))
    if request.method == "POST":
        f = {k: request.form.get(k, "").strip() for k in
             ("crop", "pest_species", "life_stage", "location", "collected_date", "notes")}
        db().execute("""UPDATE images SET crop=?,pest_species=?,life_stage=?,
                        location=?,collected_date=?,notes=? WHERE id=?""",
                     (f["crop"], f["pest_species"], f["life_stage"], f["location"],
                      f["collected_date"], f["notes"], iid))
        db().commit()
        flash("Details saved.")
        return redirect(url_for("image", iid=iid))
    return render_template("edit.html", image=row)

@app.route("/image/<int:iid>/delete", methods=["POST"])
@admin_required
def delete_image(iid):
    row = db().execute("SELECT * FROM images WHERE id=?", (iid,)).fetchone()
    if not row:
        abort(404)
    db().execute("DELETE FROM annotations WHERE image_id=?", (iid,))
    db().execute("DELETE FROM images WHERE id=?", (iid,))
    db().commit()
    remove_upload_files(row["file_name"])
    flash(f"{row['serial_no']} deleted.")
    return redirect(url_for("gallery"))

# ---------- annotation classes (label list with fixed colours) ----------
def ensure_class(name):
    """Class row for this label (case-insensitive). A new label becomes a class with the next palette colour."""
    d = db()
    r = d.execute("SELECT * FROM classes WHERE name=?", (name,)).fetchone()      # column is COLLATE NOCASE
    if r:
        return r
    n = d.execute("SELECT COUNT(*) FROM classes").fetchone()[0]
    d.execute("INSERT OR IGNORE INTO classes(name,color,created_at) VALUES(?,?,?)",
              (name, CLASS_COLORS[n % len(CLASS_COLORS)], datetime.now().isoformat()))
    return d.execute("SELECT * FROM classes WHERE name=?", (name,)).fetchone()

def class_rows():
    return db().execute("""SELECT c.id, c.name, c.color,
                                  (SELECT COUNT(*) FROM annotations a WHERE a.label = c.name COLLATE NOCASE) AS n
                           FROM classes c ORDER BY c.id""").fetchall()

def parse_box(d):
    """(x, y, w, h) as fractions of the photo, kept inside it; None if missing, not a number or too small."""
    try:
        x, y, w, h = (float(d[k]) for k in ("x", "y", "w", "h"))
    except (KeyError, ValueError, TypeError):
        return None
    if not all(math.isfinite(v) for v in (x, y, w, h)):
        return None
    x, y = min(max(x, 0), 1), min(max(y, 0), 1)
    w, h = min(max(w, 0), 1 - x), min(max(h, 0), 1 - y)
    return (x, y, w, h) if w >= 0.002 and h >= 0.002 else None

ANN_SQL = """SELECT a.id,a.label,a.x,a.y,a.w,a.h,a.annotator_id,a.created_at,u.name AS by
             FROM annotations a JOIN users u ON u.id=a.annotator_id """

def ann_payload(iid, **extra):
    rows = db().execute(ANN_SQL + "WHERE a.image_id=? ORDER BY a.id", (iid,)).fetchall()
    return jsonify(me=session["uid"], admin=g.user["role"] == "admin", can_annotate=may_annotate(g.user),
                   items=[dict(r) for r in rows], classes=[dict(r) for r in class_rows()], **extra)

@app.route("/api/image/<int:iid>/annotations", methods=["GET", "POST"])
@login_required
def annotations(iid):
    if not db().execute("SELECT 1 FROM images WHERE id=?", (iid,)).fetchone():
        return jsonify(error="That photo does not exist any more."), 404
    created = None
    if request.method == "POST":
        if not may_annotate(g.user):
            return jsonify(error="Annotation access has not been granted by an administrator."), 403
        d = request.get_json(silent=True)
        if not isinstance(d, dict):
            return jsonify(error="bad request"), 400
        label = str(d.get("label", "")).strip()[:100]
        box = parse_box(d)
        if not label:
            return jsonify(error="Choose a class first."), 400
        if not box:
            return jsonify(error="That box is too small or outside the photo."), 400
        cls = ensure_class(label)
        cur = db().execute("""INSERT INTO annotations(image_id,annotator_id,label,x,y,w,h,created_at)
                              VALUES(?,?,?,?,?,?,?,?)""",
                           (iid, session["uid"], cls["name"], *box, datetime.now().isoformat()))
        created = cur.lastrowid
        db().commit()
    return ann_payload(iid, created=created)

@app.route("/api/annotation/<int:aid>", methods=["PUT", "DELETE"])
@login_required
def annotation_item(aid):
    row = db().execute("SELECT * FROM annotations WHERE id=?", (aid,)).fetchone()
    is_admin = g.user["role"] == "admin"
    if request.method == "DELETE":
        if row and row["annotator_id"] != g.user["id"] and not is_admin:
            return jsonify(error="Only the person who drew a box (or an administrator) can delete it."), 403
        if row:
            db().execute("DELETE FROM annotations WHERE id=?", (aid,))
            db().commit()
        return jsonify(ok=True)                         # already gone counts as deleted
    if not row:
        return jsonify(error="That box no longer exists."), 404
    if not may_annotate(g.user):
        return jsonify(error="Annotation access has not been granted by an administrator."), 403
    if row["annotator_id"] != g.user["id"] and not is_admin:
        return jsonify(error="Only the person who drew a box (or an administrator) can change it."), 403
    d = request.get_json(silent=True)
    if not isinstance(d, dict):
        return jsonify(error="bad request"), 400
    label = row["label"]
    if "label" in d:
        label = str(d["label"]).strip()[:100]
        if not label:
            return jsonify(error="Choose a class first."), 400
        label = ensure_class(label)["name"]
    box = (row["x"], row["y"], row["w"], row["h"])
    if any(k in d for k in ("x", "y", "w", "h")):
        box = parse_box({k: d.get(k, row[k]) for k in ("x", "y", "w", "h")})
        if not box:
            return jsonify(error="That box is too small or outside the photo."), 400
    db().execute("UPDATE annotations SET label=?, x=?, y=?, w=?, h=? WHERE id=?", (label, *box, aid))
    db().commit()
    item = db().execute(ANN_SQL + "WHERE a.id=?", (aid,)).fetchone()
    return jsonify(item=dict(item), classes=[dict(r) for r in class_rows()])

@app.route("/api/labels")
@login_required
def labels():
    return jsonify([r["name"] for r in class_rows()])

@app.route("/api/classes", methods=["GET", "POST"])
@login_required
def classes_api():
    if request.method == "POST":
        if not may_annotate(g.user):
            return jsonify(error="Annotation access has not been granted by an administrator."), 403
        d = request.get_json(silent=True)
        name = str(d.get("name", "")).strip()[:100] if isinstance(d, dict) else ""
        if not name:
            return jsonify(error="Type a class name."), 400
        ensure_class(name)
        db().commit()
    return jsonify([dict(r) for r in class_rows()])

@app.route("/api/classes/<int:cid>", methods=["PATCH", "DELETE"])
@admin_required
def class_item(cid):
    c = db().execute("SELECT * FROM classes WHERE id=?", (cid,)).fetchone()
    if not c:
        return jsonify(error="That class does not exist."), 404
    if request.method == "DELETE":
        n = db().execute("SELECT COUNT(*) FROM annotations WHERE label=? COLLATE NOCASE", (c["name"],)).fetchone()[0]
        if n and request.args.get("force") != "1":
            return jsonify(error=f"{n} box(es) still use this class.", count=n), 409
        if n:                                           # confirmed by the administrator: remove the boxes too
            db().execute("DELETE FROM annotations WHERE label=? COLLATE NOCASE", (c["name"],))
        db().execute("DELETE FROM classes WHERE id=?", (cid,))
        db().commit()
        return jsonify(ok=True, classes=[dict(r) for r in class_rows()])
    d = request.get_json(silent=True)
    if not isinstance(d, dict):
        return jsonify(error="bad request"), 400
    color = d.get("color")
    if color is not None:
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", str(color)):
            return jsonify(error="Colour must look like #e6194b."), 400
        db().execute("UPDATE classes SET color=? WHERE id=?", (str(color).lower(), cid))
    name = str(d.get("name", "")).strip()[:100] if d.get("name") is not None else ""
    if name and name != c["name"]:
        other = db().execute("SELECT * FROM classes WHERE name=? AND id<>?", (name, cid)).fetchone()
        if other and not d.get("merge"):
            return jsonify(error="exists", merge_into=other["name"]), 409
        if other:                                       # merge: every box moves to the other class
            db().execute("UPDATE annotations SET label=? WHERE label=? COLLATE NOCASE", (other["name"], c["name"]))
            db().execute("DELETE FROM classes WHERE id=?", (cid,))
        else:
            db().execute("UPDATE annotations SET label=? WHERE label=? COLLATE NOCASE", (name, c["name"]))
            db().execute("UPDATE classes SET name=? WHERE id=?", (name, cid))
    db().commit()
    return jsonify(ok=True, classes=[dict(r) for r in class_rows()])

@app.route("/classes")
@admin_required
def classes_page():
    return render_template("classes.html")

# ---------- annotated photo and annotation data downloads ----------
def class_info():
    rows = class_rows()
    return [r["name"] for r in rows], {r["name"].lower(): r["color"] for r in rows}

def ann_entry(row, cmap):
    """One photo plus its boxes, in the shape ann_export expects."""
    ext = row["file_name"].rsplit(".", 1)[-1]
    w, h = image_size(os.path.join(UPLOAD, row["file_name"]))
    boxes = [dict(r, color=cmap.get(r["label"].lower(), "#ffcc00"))
             for r in db().execute(ANN_SQL + "WHERE a.image_id=? ORDER BY a.id", (row["id"],)).fetchall()]
    return dict(id=row["id"], serial_no=row["serial_no"], file_name=f"{row['serial_no']}.{ext}",
                width=w, height=h, boxes=boxes)

@app.route("/image/<int:iid>/annotated.jpg")
@download_required
def download_annotated(iid):
    """The full-resolution photo with its boxes (and, unless ?labels=0, their class names) drawn on it."""
    row = db().execute("SELECT * FROM images WHERE id=?", (iid,)).fetchone()
    if not row:
        abort(404)
    path = os.path.join(UPLOAD, row["file_name"])
    if not os.path.isfile(path):
        abort(404)
    _, cmap = class_info()
    boxes = ann_entry(row, cmap)["boxes"]
    try:
        buf = render_annotated(path, boxes, show_labels=request.args.get("labels", "1") != "0")
    except Exception:
        flash("The annotated photo could not be created. Try the plain download instead.")
        return redirect(url_for("image", iid=iid))
    return send_file(buf, mimetype="image/jpeg", as_attachment=True, download_name=f"{row['serial_no']}_annotated.jpg")

@app.route("/image/<int:iid>/annotations.<ext>")
@download_required
def download_annotations(iid, ext):
    """Boxes of one photo as COCO JSON (.json), a YOLO label file (.txt) or CSV (.csv)."""
    if ext not in ("json", "txt", "csv"):
        abort(404)
    row = db().execute("SELECT * FROM images WHERE id=?", (iid,)).fetchone()
    if not row:
        abort(404)
    names, cmap = class_info()
    e = ann_entry(row, cmap)
    if ext == "json":
        body, mime, fname = json.dumps(build_coco([e], names), indent=1), "application/json", f"{row['serial_no']}_coco.json"
    elif ext == "txt":
        body, mime, fname = build_yolo(e["boxes"], names), "text/plain", f"{row['serial_no']}.txt"
    else:
        head, rows = csv_rows([e])
        out = io.StringIO()
        wr = csv.writer(out)
        wr.writerow(head)
        for r in rows:
            wr.writerow(csv_row(r))
        body, mime, fname = "\ufeff" + out.getvalue(), "text/csv", f"{row['serial_no']}_annotations.csv"
    return Response(body, mimetype=mime, headers={"Content-Disposition": f"attachment; filename={fname}"})

@app.route("/export/annotations.zip")
@download_required
def export_dataset():
    """Annotated photos as a training dataset: ?format=yolo|coco|csv  &images=0 for labels only  (+ any gallery filter)."""
    fmt = request.args.get("format", "yolo").lower()
    if fmt not in ("yolo", "coco", "csv"):
        abort(400)
    with_images = request.args.get("images", "1") != "0"
    args = {k: v.strip() for k, v in request.args.items() if v.strip()}
    where, params = build_filters(args)
    has_boxes = "EXISTS (SELECT 1 FROM annotations an WHERE an.image_id=i.id)"
    where = f"{where} AND {has_boxes}" if where else f"WHERE {has_boxes}"
    rows = db().execute(f"SELECT i.* FROM images i JOIN users u ON u.id=i.uploaded_by {where} ORDER BY i.id LIMIT ?",
                        params + [ZIP_MAX]).fetchall()
    if not rows:
        flash("No annotated photos match, so there is nothing to export.")
        return redirect(url_for("gallery"))
    names, cmap = class_info()
    entries = [ann_entry(r, cmap) for r in rows]
    tmp = tempfile.TemporaryFile()
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED) as z:
        if with_images:
            for r, e in zip(rows, entries):
                p = os.path.join(UPLOAD, r["file_name"])
                if os.path.isfile(p):
                    z.write(p, f"images/{e['file_name']}")
        if fmt == "yolo":
            for e in entries:
                z.writestr(f"labels/{e['serial_no']}.txt", build_yolo(e["boxes"], names))
            z.writestr("classes.txt", "\n".join(names) + "\n")
            z.writestr("data.yaml", "path: .\ntrain: images\nval: images\nnames:\n" +
                       "".join(f"  {i}: {json.dumps(n)}\n" for i, n in enumerate(names)))
        elif fmt == "coco":
            z.writestr("annotations.json", json.dumps(build_coco(entries, names), indent=1))
        else:
            head, body = csv_rows(entries)
            out = io.StringIO()
            wr = csv.writer(out)
            wr.writerow(head)
            for r in body:
                wr.writerow(csv_row(r))
            z.writestr("annotations.csv", "\ufeff" + out.getvalue())
    tmp.seek(0)
    return send_file(tmp, mimetype="application/zip", as_attachment=True,
                     download_name=f"annotations_{fmt}_{datetime.now():%Y%m%d_%H%M}.zip")

# ---------- specimens (collection records, Darwin Core style names) ----------
SPEC_FIELDS = ["scientific_name", "vernacular_name", "order_name", "family", "associated_taxa", "life_stage", "sex",
               "individual_count", "recorded_by", "event_date", "sampling_protocol", "country", "state_province",
               "county", "locality", "decimal_latitude", "decimal_longitude", "elevation", "identified_by",
               "date_identified", "occurrence_remarks"]
LIFE_STAGES = ["egg", "larva", "nymph", "pupa", "adult", "mixed", "unknown"]
SEXES = ["male", "female", "mixed", "unknown"]
ORDERS = ["Coleoptera", "Lepidoptera", "Hemiptera", "Diptera", "Hymenoptera", "Orthoptera", "Thysanoptera",
          "Blattodea", "Odonata", "Acari", "Araneae", "Other"]
SPEC_SORTS = {"new": "s.id DESC", "old": "s.id ASC", "name": "s.scientific_name COLLATE NOCASE ASC",
              "date": "s.event_date DESC, s.id DESC", "photos": "n_photos DESC, s.id DESC"}
SPEC_TEXT = ("s.catalog_no", "s.scientific_name", "s.vernacular_name", "s.order_name", "s.family", "s.associated_taxa",
             "s.recorded_by", "s.country", "s.state_province", "s.county", "s.locality", "s.occurrence_remarks", "s.identified_by")
SPEC_LABELS = {"order": "Order", "family": "Family", "host": "Host plant", "state": "State", "stage": "Life stage",
               "by": "Collector", "photos": "Photos", "from": "From", "to": "To"}

def build_spec_filters(args):
    where, params = [], []
    for term in args.get("q", "").split():
        where.append("(" + " OR ".join(f"{c} LIKE ?" for c in SPEC_TEXT) + ")")
        params += [f"%{term}%"] * len(SPEC_TEXT)
    for key, col in (("order", "s.order_name"), ("family", "s.family"), ("host", "s.associated_taxa"),
                     ("state", "s.state_province"), ("stage", "s.life_stage"), ("by", "s.recorded_by")):
        v = args.get(key, "").strip()
        if v:
            where.append(f"{col} = ? COLLATE NOCASE")
            params.append(v)
    has = "EXISTS (SELECT 1 FROM images i WHERE i.specimen_id=s.id)"
    if args.get("photos") == "yes":
        where.append(has)
    elif args.get("photos") == "no":
        where.append("NOT " + has)
    if args.get("from"):
        where.append("s.event_date >= ?"); params.append(args["from"])
    if args.get("to"):
        where.append("s.event_date <= ?"); params.append(args["to"])
    return ("WHERE " + " AND ".join(where)) if where else "", params

def read_specimen_form(form):
    d = {k: form.get(k, "").strip() for k in SPEC_FIELDS}
    errors = []
    if not d["scientific_name"]:
        d["scientific_name"] = "Unidentified"      # can be filled in later with Edit
    for key, lo, hi, label in (("decimal_latitude", -90, 90, "Latitude"), ("decimal_longitude", -180, 180, "Longitude")):
        if d[key]:
            try:
                v = float(d[key])
                if not lo <= v <= hi:
                    raise ValueError
                d[key] = v
            except ValueError:
                errors.append(f"{label} must be a number between {lo} and {hi}.")
        else:
            d[key] = None
    if d["elevation"]:
        try:
            d["elevation"] = float(d["elevation"])
        except ValueError:
            errors.append("Elevation must be a number (metres).")
    else:
        d["elevation"] = None
    if d["individual_count"]:
        try:
            d["individual_count"] = int(d["individual_count"])
            if d["individual_count"] < 0:
                raise ValueError
        except ValueError:
            errors.append("Number of individuals must be a whole number.")
    else:
        d["individual_count"] = None
    return d, errors

def save_photos(files, spec=None, validated=False):
    """Save photo files. Photos of a specimen copy its main details so the photo search still works."""
    meta = dict(crop="", pest_species="", life_stage="", location="", collected_date="")
    if spec is not None:
        meta.update(crop=spec["associated_taxa"] or "", pest_species=spec["scientific_name"] or "",
                    life_stage=spec["life_stage"] or "", location=spec["locality"] or "",
                    collected_date=spec["event_date"] or "")
    if db().execute("SELECT COUNT(*) FROM images").fetchone()[0] == 0:
        db().execute("DELETE FROM sqlite_sequence WHERE name='images'")
    count = 0
    for f in files:
        if not f.filename or not (validated or photo_ok(f)):
            continue
        ext = f.filename.rsplit(".", 1)[-1].lower()
        fname = f"{uuid.uuid4().hex}.{ext}"
        f.save(os.path.join(UPLOAD, fname))
        derivative(fname, THUMBS, 520, 78)                     # made now so the first page view is fast
        derivative(fname, PREVIEWS, PREVIEW_PX, 82)
        cur = db().execute(
            """INSERT INTO images(file_name,original_name,uploaded_by,uploaded_at,crop,pest_species,life_stage,
               location,collected_date,notes,specimen_id) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (fname, f.filename, session["uid"], datetime.now().isoformat(), meta["crop"], meta["pest_species"],
             meta["life_stage"], meta["location"], meta["collected_date"], "", spec["id"] if spec is not None else None))
        db().execute("UPDATE images SET serial_no=? WHERE id=?",
                     (f"PLT-{datetime.now().year}-{cur.lastrowid:06d}", cur.lastrowid))
        count += 1
    return count

def form_lists():
    q = lambda col: distinct(f"SELECT DISTINCT {col} FROM specimens WHERE {col}<>'' ORDER BY {col} COLLATE NOCASE")
    return dict(names=q("scientific_name"), orders=sorted(set(ORDERS) | set(q("order_name"))), families=q("family"),
                hosts=q("associated_taxa"), people=q("recorded_by"), states=q("state_province"),
                life_stages=LIFE_STAGES, sexes=SEXES)

@app.route("/")
def home():
    return redirect(url_for("specimens"))

@app.route("/specimens")
@login_required
def specimens():
    args = {k: v.strip() for k, v in request.args.items() if v.strip() and k != "page"}
    sort = args.get("sort") if args.get("sort") in SPEC_SORTS else "new"
    try:
        page = max(int(request.args.get("page", 1)), 1)
    except ValueError:
        page = 1
    where, params = build_spec_filters(args)
    total = db().execute(f"SELECT COUNT(*) FROM specimens s {where}", params).fetchone()[0]
    rows = db().execute(
        f"""SELECT s.*, (SELECT COUNT(*) FROM images i WHERE i.specimen_id=s.id) AS n_photos,
              (SELECT i.file_name FROM images i WHERE i.specimen_id=s.id ORDER BY i.id LIMIT 1) AS cover
            FROM specimens s {where} ORDER BY {SPEC_SORTS[sort]} LIMIT ? OFFSET ?""",
        params + [PER_PAGE, (page - 1) * PER_PAGE]).fetchall()
    chips = []
    for key, label in (("q", "Search"),) + tuple(SPEC_LABELS.items()):
        if args.get(key):
            rest = {k: v for k, v in args.items() if k != key}
            chips.append((f"{label}: {args[key]}", url_for("specimens", **rest)))
    col = lambda c: distinct(f"SELECT DISTINCT {c} FROM specimens WHERE {c}<>'' ORDER BY {c} COLLATE NOCASE")
    opts = {"order": col("order_name"), "family": col("family"), "host": col("associated_taxa"),
            "state": col("state_province"), "stage": col("life_stage"), "by": col("recorded_by")}
    top_orders = db().execute("""SELECT order_name n, COUNT(*) c FROM specimens WHERE order_name<>''
                                 GROUP BY order_name COLLATE NOCASE ORDER BY c DESC LIMIT 8""").fetchall()
    top_hosts = db().execute("""SELECT associated_taxa n, COUNT(*) c FROM specimens WHERE associated_taxa<>''
                                GROUP BY associated_taxa COLLATE NOCASE ORDER BY c DESC LIMIT 8""").fetchall()
    stats = db().execute("""SELECT COUNT(*) total, COUNT(DISTINCT lower(scientific_name)) species,
                              COUNT(DISTINCT NULLIF(state_province,'')) states,
                              (SELECT COUNT(*) FROM images) photos FROM specimens""").fetchone()
    return render_template("specimens.html", rows=rows, args=args, sort=sort, page=page,
                           pages=max((total + PER_PAGE - 1) // PER_PAGE, 1), total=total, chips=chips, opts=opts,
                           top_orders=top_orders, top_hosts=top_hosts, stats=stats,
                           filt_open=any(args.get(k) for k in SPEC_LABELS))

def create_specimen(d):
    if db().execute("SELECT COUNT(*) FROM specimens").fetchone()[0] == 0:
        db().execute("DELETE FROM sqlite_sequence WHERE name='specimens'")
    cols = SPEC_FIELDS
    cur = db().execute(
        f"INSERT INTO specimens({','.join(cols)},created_by,created_at) VALUES({','.join('?' * (len(cols) + 2))})",
        [d[c] for c in cols] + [session["uid"], datetime.now().isoformat()])
    sid = cur.lastrowid
    db().execute("UPDATE specimens SET catalog_no=? WHERE id=?", (f"SPC-{datetime.now().year}-{sid:06d}", sid))
    return db().execute("SELECT * FROM specimens WHERE id=?", (sid,)).fetchone()

def photo_ok(f):
    """A real JPG / PNG / WEBP picture, not just a file with a picture-like name."""
    if not f.filename or "." not in f.filename or f.filename.rsplit(".", 1)[-1].lower() not in ALLOWED:
        return False
    try:
        from PIL import Image
    except ImportError:
        return True
    try:
        with Image.open(f.stream) as im:
            im.verify()
        return True
    except Exception:
        return False
    finally:
        f.stream.seek(0)

@app.route("/upload")
@login_required
def upload():
    return redirect(url_for("specimen_new"))          # the old separate upload page was merged into "Add"

@app.route("/specimen/new", methods=["GET", "POST"])
@login_required
def specimen_new():
    if request.method == "POST":
        xhr = request.headers.get("X-Requested-With") == "XHR"
        d, errors = read_specimen_form(request.form)
        if errors:
            if xhr:
                return jsonify(errors=errors), 400
            return render_template("specimen_form.html", d=request.form, errors=errors, editing=None, **form_lists())
        files = [f for f in request.files.getlist("photos") if f.filename]
        good = [f for f in files if photo_ok(f)]
        skipped = len(files) - len(good)
        if files and not good:
            msg = ["None of the files could be used. Only JPG, PNG and WEBP photos are accepted."]
            if xhr:
                return jsonify(errors=msg), 400
            return render_template("specimen_form.html", d=request.form, errors=msg, editing=None, **form_lists())
        if request.form.get("mode") == "each" and len(good) > 1:      # one record per photo, same details
            made = 0
            for f in good:
                spec = create_specimen(d)
                made += 1 if save_photos([f], spec, validated=True) else 0
            db().commit()
            note = f" ({skipped} unsupported file(s) skipped)" if skipped else ""
            flash(f"{made} specimen records created, one per photo.{note}")
            url = url_for("specimens")
        else:
            spec = create_specimen(d)
            n = save_photos(good, spec, validated=True)
            db().commit()
            note = f" ({skipped} unsupported file(s) skipped)" if skipped else ""
            flash((f"Specimen saved with {n} photo(s).{note}" if n else "Specimen saved. You can add photos from this page."))
            url = url_for("specimen", sid=spec["id"])
        return (jsonify(url=url) if xhr else redirect(url))
    return render_template("specimen_form.html", d={"country": "India", "recorded_by": session.get("name", "")},
                           errors=[], editing=None, **form_lists())

@app.route("/specimen/<int:sid>")
@login_required
def specimen(sid):
    s = db().execute("SELECT s.*, u.name AS creator FROM specimens s JOIN users u ON u.id=s.created_by WHERE s.id=?",
                     (sid,)).fetchone()
    if not s:
        abort(404)
    photos = db().execute("""SELECT i.*, (SELECT COUNT(*) FROM annotations an WHERE an.image_id=i.id) AS n_ann
                             FROM images i WHERE i.specimen_id=? ORDER BY i.id""", (sid,)).fetchall()
    return render_template("specimen.html", s=s, photos=photos, can_edit=may_edit(g.user, s["created_by"]))

@app.route("/specimen/<int:sid>/edit", methods=["GET", "POST"])
@login_required
def specimen_edit(sid):
    s = db().execute("SELECT * FROM specimens WHERE id=?", (sid,)).fetchone()
    if not s:
        abort(404)
    if not may_edit(g.user, s["created_by"]):
        flash("Only the person who added this specimen, or an administrator, can edit it.")
        return redirect(url_for("specimen", sid=sid))
    if request.method == "POST":
        d, errors = read_specimen_form(request.form)
        if errors:
            return render_template("specimen_form.html", d=request.form, errors=errors, editing=s, **form_lists())
        sets = ", ".join(f"{c}=?" for c in SPEC_FIELDS)
        db().execute(f"UPDATE specimens SET {sets} WHERE id=?", [d[c] for c in SPEC_FIELDS] + [sid])
        db().execute("""UPDATE images SET crop=?, pest_species=?, life_stage=?, location=?, collected_date=?
                        WHERE specimen_id=?""",
                     (d["associated_taxa"], d["scientific_name"], d["life_stage"], d["locality"], d["event_date"], sid))
        db().commit()
        flash("Specimen details saved.")
        return redirect(url_for("specimen", sid=sid))
    return render_template("specimen_form.html", d=dict(s), errors=[], editing=s, **form_lists())

@app.route("/specimen/<int:sid>/photos", methods=["POST"])
@login_required
def specimen_photos(sid):
    s = db().execute("SELECT * FROM specimens WHERE id=?", (sid,)).fetchone()
    if not s:
        abort(404)
    if not may_edit(g.user, s["created_by"]):
        flash("Only the person who added this specimen, or an administrator, can add photos to it.")
        return redirect(url_for("specimen", sid=sid))
    n = save_photos(request.files.getlist("photos"), s)
    db().commit()
    flash(f"{n} photo(s) added." if n else "No photos were added. Only JPG, PNG and WEBP files are accepted.")
    return redirect(url_for("specimen", sid=sid))

@app.route("/specimen/<int:sid>/delete", methods=["POST"])
@admin_required
def specimen_delete(sid):
    s = db().execute("SELECT * FROM specimens WHERE id=?", (sid,)).fetchone()
    if not s:
        abort(404)
    photos = db().execute("SELECT * FROM images WHERE specimen_id=?", (sid,)).fetchall()
    for ph in photos:
        db().execute("DELETE FROM annotations WHERE image_id=?", (ph["id"],))
        db().execute("DELETE FROM images WHERE id=?", (ph["id"],))
    db().execute("DELETE FROM specimens WHERE id=?", (sid,))
    db().commit()
    for ph in photos:
        remove_upload_files(ph["file_name"])
    flash(f"{s['catalog_no']} and its {len(photos)} photo(s) deleted.")
    return redirect(url_for("specimens"))

DWC = [("catalogNumber", "catalog_no"), ("scientificName", "scientific_name"), ("vernacularName", "vernacular_name"),
       ("order", "order_name"), ("family", "family"), ("associatedTaxa", "associated_taxa"), ("lifeStage", "life_stage"),
       ("sex", "sex"), ("individualCount", "individual_count"), ("recordedBy", "recorded_by"), ("eventDate", "event_date"),
       ("samplingProtocol", "sampling_protocol"), ("country", "country"), ("stateProvince", "state_province"),
       ("county", "county"), ("locality", "locality"), ("decimalLatitude", "decimal_latitude"),
       ("decimalLongitude", "decimal_longitude"), ("minimumElevationInMeters", "elevation"),
       ("identifiedBy", "identified_by"), ("dateIdentified", "date_identified"), ("occurrenceRemarks", "occurrence_remarks")]

@app.route("/specimens/export.csv")
@download_required
def specimens_csv():
    """Specimen records with Darwin Core column names (the standard used by GBIF and Symbiota)."""
    args = {k: v.strip() for k, v in request.args.items() if v.strip()}
    where, params = build_spec_filters(args)
    rows = db().execute(f"SELECT s.* FROM specimens s {where} ORDER BY s.id", params).fetchall()
    media = {}
    for r in db().execute("SELECT specimen_id, serial_no FROM images WHERE specimen_id IS NOT NULL ORDER BY id"):
        media.setdefault(r["specimen_id"], []).append(r["serial_no"])
    base = site_url()
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow([n for n, _ in DWC] + ["associatedMedia"])
    for r in rows:
        w.writerow(csv_row([("" if r[c] is None else r[c]) for _, c in DWC] +
                   [" | ".join(f"{base}/image/by-serial/{sn}" for sn in media.get(r["id"], []))]))
    return Response("\ufeff" + out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=specimens_darwin_core.csv"})

# ---------- complete research exports ----------
def _workbook_for_specimen(spec, photos, annotations):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter
    wb = Workbook()
    ws = wb.active; ws.title = "Species"
    fields = ["catalog_no", "scientific_name", "vernacular_name", "order_name", "family", "associated_taxa", "life_stage", "sex", "individual_count", "recorded_by", "event_date", "sampling_protocol", "country", "state_province", "county", "locality", "decimal_latitude", "decimal_longitude", "elevation", "identified_by", "date_identified", "occurrence_remarks", "creator", "created_at"]
    ws.append(["Field", "Value"])
    for f in fields: ws.append([f, spec[f]])
    im = wb.create_sheet("Images")
    im.append(["Serial number", "File name", "Original name", "Uploaded by", "Uploaded at", "Crop", "Pest species", "Life stage", "Location", "Collected date", "Notes"])
    for r in photos: im.append([r[k] for k in ("serial_no","file_name","original_name","uploader","uploaded_at","crop","pest_species","life_stage","location","collected_date","notes")])
    an = wb.create_sheet("Annotations")
    an.append(["Serial number", "File name", "Label", "X", "Y", "Width", "Height", "Annotator", "Created at"])
    for r in annotations: an.append([r[k] for k in ("serial_no","file_name","label","x","y","w","h","annotator","created_at")])
    for sh in wb.worksheets:
        sh.freeze_panes = "A2"; sh.auto_filter.ref = sh.dimensions
        for c in sh[1]:
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = PatternFill("solid", fgColor="386641")
            c.alignment = Alignment(wrap_text=True)
        for col in sh.columns:
            letter = get_column_letter(col[0].column)
            width = min(42, max(14, max(len(str(c.value or "")) for c in col[:100]) + 2))
            sh.column_dimensions[letter].width = width
    xl_sanitize(wb)
    out = io.BytesIO(); wb.save(out); out.seek(0)
    return out

@app.route("/specimen/<int:sid>/download-package")
@download_required
def specimen_package(sid):
    spec = db().execute("SELECT s.*, u.name AS creator FROM specimens s JOIN users u ON u.id=s.created_by WHERE s.id=?", (sid,)).fetchone()
    if not spec: abort(404)
    photos = db().execute("""SELECT i.*, u.name AS uploader FROM images i JOIN users u ON u.id=i.uploaded_by
                            WHERE i.specimen_id=? ORDER BY i.id""", (sid,)).fetchall()
    annotations = db().execute("""SELECT i.serial_no, i.file_name, a.label,a.x,a.y,a.w,a.h,u.name AS annotator,a.created_at
                                 FROM annotations a JOIN images i ON i.id=a.image_id JOIN users u ON u.id=a.annotator_id
                                 WHERE i.specimen_id=? ORDER BY i.id,a.id""", (sid,)).fetchall()
    try:
        xlsx = _workbook_for_specimen(spec, photos, annotations)
    except ModuleNotFoundError as exc:
        if exc.name == "openpyxl":
            return render_template("error.html", title="Excel support needs setup",
                msg="The Excel library is missing. Close PestPlantLab, run repair_dependencies.bat in the application folder, then restart the server.",
                tech="Missing Python package: openpyxl"), 503
        raise
    mem = io.BytesIO()
    with zipfile.ZipFile(mem, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("species_data.xlsx", xlsx.getvalue())
        for ph in photos:
            path = os.path.join(UPLOAD, ph["file_name"])
            if os.path.isfile(path): z.write(path, "photographs/" + ph["serial_no"] + "." + ph["file_name"].rsplit(".",1)[-1])
        z.writestr("README.txt", "Complete species record package. species_data.xlsx contains Species, Images and Annotations sheets. Original photographs are in photographs/. Coordinates for annotations are normalized from 0 to 1 relative to image width and height.\n")
    mem.seek(0)
    safe = re.sub(r"[^A-Za-z0-9_-]+", "_", spec["scientific_name"]).strip("_") or "species"
    return send_file(mem, mimetype="application/zip", as_attachment=True, download_name=f"{safe}_{spec['catalog_no']}_complete.zip")

@app.route("/export/workbook.xlsx")
@download_required
def export_workbook():
    try:
        from openpyxl import Workbook
    except ModuleNotFoundError as exc:
        if exc.name == "openpyxl":
            return render_template("error.html", title="Excel support needs setup",
                msg="The Excel library is missing. Close PestPlantLab, run repair_dependencies.bat in the application folder, then restart the server.",
                tech="Missing Python package: openpyxl"), 503
        raise
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter
    wb = Workbook(); ws = wb.active; ws.title = "Species"
    species = db().execute("SELECT s.*, u.name AS creator FROM specimens s JOIN users u ON u.id=s.created_by ORDER BY s.id").fetchall()
    if species:
        ws.append(list(species[0].keys()))
        for r in species: ws.append(list(r))
    else: ws.append(["No species records"])
    ims = db().execute("""SELECT i.*,u.name AS uploader FROM images i JOIN users u ON u.id=i.uploaded_by ORDER BY i.id""").fetchall()
    sh=wb.create_sheet("Images")
    if ims:
        sh.append(list(ims[0].keys()))
        for r in ims: sh.append(list(r))
    else: sh.append(["No image records"])
    anns = db().execute("""SELECT i.serial_no,i.file_name,i.crop,i.pest_species,i.life_stage,i.location,i.collected_date,a.label,a.x,a.y,a.w,a.h,u.name AS annotator,a.created_at
                           FROM annotations a JOIN images i ON i.id=a.image_id JOIN users u ON u.id=a.annotator_id ORDER BY i.id,a.id""").fetchall()
    sh=wb.create_sheet("Annotations")
    if anns:
        sh.append(list(anns[0].keys()))
        for r in anns: sh.append(list(r))
    else: sh.append(["No annotation records"])
    for sh in wb.worksheets:
        sh.freeze_panes="A2"; sh.auto_filter.ref=sh.dimensions
        for c in sh[1]: c.font=Font(bold=True,color="FFFFFF"); c.fill=PatternFill("solid",fgColor="386641")
        for col in sh.columns:
            sh.column_dimensions[get_column_letter(col[0].column)].width=min(42,max(14,max(len(str(c.value or "")) for c in col[:100])+2))
    xl_sanitize(wb)
    out=io.BytesIO(); wb.save(out); out.seek(0)
    return send_file(out,mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",as_attachment=True,download_name="PestPlantLab_research_database.xlsx")

# ---------- share link / QR ----------
def lan_ip():
    import socket
    sk = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sk.connect(("10.255.255.255", 1))
        return sk.getsockname()[0]
    except Exception:
        try:
            return socket.gethostbyname(socket.gethostname())
        except Exception:
            return "localhost"
    finally:
        sk.close()

SERVER_PORT = 5000

def site_url():
    """The address other people should type or scan."""
    if os.environ.get("PUBLIC_URL"):
        return os.environ["PUBLIC_URL"].rstrip("/")
    host = request.host.split(":")[0]
    if host in ("localhost", "127.0.0.1"):
        return "http://" + lan_ip() + ("" if SERVER_PORT == 80 else f":{SERVER_PORT}")
    return request.host_url.rstrip("/")

@app.route("/share")
def share():
    import segno
    url = site_url()
    qr = segno.make(url, error="m").svg_inline(scale=6, dark="#0a0f16", light="#ffffff", border=2)
    return render_template("share.html", url=url, qr=qr)

# ---------- export annotations ----------
@app.route("/export.csv")
@download_required
def export_csv():
    rows = db().execute("""SELECT i.serial_no, i.file_name, i.crop, i.pest_species, i.life_stage,
                                  i.location, i.collected_date, a.label, a.x, a.y, a.w, a.h,
                                  u.name AS annotator, a.created_at
                           FROM annotations a JOIN images i ON i.id=a.image_id
                           JOIN users u ON u.id=a.annotator_id ORDER BY i.id, a.id""").fetchall()
    out = io.StringIO()
    wr = csv.writer(out)
    wr.writerow(rows[0].keys() if rows else
                ["serial_no", "file_name", "crop", "pest_species", "life_stage", "location",
                 "collected_date", "label", "x", "y", "w", "h", "annotator", "created_at"])
    for r in rows:
        wr.writerow(csv_row(list(r)))
    return Response("\ufeff" + out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=annotations.csv"})

# ---------- friendly error pages ----------
@app.errorhandler(403)
def forbidden(e):
    return render_template("error.html", title="Not allowed", msg="You do not have permission to open this page.", tech=""), 403

@app.errorhandler(404)
def not_found(e):
    return render_template("error.html", title="Page not found", msg="That page or photo does not exist. It may have been deleted.", tech=""), 404

@app.errorhandler(Exception)
def on_error(e):
    from werkzeug.exceptions import HTTPException
    if isinstance(e, HTTPException):
        return e
    import traceback
    tb = traceback.format_exc()
    try:
        os.makedirs(LOGS, exist_ok=True)
        with open(os.path.join(LOGS, "error.log"), "a", encoding="utf-8") as f:
            f.write(f"\n[{datetime.now():%Y-%m-%d %H:%M:%S}] {request.method} {request.path}\n{tb}\n")
    except OSError:
        pass
    print(tb)
    return render_template("error.html", title="Something went wrong", msg="The page could not be shown. Nothing was lost.",
                           tech=f"{type(e).__name__}: {str(e)[:300]}"), 500

if __name__ == "__main__":
    if os.environ.get("DEBUG") == "1":          # for editing/testing only
        SERVER_PORT = int(os.environ.get("PORT", 5000))
        app.run(host="0.0.0.0", port=SERVER_PORT, debug=True)
    else:                                        # normal / lab-PC mode
        from waitress import serve
        wanted = [int(os.environ["PORT"])] if os.environ.get("PORT") else [80, 5000]
        for port in wanted:
            try:
                SERVER_PORT = port
                suffix = "" if port == 80 else f":{port}"
                print("=" * 60)
                print(" Pest & Plant Image Database is RUNNING. Do not close this window.")
                print(f" On this computer : http://localhost{suffix}")
                print(f" Other devices    : http://{lan_ip()}{suffix}")
                print(f" Share/QR page    : http://localhost{suffix}/share")
                print("=" * 60)
                serve(app, host="0.0.0.0", port=port, threads=8)
                break
            except OSError as e:
                print(f"Port {port} not available ({e}). Trying next...")
