/* Small tools shared by the pages: elements, icons, dialogs, the long press. */

/** An element. Attributes starting with "on" are listeners; children may be texts, elements and lists of them. */
export function h(tag, attributes, ...children) {
  const element = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes || {})) {
    if (name === 'class') element.className = value;
    else if (name.startsWith('on')) element.addEventListener(name.slice(2), value);
    else if (value === true) element.setAttribute(name, '');
    else if (value !== false && value != null) element.setAttribute(name, value);
  }
  for (const child of children.flat(9)) {
    if (child == null || child === false || child === '') continue;
    element.append(child.nodeType ? child : document.createTextNode(child));
  }
  return element;
}

const SHAPES = {
  heart: '<path d="M12 20s-7-4.6-7-10a4 4 0 0 1 7-2.5A4 4 0 0 1 19 10c0 5.4-7 10-7 10z"/>',
  cross: '<path d="M6 6l12 12M18 6L6 18"/>',
  pencil: '<path d="M4 20l1-4L16 5l3 3L8 19zM14 7l3 3"/>',
  star: '<path d="M12 3.5l2.6 5.5 6 .8-4.4 4.1 1.1 5.9L12 16.9 6.7 19.8l1.1-5.9L3.4 9.8l6-.8z"/>',
  expand: '<path d="M14 4h6v6M10 20H4v-6M20 4l-7 7M4 20l7-7"/>',
  flag: '<path d="M6 21V4M6 5h11l-2 4 2 4H6"/>',
  warn: '<path d="M12 4l9 16H3zM12 10v4M12 17v.5"/>',
  play: '<path d="M7 5l12 7-12 7z"/>', pause: '<path d="M8 5v14M16 5v14"/>',
  previous: '<path d="M15 5l-7 7 7 7"/>', next: '<path d="M9 5l7 7-7 7"/>',
  check: '<path d="M5 12.5l4.5 4.5L19 7"/>', undo: '<path d="M9 8H5V4M5 8c3-3 9-3 12 1s1 8-4 9"/>',
  rectangle: '<rect x="5" y="6" width="14" height="12"/>', line: '<path d="M5 19L19 5"/>',
  eye: '<path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
  sound: '<path d="M4 10v4h4l5 4V6L8 10zM16 9c1.5 1.7 1.5 4.3 0 6M18.5 6.5c3 3 3 8 0 11"/>',
  loop: '<path d="M4 11V9a3 3 0 0 1 3-3h11l-3-3M20 13v2a3 3 0 0 1-3 3H6l3 3"/>',
};

/** An empty object that inherits nothing: what it is asked for under a name (an item called "constructor", say) is there only if it was put there. */
export const bare = (from) => Object.assign(Object.create(null), from);

/** Whether an item is a picture drawn again after what draws it changed, shown next to the approved one (not one that was corrected). */
export const isChange = (item) => {
  const compare = item && item.before ? own(item.origin, 'compare') : null;  // the same test as votes.compared: an object
  return Boolean(compare) && typeof compare === 'object' && !Array.isArray(compare);
};

/** What an object holds under a name of its own, never something every object inherits. */
export const own = (object, name) => (object && typeof object === 'object' && Object.hasOwn(object, name) ? object[name] : undefined);

/** An icon, drawn with lines; filled if asked. */
export function icon(name, filled) {
  const holder = document.createElement('span');
  holder.innerHTML = `<svg class="ic${filled ? ' fill' : ''}" viewBox="0 0 24 24" aria-hidden="true">${SHAPES[name]}</svg>`;
  return holder.firstChild;
}

/** The reasons offered for a rejection: the common ones, named in the language of the page, then those of the project. */
export function reasonChips(data, words) {
  const common = Object.entries(words.reasonNames).map(([code, name]) => ({ code, name }));
  return common.concat((data.reasons || []).map((name) => ({ code: name, name, own: true })));
}

/** A row of reasons that can be switched on and off. selected is changed in place. */
export function chipRow(chips, selected, label, onChange) {
  const row = h('div', { class: 'chips', role: 'group', 'aria-label': label });
  const draw = () => row.replaceChildren(...chips.map(({ code, name, own }) => h('button', {
    type: 'button', class: 'chip' + (own ? ' own' : ''), 'aria-pressed': String(selected.includes(code)),
    onclick: () => {
      const at = selected.indexOf(code);
      if (at >= 0) selected.splice(at, 1); else selected.push(code);
      draw();
      onChange(selected);
    },
  }, name)));
  draw();
  return row;
}

