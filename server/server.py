#!/usr/bin/env python3
"""
Brewtopia Inventory server.

Python standard library only (no pip installs). Serves the tablet app and keeps
the one master copy of items, counts, staff, devices and the full change history
in a SQLite database under DATA_DIR.

Environment:
  PORT          default 8080
  DATA_DIR      default ./data (Docker: /data)
  APP_DIR       default ../app next to this file
  LOCATIONS     default "Coffee Shop,Office Stock"
  BACKUP_KEEP   nightly database copies to keep, default 30
"""
import datetime
import hashlib
import hmac
import json
import mimetypes
import os
import re
import secrets
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ.get("PORT", "8080"))
DATA_DIR = os.path.abspath(os.environ.get("DATA_DIR", os.path.join(HERE, "..", "data")))
APP_DIR = os.path.abspath(os.environ.get("APP_DIR", os.path.join(HERE, "..", "app")))
LOCATIONS = [l.strip() for l in os.environ.get("LOCATIONS", "Coffee Shop,Office Stock").split(",") if l.strip()]
BACKUP_KEEP = int(os.environ.get("BACKUP_KEEP", "30"))
VERSION = "2.0.0"

USER_SESSION_HOURS = 12          # an unlocked session's ops are accepted up to this long after unlock
SHIFT_HOURS = 14                 # a tablet's "on shift" barista expires after this
CLOCK_SLACK_SECONDS = 600        # tolerance for tablet clocks vs server clock
KIOSK_NOTES = {"scan-in", "scan-out", "undo"}   # what a locked tablet may still do (scanner use only)
ITEM_FIELDS = ["upc", "name", "type", "unitUpc", "unitsPerCase", "category", "brand", "size", "unit",
               "par", "reorder", "cost", "supplier", "serving", "sugarFree", "notes",
               "last_added", "last_used", "last_moved", "updated_at"]
MAX_BODY = 4 * 1024 * 1024

os.makedirs(os.path.join(DATA_DIR, "backups"), exist_ok=True)
DB_PATH = os.path.join(DATA_DIR, "inventory.db")
db_lock = threading.RLock()


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_iso(s):
    try:
        return datetime.datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def connect():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


DB = connect()
DB.executescript("""
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS staff (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'staff',
  pin_hash TEXT UNIQUE, active INTEGER NOT NULL DEFAULT 1, created_at TEXT);
CREATE TABLE IF NOT EXISTS devices (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, token_hash TEXT UNIQUE, location TEXT,
  settings TEXT NOT NULL DEFAULT '{}', shift_staff_id INTEGER, shift_started REAL,
  created_at TEXT, last_seen TEXT, revoked INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS sessions (
  token_hash TEXT PRIMARY KEY, staff_id INTEGER NOT NULL, device_id INTEGER NOT NULL,
  created REAL NOT NULL, ended REAL);
CREATE TABLE IF NOT EXISTS items (upc TEXT PRIMARY KEY, data TEXT NOT NULL, updated_at TEXT);
CREATE TABLE IF NOT EXISTS stock (
  upc TEXT NOT NULL, location TEXT NOT NULL, qty INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (upc, location));
CREATE TABLE IF NOT EXISTS ledger (
  id TEXT PRIMARY KEY, ts TEXT, received_at TEXT, device_id INTEGER, staff_id INTEGER,
  upc TEXT, item_name TEXT, location TEXT, kind TEXT, value INTEGER, applied INTEGER, result INTEGER,
  note TEXT, undo_of TEXT);
CREATE INDEX IF NOT EXISTS ledger_received ON ledger(received_at);
""")


def meta_get(key):
    row = DB.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else None


def meta_set(key, value):
    DB.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


if not meta_get("pin_secret"):
    meta_set("pin_secret", secrets.token_hex(32))
PIN_SECRET = meta_get("pin_secret").encode()


def pin_hash(pin):
    return hmac.new(PIN_SECRET, str(pin).encode(), hashlib.sha256).hexdigest()


def token_hash(token):
    return hashlib.sha256(str(token).encode()).hexdigest()


def valid_pin(pin):
    return isinstance(pin, str) and re.fullmatch(r"\d{4,8}", pin) is not None


# ---------------------------------------------------------------- items / stock

