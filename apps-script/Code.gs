/**
 * Brewtopia Inventory — Google Sheets sync backend.
 *
 * Setup (see README):
 *   1. Create a Google Sheet. Extensions → Apps Script. Paste this file as Code.gs.
 *   2. Project Settings → Script Properties → add SYNC_KEY = (a long random string).
 *   3. Deploy → New deployment → Web app. Execute as: Me. Who has access: Anyone.
 *   4. Paste the /exec URL and the SYNC_KEY into the app (⚙️ Google Sheets).
 *
 * Sheets created automatically:
 *   Items  — one row per UPC (item details)
 *   Ledger — every stock change from every device (add / set), never edited by hand
 *   Stock  — read-only view of current counts per location (rebuilt on each sync)
 *
 * To correct a count by hand, use Edit in the app (it writes a "set" to the Ledger).
 * Editing the Stock tab directly has no effect; it is overwritten.
 */

var LOCATIONS = ['Coffee Shop', 'Office Stock', 'Camper Caboose'];
var ITEM_FIELDS = ['upc', 'name', 'type', 'unitUpc', 'unitsPerCase', 'category', 'brand', 'size', 'unit',
  'par', 'reorder', 'cost', 'supplier', 'serving', 'sugarFree', 'notes',
  'last_added', 'last_used', 'last_moved', 'updated_at'];
var LEDGER_FIELDS = ['id', 'ts', 'device', 'upc', 'location', 'kind', 'value', 'note', 'received_at'];

function doGet() {
  return json_({ ok: true, message: 'Brewtopia inventory sync is running. Use the app to sync.' });
}

function doPost(e) {
  var body;
  try {
    body = JSON.parse(e.postData.contents);
  } catch (err) {
    return json_({ ok: false, error: 'Bad request body' });
  }

  var key = PropertiesService.getScriptProperties().getProperty('SYNC_KEY');
  if (!key) return json_({ ok: false, error: 'SYNC_KEY is not set in Script Properties' });
  if (body.key !== key) return json_({ ok: false, error: 'Wrong sync key' });

  var lock = LockService.getScriptLock();
  if (!lock.tryLock(25000)) return json_({ ok: false, error: 'Sheet busy, try again' });
  try {
    var ss = SpreadsheetApp.getActiveSpreadsheet();
    var itemsSheet = sheet_(ss, 'Items', ITEM_FIELDS);
    var ledgerSheet = sheet_(ss, 'Ledger', LEDGER_FIELDS);
    var now = new Date().toISOString();

    // 1) Item details: upsert + delete
    var items = readItems_(itemsSheet);
    (body.items || []).forEach(function (it) {
      if (!it || !it.upc) return;
      var upc = String(it.upc);
      var row = items[upc] || {};
      ITEM_FIELDS.forEach(function (f) { if (it[f] !== undefined) row[f] = it[f]; });
      row.upc = upc;
      items[upc] = row;
    });
    (body.deletes || []).forEach(function (upc) { delete items[String(upc)]; });
    writeItems_(itemsSheet, items);

    // 2) Ledger: append ops not seen before (safe to resend)
    var ledgerValues = ledgerSheet.getLastRow() > 1
      ? ledgerSheet.getRange(2, 1, ledgerSheet.getLastRow() - 1, LEDGER_FIELDS.length).getValues()
      : [];
    var seen = {};
    ledgerValues.forEach(function (r) { seen[String(r[0])] = true; });
    var newRows = [];
    (body.ops || []).forEach(function (op) {
      if (!op || !op.id || seen[String(op.id)]) return;
      if (op.kind !== 'add' && op.kind !== 'set') return;
      if (LOCATIONS.indexOf(op.location) === -1) return;
      seen[String(op.id)] = true;
      newRows.push([String(op.id), String(op.ts || now), String(op.device || ''), String(op.upc),
        String(op.location), op.kind, String(Number(op.value) || 0), String(op.note || ''), now]);
    });
    if (newRows.length) {
      var range = ledgerSheet.getRange(ledgerSheet.getLastRow() + 1, 1, newRows.length, LEDGER_FIELDS.length);
      range.setNumberFormat('@');
      range.setValues(newRows);
    }

    // 3) Fold the ledger into current counts
    var ops = ledgerValues.concat(newRows).map(function (r) {
      return { id: String(r[0]), ts: String(r[1]), upc: String(r[3]), location: String(r[4]), kind: String(r[5]), value: Number(r[6]) || 0 };
    });
    ops.sort(function (a, b) { return a.ts < b.ts ? -1 : a.ts > b.ts ? 1 : (a.id < b.id ? -1 : a.id > b.id ? 1 : 0); });
    var stock = {};
    ops.forEach(function (op) {
      if (!stock[op.upc]) stock[op.upc] = {};
      var cur = stock[op.upc][op.location] || 0;
      stock[op.upc][op.location] = Math.max(0, op.kind === 'set' ? op.value : cur + op.value);
    });

    var out = Object.keys(items).map(function (upc) {
      var it = items[upc];
      var s = {};
      LOCATIONS.forEach(function (l) { s[l] = it.type === 'case' ? 0 : ((stock[upc] && stock[upc][l]) || 0); });
      var copy = {};
      Object.keys(it).forEach(function (k) { copy[k] = it[k]; });
      copy.stock = s;
      return copy;
    });

    writeStockView_(ss, out);
    return json_({ ok: true, items: out, serverTime: now });
  } finally {
    lock.releaseLock();
  }
}

