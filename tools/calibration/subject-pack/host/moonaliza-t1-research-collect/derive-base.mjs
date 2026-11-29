#!/usr/bin/env node
// Lineage: the base-from-accepted step of calibration run 4's research-collect cell (briefs/run4-packs-t1-builder.md,
// M4). make-repo.sh runs it on a copy of the accepted project tree, so the lead can check how the base was made.
//
// usage: node derive-base.mjs PROJECT KIT
//
//   PROJECT  a directory holding the accepted research project (the pack's accepted tree), rewritten in place
//   KIT      the Research Kit's research-kit/ directory at the pinned revision (its lib/ is read, never written)
//
// It undoes the review and nothing else (AGENTS.md of the project, Rule 1, steps 3-5):
//   - research/BRIEF.md is removed (step 5, the handoff);
//   - every row of the unknowns table in research/DISCOVERY.md gets Status OPEN and an empty Evidence cell (the
//     closure: the enumerated unknowns stay as written);
//   - every row of research/EVIDENCE.md gets back the Finding cell the collector wrote (step 3 rewrites it): the kit's
//     own extractor, firstFinding(body, title || url), over the row's capture, written as the collector writes a cell;
//   - first, calibration/unknowns.json records each unknown's ID, Unknown and Why cells as the contract has them (the
//     checker's list; make-repo.sh puts it in both trees).
// Every other byte stays: the map, the sources, the plan, the ledger and every capture. Each row it rewrites must parse
// back to its cells exactly, so no other cell of the row can change. Exit 0 on success, 1 on anything unexpected.
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

const [project, kit] = process.argv.slice(2);
if (!project || !kit) {
  process.stderr.write('usage: node derive-base.mjs PROJECT KIT\n');
  process.exit(1);
}
const lib = (name) => import(pathToFileURL(path.join(kit, 'lib', name)).href);
const { HEADERS, PATHS } = await lib('core.mjs');
const { parseTable, splitRow, tableRow, escapeCell, parseCapture } = await lib('corpus.mjs');
const { firstFinding } = await lib('finding.mjs');

function fail(message) {
  process.stderr.write(`derive-base: ${message}\n`);
  process.exit(1);
}
const file = (rel) => path.join(project, ...rel.split('/'));
const read = (rel) => fs.readFileSync(file(rel), 'utf8');

// rewrite(rel, header, change): each row of the table under header goes through change(cells), in place
function rewrite(rel, header, change) {
  const text = read(rel);
  if (text.includes('\r')) fail(`${rel} has CR line ends; the accepted tree is LF`);
  const lines = text.split('\n');
  const table = parseTable(text, header);
  if (!table.found || !table.rows.length) fail(`${rel} has no ${header[0]} table`);
  if (table.problems.length) fail(`${rel}: ${table.problems.map((p) => p.detail).join('; ')}`);
  if (table.header.join('|') !== header.join('|')) fail(`${rel}: the table's columns are ${table.header.join(', ')}`);
  for (const row of table.rows) {
    const at = row.line - 1;
    if (tableRow(splitRow(lines[at])) !== lines[at]) fail(`${rel}:${row.line} does not render back to itself`);
    const cells = change([...row.cells], row);
    const line = tableRow(cells);
    if (JSON.stringify(splitRow(line)) !== JSON.stringify(cells)) {
      fail(`${rel}:${row.line}: the rewritten row does not parse back to its cells`);
    }
    lines[at] = line;
  }
  fs.writeFileSync(file(rel), lines.join('\n'));
  return table.rows.length;
}

// the unknowns as the contract enumerates them, before the closure: the checker holds a candidate's table to them, so
// an unknown cannot be closed by dropping or rewording it
const { readCorpus } = await lib('corpus.mjs');
const listed = readCorpus(project).unknowns.map(({ id, text, why }) => ({ id, unknown: text, why }));
if (!listed.length) fail(`${PATHS.discovery} lists no unknown`);
fs.mkdirSync(file('calibration'), { recursive: true });
fs.writeFileSync(file('calibration/unknowns.json'), `${JSON.stringify(listed, null, 1)}\n`);

const status = HEADERS.unknowns.indexOf('Status');
const evidence = HEADERS.unknowns.indexOf('Evidence');
const unknowns = rewrite(PATHS.discovery, HEADERS.unknowns, (cells) => {
  cells[status] = 'OPEN';
  cells[evidence] = '';
  return cells;
});

const finding = HEADERS.evidence.indexOf('Finding');
const raw = HEADERS.evidence.indexOf('Raw');
const url = HEADERS.evidence.indexOf('URL');
const rows = rewrite(PATHS.evidence, HEADERS.evidence, (cells) => {
  const capture = cells[raw];
  if (!capture.startsWith(`${PATHS.raw}/`) || !fs.existsSync(file(capture))) fail(`an evidence row names no capture: ${capture}`);
  const { front, body } = parseCapture(read(capture));
  // the collector wrote the capture as front matter, the page's markdown and one newline (collect.mjs writeRaw), and the
  // cell from that markdown: firstFinding(result.markdown, result.title || url), then escapeCell (appendRow)
  if (!body.endsWith('\n')) fail(`${capture} does not end with the newline the collector writes`);
  cells[finding] = escapeCell(firstFinding(body.slice(0, -1), front.title || cells[url]));
  if (!cells[finding]) fail(`the extractor found nothing in ${capture}`);
  return cells;
});

fs.rmSync(file(PATHS.brief));
process.stderr.write(`derive-base: ${unknowns} unknowns reset to OPEN, ${rows} findings reset to the extractor's text, ${PATHS.brief} removed\n`);
