# Brewtopia Inventory

Barcode inventory for Brewtopia Craft Coffee. It runs on **your own server**, and staff use **tablets with barcode scanners**. There are no phone cameras, no Google account and no cloud service involved.

- **Office tablet + handheld scanner:** receive deliveries and check stock.
- **Shop tablet + two scanners:**
  - a hands-free scanner over the trash can scans items **OUT** as empties are tossed
  - a handheld scanner scans deliveries **IN**
- **Every barista has their own PIN.** The history shows who scanned, moved or used what, and when.
- Locations: **Coffee Shop** and **Office Stock**.

```
 Shop tablet ───┐                              ┌─── Office tablet
 (trash + handheld scanners)                  (handheld scanner)
                │    Tailscale (private, encrypted)    │
                └──────────►  Home server  ◄───────────┘
                         Docker: inventory app + SQLite
                         nightly backups in /data/backups
```

## 1. Install on the home server

The server needs Docker and Tailscale.

```bash
git clone https://github.com/AbstruseGoose/Brewtopia-Inventory.git
cd Brewtopia-Inventory
docker compose up -d --build
curl http://127.0.0.1:8088/api/status     # → {"ok": true, "setupNeeded": true, ...}
```

Publish it to your tailnet over HTTPS:

```bash
sudo tailscale serve --bg --https=443 http://127.0.0.1:8088
tailscale serve status     # shows the address, e.g. https://homeserver.your-tailnet.ts.net
```

- If port 443 is already used by another Tailscale Serve app on that box, use `--https=8443` and add `:8443` to the address.
- To use a different local port, put `INVENTORY_PORT=9000` in a `.env` file next to `docker-compose.yml`.
- The app is bound to `127.0.0.1` only. Nothing is exposed to your LAN or the internet except through Tailscale.

**Updating later:** `git pull && docker compose up -d --build`. Data lives in the `inventory-data` Docker volume and survives updates.

## 2. Set up the tablets

On each tablet:
1. Install the **Tailscale** app and sign in to your tailnet. Turn on its *Always-on* option so it stays connected.
2. Open the address from step 1 in Chrome, then **⋮ → Add to Home screen** so it opens full-screen like an app.
3. **First tablet only:** you'll see *First-time setup*. Enter your name and a **manager PIN**, name the tablet (e.g. "Office Tablet") and pick its location.
4. **Every other tablet:** you'll see *Set up this tablet*. Name it, pick its location, choose what plain scans should do (the shop tablet: **OUT**), and enter the manager PIN.

Tablet tips:
- Turn on screen pinning (Android: Settings → Security → App pinning) so customers can't leave the app.
- Keep the screen on while it's charging (Developer options → Stay awake).

## 3. Add staff

Unlock with your manager PIN, then go to **⚙️ Manage → Staff → Add staff**. Give each barista their own 4–8 digit PIN. Two people can't share a PIN, because the PIN alone identifies who is scanning.

| | Barista | Manager |
|---|---|---|
| Scan in / out, Move, look up stock | ✅ | ✅ |
| Add a brand-new item when it's first scanned | ✅ | ✅ |
| Edit items, correct counts, delete | — | ✅ |
| History, Staff, Tablets, Import/Backup | — | ✅ |

## 4. Scanners

Any USB or Bluetooth scanner that works as a keyboard ("HID" or "keyboard wedge" mode) will work. The app recognizes scanner input from its speed, so scans work anywhere in the app, even on the lock screen or while a search box is selected.

### Telling the trash-can scanner from the handheld (shop tablet)
Both scanners type into the same tablet, so each one needs to mark its scans. Program each scanner to add a **prefix** in front of every barcode:

| Scanner | Prefix | Effect |
|---|---|---|
| Trash-can scanner | `O` | always scans **OUT** (−1 at Coffee Shop) |
| Handheld | `I` | always scans **IN** (+1 at Coffee Shop) |

