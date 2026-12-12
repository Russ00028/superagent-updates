/**
 * WD BOT -> GOOGLE SHEET writer  (Google Apps Script web app, free, no API key)
 * v3.1: - status is normalized (success / sukses / berhasil / ok ... all count as success)
 *       - amount cell number format is reset, so a leftover text format from a failed row
 *         can no longer turn a successful -50,000 into text
 *       - after a successful withdrawal it can also write a BIAYA (fee) row right below it.
 *     All settings (tab name, start row, staff, columns, fees) are set from the bot's
 *     web page (tab "Google Sheet"). The ONLY thing to edit here is TOKEN.
 */

// ===================== EDIT ONLY THIS =====================
var TOKEN = 'MPOSPORT789789';   // same text goes in the bot's web page
// ==========================================================

// Sheet layout (matches your sheet). Change only if you move columns.
var LAYOUT = {
  COL_DATE: 2,   // B
  COL_STAFF: 3,  // C
  COL_NAME: 4,   // D  NAMA REKENING (receiver name)
  COL_NOTE: 5,   // E  KETERANGAN
  COL_USER: 6,   // F  USER ID
  COL_TOTAL: 7,  // G  TOTAL
  FIRST_BANK_COL: 9,   // I  (first bank column)
  HEADER_BANK_ROW: 1, HEADER_NAME_ROW: 2, HEADER_ACCT_ROW: 3
};

var NUM_FORMAT = '#,##0';   // format applied to successful amounts and fee cells

