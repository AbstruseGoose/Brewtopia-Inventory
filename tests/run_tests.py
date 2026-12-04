"""
End-to-end regression tests for Brewtopia Inventory.

Requires: python3 with playwright (+ chromium), node.
Run from the repo root:   python3 tests/run_tests.py

Serves index.html on localhost, runs the real apps-script/Code.gs against an
in-memory spreadsheet (tests/mock-apps-script.js), and drives two browser
"devices" through receive / use / move / edit / backup / sync.
"""
import json, os, subprocess, sys, time, threading, functools, http.server, socketserver, urllib.request
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_PORT, MOCK_PORT = 8770, 8765
SCRIPT_URL = "https://script.google.com/macros/s/TESTDEPLOYMENT/exec"
QUAGGA_LOCAL = os.environ.get("QUAGGA_JS")  # optional path to the real quagga.min.js (to verify SRI)

results = []
def check(name, cond, detail=""):
    results.append((name, bool(cond), detail))
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -> {detail}"))

class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a): pass

def serve_app():
    handler = functools.partial(Quiet, directory=ROOT)
    socketserver.TCPServer.allow_reuse_address = True
    srv = socketserver.TCPServer(("127.0.0.1", APP_PORT), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv

mock = subprocess.Popen(["node", os.path.join(ROOT, "tests", "mock-apps-script.js")],
                        env=dict(os.environ, PORT=str(MOCK_PORT)), stdout=subprocess.PIPE)
import atexit
atexit.register(mock.terminate)
mock.stdout.readline()
server = serve_app()
APP = f"http://127.0.0.1:{APP_PORT}/index.html"
mock_down = {"v": False}

def new_device(browser, name):
    ctx = browser.new_context()
    pg = ctx.new_page()
    pg.errors = []
    pg.dialog_answer = True
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.on("dialog", lambda d: d.accept() if pg.dialog_answer else d.dismiss())
    def quagga(route):
        if QUAGGA_LOCAL:
            route.fulfill(path=QUAGGA_LOCAL, content_type="text/javascript", headers={"Access-Control-Allow-Origin": "*"})
        else:
            route.abort()
    pg.route("https://cdn.jsdelivr.net/**", quagga)
    pg.route("https://world.openfoodfacts.org/**", lambda r: r.fulfill(status=404, body="{}"))
    def apps_script(route):
        if mock_down["v"]:
            return route.abort()
        req = urllib.request.Request(f"http://127.0.0.1:{MOCK_PORT}/", data=(route.request.post_data or "").encode(), method=route.request.method)
        body = urllib.request.urlopen(req).read()
        route.fulfill(status=200, body=body, content_type="application/json", headers={"Access-Control-Allow-Origin": "*"})
    pg.route("https://script.google.com/**", apps_script)
    pg.name = name
    return pg

def inv(pg):
    return pg.evaluate("JSON.parse(localStorage.getItem('brewtopia_inventory_v1')).items")

def stock(pg, upc):
    return inv(pg)[upc]["stock"]

def unlock_new(pg, pin="2468"):
    pg.goto(APP)
    pg.fill("#pinInput", pin); pg.fill("#pinConfirmInput", pin); pg.click("#loginBtn")
    pg.wait_for_selector("#mainArea", state="visible")

def receive(pg, upc, loc=None, n=1):
    pg.click("#btnReceive")
    if loc: pg.select_option("#receiveLocationSelect", loc)
    for _ in range(n):
        pg.fill("#receiveManualUpc", upc); pg.click("#receiveManualBtn")

def apply(pg):
    pg.click("#receiveApplyBtn")

def create_item(pg, upc, name, qty="1", loc=None):
    pg.click("#btnReceive")
    if loc: pg.select_option("#receiveLocationSelect", loc)
    pg.fill("#receiveManualUpc", upc); pg.click("#receiveManualBtn")
    pg.wait_for_selector("#itemModalBackdrop", state="visible")
    pg.wait_for_timeout(150)
    pg.fill("#modalName", name); pg.fill("#modalQty", qty)
    pg.click("#modalSaveBtn")
    apply(pg)

V = "012000001234"   # vanilla
C = "041383093287"   # whole milk

with sync_playwright() as p:
    b = p.chromium.launch()

    # ---------- PIN / lock ----------
    a = new_device(b, "A")
    a.goto(APP)
    check("first run asks to create a PIN", a.is_visible("#pinConfirmInput"))
    a.fill("#pinInput", "2468"); a.fill("#pinConfirmInput", "1111"); a.click("#loginBtn")
    check("mismatched PIN confirmation rejected", "match" in a.inner_text("#loginStatus"))
    a.fill("#pinInput", "2468"); a.fill("#pinConfirmInput", "2468"); a.click("#loginBtn")
    check("PIN set and unlocked", a.is_visible("#mainArea"))
    check("PIN not stored in plain text", "2468" not in a.evaluate("localStorage.getItem('brewtopia_pin_hash')"))
    check("old hard-coded PIN gone from source", "6251" not in open(os.path.join(ROOT, "index.html")).read())
    a.click("#lockBtn"); a.reload()
    check("lock survives reload", not a.is_visible("#mainArea") and a.is_visible("#loginCard"))
    a.fill("#pinInput", "9999"); a.press("#pinInput", "Enter")
    check("wrong PIN rejected", not a.is_visible("#mainArea"))
    a.fill("#pinInput", "2468"); a.press("#pinInput", "Enter")
    check("Enter key unlocks", a.is_visible("#mainArea"))

    # ---------- counting ----------
    create_item(a, V, "Vanilla Syrup", "1", "Office Stock")
    check("new item scanned once = 1 (was 2)", stock(a, V)["Office Stock"] == 1, stock(a, V))
    receive(a, V, n=3); apply(a)
    check("3 more scans = 4", stock(a, V)["Office Stock"] == 4, stock(a, V))
    receive(a, V, "Coffee Shop", 2); apply(a)
    check("receiving into Coffee Shop keeps Office separate", stock(a, V) == {"Coffee Shop": 2, "Office Stock": 4}, stock(a, V))
    check("Camper Caboose location removed", a.evaluate("LOCATIONS") == ["Coffee Shop", "Office Stock"]
          and "Caboose" not in a.inner_html("#receiveLocationSelect") + a.inner_html("#useLocationSelect") + a.inner_html("#locationFilter"))

    a.click("#btnMove"); a.fill("#moveManualUpc", V); a.click("#moveLookupBtn")
    a.select_option("#moveFromLocation", "Office Stock"); a.select_option("#moveToLocation", "Coffee Shop")
    a.fill("#moveQuantity", "1"); a.click("#moveExecuteBtn")
    check("move 1 moves exactly 1", stock(a, V) == {"Coffee Shop": 3, "Office Stock": 3}, stock(a, V))
    a.fill("#moveManualUpc", V); a.click("#moveLookupBtn")
    a.select_option("#moveFromLocation", "Coffee Shop"); a.select_option("#moveToLocation", "Office Stock")
    a.fill("#moveQuantity", "5"); a.click("#moveExecuteBtn")
    check("can't move more than the source has", stock(a, V)["Coffee Shop"] == 3 and "Only 3" in a.inner_text("#moveStatus"))

    a.click("#btnUse"); a.select_option("#useLocationSelect", "")
    a.fill("#useManualUpc", V); a.press("#useManualUpc", "Enter")
    check("use (any location) takes from Coffee Shop first", stock(a, V) == {"Coffee Shop": 2, "Office Stock": 3}, stock(a, V))
    a.select_option("#useLocationSelect", "Office Stock")
    for _ in range(4):
        a.fill("#useManualUpc", V); a.press("#useManualUpc", "Enter")
    check("use at a location stops at 0 with a warning", stock(a, V)["Office Stock"] == 0 and "Nothing was subtracted" in a.inner_text("#useStatus"))
    a.reload(); a.wait_for_selector("#mainArea", state="visible")
    check("one-time count reset doesn't repeat on later loads", stock(a, V) == {"Coffee Shop": 2, "Office Stock": 0}, stock(a, V))

    # ---------- scanner input ----------
    a.click("#btnReceive"); a.select_option("#receiveLocationSelect", "Office Stock")
    a.click("#receiveManualUpc"); a.keyboard.type(V); a.keyboard.press("Enter")
    check("wedge scan into UPC box adds once and clears box",
          a.evaluate(f"receiveScans['Office Stock|{V}'].count") == 1 and a.input_value("#receiveManualUpc") == "")
    a.click("#receiveSearchInput"); a.keyboard.type(V); a.keyboard.press("Enter")
    check("UPC in search box + Enter adds once", a.evaluate(f"receiveScans['Office Stock|{V}'].count") == 2)
    a.evaluate("document.activeElement.blur()")
    a.keyboard.type(V, delay=5); a.keyboard.press("Enter")
    check("wedge scan with nothing focused adds once", a.evaluate(f"receiveScans['Office Stock|{V}'].count") == 3)
    a.click(".rcv-minus")
    check("−1 on receive list works", a.evaluate(f"receiveScans['Office Stock|{V}'].count") == 2)
    a.click("#receiveClearListBtn")
    check("clear list empties it", a.evaluate("Object.keys(receiveScans).length") == 0)

    a.fill("#receiveManualUpc", "099999999999"); a.click("#receiveManualBtn"); a.wait_for_timeout(150)
    a.fill("#modalName", "Oat Milk Case"); a.select_option("#modalType", "case")
    a.click("#modalUnitUpc"); a.keyboard.type(C); a.keyboard.press("Enter")
    check("Enter inside the form doesn't wipe it", a.input_value("#modalName") == "Oat Milk Case" and a.input_value("#modalUpc") == "099999999999")
    a.fill("#modalUnitsPerCase", "6"); a.fill("#modalQty", "2"); a.click("#modalSaveBtn")
    apply(a)
    check("new case auto-creates unit and receives 2 cases = 12 units", inv(a)[C]["stock"]["Office Stock"] == 12, inv(a).get(C))
    receive(a, "099999999999"); apply(a)
    check("scanning an existing case adds 6 units", inv(a)[C]["stock"]["Office Stock"] == 18)
    a.fill("#receiveManualUpc", "077777777777"); a.click("#receiveManualBtn"); a.wait_for_timeout(150)
    check("qty field visible for a new unit after making a case", a.is_visible("#modalQty"))
    a.click("#modalCancelBtn")

    if QUAGGA_LOCAL:
        check("pinned Quagga loads with integrity check", a.evaluate("typeof Quagga") == "object")
        G = "036000291452"  # valid UPC-A check digit (camera path validates it)
        a.evaluate(f"inventory['{G}']=normalizeItem({{upc:'{G}',name:'Test Item'}}); commit(); currentScanMode='receive'; receiveScans={{}};")
        fake = "{codeResult:{code:'0%s',decodedCodes:[{error:0.01}]}}" % G  # EAN-13 form, as cameras often read it
        for _ in range(8):
            a.evaluate(f"onQuaggaDetected({fake})"); a.wait_for_timeout(200)
        n1 = a.evaluate(f"(receiveScans['Office Stock|{G}']||{{count:0}}).count")
        a.wait_for_timeout(2700); a.evaluate(f"onQuaggaDetected({fake})")
        n2 = a.evaluate(f"(receiveScans['Office Stock|{G}']||{{count:0}}).count")
        check("camera: bottle held in view counts once, re-scan after cooldown counts again", n1 == 1 and n2 == 2, (n1, n2))
        a.evaluate(f"currentScanMode=null; receiveScans={{}}; delete inventory['{G}']; commit(); renderReceiveList()")

    # ---------- edit / XSS ----------
    a.click("#btnInventory"); a.fill("#invSearch", "vanilla"); a.click(".edit-btn")
    a.fill("#editStock0", "7"); a.check("#modalSugarFree"); a.click("#modalSaveBtn")
    check("edit sets per-location count", stock(a, V)["Coffee Shop"] == 7)
    a.evaluate("""inventory['111111111116']=normalizeItem({upc:'111111111116',name:'<img src=x onerror="window.__xss=1">',qty:1});commit()""")
    a.fill("#invSearch", ""); a.wait_for_timeout(200)
    check("HTML in item names is not executed", not a.evaluate("window.__xss===1") and "<img" in a.inner_text("#inventoryBody"))
    a.click("#btnInventory"); a.select_option("#locationFilter", "Office Stock")
    check("location filter hides items with none there", "Vanilla" not in a.inner_text("#inventoryBody"))
    a.select_option("#locationFilter", "")

    # ---------- backup ----------
    before = inv(a)
    with a.expect_download() as d: a.click("#btnExportHtml")
    path = d.value.path()
    a.evaluate("inventory={}; commit()")
    a.dialog_answer = False
    a.set_input_files("#importFileInput", path); a.wait_for_timeout(300)
    check("restore asks first (cancel keeps data)", inv(a) == {})
    a.dialog_answer = True
    a.evaluate("el.importFileInput.value=''")
    a.set_input_files("#importFileInput", path); a.wait_for_timeout(300)
    after = inv(a)
    check("backup round-trip is lossless (counts, sugar-free, cases)",
          after[V]["stock"] == before[V]["stock"] and after[V]["sugarFree"] is True and after["099999999999"]["type"] == "case",
          (after.get(V), before.get(V)))
    legacy = ("<table><tbody><tr><td>Syrup</td><td>Caramel</td><td>unit</td><td></td><td></td><td>Monin</td><td>Coffee Shop</td>"
              "<td>012000001235</td><td>750ml</td><td>bottle</td><td>5</td><td>6</td><td>0</td><td>$9.50</td><td></td><td></td><td></td></tr></tbody></table>")
    open("/tmp/legacy.html", "w").write(legacy)
    a.set_input_files("#importFileInput", "/tmp/legacy.html"); a.wait_for_timeout(300)
    check("old Dec-2025 export still imports", stock(a, "012000001235")["Coffee Shop"] == 5)
    a.evaluate("el.importFileInput.value=''"); a.set_input_files("#importFileInput", path); a.wait_for_timeout(300)

    # ---------- migration from old app data ----------
    m = new_device(b, "M")
    m.goto(APP)
    m.evaluate(f"""localStorage.setItem('brewtopia_inventory_v1', JSON.stringify({{items:{{'{V}':{{upc:'{V}',name:'Vanilla',qty:5,par:6,location:'Camper Caboose',type:'unit'}}}}}}));
                  localStorage.setItem('brewtopia_pin_ok','1')""")
    m.reload()
    check("old auto-unlock flag no longer bypasses PIN", not m.is_visible("#mainArea"))
    m.fill("#pinInput", "1357"); m.fill("#pinConfirmInput", "1357"); m.click("#loginBtn")
    check("relaunch reset: counts cleared to 0", stock(m, V) == {"Coffee Shop": 0, "Office Stock": 0}, stock(m, V))
    check("relaunch reset: UPC library kept (name, par)", inv(m)[V]["name"] == "Vanilla" and inv(m)[V]["par"] == 6, inv(m)[V])

    # ---------- multi-device sync ----------
    def connect(pg, key="test-key"):
        pg.click("#btnSheetsConfig"); pg.fill("#sheetsScriptUrl", SCRIPT_URL); pg.fill("#sheetsSyncKey", key)
        pg.click("#sheetsConfigSaveBtn"); pg.wait_for_timeout(800)

    connect(a, "wrong")
    check("wrong sync key is reported", "Wrong sync key" in a.inner_text("#globalStatus"))
    connect(a)
    check("device A uploads on first sync", "Synced" in a.inner_text("#sessionInfo"), a.inner_text("#sessionInfo"))
    bdev = new_device(b, "B")
    unlock_new(bdev, "8642")
    connect(bdev)
    check("device B downloads A's inventory", stock(bdev, V) == stock(a, V), (stock(bdev, V), stock(a, V)))

    shop0 = stock(a, V)["Coffee Shop"]; off0 = stock(a, V)["Office Stock"]
    mock_down["v"] = True
    a.click("#btnUse"); a.select_option("#useLocationSelect", "Coffee Shop")
    a.fill("#useManualUpc", V); a.press("#useManualUpc", "Enter"); a.wait_for_timeout(3200)
    check("offline: change kept and flagged as not synced", "waiting" in a.inner_text("#sessionInfo") or "not synced" in a.inner_text("#sessionInfo"), a.inner_text("#sessionInfo"))
    receive(bdev, V, "Office Stock", 2); apply(bdev)
    mock_down["v"] = False
    a.click("#btnSyncNow"); a.wait_for_timeout(600)
    bdev.click("#btnSyncNow"); bdev.wait_for_timeout(600)
    a.click("#btnSyncNow"); a.wait_for_timeout(600)
    exp = {"Coffee Shop": shop0 - 1, "Office Stock": off0 + 2}
    check("simultaneous changes on two devices both survive", stock(a, V) == exp and stock(bdev, V) == exp, (stock(a, V), stock(bdev, V), exp))

    bdev.click("#btnInventory"); bdev.fill("#invSearch", "oat milk case"); bdev.click(".edit-btn"); bdev.click("#modalDeleteBtn")
    bdev.wait_for_timeout(3200)
    a.click("#btnSyncNow"); a.wait_for_timeout(600)
    check("delete on one device removes it everywhere", "099999999999" not in inv(a))
    sheet = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{MOCK_PORT}/__sheets").read())
    check("Sheet keeps UPC leading zeros", any(r and r[0] == V for r in sheet["Items"]))
    check("Stock tab shows per-location counts", sheet["Stock"][0][4:7] == ["Coffee Shop", "Office Stock", "Total"])

    for pg in (a, bdev, m):
        check(f"no JavaScript errors on device {pg.name}", not pg.errors, pg.errors)
    b.close()

mock.terminate()
server.shutdown()
failed = [r for r in results if not r[1]]
print(f"\n{len(results) - len(failed)}/{len(results)} passed")
sys.exit(1 if failed else 0)
