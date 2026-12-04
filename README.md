# Brewtopia Inventory

Barcode-driven inventory for Brewtopia Craft Coffee. It tracks syrups, milks, toppings, cups and supplies across two locations: **Coffee Shop** and **Office Stock**.

The whole app is a single static page (`index.html`). It works with a phone camera, a handheld USB/Bluetooth barcode scanner, or typed UPCs. It can also sync between devices through a Google Sheet.

## What's in the repo

| Path | What it is |
|---|---|
| `index.html` | The app |
| `apps-script/Code.gs` | Google Sheets sync backend (paste into Apps Script) |
| `manifest.webmanifest`, `icon*` | Lets staff add the app to their phone's home screen |
| `tests/` | End-to-end tests (browser plus a simulated Google Sheet) |

Older versions of the app (index_v1.1, indexold1223, etc.) were removed from the folder; they are still in git history at commit `40e0417`.

## Deploy (GitHub Pages)

The site is served from `main` at **https://abstrusegoose.github.io/Brewtopia-Inventory/**. Merging to `main` deploys it within a minute or two.

HTTPS is required for the camera. GitHub Pages provides it, and opening the file from disk or over plain `http://` will not work for scanning.

### On each device
1. Open the URL and choose a PIN for that device (4–8 digits). The PIN is set per device and stored hashed. It is a speed bump to keep customers out, not strong security.
2. **Add it to the home screen.** On iPhone use Share → Add to Home Screen; on Android use ⋮ → Add to Home screen. On iPhone this matters: Safari can delete a website's saved data after 7 days without a visit, and a home-screen app is exempt.
3. Connect Google Sheets (below) so every device shares the same counts.

## Google Sheets sync (multi-device)

1. Create a Google Sheet (for example "Brewtopia Inventory") in the Brewtopia Google account.
2. **Extensions → Apps Script**. Delete the starter code, then paste in the contents of `apps-script/Code.gs`. Save.
3. **Project Settings (gear) → Script Properties → Add property**: name `SYNC_KEY`, value a long random string. Keep it private; it is the password for the sync endpoint.
4. **Deploy → New deployment → type: Web app**.
   - Execute as: **Me**
   - Who has access: **Anyone** (required so phones can reach it without signing in; the SYNC_KEY is what protects it)
   - Authorize when prompted.
5. Copy the web app URL that ends in `/exec`.
6. In the app, open ⚙️ **Google Sheets**, paste the URL and the sync key, then tap **Save & Sync**.
   - **First device:** answer **OK** to upload its items and counts.
   - **Every other device:** answer **Cancel** to download the Sheet.

### How sync works
- Each change is sent as an operation, such as "+2 Office Stock" or "set Coffee Shop to 5". Two devices changing stock at the same time therefore both count, and neither overwrites the other.
- A device syncs automatically a few seconds after each change, when the app is reopened, and every 2 minutes while it is open. **Sync Now** forces it.
- Offline changes stay on the device. The badge shows "N changes not synced" until they go through.
- The Sheet has three tabs:
  - **Items**: item details.
  - **Ledger**: every change, with time and device. This is the audit trail.
  - **Stock**: current counts per location with OK/LOW/OUT. It is rebuilt on every sync, so don't edit it by hand. To fix a count, use **Edit** in the app.
- If you edit `Code.gs` later, use **Deploy → Manage deployments → Edit → Version: New version**. That keeps the same URL.

## Daily use

- **Receive Stock**: pick the location, then scan each bottle once (or scan a case barcode). Review the list (−1 or ✕ fixes mis-scans), then tap **Apply to Inventory**. An unknown barcode opens a form; the product database fills in what it can.
- **Use Item**: scan an empty before tossing it, and 1 is subtracted from the chosen location. "Any location" takes from Coffee Shop first, then Office Stock.
- **Move Item**: scan, then pick From, To and how many.
- **Inventory**: search, filter by location, and **Edit** to fix details or correct the count at each location.
- **Cases**: give the case barcode its own item of type *Case*, pointing at the single-unit UPC and the number of units per case. Scanning the case adds (or uses) that many units.
- **Camera tip**: one scan counts once. To count a second bottle with the same barcode, take the first out of view for about 2–3 seconds. For big deliveries, a handheld scanner, or typing the UPC and editing the quantity on the list, is faster.

## Backups

- **Download Backup** saves an HTML file. It opens as a readable table and also restores everything exactly, including per-location counts, sugar-free flags and cases.
- **Restore Backup** asks before replacing anything. Backups from the old version of the app (Dec 2025 exports) still restore.
- **Export / Print** gives a printable count sheet with low and out-of-stock rows highlighted.

## Upgrading from the Dec 2025 version
The first time the new version opens on a device, **all counts reset to 0**. This is a one-time fresh start. Item details (names, UPCs, brands, par levels and case setups) are kept, so scanning picks up where you left off; only the counts are cleared. Camper Caboose was removed as a location. Each device asks for a new PIN once (the old PIN, 6251, is gone).

## Running the tests
```bash
pip install playwright && python -m playwright install chromium
python3 tests/run_tests.py
```
The tests run the real `Code.gs` against a fake spreadsheet. Two simulated devices exercise receiving, using, moving, cases, scanner input, backups, migration and sync conflicts.