1. Find **"Add prefix"** / **"Custom prefix"** in your scanner's manual. You program it by scanning setup barcodes printed in the manual, usually *Enter setup → Add prefix → the character's code from the ASCII table (`O` = 4F, `I` = 49) → Save/Exit*.
2. Make sure the scanner sends **Enter (CR)** after each barcode. Most do by default.
3. In the app, go to **⚙️ Manage → Tablets & scanners → Shop Tablet → Settings** and enter the same prefixes.
4. Use the **Scanner test** box on the Manage page. It shows exactly what each scanner sends and where that scan would go, without counting anything.

For the trash can, a **hands-free "presentation" scanner** (omnidirectional, auto-sense mode) works best. Mount it so staff wave each empty past it on the way into the bin.

If one scanner is plugged into a tablet, prefixes aren't needed. Plain scans follow the tablet's setting (IN or OUT) and the IN/OUT toggle on the Scan screen.

### What staff see
- **The lock screen** shows who's on shift, a PIN pad and the last few scans. Scanners keep working while it's locked; each scan is credited to the barista on shift (whoever unlocked that tablet last). Switching baristas is just the next person entering their PIN. **End shift** clears it.
- **Every scan** shows a big banner readable across the room:
  - green for IN, red for OUT
  - amber for problems, such as an unknown barcode or a count that was already 0
  - it also beeps
- **Undo** is available on recent scans for 15 minutes.
- **Unknown barcode:** when a tablet is unlocked and scanning IN, a short form opens to describe the item once; the product database fills in what it can. When locked, or scanning OUT, it's logged for the manager and not counted.
- **Auto-lock:** tablets lock after 2 idle minutes (adjustable per tablet).

## 5. Bringing over the old item list

The old phone app kept its items in the phone's browser. To copy the item names and UPCs over:
1. On the phone, open the old app (abstrusegoose.github.io/Brewtopia-Inventory) and tap **💾 Download HTML**.
2. Get the file to the office tablet (email, Drive or USB).
3. Go to **⚙️ Manage → Import items**, keep **"Start counts at 0"** checked, and choose the file.

Then **turn off GitHub Pages** (repo **Settings → Pages → Unpublish**) so nobody keeps using the old phone app.

## 6. Backups and history

- **Nightly:** the server copies the database to `/data/backups/inventory-YYYY-MM-DD.db` and keeps 30 days (`BACKUP_KEEP`). To copy them off the server:
  `docker cp brewtopia-inventory:/data/backups ./inventory-backups`
- **On demand:** **⚙️ Manage → Download backup** saves a `.json` file that the Import button can read back.
- **🕘 History** (manager only) lists every scan, move, count correction and unknown barcode, filterable by person.
- **📋 Inventory → Needs reorder** lists what's below par and how many to order. **🖨️ Print / PDF** makes a count sheet with the reorder list at the top.

## When the internet or server is down
- **Tablets keep scanning.** Changes queue on the tablet ("Offline • 3 waiting") and send automatically when the connection is back.
- **Unlocking needs the server.** Locked-screen scanning still works while it's down.
- **Two tablets changing the same item at once is fine.** Each change is applied individually, never as an overwrite.

## Configuration (`docker-compose.yml`)
| Variable | Default | |
|---|---|---|
| `LOCATIONS` | `Coffee Shop,Office Stock` | comma-separated list |
| `BACKUP_KEEP` | `30` | nightly copies to keep |
| `TZ` | `America/New_York` | for backup dates |
| `INVENTORY_PORT` | `8088` | local port (Tailscale Serve points here) |

**Forgot the manager PIN?** Another manager can set a new one under Manage → Staff. Or, on the server:
```bash
docker exec brewtopia-inventory python server/server.py reset-pin "Jim" 4321
```

## Development
- Server: `server/server.py` (Python standard library only, SQLite)
- App: `app/index.html` (one file, no build step)
- Run locally: `DATA_DIR=./data python3 server/server.py` → http://127.0.0.1:8080
- Tests (two tablets, scanners, offline, permissions): `pip install playwright && python -m playwright install chromium && python3 tests/run_tests.py`
