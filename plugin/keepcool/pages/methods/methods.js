/* The page where the methods that make a picture small are compared, and one is chosen.

What is shown is in data.json: one row for each picture, with the original and a cell for each method, which is the picture it made
or the reason it refused. Touching a picture chooses the method that made it. What is sent says only what was decided: a method, for
a family or for the whole style, or that none is good, and the note. */

import { ask, bare, h, icon, longPress, readable } from './kit.js';
import { openBig } from './big.js';
import { Screen } from './motion.js';
import { PlaceScreen } from './place.js';
import { readState, Sync } from './sync.js';
import { languageOf, textsFor } from './texts.js';

const MOST = 2000;

const listOf = (value) => (Array.isArray(value) ? value : []);
const textOf = (value) => (typeof value === 'string' ? value : '');

/** The draft of a page, which may come from an earlier page of the same comparison: whatever does not fit this page is dropped. */
function readDraft(draft, data, views) {
  const state = { method: null, note: '', view: 'big' };
  if (!draft || typeof draft !== 'object') return state;
  if (typeof draft.method === 'string' && data.methods.some((one) => one.name === draft.method)) state.method = draft.method;
  if (views.includes(draft.view)) state.view = draft.view;
  state.note = textOf(draft.note).slice(0, MOST);
  return state;
}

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
  const language = languageOf(data.language);
  const words = textsFor(language);
  document.documentElement.lang = language;
  document.title = (data.title === 'Which method of reduction?' ? words.methodsTitle : data.title) + ' · KeepCool';
  document.body.classList.add('methods-page');

  const nameOf = (method) => (Object.hasOwn(words.methodNames, method) ? words.methodNames[method] : readable(method));
  const whatOf = (method) => (Object.hasOwn(words.methodWhat, method) ? words.methodWhat[method] : (data.methods.find((one) => one.name === method) || {}).description || '');
  const subjects = listOf(data.subjects);
  const total = subjects.length;
  /** The name of a subject and, when the page has more than one picture of it, which one this is. */
  const which = (subject) => {
    const same = subjects.filter((one) => one.name === subject.name);
    if (same.length < 2) return '';
    return Number.isInteger(subject.seed) ? words.seed(subject.seed) : words.try(same.indexOf(subject) + 1);
  };
  const titleOf = (subject) => [readable(subject.name), which(subject)].filter(Boolean).join(' · ');
  const views = data.place ? ['big', 'real', 'place'] : ['big', 'real'];
  const scopeText = (scope) => (scope === 'family' ? words.scopeOfFamily(data.family) : words.scopeOfStyle(data.style));
  const kline = ['KeepCool', data.project, words.styleOf(data.style), data.family ? words.familyOf(data.family) : ''].filter(Boolean).join(' · ');

  const head = (sent) => h('header', {}, h('p', { class: 'kline' }, kline), h('h1', {}, sent ? words.sentTitle : data.title === 'Which method of reduction?' ? words.methodsTitle : data.title),
    sent ? '' : h('p', { class: 'lead' }, data.lead || (data.size ? words.methodsLeadSize(data.size) : words.methodsLead)));

  // After the page is closed: what was sent, or why nothing can be

  const sentView = (answers, here) => {
    const chose = answers.decision === 'choose';
    document.body.replaceChildren(h('div', { class: 'page' }, head(true),
      h('div', { class: 'sentbanner', role: 'status' }, chose ? [words.sentChosen, ' ', h('b', {}, nameOf(answers.method)), ' ', scopeText(answers.scope), '.'] : words.sentNone),
      here ? '' : h('p', { class: 'mut' }, words.sentOther),
      h('p', { class: 'lead' }, chose ? (data.again === true ? words.sentChosenLead : words.sentChosenKeptLead) : words.sentNoneLead),
      answers.note ? [h('h2', { class: 'fl' }, words.methodsNote), h('p', { class: 'quote' }, answers.note)] : ''));
  };

  let asking = null;
  const staleAsk = () => {
    if (asking) { asking.stale = true; document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })); }
  };
  const closed = (now, here) => {
    staleAsk();
    for (const layer of document.querySelectorAll('.ov,.scrim')) layer.remove();
    document.body.classList.remove('lock');
    if (now.state === 'sent') sentView(now.answers || {}, here);
    else message(words[now.state + 'Title'], words[now.state + 'Lead'], words);
    window.scrollTo(0, 0);
  };
  if (first.state !== 'open') { closed(first, false); return; }

  // While it is open

  let state = readDraft(null, data, views);
  const count = h('div', { class: 'bar-count', 'aria-live': 'polite' });
  const status = h('div', { class: 'bar-status', role: 'status' });
  const noneButton = h('button', { class: 'btn', type: 'button', id: 'none', onclick: () => noneIsGood() }, words.noneGood);
  const goButton = h('button', { class: 'btn primary', type: 'button', id: 'go', onclick: () => useMethod() }, words.useMethod);
  const footer = h('footer', { class: 'bar' }, h('div', { class: 'bar-in' }, h('div', { class: 'bar-text' }, count, status), h('div', { class: 'bar-actions' }, noneButton, goButton)));
  let big = null;
  const sync = new Sync(first, {
    onStatus: (what) => { status.textContent = what === 'saving' ? '' : words[what]; status.classList.toggle('bad', what === 'notSaved'); },
    onClosed: closed,
    onNewer: (draft) => {
      state = readDraft(draft, data, views);
      staleAsk();
      if (big) big.close();
      note.value = state.note;
      paint();
    },
  });
  state = readDraft(sync.draft, data, views);
  const changed = () => { sync.save(state); refresh(); };

  // The pictures: every cell that holds one is an item the large view can go through

  const items = new Map();
  const places = bare();
  for (const subject of subjects) {
    for (const cell of subject.cells) {
      if (!cell.file) continue;
      const id = subject.id + '/' + cell.method;
      items.set(id, { id, method: cell.method, subject, cell, name: titleOf(subject), variant: nameOf(cell.method), full: titleOf(subject) + ' · ' + nameOf(cell.method), type: 'image', file: cell.file });
      if (data.place) places[id] = data.place;
    }
  }
  const everyItem = [...items.values()];
  const madeBy = (method) => subjects.filter((subject) => subject.cells.some((cell) => cell.method === method && cell.file)).length;

  const choose = (method) => {
    state.method = state.method === method ? null : method;
    changed();
  };

  const bigPage = {
    words, chips: [], places, verdicts: [{ value: 'pick', label: words.pickMethod, icon: 'check' }],
    get: (id) => (state.method === items.get(id).method ? 'pick' : null),
    set: (id, value) => {
      const { method } = items.get(id);
      if (value) state.method = method; else if (state.method === method) state.method = null;
      changed();
    },
    reasons: () => [], setReasons() {}, marks: () => undefined, setMarks() {}, flags: () => ({}), setFlag() {},
    onClose: () => { big = null; },
  };
  const enlarge = (item) => { if (!big) big = openBig({ items: everyItem, index: everyItem.indexOf(item), page: bigPage }); };

  // The grid

  const main = h('main', { id: 'panel', role: 'tabpanel', 'aria-label': words.tabs[state.view] });
  let screens = [];

  const numbersOf = ({ w, h: high, c }) => (w ? words.cellNumbers(w, high, c) : '');

  const originalCell = (subject) => {
    const size = h('span', {});
    const picture = h('img', { class: 'gr', src: subject.original, alt: titleOf(subject) + ' · ' + words.original });
    picture.addEventListener('load', () => { size.textContent = picture.naturalWidth + ' × ' + picture.naturalHeight; });
    return h('div', { class: 'mt orig' }, h('div', { class: 'pic' }, picture), h('div', { class: 'cap' }, h('b', {}, words.original), size));
  };

  const refusedCell = (cell) => h('div', { class: 'mt no', 'data-m': cell.method },
    h('div', { class: 'pic' }, h('span', {}, words.whyRefused(cell.refused))), h('div', { class: 'cap' }, h('b', {}, nameOf(cell.method))));

  const madeCell = (subject, cell) => {
    const item = items.get(subject.id + '/' + cell.method);
    const screen = state.view === 'place' ? new PlaceScreen(item, data.place) : new Screen(item, '');
    const numbers = numbersOf(cell);
    const label = words.cellLabel(titleOf(subject), nameOf(cell.method), numbers);
    const pic = h('button', { class: 'pic', type: 'button', 'aria-pressed': 'false', 'aria-label': label, 'data-pick': cell.method, onclick: () => choose(cell.method) },
      screen.element, h('span', { class: 'vb' }, icon('check')));
    longPress(pic, () => enlarge(item));
    screens.push({ screen, pic });
    const expand = h('button', { class: 'exp', type: 'button', 'aria-label': words.enlargeCell(titleOf(subject), nameOf(cell.method)), onclick: () => enlarge(item) }, h('span', {}, icon('expand')));
    return h('div', { class: 'mt', 'data-m': cell.method }, pic, expand, h('div', { class: 'cap' }, h('b', {}, nameOf(cell.method)), h('span', {}, numbers)));
  };

  const fit = () => {
    for (const { screen, pic } of screens) {
      const room = Math.max(8, pic.clientWidth - 20);
      if (state.view === 'big') screen.fit(room, room);
      else if (state.view === 'real') screen.fit(100000, 100000, 1);
      else screen.fit(room, room);
    }
  };
  let fitting = 0;
  window.addEventListener('resize', () => { cancelAnimationFrame(fitting); fitting = requestAnimationFrame(fit); });

  function paint() {
    screens = [];
    main.setAttribute('aria-label', words.tabs[state.view]);
    main.dataset.view = state.view;
    main.replaceChildren(...subjects.map((subject) => h('section', { class: 'subj', 'aria-label': titleOf(subject) }, h('header', {}, h('h2', {}, readable(subject.name)), which(subject) ? h('small', {}, which(subject)) : ''),
      h('div', { class: 'mgrid' }, originalCell(subject), subject.cells.map((cell) => (cell.file ? madeCell(subject, cell) : refusedCell(cell)))))));
    for (const button of tabs.querySelectorAll('button')) {
      button.setAttribute('aria-selected', String(button.dataset.view === state.view));
      button.tabIndex = button.dataset.view === state.view ? 0 : -1;
    }
    requestAnimationFrame(fit);
    refresh();
  }

  function refresh() {
    for (const cell of main.querySelectorAll('.mt[data-m]')) {
      const on = cell.dataset.m === state.method;
      cell.classList.toggle('sel', on && !cell.classList.contains('no'));
      const pic = cell.querySelector('.pic[data-pick]');
      if (pic) pic.setAttribute('aria-pressed', String(on));
    }
    count.textContent = state.method ? words.chosenMethod(nameOf(state.method), madeBy(state.method), total) : words.noMethod;
    goButton.disabled = !state.method;
  }

  // The tabs and the rest of the page

  const tabs = h('div', { class: 'views', role: 'tablist', 'aria-label': words.tabsLabel },
    views.map((view) => h('button', { type: 'button', role: 'tab', 'data-view': view, 'aria-controls': 'panel', 'aria-selected': 'false', onclick: () => { state.view = view; changed(); paint(); } }, words.tabs[view])));
  tabs.addEventListener('keydown', (event) => {
    const step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
    if (!step) return;
    event.preventDefault();
    state.view = views[(views.indexOf(state.view) + step + views.length) % views.length];
    changed();
    paint();
    tabs.querySelector('[aria-selected=true]').focus();
  });

  const explains = h('details', { class: 'det' }, h('summary', {}, words.methodsWhat),
    h('dl', {}, data.methods.map((one) => [h('dt', {}, nameOf(one.name)), h('dd', {}, whatOf(one.name))])));
  const skipped = Object.entries(data.skipped || {}).map(([method, why]) => h('p', { class: 'mut small' }, words.skippedNote(nameOf(method), why)));
  const notes = listOf(data.notes).filter((text) => typeof text === 'string').map((text) => h('p', { class: 'mut small note' }, words.pageNote(text)));

  const note = h('textarea', { id: 'note', maxlength: String(MOST), placeholder: words.methodsNoteHint, oninput: () => { state.note = note.value; sync.save(state); } });
  note.value = state.note;

  // Sending: what the question describes is what is sent

  const noted = () => (state.note.trim() ? { note: state.note.trim() } : {});

  async function submit(answers, mine) {
    if (sync.closed) return; // the page was sent from elsewhere: it says so, and there is nothing left to send
    if (mine.stale) { await ask(words.changedElsewhere, { yes: words.ok }); return; }
    goButton.disabled = noneButton.disabled = true;
    const done = await sync.submit(answers);
    if (done === true) return;
    refresh();
    noneButton.disabled = false;
    ask(words.sendFailed, { lines: [typeof done === 'string' ? done : ''], yes: words.ok });
  }

  async function useMethod() {
    const method = state.method;
    if (!method) return;
    const mine = { stale: false };
    asking = mine;
    let scope = data.family ? 'family' : 'style';
    const options = (data.family ? ['family', 'style'] : ['style']).map((name) => {
      const input = h('input', { type: 'radio', name: 'scope', value: name, checked: name === scope, onchange: () => { scope = name; } });
      return h('label', { class: 'opt' }, input, h('span', {}, h('b', {}, name === 'family' ? words.methodsScopeFamily(data.family) : words.methodsScopeStyle(data.style)),
        h('small', {}, name === 'family' ? words.scopeFamilyWhy : [words.scopeStyleWhy, data.family ? ' ' + words.scopeStyleAlso : ''])));
    });
    const content = h('div', { class: 'opts', role: 'radiogroup', 'aria-label': words.scopeLabel }, options);
    const yes = await ask(words.sheetTitle(nameOf(method)), { lines: [words.sheetLead], content, yes: words.send, no: words.back });
    asking = null;
    if (!yes && !mine.stale) return;
    await submit({ decision: 'choose', method, scope, ...noted() }, mine);
  }

  async function noneIsGood() {
    const mine = { stale: false };
    asking = mine;
    const yes = await ask(words.noneAsk, { lines: [state.note.trim() ? words.noneWithNote(state.note.trim()) : words.noneNoNote], yes: words.noneYes, no: words.cancel });
    asking = null;
    if (!yes && !mine.stale) return;
    await submit({ decision: 'none', ...noted() }, mine);
  }

  document.body.replaceChildren(
    h('div', { class: 'page' }, head(false), explains, skipped, notes, tabs, main, h('label', { class: 'fl', for: 'note' }, words.methodsNote), note),
    footer);
  paint();
}

start();
