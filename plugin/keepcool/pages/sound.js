/* Sounds: loaded once and whole, so that nothing has to be asked for in pieces; one plays at a time. */

import { h, icon } from './kit.js';

let current = null;

/** The sound of an item. onPaint(part) is called while it plays, with how much of it has gone, from 0 to 1. */
export class Sound {
  constructor(item) {
    this.item = item;
    this.watchers = [];
    this.audio = new Audio();
    for (const name of ['play', 'pause', 'ended']) this.audio.addEventListener(name, () => this.paint());
  }

  /** The bytes, once. From a copy in memory the browser can jump anywhere without asking the server for a part. */
  load() {
    this.loading = this.loading || fetch(this.item.file).then((response) => {
      if (!response.ok) throw new Error(String(response.status));
      return response.arrayBuffer();
    }).then((bytes) => {
      const kind = { wav: 'audio/wav', flac: 'audio/flac', ogg: 'audio/ogg', opus: 'audio/ogg', mp3: 'audio/mpeg' }[this.item.file.split('.').pop().toLowerCase()];
      this.audio.src = URL.createObjectURL(new Blob([bytes], { type: kind }));
      return bytes;
    }).catch((failure) => {
      this.loading = null;  // not remembered: the next time it is asked for, it is tried again
      throw failure;
    });
    return this.loading;
  }

  /** How loud it is along the way, as that many numbers from 0 to 1, and how many seconds it lasts. */
  async shape(count) {
    const bytes = await this.load();
    const decoder = new OfflineAudioContext(1, 1, 22050);
    const decoded = await decoder.decodeAudioData(bytes.slice(0));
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

  get playing() { return current === this && !this.audio.paused; }

  async play(then) {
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
    this.audio.currentTime = 0;
    try { await this.audio.play(); } catch (refused) { this.paint(); return; }
    const tick = () => {
      this.paint();
      if (this.playing) requestAnimationFrame(tick);
      else if (this.audio.ended) { current = null; this.paint(); if (this.then) this.then(); }
    };
    tick();
  }

  stop() {
    this.then = null;
    this.audio.pause();
    if (current === this) current = null;
    this.paint();
  }

  toggle() { if (this.playing) this.stop(); else this.play(); }

  paint() {
    const part = this.playing && this.audio.duration ? this.audio.currentTime / this.audio.duration : 0;
    for (const watcher of this.watchers) watcher(part, this.playing);
  }
}

export function stopSounds() {
  if (current) current.stop();
}

/** Plays sounds one after the other. */
export function playInARow(sounds) {
  const queue = [...sounds];
  const next = () => {
    const sound = queue.shift();
    if (sound) sound.play(() => setTimeout(next, 250));
  };
  next();
}

/** A button that plays the sound of an item. */
export function soundButton(item, words) {
  const sound = new Sound(item);
  const button = h('button', { class: 'btn sound', type: 'button', 'aria-label': `${words.listen}: ${item.full}`, onclick: (event) => { event.stopPropagation(); sound.toggle(); } });
  sound.watchers.push((part, playing) => button.replaceChildren(icon(playing ? 'pause' : 'play'), playing ? words.pause : words.listen));
  sound.paint();
  return button;
}

/** The shape of a sound, which plays and stops it when touched. */
export function soundWave(sound, words) {
  const canvas = h('canvas', {});
  const go = h('span', { class: 'go' });
  const seconds = h('small', {});
  const button = h('button', { class: 'wave', type: 'button', 'aria-label': `${words.listen}: ${sound.item.full}`, onclick: () => sound.toggle() }, go, canvas, seconds);
  let peaks = [];
  const draw = (part, playing) => {
    go.replaceChildren(icon(playing ? 'pause' : 'play'));
    button.setAttribute('aria-pressed', String(playing));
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
    seconds.textContent = `${shape.seconds.toLocaleString(document.documentElement.lang, { maximumSignificantDigits: 2 })} s`;
    sound.paint();
  }).catch(() => { button.classList.add('broken'); });
  new ResizeObserver(() => sound.paint()).observe(canvas);
  return button;
}