def clean_item(raw):
    item = {}
    for f in ITEM_FIELDS:
        v = raw.get(f, "")
        item[f] = "" if v is None else v
    item["upc"] = str(item["upc"]).strip()
    item["type"] = "case" if item.get("type") == "case" else "unit"
    item["name"] = str(item["name"])[:200]
    for f in ("par", "reorder"):
        try:
            item[f] = max(0, int(float(item[f] or 0)))
        except (TypeError, ValueError):
            item[f] = 0
    try:
        item["cost"] = max(0.0, round(float(str(item["cost"] or 0).replace("$", "")), 2))
    except (TypeError, ValueError):
        item["cost"] = 0.0
    if item["type"] == "case":
        try:
            item["unitsPerCase"] = max(1, int(item["unitsPerCase"] or 1))
        except (TypeError, ValueError):
            item["unitsPerCase"] = 1
        item["unitUpc"] = str(item["unitUpc"]).strip()
    else:
        item["unitsPerCase"] = ""
        item["unitUpc"] = ""
    item["sugarFree"] = item["sugarFree"] is True or str(item["sugarFree"]).lower() == "true"
    return item


def get_items():
    items = {}
    for row in DB.execute("SELECT upc, data FROM items"):
        it = json.loads(row["data"])
        it["stock"] = {l: 0 for l in LOCATIONS}
        items[row["upc"]] = it
    for row in DB.execute("SELECT upc, location, qty FROM stock"):
        if row["upc"] in items and row["location"] in LOCATIONS and items[row["upc"]]["type"] != "case":
            items[row["upc"]]["stock"][row["location"]] = row["qty"]
    return items


def item_exists(upc):
    return DB.execute("SELECT 1 FROM items WHERE upc=?", (upc,)).fetchone() is not None


def save_item(item):
    item = clean_item(item)
    item["updated_at"] = item.get("updated_at") or now_iso()
    DB.execute("INSERT INTO items(upc,data,updated_at) VALUES(?,?,?) "
               "ON CONFLICT(upc) DO UPDATE SET data=excluded.data, updated_at=excluded.updated_at",
               (item["upc"], json.dumps(item), item["updated_at"]))
    return item


def qty_at(upc, loc):
    row = DB.execute("SELECT qty FROM stock WHERE upc=? AND location=?", (upc, loc)).fetchone()
    return row["qty"] if row else 0


def set_qty(upc, loc, qty):
    DB.execute("INSERT INTO stock(upc,location,qty) VALUES(?,?,?) "
               "ON CONFLICT(upc,location) DO UPDATE SET qty=excluded.qty", (upc, loc, qty))


def state_payload():
    return {"items": list(get_items().values()), "locations": LOCATIONS, "serverTime": now_iso()}


# ---------------------------------------------------------------- auth helpers

class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


failed_unlocks = {}   # device_id -> [count, until_ts]


def staff_public(row):
    return {"id": row["id"], "name": row["name"], "role": row["role"], "active": bool(row["active"])}


def device_public(row):
    shift = None
    if row["shift_staff_id"] and row["shift_started"] and time.time() - row["shift_started"] < SHIFT_HOURS * 3600:
        s = DB.execute("SELECT * FROM staff WHERE id=?", (row["shift_staff_id"],)).fetchone()
        if s and s["active"]:
            shift = {"id": s["id"], "name": s["name"]}
    return {"id": row["id"], "name": row["name"], "location": row["location"],
            "settings": json.loads(row["settings"] or "{}"), "shift": shift,
            "lastSeen": row["last_seen"], "revoked": bool(row["revoked"])}


def session_for(token, device):
    """Return (staff_row, session_row) for a user token issued to this device, or (None, None)."""
    if not token:
        return None, None
    sess = DB.execute("SELECT * FROM sessions WHERE token_hash=?", (token_hash(token),)).fetchone()
    if not sess or sess["device_id"] != device["id"]:
        return None, None
    staff = DB.execute("SELECT * FROM staff WHERE id=?", (sess["staff_id"],)).fetchone()
    if not staff or not staff["active"]:
        return None, None
    return staff, sess


def session_valid_at(sess, ts):
    """An op made while unlocked is accepted even if it arrives later (offline), as long as it was
    made between unlock and lock/expiry."""
    limit = sess["created"] + USER_SESSION_HOURS * 3600
    if sess["ended"]:
        limit = min(limit, sess["ended"])
    op_time = parse_iso(ts) or time.time()
    return sess["created"] - CLOCK_SLACK_SECONDS <= op_time <= limit + CLOCK_SLACK_SECONDS


