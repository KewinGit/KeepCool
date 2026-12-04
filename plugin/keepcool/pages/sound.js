/* Sounds: loaded once and whole, so that nothing has to be asked for in pieces; one plays at a time.

A sound is played from its listening copy (brought to the same loudness as the others) when the round has one, and from the original when it has
not or the copy cannot be fetched. A loop is played through Web Audio, from a decoded buffer with its loop on, and not through the loop of an audio
element: that one leaves a short gap at the seam in most browsers, and the seam is what a person listens for in a loop. */

import { h, icon } from './kit.js';

let current = null;

/** The sound of an item. watchers are called while it plays, with how much of it has gone (0 to 1), whether it plays, and which pass of a loop it is. */
export class Sound {
  constructor(item) {
    this.item = item;
    this.watchers = [];
    this.loops = Boolean(item.sound && item.sound.loop);
    this.url = item.listening && item.listening.file ? item.listening.file : item.file;
    this.source = null;
    if (!this.loops) {
      this.audio = new Audio();
      for (const name of ['play', 'pause', 'ended']) this.audio.addEventListener(name, () => this.paint());
    }
  }

  /** Whether what is played is the copy at the common loudness. */
  get levelled() { return this.url !== this.item.file; }

  /** The bytes, once. From a copy in memory the browser can jump anywhere without asking the server for a part. A copy that is not there is given up for the original. */
  load() {
    this.loading = this.loading || this.fetchBytes().then((bytes) => {
      const kind = { wav: 'audio/wav', flac: 'audio/flac', ogg: 'audio/ogg', opus: 'audio/ogg', mp3: 'audio/mpeg' }[this.url.split('.').pop().toLowerCase()];
      if (this.audio) this.audio.src = URL.createObjectURL(new Blob([bytes], { type: kind }));
      this.bytes = bytes;
      return bytes;
    }).catch((failure) => {
      this.loading = null;  // not remembered: the next time it is asked for, it is tried again
      throw failure;
    });
    return this.loading;
  }

  async fetchBytes() {
    try {
      return await this.get(this.url);
    } catch (missing) {
      if (!this.levelled) throw missing;
      this.url = this.item.file;
      return this.get(this.url);
    }
  }

  async get(address) {
    const response = await fetch(address);
    if (!response.ok) throw new Error(String(response.status));
    return response.arrayBuffer();
  }

  /** How loud it is along the way, as that many numbers from 0 to 1, and how many seconds it lasts. */
  async shape(count) {
    const bytes = await this.load();
    const decoder = new OfflineAudioContext(1, 1, 22050);
    const decoded = await decoder.decodeAudioData(bytes.slice(0));
    this.seconds = decoded.duration;
    const samples = decoded.getChannelData(0);
    const peaks = [];
    for (let i = 0; i < count; i += 1) {
      let peak = 0;
      const end = Math.floor((i + 1) * samples.length / count);
      for (let k = Math.floor(i * samples.length / count); k < end; k += 1) peak = Math.max(peak, Math.abs(samples[k]));
      peaks.push(peak);
    }
    return { peaks, seconds: decoded.duration };
  }

  get playing() {
    if (current !== this) return false;
    return this.loops ? this.source !== null : !this.audio.paused;
  }

  /** passes: how many times a loop is heard before play ends by itself (a loop heard alone goes on until it is stopped). */
  async play(then, { passes = 0 } = {}) {
    stopSounds();
    current = this;
    this.then = then;
    try {
      await this.load();
    } catch (missing) {
      // A sound that is not there is not heard, and what comes after it in a row is: the row goes on.
      if (current === this) current = null;
      this.paint();
      if (this.then) this.then();
      return;
    }
    if (current !== this) return;
    if (this.loops) { await this.playLoop(passes); return; }
    this.audio.currentTime = 0;
    try { await this.audio.play(); } catch (refused) { this.paint(); return; }
    const tick = () => {
      this.paint();
      if (this.playing) requestAnimationFrame(tick);
      else if (this.audio.ended) { current = null; this.paint(); if (this.then) this.then(); }
    };
    tick();
  }

  /** The loop: a buffer decoded once, played with loop on. Its seam is the one of the file, with nothing added. */
  async playLoop(passes) {
    try {
      if (!this.decoded) {
        this.context = this.context || new (window.AudioContext || window.webkitAudioContext)();
        this.decoded = await this.context.decodeAudioData(this.bytes.slice(0));
      }
      await this.context.resume();
    } catch (refused) {
      if (current === this) current = null;
      this.paint();
      if (this.then) this.then();
      return;
    }
    if (current !== this) return;
    const source = this.context.createBufferSource();
    source.buffer = this.decoded;
    source.loop = true;
    source.connect(this.context.destination);
    this.source = source;
    this.startedAt = this.context.currentTime;
    source.start();
    const tick = () => {
      if (this.source !== source) return;
      this.paint();
      if (passes && this.context.currentTime - this.startedAt >= passes * this.decoded.duration) {
        const then = this.then;
        this.stop();
        if (then) then();
        return;
      }
      requestAnimationFrame(tick);
    };
    tick();
  }