let lastLongPress = 0;

/** Calls onLong when the element is held down with a finger. The tap that would follow is swallowed. */
export function longPress(element, onLong) {
  let timer, x, y, fired = false;
  const stop = () => clearTimeout(timer);
  element.addEventListener('pointerdown', (event) => {
    if (event.pointerType === 'mouse') return;
    fired = false; x = event.clientX; y = event.clientY;
    stop();
    timer = setTimeout(() => {
      fired = true;
      lastLongPress = Date.now();
      if (navigator.vibrate) try { navigator.vibrate(12); } catch (refused) { /* not allowed here */ }
      onLong();
    }, 450);
  });
  element.addEventListener('pointermove', (event) => { if (Math.hypot(event.clientX - x, event.clientY - y) > 10) stop(); });
  for (const name of ['pointerup', 'pointercancel', 'pointerleave']) element.addEventListener(name, stop);
  element.addEventListener('click', (event) => {
    if (!fired) return;
    fired = false;
    event.stopImmediatePropagation();
    event.preventDefault();
  }, true);
  element.addEventListener('contextmenu', (event) => event.preventDefault());
}

/** True just after a long press, when the finger is still down and its lifting must not press anything. */
export const justLongPressed = () => Date.now() - lastLongPress < 800;

/** Asks something over the page. Resolves to true or false; with no "no" it is only a message. */
export function ask(message, { lines = [], content = [], yes, no }) {
  return new Promise((resolve) => {
    const before = document.activeElement;
    const finish = (answer) => {
      document.removeEventListener('keydown', onKey, true);
      scrim.remove();
      if (before && before.focus) before.focus();
      resolve(answer);
    };
    const onKey = (event) => {
      if (event.key === 'Escape') { event.stopPropagation(); finish(false); }
      if (event.key === 'Tab') {
        const buttons = [...scrim.querySelectorAll('button, input')];
        const at = buttons.indexOf(document.activeElement);
        event.preventDefault();
        buttons[(at + (event.shiftKey ? buttons.length - 1 : 1)) % buttons.length].focus();
      }
    };
    const agree = h('button', { class: 'btn primary', type: 'button', onclick: () => finish(true) }, yes);
    const scrim = h('div', { class: 'scrim', onpointerdown: (event) => { if (event.target === scrim) finish(false); } },
      h('div', { class: 'sheet', role: 'alertdialog', 'aria-modal': 'true', 'aria-label': message },
        h('p', { class: 'dlgmsg' }, message),
        lines.filter(Boolean).map((line) => h('p', { class: 'mut dlgline' }, line)),
        content,
        h('div', { class: 'row' }, no && h('button', { class: 'btn', type: 'button', onclick: () => finish(false) }, no), agree)));
    document.addEventListener('keydown', onKey, true);
    document.body.append(scrim);
    agree.focus();
  });
}

/** How much to scale a picture so that it fits: whole times if it grows, so that pixels stay square. */
export function scaleToFit(width, height, roomX, roomY, most = 24) {
  const scale = Math.min(roomX / width, roomY / height);
  return scale >= 1 ? Math.min(most, Math.floor(scale)) : scale;
}

/** A subject as a title: "red-potion" becomes "Red potion". */
export function readable(name) {
  const text = String(name).replace(/[-_]+/g, ' ').trim();
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** The items of a round under their subjects, in the order they come. Each gets a title and the name of its try. */
export function bySubject(items, words) {
  const groups = new Map();
  for (const item of items) {
    if (!groups.has(item.subject)) groups.set(item.subject, []);
    groups.get(item.subject).push(item);
  }
  for (const [subject, list] of groups) {
    list.forEach((item, position) => {
      item.name = item.title || readable(subject);
      const seed = item.origin && item.origin.seed;
      item.variant = item.variant || (seed != null ? words.seed(seed) : list.length > 1 && !item.title ? words.try(position + 1) : '');
      if (item.before) item.variant = [item.variant, isChange(item) ? words.afterChange : words.corrected].filter(Boolean).join(' · ');
      item.full = item.variant ? `${item.name} · ${item.variant}` : item.name;
    });
  }
  return [...groups].map(([subject, list]) => ({ subject, title: readable(subject), items: list }));
}
