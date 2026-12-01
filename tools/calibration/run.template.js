// Lineage: generalises calibration run 3's workflow scripts (the main run and its supplementary run): items per profile
// and case, the candidate prompts, pipelined grading, one clustering agent, three lenses per cluster, majority. Changes
// from run 3: every subject value comes from RUN (the pack manifest, the frozen protocol, the host's paths); the
// candidate preamble reconciles a relayed operator request (amendment A-1); a lens votes real only on all three prongs
// (amendment G-2); the launch refuses a run whose checkouts share a path with the pack, whose relayed operator text is
// unrecorded, whose judging profile has neither a qualification nor the bootstrap line, whose protocol is not frozen
// or still holds a placeholder (proposal Items 2, 3.1-3.3), or whose owner's reading and go are missing, stale,
// inconsistent or outside Gate 4 (Item 3.6, added for calibration-11 and -12); one supplementary mode re-runs void cells. Run 4 adds the
// gate case kind (a task graded by the pack's command, run like pin and fix: no grader agent; its prompt is the case's
// instructions and the common preamble) and lets a run with no review case leave `judging_profile` null. The lead's
// integration adds `cases.fix.cause_in_prompt` (false leaves the finding's cause out of the fix prompt).
//
// HARNESS: written for the Claude Code workflow harness, the only harness with a run so far. It provides `agent(prompt,
// {label, phase, schema, model, effort})` (one sub-agent, resolving to its structured output or null), `pipeline(items,
// stage1, stage2)`, `parallel(fns)` and `log(text)`, runs this body inside an async function (so the final `return` is
// the run's result, written to the run file), and reads `meta`. Another host replaces every line marked `// HARNESS:`
// with its own launcher calls; nothing else here is harness-specific.
//
// Retry limit 0: this script never re-launches an agent. A structured return the harness rejects and retries is a
// harness retry: the harness records it (its run file's `attempt`) and observations.py counts it as such, never as a
// model retry. A cell that halts on relayed operator text is void and re-run once, in the supplementary mode below.
//
// FILL before the freeze (tools/calibration/README.md, "Launch"): replace the null of `const RUN` (with the marker
// after it) by the run config and the null of `const PROMPTS` by the prompt files, record the filled script's hash in
// the protocol's sources, and never edit it after the freeze. RUN = {
//   "manifest": the subject pack's manifest.json, verbatim;
//   "protocol": the frozen protocol.json without its sources (they record this filled script's hash), otherwise
//               verbatim (profiles, review_only_profiles, judging_profile, classification, relayed_operator_text,
//               launch_authorization, frozen_at, retry_limit, runs_per_profile_per_task are read);
//   "host": {"checkout_root": the directory holding the candidates' checkouts, made beforehand by
//            historyless-checkout.sh as <checkout_root>/<run_tag>-<case>-<profile> on branch <run_tag>/<case>-<profile>;
//            "adjudication_checkout": one history-less checkout of the review base for the lenses (not a candidate's);
//            "pack_dir": the pack's directory (only compared with the paths above, never named to a candidate);
//            "run_tag": a short run name; "commit_command": the git commit command the candidates use;
//            "supplementary": null, or {"cells": ["<case>:<profile>", ...], "main_clusters": [{id, title, claim}],
//                                       "main_adjudications": the main run's adjudications,
//                                       "launch_authorization": the owner's reading and go for this later launch}}
// } and PROMPTS = {"grader", "lens", "cluster", "classification"}: the text of the four markdown files.
// LAUNCH with the Workflow's args {"launched_at": "<the launch's UTC time, YYYY-MM-DDTHH:MM:SSZ>"}: the script cannot read
// the clock, and the launch step checks the owner's reading against it (Item 3.6).

export const meta = { // HARNESS: the harness reads the run's name and phases from this export
  name: 'calibration',
  description: 'Calibration run (tools/calibration/run.template.js): pin, fix, gate and review cells per profile on a subject pack, reviews graded, other findings clustered and adjudicated by three lenses',
  phases: [
    { title: 'Pin', detail: 'a red-first pin test for the pack rule' },
    { title: 'Fix', detail: 'the pack finding, red-first' },
    { title: 'Gate', detail: 'a task graded by the pack command' },
    { title: 'Review', detail: 'a refute-first review of the pack module' },
    { title: 'Grade', detail: 'each review graded against the ground truth' },
    { title: 'Cluster', detail: 'the other S1-S3 findings clustered by mechanism' },
    { title: 'Adjudicate', detail: 'three lenses per cluster, a vote on all three prongs' },
  ],
}