def require_admin_session(token, device):
    staff, sess = session_for(token, device)
    if not staff or sess["ended"] or time.time() > sess["created"] + USER_SESSION_HOURS * 3600:
        raise ApiError(401, "Unlock first")
    if staff["role"] != "admin":
        raise ApiError(403, "Manager PIN required")
    return staff


# ---------------------------------------------------------------- sync

def apply_sync(device, body, user_token):
    results = {}
    active_staff, active_sess = session_for(user_token, device)
    active_ok = bool(active_staff and not active_sess["ended"]
                     and time.time() <= active_sess["created"] + USER_SESSION_HOURS * 3600)
    is_admin = active_ok and active_staff["role"] == "admin"
    shift = device_public(device)["shift"]
    received = now_iso()

    # Item details: staff may add new items; changing or deleting existing ones needs a manager.
    for raw in body.get("items") or []:
        if not isinstance(raw, dict) or not str(raw.get("upc", "")).strip():
            continue
        upc = str(raw["upc"]).strip()
        exists = item_exists(upc)
        # Who made this edit? The session it was made under (it may arrive later, from an offline tablet).
        by_staff, by_sess = session_for(raw.get("_auth"), device)
        if by_staff and session_valid_at(by_sess, raw.get("updated_at")):
            ok_user, ok_admin = True, by_staff["role"] == "admin"
        else:
            ok_user, ok_admin = active_ok, is_admin
        if exists and not ok_admin:
            results["item:" + upc] = {"ok": False, "error": "Only a manager can change existing items"}
            continue
        if not exists and not ok_user:
            results["item:" + upc] = {"ok": False, "error": "Unlock to add new items"}
            continue
        save_item(raw)
        results["item:" + upc] = {"ok": True}

    for upc in body.get("deletes") or []:
        upc = str(upc)
        if not is_admin:
            results["delete:" + upc] = {"ok": False, "error": "Only a manager can delete items"}
            continue
        DB.execute("DELETE FROM items WHERE upc=?", (upc,))
        DB.execute("DELETE FROM stock WHERE upc=?", (upc,))
        results["delete:" + upc] = {"ok": True}

    items = {r["upc"]: json.loads(r["data"]) for r in DB.execute("SELECT upc, data FROM items")}
    for op in body.get("ops") or []:
        if not isinstance(op, dict) or not op.get("id"):
            continue
        op_id = str(op["id"])[:100]
        if DB.execute("SELECT 1 FROM ledger WHERE id=?", (op_id,)).fetchone():
            results[op_id] = {"ok": True, "duplicate": True}
            continue
        kind = op.get("kind")
        note = str(op.get("note") or "")[:120]
        loc = op.get("location")
        upc = str(op.get("upc") or "").strip()[:64]
        try:
            value = int(op.get("value") or 0)
        except (TypeError, ValueError):
            value = 0

        # Who made this change?
        staff_id = None
        op_staff, op_sess = session_for(op.get("userToken"), device)
        if op_staff and session_valid_at(op_sess, op.get("ts")):
            staff_id = op_staff["id"]
            op_admin = op_staff["role"] == "admin"
        elif kind in ("add", "unknown") and note in KIOSK_NOTES | {"unknown"}:
            staff_id = shift["id"] if shift else None      # scanner use on a locked tablet -> barista on shift
            op_admin = False
        else:
            results[op_id] = {"ok": False, "error": "Unlock to do that"}
            continue

        if kind == "unknown":
            DB.execute("INSERT INTO ledger(id,ts,received_at,device_id,staff_id,upc,item_name,location,kind,value,applied,result,note) "
                       "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (op_id, op.get("ts"), received, device["id"], staff_id, upc, "(unknown barcode)",
                        loc if loc in LOCATIONS else device["location"], "unknown", 0, 0, None, note))
            results[op_id] = {"ok": True}
            continue
        if kind not in ("add", "set") or loc not in LOCATIONS:
            results[op_id] = {"ok": False, "error": "Bad change"}
            continue
        if upc not in items or items[upc].get("type") == "case":
            results[op_id] = {"ok": False, "error": "Unknown item " + upc}
            continue
        if kind == "set" and not op_admin:
            results[op_id] = {"ok": False, "error": "Only a manager can correct counts"}
            continue

        before = qty_at(upc, loc)
        after = max(0, value) if kind == "set" else max(0, before + value)
        set_qty(upc, loc, after)
        DB.execute("INSERT INTO ledger(id,ts,received_at,device_id,staff_id,upc,item_name,location,kind,value,applied,result,note,undo_of) "
                   "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (op_id, op.get("ts"), received, device["id"], staff_id, upc, items[upc].get("name", ""), loc,
                    kind, value, after - before, after, note, op.get("undoOf")))
        results[op_id] = {"ok": True, "applied": after - before, "result": after}
    return results


