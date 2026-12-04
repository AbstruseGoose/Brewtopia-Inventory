"""
End-to-end tests for Brewtopia Inventory (self-hosted).

Requires python3 + playwright (with chromium). Run from the repo root:
    python3 tests/run_tests.py

Starts the real server on a temp data folder and drives two "tablets" (Office and Shop)
with simulated keyboard-wedge barcode scanners.
"""
import json, os, shutil, socket, subprocess, sys, tempfile, time, urllib.request
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = 8791
BASE = f"http://127.0.0.1:{PORT}"
DATA = tempfile.mkdtemp(prefix="bi-test-")
results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -> {detail}"), flush=True)


def start_server():
    p = subprocess.Popen([sys.executable, os.path.join(ROOT, "server", "server.py")],
                         env=dict(os.environ, PORT=str(PORT), DATA_DIR=DATA, QUIET="1"))
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", PORT), timeout=0.2).close()
            return p
        except OSError:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def db(sql):
    import sqlite3
    c = sqlite3.connect(os.path.join(DATA, "inventory.db"))
    try:
        return c.execute(sql).fetchall()
    finally:
        c.close()


def qty(upc, loc):
    r = db(f"SELECT qty FROM stock WHERE upc='{upc}' AND location='{loc}'")
    return r[0][0] if r else 0


server = start_server()

V = "036000291452"     # Vanilla (valid UPC-A)
M = "041383093280"     # Milk
U = "099999999993"     # never registered


def tablet(browser, name):
    ctx = browser.new_context(viewport={"width": 1024, "height": 768})
    pg = ctx.new_page()
    pg.errors = []
    pg.blocked = False
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.on("dialog", lambda d: d.accept())
    pg.route("https://world.openfoodfacts.org/**", lambda r: r.fulfill(status=404, body="{}"))
    pg.route(f"{BASE}/api/**", lambda r: r.abort() if pg.blocked else r.continue_())
    pg.name = name
    return pg


def scan(pg, code):
    """Simulate a keyboard-wedge scanner: a fast burst of keys then Enter."""
    pg.keyboard.type(code, delay=0)
    pg.keyboard.press("Enter")
    pg.wait_for_timeout(150)


def pin(pg, digits):
    for d in digits:
        pg.click(f'#pinPad button[data-k="{d}"]')
    pg.click('#pinPad button[data-k="go"]')
    pg.wait_for_timeout(400)


def settle(*pages):
    for pg in pages:
        pg.evaluate("syncNow()")
        pg.wait_for_function("!syncing && pendingCount() === 0", timeout=5000)


def toast(pg):
    return pg.inner_text("#toast")


