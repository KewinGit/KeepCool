/* The draft, in this browser and on the server, and the one final sending.

The server keeps the last draft that arrived and counts them. This browser keeps its own copy with the
count it started from, so that on opening it knows which of the two is newer: changes made here and not
arrived yet win over what they started from, and lose to what somebody sent afterwards from another
browser, unless they were made later still. */

const WAIT_MS = 400;
const AGAIN_MS = 4000;

async function post(what, body) {
  const response = await fetch(`api/${what}`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), keepalive: JSON.stringify(body).length < 60000,
  });
  return { status: response.status, body: await response.json() };
}

/** What the server says about the page now. */
export async function readState() {
  const response = await fetch('api/state', { cache: 'no-store' });
  if (!response.ok) throw new Error(String(response.status));
  return response.json();
}

export class Sync {
  /** onStatus('saving' | 'saved' | 'notSaved'), onClosed(state) and onNewer(draft) tell the page what happens. */
  constructor(state, { onStatus, onClosed, onNewer }) {
    this.key = `keepcool:${state.page}`;
    this.code = state.code;
    this.revision = state.revision;
    this.onStatus = onStatus;
    this.onClosed = onClosed;
    this.onNewer = onNewer;
    this.dirty = false;
    this.closed = false;
    this.draft = this.choose(state.draft);
    document.addEventListener('visibilitychange', () => { if (document.hidden) this.flush(); else this.look(); });
    window.addEventListener('pagehide', () => this.flush());
  }

  /** Of the copy on the server and the one in this browser, the newer. */
  choose(onServer) {
    let here = null;
    try { here = JSON.parse(localStorage.getItem(this.key)); } catch (unreadable) { /* as if it were not there */ }
    if (here && here.draft && here.dirty && (here.base >= this.revision || (here.draft.at || 0) > ((onServer && onServer.at) || 0))) {
      this.dirty = true;
      this.later(0);
      return here.draft;
    }
    return onServer;
  }

  keep() {
    try {
      localStorage.setItem(this.key, JSON.stringify({ draft: this.draft, base: this.revision, dirty: this.dirty }));
    } catch (full) { /* the copy on the server remains */ }
  }

  /** The choices as they are now. They reach the server a moment after the last change. */
  save(draft) {
    if (this.closed) return;
    this.draft = { ...draft, at: Date.now() };
    this.dirty = true;
    this.keep();
    this.onStatus('saving');
    this.later(WAIT_MS);
  }

  later(wait) {
    clearTimeout(this.timer);
    this.timer = setTimeout(() => this.flush(), wait);
  }

  async flush() {
    clearTimeout(this.timer);
    if (!this.dirty || this.closed) return;
    if (this.busy) { this.later(WAIT_MS); return; }
    const sending = this.draft;
    this.busy = true;
    try {
      const { status, body } = await post('draft', { code: this.code, draft: sending });
      if (status === 200) {
        this.revision = body.revision;
        this.dirty = this.draft !== sending;
        this.keep();
        this.onStatus(this.dirty ? 'saving' : 'saved');
        if (this.dirty) this.later(WAIT_MS);
      } else if (status === 409 && body.state !== 'open') this.close(body);
      else {
        this.onStatus('notSaved');
        this.later(AGAIN_MS);  // a refusal that is not for good (a disk that refuses for a moment, a busy server): the same draft may do later
      }
    } catch (unreachable) {
      this.onStatus('notSaved');
      this.later(AGAIN_MS);
    } finally {
      this.busy = false;
    }
  }

  /** Coming back to the page: another browser may have gone on with it, or sent it. */
  async look() {
    if (this.closed || this.dirty) return this.flush();
    try {
      const state = await readState();
      if (state.state !== 'open') this.close(state);
      else if (state.revision > this.revision && !this.dirty) {
        this.code = state.code;
        this.revision = state.revision;
        this.draft = state.draft;
        this.keep();
        this.onNewer(state.draft);
      }
    } catch (unreachable) { /* the next change will say so */ }
  }

  /** The final sending. Resolves to true if the page is closed, by this sending or by one that came before. */
  async submit(answers) {
    clearTimeout(this.timer);
    try {
      const { status, body } = await post('submit', { code: this.code, answers });
      if (status === 200) { this.close({ ...body, answers }, true); return true; }
      if (status === 409 && body.state !== 'open') { this.close(body); return true; }
      return body.error || false;
    } catch (unreachable) {
      return false;
    }
  }

  close(state, here = false) {
    if (this.closed) return;
    this.closed = true;
    clearTimeout(this.timer);
    try { localStorage.removeItem(this.key); } catch (refused) { /* nothing to remove */ }
    this.onClosed(state, here);
  }
}