# ---------------------------------------------------------------- backups

def backup_now(tag=None):
    name = "inventory-" + (tag or datetime.date.today().isoformat()) + ".db"
    path = os.path.join(DATA_DIR, "backups", name)
    with db_lock:
        dest = sqlite3.connect(path)
        DB.backup(dest)
        dest.close()
    files = sorted(f for f in os.listdir(os.path.join(DATA_DIR, "backups")) if f.startswith("inventory-") and f.endswith(".db"))
    for old in files[:-BACKUP_KEEP]:
        try:
            os.remove(os.path.join(DATA_DIR, "backups", old))
        except OSError:
            pass
    return path


def backup_loop():
    while True:
        try:
            today = datetime.date.today().isoformat()
            if meta_get("last_backup") != today:
                backup_now()
                with db_lock:
                    meta_set("last_backup", today)
        except Exception as e:  # keep running
            print("backup failed:", e, flush=True)
        time.sleep(3600)


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "BrewtopiaInventory/" + VERSION

    def log_message(self, fmt, *args):
        if os.environ.get("QUIET"):
            return
        super().log_message(fmt, *args)

    # -- helpers
    def send_json(self, status, obj):
        data = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            raise ApiError(413, "Request too large")
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n))
        except ValueError:
            raise ApiError(400, "Bad JSON")

    def device(self, required=True):
        tok = self.headers.get("X-Device-Token")
        row = DB.execute("SELECT * FROM devices WHERE token_hash=? AND revoked=0", (token_hash(tok),)).fetchone() if tok else None
        if not row and required:
            raise ApiError(401, "This tablet isn't registered (or was removed). Set it up again.")
        if row:
            DB.execute("UPDATE devices SET last_seen=? WHERE id=?", (now_iso(), row["id"]))
        return row

    def user_token(self):
        return self.headers.get("X-User-Token") or ""

    # -- routing
    def do_GET(self):
        self.route("GET")

    def do_POST(self):
        self.route("POST")

    def route(self, method):
        url = urlparse(self.path)
        path = url.path
        if not path.startswith("/api/"):
            if method != "GET":
                return self.send_json(405, {"ok": False, "error": "Method not allowed"})
            return self.static(path)
        try:
            with db_lock:
                DB.execute("BEGIN IMMEDIATE")
                try:
                    status, out = self.api(method, path, parse_qs(url.query))
                    DB.execute("COMMIT")
                except BaseException:
                    DB.execute("ROLLBACK")
                    raise
            if isinstance(out, tuple):   # file download
                ctype, fname, data = out
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            self.send_json(status, out)
        except ApiError as e:
            self.send_json(e.status, {"ok": False, "error": e.message})
        except Exception as e:
            import traceback
            traceback.print_exc()
            self.send_json(500, {"ok": False, "error": "Server error: " + str(e)})

    def static(self, path):
        if path in ("", "/"):
            path = "/index.html"
        full = os.path.abspath(os.path.join(APP_DIR, path.lstrip("/")))
        if not full.startswith(APP_DIR + os.sep) or not os.path.isfile(full):
            full = os.path.join(APP_DIR, "index.html") if "." not in os.path.basename(path) else None
        if not full or not os.path.isfile(full):
            self.send_response(404)
            self.end_headers()
            return
        with open(full, "rb") as f:
            data = f.read()
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        if full.endswith(".webmanifest"):
            ctype = "application/manifest+json"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def api(self, method, path, query):
        no_staff = DB.execute("SELECT COUNT(*) c FROM staff").fetchone()["c"] == 0

        if path == "/api/status" and method == "GET":
            return 200, {"ok": True, "setupNeeded": no_staff, "locations": LOCATIONS, "version": VERSION}

        if path == "/api/setup" and method == "POST":
            if not no_staff:
                raise ApiError(409, "Already set up")
            b = self.body()
            name, pin = str(b.get("name", "")).strip(), str(b.get("pin", ""))
            if not name or not valid_pin(pin):
                raise ApiError(400, "Enter your name and a 4–8 digit PIN")
            DB.execute("INSERT INTO staff(name,role,pin_hash,created_at) VALUES(?,?,?,?)", (name, "admin", pin_hash(pin), now_iso()))
            return 200, self.register_device(b)

        if path == "/api/devices/register" and method == "POST":
            b = self.body()
            admin = DB.execute("SELECT * FROM staff WHERE pin_hash=? AND active=1", (pin_hash(str(b.get("pin", ""))),)).fetchone()
            if not admin or admin["role"] != "admin":
                time.sleep(1)
                raise ApiError(403, "That isn't a manager PIN")
            return 200, self.register_device(b)

        device = self.device()

        if path == "/api/device" and method == "GET":
            return 200, {"ok": True, "device": device_public(device), "locations": LOCATIONS}

        if path == "/api/unlock" and method == "POST":
            fails = failed_unlocks.get(device["id"], [0, 0])
            if fails[1] > time.time():
                raise ApiError(429, f"Too many tries. Wait {int(fails[1] - time.time()) + 1}s.")
            pin = str(self.body().get("pin", ""))
            staff = DB.execute("SELECT * FROM staff WHERE pin_hash=? AND active=1", (pin_hash(pin),)).fetchone() if valid_pin(pin) else None
            if not staff:
                fails[0] += 1
                if fails[0] >= 5:
                    fails = [0, time.time() + 30]
                failed_unlocks[device["id"]] = fails
                raise ApiError(403, "PIN not recognized")
            failed_unlocks.pop(device["id"], None)
            token = secrets.token_urlsafe(32)
            DB.execute("INSERT INTO sessions(token_hash,staff_id,device_id,created) VALUES(?,?,?,?)",
                       (token_hash(token), staff["id"], device["id"], time.time()))
            DB.execute("UPDATE devices SET shift_staff_id=?, shift_started=? WHERE id=?", (staff["id"], time.time(), device["id"]))
            device = DB.execute("SELECT * FROM devices WHERE id=?", (device["id"],)).fetchone()
            return 200, {"ok": True, "userToken": token, "user": staff_public(staff), "device": device_public(device)}

        if path == "/api/lock" and method == "POST":
            b = self.body()
            DB.execute("UPDATE sessions SET ended=? WHERE token_hash=? AND ended IS NULL", (time.time(), token_hash(self.user_token())))
            if b.get("endShift"):
                DB.execute("UPDATE devices SET shift_staff_id=NULL, shift_started=NULL WHERE id=?", (device["id"],))
            device = DB.execute("SELECT * FROM devices WHERE id=?", (device["id"],)).fetchone()
            return 200, {"ok": True, "device": device_public(device)}

        if path == "/api/state" and method == "GET":
            return 200, dict(state_payload(), ok=True, device=device_public(device))

        if path == "/api/sync" and method == "POST":
            results = apply_sync(device, self.body(), self.user_token())
            device = DB.execute("SELECT * FROM devices WHERE id=?", (device["id"],)).fetchone()
            return 200, dict(state_payload(), ok=True, results=results, device=device_public(device))

        if path == "/api/activity" and method == "GET":
            # Recent changes made on this tablet (for the on-screen feed).
            rows = DB.execute("SELECT l.*, s.name staff_name FROM ledger l LEFT JOIN staff s ON s.id=l.staff_id "
                              "WHERE l.device_id=? ORDER BY l.received_at DESC, l.rowid DESC LIMIT 30", (device["id"],)).fetchall()
            return 200, {"ok": True, "entries": [ledger_public(r) for r in rows]}

        # ---- manager-only below
        admin = require_admin_session(self.user_token(), device)

        if path == "/api/history" and method == "GET":
            limit = min(1000, int((query.get("limit") or ["300"])[0]))
            where, args = [], []
            if query.get("staff"):
                where.append("l.staff_id=?"); args.append(int(query["staff"][0]))
            if query.get("upc"):
                where.append("l.upc=?"); args.append(query["upc"][0])
            if query.get("kind"):
                where.append("l.kind=?"); args.append(query["kind"][0])
            sql = ("SELECT l.*, s.name staff_name, d.name device_name FROM ledger l "
                   "LEFT JOIN staff s ON s.id=l.staff_id LEFT JOIN devices d ON d.id=l.device_id "
                   + ("WHERE " + " AND ".join(where) if where else "") +
                   " ORDER BY l.received_at DESC, l.rowid DESC LIMIT ?")
            rows = DB.execute(sql, args + [limit]).fetchall()
            return 200, {"ok": True, "entries": [ledger_public(r) for r in rows]}

        if path == "/api/staff" and method == "GET":
            return 200, {"ok": True, "staff": [staff_public(r) for r in DB.execute("SELECT * FROM staff ORDER BY active DESC, name")]}

        if path == "/api/staff" and method == "POST":
            b = self.body()
            name, pin, role = str(b.get("name", "")).strip(), str(b.get("pin", "")), b.get("role", "staff")
            if not name or not valid_pin(pin):
                raise ApiError(400, "Enter a name and a 4–8 digit PIN")
            if role not in ("staff", "admin"):
                raise ApiError(400, "Bad role")
            if DB.execute("SELECT 1 FROM staff WHERE pin_hash=?", (pin_hash(pin),)).fetchone():
                raise ApiError(409, "Someone already uses that PIN. Pick another.")
            DB.execute("INSERT INTO staff(name,role,pin_hash,created_at) VALUES(?,?,?,?)", (name, role, pin_hash(pin), now_iso()))
            return 200, {"ok": True}

        m = re.fullmatch(r"/api/staff/(\d+)", path)
        if m and method == "POST":
            sid = int(m.group(1))
            row = DB.execute("SELECT * FROM staff WHERE id=?", (sid,)).fetchone()
            if not row:
                raise ApiError(404, "Not found")
            b = self.body()
            if "name" in b and str(b["name"]).strip():
                DB.execute("UPDATE staff SET name=? WHERE id=?", (str(b["name"]).strip(), sid))
            if b.get("pin"):
                if not valid_pin(str(b["pin"])):
                    raise ApiError(400, "PIN must be 4–8 digits")
                other = DB.execute("SELECT id FROM staff WHERE pin_hash=?", (pin_hash(str(b["pin"])),)).fetchone()
                if other and other["id"] != sid:
                    raise ApiError(409, "Someone already uses that PIN. Pick another.")
                DB.execute("UPDATE staff SET pin_hash=? WHERE id=?", (pin_hash(str(b["pin"])), sid))
            for field in ("role", "active"):
                if field in b:
                    val = b[field] if field == "role" else (1 if b[field] else 0)
                    if field == "role" and val not in ("staff", "admin"):
                        raise ApiError(400, "Bad role")
                    DB.execute(f"UPDATE staff SET {field}=? WHERE id=?", (val, sid))
            admins = DB.execute("SELECT COUNT(*) c FROM staff WHERE role='admin' AND active=1").fetchone()["c"]
            if admins == 0:
                raise ApiError(400, "Keep at least one active manager")
            if "active" in b and not b["active"]:
                DB.execute("UPDATE sessions SET ended=? WHERE staff_id=? AND ended IS NULL", (time.time(), sid))
            return 200, {"ok": True}

        if path == "/api/devices" and method == "GET":
            return 200, {"ok": True, "devices": [device_public(r) for r in DB.execute("SELECT * FROM devices ORDER BY revoked, name")]}

        m = re.fullmatch(r"/api/devices/(\d+)", path)
        if m and method == "POST":
            did = int(m.group(1))
            b = self.body()
            if "name" in b and str(b["name"]).strip():
                DB.execute("UPDATE devices SET name=? WHERE id=?", (str(b["name"]).strip()[:60], did))
            if b.get("location") in LOCATIONS:
                DB.execute("UPDATE devices SET location=? WHERE id=?", (b["location"], did))
            if isinstance(b.get("settings"), dict):
                DB.execute("UPDATE devices SET settings=? WHERE id=?", (json.dumps(clean_settings(b["settings"])), did))
            if "revoked" in b:
                DB.execute("UPDATE devices SET revoked=? WHERE id=?", (1 if b["revoked"] else 0, did))
            return 200, {"ok": True}

        if path == "/api/import" and method == "POST":
            b = self.body()
            keep_counts = bool(b.get("keepCounts"))
            n = 0
            for raw in b.get("items") or []:
                if not isinstance(raw, dict) or not str(raw.get("upc", "")).strip():
                    continue
                item = save_item(raw)
                n += 1
                if keep_counts and item["type"] != "case" and isinstance(raw.get("stock"), dict):
                    for loc, q in raw["stock"].items():
                        if loc in LOCATIONS:
                            before = qty_at(item["upc"], loc)
                            after = max(0, int(q or 0))
                            set_qty(item["upc"], loc, after)
                            DB.execute("INSERT INTO ledger(id,ts,received_at,device_id,staff_id,upc,item_name,location,kind,value,applied,result,note) "
                                       "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                       ("imp-" + secrets.token_hex(8), now_iso(), now_iso(), device["id"], admin["id"], item["upc"],
                                        item["name"], loc, "set", after, after - before, after, "import"))
            return 200, dict(state_payload(), ok=True, imported=n)

        if path == "/api/backup" and method == "GET":
            data = json.dumps({"app": "brewtopia-inventory", "version": 3, "exported": now_iso(),
                               "locations": LOCATIONS, "items": get_items()}, indent=1).encode()
            return 200, ("application/json", f"brewtopia-inventory-{datetime.date.today().isoformat()}.json", data)

        raise ApiError(404, "Not found")

    def register_device(self, b):
        name = str(b.get("deviceName", "")).strip()[:60] or "Tablet"
        loc = b.get("location") if b.get("location") in LOCATIONS else LOCATIONS[0]
        token = secrets.token_urlsafe(32)
        DB.execute("INSERT INTO devices(name,token_hash,location,settings,created_at,last_seen) VALUES(?,?,?,?,?,?)",
                   (name, token_hash(token), loc, json.dumps(clean_settings(b.get("settings") or {})), now_iso(), now_iso()))
        row = DB.execute("SELECT * FROM devices WHERE token_hash=?", (token_hash(token),)).fetchone()
        return {"ok": True, "deviceToken": token, "device": device_public(row), "locations": LOCATIONS}