with sync_playwright() as p:
    b = p.chromium.launch()
    office = tablet(b, "office")

    # ---------------- setup + PINs ----------------
    office.goto(BASE)
    office.wait_for_selector("#setupScreen:not(.hidden)")
    check("fresh server shows first-time setup", True)
    office.fill("#setupName", "Jim"); office.fill("#setupPin", "1234"); office.fill("#setupPin2", "1234")
    office.fill("#setupDevice", "Office Tablet"); office.select_option("#setupLocation", "Office Stock")
    office.click("#setupBtn")
    office.wait_for_selector("#lockScreen:not(.hidden)")
    check("setup creates manager and lands on lock screen", office.inner_text("#lockDeviceName") == "Office Tablet")
    status = json.loads(urllib.request.urlopen(BASE + "/api/status").read())
    check("setup can't be run twice", status["setupNeeded"] is False)

    pin(office, "9999")
    check("wrong PIN rejected", office.is_visible("#lockScreen") and "not recognized" in office.inner_text("#lockStatus"))
    pin(office, "1234")
    check("manager unlocks with PIN pad", office.is_visible("#mainScreen"))
    check("manager sees History and Manage", office.is_visible('.tab[data-tab="history"]') and office.is_visible('.tab[data-tab="manage"]'))

    office.click('.tab[data-tab="manage"]'); office.wait_for_timeout(300)
    for name, code in (("Sam", "2222"), ("Ava", "3333")):
        office.fill("#newStaffName", name); office.fill("#newStaffPin", code); office.click("#addStaffBtn"); office.wait_for_timeout(300)
    office.fill("#newStaffName", "Dup"); office.fill("#newStaffPin", "2222"); office.click("#addStaffBtn"); office.wait_for_timeout(300)
    check("baristas added; duplicate PIN refused", len(db("SELECT * FROM staff")) == 3 and "already uses" in office.inner_text("#staffStatus"))
    check("PINs not stored in plain text", all(r[0] not in ("1234", "2222", "3333") for r in db("SELECT pin_hash FROM staff")))

    # ---------------- scanning in (office) ----------------
    office.click('.tab[data-tab="scan"]')
    scan(office, V)
    office.wait_for_selector("#itemModal:not(.hidden)")
    office.wait_for_timeout(200)
    office.fill("#mName", "Vanilla Syrup"); office.fill("#mPar", "6"); office.fill("#mQty", "3"); office.click("#mSave")
    settle(office)
    check("new barcode → describe once → 3 received at the tablet's location", qty(V, "Office Stock") == 3, db("SELECT * FROM stock"))
    scan(office, V); scan(office, V)
    settle(office)
    check("two more scans = 5 (each scan counts once)", qty(V, "Office Stock") == 5)
    check("big on-screen confirmation", "Vanilla Syrup" in toast(office) and "Office Stock now 5" in toast(office), toast(office))

    office.click("#nameSearch"); office.keyboard.type("van", delay=120)
    scan(office, V)
    settle(office)
    check("scanning while typing in a box: counted, and the box isn't filled with digits",
          qty(V, "Office Stock") == 6 and office.input_value("#nameSearch") == "van", office.input_value("#nameSearch"))
    office.fill("#nameSearch", "")

    scan(office, M)
    office.wait_for_selector("#itemModal:not(.hidden)"); office.wait_for_timeout(200)
    office.fill("#mName", "Whole Milk"); office.fill("#mQty", "4"); office.fill("#mPar", "4"); office.click("#mSave")
    settle(office)
    check("second item created", qty(M, "Office Stock") == 4)

    office.click(".mode-btn.out")
    office.click("#manualUpc"); office.keyboard.type(V, delay=110); office.fill("#manualQty", "2")
    office.click("#manualBtn")
    settle(office)
    check("typed UPC (slow typing isn't mistaken for a scanner) with qty 2 OUT", qty(V, "Office Stock") == 4, qty(V, "Office Stock"))
    office.click("#mainFeed .undo-btn")
    settle(office)
    check("Undo puts it back", qty(V, "Office Stock") == 6, qty(V, "Office Stock"))
    office.click(".mode-btn.in")

    # move 4 vanilla + 2 milk to the shop
    office.click('.tab[data-tab="move"]')
    scan(office, V)
    office.fill("#moveQty", "4"); office.click("#moveBtn")
    office.fill("#moveUpc", M); office.click("#moveLookupBtn"); office.fill("#moveQty", "2"); office.click("#moveBtn")
    settle(office)
    check("move transfers exactly the amount", (qty(V, "Office Stock"), qty(V, "Coffee Shop"), qty(M, "Coffee Shop")) == (2, 4, 2),
          (qty(V, "Office Stock"), qty(V, "Coffee Shop"), qty(M, "Coffee Shop")))

    # ---------------- shop tablet ----------------
    shop = tablet(b, "shop")
    shop.goto(BASE)
    shop.wait_for_selector("#registerScreen:not(.hidden)")
    shop.fill("#regName", "Shop Tablet"); shop.select_option("#regLocation", "Coffee Shop"); shop.select_option("#regMode", "out")
    shop.fill("#regPin", "2222"); shop.click("#regBtn"); shop.wait_for_timeout(1300)
    check("barista PIN can't register a tablet", shop.is_visible("#registerScreen") and "manager" in shop.inner_text("#regStatus"))
    shop.fill("#regPin", "1234"); shop.click("#regBtn")
    shop.wait_for_selector("#lockScreen:not(.hidden)")
    check("manager PIN registers the shop tablet", shop.inner_text("#lockDeviceName") == "Shop Tablet")

    office.click('.tab[data-tab="manage"]'); office.wait_for_timeout(400)
    office.locator(".dev-edit").nth(1).click()
    office.fill("#dOutPrefix", "O"); office.fill("#dInPrefix", "I"); office.click("#dSave"); office.wait_for_timeout(400)
    check("prefixes saved", db("SELECT settings FROM devices WHERE name='Shop Tablet'")[0][0].count('"O"') == 1)
    scan(office, "O" + V)
    check("scanner test on Manage shows the route and counts nothing", "Scanner test only" in toast(office) and qty(V, "Office Stock") == 2)
    shop.evaluate("syncNow()"); shop.wait_for_timeout(400)

    pin(shop, "2222")
    check("Sam unlocks shop tablet", shop.is_visible("#mainScreen") and "Sam" in shop.inner_text("#mainWho"))
    check("barista doesn't see History/Manage", not shop.is_visible('.tab[data-tab="history"]') and not shop.is_visible('.tab[data-tab="manage"]'))
    shop.click('.tab[data-tab="inventory"]')
    check("barista has no Edit buttons", shop.locator(".edit-btn").count() == 0 and "Vanilla" in shop.inner_text("#invBody"))
    shop.click("#lockBtn"); shop.wait_for_timeout(300)
    check("lock keeps Sam on shift", "Sam" in shop.inner_text("#lockShift"))

    scan(shop, "O" + V)       # trash-can scanner while locked
    settle(shop)
    check("trash-can scanner works while locked (−1 at Coffee Shop)", qty(V, "Coffee Shop") == 3, qty(V, "Coffee Shop"))
    check("…and is credited to the barista on shift",
          db("SELECT s.name FROM ledger l JOIN staff s ON s.id=l.staff_id WHERE l.note='scan-out' ORDER BY l.rowid DESC LIMIT 1")[0][0] == "Sam")
    scan(shop, "I" + M)       # handheld scanning in
    settle(shop)
    check("handheld (IN prefix) adds at Coffee Shop", qty(M, "Coffee Shop") == 3)
    scan(shop, V)             # unprefixed → tablet default (OUT)
    settle(shop)
    check("unprefixed scan uses the tablet's default (OUT)", qty(V, "Coffee Shop") == 2)
    check("lock screen shows the recent scans", "Vanilla Syrup" in shop.inner_text("#lockFeed"))
    shop.locator("#lockFeed .undo-btn").first.click()
    settle(shop)
    check("Undo works from the lock screen", qty(V, "Coffee Shop") == 3)

    scan(shop, "O" + U)
    settle(shop)
    check("unknown barcode: warned, not counted, logged for the manager",
          "Unknown barcode" in toast(shop) and db(f"SELECT kind FROM ledger WHERE upc='{U}'") == [("unknown",)])

    for _ in range(4):
        scan(shop, "O" + M)
    settle(shop)
    check("scanning out at 0 warns and stays 0", qty(M, "Coffee Shop") == 0 and "already 0" in toast(shop), toast(shop))

    pin(shop, "3333")
    r = shop.evaluate("""async () => {
        const res = await fetch('/api/sync', {method:'POST', headers:{'Content-Type':'application/json','X-Device-Token':deviceToken,'X-User-Token':session.userToken},
          body: JSON.stringify({ops:[{id:'hack1',ts:new Date().toISOString(),kind:'set',upc:'%s',location:'Coffee Shop',value:99,note:'x',userToken:session.userToken}]})});
        return (await res.json()).results.hack1; }""" % V)
    check("barista can't overwrite counts (server-enforced)", r["ok"] is False and qty(V, "Coffee Shop") == 3, r)
    h = shop.evaluate("fetch('/api/history',{headers:{'X-Device-Token':deviceToken,'X-User-Token':session.userToken}}).then(r=>r.status)")
    check("barista can't read history (server-enforced)", h == 403, h)
    shop.click("#lockBtn"); shop.wait_for_timeout(300)
    check("shift switches to whoever unlocked last", "Ava" in shop.inner_text("#lockShift"))

    # ---------------- offline + two tablets at once ----------------
    shop.blocked = True
    scan(shop, "O" + V)
    shop.wait_for_timeout(600)
    check("server down: scan still shows and waits", "waiting" in shop.inner_text("#lockSync") and "Vanilla" in toast(shop), shop.inner_text("#lockSync"))
    office.click('.tab[data-tab="scan"]')
    office.click(".mode-btn.out"); office.fill("#manualUpc", V); office.click("#manualBtn"); office.click(".mode-btn.in")
    settle(office)
    shop.blocked = False
    settle(shop, office)
    check("offline scan delivered later; both tablets' changes count",
          (qty(V, "Coffee Shop"), qty(V, "Office Stock")) == (2, 1), (qty(V, "Coffee Shop"), qty(V, "Office Stock")))
    check("both tablets show the same numbers",
          office.evaluate(f"inventory['{V}'].stock") == shop.evaluate(f"inventory['{V}'].stock"))
    check("offline scan credited to Ava (on shift)",
          db("SELECT s.name FROM ledger l JOIN staff s ON s.id=l.staff_id WHERE l.device_id=2 ORDER BY l.rowid DESC LIMIT 1")[0][0] == "Ava")

    # ---------------- manager tools ----------------
    office.click('.tab[data-tab="inventory"]')
    office.fill("#invSearch", "vanilla"); office.click(".edit-btn")
    office.fill("#mCount0", "10"); office.click("#mSave")
    settle(office, shop)
    check("manager count correction reaches the other tablet", shop.evaluate(f"inventory['{V}'].stock['Coffee Shop']") == 10)
    office.fill("#invSearch", ""); office.check("#invReorder")
    check("Needs reorder shows low items with order qty", "Whole Milk" in office.inner_text("#invBody") and "order" in office.inner_text("#invBody"))
    office.uncheck("#invReorder")

    office.click('.tab[data-tab="history"]'); office.wait_for_timeout(500)
    hist = office.inner_text("#histBody")
    check("history shows who did what", "Sam" in hist and "Ava" in hist and "set to 10" in hist and "unknown barcode" in hist, hist[:300])
    office.select_option("#histStaff", label="Sam"); office.wait_for_timeout(400)
    check("history filters by person", "Ava" not in office.inner_text("#histBody") and "Sam" in office.inner_text("#histBody"))

    legacy = ("<table><tbody><tr><td>Syrup</td><td>Caramel Syrup</td><td>unit</td><td></td><td></td><td>Monin</td><td>Camper Caboose</td>"
              "<td>012000001235</td><td>750ml</td><td>bottle</td><td>5</td><td>6</td><td>0</td><td>$9.50</td><td></td><td></td><td></td></tr></tbody></table>")
    lp = os.path.join(DATA, "old-export.html"); open(lp, "w").write(legacy)
    office.click('.tab[data-tab="manage"]'); office.wait_for_timeout(300)
    office.set_input_files("#importFile", lp); office.wait_for_timeout(800)
    check("old phone-app export imports the UPC library with counts at 0",
          db("SELECT upc FROM items WHERE upc='012000001235'") and qty("012000001235", "Office Stock") == 0 and qty("012000001235", "Coffee Shop") == 0)

    with office.expect_download() as d:
        office.click("#backupBtn")
    bk = json.load(open(d.value.path()))
    check("backup download has items + counts", bk["items"][V]["stock"]["Coffee Shop"] == 10)

    office.evaluate("lastActivity = Date.now() - 10*60*1000")
    office.wait_for_timeout(5600)
    check("idle tablet auto-locks", office.is_visible("#lockScreen"))

    pin(office, "1234")
    office.click('.tab[data-tab="manage"]'); office.wait_for_timeout(400)
    office.locator(".dev-edit").nth(1).click(); office.click("#dRemove"); office.wait_for_timeout(300)
    shop.reload(); shop.wait_for_timeout(800)
    check("removed tablet must be set up again", shop.is_visible("#registerScreen"))

    server.terminate(); server.wait()
    server = start_server()
    check("data survives a server restart", qty(V, "Coffee Shop") == 10 and len(db("SELECT * FROM staff")) == 3)
    office.reload(); office.wait_for_timeout(800)
    check("tablet reconnects after restart", office.is_visible("#mainScreen") or office.is_visible("#lockScreen"))

    for pg in (office, shop):
        check(f"no JavaScript errors on {pg.name} tablet", not pg.errors, pg.errors)
    b.close()

body = subprocess.run(["curl", "-s", "--path-as-is", BASE + "/../server/server.py"], capture_output=True, text=True).stdout
check("server files can't be downloaded", "PIN_SECRET" not in body)
check("nightly backup written", any(f.endswith(".db") for f in os.listdir(os.path.join(DATA, "backups"))))

server.terminate()
shutil.rmtree(DATA, ignore_errors=True)
failed = [r for r in results if not r[1]]
print(f"\n{len(results) - len(failed)}/{len(results)} passed")
sys.exit(1 if failed else 0)
