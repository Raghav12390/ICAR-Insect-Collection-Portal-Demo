# Pest & Plant Image Lab

Specimen records, photographs, annotations and Darwin Core / Excel exports for the entomology lab.
Works on desktop and phones (bottom tab bar, light and dark mode, "Add to Home screen" support).

## Run
1. Install Python (tick "Add python.exe to PATH") and make sure `python` works in Command Prompt.
2. Double-click `start_server.bat`. It installs/verifies the packages the first time (internet needed once).
3. Leave the server window open. Open `http://localhost` (or the port shown in the window).
4. **First time only:** on the server computer, open `http://localhost` and create the administrator (PI / lab in-charge).
5. Other people: open the **Share / QR** page and scan the code, or type the address shown. Use the same Wi-Fi / network.
6. Optional: `install_autostart.bat` (start with Windows) and `install_backup_task.bat` (nightly backup).

If Excel export complains about a missing library, run `repair_dependencies.bat`.

## Accounts and permissions
- Everyone logs in with a username and password. New people tap **Create an account**; an administrator approves them (Admin page).
- **Viewing**: every approved member sees photos as reduced-size copies (longest side 1600 px).
- **Downloading**: full-resolution originals, ZIPs, CSV and Excel exports need permission from an administrator. Members can send a request with a reason.
  Every download is recorded and shown in **Admin > Recent downloads**.
- **Annotating** (drawing labelled boxes) is a separate permission granted by an administrator. Members can change or delete their own boxes; administrators can change any box.
- **Editing**: administrators, and the person who added a specimen or photo, can edit it. Only administrators can delete.
  To let every approved member edit everything, start the server with the setting `MEMBERS_CAN_EDIT_ALL=1`.
- Forgot password: an administrator sets a new one. If the only administrator forgets it, run `python create_admin.py` on the server computer.
- A private key is created automatically in `secret.key`. Keep that file private.

## Backups (important)
- `backup.bat` makes a consistent copy of the database plus a mirror of the original photographs, into the `backups` folder.
  `backup.bat D:\PestBackup` writes to another drive instead (a second disk or USB drive is much safer than the same PC).
- `install_backup_task.bat` (run once) schedules it every night at 2:00 AM.
- To restore: stop the server, copy the newest `backups\db\pestdb_*.sqlite3` over `pestdb.sqlite3`, and copy `backups\uploads\*` into `uploads`.
- Manual alternative: copy `pestdb.sqlite3` and the `uploads` folder together while the server is stopped.

## Putting it on a campus / institute network
- The built-in server uses plain HTTP, so passwords travel unencrypted on the network. For a shared institute network, put it behind HTTPS
  (for example Caddy, nginx or IIS as a reverse proxy) and start the app with `HTTPS=1` and `TRUST_PROXY=1`.
  Phones also only allow "Use my location" on HTTPS pages.
- Ask the network team for a fixed address / host name for the lab PC, and open port 80 (or the port shown in the window) for the campus network.
- Other settings (environment variables): `PORT` (default 80, then 5000), `PUBLIC_URL` (the address shown in QR codes), `SECRET_KEY`.

## Features
- Specimens: one record per specimen (species, order, family, host plant, life stage, collector, date, place with latitude/longitude, notes) with several photos.
- Search and filters; Darwin Core CSV (GBIF / Symbiota style) and full research Excel export; complete species package (ZIP with photos + Excel).
- Photo library with labelling, annotation boxes, share links, WhatsApp / native share, QR page.
- **Annotation editor** (photo page): select, move and resize boxes with handles; change a box's class afterwards; zoom (mouse wheel, + / -,
  pinch on a phone) and pan (drag empty space, or hold Space); undo / redo (Ctrl+Z / Ctrl+Shift+Z); keyboard shortcuts (open
  "Keyboard and mouse shortcuts" under the photo; Esc leaves the Draw tool). Every change is saved immediately. **HD** loads the full-resolution original
  (download-approved users only; it counts as a download).
- **Classes**: the row of chips above the photo. Tap a chip to draw with that class (or press 1-9); each class has one fixed colour, and the eye on a chip
  hides or shows that class on the photo. While the **Select** tool is active, tapping a chip (or pressing 1-9) also relabels the selected box; while **Draw box**
  is active it only changes the class used for the next box, so the box you just drew is never relabelled by accident. Drawing with a hidden class shows it again.
  Administrators can rename, recolour, merge or delete unused classes under the ⚙ next to the chips (or **Admin > Label classes**).
  Labels that already existed on boxes become classes automatically when the app starts.
- **Annotated downloads** (need download permission, logged like other downloads):
  - photo page: **With boxes** (full-resolution JPEG with boxes and class names drawn on it), and **COCO / YOLO / CSV** for that one photo;
  - **Export menu**: *Annotated dataset* as a ZIP with the photos plus YOLO labels (`labels/*.txt`, `classes.txt`, `data.yaml`) or COCO (`annotations.json`).
    Only photos that have boxes are included, up to 500 per ZIP. Open `/export/annotations.zip?format=csv` for a CSV version, add `&images=0` to leave the photos out,
    or add gallery filters such as `&crop=Cotton` or `&label=aphid`.
- Photos are checked to be real images when uploaded; thumbnails and previews are generated automatically.
- Exports are protected against spreadsheet formula injection (text starting with `=`, `+`, `-`, `@` is stored as plain text).

## Moving from an older version
Copy your old `uploads` folder and `pestdb.sqlite3` into this folder. The database upgrades itself on first start.