def clean_settings(s):
    def prefix(v):
        return str(v or "")[:10]
    mode = s.get("defaultMode") if s.get("defaultMode") in ("in", "out") else "in"
    try:
        lock = max(15, min(3600, int(s.get("autoLockSeconds") or 120)))
    except (TypeError, ValueError):
        lock = 120
    return {"inPrefix": prefix(s.get("inPrefix")), "outPrefix": prefix(s.get("outPrefix")),
            "defaultMode": mode, "autoLockSeconds": lock}


def ledger_public(r):
    keys = r.keys()
    return {"id": r["id"], "ts": r["ts"], "receivedAt": r["received_at"], "upc": r["upc"], "item": r["item_name"],
            "location": r["location"], "kind": r["kind"], "value": r["value"], "applied": r["applied"],
            "result": r["result"], "note": r["note"], "undoOf": r["undo_of"],
            "staff": r["staff_name"] if "staff_name" in keys else None,
            "device": r["device_name"] if "device_name" in keys else None}


def reset_pin_cli(name, pin):
    """Recovery: python server/server.py reset-pin "Jim" 1234  (makes that person an active manager)."""
    if not valid_pin(pin):
        raise SystemExit("PIN must be 4-8 digits")
    other = DB.execute("SELECT name FROM staff WHERE pin_hash=? AND name<>?", (pin_hash(pin), name)).fetchone()
    if other:
        raise SystemExit(f"{other['name']} already uses that PIN")
    row = DB.execute("SELECT id FROM staff WHERE name=?", (name,)).fetchone()
    if row:
        DB.execute("UPDATE staff SET pin_hash=?, role='admin', active=1 WHERE id=?", (pin_hash(pin), row["id"]))
    else:
        DB.execute("INSERT INTO staff(name,role,pin_hash,created_at) VALUES(?,?,?,?)", (name, "admin", pin_hash(pin), now_iso()))
    print(f"{name} is now an active manager with the new PIN.")


def main():
    import sys
    if len(sys.argv) == 4 and sys.argv[1] == "reset-pin":
        return reset_pin_cli(sys.argv[2], sys.argv[3])
    threading.Thread(target=backup_loop, daemon=True).start()
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"Brewtopia Inventory {VERSION} on :{PORT}  data={DATA_DIR}  locations={LOCATIONS}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
