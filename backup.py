"""Back up the database and photographs.

    python backup.py                 -> backs up into the 'backups' folder next to this file
    python backup.py D:\\PestBackup    -> backs up onto another drive / USB disk / network folder

What it does (safe to run while the server is running):
  * db/pestdb_YYYYMMDD_HHMM.sqlite3  a consistent snapshot of the database (the newest 30 are kept)
  * uploads/                         a mirror of the original photographs (only new files are copied;
                                     photos you delete in the app are NOT removed from the backup)
Thumbnails and previews are not backed up: the app rebuilds them automatically.
To restore: stop the server, copy the newest snapshot over pestdb.sqlite3 and copy the photographs
back into the 'uploads' folder.
"""
import os, sys, shutil, sqlite3
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(BASE, "pestdb.sqlite3")
UPLOAD = os.path.join(BASE, "uploads")
KEEP = 30


def main(dest):
    if not os.path.exists(DB):
        raise SystemExit("No database found yet (pestdb.sqlite3). Nothing to back up.")
    db_dir = os.path.join(dest, "db")
    up_dir = os.path.join(dest, "uploads")
    os.makedirs(db_dir, exist_ok=True)
    os.makedirs(up_dir, exist_ok=True)

    snap = os.path.join(db_dir, f"pestdb_{datetime.now():%Y%m%d_%H%M}.sqlite3")
    src = sqlite3.connect(DB)
    dst = sqlite3.connect(snap)
    with dst:
        src.backup(dst)                      # consistent copy even while people are using the app
    dst.close(); src.close()

    copied = 0
    if os.path.isdir(UPLOAD):
        for name in os.listdir(UPLOAD):
            path = os.path.join(UPLOAD, name)
            if os.path.isfile(path) and not os.path.exists(os.path.join(up_dir, name)):
                shutil.copy2(path, os.path.join(up_dir, name))
                copied += 1

    snaps = sorted(f for f in os.listdir(db_dir) if f.startswith("pestdb_") and f.endswith(".sqlite3"))
    for old in snaps[:-KEEP]:
        os.remove(os.path.join(db_dir, old))

    print(f"Backup finished: {os.path.basename(snap)} + {copied} new photo(s) copied to {dest}")


if __name__ == "__main__":
    main(os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.join(BASE, "backups"))
