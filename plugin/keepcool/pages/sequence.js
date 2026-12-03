/* A sequence: items that are seen one after the other, shown in a row in one place, before judging each. */

import { h, icon, scaleToFit } from './kit.js';
import { picturesOf, Player, sizeOf } from './motion.js';

/** How long a still picture stays, in a sequence. */
const STILL_MS = 600;

const MARKS = { approve: 'star', like: 'heart', reject: 'cross', almost: 'pencil' };

/** The sequences of the round, each with the judgement of its steps. */
export function sequencesOf(page) {
  const byId = new Map(page.items.map((item) => [item.id, item]));
  page.sequences = [];
  return (page.data.round.sequences || []).map((sequence) => {
    const items = sequence.items.map((id) => byId.get(id)).filter((item) => item && item.type !== 'audio');
    if (items.length < 2) return '';
    const view = sequenceView(page, sequence, items);
    page.sequences.push(view);
    return view.element;
  });
}

function sequenceView(page, sequence, items) {
  const { words } = page;
  const spans = items.map((item) => (item.frames ? item.frames.map(({ ms }) => ms) : [STILL_MS]));
  const starts = spans.map((span, i) => spans.slice(0, i).reduce((sum, before) => sum + before.length, 0));
  const stepOf = (frame) => { let step = 0; while (step + 1 < starts.length && frame >= starts[step + 1]) step += 1; return step; };
  const large = h('canvas', { class: 'screen px', role: 'img', 'aria-label': sequence.title || items.map((item) => item.full).join(', '), width: 1, height: 1 });
  const real = h('canvas', { class: 'screen', width: 1, height: 1, 'aria-hidden': 'true' });
  const stage = h('div', { class: 'seqstage' }, large, h('figure', {}, real, h('figcaption', {}, words.realShort)));
  let pictures = null, width = 1, height = 1, wanted = true, seen = false;

  const steps = items.map((item, step) => {
    const bar = h('i', {}), dot = h('span', { class: 'dot' });
    const span = spans[step];
    const button = h('button', { class: 'step', type: 'button', onclick: () => { player.seek(starts[step]); } },
      h('b', {}, `${step + 1}. ${item.name}`), h('small', {}, item.frames ? words.framesMs(span.length, span.reduce((sum, ms) => sum + ms, 0)) : item.variant), dot, bar);
    return { button, bar, dot, item };
  });

  function show(frame) {
    const step = stepOf(frame);
    const within = frame - starts[step];
    steps.forEach(({ button, bar }, i) => {
      button.classList.toggle('on', i === step);
      button.setAttribute('aria-current', String(i === step));
      bar.style.width = `${i < step ? 100 : i > step ? 0 : (within + 1) / spans[step].length * 100}%`;
    });
    if (!pictures) return;
    const picture = pictures[step][within];
    const [wide, high] = sizeOf(picture);
    for (const canvas of [large, real]) {
      const context = canvas.getContext('2d');
      context.clearRect(0, 0, width, height);
      context.drawImage(picture, Math.floor((width - wide) / 2), height - high, wide, high);  // all on the same ground
    }
  }

  const player = new Player(spans.flat(), show);
  const playButton = h('button', { class: 'btn', type: 'button', onclick: () => { wanted = !wanted; run(); } });
  const speeds = [[1, '1×'], [0.5, '½'], [0.25, '¼']].map(([speed, name]) => h('button', {
    type: 'button', class: 'btn', 'aria-pressed': String(speed === 1),
    onclick: (event) => { player.speed = speed; for (const other of speeds) other.setAttribute('aria-pressed', String(other === event.currentTarget)); },
  }, name));
  function run() {
    if (wanted && seen) player.play(); else player.pause();
    playButton.replaceChildren(icon(wanted ? 'pause' : 'play'));
    playButton.setAttribute('aria-label', wanted ? words.pause : words.play);
  }
  function layout() {
    if (!pictures || stage.clientWidth < 1) return;
    // The real size stands beside, if it is small: then the same room is left free on both sides, and the large one is in the middle.
    const beside = width <= 120 && stage.clientWidth - 2 * width - 60 >= width * 2;
    const scale = scaleToFit(width, height, stage.clientWidth - (beside ? 2 * width + 60 : 24), stage.clientHeight - 36, 8);
    large.style.width = `${width * scale}px`;
    large.style.height = `${height * scale}px`;
    real.parentNode.classList.toggle('hidden', !beside || scale <= 1);
    real.style.width = `${width}px`;
    real.style.height = `${height}px`;
  }
  Promise.all(items.map(picturesOf)).then((loaded) => {
    pictures = loaded;
    const sizes = loaded.flat().map(sizeOf);
    width = Math.max(...sizes.map((size) => size[0]));
    height = Math.max(...sizes.map((size) => size[1]));
    for (const canvas of [large, real]) { canvas.width = width; canvas.height = height; }
    layout();
    show(player.index);
  }).catch(() => large.classList.add('broken'));
  new ResizeObserver(layout).observe(stage);
  new IntersectionObserver((entries) => { seen = entries[entries.length - 1].isIntersecting; run(); }, { rootMargin: '100px' }).observe(stage);
  show(0);
  run();
  return {
    element: h('section', { class: 'seq' }, h('div', { class: 'card-h' }, h('strong', {}, sequence.title || words.inARow)), stage,
      h('div', { class: 'steps' }, steps.map(({ button }) => button)), h('div', { class: 'pb' }, playButton, speeds)),
    /** The judgement of each step, seen on the step too. */
    paint() {
      for (const { button, dot, item } of steps) {
        const now = page.choices.get(item.id);
        if (now) button.dataset.v = now; else delete button.dataset.v;
        dot.replaceChildren(...(now ? [icon(MARKS[now])] : []));
      }
    },
  };
}
