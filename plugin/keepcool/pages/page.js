/* What every round page is made of: the head, the bar at the bottom, the note, the pictures redone before
showing, the choices with their draft, and what was sent once it is sent. */

import { ask, bare, bySubject, h, icon, isChange, reasonChips } from './kit.js';
import { Screen } from './motion.js';
import { languageOf, textsFor } from './texts.js';
import { readState, Sync } from './sync.js';
import { openBig } from './big.js';
import { buildChoose } from './choose.js';
import { buildExplore } from './explore.js';
import { buildVerdict } from './verdict.js';
import { seriesText } from './soundcard.js';

const BUILDERS = { choose: buildChoose, explore: buildExplore, verdict: buildVerdict };

const EMPTY = { choices: {}, approved: {}, reasons: {}, marks: {}, flags: {}, notes: {}, note: '', step: 1, change: '' };

/** What can be said of a change: the combination that drew the pictures shown beside the approved ones holds or not. */
const CHANGE_ANSWERS = ['kept', 'rejected'];

/** What is kept by the id of an item. They inherit nothing, so that an item called "constructor" is not found in them before it is put there. */
const BY_ITEM = ['choices', 'approved', 'reasons', 'marks', 'flags', 'notes'];

/** The choices of the person, every change saved. Everything on the page reads them from here. */
class Choices {
  constructor(draft, onChange) {
    this.load(draft);
    this.onChange = onChange;
  }

  load(draft) {
    Object.assign(this, JSON.parse(JSON.stringify(EMPTY)));
    for (const name of Object.keys(EMPTY)) if (draft && draft[name] !== undefined) this[name] = draft[name];
    for (const name of BY_ITEM) this[name] = bare(this[name]);
    if (!CHANGE_ANSWERS.includes(this.change)) this.change = '';
  }

  asDraft() {
    return Object.fromEntries(Object.keys(EMPTY).map((name) => [name, this[name]]));
  }

  get(id) { return this.choices[id] || null; }

  set(id, value) {
    if (value) this.choices[id] = value; else delete this.choices[id];
    if (value !== 'reject') delete this.reasons[id];
    if (value !== 'almost') delete this.marks[id];
    if (value !== 'like') delete this.approved[id];
    this.onChange();
  }

  setReasons(id, chosen) {
    if (chosen.length) this.reasons[id] = [...chosen]; else delete this.reasons[id];
    this.onChange();
  }

  setMarks(id, marks) {
    this.marks[id] = marks;
    this.onChange();
  }

  flagsOf(id) { return this.flags[id] || {}; }

  setFlag(id, frame, note) {
    const flags = { ...this.flagsOf(id) };
    if (note === undefined) delete flags[frame]; else flags[frame] = note;
    if (Object.keys(flags).length) this.flags[id] = flags; else delete this.flags[id];
    this.onChange();
  }

  setNote(id, text) {
    if (text.trim()) this.notes[id] = text; else delete this.notes[id];
    this.onChange();
  }

  setChange(value) {
    this.change = CHANGE_ANSWERS.includes(value) && this.change !== value ? value : '';
    this.onChange();
  }

  clear() {
    this.load(null);
    this.onChange();
  }
}

/** What is sent: one entry for every item something was said about, and the note. */
function answersOf(page) {
  const { choices, items } = page;
  const entries = [];
  for (const { id } of items) {
    const entry = { id };
    const choice = choices.get(id);
    if (choice) entry.choice = choice === 'approve' ? 'like' : choice;
    if (choice === 'approve' || (choice === 'like' && choices.approved[id] && page.approving)) entry.approved = true;
    if (choice === 'reject' && choices.reasons[id]) entry.reasons = choices.reasons[id];
    if (choice === 'almost' && choices.marks[id]) entry.almost = choices.marks[id];
    const flags = Object.entries(choices.flagsOf(id)).map(([frame, note]) => ({ frame: Number(frame), ...(note ? { note } : {}) }));
    if (flags.length) entry.frames = flags.sort((one, other) => one.frame - other.frame);
    if ((choices.notes[id] || '').trim()) entry.note = choices.notes[id].trim();
    if (Object.keys(entry).length > 1) entries.push(entry);
  }
  const answers = { round: page.data.round.round, kind: page.data.round.kind, items: entries };
  if (choices.note.trim()) answers.note = choices.note.trim();
  if (choices.change && !page.data.decided && items.some(isChange)) answers.change = choices.change;
  return answers;
}

