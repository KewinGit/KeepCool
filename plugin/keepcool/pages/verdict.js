/* The "verdict" round, in one step: each item is approved, rejected or almost right. "All good" approves the rest. */

import { ask, chipRow, h, icon } from './kit.js';
import { durationsOf, Player, Screen } from './motion.js';
import { changeSection, checksOf, correctedPart, noteField, redoneSection } from './page.js';
import { sequencesOf } from './sequence.js';
import { soundButton } from './sound.js';
import { beforePlayer, showAlmost, soundDetails } from './soundcard.js';

const BADGES = { approve: ['star', 'approved'], reject: ['cross', 'rejected'], almost: ['pencil', 'almost'] };

export function buildVerdict(page, main) {
  const { words, choices, items } = page;
  page.approving = true;
  page.verdicts = [
    { value: 'approve', label: words.approve, icon: 'star' },
    { value: 'reject', label: words.reject, icon: 'cross' },
    { value: 'almost', label: words.almost, icon: 'pencil' },
  ];
  const cards = new Map();

  function buildCard(item) {
    const badge = h('span', { class: 'stbadge' });
    const shown = item.type === 'audio' ? soundPart(item) : picturePart(item);
    const sound = item.type === 'audio';
    const toggle = (value) => () => {
      const now = choices.get(item.id) === value;
      if (value === 'approve' && !now && !page.seriesRoom(item)) { page.seriesFull(item); return; }  // a series is approved together, and its places are taken
      if (value === 'approve' && !now) page.unapproveOthers(item);  // one voice for each subject
      choices.set(item.id, now ? null : value);
    };
    const button = (name, shape, label, onclick) => h('button', { type: 'button', 'data-a': name, 'aria-pressed': 'false', 'aria-label': `${label}: ${item.full}`, onclick }, icon(shape), label);
    const acts = h('div', { class: 'acts' + (sound ? ' three' : '') },
      button('approve', 'star', words.approve, toggle('approve')), button('reject', 'cross', words.reject, toggle('reject')),
      sound ? button('almost', 'pencil', words.almost, toggle('almost')) : [button('almost', 'pencil', words.almost, () => inspect(item, true)), button('inspect', 'eye', words.inspect, () => inspect(item))]);
    const reasons = h('div', { class: 'reasonwrap hidden' });
    const note = sound ? h('div', { class: 'anotewrap hidden' }) : null;  // a sound that is almost right has a note, which is added to the words of the new one
    const checks = (sound ? [] : checksOf(page, item.id)).map((check) => h('button', { class: 'chk', type: 'button', onclick: () => { if (frames) frames.open(check.frame); } }, icon('warn'), h('span', {}, check.text)));
    const frames = item.frames && item.frames.length > 1 ? framesPart(item) : null;
    const meta = [item.frames ? words.framesMs(item.frames.length, durationsOf(item).reduce((sum, ms) => sum + ms, 0)) : '', item.frames && !item.before ? '' : item.variant].filter(Boolean).join(' · ');
    const card = h('article', { class: 'card', 'data-id': item.id, 'aria-label': item.full },
      h('div', { class: 'card-h' }, h('strong', {}, item.name), badge), meta ? h('p', { class: 'meta' }, meta) : '', shown.element,
      sound ? [soundDetails(words, item, checksOf(page, item.id)), beforePlayer(words, item), page.seriesOf(item) ? h('p', { class: 'series', role: 'status' }) : ''] : '',
      checks, correctedPart(page, item, items), acts, note || '', reasons, frames ? frames.element : '');
    cards.set(item.id, { card, badge, reasons, shown, frames, acts, note });
    return card;
  }

  function soundPart(item) {
    return { element: h('div', { class: 'play still' }, soundButton(item, words)), layout() {}, at: () => 0, pause() {}, end() {} };
  }

  /** The item twice: enlarged, and as large as it really is. What moves, moves. */
  function picturePart(item) {
    const large = new Screen(item), real = new Screen(item, '');
    const durations = durationsOf(item);
    const moves = durations.length > 1;
    const player = moves ? new Player(durations, (i) => { large.show(i); real.show(i); }) : null;
    let stopped = false;
    const toggle = () => {
      if (!moves) { inspect(item); return; }
      stopped = !stopped;
      if (stopped) player.pause(); else player.play();
      element.classList.toggle('paused', stopped);
    };
    const realFigure = h('figure', {}, real.element, h('figcaption', {}, words.realShort));
    const element = h('div', {
      class: 'play', role: 'button', tabindex: '0', 'data-paused': words.paused, 'aria-label': moves ? words.playPause(item.full) : `${words.enlarge}: ${item.full}`,
      onclick: toggle, onkeydown: (event) => { if (event.key === ' ' || event.key === 'Enter') { event.preventDefault(); toggle(); } },
    }, h('figure', {}, large.element, h('figcaption', {}, words.enlarged)), realFigure);
    const seen = moves ? new IntersectionObserver((entries) => {
      if (stopped) return;
      if (entries.some((entry) => entry.isIntersecting)) player.play(); else player.pause();
    }, { rootMargin: '100px' }) : null;
    if (seen) seen.observe(element);
    const layout = () => {
      const roomX = element.clientWidth - 24;
      // A picture as large as the card has no room next to itself: the real size is in the large view.
      const beside = real.width <= roomX / 3;
      realFigure.classList.toggle('hidden', !beside);
      real.fit(real.width, real.height, 1);
      large.fit(beside ? roomX - real.width - 14 : roomX, 320, 8);
    };
    large.ready.then(layout);
    real.ready.then(layout);
    return {
      element, layout, at: () => (player ? player.index : 0),
      pause() { if (player && !stopped) toggle(); },
      end() { if (seen) seen.disconnect(); if (player) player.pause(); },
    };
  }

  /** The frames, closed under the card. Touching one marks it. */
  function framesPart(item) {
    const box = h('div', {});
    const summary = h('summary', {});
    const element = h('details', { class: 'dis' }, summary, box);
    const paint = () => {
      const flags = choices.flagsOf(item.id);
      const marked = Object.keys(flags).map(Number).sort((one, other) => one - other);
      summary.textContent = words.frames(item.frames.length, marked.length);
      if (!element.open) return;
      if (!box.firstChild) {
        box.append(h('div', { class: 'frames' }, item.frames.map((frame, i) => {
          const still = new Screen({ ...item, file: frame.file, frames: null }, '');
          still.fit(104, 120, 4);
          return h('button', { type: 'button', class: 'fr', onclick: () => choices.setFlag(item.id, i, choices.flagsOf(item.id)[i] === undefined ? '' : undefined) },
            still.element, h('span', {}, `${i + 1} · ${frame.ms} ms`), h('span', { class: 'fl2' }, icon('flag')));
        })), h('div', { class: 'flagnotes' }));
      }
      [...box.querySelectorAll('.fr')].forEach((button, i) => {
        const on = flags[i] !== undefined;
        button.classList.toggle('flag', on);
        button.setAttribute('aria-pressed', String(on));
        button.setAttribute('aria-label', on ? words.frameMarked(i + 1) : words.frame(i + 1));
      });
      const notes = box.querySelector('.flagnotes');
      if (notes.dataset.marked === marked.join()) return;  // the same frames: a note being written is not touched
      notes.dataset.marked = marked.join();
      notes.replaceChildren(...marked.map((i) => {
        const field = h('input', { type: 'text', placeholder: words.frameNote, 'aria-label': `${words.frameMarked(i + 1)}: ${words.frameNote}`, oninput: () => choices.setFlag(item.id, i, field.value) });
        field.value = flags[i];
        return h('div', { class: 'flagnote' }, h('b', {}, words.frameMarked(i + 1)), field);
      }));
    };
    element.addEventListener('toggle', paint);
    return { element, paint, open(frame) {
      element.open = true;
      paint();
      const target = box.querySelectorAll('.fr')[frame || 0];
      if (target) target.scrollIntoView({ block: 'center' });
    } };
  }

  function inspect(item, draw) {
    const { shown } = cards.get(item.id);
    const frame = shown.at();
    shown.pause();
    page.big(item, { items, draw, frame });
  }

  async function allGood() {
    const rest = items.filter((item) => !['reject', 'almost'].includes(choices.get(item.id)));
    if (!rest.length) { ask(words.allGoodNone, { yes: words.ok }); return; }
    const checked = rest.filter((item) => checksOf(page, item.id).length).length;
    if (!await ask(words.allGoodAsk(rest.length), { lines: [checked ? words.allGoodChecked(checked) : ''], yes: words.approveAll, no: words.cancel })) return;
    let left = 0;
    let voices = 0;
    for (const item of rest) {
      if (!page.seriesRoom(item)) { left += 1; continue; }  // what a series has no place for is not approved
      if (page.oneVoice(item) && !page.isApproved(item.id) && items.some((other) => other.subject === item.subject && page.oneVoice(other) && page.isApproved(other.id))) { voices += 1; continue; }  // one voice for each subject: the first stays
      choices.choices[item.id] = 'approve';
    }
    if (left) ask(words.seriesLeft(left), { yes: words.ok });
    if (voices) ask(words.voiceLeft(voices), { yes: words.ok });
    page.saved();
    page.refresh();
  }

  page.refresh = () => {
    const counts = { approve: 0, reject: 0, almost: 0 };
    for (const item of items) {
      const { card, badge, reasons, frames, acts, note } = cards.get(item.id);
      const now = choices.get(item.id);
      if (note) {
        showAlmost(note, words, item, choices);
      }
      const line = card.querySelector('.series');
      if (line) line.textContent = page.seriesLine(item);
      if (now) { counts[now] += 1; card.dataset.v = now; } else delete card.dataset.v;
      badge.replaceChildren(...(now ? [icon(BADGES[now][0], now === 'approve'), words[BADGES[now][1]]] : []));
      for (const button of acts.querySelectorAll('button[data-a]')) button.setAttribute('aria-pressed', String(button.dataset.a === now));
      reasons.classList.toggle('hidden', now !== 'reject');
      if (now !== 'reject') reasons.replaceChildren();
      else if (!reasons.firstChild) {
        reasons.append(h('p', {}, words.why), chipRow(page.chips, [...(choices.reasons[item.id] || [])], words.reasons, (chosen) => choices.setReasons(item.id, chosen)));
      }
      if (frames) frames.paint();
    }
    for (const sequence of page.sequences) sequence.paint();
    page.count.textContent = words.countVerdict(counts.approve, counts.reject, counts.almost, items.length - counts.approve - counts.reject - counts.almost);
    page.actions.replaceChildren(h('button', { class: 'btn primary', type: 'button', onclick: page.send }, words.send));
  };

  main.append(h('button', { class: 'btn vgo', type: 'button', onclick: allGood }, words.allGood), ...sequencesOf(page),
    h('div', { class: 'cards' }, items.map(buildCard)), changeSection(page), redoneSection(page), ...noteField(page), h('p', { class: 'hint' }, words.noteApprovesNothing));
  new ResizeObserver(() => { for (const { shown } of cards.values()) shown.layout(); }).observe(main);
}
