/* CSV writer shared by every export (points table, device inventory).
 *
 * Excel is what technicians open these in, so the text is written for it:
 *
 * - every cell quoted, quotes doubled, rows ended with CRLF (RFC 4180);
 * - a UTF-8 byte-order mark first, or Excel reads the file in the local
 *   code page and a degree sign comes out as "Â°";
 * - a cell that starts with = + - @, a tab or a carriage return (or a
 *   full-width form of one) gets a leading apostrophe, so text that came
 *   from a device -- an object name, a description, a state text -- can
 *   never become a live formula in the technician's spreadsheet (OWASP
 *   "CSV injection").  Plain numbers, negative ones included, are left
 *   alone so they stay numbers.
 *
 * Plain script, no build step: loaded by index.html before app.js, and
 * require()-able under node for the tests.
 */
(function (root) {
  "use strict";
  const FORMULA = /^[=+\-@\t\r＝＋－＠]/;
  const NUMBER = /^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$/;

  function cell(value) {
    let text = value === null || value === undefined ? "" : String(value);
    if (FORMULA.test(text) && !NUMBER.test(text)) text = "'" + text;
    return '"' + text.replace(/"/g, '""') + '"';
  }

  function text(rows) {
    return "﻿" + rows.map((row) => row.map(cell).join(",") + "\r\n").join("");
  }

  const api = { cell, text };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.bacproCsv = api;
})(typeof window !== "undefined" ? window : this);