  stop() {
    this.then = null;
    if (this.loops) {
      const source = this.source;
      this.source = null;
      if (source) { try { source.stop(); } catch (already) { /* it had ended */ } source.disconnect(); }
    } else {
      this.audio.pause();
    }
    if (current === this) current = null;
    this.paint();
  }

  toggle() { if (this.playing) this.stop(); else this.play(); }

  /** Which time through a loop it is, from 1. */
  get pass() {
    return this.loops && this.source && this.decoded ? Math.floor((this.context.currentTime - this.startedAt) / this.decoded.duration) + 1 : 0;
  }

  paint() {
    let part = 0;
    if (this.playing && this.loops && this.decoded) part = ((this.context.currentTime - this.startedAt) % this.decoded.duration) / this.decoded.duration;
    else if (this.playing && this.audio.duration) part = this.audio.currentTime / this.audio.duration;
    for (const watcher of this.watchers) watcher(part, this.playing, this.pass);
  }
}

export function stopSounds() {
  if (current) current.stop();
}

/** Plays sounds one after the other. A loop is heard twice, so that its seam is heard, and the row goes on. */
export function playInARow(sounds) {
  const queue = [...sounds];
  const next = () => {
    const sound = queue.shift();
    if (sound) sound.play(() => setTimeout(next, 250), { passes: 2 });
  };
  next();
}

/** The label of a button that plays a sound. */
function labelOf(sound, words, playing, pass) {
  if (!playing) return sound.loops ? words.listenLoop : words.listen;
  return sound.loops && pass ? words.loopPass(pass) : words.pause;
}

/** A button that plays the sound of an item. */
export function soundButton(item, words) {
  const sound = new Sound(item);
  const button = h('button', { class: 'btn sound', type: 'button', 'aria-label': `${words.listen}: ${item.full}`, onclick: (event) => { event.stopPropagation(); sound.toggle(); } });
  if (sound.loops) button.dataset.loop = 'web-audio';
  sound.watchers.push((part, playing, pass) => {
    button.replaceChildren(icon(sound.loops && !playing ? 'loop' : playing ? 'pause' : 'play'), labelOf(sound, words, playing, pass));
    button.setAttribute('aria-pressed', String(playing));
  });
  sound.paint();
  return button;
}

/** The shape of a sound, which plays and stops it when touched. */
export function soundWave(sound, words) {
  const canvas = h('canvas', {});
  const go = h('span', { class: 'go' });
  const seconds = h('small', {});
  const button = h('button', { class: 'wave', type: 'button', 'aria-label': `${words.listen}: ${sound.item.full}`, onclick: () => sound.toggle() }, go, canvas, seconds);
  if (sound.loops) button.dataset.loop = 'web-audio';
  let peaks = [];
  const draw = (part, playing, pass) => {
    go.replaceChildren(icon(playing ? 'pause' : sound.loops ? 'loop' : 'play'));
    button.setAttribute('aria-pressed', String(playing));
    if (sound.seconds) seconds.textContent = `${sound.seconds.toLocaleString(document.documentElement.lang, { maximumSignificantDigits: 2 })} s` + (sound.loops && playing && pass ? ` · ${words.loopPass(pass)}` : sound.loops ? ` · ${words.loops}` : '');
    const ratio = window.devicePixelRatio || 1, width = canvas.clientWidth, height = 72;
    if (!width) return;
    canvas.width = width * ratio;
    canvas.height = height * ratio;
    const context = canvas.getContext('2d');
    context.scale(ratio, ratio);
    const bars = Math.floor(width / 4);
    for (let i = 0; i < bars; i += 1) {
      const long = Math.max(2, (peaks[Math.floor(i * peaks.length / bars)] || 0) * height * 0.95);
      context.fillStyle = part > i / bars ? '#ffb21f' : 'rgba(233,231,241,.62)';
      context.fillRect(i * 4, (height - long) / 2, 2.4, long);
    }
  };
  sound.watchers.push(draw);
  sound.shape(240).then((shape) => {
    peaks = shape.peaks;
    sound.paint();
  }).catch(() => { button.classList.add('broken'); });
  new ResizeObserver(() => sound.paint()).observe(canvas);
  return button;
}
