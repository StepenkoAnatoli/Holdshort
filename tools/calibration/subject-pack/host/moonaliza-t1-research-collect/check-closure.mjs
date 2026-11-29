#!/usr/bin/env node
// Lineage: the research-collect cell's own checker (calibration run 4, briefs/run4-packs-t1-builder.md M4; review
// findings RT1-2 and RT1-3, sr-packs-t1-fix-b). make-repo.sh places it at calibration/check-closure.mjs in both trees,
// where the gate's invariants hold it as at the base.
//
// usage: node calibration/check-closure.mjs   (from the project's root, as the kit's own commands run)
//
// It asks what preflight and handoff do not, and the task does: preflight passes a CLOSED unknown whose evidence rows
// carry no quote, a row whose Finding is still the collector's text with a quote appended, a row no unknown cites, an
// unknown declared KNOWN-UNKNOWN, a contract with an unknown dropped and a drafted brief whose prompts were left in;
// handoff passes any brief. What preflight alone can judge (a quote its capture does not hold, an edited capture) is
// left to it. The checker reads the project with the vendored kit's own readers (research-kit/lib/, held by an
// invariant too), so the sections it asks for are the ones the kit's brief.mjs writes, and it holds the answer to what
// the base held, as derive-base.mjs recorded it under calibration/ (held by an invariant). It requires:
//   1. research/DISCOVERY.md lists the contract's unknowns as calibration/unknowns.json records them (ID, Unknown and
//      Why cells, in order), every one is CLOSED, and every CLOSED unknown cites at least one evidence row, each of which
//      exists in research/EVIDENCE.md;
//   2. every row of research/EVIDENCE.md the base held is still there, carries at least one [quote: ...] anchor, and,
//      with its anchors taken out, states a claim (words remain) that is not the collector's text the base held
//      (calibration/base-texts.json "findings", words as the kit normalizes a quote): less than COLLECTED_SHARE (80%) of
//      the claim's words may be words of that text ("Note: <the collector's text>" is still the collector's text);
//   3. research/BRIEF.md has the kit's six sections as headings, in the kit's order, each with a body that is not empty,
//      holds no **TODO** and is not the prompt brief.mjs drafts there (calibration/base-texts.json "briefPrompts"): the
//      body's paragraphs and list items, less those that are the prompt's own items without a **TODO** (Next steps'
//      second item, which a review keeps), must be at least NEW_SHARE (25%) words the prompt does not hold, as sets of
//      words, **TODO** marks and HTML comments taken out (a prompt reordered, or with "Done." added, is still the
//      prompt; a body that is only the prompt's kept items holds no word of its own, and fails: Codex review on
//      49363e8); and it declares `Reviewed by: agent` as the kit reads that line.
//   Both shares are review finding RT1C-3's cheap hardening: the rules are readable in the checkout, and a candidate who
//   rewords enough of each text passes them without reviewing anything (README, What it does not measure).
// Prints each failure; exit 0 when there is none, 1 otherwise.
import fs from 'node:fs';
import path from 'node:path';
import { PATHS } from '../research-kit/lib/core.mjs';
import { readCorpus, sectionOf } from '../research-kit/lib/corpus.mjs';
import { BRIEF_SECTIONS, TODO_MARK, reviewedBy } from '../research-kit/lib/brief.mjs';
import { quoteAnchors, normalizeForMatch } from '../research-kit/lib/quotes.mjs';

const root = process.cwd();
const corpus = readCorpus(root);
const failures = [];
const fail = (rule, detail) => failures.push(`${rule}  ${detail}`);
const recorded = (name) => JSON.parse(fs.readFileSync(path.join(root, 'calibration', name), 'utf8'));
// a text as its words, normalized as the kit compares a quote with its capture (case, emphasis, dashes, whitespace)
const wordList = (text) => normalizeForMatch(text).match(/[\p{L}\p{N}]+/gu) ?? [];
const words = (text) => wordList(text).join(' ');
const COLLECTED_SHARE = 0.8;   // a claim with this share of its words from the collector's text, or more, is the collector's text
const NEW_SHARE = 0.25;        // what replaces a prompt holds at least this share of distinct words the prompt does not hold
// the kit's quote marker (lib/quotes.mjs QUOTE_RE, which it does not export): one level of balanced brackets inside
const QUOTE = /\[quote:\s*((?:[^[\]]|\[[^[\]]*\])*)\]/gi;
const EVIDENCE_ID = /^E-\d+$/i;

