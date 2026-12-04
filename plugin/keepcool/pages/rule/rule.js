/* The page where a person decides about a rule that Claude proposes, and about the directions of taste that come with it.

What is shown is in data.json: the evidence (rejected items, by round), the rule, where it may hold and how it may act, the
rules it may contradict and the changes to texts of the project. What is sent says only what was decided. */

import { ask, bare, chipRow, h, icon, own, readable, reasonChips } from './kit.js';
import { openBig } from './big.js';
import { Player, Screen } from './motion.js';
import { readState, Sync } from './sync.js';
import { languageOf, textsFor } from './texts.js';

const RULE_DECISIONS = ['accept', 'change', 'other', 'none'];
const TASTE_DECISIONS = ['accept', 'change', 'none'];
const VERDICTS = ['valid', 'irrelevant'];
const MOST = 2000;
const MOST_AFTER = 20000;
const SIGNS = { '-': ['del', '−', 'diffRemoved'], '+': ['add', '+', 'diffAdded'], ' ': ['same', '', 'diffKept'] };

const keyOf = ({ round, item }) => JSON.stringify([round, item]);
const textOf = (value) => (typeof value === 'string' ? value : '');
const listOf = (value) => (Array.isArray(value) ? value : []);

// What is decided, as the draft keeps it and as it is sent

const freshState = () => ({ scope: 0, acts: 0, rule: null, ev: bare(), taste: bare() });  // by the id of a text of taste, which may be called "constructor"

/** The draft of a page, which may come from an earlier page of the same proposal: whatever does not fit this page is dropped. */
function readDraft(draft, data) {
  const state = freshState();
  if (!draft || typeof draft !== 'object') return state;
  const position = (value, list) => (Number.isInteger(value) && value >= 0 && value < list.length ? value : 0);
  state.scope = position(draft.scope, listOf(data.scopes));
  state.acts = position(draft.acts, listOf(data.acts));
  const rule = draft.rule;
  if (data.rule && rule && RULE_DECISIONS.includes(rule.decision)) {
    const kept = { decision: rule.decision };
    if (rule.decision === 'change') kept.text = textOf(rule.text);
    if (rule.decision === 'other') kept.defect = textOf(rule.defect);
    if (rule.decision === 'none') kept.why = textOf(rule.why);
    if ((rule.decision !== 'change' || kept.text.trim()) && (rule.decision !== 'other' || kept.defect.trim())) state.rule = kept;
  }
  const known = new Set(listOf(data.evidence).map(keyOf));
  for (const [key, verdict] of Object.entries(draft.ev && typeof draft.ev === 'object' ? draft.ev : {})) if (known.has(key) && VERDICTS.includes(verdict)) state.ev[key] = verdict;
  for (const entry of listOf(data.taste)) {
    const one = own(draft.taste, entry.id);
    if (!one || !TASTE_DECISIONS.includes(one.decision)) continue;
    if (one.decision === 'change') { if (textOf(one.after).trim()) state.taste[entry.id] = { decision: 'change', after: one.after }; } else state.taste[entry.id] = { decision: one.decision };
  }
  return state;
}

/** What is sent: only what was decided, and nothing that is not offered. A new object, so that it stays what it was when asked about. */
function answersOf(data, state) {
  const answers = {};
  if (data.rule && state.rule) {
    const rule = { decision: state.rule.decision };
    if (rule.decision === 'accept' || rule.decision === 'change') {
      if (state.scope > 0) rule.scope = data.scopes[state.scope];
      if (state.acts > 0) rule.acts = data.acts[state.acts];
    }
    if (rule.decision === 'change') rule.text = state.rule.text.trim();
    if (rule.decision === 'other') rule.defect = state.rule.defect.trim();
    if (rule.decision === 'none' && textOf(state.rule.why).trim()) rule.why = state.rule.why.trim();
    rule.not_evidence = listOf(data.evidence).filter((entry) => state.ev[keyOf(entry)] === 'irrelevant').map(({ round, item }) => ({ round, item }));
    answers.rule = rule;
  }
  const taste = bare();
  for (const entry of listOf(data.taste)) {
    const one = state.taste[entry.id];
    if (one) taste[entry.id] = one.decision === 'change' ? { decision: 'change', after: one.after.trim() } : { decision: one.decision };
  }
  if (Object.keys(taste).length) answers.taste = taste;
  return JSON.parse(JSON.stringify(answers));
}