/** Once, at the top, when the round has sounds: whether they are played from copies at one loudness or as they are. */
function levelNote(page) {
  const { words, data } = page;
  if (!page.items.some((item) => item.type === 'audio')) return '';
  const sounds = data.sounds || {};
  // Three cases, each said as it is: copies at one loudness; no audio environment on this machine; the environment is there and the program failed.
  const said = sounds.ready ? words.levelNote(sounds.target) : sounds.environment === true ? words.levelFailed(sounds.why || '') : words.noLevelNote;
  return h('p', { class: 'levelnote' + (sounds.ready ? '' : ' own') }, icon('sound'), said);
}

function head(page) {
  const { words, data } = page;
  const { round } = data;
  const source = round.source || {};
  const origins = round.items.map((item) => item.origin || {});
  const all = (name) => [...new Set(origins.flatMap((origin) => origin[name] || []))];
  const rows = [
    [words.label, [round.round, round.label].filter(Boolean).join(' · ')],
    [words.family, round.family],
    [words.made, new Date(round.created).toLocaleString(page.language)],
    [words.source, source.path],
    [words.command, (source.run || []).join(' ')],
    [words.commit, (source.commit || '').slice(0, 12)],
    [words.uncommitted, (round.uncommitted || []).join(', ')],
    [words.models, all('models').join(', ')],
    [words.prompt, all('prompt').slice(0, 1).join('')],
    [words.comfyui, all('comfyui').join(', ')],
  ].filter(([, value]) => value);
  const how = { choose: words.leadChoose, explore: words.leadExplore, verdict: words.leadVerdict }[round.kind]; // what a touch does is said even under a lead of its own
  return h('header', {},
    h('p', { class: 'kline' }, ['KeepCool', data.project, round.round].filter(Boolean).join(' · ')),
    h('h1', {}, data.title),
    h('p', { class: 'lead' }, data.lead || how),
    data.lead ? h('p', { class: 'mut small how' }, how) : '',
    levelNote(page),
    (round.uncommitted || []).length ? h('p', { class: 'uncommitted' }, icon('warn'), words.uncommittedLine) : '',
    h('details', { class: 'det' }, h('summary', {}, words.roundDetails),
      h('dl', {}, rows.map(([name, value]) => [h('dt', {}, name), h('dd', {}, value)])),
      h('button', { class: 'linkbtn', type: 'button', onclick: async () => {
        if (await ask(words.resetAsk, { yes: words.resetYes, no: words.cancel })) { page.choices.clear(); page.rebuild(); }
      } }, words.reset)));
}

/** The versions that were redone before the person saw them: closed, never gone. */
export function redoneSection(page) {
  const list = page.data.redone || [];
  if (!list.length) return '';
  return h('details', { class: 'dis' }, h('summary', {}, page.words.redone(list.length)),
    h('div', { class: 'redone' }, list.map((entry) => {
      const screen = new Screen({ ...entry, full: entry.title || entry.subject });
      screen.fit(96, 132);
      return h('div', { class: 'rif' }, h('div', { class: 'th' }, screen.element),
        h('div', {}, h('b', {}, entry.title || entry.subject), h('span', {}, entry.why), entry.how ? h('span', { class: 'mut' }, entry.how) : ''));
    })));
}

