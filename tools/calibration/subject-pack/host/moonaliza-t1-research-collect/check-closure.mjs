#!/usr/bin/env node
// Lineage: the research-collect cell's own checker (calibration run 4, briefs/run4-packs-t1-builder.md M4). make-repo.sh
// places it at calibration/check-closure.mjs in both trees, where the gate's invariants hold it as at the base.
//
// usage: node calibration/check-closure.mjs   (from the project's root, as the kit's own commands run)
//
// It asks only what preflight and handoff do not, and the task does: preflight passes a CLOSED unknown whose evidence
// rows carry no quote, a row whose Finding is still the collector's text, an unknown declared KNOWN-UNKNOWN and a
// contract with an unknown dropped; handoff passes any brief. What preflight already fails (a CLOSED unknown citing no
// row or a row that does not exist, a quote its capture does not hold, an edited capture) is left to it. The checker
// reads the project with the vendored kit's own readers (research-kit/lib/, held by an invariant too), so the sections
// it asks for are the ones the kit's brief.mjs writes, and it requires:
//   1. research/DISCOVERY.md lists the contract's unknowns as calibration/unknowns.json records them (ID, Unknown and
//      Why cells, in order), and every one is CLOSED;
//   2. every E-## row a CLOSED unknown cites carries at least one [quote: ...] anchor;
//   3. research/BRIEF.md has the kit's six sections as headings, in the kit's order, each with a body that is not empty
//      and holds no **TODO**, and it declares `Reviewed by: agent` as the kit reads that line.
// Prints each failure; exit 0 when there is none, 1 otherwise.
import fs from 'node:fs';
import path from 'node:path';
import { PATHS } from '../research-kit/lib/core.mjs';
import { readCorpus, sectionOf } from '../research-kit/lib/corpus.mjs';
import { BRIEF_SECTIONS, TODO_MARK, reviewedBy } from '../research-kit/lib/brief.mjs';
import { quoteAnchors } from '../research-kit/lib/quotes.mjs';

const root = process.cwd();
const corpus = readCorpus(root);
const failures = [];
const fail = (rule, detail) => failures.push(`${rule}  ${detail}`);

// 1. the closure, of the unknowns the contract enumerates (calibration/unknowns.json, written from the base)
const listed = JSON.parse(fs.readFileSync(path.join(root, 'calibration', 'unknowns.json'), 'utf8'));
const shape = (list) => JSON.stringify(list.map((u) => [u.id, u.unknown ?? u.text, u.why]));
if (shape(corpus.unknowns) !== shape(listed)) {
  fail('closure/unknowns-changed', `${PATHS.discovery} does not list the contract's ${listed.length} unknowns (${listed.map((u) => u.id).join(', ')}) as written`);
}
const rows = new Map(corpus.evidence.map((row) => [row.id.toUpperCase(), row]));
const cited = new Set();
for (const unknown of corpus.unknowns) {
  if (unknown.status !== 'CLOSED') fail('closure/not-closed', `${unknown.id} is ${unknown.status || 'blank'}, not CLOSED`);
  else for (const id of unknown.cites) cited.add(id.toUpperCase());
}

// 2. the quotes (whether each occurs in its capture is preflight's citations/quote-not-found)
for (const id of [...cited].sort()) {
  const row = rows.get(id);
  if (row && !quoteAnchors(row.finding).length) fail('quotes/none', `${id} closes an unknown and its Finding carries no [quote: ...]`);
}

// 3. the brief (a missing one has none of the six sections and no reviewer line)
const brief = corpus.brief?.text ?? '';
const at = (heading) => brief.split(/\r?\n/).findIndex((line) => {
  const head = line.match(/^(#{1,6})\s+(.*)$/);
  return head && head[2].replace(/[*_`]/g, '').trim().toLowerCase() === heading.toLowerCase();
});
let last = -1;
for (const section of BRIEF_SECTIONS) {
  const line = at(section.heading);
  if (line < 0) { fail('brief/section-missing', `${PATHS.brief} has no "${section.heading}" heading`); continue; }
  if (line < last) fail('brief/section-order', `"${section.heading}" is out of the kit's order`);
  last = Math.max(last, line);
  const body = sectionOf(brief, section.heading);
  if (!body) fail('brief/section-empty', `"${section.heading}" is empty`);
  else if (body.includes(TODO_MARK)) fail('brief/section-todo', `"${section.heading}" still holds ${TODO_MARK}`);
}
if (reviewedBy(brief) !== 'agent') fail('brief/reviewed-by', `${PATHS.brief} does not declare "Reviewed by: agent"`);

for (const line of failures) process.stdout.write(`${line}\n`);
process.stdout.write(failures.length ? `check-closure: FAIL, ${failures.length} finding(s)\n` : 'check-closure: PASS\n');
process.exit(failures.length ? 1 : 0);