// Words for what is offered

function scopeWords(scope, words) {
  if (scope.level === 'style') return words.scopeStyle(scope.name);
  if (scope.level === 'family') return words.scopeFamily(scope.name);
  if (scope.level === 'subject') return words.scopeSubject(scope.name, scope.family);
  return words.scopeProject;
}

const actName = (acts, words) => words.actNames[acts.as] || acts.as;

function actDetail(acts, words) {
  if (acts.as === 'prompt') return words.actWords(textOf(acts.prompt).trim(), textOf(acts.negative).trim());
  if (acts.as === 'check') return words.actCommand(textOf(acts.command));
  return '';
}

/** What a decision about the rule says, in words: a title and the lines under it. */
function ruleOutcome(data, words, rule) {
  if (rule.decision === 'other') return { title: words.ruleOther(rule.defect), lines: [words.ruleOtherLead], no: true };
  if (rule.decision === 'none') return { title: words.ruleNone, lines: rule.why ? [words.reasonIs(rule.why)] : [], no: true };
  const scope = rule.scope || data.scopes[0];
  const acts = rule.acts || data.acts[0];
  return {
    title: rule.decision === 'change' ? words.ruleChanged : words.ruleAccepted,
    lines: [words.ruleLine(rule.text || data.rule.text, scopeWords(scope, words), actName(acts, words).toLowerCase())],
    no: false,
  };
}

const tasteOutcome = (words, one) => ({ title: { accept: words.tasteAccepted, change: words.tasteChanged, none: words.tasteNone }[one.decision], no: one.decision === 'none' });

/** The lines that say what is being sent, for the question before sending. They are made from the answers themselves. */
function describe(data, words, answers) {
  const lines = [];
  if (answers.rule) {
    const outcome = ruleOutcome(data, words, answers.rule);
    lines.push(outcome.title, ...outcome.lines);
    if (answers.rule.not_evidence.length) lines.push(words.notRelevantCount(answers.rule.not_evidence.length));
  }
  for (const entry of listOf(data.taste)) {
    const one = own(answers.taste, entry.id);
    if (one) lines.push(words.tasteWhere(entry.file, entry.field) + ': ' + tasteOutcome(words, one).title);
  }
  return lines;
}

/** The lines of two texts as a person reads a diff: the ones that go ("-"), the ones that come ("+") and the ones that stay (" "). */
function diffLines(before, after) {
  const a = before === '' ? [] : before.split(/\r?\n/);
  const b = after === '' ? [] : after.split(/\r?\n/);
  if (a.length * b.length > 250000) return [...a.map((line) => ['-', line]), ...b.map((line) => ['+', line])];
  const table = Array.from({ length: a.length + 1 }, () => new Uint16Array(b.length + 1));
  for (let i = a.length - 1; i >= 0; i--) for (let j = b.length - 1; j >= 0; j--) table[i][j] = a[i] === b[j] ? table[i + 1][j + 1] + 1 : Math.max(table[i + 1][j], table[i][j + 1]);
  const lines = [];
  let i = 0, j = 0;
  while (i < a.length && j < b.length) {
    if (a[i] === b[j]) { lines.push([' ', a[i]]); i++; j++; }
    else if (table[i + 1][j] >= table[i][j + 1]) lines.push(['-', a[i++]]);
    else lines.push(['+', b[j++]]);
  }
  while (i < a.length) lines.push(['-', a[i++]]);
  while (j < b.length) lines.push(['+', b[j++]]);
  return lines;
}