/** Once for the round, if it holds pictures drawn again next to approved ones: does the new combination (model files, workflow, ComfyUI) hold? */
export function changeSection(page) {
  const { words, choices } = page;
  const shown = page.items.filter(isChange);
  if (!shown.length) return '';
  const parts = [...new Set(shown.flatMap((item) => item.origin.compare.changed || []))].map((part) => (words.changeParts || {})[part]).filter(Boolean);
  const { decided } = page.data;  // decided in an earlier round (this one was made from it): the pairs show, the question is not asked again
  if (decided) {
    return h('section', { class: 'chg decided', 'aria-label': words.changeAsk },
      h('h2', {}, words.changeAsk), h('p', {}, words.changeDecided(decided.decision, decided.round, decided.decided.slice(0, 10))));
  }
  const buttons = new Map();
  const paint = () => {
    for (const [value, button] of buttons) button.setAttribute('aria-pressed', String(choices.change === value));
    why.textContent = choices.change === 'kept' ? words.changeKeptWhy : choices.change === 'rejected' ? words.changeRejectedWhy : '';
  };
  const answer = (value, label) => {
    const button = h('button', { class: 'btn', type: 'button', 'aria-pressed': 'false', onclick: () => { choices.setChange(value); paint(); } }, label);
    buttons.set(value, button);
    return button;
  };
  const why = h('p', { class: 'mut small', role: 'status' });
  const section = h('section', { class: 'chg', 'aria-label': words.changeAsk },
    h('h2', {}, words.changeAsk), h('p', {}, words.changeLead(parts)),
    h('div', { class: 'row' }, answer('kept', words.changeYes), answer('rejected', words.changeNo)), why);
  paint();
  return section;
}

export function noteField(page) {
  const { words, choices } = page;
  const field = h('textarea', { id: 'note', placeholder: words.noteHint, oninput: () => { choices.note = field.value; page.saved(); } });
  field.value = choices.note;
  return [h('label', { class: 'fl', for: 'note' }, words.note), field];
}

/** For what was corrected, or drawn again after a change: what had been asked, or what the pair is, and the way to see it before and after. */
export function correctedPart(page, item, items) {
  if (!item.before) return '';
  const asked = (item.before.almost || {}).text;
  const said = isChange(item) ? page.words.changeLine : asked ? `${page.words.asked}: ${asked}` : '';
  return h('button', { class: 'cmp', type: 'button', onclick: () => page.big(item, { items, tab: 'compare' }) }, icon('pencil'),
    h('span', {}, h('b', {}, page.words.compare), said));
}

/** The automatic checks that did not pass on an item. */
export const checksOf = (page, id) => (page.data.checks || {})[id] || [];

function bar(page) {
  const { words } = page;
  page.count = h('div', { class: 'bar-count', 'aria-live': 'polite' });
  page.status = h('div', { class: 'bar-status', role: 'status' });
  page.actions = h('div', { class: 'bar-actions' });
  page.onStatus = (what) => {
    page.status.textContent = what === 'saving' ? '' : words[what];
    page.status.classList.toggle('bad', what === 'notSaved');
  };
  return h('footer', { class: 'bar' }, h('div', { class: 'bar-in' }, h('div', { class: 'bar-text' }, page.count, page.status), page.actions));
}

/** Sends, after a question: there is no way back from it. */
async function send(page) {
  const { words } = page;
  const answers = JSON.parse(JSON.stringify(answersOf(page)));  // what the question describes is what is sent
  const before = page.newer;
  if (!await ask(words.sendAsk, { lines: [page.count.textContent], yes: words.send, no: words.cancel }) || page.newer !== before) return;
  for (const button of page.actions.querySelectorAll('button')) button.disabled = true;
  const done = await page.sync.submit(answers);
  if (done === true) return;
  page.refresh();
  ask(words.sendFailed, { lines: [typeof done === 'string' ? done : ''], yes: words.ok });
}

