/* The "choose" round, in two steps: first what is liked and what is not, then the approved ones among the liked. */

import { chipRow, h, icon, longPress } from './kit.js';
import { Player, Screen } from './motion.js';
import { changeSection, checksOf, correctedPart, noteField, redoneSection } from './page.js';
import { PlaceScreen } from './place.js';
import { sequencesOf } from './sequence.js';
import { soundButton } from './sound.js';
import { beforePlayer, showAlmost, soundDetails } from './soundcard.js';

/** One tap likes, two reject, three nothing. A tap on an "almost" starts again from like. */
const NEXT = { like: 'reject', reject: null };

export function buildChoose(page, main) {
  const { words, choices, subjects } = page;
  page.verdicts = [
    { value: 'like', label: words.like, icon: 'heart' },
    { value: 'reject', label: words.reject, icon: 'cross' },
    { value: 'almost', label: words.almost, icon: 'pencil' },
  ];
  const tiles = new Map();
  let openReasons = null;

  function tap(item) {
    const now = choices.get(item.id);
    const next = now in NEXT ? NEXT[now] : 'like';
    choices.set(item.id, next);
    if (next === 'reject') showReasons(item);
  }

  const group = (item) => subjects.find((subject) => subject.subject === item.subject).items;
  const enlarge = (item, draw) => page.big(item, { items: group(item), draw });

  // Step one

  /** "Almost" on a sound is not a drawing: it is a note, and the sound is made again with a new seed and those words. */
  function almostButton(item) {
    return h('button', { class: 'pen', type: 'button', 'data-a': 'almost', 'aria-pressed': 'false', 'aria-label': `${words.almost}: ${item.full}`,
      onclick: () => choices.set(item.id, choices.get(item.id) === 'almost' ? null : 'almost') }, icon('pencil'), h('span', {}, words.almost));
  }

  function buildTile(item) {
    const picture = pictureOf(item);
    const badge = h('span', { class: 'vb' });
    const reasonMark = h('span', { class: 'rmark' });
    const pic = h('button', {
      class: 'pic', type: 'button', onclick: () => tap(item),
      onkeydown: (event) => { if (event.key === 'Enter') { event.preventDefault(); enlarge(item); } },
    }, picture.element, badge, reasonMark);
    longPress(pic, () => enlarge(item));
    const frame = h('div', { class: 'frame' }, pic, picture.over || '',
      item.type === 'audio' ? '' : h('button', { class: 'exp', type: 'button', 'aria-label': `${words.enlarge}: ${item.full}`, onclick: () => enlarge(item) }, h('span', {}, icon('expand'))));
    const children = [frame];
    const checks = checksOf(page, item.id);
    if (checks.length && item.type !== 'audio') {  // the marks of a sound are in its details, with their numbers
      const text = h('p', { class: 'warntxt', hidden: true }, checks.map((check) => check.text).join(' · '));
      const button = h('button', { class: 'warnb', type: 'button', 'aria-label': words.checkFailed, 'aria-expanded': 'false', onclick: () => {
        text.hidden = !text.hidden;
        button.setAttribute('aria-expanded', String(!text.hidden));
      } }, h('span', {}, icon('warn')));
      frame.append(button);
      children.push(text);
    }
    children.push(h('div', { class: 'cap' }, h('span', {}, item.variant || item.name),
      item.type === 'audio' ? almostButton(item) : h('button', { class: 'pen', type: 'button', 'aria-label': `${words.almostDraw}: ${item.full}`, onclick: () => enlarge(item, true) }, icon('pencil'))));
    let note = null;
    if (item.type === 'audio') {
      children.push(soundDetails(words, item, checks), beforePlayer(words, item));
      note = h('div', { class: 'anotewrap hidden' });
      children.push(note);
    }
    children.push(correctedPart(page, item, group(item)));
    const tile = h('div', { class: 'tile' + (item.type === 'audio' ? ' sndtile' : ''), 'data-id': item.id }, children);
    tiles.set(item.id, { tile, pic, badge, reasonMark, picture, note });
    return tile;
  }

  const first = h('section', {}, sequencesOf(page));
  const grids = new Map();
  for (const subject of subjects) {
    const grid = h('div', { class: 'grid' }, subject.items.map(buildTile));
    grids.set(subject.subject, grid);
    const size = page.seriesOf(subject.items[0]);
    first.append(h('section', { class: 'subj' }, h('header', {}, h('h2', {}, subject.title), subject.items.length > 1 ? h('small', {}, words.tries(subject.items.length)) : ''),
      size ? h('p', { class: 'series mut small' }, words.seriesOf(size)) : '', grid));
  }
  first.append(changeSection(page), redoneSection(page), ...noteField(page));

  function showReasons(item) {
    hideReasons();
    const panel = h('div', { class: 'reasons', role: 'group', 'aria-label': words.reasons },
      h('p', {}, words.whyReject(item.full)),
      chipRow(page.chips, [...(choices.reasons[item.id] || [])], words.reasons, (chosen) => choices.setReasons(item.id, chosen)),
      h('button', { class: 'linkbtn', type: 'button', onclick: hideReasons }, words.close));
    openReasons = { item, panel };
    placeReasons();
  }
  /**
   * Puts the open panel under the row of its picture. The same panel is moved, and only when its row changed: opening it makes the page taller, which the
   * observer of the size below sees a frame later, and a panel built again there would take the place of the one just shown, with what has the focus in it.
   */
  function placeReasons() {
    const { item, panel } = openReasons;
    const grid = grids.get(item.subject);
    const all = [...grid.querySelectorAll('.tile')];
    const columns = getComputedStyle(grid).gridTemplateColumns.split(' ').length;
    const place = all.indexOf(tiles.get(item.id).tile);
    const before = all[place - (place % columns) + columns] || null;
    if (panel.parentNode === grid && panel.nextSibling === before) return;
    grid.insertBefore(panel, before);
    panel.scrollIntoView({ block: 'nearest' }); // the row of the picture may be behind the bar
  }
  function hideReasons() {
    if (openReasons) openReasons.panel.remove();
    openReasons = null;
  }
  main.addEventListener('click', (event) => {
    if (openReasons && !openReasons.panel.contains(event.target) && !event.target.closest('.pic')) hideReasons();
  }, true);

  // Step two

  const second = h('section', {});
  let pickers = [];
  let series = [];  // the lines that say how many of a series are chosen

  function buildSecond() {
    for (const picker of pickers) picker.picture.end();
    pickers = [];
    second.replaceChildren(h('h2', {}, words.pickTitle), h('p', { class: 'mut' }, words.pickHint));
    series = [];
    for (const subject of subjects) {
      const liked = subject.items.filter((item) => choices.get(item.id) === 'like');
      const size = page.seriesOf(subject.items[0]);
      const line = size ? h('p', { class: 'series', role: 'status' }) : '';
      if (size) series.push({ line, item: subject.items[0] });
      second.append(h('section', { class: 'subj' },
        h('header', {}, h('h2', {}, subject.title), liked.length ? h('small', {}, words.likedCount(liked.length)) : ''), line,
        liked.length ? h('div', { class: 'grid g2' }, liked.map((item) => buildPicker(item, liked))) : h('p', { class: 'empty' }, words.pickNone)));
    }
  }

  function buildPicker(item, liked) {
    const picture = pictureOf(item);
    const badge = h('span', { class: 'vb' });
    const state = h('span', {});
    const pic = h('button', { class: 'pic wide', type: 'button', onclick: () => {
      if (choices.approved[item.id]) delete choices.approved[item.id];
      else if (page.seriesRoom(item)) { page.unapproveOthers(item); choices.approved[item.id] = true; }
      else { page.seriesFull(item); return; }  // a series is approved together, and its places are taken
      page.saved();
      page.refresh();
    } }, picture.element, badge);
    longPress(pic, () => page.big(item, { items: liked }));
    const tile = h('div', { class: 'tile' + (item.type === 'audio' ? ' sndtile' : '') },
      h('div', { class: 'frame' }, pic, picture.over || '', item.type === 'audio' ? '' : h('button', { class: 'exp', type: 'button', 'aria-label': `${words.enlarge}: ${item.full}`, onclick: () => page.big(item, { items: liked }) }, h('span', {}, icon('expand')))),
      item.type === 'audio' ? soundDetails(words, item, checksOf(page, item.id)) : '',
      h('div', { class: 'pcap' }, h('span', {}, h('b', {}, item.name), item.variant ? ` · ${item.variant}` : ''), state));
    const place = (page.data.places || {})[item.id];
    if (place) {
      const shown = moving(new PlaceScreen(item, place), PlaceScreen.framesOf(item, place));
      tile.append(h('div', { class: 'lbl' }, words.place), h('div', { class: 'strip' }, shown.element));
      pickers.push({ picture: shown, box: tile.querySelector('.strip') });
    }
    pickers.push({ picture, box: pic, paint: () => {
      const on = Boolean(choices.approved[item.id]);
      tile.classList.toggle('appr', on);
      pic.setAttribute('aria-pressed', String(on));
      pic.setAttribute('aria-label', `${item.full}: ${on ? words.approved : words.tapToApprove}`);
      badge.replaceChildren(...(on ? [icon('star', true)] : []));
      state.textContent = on ? words.approved : words.tapToApprove;
    } });
    return tile;
  }

  // Both

  /** Something to look at in a tile, and how to size it. */
  function pictureOf(item) {
    if (item.type === 'audio') {
      // The button that plays lies over the tile, not inside it: a button cannot hold another one.
      return { element: '', over: h('span', { class: 'soundin' }, soundButton(item, words)), fit() {}, end() {} };
    }
    return moving(new Screen(item), item.frames || []);
  }

  /** The same, for a screen that may have frames to play while it can be seen. */
  function moving(screen, frames) {
    if (frames.length < 2) return { element: screen.element, fit: (x, y) => screen.fit(x, y), end() {} };
    const player = new Player(frames.map(({ ms }) => ms), (i) => screen.show(i));
    const seen = new IntersectionObserver((entries) => { if (entries.some((entry) => entry.isIntersecting)) player.play(); else player.pause(); }, { rootMargin: '100px' });
    seen.observe(screen.element);
    return { element: screen.element, fit: (x, y) => screen.fit(x, y), end() { seen.disconnect(); player.pause(); } };
  }

  function layout() {
    for (const { pic, picture } of tiles.values()) picture.fit(pic.clientWidth - 16, pic.clientHeight - 16);
    for (const { picture, box } of pickers) picture.fit(box.clientWidth - 16, box.clientHeight - 16);
  }

  function go(step) {
    choices.step = step;
    page.saved();
    hideReasons();
    showStep();
    window.scrollTo(0, 0);
  }

  function showStep() {
    page.approving = choices.step === 2;
    first.classList.toggle('hidden', page.approving);
    second.classList.toggle('hidden', !page.approving);
    if (page.approving) buildSecond();
    page.refresh();
    layout();
  }

  const count = (value) => page.items.filter((item) => choices.get(item.id) === value).length;

  page.refresh = () => {
    for (const item of page.items) {
      const { tile, pic, badge, reasonMark, note } = tiles.get(item.id);
      const now = choices.get(item.id);
      if (note) {  // a sound that is almost right has a note, which is added to the words of the new one
        showAlmost(note, words, item, choices);
        tile.querySelector('[data-a=almost]').setAttribute('aria-pressed', String(now === 'almost'));
      }
      if (now) tile.dataset.v = now; else delete tile.dataset.v;
      badge.replaceChildren(...(now ? [icon({ like: 'heart', reject: 'cross', almost: 'pencil' }[now], now === 'like')] : []));
      const given = (choices.reasons[item.id] || []).length;
      reasonMark.classList.toggle('on', now === 'reject' && given > 0);
      reasonMark.textContent = words.reasonCount(given);
      pic.setAttribute('aria-label', `${item.full}: ${now ? { like: words.liked, reject: words.rejected, almost: words.almost }[now] : words.nothing}`);
    }
    if (openReasons && choices.get(openReasons.item.id) !== 'reject') hideReasons();
    for (const { paint } of pickers) if (paint) paint();
    for (const { line, item } of series) line.textContent = page.seriesLine(item);
    for (const sequence of page.sequences) sequence.paint();
    const liked = count('like');
    const button = (label, onclick, primary, disabled) => h('button', { class: 'btn' + (primary ? ' primary' : ''), type: 'button', disabled, onclick }, label);
    if (page.approving) {
      const approved = page.items.filter((item) => choices.get(item.id) === 'like' && choices.approved[item.id]).length;
      page.count.textContent = words.countApproved(approved, liked);
      page.actions.replaceChildren(button(words.back, () => go(1)), button(words.sendApproved(approved), page.send, true));
    } else {
      page.count.textContent = words.countChoose(liked, count('reject'), count('almost'));
      page.actions.replaceChildren(button(words.sendAsIs, page.send), button(words.forward, () => go(2), true, liked === 0));
    }
  };

  main.append(first, second);
  // The columns change with the width: the reasons panel goes back under its row.
  new ResizeObserver(() => { layout(); if (openReasons) placeReasons(); }).observe(main);
  if (choices.step === 2 && !count('like')) choices.step = 1;
  showStep();
}
