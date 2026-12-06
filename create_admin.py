"""Create an administrator, or reset any user's password, from the server computer.
Use this if the only administrator forgets their password.

    python create_admin.py
"""
import getpass
from datetime import datetime
from werkzeug.security import generate_password_hash
import app


def create_or_reset(username, name, password):
    """Make `username` an active administrator with this password (creates the account if needed)."""
    username = username.strip().lower()
    con = app.sqlite3.connect(app.DB)
    row = con.execute("SELECT id FROM users WHERE lower(username)=?", (username,)).fetchone()
    h = generate_password_hash(password)
    if row:
        con.execute("UPDATE users SET password_hash=?, role='admin', status='active', can_download=1, must_change=0 WHERE id=?", (h, row[0]))
        result = "updated"
    else:
        con.execute("INSERT INTO users(name,email,password_hash,created_at,username,role,status,can_download) VALUES(?,?,?,?,?,'admin','active',1)",
                    (name, f"{username}@local", h, datetime.now().isoformat(), username))
        result = "created"
    con.commit(); con.close()
    return result


if __name__ == "__main__":
    print("Create an administrator, or reset a password.")
    user = input("Username: ").strip().lower()
    if not app.USER_RE.match(user):
        raise SystemExit("Username must be 3-30 characters: letters, numbers, dot, dash or underscore.")
    exists = app.sqlite3.connect(app.DB).execute("SELECT name FROM users WHERE lower(username)=?", (user,)).fetchone()
    name = exists[0] if exists else input("Full name: ").strip()
    pw = getpass.getpass("New password (8+ characters): ")
    if len(pw) < 8 or pw != getpass.getpass("Repeat password: "):
        raise SystemExit("Passwords did not match or are too short. Nothing was changed.")
    print(f"Done: administrator '{user}' {create_or_reset(user, name, pw)}.")