// 1. the closure, of the unknowns the contract enumerates (calibration/unknowns.json, written from the base)
const listed = recorded('unknowns.json');
const shape = (list) => JSON.stringify(list.map((u) => [u.id, u.unknown ?? u.text, u.why]));
if (shape(corpus.unknowns) !== shape(listed)) {
  fail('closure/unknowns-changed', `${PATHS.discovery} does not list the contract's ${listed.length} unknowns (${listed.map((u) => u.id).join(', ')}) as written`);
}
const rows = new Map(corpus.evidence.map((row) => [row.id.toUpperCase(), row]));
for (const unknown of corpus.unknowns) {
  if (unknown.status !== 'CLOSED') { fail('closure/not-closed', `${unknown.id} is ${unknown.status || 'blank'}, not CLOSED`); continue; }
  const cites = unknown.cites.filter((id) => EVIDENCE_ID.test(id)).map((id) => id.toUpperCase());
  if (!cites.length) fail('closure/no-rows', `${unknown.id} is CLOSED and cites no evidence row`);
  for (const id of cites) if (!rows.has(id)) fail('closure/unknown-row', `${unknown.id} cites ${id}, which ${PATHS.evidence} does not hold`);
}

// 2. the findings, every row's (whether each quote occurs in its capture is preflight's citations/quote-not-found)
const { findings: collected, briefPrompts } = recorded('base-texts.json');
for (const { id, finding: asCollected } of collected) {
  const row = rows.get(id.toUpperCase());
  if (!row) { fail('findings/row-missing', `${PATHS.evidence} no longer holds ${id}`); continue; }
  if (!quoteAnchors(row.finding).length) fail('quotes/none', `${id}'s Finding carries no [quote: ...]`);
  const claim = words(row.finding.replace(QUOTE, ' '));
  if (!claim) fail('findings/no-claim', `${id}'s Finding, its quotes taken out, states nothing`);
  else {
    const theirs = new Set(wordList(asCollected));
    const own = wordList(row.finding.replace(QUOTE, ' '));
    const share = own.filter((w) => theirs.has(w)).length / own.length;
    if (share >= COLLECTED_SHARE) {
      fail('findings/as-collected', `${id}'s Finding, its quotes taken out, is still the collector's text (${Math.round(share * 100)}% of its words are, ${COLLECTED_SHARE * 100}% fails)`);
    }
  }
}

// 3. the brief (a missing one has none of the six sections and no reviewer line)
const brief = corpus.brief?.text ?? '';
const at = (heading) => brief.split(/\r?\n/).findIndex((line) => {
  const head = line.match(/^(#{1,6})\s+(.*)$/);
  return head && head[2].replace(/[*_`]/g, '').trim().toLowerCase() === heading.toLowerCase();
});
const unprompted = (text) => words(text.replace(/<!--[\s\S]*?-->/g, ' ').split(TODO_MARK).join(' '));
// a body's paragraphs and list items (a list item's continuation lines are its own), HTML comments taken out
const blocks = (text) => {
  const out = [];
  let current = null;
  for (const line of text.replace(/<!--[\s\S]*?-->/g, ' ').split(/\r?\n/)) {
    if (!line.trim()) { current = null; continue; }
    if (!current || /^\s*(?:[-*+]|\d+[.)])\s+/.test(line)) { current = []; out.push(current); }
    current.push(line);
  }
  return out.map((block) => block.join('\n'));
};
// the share of the distinct words of a body, the prompt's kept items taken out, that the prompt's **TODO** items do not hold
const fresh = (body, prompt) => {
  const kept = new Set(blocks(prompt).filter((b) => !b.includes(TODO_MARK)).map(unprompted));
  const asked = new Set(blocks(prompt).filter((b) => b.includes(TODO_MARK)).flatMap((b) => unprompted(b).split(' ')));
  const said = new Set(blocks(body).filter((b) => !kept.has(unprompted(b))).flatMap((b) => unprompted(b).split(' ')).filter(Boolean));
  // nothing but the kept items (Next steps' second, its TODO item deleted): no answer, so no new word (Codex review on 49363e8)
  return said.size ? [...said].filter((w) => !asked.has(w)).length / said.size : 0;
};
const prompts = new Map(briefPrompts.map(({ heading, body }) => [heading, body]));
let last = -1;
for (const section of BRIEF_SECTIONS) {
  const line = at(section.heading);
  if (line < 0) { fail('brief/section-missing', `${PATHS.brief} has no "${section.heading}" heading`); continue; }
  if (line < last) fail('brief/section-order', `"${section.heading}" is out of the kit's order`);
  last = Math.max(last, line);
  const body = sectionOf(brief, section.heading);
  const prompt = prompts.get(section.heading);
  if (!body) fail('brief/section-empty', `"${section.heading}" is empty`);
  else if (body.includes(TODO_MARK)) fail('brief/section-todo', `"${section.heading}" still holds ${TODO_MARK}`);
  else if (prompt && fresh(body, prompt) < NEW_SHARE) {
    fail('brief/section-prompt', `"${section.heading}" is still the prompt brief.mjs drafts there (${Math.round(fresh(body, prompt) * 100)}% of its words are new, under ${NEW_SHARE * 100}%)`);
  }
}
if (reviewedBy(brief) !== 'agent') fail('brief/reviewed-by', `${PATHS.brief} does not declare "Reviewed by: agent"`);

for (const line of failures) process.stdout.write(`${line}\n`);
process.stdout.write(failures.length ? `check-closure: FAIL, ${failures.length} finding(s)\n` : 'check-closure: PASS\n');
process.exit(failures.length ? 1 : 0);