function doPost(e) {
  var lock = LockService.getScriptLock();
  try {
    var p = JSON.parse(e.postData.contents);
    if (TOKEN === 'CHANGE-ME-TO-A-LONG-RANDOM-SECRET') return out_({ok: false, error: 'Set TOKEN in the script first, then save and redeploy (New version).'});
    if (p.token !== TOKEN) return out_({ok: false, error: 'bad token'});

    var S = p.settings || {};
    var C = {
      SHEET_NAME: String(S.sheet_name || 'WD'),
      START_ROW: Math.max(1, parseInt(S.start_row, 10) || 21),
      DEFAULT_STAFF: String(S.default_staff || 'BOT'),
      SUCCESS_NEGATIVE: S.success_negative !== false,                 // true: success is written as -50,000
      FAILED_TEXT: String(S.failed_note || '-{amount}-')               // failed is written as text, e.g. -50,000-
    };

    lock.waitLock(30000);                      // one write at a time
    var ss = SpreadsheetApp.getActiveSpreadsheet();
    var sh = ss.getSheetByName(C.SHEET_NAME);
    if (!sh) {
      var names = ss.getSheets().map(function (x) { return x.getName(); }).join(', ');
      return out_({ok: false, error: 'Tab "' + C.SHEET_NAME + '" not found. Tabs in this file: ' + names});
    }

    if (p.action === 'check') return out_(check_(sh, C));
    if (p.action === 'find_ticket') return out_(find_ticket_(ss, p.ticket));

    // ---- duplicate protection (same ticket never written twice, fee row included) ----
    var log = ss.getSheetByName('_BOTLOG') || ss.insertSheet('_BOTLOG');
    if (log.getLastRow() === 0) log.appendRow(['time', 'ticket', 'status', 'user', 'amount', 'column', 'row', 'device', 'message']);
    var ticket = String(p.ticket || '');
    var success = isSuccess_(p.status);
    var upgrade = null;   // set when this ticket was FAILED before and is now SUCCESS
    if (ticket && log.getLastRow() > 1) {
      var hit = log.getRange(2, 2, log.getLastRow() - 1, 1).createTextFinder(ticket).matchEntireCell(true).findNext();
      if (hit) {
        var hr = hit.getRow();
        var oldStatus = String(log.getRange(hr, 3).getValue());
        var oldCol = Number(log.getRange(hr, 6).getValue()) || 0;
        var oldRow = Number(log.getRange(hr, 7).getValue()) || 0;
        if (success && oldStatus === 'FAILED' && oldRow && oldCol) {
          upgrade = {logRow: hr, row: oldRow, col: oldCol};      // fix the same cell, no new row
        } else {
          return out_({ok: true, duplicate: true, row: oldRow});  // SUCCESS is never downgraded
        }
      }
    }
    var amount = Number(String(p.amount || '0').replace(/[^\d.]/g, '')) || 0;
    var col = (p.column && /^[A-Za-z]{1,3}$/.test(p.column)) ? letterToCol_(p.column) : 0;
    if (!col && upgrade) col = upgrade.col;
    if (!col) {
      logRow_(log, p, 'NO_COLUMN', '', '', 'no column set for ' + p.device_key);
      return out_({ok: false, error: 'no column set for ' + p.device_key});
    }

    var row;
    if (upgrade) {
      row = upgrade.row;                                           // same ticket was FAILED: correct that cell
    } else {
      row = nextFreeRow_(sh, C);
      // Only these cells are touched: B (date, only if empty), C (staff), F (user id) and the bank column.
      // D, E and G (formulas) are never written.
      fillRow_(sh, ss, C, row, p.user || '', col);
    }
    var amtCell = sh.getRange(row, col);
    if (success) {
      amtCell.setNumberFormat(NUM_FORMAT);                         // reset any leftover text ('@') format
      amtCell.setValue(C.SUCCESS_NEGATIVE ? -amount : amount);     // a real number, so your totals still add up
    } else {
      amtCell.setNumberFormat('@');                                // text, so "-50,000-" is never read as a number/formula
      amtCell.setValue(fmtText_(C.FAILED_TEXT, amount));           // text is ignored by SUM; reason is in the _BOTLOG tab
    }
    SpreadsheetApp.flush();
    if (upgrade) {
      log.getRange(upgrade.logRow, 3).setValue('SUCCESS');
      log.getRange(upgrade.logRow, 9).setValue('upgraded FAILED -> SUCCESS ' + Utilities.formatDate(new Date(), ss.getSpreadsheetTimeZone(), 'HH:mm:ss'));
    } else {
      logRow_(log, p, success ? 'SUCCESS' : 'FAILED', col || '', row, (p.message || '') + (success ? '' : ' [raw status: ' + String(p.status) + ']'));
    }

    // ---- BIAYA (fee) row: only after a successful withdrawal, in the same bank column ----
    var fee = Math.max(0, Math.round(Number(p.fee) || 0));
    var feeRow = null;
    if (success && fee > 0 && !ticketLogged_(log, ticket + '-FEE')) {
      try {
        var C2 = {START_ROW: row + 1};                              // always the row after the withdrawal
        feeRow = nextFreeRow_(sh, C2);
        fillRow_(sh, ss, C, feeRow, '-', col);
        var feeCell = sh.getRange(feeRow, col);
        feeCell.setNumberFormat(NUM_FORMAT);                        // reset any leftover text format
        feeCell.setValue(-fee);
        SpreadsheetApp.flush();
        logRow_(log, {ticket: ticket + '-FEE', user: '-', amount: String(fee), device_key: p.device_key}, 'FEE', col, feeRow, 'BIAYA');
      } catch (feeErr) {
        logRow_(log, {ticket: ticket + '-FEE', user: '-', amount: String(fee), device_key: p.device_key}, 'FEE_FAILED', col, '', String(feeErr));
      }
    }
    return out_({ok: true, row: row, column: col || null, fee_row: feeRow});
  } catch (err) {
    return out_({ok: false, error: String(err)});
  } finally {
    try { lock.releaseLock(); } catch (x) {}
  }
}

// Opening the URL in a browser just says it is alive.
function doGet() { return out_({ok: true, msg: 'WD bot sheet writer is alive'}); }

// Search _BOTLOG for a ticket (used by Python logger to avoid retrying duplicates)
function find_ticket_(ss, ticket) {
  if (!ticket) return {ok: true, found: false};
  try {
    var log = ss.getSheetByName('_BOTLOG');
    if (!log || log.getLastRow() < 2) return {ok: true, found: false};
    var hit = log.getRange(2, 2, log.getLastRow() - 1, 1).createTextFinder(ticket).matchEntireCell(true).findNext();
    return {ok: true, found: !!hit};
  } catch (e) {
    return {ok: true, found: false};  // If error, assume not found (safer to resend)
  }
}

function ticketLogged_(log, t) {
  if (!t || log.getLastRow() < 2) return false;
  return !!log.getRange(2, 2, log.getLastRow() - 1, 1).createTextFinder(t).matchEntireCell(true).findNext();
}

// Accepts: success, Success , sukses, berhasil, ok, done, completed, true, "success ✅" ...
function isSuccess_(status) {
  if (status === true) return true;
  var st = String(status === null || status === undefined ? '' : status).trim().toLowerCase();
  return /^(success|sukses|berhasil|ok|done|complete|true)/.test(st);
}

