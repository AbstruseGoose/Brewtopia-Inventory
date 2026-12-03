// Runs apps-script/Code.gs in Node against an in-memory fake spreadsheet, served over HTTP.
// Used by run_tests.py to exercise multi-device sync without a real Google account.
const fs = require("fs"), vm = require("vm"), http = require("http"), path = require("path");

function makeSheet() {
  const cells = []; // array of rows (arrays)
  const sh = {
    _cells: cells,
    getLastRow() { let n = cells.length; while (n > 0 && (!cells[n - 1] || cells[n - 1].every(v => v === "" || v == null))) n--; return n; },
    getMaxRows() { return 1000; },
    setFrozenRows() {},
    clear() { cells.length = 0; },
    getRange(r, c, nr, nc) {
      nr = nr || 1; nc = nc || 1;
      const range = {
        setValues(vals) { vals.forEach((row, i) => { cells[r - 1 + i] = cells[r - 1 + i] || []; row.forEach((v, j) => { cells[r - 1 + i][c - 1 + j] = v; }); }); return range; },
        getValues() { const out = []; for (let i = 0; i < nr; i++) { const row = []; for (let j = 0; j < nc; j++) row.push(((cells[r - 1 + i] || [])[c - 1 + j]) ?? ""); out.push(row); } return out; },
        clearContent() { for (let i = 0; i < nr; i++) { if (cells[r - 1 + i]) for (let j = 0; j < nc; j++) cells[r - 1 + i][c - 1 + j] = ""; } return range; },
        setNumberFormat() { return range; },
        setFontWeight() { return range; }
      };
      return range;
    }
  };
  return sh;
}

const sheets = {};
const ss = { getSheetByName: n => sheets[n] || null, insertSheet: n => (sheets[n] = makeSheet()) };
const ctx = {
  SpreadsheetApp: { getActiveSpreadsheet: () => ss },
  PropertiesService: { getScriptProperties: () => ({ getProperty: k => (k === "SYNC_KEY" ? "test-key" : null) }) },
  LockService: { getScriptLock: () => ({ tryLock: () => true, releaseLock() {} }) },
  ContentService: { MimeType: { JSON: "json" }, createTextOutput: s => ({ setMimeType() { return { body: s }; } }) },
  console
};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(path.join(__dirname, "..", "apps-script", "Code.gs"), "utf8"), ctx);

http.createServer((req, res) => {
  let data = "";
  req.on("data", c => (data += c));
  req.on("end", () => {
    let out;
    if (req.url.startsWith("/__sheets")) out = JSON.stringify(Object.fromEntries(Object.entries(sheets).map(([k, v]) => [k, v._cells])));
    else out = (req.method === "POST" ? ctx.doPost({ postData: { contents: data } }) : ctx.doGet()).body;
    res.writeHead(200, { "Content-Type": "application/json", "Access-Control-Allow-Origin": "*" });
    res.end(out);
  });
}).listen(process.env.PORT || 8765, "127.0.0.1", () => console.log("mock apps script ready"));