function diffView(before, after, words) {
  return h('div', { class: 'diff', role: 'group', 'aria-label': words.tasteDiff }, diffLines(before, after).map(([sign, line]) => {
    const [kind, mark, said] = SIGNS[sign];
    return h('div', { class: 'dl ' + kind }, h('b', { 'aria-hidden': 'true' }, mark), h('span', { class: 'sr' }, words[said]), h('span', {}, line || ' '));
  }));
}

const stateBox = (title, no) => h('div', { class: 'state' + (no ? ' no' : ''), role: 'status' }, icon(no ? 'cross' : 'check'), h('b', {}, title));

function message(title, lead, words) {
  document.body.replaceChildren(h('div', { class: 'page' }, h('h1', {}, title), h('p', { class: 'lead' }, lead),
    h('button', { class: 'btn', type: 'button', onclick: () => location.reload() }, words.reload)));
}

async function start() {
  let data, first;
  try {
    [data, first] = await Promise.all([fetch('data.json', { cache: 'no-store' }).then((response) => response.json()), readState()]);
  } catch (unreachable) {
    const words = textsFor(navigator.language);
    message('KeepCool', words.noServer, words);
    return;
  }
  const words = textsFor(data.language);
  document.documentElement.lang = languageOf(data.language);
  document.title = data.title + ' · KeepCool';
  const evidence = listOf(data.evidence);
  const tastes = listOf(data.taste);
  const chips = reasonChips(data, words);
  const chipNames = new Map(chips.map(({ code, name }) => [code, name]));

  const head = (sent) => {
    const rounds = new Map();
    for (const entry of evidence) rounds.set(entry.round, (rounds.get(entry.round) || 0) + 1);
    const about = !data.rule ? [words.tasteHead, words.tasteLead]
      : rounds.size ? [words.ruleHead(rounds.size), words.ruleLead([...rounds].map(([round, number]) => round + ' (' + number + ')').join(', '), evidence.length)]
        : [words.ruleHeadNone, words.ruleLeadNone];
    return h('header', {}, h('p', { class: 'kline' }, ['KeepCool', data.project, data.proposal].filter(Boolean).join(' · ')), h('h1', {}, about[0]),
      sent ? '' : h('p', { class: 'lead' }, data.lead || about[1]));
  };

  // After the page is closed: what was sent, or why nothing can be

  const taste = (entry, one, readOnly, onChange) => {
    const card = h('article', { class: 'card taste', 'data-id': entry.id });
    let editing = false;
    const paint = (focus) => {
      const now = one();
      const shown = now && now.decision === 'change' ? now.after : entry.after;
      const parts = [h('h3', {}, words.tasteTitle), h('p', { class: 'meta' }, h('code', {}, words.tasteWhere(entry.file, entry.field))), diffView(entry.before, shown, words)];
      if (now && !editing) {
        const outcome = tasteOutcome(words, now);
        parts.push(stateBox(outcome.title, outcome.no));
        if (!readOnly) parts.push(h('button', { class: 'linkbtn', type: 'button', 'data-focus': '', onclick: () => { onChange(entry.id, null); editing = false; paint(true); } }, words.changeAnswer));
      } else if (!readOnly && editing) {
        const area = h('textarea', { 'aria-label': words.tasteAfter, maxlength: String(MOST_AFTER), rows: '5', 'data-focus': '' });
        area.value = now && now.after ? now.after : entry.after;
        const save = h('button', { class: 'btn sm primary', type: 'button', onclick: () => { editing = false; onChange(entry.id, { decision: 'change', after: area.value }); paint(true); } }, words.save);
        const check = () => { save.disabled = !area.value.trim(); };
        area.addEventListener('input', check);
        check();
        parts.push(h('div', { class: 'panel' }, h('label', { class: 'fl first' }, words.tasteAfter, area), h('div', { class: 'row2' }, save,
          h('button', { class: 'btn sm', type: 'button', onclick: () => { editing = false; paint(true); } }, words.cancel))));
      } else if (!readOnly) {
        const decide = (decision) => () => { onChange(entry.id, { decision }); paint(true); };
        parts.push(h('div', { class: 'row2' },
          h('button', { class: 'btn sm primary', type: 'button', 'data-a': 'accept', onclick: decide('accept') }, icon('check'), words.accept),
          h('button', { class: 'btn sm', type: 'button', 'data-a': 'change', onclick: () => { editing = true; paint(true); } }, icon('pencil'), words.change),
          h('button', { class: 'btn sm', type: 'button', 'data-a': 'none', onclick: decide('none') }, icon('cross'), words.tasteNo)));
      }
      card.replaceChildren(...parts);
      if (focus) { const target = card.querySelector('[data-focus]'); if (target) target.focus(); }
    };
    paint(false);
    card.repaint = () => paint(false);
    return card;
  };

  const sentView = (answers, here) => {
    const rule = answers.rule && data.rule ? ruleOutcome(data, words, answers.rule) : null;
    const marked = rule ? listOf(answers.rule.not_evidence).map((entry) => evidence.find((one) => one.round === entry.round && one.item === entry.item)).filter(Boolean) : [];
    const cards = tastes.filter((entry) => own(answers.taste, entry.id));
    document.body.replaceChildren(h('div', { class: 'page' }, head(true),
      h('div', { class: 'sentbanner', role: 'status' }, h('b', {}, words.sentTitle + '.'), ' ', here ? words.sentLead : words.sentOther),
      rule ? h('section', { class: 'sec sentrule' }, data.rule ? h('blockquote', { class: 'quote ruletext' }, data.rule.text) : '', stateBox(rule.title, rule.no), rule.lines.map((line) => h('p', { class: 'mut' }, line)),
        marked.length ? h('p', { class: 'mut' }, words.notRelevantNamed(marked.map((entry) => readable(entry.name || entry.item)).join(', '))) : '') : '',
      cards.length ? h('div', { class: 'commands' }, cards.map((entry) => taste(entry, () => own(answers.taste, entry.id), true))) : ''));
  };

  let asking = null;
  const closed = (now, here) => {
    if (asking) { asking.stale = true; document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })); }
    for (const layer of document.querySelectorAll('.ov,.scrim')) layer.remove();
    document.body.classList.remove('lock');
    if (now.state === 'sent') sentView(now.answers || {}, here);
    else message(words[now.state + 'Title'], words[now.state + 'Lead'], words);
    window.scrollTo(0, 0);
  };
  if (first.state !== 'open') { closed(first, false); return; }

  // While it is open

  let state = freshState();
  const count = h('div', { class: 'bar-count', 'aria-live': 'polite' });
  const status = h('div', { class: 'bar-status', role: 'status' });
  const sendButton = h('button', { class: 'btn primary', type: 'button', onclick: () => send() }, words.send);
  const footer = h('footer', { class: 'bar' }, h('div', { class: 'bar-in' }, h('div', { class: 'bar-text' }, count, status), h('div', { class: 'bar-actions' }, sendButton)));
  const sync = new Sync(first, {
    onStatus: (what) => { status.textContent = what === 'saving' ? '' : words[what]; status.classList.toggle('bad', what === 'notSaved'); },
    onClosed: closed,
    onNewer: (draft) => {
      state = readDraft(draft, data);
      paintAll();
      if (asking) { asking.stale = true; document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })); }
    },
  });
  state = readDraft(sync.draft, data);
  const saved = () => sync.save(state);
  const changed = () => { saved(); refresh(); };

  function refresh() {
    const parts = [];
    if (data.rule) parts.push(state.rule ? words.ruleStates[state.rule.decision] : words.ruleToDecide);
    if (tastes.length) parts.push(words.tasteCount(Object.keys(state.taste).length, tastes.length));
    count.textContent = parts.join(' · ');
    sendButton.disabled = !Object.keys(answersOf(data, state)).length;
    for (const tile of document.querySelectorAll('.ev[data-key]')) {
      const verdict = state.ev[tile.dataset.key];
      if (verdict) tile.dataset.v = verdict; else delete tile.dataset.v;
      for (const button of tile.querySelectorAll('button[data-verdict]')) button.setAttribute('aria-pressed', String(button.dataset.verdict === verdict));
      const label = tile.dataset.label;
      if (tile.tagName === 'BUTTON') tile.setAttribute('aria-label', label + (verdict ? ' · ' + words.evLabel[verdict] : ''));
    }
  }

  // The evidence, by round: small, moving if it moves; a touch enlarges it and asks only two things

  const items = evidence.map((entry, number) => ({
    id: 'e' + (number + 1), key: keyOf(entry), entry, name: readable(entry.name || entry.item), variant: entry.round, full: readable(entry.name || entry.item),
    type: entry.type || 'image', file: entry.file, frames: entry.frames,
  }));
  const byId = new Map(items.map((item) => [item.id, item]));
  const setVerdict = (key, value) => {
    if (value) state.ev[key] = value; else delete state.ev[key];
    changed();
  };
  const bigPage = {
    words, chips: [], verdicts: [{ value: 'valid', label: words.evValid, icon: 'check' }, { value: 'irrelevant', label: words.evNot, icon: 'cross' }],
    get: (id) => state.ev[byId.get(id).key] || null, set: (id, value) => setVerdict(byId.get(id).key, value),
    reasons: () => [], setReasons() {}, marks: () => undefined, setMarks() {}, flags: () => ({}), setFlag() {},
  };
  const still = matchMedia('(prefers-reduced-motion: reduce)').matches;

  const evidenceTile = (item, group) => {
    const label = words.enlargeEvidence(item.name, item.variant);
    if (!item.file && !item.frames) {
      const verdicts = VERDICTS.map((verdict) => h('button', { class: 'btn sm', type: 'button', 'data-verdict': verdict, 'aria-label': (verdict === 'valid' ? words.evValid : words.evNot) + ': ' + item.name,
        onclick: () => setVerdict(item.key, state.ev[item.key] === verdict ? null : verdict) }, icon(verdict === 'valid' ? 'check' : 'cross'), verdict === 'valid' ? words.evValid : words.evNot));
      return h('div', { class: 'ev nopic', 'data-key': item.key, 'data-label': item.name }, h('b', {}, item.name), h('small', { class: 'mut' }, words.noPicture), h('div', { class: 'row2' }, verdicts));
    }
    const screen = new Screen(item);
    screen.fit(96, 96, 4);
    if (item.frames && item.frames.length > 1 && !still) {
      const player = new Player(item.frames.map(({ ms }) => ms), (at) => screen.show(at));
      screen.ready.then(() => player.play());
    }
    return h('button', { class: 'ev', type: 'button', 'data-key': item.key, 'data-label': label, onclick: () => openBig({ items: group, index: group.indexOf(item), page: bigPage }) },
      item.type === 'audio' ? icon('sound') : screen.element, h('span', { class: 'vb' }, icon('check')), h('span', { class: 'vb no' }, icon('cross')));
  };

  const evidenceSection = () => {
    if (!data.rule || !items.length) return '';
    const groups = new Map();
    for (const item of items) groups.set(item.entry.round, [...(groups.get(item.entry.round) || []), item]);
    return h('section', { class: 'sec', 'aria-label': words.evidence }, [...groups].map(([round, group]) => h('div', { class: 'rgroup' },
      h('h3', {}, words.roundRejected(round, group.length)), h('div', { class: 'evid' }, group.map((item) => evidenceTile(item, group))))));
  };

  // The rule

  let panel = null;  // which of the three panels is open: "change", "other" or "none"
  let memo = { text: '', other: { text: '', chips: [] }, why: '' };  // what was written in a panel that was left, and comes back with it
  const ruleBox = h('section', { class: 'sec rulebox' });

  const radioGroup = (name, list, chosen, choose, make) => h('div', { class: name === 'scope' ? 'chips' : 'opts', role: 'radiogroup', 'aria-labelledby': 'k-' + name },
    list.map((one, at) => h('label', { class: name === 'scope' ? 'chip pick' : 'opt' },
      h('input', { type: 'radio', name, checked: at === chosen, onchange: () => { choose(at); changed(); } }), make(one))));

  const contradictions = () => listOf(data.contradicts).map((one) => h('div', { class: 'warnbox', role: 'note' }, icon('warn'), h('div', {},
    h('b', {}, words.contradicts(one.rule)), one.text ? h('p', {}, words.contradictsText, ' ', h('q', {}, one.text)) : '', h('p', {}, one.why))));

  const panelFor = () => {
    const rule = (decision, extra) => { state.rule = { decision, ...extra }; panel = null; changed(); paintRule(true); };
    if (panel === 'change') {
      const area = h('textarea', { id: 'rule-text', 'aria-label': words.ruleTextLabel, maxlength: String(MOST), rows: '4', 'data-focus': '' });
      area.value = memo.text || data.rule.text;
      const save = h('button', { class: 'btn primary', type: 'button', onclick: () => rule('change', { text: area.value.trim() }) }, words.save);
      const check = () => { memo.text = area.value; save.disabled = !area.value.trim(); };
      area.addEventListener('input', check);
      check();
      return h('div', { class: 'panel' }, area, h('div', { class: 'row2' }, save, h('button', { class: 'btn', type: 'button', onclick: () => { panel = null; paintRule(true); } }, words.cancel)));
    }
    if (panel === 'other') {
      const input = h('input', { type: 'text', id: 'defect-text', placeholder: words.otherHint, maxlength: '1500', 'data-focus': '' });
      input.value = memo.other.text;
      const report = h('button', { class: 'btn primary', type: 'button', onclick: () => {
        const said = input.value.trim();
        const picked = memo.other.chips.map((code) => chipNames.get(code) || code).join(', ');
        rule('other', { defect: said && picked ? said + ' (' + picked + ')' : said || picked });
      } }, words.report);
      const check = () => { memo.other.text = input.value; report.disabled = !input.value.trim() && !memo.other.chips.length; };
      input.addEventListener('input', check);
      const row = chipRow(chips, memo.other.chips, words.otherPick, check);
      check();
      return h('div', { class: 'panel' }, h('label', { class: 'fl first', for: 'defect-text' }, words.otherLabel), input, h('p', { class: 'mut small pick-hint' }, words.otherPick), row,
        h('div', { class: 'row2' }, report, h('button', { class: 'btn', type: 'button', onclick: () => { panel = null; paintRule(true); } }, words.cancel)));
    }
    if (panel === 'none') {
      const area = h('textarea', { id: 'why-text', 'aria-label': words.noneLabel, placeholder: words.noneHint, maxlength: String(MOST), rows: '3', 'data-focus': '' });
      area.value = memo.why;
      area.addEventListener('input', () => { memo.why = area.value; });
      return h('div', { class: 'panel' }, h('label', { class: 'fl first', for: 'why-text' }, words.noneLabel), area, h('p', { class: 'mut small' }, words.noneNote),
        h('div', { class: 'row2' }, h('button', { class: 'btn primary', type: 'button', onclick: () => rule('none', { why: area.value.trim() }) }, words.noneConfirm),
          h('button', { class: 'btn', type: 'button', onclick: () => { panel = null; paintRule(true); } }, words.cancel)));
    }
    return '';
  };

  function paintRule(focus) {
    if (!data.rule) return;
    if (state.rule) {
      const outcome = ruleOutcome(data, words, answersOf(data, state).rule);
      ruleBox.replaceChildren(h('div', { class: 'after' }, stateBox(outcome.title, outcome.no), outcome.lines.map((line) => h('p', { class: 'mut' }, line)),
        h('button', { class: 'linkbtn', type: 'button', 'data-focus': '', onclick: () => {
          if (state.rule.decision === 'change') memo.text = state.rule.text;
          if (state.rule.decision === 'none') memo.why = state.rule.why || '';
          state.rule = null;
          panel = null;
          changed();
          paintRule(true);
        } }, words.changeAnswer)));
    } else {
      const toggle = (name) => () => { panel = panel === name ? null : name; paintRule(true); };
      const button = (name, label, primary, onclick) => h('button', { class: 'btn' + (primary ? ' primary' : ''), type: 'button', 'data-a': name, 'aria-expanded': panel === null ? false : String(panel === name), onclick }, label);
      ruleBox.replaceChildren(
        h('div', { class: 'k' }, words.proposedRule),
        h('blockquote', { class: 'quote ruletext', id: 'rule-shown' }, data.rule.text),
        ...contradictions(),
        h('div', { class: 'k', id: 'k-scope' }, words.holdsFor),
        radioGroup('scope', listOf(data.scopes), state.scope, (at) => { state.scope = at; }, (scope) => scopeWords(scope, words)),
        h('div', { class: 'k', id: 'k-acts' }, words.actsAs),
        radioGroup('acts', listOf(data.acts), state.acts, (at) => { state.acts = at; },
          (acts) => h('span', {}, h('b', {}, actName(acts, words)), h('small', {}, words.actWhy[acts.as] || ''), actDetail(acts, words) ? h('small', { class: 'detail' }, actDetail(acts, words)) : '')),
        h('div', { class: 'actions' },
          h('button', { class: 'btn primary', type: 'button', 'data-a': 'accept', onclick: () => { state.rule = { decision: 'accept' }; panel = null; changed(); paintRule(true); } }, words.accept),
          button('change', words.change, false, toggle('change')),
          button('other', words.other, false, toggle('other')),
          button('none', words.noRule, false, toggle('none'))),
        panelFor());
    }
    if (focus) { const target = ruleBox.querySelector('[data-focus]'); if (target) target.focus(); }
  }

  // The directions of taste

  const tasteBox = h('div', { class: 'commands tastes' });
  const tasteCards = tastes.map((entry) => taste(entry, () => state.taste[entry.id], false, (id, one) => {
    if (one) state.taste[id] = one; else delete state.taste[id];
    changed();
  }));
  tasteBox.append(...tasteCards);

  function paintAll() {
    paintRule(false);
    for (const card of tasteCards) card.repaint();
    refresh();
  }

  // Sending: what the question describes is what is sent

  async function send() {
    const frozen = answersOf(data, state);
    if (!Object.keys(frozen).length) return;
    const mine = { stale: false };
    asking = mine;
    const yes = await ask(words.sendAsk, { lines: describe(data, words, frozen), yes: words.send, no: words.cancel });
    asking = null;
    if (sync.closed) return; // the page was sent from elsewhere: it says so, and there is nothing left to send
    if (mine.stale) { await ask(words.changedElsewhere, { yes: words.ok }); return; }
    if (!yes) return;
    sendButton.disabled = true;
    const done = await sync.submit(frozen);
    if (done === true) return;
    refresh();
    ask(words.sendFailed, { lines: [typeof done === 'string' ? done : ''], yes: words.ok });
  }

  document.body.replaceChildren(
    h('div', { class: 'page' }, head(false), evidenceSection(),
      data.rule ? [h('section', { class: 'sec' }, h('div', { class: 'k first' }, words.guess), h('p', { class: 'guess' }, data.guess)), ruleBox] : '', tastes.length ? tasteBox : ''),
    footer);
  paintAll();
}

start();