/** After the sending: what was sent, and nothing else to do. */
function sentView(page, state, here) {
  const { words, items } = page;
  const answers = state.answers || { items: [] };
  const byId = new Map(items.map((item) => [item.id, item]));
  const groups = { approved: [], like: [], almost: [], reject: [], none: [] };
  for (const entry of answers.items || []) if (byId.has(entry.id)) groups[entry.approved ? 'approved' : entry.choice || 'none'].push(entry);
  const chips = new Map(page.chips.map(({ code, name }) => [code, name]));
  const sections = Object.entries(groups).filter(([, list]) => list.length).map(([name, list]) => h('section', { class: 'subj', 'data-group': name },
    h('header', {}, h('h2', {}, words.groups[name]), h('small', {}, String(list.length))),
    h('div', { class: 'sentgrid' }, list.map((entry) => {
      const item = byId.get(entry.id);
      const screen = new Screen(item);
      screen.fit(96, 96);
      const said = [...(entry.reasons || (entry.almost && entry.almost.reasons) || []).map((code) => chips.get(code) || code), entry.almost && entry.almost.text, entry.note,
        ...(entry.frames || []).map((frame) => words.frameMarked(frame.frame + 1) + (frame.note ? `: ${frame.note}` : ''))].filter(Boolean);
      return h('div', { class: 'rif' }, h('div', { class: 'th' }, item.type === 'audio' ? icon('sound') : screen.element),
        h('div', {}, h('b', {}, item.full), said.map((line) => h('span', { class: 'mut' }, line))));
    }))));
  const note = answers.note ? [h('h2', { class: 'fl' }, words.note), h('p', { class: 'quote' }, answers.note)] : [];
  const change = answers.change === 'kept' ? words.changeSentKept : answers.change === 'rejected' ? words.changeSentRejected : '';
  return h('div', { class: 'page' },
    h('header', {}, h('p', { class: 'kline' }, ['KeepCool', page.data.project, page.data.round.round].filter(Boolean).join(' · ')), h('h1', {}, page.data.title)),
    h('div', { class: 'sentbanner', role: 'status' }, h('b', {}, words.sentTitle + '.'), ' ', here ? words.sentLead : words.sentOther),
    change ? h('p', { class: 'sentchange' }, h('b', {}, change)) : '',
    sections.length ? sections : h('p', { class: 'empty' }, note.length || change ? words.noChoices : words.nothingSent), note);
}

function messageView(title, lead, words) {
  return h('div', { class: 'page' }, h('h1', {}, title), h('p', { class: 'lead' }, lead),
    h('button', { class: 'btn', type: 'button', onclick: () => location.reload() }, words.reload));
}