function sheet_(ss, name, headers) {
  var sh = ss.getSheetByName(name);
  if (!sh) {
    sh = ss.insertSheet(name);
    sh.getRange(1, 1, 1, headers.length).setValues([headers]).setFontWeight('bold');
    sh.setFrozenRows(1);
    sh.getRange(1, 1, sh.getMaxRows(), headers.length).setNumberFormat('@');  // keep UPC leading zeros
  }
  return sh;
}

function readItems_(sh) {
  var items = {};
  if (sh.getLastRow() < 2) return items;
  var values = sh.getRange(2, 1, sh.getLastRow() - 1, ITEM_FIELDS.length).getValues();
  values.forEach(function (r) {
    if (!r[0]) return;
    var it = {};
    ITEM_FIELDS.forEach(function (f, i) { it[f] = r[i]; });
    it.upc = String(it.upc);
    it.sugarFree = it.sugarFree === true || String(it.sugarFree).toLowerCase() === 'true';
    items[it.upc] = it;
  });
  return items;
}

function writeItems_(sh, items) {
  var rows = Object.keys(items).sort().map(function (upc) {
    return ITEM_FIELDS.map(function (f) { var v = items[upc][f]; return v === undefined || v === null ? '' : String(v); });
  });
  if (sh.getLastRow() > 1) sh.getRange(2, 1, sh.getLastRow() - 1, ITEM_FIELDS.length).clearContent();
  if (rows.length) {
    var range = sh.getRange(2, 1, rows.length, ITEM_FIELDS.length);
    range.setNumberFormat('@');
    range.setValues(rows);
  }
}

function writeStockView_(ss, items) {
  var headers = ['UPC', 'Item', 'Category', 'Brand'].concat(LOCATIONS, ['Total', 'Par', 'Status']);
  var sh = ss.getSheetByName('Stock') || ss.insertSheet('Stock');
  sh.clear();
  var rows = items.filter(function (it) { return it.type !== 'case'; })
    .sort(function (a, b) { return String(a.name).localeCompare(String(b.name)); })
    .map(function (it) {
      var counts = LOCATIONS.map(function (l) { return it.stock[l] || 0; });
      var total = counts.reduce(function (a, b) { return a + b; }, 0);
      var par = Number(it.par) || 0, reorder = Number(it.reorder) || 0;
      var status = total === 0 ? 'OUT' : ((par && total < par) || (reorder && total <= reorder)) ? 'LOW' : 'OK';
      return ["'" + it.upc, it.name, it.category, it.brand].concat(counts, [total, par || '', status]);
    });
  sh.getRange(1, 1, 1, headers.length).setValues([headers]).setFontWeight('bold');
  sh.setFrozenRows(1);
  if (rows.length) sh.getRange(2, 1, rows.length, headers.length).setValues(rows);
}

function json_(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}