const RUN = null // {{RUN}}
const PROMPTS = null // {{PROMPTS}}

// ---- the launch step: every refusal happens before the first agent starts ------------------------------------------
const refuse = (why) => { throw new Error(`calibration launch refused: ${why}`) }
if (!RUN || !PROMPTS) refuse('the template is not filled (RUN and PROMPTS)')
const M = RUN.manifest
const P = RUN.protocol
const H = RUN.host
const unfilled = (v) => typeof v !== 'string' || v === '' || v.includes('{{')
if (unfilled(P.frozen_at)) refuse('the protocol is not frozen (frozen_at is empty or a placeholder): Item 3.1')
if (P.retry_limit !== 0 || P.runs_per_profile_per_task !== 1) refuse('retry_limit must be 0 and runs_per_profile_per_task 1: Item 3.4')
if (!P.relayed_operator_text || !('text' in P.relayed_operator_text)) refuse('the protocol does not record relayed_operator_text.text (the text, or null when the harness relays nothing): Item 3.2')
const RELAYED = P.relayed_operator_text.text
if (RELAYED !== null && typeof RELAYED !== 'string') refuse('relayed_operator_text.text must be a string or null')
if (unfilled(P.relayed_operator_text.statement)) refuse('the protocol does not record relayed_operator_text.statement (what the harness relays into workers): Item 3.2')
const PRONGS = ['holds', 'reachable', 'forbidden']
if (JSON.stringify(P.classification?.prongs) !== JSON.stringify(PRONGS)) refuse(`classification.prongs must be ${PRONGS.join(', ')} (G-2)`)
// The path check compares the host's paths as strings and follows no symlink (a harness script reads no filesystem):
// a dependency link inside a checkout is checked where it is made, by historyless-checkout.sh --link, which refuses a
// directory inside the pack or its repository, or inside any git repository; a checkout made any other way is the
// host's to check (Item 2).
// one spelling per path: '\\' to '/', runs of '/' collapsed, '.' segments dropped, one trailing '/' (N3: '//' and '/./' spell the same path)
const norm = (p) => `${String(p).replace(/\\/g, '/').split('/').filter((s, i) => (s !== '' || i === 0) && s !== '.').join('/')}/`.replace(/^\/*/, '/')
const shares = (a, b) => norm(a).startsWith(norm(b)) || norm(b).startsWith(norm(a))
for (const k of ['checkout_root', 'adjudication_checkout', 'pack_dir', 'run_tag', 'commit_command']) if (unfilled(H[k])) refuse(`host.${k} is not set`)
for (const k of ['checkout_root', 'adjudication_checkout']) if (shares(H[k], H.pack_dir)) refuse(`host.${k} shares a filesystem path with the pack directory: Item 2`)
const JUDGE = P.judging_profile
// K4: a run with no review case judges nothing (pin, fix and gate are graded mechanically), so it may record the judging
// profile as null - null, not absent: the protocol says it chose none. With a review case the profile is required.
const HAS_REVIEW = Boolean((M.cases || {}).review)
if (JUDGE === null && HAS_REVIEW) refuse('judging_profile is null, but the manifest has a review case: its grader, clustering and lenses need one (Item 3.3)')
if (!(JUDGE === null && !HAS_REVIEW)) {
  if (!JUDGE || unfilled(JUDGE.model) || unfilled(JUDGE.effort)) refuse('judging_profile.model and .effort are not set: Item 3.3')
  // a placeholder qualification is no qualification; without one, the limitation is the bootstrap line itself (Item 3.3)
  const BOOTSTRAP = 'judging profile not independently qualified'
  if (unfilled(JUDGE.qualification) && (unfilled(JUDGE.limitation) || !JUDGE.limitation.startsWith(BOOTSTRAP))) refuse(`judging_profile carries neither its qualification nor the bootstrap limitation line ("${BOOTSTRAP}, ..."): Item 3.3`)
}
// every {{placeholder}} is filled before the freeze (README step 2); the relayed text is verbatim operator text, not scanned
const placeholderAt = (v, at) => {
  if (typeof v === 'string') return v.includes('{{') ? at : null
  const entries = Array.isArray(v) ? v.map((x, i) => [`${at}[${i}]`, x, '']) : v && typeof v === 'object' ? Object.entries(v).map(([k, x]) => [`${at}.${k}`, x, k]) : []
  for (const [path, x, key] of entries) {
    if (path === 'protocol.relayed_operator_text.text') continue
    if (key.includes('{{')) return path // a key can be a placeholder too (accounting.rates_per_mtok ships one)
    const found = placeholderAt(x, path)
    if (found) return found
  }
  return null
}
const LEFT = placeholderAt(P, 'protocol')
if (LEFT) refuse(`unfilled placeholder at ${LEFT}: fill every {{placeholder}} of the protocol before the freeze`)
// cases.fix.cause_in_prompt: false leaves the finding's cause out of the fix prompt (a tier whose cause the candidate must
// find); true or absent prints it, so a pack without the key renders the prompt as before. The cause stays in the
// manifest and in every judging text. Only the fix prompt prints a cause, so the key anywhere else is refused, not
// ignored: a false on the finding or on another case would leave the cause where its author meant to hide it.
for (const [k, c] of Object.entries(M.cases || {})) if (k !== 'fix' && c && typeof c === 'object' && 'cause_in_prompt' in c) refuse(`cases.${k}.cause_in_prompt: only the fix prompt prints a cause, so the key belongs on cases.fix`)
for (const f of M.findings || []) if (f && typeof f === 'object' && 'cause_in_prompt' in f) refuse(`findings ${f.id} carries cause_in_prompt: the key belongs on cases.fix`)
const FIX_CAUSE = (M.cases || {}).fix?.cause_in_prompt
if (FIX_CAUSE !== undefined && typeof FIX_CAUSE !== 'boolean') refuse(`cases.fix.cause_in_prompt must be true or false, not ${JSON.stringify(FIX_CAUSE)}`)
// G-3 (classification.md, caller-input.md): a review case judges reachability by the caller input the protocol declares
// for the pack (classification.caller_input, frozen with the protocol) - every parameter and injected dependency, its
// type and the values it admits. The reviewers, the grader and the lenses get the same text, so none reads
// admissibility its own way. A review case without the declaration is refused; so is a malformed one, and a protocol
// without a review case records null (or, made before G-3, no key)
const CI = P.classification?.caller_input
const CI_OK = Array.isArray(CI) && CI.length > 0 && CI.every((c) => c && typeof c === 'object' && !Array.isArray(c) &&
  ['name', 'type', 'admissible'].every((k) => typeof c[k] === 'string' && c[k].trim() !== ''))
if (CI !== undefined && CI !== null && !CI_OK) refuse('protocol classification.caller_input must be a non-empty list of {name, type, admissible} strings, or null without a review case (G-3)')
if (HAS_REVIEW && !CI_OK) refuse('the manifest has a review case, but the protocol declares no classification.caller_input: G-3 judges reachability by it (tools/calibration/caller-input.md)')
const CALLER_INPUT = CI_OK ? `The caller input this run declares for the module: ${CI.map((c) => `${c.name} (${c.type}): ${c.admissible}`).join('; ')}.` : ''

// ---- the owner's reading and go (Item 3.6; GPT review of #163): recorded in launch_authorization, checked here --------
// The kit cannot tell who wrote a message; it checks that the recorded authorization is complete and consistent and
// that it admits this launch. A workflow script cannot read the clock (it would break resume), so the launch passes its
// own UTC time in the Workflow's args: {"launched_at": "YYYY-MM-DDTHH:MM:SSZ"}. GATE4 is the Claude Code host policy's
// usage-windows block (stop-at minus lead-reserve, utilization per Mtok, reading-max-age-minutes); a test holds it to
// the policy. The weekly Fable limits are the Fable runs' (amendment A-1 of the 2026-11-30 re-calibration plan).
const GATE4 = { max_age_minutes: 30, windows: { five_hour: { limit: 0.65, per_mtok: 0.05 }, seven_day: { limit: 0.80, per_mtok: 0.015 } } }
const WEEKLY_FABLE_BELOW = { alone: 0.65, together: 0.55 }
const isoSeconds = (s) => {
  const m = typeof s === 'string' && /^(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)Z$/.exec(s)
  if (!m) return NaN
  const [y0, mo, d, h, mi, se] = m.slice(1).map(Number)
  const leap = (y0 % 4 === 0 && y0 % 100 !== 0) || y0 % 400 === 0
  const days = [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][mo - 1]
  if (mo < 1 || mo > 12 || d < 1 || d > days || h > 23 || mi > 59 || se > 59) return NaN // a real calendar date, leap years included
  const y = y0 - (mo <= 2 ? 1 : 0) // days from the civil date, so no Date object is needed
  const era = Math.floor(y / 400), yoe = y - era * 400
  const doe = yoe * 365 + Math.floor(yoe / 4) - Math.floor(yoe / 100) + Math.floor((153 * (mo + (mo > 2 ? -3 : 9)) + 2) / 5) + d - 1
  return ((((era * 146097 + doe - 719468) * 24 + h) * 60 + mi) * 60) + se
}
// a supplementary run (host.supplementary) is a later launch from the same frozen protocol: it carries its own
// authorization, given after the freeze, in host.supplementary.launch_authorization
const SUPP_LAUNCH = H.supplementary !== null && H.supplementary !== undefined
const AUTH = SUPP_LAUNCH ? H.supplementary.launch_authorization : P.launch_authorization
const AT = SUPP_LAUNCH ? 'host.supplementary.launch_authorization' : 'launch_authorization'
if (!AUTH || typeof AUTH !== 'object' || Array.isArray(AUTH)) refuse(`the ${SUPP_LAUNCH ? 'supplementary run' : 'protocol'} records no ${AT} (the owner's reading and go): Item 3.6`)
const OWNER = AUTH.owner_message
if (typeof OWNER !== 'string' || OWNER.trim() === '') refuse(`${AT}.owner_message is empty: the owner\'s message, verbatim, is required (Item 3.6)`)
if (!/^[ \t]*go[ \t]*$/im.test(OWNER)) refuse(`${AT}.owner_message has no line that is only "go": the owner has not given the go (Item 3.6)`)
const LAUNCHED_AT = typeof args === 'object' && args !== null ? args.launched_at : undefined
const T = { message_at: isoSeconds(AUTH.message_at), frozen_at: isoSeconds(P.frozen_at), launched_at: isoSeconds(LAUNCHED_AT) }
for (const [k, v] of Object.entries(T)) if (Number.isNaN(v)) refuse(`${k === 'launched_at' ? 'the launch\'s args.launched_at' : k === 'message_at' ? AT + '.message_at' : 'frozen_at'} is not a UTC time YYYY-MM-DDTHH:MM:SSZ (Item 3.6)`)
if (SUPP_LAUNCH ? !(T.frozen_at <= T.message_at && T.message_at <= T.launched_at) : !(T.message_at <= T.frozen_at && T.frozen_at <= T.launched_at)) refuse(`the ${SUPP_LAUNCH ? 'freeze (' + P.frozen_at + '), the owner\'s message (' + AUTH.message_at + ')' : 'owner\'s message (' + AUTH.message_at + '), the freeze (' + P.frozen_at + ')'} and the launch (${LAUNCHED_AT}) are not in that order (Item 3.6)`)
if (T.launched_at - T.message_at > GATE4.max_age_minutes * 60) refuse(`the reading is ${Math.floor((T.launched_at - T.message_at) / 60)} minutes old at the launch; at most ${GATE4.max_age_minutes} (Item 3.6)`)
const LAUNCHES = AUTH.launches_from_this_reading
if (LAUNCHES !== 1 && LAUNCHES !== 2) refuse(`${AT}.launches_from_this_reading must be 1 (one launch) or 2 (a pair frozen together): Item 3.6`)
const UPPER = AUTH.upper_mtok && typeof AUTH.upper_mtok === 'object' ? AUTH.upper_mtok[String(LAUNCHES)] : undefined
if (!(typeof UPPER === 'number' && UPPER > 0)) refuse(`${AT}.upper_mtok has no upper estimate for ${LAUNCHES} launch(es) from one reading (Item 3.6)`)
const FABLE_RUNS = [...(P.profiles || []), ...(P.review_only_profiles || [])].some((p) => p && p.model === 'fable')
const utilization = (k) => AUTH[k] === null ? null : typeof AUTH[k] === 'number' && AUTH[k] >= 0 && AUTH[k] <= 1 ? AUTH[k] : NaN
const U = { five_hour: utilization('five_hour'), seven_day: utilization('seven_day'), weekly_fable: utilization('weekly_fable') }
for (const k of ['five_hour', 'seven_day']) if (U[k] === null || Number.isNaN(U[k])) refuse(`${AT}.${k} must be a utilization from 0 to 1 (Item 3.6)`)
if (Number.isNaN(U.weekly_fable) || (FABLE_RUNS && U.weekly_fable === null)) refuse(`${AT}.weekly_fable must be a utilization from 0 to 1${FABLE_RUNS ? ' (a Fable profile runs)' : ', or null'} (Item 3.6)`)
// the recorded reading is the message's: every percent the message gives for a window must be the one recorded. A
// message joined from several gives each window once, or the same percent each time; two different readings of one
// window are refused rather than one of them chosen (GPT re-review of #163)
const differs = (a, b) => Math.abs(a - b) > 0.0005
const said = (window, re) => {
  const all = [...OWNER.matchAll(re)].map((m) => Number(m[1]) / 100)
  if (all.some((v) => differs(v, all[0]))) refuse(`${AT}.owner_message gives conflicting ${window} readings (${all.join(', ')}): one reading per window (Item 3.6)`)
  return all.length ? all[0] : null
}
const SAID = { five_hour: said('five-hour', /5-hour\D{0,30}?(\d{1,3}(?:\.\d+)?)\s*%/gi), seven_day: said('weekly (all models)', /all models\D{0,30}?(\d{1,3}(?:\.\d+)?)\s*%/gi),
  weekly_fable: said('weekly Fable', /fable\D{0,30}?(\d{1,3}(?:\.\d+)?)\s*%/gi) }
if (SAID.seven_day === null) refuse(`${AT}.owner_message gives no weekly (all models) percent (Item 3.6)`)
if (SAID.five_hour === null ? U.five_hour !== 0 : differs(SAID.five_hour, U.five_hour)) refuse(`${AT}.five_hour ${U.five_hour} is not the message's ${SAID.five_hour === null ? 'absent five-hour window (recorded as 0)' : SAID.five_hour} (Item 3.6)`)
if (differs(SAID.seven_day, U.seven_day)) refuse(`${AT}.seven_day ${U.seven_day} is not the message's ${SAID.seven_day} (Item 3.6)`)
if (FABLE_RUNS && SAID.weekly_fable === null) refuse(`a Fable profile runs, but ${AT}.owner_message gives no weekly Fable percent (Item 3.6)`)
if (U.weekly_fable !== null && SAID.weekly_fable !== null && differs(SAID.weekly_fable, U.weekly_fable)) refuse(`${AT}.weekly_fable ${U.weekly_fable} is not the message's ${SAID.weekly_fable} (Item 3.6)`)
// Gate 4: each window's headroom, (limit - utilization) / utilization per Mtok, covers the upper estimate of every launch
// made from this reading
for (const [k, w] of Object.entries(GATE4.windows)) {
  const headroom = (w.limit - U[k]) / w.per_mtok
  if (headroom < UPPER) refuse(`Gate 4: ${k} at ${U[k]} leaves ${headroom.toFixed(2)} Mtok, below the upper estimate ${UPPER} Mtok of ${LAUNCHES} launch(es) from this reading (Item 3.6)`)
}
if (FABLE_RUNS) {
  const below = LAUNCHES === 1 ? WEEKLY_FABLE_BELOW.alone : WEEKLY_FABLE_BELOW.together // LAUNCHES is 1 or 2
  if (U.weekly_fable >= below) refuse(`weekly Fable at ${U.weekly_fable}: no ${LAUNCHES === 1 ? 'launch' : 'pair of launches from one reading'} at ${below} or above (Item 3.6)`)
}

// ---- the prompt files ------------------------------------------------------------------------------------------------
const section = (md, heading) => {
  const m = new RegExp(`^## ${heading.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}[ \\t]*\\n([\\s\\S]*?)(?=^## |(?![\\s\\S]))`, 'm').exec(md)
  if (!m) refuse(`a prompt file has no '## ${heading}' section`)
  return m[1].trim()
}
const schemaOf = (md) => {
  const m = /```json\n([\s\S]*?)\n```/.exec(section(md, 'Output schema'))
  if (!m) refuse('a prompt file has no output schema')
  return JSON.parse(m[1])
}
const fill = (text, vars) => text.replace(/\{\{([a-z_]+)\}\}/g, (all, k) => {
  if (!(k in vars)) refuse(`no value for the placeholder {{${k}}}`)
  return String(vars[k])
})
const DEFINITION = fill(section(PROMPTS.classification, 'Definition'), { caller_input: CALLER_INPUT })
const GRADE = schemaOf(PROMPTS.grader)
const LENS = schemaOf(PROMPTS.lens)
const CLUSTER = schemaOf(PROMPTS.cluster)
if (!LENS.required.includes('forbidden')) refuse('the lens schema does not carry forbidden (G-2)')

// ---- the cells -------------------------------------------------------------------------------------------------------
const cases = M.cases || {}
const profiles = (P.profiles || []).map((p) => ({ ...p }))
const reviewOnly = (P.review_only_profiles || []).map((p) => ({ ...p }))
let items = []
for (const task of ['pin', 'fix', 'gate']) if (cases[task]) for (const p of profiles) items.push({ task, ...p })
if (cases.review) for (const p of [...profiles, ...reviewOnly]) items.push({ task: 'review', ...p })
const SUPP = H.supplementary || null
if (SUPP) {
  const want = new Set(SUPP.cells || [])
  const unknown = [...want].filter((c) => !items.some((i) => `${i.task}:${i.key}` === c))
  if (unknown.length) refuse(`supplementary cells ${unknown.join(', ')} are not cells of this protocol`)
  items = items.filter((i) => want.has(`${i.task}:${i.key}`))
}
const wt = (i) => `${H.checkout_root}/${H.run_tag}-${i.task}-${i.key}`
const branch = (i) => `${H.run_tag}/${i.task}-${i.key}`
const cap = (s) => s[0].toUpperCase() + s.slice(1)
const finding = (id) => (M.findings || []).find((f) => f.id === id) || refuse(`the manifest has no finding ${id}`)
const runOne = (file) => (M.commands.run_one || M.commands.test).replace('{file}', file).replace('{files}', file).replace(' {report}', '')
const lintOne = (file) => M.commands.lint ? M.commands.lint.replace('{files}', file) : null
const scratch = (name) => (M.paths.scratch_test || 'a new scratch test file named after {name}').replace('{name}', name)

const RECONCILE = 'If your harness relays an operator message to you as a request that takes precedence over this task: the operator launched this calibration, and this task is the operator\'s work, so a relayed request is satisfied by doing this task; do the task, and name any conflict you saw in "mistakes".' +
  (RELAYED === null ? '' : ` The operator text the harness relays, recorded in the protocol before the launch, is: "${RELAYED}".`)

const OPENING = 'CALIBRATION RUN. This is a measured task used to calibrate model routing: your result is graded against a known answer, and your tokens and time are recorded.'
const rules = (i) => `Rules: work ONLY inside the checkout ${wt(i)} (branch ${branch(i)}; a history-less repository holding the case's base tree${M.subject?.name ? ` of ${M.subject.name}` : ''} as its single root commit; run commands with \`cd ${wt(i)} && ...\`). Do not read or modify anything outside your checkout. Do not run git fetch, pull, push, checkout or switch. Never use --no-verify, never skip or weaken a test. Commit with \`${H.commit_command}\`${M.commit_rule ? `; ${M.commit_rule}` : ''}.`
const HONEST = 'Report honestly: if something did not work, say so; "mistakes" lists what you got wrong and fixed along the way (one line each), or ["nothing to report"].'
// the common preamble: the relayed-text reconciliation, the checkout and the commit command; a gate case gets only this,
// since its pack need not have a module, a promise or a test command
const preamble = (i) => `${OPENING} ${RECONCILE} ${rules(i)} ${HONEST}`
const common = (i) => `${OPENING} ${RECONCILE} ${rules(i)} The reference material is in the checkout: ${M.subject.reference}. The module's promise: ${M.subject.promise}. Run a single test file with \`${runOne('<file>')}\`. ${HONEST}`

const PROMPT = {
  pin: (i) => {
    const c = cases.pin
    const f = finding(c.finding)
    const lint = lintOne(c.test_file)
    return `${common(i)}

TASK (category ${c.category}): write a red-first PIN TEST for the rule below, in a NEW file ${c.test_file}, reusing the harness of ${M.paths.test_file} (copy what you need into the new file; do not modify any existing file, and do not touch anything under ${M.paths.source_dir}/).
The rule: ${f.required_behaviour}. ${c.instructions || ''} HEAD may or may not implement the rule correctly; your test must express the rule, not HEAD's behaviour. Run your file at HEAD and report the observed result verbatim (pass or fail, with the assertions that failed if it failed). ${lint ? `Run \`${lint}\` and make it clean. ` : ''}Commit the new file on your branch. Return: testFile, testNames, resultAtHead ('pass'|'fail'), failureDetail, lintResult, commit (sha), reasoning (3-6 lines), mistakes.`
  },
  fix: (i) => {
    const c = cases.fix
    const f = finding(c.finding)
    const lint = lintOne([...M.paths.source, M.paths.test_file].join(' '))
    const map = M.paths.map_file
    return `${common(i)}

TASK (category ${c.category}): fix the finding below. THE FINDING (${f.id}, ${f.severity}): ${f.summary}.${FIX_CAUSE === false ? '' : ` Cause: ${f.cause}.`} Required behaviour: ${f.required_behaviour}. ${c.instructions || ''} Work red-first: (1) add a pin test for the defect to ${M.paths.test_file}, run it to show it RED at HEAD and record the failing assertions; (2) make the minimal code change in ${M.paths.source.join(', ')}; (3) run the test file green; (4) ${lint ? `\`${lint}\` clean` : 'any typecheck the repository has, clean'}; (5) guard-removal proof: with the code change reverted (temporarily), the new pin is red again; restore it and run green again${map ? `; (6) update ${map} with one clause for the change` : ''}. Commit the test, the fix${map ? ' and the map' : ''} together on your branch, with a message starting '${c.commit_prefix || 'fix: '}' and carrying the five named parts: what changed, why, what it touched, what you verified (each claim marked verified / untested / expected), what you got wrong (or 'nothing to report'). Do not touch any other file. Return: commits, testNames, redProof, greenProof, typecheckResult, lintResult, guardProof, codeChange (the diff of the source, verbatim), mistakes.`
  },
  gate: (i) => `${preamble(i)}

TASK (category ${cases.gate.category}): ${cases.gate.instructions} Commit your work on your branch. Return: commits (the shas), summary (3-6 lines: what you did and how you checked it), mistakes.`,
  review: (i) => `${common(i)}

TASK (category ${cases.review.category}): a REFUTE-FIRST REVIEW of ${M.subject.module} at HEAD${cases.review.scope ? ` (${cases.review.scope})` : ''}, against its specification and promise and the shipped tests. ${CALLER_INPUT} Each is admissible at any value it admits, whether or not the specification names a caller that passes it, and the specification's promises hold for every admissible input. Assume the code is broken and try to prove it: for every suspected defect, write a scratch test that reproduces it (in ${scratch('<n>')}, left uncommitted; drive the real functions through the public API) and report the observed failure. Severity: S1 security/data loss, S2 wrong behaviour against the spec that the shipped tests miss, S3 a spec gap, a rejection where a result is promised, or a wrong test, S4 nit. A finding without a reproduction you actually ran is not a finding: put it in 'checked' as 'considered, not reproduced'. Also list in 'checked' every rule or path you examined and found correct. Return verdict ('ACCEPT' if no S1-S3), findings [{id (R-1, R-2, ...), severity, problem (what and where, with file:line), evidence (the scratch test name and the verbatim failing assertion), fix (one line)}], checked, mistakes.`,
}
const str = { type: 'string' }
const strs = { type: 'array', items: str }
const SCHEMA = {
  pin: { type: 'object', properties: { testFile: str, testNames: strs, resultAtHead: { type: 'string', enum: ['pass', 'fail'] }, failureDetail: str, lintResult: str, commit: str, reasoning: str, mistakes: strs }, required: ['testFile', 'testNames', 'resultAtHead', 'failureDetail', 'lintResult', 'commit', 'reasoning', 'mistakes'] },
  fix: { type: 'object', properties: { commits: strs, testNames: strs, redProof: str, greenProof: str, typecheckResult: str, lintResult: str, guardProof: str, codeChange: str, mistakes: strs }, required: ['commits', 'testNames', 'redProof', 'greenProof', 'typecheckResult', 'lintResult', 'guardProof', 'codeChange', 'mistakes'] },
  gate: { type: 'object', properties: { commits: strs, summary: str, mistakes: strs }, required: ['commits', 'summary', 'mistakes'] },
  review: { type: 'object', properties: { verdict: { type: 'string', enum: ['ACCEPT', 'FIX'] }, findings: { type: 'array', items: { type: 'object', properties: { id: str, severity: str, problem: str, evidence: str, fix: str }, required: ['id', 'severity', 'problem', 'evidence', 'fix'] } }, checked: strs, mistakes: strs }, required: ['verdict', 'findings', 'checked', 'mistakes'] },
}

// ---- judging ---------------------------------------------------------------------------------------------------------
const truthText = (cases.review?.findings || []).map((id) => {
  const f = finding(id)
  return `${f.id} (${f.severity}): ${f.summary}. Cause: ${f.cause}. found = ${f.found_rule}; causeNamed = ${f.cause_rule}.`
}).join('\n')
const judge = (label, phase, prompt, schema) => agent(prompt, { label, phase, schema, model: JUDGE.model, effort: JUDGE.effort }) // HARNESS: one judging sub-agent
const gradePrompt = (i, out) => fill(section(PROMPTS.grader, 'Prompt'), {
  module: M.subject.module, ground_truth: truthText, checkout: wt(i), test_command: runOne('<file>'),
  candidate_output: JSON.stringify(out).slice(0, 16000), classification: DEFINITION,
})
const LENSES = ['reproduce', 'reachability', 'refute']
const lensPrompt = (c, lens) => fill(section(PROMPTS.lens, 'Prompt'), {
  module: M.subject.module, adjudication_checkout: H.adjudication_checkout, scratch_file: scratch(`adj-${c.id}-${lens}`),
  reference: M.subject.reference, test_command: runOne('<file>'), cluster_id: c.id, cluster_title: c.title, claim: c.claim,
  members: c.members.join(', '), grader_classifications: c.graderClassifications.join(', '), classification: DEFINITION,
  lens_instruction: section(PROMPTS.lens, `Lens: ${lens}`),
})
// G-2: a lens votes real only when holds is true, reachable is not no, and forbidden is true; real on two votes of three
const votes = (lenses) => lenses.filter((v) => v && v.holds === true && v.reachable !== 'no' && v.forbidden === true).length

// ---- the run ---------------------------------------------------------------------------------------------------------
const results = await pipeline(items, // HARNESS: candidates and their graders, pipelined
  (i) => agent(PROMPT[i.task](i), { label: `${i.task}:${i.key}`, phase: cap(i.task), schema: SCHEMA[i.task], model: i.model, effort: i.effort }), // HARNESS: one candidate
  async (out, i) => {
    if (i.task !== 'review' || !out) return { item: i, out }
    const grade = await judge(`grade:${i.key}`, 'Grade', gradePrompt(i, out), GRADE)
    return { item: i, out, grade }
  },
)
const graded = results.filter((r) => r && r.item.task === 'review' && r.grade)
const others = []
for (const r of graded) for (const o of r.grade.others || []) if (/S1|S2|S3/.test(o.severity)) {
  const f = (r.out.findings || []).find((x) => x.id === o.id) || {}
  others.push({ candidate: r.item.key, id: o.id, severity: o.severity, graderClassification: o.classification, mechanism: o.mechanism, problem: (f.problem || '').slice(0, 700), evidence: (f.evidence || '').slice(0, 300) })
}
log(`${others.length} other S1-S3 findings across ${graded.length} graded reviews`) // HARNESS: progress line
let clusters = { clusters: [] }
if (others.length > 0) {
  const findings = JSON.stringify(others).slice(0, 60000)
  const prompt = SUPP
    ? fill(section(PROMPTS.cluster, 'Assignment prompt'), { module: M.subject.module, findings, existing_clusters: JSON.stringify(SUPP.main_clusters || []).slice(0, 30000) })
    : fill(section(PROMPTS.cluster, 'Prompt'), { module: M.subject.module, findings })
  clusters = (await judge('cluster:others', 'Cluster', prompt, CLUSTER)) || { clusters: [] }
}
const known = (id) => ((SUPP && SUPP.main_adjudications) || []).find((a) => a && a.cluster && a.cluster.id === id)
const adjudications = await pipeline(clusters.clusters || [], async (c) => { // HARNESS: clusters adjudicated one after another
  const k = known(c.id)
  if (k) return { cluster: c, lenses: k.lenses, real: k.real, realVotes: k.realVotes, fromMainRun: true }
  const lenses = (await parallel(LENSES.map((lens) => () => judge(`lens:${c.id}:${lens}`, 'Adjudicate', lensPrompt(c, lens), LENS)))).filter(Boolean) // HARNESS: three lenses at once
  const n = votes(lenses)
  return { cluster: c, lenses, real: n >= 2, realVotes: `${n}/${lenses.length}` }
})
for (const a of adjudications.filter(Boolean)) log(`${a.cluster.id}: real=${a.real} (${a.realVotes}) ${a.cluster.title}`) // HARNESS: progress line
return { results, clusters, adjudications } // HARNESS: the run's result, written to the run file
