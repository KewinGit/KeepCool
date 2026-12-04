/* The "explore" round: what is liked and what is not, with notes. Nothing is approved here. */

import { h, icon, longPress } from './kit.js';
import { Player, Screen } from './motion.js';
import { changeSection, checksOf, noteField, redoneSection } from './page.js';
import { sequencesOf } from './sequence.js';
import { playInARow, Sound, soundWave } from './sound.js';
import { soundDetails } from './soundcard.js';

const NEXT = { like: 'reject', reject: null };

export function buildExplore(page, main) {
  const { words, choices, subjects, items } = page;
  page.approving = false;
  page.verdicts = [
    { value: 'like', label: words.like, icon: 'heart' },
    { value: 'reject', label: words.reject, icon: 'cross' },
  ];
  const painters = [];
  const open = new Set();  // the notes opened and still empty

  /** The note on one item, closed until it is wanted or there is something in it. */
  function notePart(item) {
    const box = h('div', { class: 'snote hidden' });
    const button = h('button', { class: 'sb', type: 'button', 'data-a': 'note', 'aria-label': `${words.itemNote}: ${item.full}`, onclick: () => {
      if (open.has(item.id)) open.delete(item.id); else open.add(item.id);
      paint();
      const field = box.querySelector('input');
      if (field && open.has(item.id)) field.focus();
    } }, icon('pencil'));
    function paint() {
      const wanted = open.has(item.id) || Boolean(choices.notes[item.id]);
      button.setAttribute('aria-pressed', String(wanted));
      box.classList.toggle('hidden', !wanted);
      if (!wanted) { box.replaceChildren(); return; }
      if (box.firstChild) return;
      const field = h('input', { type: 'text', maxlength: '300', placeholder: words.itemNoteHint, 'aria-label': `${words.itemNote}: ${item.full}`, oninput: () => {
        open.add(item.id);
        choices.setNote(item.id, field.value);
      } });
      field.value = choices.notes[item.id] || '';
      box.append(field);
    }
    return { button, box, paint };
  }

  function soundCard(item, sound) {
    const toggle = (value) => () => choices.set(item.id, choices.get(item.id) === value ? null : value);
    const button = (value, shape, label) => h('button', { class: 'sb', type: 'button', 'data-a': value, 'aria-label': `${label}: ${item.full}`, onclick: toggle(value) }, icon(shape));
    const buttons = [button('like', 'heart', words.like), button('reject', 'cross', words.reject)];
    const note = notePart(item);
    const card = h('article', { class: 'snd', 'data-id': item.id, 'aria-label': item.full }, soundWave(sound, words), soundDetails(words, item, checksOf(page, item.id)),
      h('div', { class: 'sfoot' }, h('strong', {}, item.name, item.variant ? h('small', {}, item.variant) : ''), buttons, note.button), note.box);
    painters.push(() => {
      const now = choices.get(item.id);
      if (now) card.dataset.v = now; else delete card.dataset.v;
      for (const one of buttons) one.setAttribute('aria-pressed', String(one.dataset.a === now));
      note.paint();
    });
    return card;
  }

  function pictureTile(item, group) {
    const screen = new Screen(item);
    if ((item.frames || []).length > 1) {
      const player = new Player(item.frames.map(({ ms }) => ms), (i) => screen.show(i));
      new IntersectionObserver((entries) => { if (entries[entries.length - 1].isIntersecting) player.play(); else player.pause(); }, { rootMargin: '100px' }).observe(screen.element);
    }
    const badge = h('span', { class: 'vb' });
    const enlarge = () => page.big(item, { items: group });
    const pic = h('button', { class: 'pic', type: 'button', onclick: () => { const now = choices.get(item.id); choices.set(item.id, now in NEXT ? NEXT[now] : 'like'); },
      onkeydown: (event) => { if (event.key === 'Enter') { event.preventDefault(); enlarge(); } } }, screen.element, badge);
    longPress(pic, enlarge);
    const note = notePart(item);
    const checks = checksOf(page, item.id);
    const tile = h('div', { class: 'tile', 'data-id': item.id },
      h('div', { class: 'frame' }, pic, h('button', { class: 'exp', type: 'button', 'aria-label': `${words.enlarge}: ${item.full}`, onclick: enlarge }, h('span', {}, icon('expand')))),
      checks.length ? h('p', { class: 'warntxt' }, checks.map((check) => check.text).join(' · ')) : '',
      h('div', { class: 'cap' }, h('span', {}, item.variant || item.name), note.button), note.box);
    new ResizeObserver(() => screen.fit(pic.clientWidth - 16, pic.clientHeight - 16)).observe(pic);
    painters.push(() => {
      const now = choices.get(item.id);
      if (now) tile.dataset.v = now; else delete tile.dataset.v;
      badge.replaceChildren(...(now ? [icon({ like: 'heart', reject: 'cross' }[now], now === 'like')] : []));
      pic.setAttribute('aria-label', `${item.full}: ${now ? { like: words.liked, reject: words.rejected }[now] : words.nothing}`);
      note.paint();
    });
    return tile;
  }

  main.append(...sequencesOf(page).filter(Boolean));
  for (const subject of subjects) {
    const sounds = subject.items.filter((item) => item.type === 'audio').map((item) => new Sound(item));
    const pictures = subject.items.filter((item) => item.type !== 'audio');
    main.append(h('section', { class: 'subj' },
      h('header', {}, h('h2', {}, subject.title), subject.items.length > 1 ? h('small', {}, words.tries(subject.items.length)) : ''),
      sounds.length > 1 ? h('button', { class: 'btn sm allplay', type: 'button', onclick: () => playInARow(sounds) }, icon('play'), words.listenInARow) : '',
      sounds.length ? h('div', { class: 'sgrid' }, sounds.map((sound) => soundCard(sound.item, sound))) : '',
      pictures.length ? h('div', { class: 'grid' }, pictures.map((item) => pictureTile(item, pictures))) : ''));
  }
  main.append(...[changeSection(page), redoneSection(page), ...noteField(page)].filter(Boolean));

  page.refresh = () => {
    for (const paint of painters) paint();
    for (const sequence of page.sequences) sequence.paint();
    const count = (value) => items.filter((item) => choices.get(item.id) === value).length;
    const [liked, rejected] = [count('like'), count('reject')];
    page.count.textContent = words.countExplore(liked, rejected, items.length - liked - rejected);
    page.actions.replaceChildren(h('button', { class: 'btn primary', type: 'button', onclick: page.send }, words.send));
  };
}