// Date (if empty), staff and user id for one row.
function fillRow_(sh, ss, C, row, user, col) {
  var dateCell = sh.getRange(row, LAYOUT.COL_DATE);
  if (dateCell.isBlank()) dateCell.setValue(Utilities.formatDate(new Date(), ss.getSpreadsheetTimeZone(), 'd-MMM-yy'));
  sh.getRange(row, LAYOUT.COL_STAFF).setValue(C.DEFAULT_STAFF);
  sh.getRange(row, LAYOUT.COL_USER).setValue(user);
}

// "Test connection": writes nothing. Returns next free row + the bank columns found in the header.
function check_(sh, C) {
  var headers = [];
  var lastCol = Math.min(sh.getLastColumn(), LAYOUT.FIRST_BANK_COL + 39);
  if (lastCol >= LAYOUT.FIRST_BANK_COL) {
    var w = lastCol - LAYOUT.FIRST_BANK_COL + 1;
    var r1 = sh.getRange(LAYOUT.HEADER_BANK_ROW, LAYOUT.FIRST_BANK_COL, 1, w).getDisplayValues()[0];
    var r2 = sh.getRange(LAYOUT.HEADER_NAME_ROW, LAYOUT.FIRST_BANK_COL, 1, w).getDisplayValues()[0];
    var r3 = sh.getRange(LAYOUT.HEADER_ACCT_ROW, LAYOUT.FIRST_BANK_COL, 1, w).getDisplayValues()[0];
    for (var i = 0; i < w; i++) {
      if (r1[i] || r2[i] || r3[i]) headers.push({col: colToLetter_(LAYOUT.FIRST_BANK_COL + i), bank: r1[i], name: r2[i], account: r3[i]});
    }
  }
  return {ok: true, sheet: C.SHEET_NAME, next_row: nextFreeRow_(sh, C, true), headers: headers};
}

// First row >= START_ROW that has the date pre-filled (col B) and NO typed input from col E onward.
// Cells that contain a formula are ignored, so formula columns (D, G ...) don't block a row.
function nextFreeRow_(sh, C, dryRun) {
  var start = C.START_ROW;
  var max = sh.getMaxRows();
  if (max < start) return dryRun ? start : (sh.appendRow(['']), sh.getLastRow());
  var n = max - start + 1;
  var lastCol = Math.max(LAYOUT.COL_TOTAL, Math.min(sh.getLastColumn(), LAYOUT.FIRST_BANK_COL + 39));
  var w = lastCol - LAYOUT.COL_DATE + 1;
  var rng = sh.getRange(start, LAYOUT.COL_DATE, n, w);
  var vals = rng.getValues();
  var forms = rng.getFormulas();
  var iNote = LAYOUT.COL_NOTE - LAYOUT.COL_DATE;   // column E
  for (var i = 0; i < n; i++) {
    var hasDate = vals[i][0] !== '' && vals[i][0] !== null;
    if (!hasDate) continue;
    var used = false;
    for (var j = iNote; j < w; j++) {
      if (vals[i][j] !== '' && !forms[i][j]) { used = true; break; }   // typed value, not a formula
    }
    if (!used) return start + i;
  }
  if (dryRun) return max + 1;
  sh.appendRow(['']);                     // sheet full: add one row at the bottom
  return sh.getLastRow();
}

// {amount} = 50,000   {k} = 50 (thousands)
function fmtText_(tpl, amount) {
  var k = amount ? Math.round(amount / 1000) : 0;
  if (!k && amount) k = amount;
  var withCommas = String(Math.round(amount)).replace(/\B(?=(\d{3})+(?!\d))/g, ',');
  return String(tpl).replace(/\{amount\}/g, withCommas).replace(/\{k\}/g, k);
}
function letterToCol_(L) { L = L.toUpperCase(); var n = 0; for (var i = 0; i < L.length; i++) n = n * 26 + (L.charCodeAt(i) - 64); return n; }
function colToLetter_(n) { var s = ''; while (n > 0) { var m = (n - 1) % 26; s = String.fromCharCode(65 + m) + s; n = Math.floor((n - 1) / 26); } return s; }
function logRow_(log, p, status, col, row, msg) {
  log.appendRow([new Date(), p.ticket || '', status, p.user || '', p.amount || '', col, row, p.device_key || '', msg]);
}
function out_(o) { return ContentService.createTextOutput(JSON.stringify(o)).setMimeType(ContentService.MimeType.JSON); }

// Run this once from the editor if Google asks for permission.
function authorize() {
  SpreadsheetApp.getActiveSpreadsheet().getName();
}