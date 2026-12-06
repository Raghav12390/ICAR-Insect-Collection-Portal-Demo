"""Wipe ALL photos, annotations and users so serial numbers start again at 000001.
Use once, after testing and before real use.
Stop the app first (Ctrl+C), then run:  python reset.py
"""
import os, shutil

BASE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(BASE, "pestdb.sqlite3")
UPLOAD = os.path.join(BASE, "uploads")

print("This will DELETE every photo, annotation and user. It cannot be undone.")
if input("Type YES to continue: ").strip() != "YES":
    print("Cancelled. Nothing was deleted.")
    raise SystemExit

try:
    for suffix in ("", "-wal", "-shm"):
        if os.path.exists(DB + suffix):
            os.remove(DB + suffix)
    if os.path.isdir(UPLOAD):
        shutil.rmtree(UPLOAD)
except PermissionError:
    print("Could not delete. Stop the app first (Ctrl+C in its window), then run this again.")
    raise SystemExit

print("Done. Start the app again with: python app.py")
