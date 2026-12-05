/* The large view of an item: its tabs, the buttons to judge it, the frames one by one, and the drawing of
what is almost right. It opens over the page and goes from one item to the next. */

import { chipRow, h, icon, isChange, justLongPressed } from './kit.js';
import { Player, Screen } from './motion.js';
import { PlaceScreen } from './place.js';
import { soundButton } from './sound.js';
import { almostBox, beforePlayer, soundDetails } from './soundcard.js';

/**
 * Opens the large view.
 * items: what can be gone through; index: where to start; frame: on which frame; draw: straight to the drawing; tab: which tab first.
 * page: { words, chips, places, verdicts, get, set, reasons, setReasons, marks, setMarks, flags, setFlag, onClose }
 * Returns { close() }, which closes the view and gives back the drawing that was under way, if it had marks.
 */
export function openBig({ items, index, frame = 0, draw = false, tab = 'big', page }) {
  const { words } = page;
  const opener = document.activeElement;
  const openedAt = Date.now();
  const swallow = justLongPressed();
  let at = index, drawing = draw, view = null, marks = null, tool = 'rectangle', drag = null, swipe = null;

  const title = h('strong', {});
  const under = h('small', {});
  const closeButton = h('button', { class: 'x', type: 'button', 'aria-label': words.close, onclick: close }, icon('cross'));
  const tabs = h('div', { class: 'tabs', role: 'tablist' });
  const media = h('div', { class: 'media' });
  const ink = h('canvas', { class: 'ink' });
  const back = h('button', { class: 'snav l', type: 'button', 'aria-label': words.previous, onclick: () => go(-1) }, icon('previous'));
  const on = h('button', { class: 'snav r', type: 'button', 'aria-label': words.next, onclick: () => go(1) }, icon('next'));
  const stage = h('div', { class: 'stage' }, back, media, on);
  const controls = h('div', { class: 'ctrls' });
  const verdicts = h('div', { class: 'verd' });
  const reasons = h('div', { class: 'bigreasons' });
  const foot = h('div', { class: 'bigfoot' }, verdicts, reasons);
  const drawbar = h('div', { class: 'drawbar' });
  const root = h('div', { class: 'ov big', role: 'dialog', 'aria-modal': 'true', 'aria-label': words.big },
    h('div', { class: 'big-top' }, h('div', { class: 'big-title' }, title, under), closeButton), tabs, stage, controls, foot, drawbar);

  const item = () => items[at];
  const room = () => [Math.max(60, stage.clientWidth - 24), Math.max(60, stage.clientHeight - 24)];

  function close() {
    if (view) view.end();
    document.removeEventListener('keydown', onKey, true);
    window.removeEventListener('resize', onResize);
    root.remove();
    document.body.classList.remove('lock');
    if (opener && document.contains(opener)) opener.focus();
    if (page.onClose) page.onClose(item(), frame);
  }

  /** Closes the view from outside, as the close button does. A drawing under way that has marks is given back as {id, marks}, so that it is not lost. */
  function closeNow() {
    const unfinished = drawing && marks && marks.marks.length ? { id: item().id, marks } : null;
    close();
    return unfinished;
  }

  function go(by) {
    if (drawing || items.length < 2) return;
    at = (at + by + items.length) % items.length;
    frame = 0;
    render();
  }

  /** The tabs that mean something for this item. */
  function tabsOf() {
    if (item().type === 'audio') return ['big'];
    const found = ['big'];
    if (page.places && page.places[item().id]) found.push('place');
    found.push('real');
    if (item().before) found.push('compare');
    return found;
  }

  function render() {
    if (view) view.end();
    root.classList.toggle('drawing', drawing);
    title.textContent = item().name;
    under.textContent = [item().variant, words.of(at + 1, items.length)].filter(Boolean).join(' · ');
    const there = tabsOf();
    if (!there.includes(tab) || drawing) tab = 'big';
    tabs.replaceChildren(...there.map((name) => h('button', {
      type: 'button', role: 'tab', 'aria-selected': String(name === tab), onclick: () => { tab = name; render(); },
    }, words[name])));
    tabs.classList.toggle('hidden', drawing);
    view = viewOf(tab);
    media.replaceChildren(view.element, ink);
    controls.replaceChildren(...(drawing ? [] : view.controls));
    controls.classList.toggle('hidden', drawing || !view.controls.length);
    foot.classList.toggle('hidden', drawing);
    drawbar.classList.toggle('hidden', !drawing);
    for (const button of [back, on]) button.classList.toggle('hidden', items.length < 2);
    if (drawing) { view.pause(); buildDrawing(); } else buildVerdicts();
    view.ready.then(() => { view.fit(...room()); paint(); });
    requestAnimationFrame(() => { view.fit(...room()); paint(); });
  }

  // What is shown

  function viewOf(name) {
    if (item().type === 'audio') {
      const element = h('div', { class: 'sbig' }, soundButton(item(), words), soundDetails(words, item(), page.checks ? page.checks(item().id) : []), beforePlayer(words, item()));
      return { element, controls: [], ready: Promise.resolve(), fit() {}, pause() {}, end() {}, frame: () => null };
    }
    if (name === 'place') return placeView();
    if (name === 'compare') return compareView();
    return item().frames ? motionView(name) : stillView(name);
  }

  function placeView() {
    const place = page.places[item().id];
    const screen = new PlaceScreen(item(), place);
    const frames = PlaceScreen.framesOf(item(), place);
    return frames.length > 1 ? motionView('place', screen, frames) : stillView('place', screen);
  }

  function stillView(name, screen = new Screen(item())) {
    const text = h('p', { class: 'mut small' });
    return {
      element: screen.element, controls: [text], ready: screen.ready,
      fit(x, y) {
        screen.fit(...(name === 'real' ? [screen.width, screen.height, 1] : [x, y]));
        text.textContent = name === 'place' ? words.sizePlace(screen.scale) : name === 'real' ? words.sizeReal(screen.width, screen.height) : words.sizeBig(screen.width, screen.height, screen.scale);
      },
      pause() {}, end() {}, frame: () => null,
    };
  }

  /** What a corrected item was, with what was asked of it, and what it is now. Both move, if they do. */
  function compareView() {
    const { before } = item();
    const asked = before.almost || {};
    const changed = isChange(item());  // drawn again after a change, and not corrected: the captions say so
    const old = new Screen({ ...item(), file: before.file, frames: before.frames || null });
    const fresh = new Screen(item());
    const players = [[old, before.frames], [fresh, item().frames]].filter(([, frames]) => (frames || []).length > 1)
      .map(([screen, frames]) => new Player(frames.map(({ ms }) => ms), (i) => screen.show(i)));
    const over = h('canvas', { class: 'ink' });
    const said = [asked.text, ...(asked.reasons || []).map((code) => (page.chips.find((chip) => chip.code === code) || { name: code }).name)].filter(Boolean).join(' · ');
    return {
      element: h('div', { class: 'duo' },
        h('figure', {}, h('div', { class: 'media' }, old.element, over), h('figcaption', {}, changed ? words.beforeChange : words.before)),
        h('figure', {}, h('div', { class: 'media' }, fresh.element), h('figcaption', {}, changed ? words.afterChange : words.after))),
      controls: said ? [h('p', { class: 'mut small' }, `${words.asked}: ${said}`)] : [],
      ready: Promise.all([old.ready, fresh.ready]).then(() => { for (const player of players) player.play(); }),
      fit(x, y) {
        for (const screen of [old, fresh]) screen.fit(x > y ? x / 2 - 12 : x, x > y ? y - 30 : y / 2 - 40);
        drawMarks(over, old.element, asked.marks || []);
      },
      pause() {}, end() { for (const player of players) player.pause(); }, frame: () => null,
    };
  }

  /** Frames that play, with the buttons to stop them, slow them down and go through them. */
  function motionView(name, screen = new Screen(item()), frames = item().frames) {
    const durations = frames.map(({ ms }) => ms);
    const sides = name === 'big' && durations.length > 1 ? [-1, 0, 1].map(() => new Screen(item())) : [];
    const captions = sides.map(() => h('figcaption', {}));
    const trio = h('div', { class: 'trio' }, sides.map((side, i) => h('figure', { class: i === 1 ? 'cur' : '' }, side.element, captions[i])));
    const info = h('div', { class: 'info' });
    const flag = h('button', { type: 'button', class: 'btn sm flagbtn' });
    const player = new Player(durations, (i) => {
      frame = i;
      screen.show(i);
      info.replaceChildren(h('b', {}, words.frameOf(i + 1, durations.length)), ` · ${durations[i]} ms`);
      sides.forEach((side, k) => {
        const which = (i + k - 1 + durations.length) % durations.length;
        side.show(which);
        captions[k].textContent = `${[words.before, words.now, words.after][k]} ${which + 1}`;
      });
      const marked = page.flags(item().id)[i] !== undefined;
      flag.replaceChildren(icon('flag'), marked ? words.unmarkFrame(i + 1) : words.markFrame);
      flag.setAttribute('aria-pressed', String(marked));
      if (!player.playing) paint();
    });
    player.index = frame < durations.length ? frame : 0;  // at once: a drawing begun before the frames are loaded is on this one
    flag.addEventListener('click', () => {
      page.setFlag(item().id, player.index, page.flags(item().id)[player.index] === undefined ? '' : undefined);
      player.show(player.index);
    });
    let wanted = !drawing;  // playing is what it does by itself, until somebody stops it, even before the frames are there
    const playButton = h('button', { type: 'button', class: 'btn', onclick: () => {
      wanted = !wanted;
      if (wanted) player.play(); else player.pause();
      paintPlay();
    } });
    const paintPlay = () => {
      playButton.replaceChildren(icon(wanted ? 'pause' : 'play'));
      playButton.setAttribute('aria-label', wanted ? words.pause : words.play);
      paint();
    };
    const step = (by) => () => { wanted = false; player.step(by); paintPlay(); };
    const speeds = [[1, '1×'], [0.5, '½'], [0.25, '¼']].map(([speed, name2]) => h('button', {
      type: 'button', class: 'btn', 'aria-pressed': String(speed === 1),
      onclick: (event) => { player.speed = speed; for (const other of speeds) other.setAttribute('aria-pressed', String(other === event.currentTarget)); },
    }, name2));
    const bar = h('div', { class: 'pb' },
      h('button', { type: 'button', class: 'btn', 'aria-label': words.previous, onclick: step(-1) }, icon('previous')), playButton,
      h('button', { type: 'button', class: 'btn', 'aria-label': words.next, onclick: step(1) }, icon('next')), speeds);
    return {
      element: screen.element, controls: [bar, info, sides.length ? trio : '', name === 'place' ? '' : flag].filter(Boolean),
      ready: Promise.all([screen.ready, ...sides.map((side) => side.ready)]).then(() => {
        player.seek(player.index);
        if (wanted) player.play();
        paintPlay();
      }),
      fit(x, y) {
        screen.fit(...(name === 'real' ? [screen.width, screen.height, 1] : [x, y]));
        for (const side of sides) side.fit(Math.min(110, stage.clientWidth / 4), 90, 2);
      },
      pause() { wanted = false; player.pause(); paintPlay(); },
      end() { player.pause(); },
      frame: () => player.index,
    };
  }

  // Judging

  function buildVerdicts() {
    const now = page.get(item().id);
    verdicts.replaceChildren(...page.verdicts.map(({ value, label, icon: shape }) => h('button', {
      type: 'button', class: 'btn', 'data-v': value, 'aria-pressed': String(now === value),
      onclick: () => {
        if (value === 'almost' && item().type !== 'audio') { drawing = true; tab = 'big'; render(); return; }  // a sound is not drawn on: its note is written below
        if (value === 'approve' && now !== value && page.seriesRoom && !page.seriesRoom(item())) { page.seriesFull(item()); return; }  // a series is approved together, and its places are taken
        if (value === 'approve' && now !== value && page.unapproveOthers) page.unapproveOthers(item());  // one voice for each subject
        page.set(item().id, now === value ? null : value);
        buildVerdicts();
        view.fit(...room());
      },
    }, icon(shape, now === value && value !== 'almost'), label)));
    reasons.replaceChildren();
    if (now === 'reject') {
      reasons.append(h('p', { class: 'mut small' }, words.why), chipRow(page.chips, [...page.reasons(item().id)], words.reasons, (chosen) => page.setReasons(item().id, chosen)));
    }
    if (now === 'almost' && item().type === 'audio') {
      const id = item().id;
      reasons.append(almostBox(words, item(), (page.marks(id) || {}).text, (text) => page.setMarks(id, { marks: [], text })));
    }
    reasons.classList.toggle('hidden', now !== 'reject' && !(now === 'almost' && item().type === 'audio'));
  }

  // Drawing

  function buildDrawing() {
    const known = page.marks(item().id);
    const shown = view.frame();
    marks = known && (known.frame == null || known.frame === shown) ? JSON.parse(JSON.stringify(known)) : { marks: [], text: '', reasons: [] };
    if (shown == null) delete marks.frame; else marks.frame = shown;
    const toolButton = (name, label) => h('button', { type: 'button', class: 'btn', 'aria-pressed': String(tool === name), onclick: (event) => {
      tool = name;
      for (const other of event.currentTarget.parentNode.children) if (other.hasAttribute('aria-pressed')) other.setAttribute('aria-pressed', String(other === event.currentTarget));
    } }, icon(name), label);
    const text = h('input', { type: 'text', placeholder: words.fewWords, 'aria-label': words.fewWords, maxlength: '120', oninput: () => { marks.text = text.value; } });
    text.value = marks.text || '';
    const leave = () => { if (draw) close(); else { drawing = false; render(); } };
    drawbar.replaceChildren(
      h('div', { class: 'tools' }, toolButton('rectangle', words.rectangle), toolButton('line', words.line),
        h('button', { type: 'button', class: 'btn', onclick: () => { marks.marks.pop(); paint(); } }, icon('undo'), words.undo)),
      text, chipRow(page.chips, marks.reasons, words.reasons, () => {}),
      h('div', { class: 'tools' }, h('button', { type: 'button', class: 'btn', onclick: leave }, words.discard),
        h('button', { type: 'button', class: 'btn primary', onclick: () => {
          page.setMarks(item().id, marks);
          page.set(item().id, 'almost');
          leave();
        } }, icon('check'), words.done)));
  }

  function path(context, mark, width, height) {
    const [x0, y0, x1, y1] = [mark.x0 * width, mark.y0 * height, mark.x1 * width, mark.y1 * height];
    context.beginPath();
    if (mark.type === 'rectangle') context.rect(Math.min(x0, x1), Math.min(y0, y1), Math.abs(x1 - x0), Math.abs(y1 - y0));
    else { context.moveTo(x0, y0); context.lineTo(x1, y1); }
  }

  /** The marks over the picture: the ones being drawn, or the ones already made on the frame that is shown. */
  function paint() {
    const known = drawing ? marks : tab === 'big' ? page.marks(item().id) : null;
    const shown = view.frame();
    const there = known && (known.frame == null || shown == null || known.frame === shown);
    drawMarks(ink, media, there ? [...known.marks, ...(drag ? [drag] : [])] : []);
  }

  /** Draws marks on a canvas as large as the element it lies on. */
  function drawMarks(canvas, under, list) {
    const ratio = window.devicePixelRatio || 1;
    const box = under.getBoundingClientRect();
    canvas.width = Math.max(1, Math.round(box.width * ratio));
    canvas.height = Math.max(1, Math.round(box.height * ratio));
    const context = canvas.getContext('2d');
    context.lineCap = context.lineJoin = 'round';
    for (const mark of list) {
      for (const [colour, width] of [['rgba(0,0,0,.75)', 5], ['#ffb21f', 2.5]]) {
        path(context, mark, canvas.width, canvas.height);
        context.strokeStyle = colour;
        context.lineWidth = width * ratio;
        context.stroke();
      }
    }
  }

  const spot = (event) => {
    const box = ink.getBoundingClientRect();
    const within = (value) => Math.round(Math.min(1, Math.max(0, value)) * 10000) / 10000;
    return [within((event.clientX - box.left) / box.width), within((event.clientY - box.top) / box.height)];
  };
  ink.addEventListener('pointerdown', (event) => {
    if (!drawing) return;
    const [x, y] = spot(event);
    drag = { type: tool, x0: x, y0: y, x1: x, y1: y };
    ink.setPointerCapture(event.pointerId);
    event.preventDefault();
  });
  ink.addEventListener('pointermove', (event) => {
    if (!drag) return;
    [drag.x1, drag.y1] = spot(event);
    paint();
  });
  const endDrag = () => {
    if (!drag) return;
    if (Math.abs(drag.x1 - drag.x0) + Math.abs(drag.y1 - drag.y0) > 0.02) marks.marks.push(drag);
    drag = null;
    paint();
  };
  ink.addEventListener('pointerup', endDrag);
  ink.addEventListener('pointercancel', endDrag);

  // Moving around

  stage.addEventListener('pointerdown', (event) => {
    if (drawing || event.pointerType === 'mouse' || event.target.closest('button')) return;
    swipe = { x: event.clientX, y: event.clientY };
  });
  stage.addEventListener('pointerup', (event) => {
    if (!swipe) return;
    const dx = event.clientX - swipe.x, dy = event.clientY - swipe.y;
    swipe = null;
    if (Math.abs(dx) > 50 && Math.abs(dx) > Math.abs(dy) * 1.2) go(dx < 0 ? 1 : -1);
    else if (dy > 90 && dy > Math.abs(dx) * 1.2) close();
  });
  stage.addEventListener('pointercancel', () => { swipe = null; });

  function onKey(event) {
    const typing = /INPUT|TEXTAREA/.test((document.activeElement || {}).tagName || '');
    if (event.key === 'Escape') {
      event.stopPropagation();
      if (drawing && !draw) { drawing = false; render(); } else close();
    } else if (!typing && event.key === 'ArrowLeft') go(-1);
    else if (!typing && event.key === 'ArrowRight') go(1);
    else if (event.key === 'Tab') {
      const stops = [...root.querySelectorAll('button:not([disabled]),input,textarea')].filter((element) => element.offsetParent !== null);
      if (!stops.length) return;
      const first = stops[0], last = stops[stops.length - 1];
      if (event.shiftKey && document.activeElement === first) { last.focus(); event.preventDefault(); }
      else if (!event.shiftKey && document.activeElement === last) { first.focus(); event.preventDefault(); }
    }
  }
  function onResize() { if (view) { view.fit(...room()); paint(); } }

  document.addEventListener('keydown', onKey, true);
  window.addEventListener('resize', onResize);
  root.addEventListener('click', (event) => {
    if (swallow && Date.now() - openedAt < 450) { event.stopPropagation(); event.preventDefault(); }
  }, true);
  document.body.append(root);
  document.body.classList.add('lock');
  render();
  closeButton.focus();
  return { close: closeNow };
}
