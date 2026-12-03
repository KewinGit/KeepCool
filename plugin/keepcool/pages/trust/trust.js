/* The page where the commands of a project are approved or rejected, one by one, each shown whole. */

import { ask, h, icon } from './kit.js';
import { readState, Sync } from './sync.js';
import { languageOf, textsFor } from './texts.js';

/** A piece of a command as it really is. What cannot be seen, what would change how the rest is read and the
    letters that only look like others are spelt out. Shown as they are: printable ASCII and the accented Latin letters
    of U+00C0 to U+017F, apart from the multiplication and division signs and from the ones that pass for ASCII letters
    (dotless i, dotted I, long s). A combining mark is always spelt out, so no letter is drawn under another. */
function plainly(text) {
  return JSON.stringify(text).replace(/[^ -~\u{C0}-\u{D6}\u{D8}-\u{F6}\u{F8}-\u{12F}\u{132}-\u{17E}]/gu, (letter) => '\\u{' + letter.codePointAt(0).toString(16) + '}');
}

/** What is shown of a name or of what uses a command: spelt out like the rest, and short, so that it cannot crowd out the buttons. */
function short(text, most = 160) {
  const spelt = plainly(text);
  return spelt.length > most ? spelt.slice(0, most) + '…' : spelt;
}

function message(title, lead, words) {
  document.body.replaceChildren(h('div', { class: 'page' }, h('h1', {}, title), h('p', { class: 'lead' }, lead),
    h('button', { class: 'btn', type: 'button', onclick: () => location.reload() }, words.reload)));
}

async function start() {
  let data, state;
  try {
    [data, state] = await Promise.all([fetch('data.json', { cache: 'no-store' }).then((response) => response.json()), readState()]);
  } catch (unreachable) {
    const words = textsFor(navigator.language);
    message('KeepCool', words.noServer, words);
    return;
  }
  const words = textsFor(data.language);
  document.documentElement.lang = languageOf(data.language);
  document.title = words.trustTitle + ' · KeepCool';

  const closed = (now) => {
    for (const layer of document.querySelectorAll('.scrim')) layer.remove();
    if (now.state !== 'sent') { message(words[now.state + 'Title'], words[now.state + 'Lead'], words); return; }
    const decisions = (now.answers || {}).decisions || {};
    document.body.replaceChildren(h('div', { class: 'page' }, h('h1', {}, words.trustTitle), h('div', { class: 'sentbanner', role: 'status' }, h('b', {}, words.trustSent)),
      h('div', { class: 'commands' }, data.commands.map((command) => h('article', { class: 'card', 'data-v': decisions[command.key] }, commandText(command, words),
        h('p', { class: 'meta' }, { approve: words.trustApproved, reject: words.trustRejected }[decisions[command.key]] || words.trustUndecided))))));
  };
  if (state.state !== 'open') { closed(state); return; }

  let decisions = {};
  let newer = 0;  // how many drafts of other browsers came in: a question asked before one is not answered after it
  const status = h('div', { class: 'bar-status', role: 'status' });
  const count = h('div', { class: 'bar-count', 'aria-live': 'polite' });
  const sync = new Sync(state, {
    onStatus: (what) => { status.textContent = what === 'saving' ? '' : words[what]; },
    onClosed: closed,
    onNewer: (draft) => {
      newer += 1;
      document.querySelector('.scrim button:not(.primary)')?.click();  // the question about what the person had chosen is closed
      decisions = { ...draft.decisions };
      paint();
    },
  });
  decisions = { ...((sync.draft || {}).decisions || {}) };

  const cards = data.commands.map((command) => {
    const button = (value, shape, label) => h('button', { type: 'button', 'data-a': value, 'aria-label': label + ': ' + short(command.name), onclick: () => {
      if (decisions[command.key] === value) delete decisions[command.key]; else decisions[command.key] = value;
      sync.save({ decisions });
      paint();
    } }, icon(shape), label);
    const acts = h('div', { class: 'acts two' }, button('approve', 'check', words.trustApprove), button('reject', 'cross', words.trustReject));
    return { command, acts, card: h('article', { class: 'card', 'data-key': command.key }, commandText(command, words), acts) };
  });
  const send = h('button', { class: 'btn primary', type: 'button', onclick: async () => {
    const chosen = { ...decisions };
    const before = newer;
    if (!await ask(words.trustAsk, { lines: [count.textContent], yes: words.send, no: words.cancel }) || newer !== before) return;
    const done = await sync.submit({ decisions: chosen });
    if (done !== true) ask(words.sendFailed, { lines: [typeof done === 'string' ? done : ''], yes: words.ok });
  } }, words.send);
  function paint() {
    const said = Object.values(decisions);
    count.textContent = words.trustCount(said.filter((one) => one === 'approve').length, said.filter((one) => one === 'reject').length, cards.length - said.length);
    send.disabled = !said.length;
    for (const { command, acts, card } of cards) {
      if (decisions[command.key]) card.dataset.v = decisions[command.key]; else delete card.dataset.v;
      for (const button of acts.children) button.setAttribute('aria-pressed', String(button.dataset.a === decisions[command.key]));
    }
  }
  document.body.replaceChildren(
    h('div', { class: 'page' }, h('p', { class: 'kline' }, 'KeepCool · ' + data.project), h('h1', {}, words.trustTitle), h('p', { class: 'lead' }, words.trustLead),
      h('p', { class: 'mut small' }, words.trustFolder + ': ', h('code', {}, plainly(data.folder))), h('p', { class: 'mut small' }, words.trustLimit),
      h('div', { class: 'commands' }, cards.map(({ card }) => card))),
    h('footer', { class: 'bar' }, h('div', { class: 'bar-in' }, h('div', { class: 'bar-text' }, count, status), h('div', { class: 'bar-actions' }, send))));
  paint();
}

/** The whole command: the program, then each argument on its own line, then where it runs and what uses it. */
function commandText(command, words) {
  return h('div', {}, h('div', { class: 'card-h' }, h('strong', {}, short(command.name))),
    h('ol', { class: 'argv' }, command.run.map((part) => h('li', {}, h('code', {}, plainly(part))))),
    h('p', { class: 'meta' }, words.trustRunsIn + ': ', h('code', {}, plainly(command.cwd))),
    command.uses.length ? h('p', { class: 'meta' }, words.trustUsedBy + ': ' + short(command.uses.join(', '))) : '');
}

start();