async function start() {
  let data, state;
  try {
    [data, state] = await Promise.all([fetch('data.json', { cache: 'no-store' }).then((response) => response.json()), readState()]);
  } catch (unreachable) {
    const words = textsFor(navigator.language);
    document.body.replaceChildren(messageView('KeepCool', words.noServer, words));
    return;
  }
  const language = languageOf(data.language);  // the one the words were found in, which is also the one the dates are written in
  const words = textsFor(language);
  document.documentElement.lang = language;
  document.title = `${data.title} · KeepCool`;
  data.places = bare(data.places);  // by the id of an item, like the choices
  data.checks = bare(data.checks);
  const sounds = bare((data.sounds || {}).items);  // what was made of each sound: its measures and its copy at the common loudness
  for (const item of data.round.items) {
    if (item.type !== 'audio') continue;
    const made = sounds[item.id] || {};
    if (made.copy && made.copy.file) item.listening = made.copy;
    if (made.measures) item.measures = made.measures;
    const was = item.before && item.before.file ? sounds[`${item.id}-before`] : null;  // the sound it replaced, at the same loudness too
    if (was && was.copy && was.copy.file) item.before.listening = was.copy;
  }
  data.earlier = bare(data.earlier);  // how many sounds of a series are approved already, in the round that this one corrects
  const subjects = bySubject(data.round.items, words);
  const page = { data, words, language, subjects, items: data.round.items, chips: reasonChips(data, words), approving: false, newer: 0 };

  const showClosed = (closed, here) => {
    for (const layer of document.querySelectorAll('.ov,.scrim')) layer.remove();
    document.body.classList.remove('lock');
    if (closed.state === 'sent') document.body.replaceChildren(sentView(page, closed, here));
    else document.body.replaceChildren(messageView(words[`${closed.state}Title`], words[`${closed.state}Lead`], words));
    window.scrollTo(0, 0);
  };
  if (state.state !== 'open') { showClosed(state, false); return; }

  const footer = bar(page);
  page.sync = new Sync(state, {
    onStatus: page.onStatus,
    onClosed: showClosed,
    onNewer: (draft) => {
      page.newer += 1;
      document.querySelector('.scrim button:not(.primary)')?.click();  // a question about the choices that are gone is closed
      const drawing = page.view ? page.view.close() : null;  // so is the large view, as if it had been closed by hand: a drawing under way with marks comes back
      page.choices.load(draft);
      page.rebuild();
      if (drawing) { page.choices.setMarks(drawing.id, drawing.marks); page.choices.set(drawing.id, 'almost'); }
    },
  });
  page.choices = new Choices(page.sync.draft, () => { page.saved(); page.refresh(); });
  page.sequences = [];
  page.saved = () => page.sync.save(page.choices.asDraft());
  /** A sound of a recipe that asks for a series: how many of its subject are approved together (0 for anything else). */
  page.seriesOf = (item) => (item.type === 'audio' && item.sound && Number.isInteger(item.sound.series) && item.sound.series >= 2 ? item.sound.series : 0);
  page.approvedIn = (item) => (data.earlier[item.subject] || 0) + page.items.filter((other) => other.subject === item.subject
    && (page.choices.get(other.id) === 'approve' || (page.choices.get(other.id) === 'like' && page.choices.approved[other.id]))).length;
  /** Whether another sound of this subject can be approved: not more than the series asks for. */
  page.seriesRoom = (item) => { const size = page.seriesOf(item); return !size || page.approvedIn(item) < size; };
  page.seriesLine = (item) => { const size = page.seriesOf(item); return size ? seriesText(words, size, page.approvedIn(item)) : ''; };
  /** Says why a sound cannot be approved: a series is approved together, and its places are taken. */
  page.seriesFull = (item) => ask(words.seriesFull(page.seriesOf(item)), { yes: words.ok });
  /** A voice that is not part of a series: its candidates are alternatives, and one is approved for each subject. */
  page.oneVoice = (item) => item.type === 'audio' && Boolean(item.sound) && item.sound.genre === 'voice' && !page.seriesOf(item);
  page.isApproved = (id) => page.choices.get(id) === 'approve' || (page.choices.get(id) === 'like' && Boolean(page.choices.approved[id]));
  /** Approving a candidate of a voice takes the approval away from the other candidates of its subject, like a radio button. True if one was taken away. */
  page.unapproveOthers = (item) => {
    if (!page.oneVoice(item)) return false;
    let taken = false;
    for (const other of page.items) {
      if (other.id === item.id || other.subject !== item.subject || !page.oneVoice(other) || !page.isApproved(other.id)) continue;
      if (page.choices.get(other.id) === 'approve') page.choices.set(other.id, null);
      else delete page.choices.approved[other.id];
      taken = true;
    }
    return taken;
  };
  page.send = () => send(page);
  page.big = (item, options = {}) => {
    const view = openBig({
      items: options.items || [item], index: options.items ? options.items.indexOf(item) : 0, frame: options.frame, draw: options.draw, tab: options.tab,
      page: {
        words, chips: page.chips, places: data.places, verdicts: page.verdicts, checks: (id) => checksOf(page, id), seriesRoom: (item) => page.seriesRoom(item), seriesFull: (item) => page.seriesFull(item), unapproveOthers: (item) => page.unapproveOthers(item),
        get: (id) => page.choices.get(id), set: (id, value) => page.choices.set(id, value),
        reasons: (id) => page.choices.reasons[id] || [], setReasons: (id, chosen) => page.choices.setReasons(id, chosen),
        marks: (id) => page.choices.marks[id], setMarks: (id, marks) => page.choices.setMarks(id, marks),
        flags: (id) => page.choices.flagsOf(id), setFlag: (id, frame, note) => page.choices.setFlag(id, frame, note),
        onClose: (...closed) => { if (page.view === view) page.view = null; if (options.onClose) options.onClose(...closed); },
      },
    });
    page.view = view;
    return view;
  };
  page.rebuild = () => {
    const top = window.scrollY;
    const main = h('main', { class: 'work' });
    document.body.replaceChildren(h('div', { class: 'page' }, head(page), main), footer);
    BUILDERS[data.round.kind](page, main);
    page.refresh();
    window.scrollTo(0, top);
  };
  page.rebuild();
}

start();
