/* What an item looks like: a still picture, or frames that play on a canvas.

The frames are loaded once and kept: the server tells the browser not to keep files, so changing the
address of a picture at every frame would ask for it again each time. */

import { h, icon, scaleToFit } from './kit.js';

/** Plays a list of durations: calls show(i) at every frame. */
export class Player {
  constructor(durations, show) {
    this.durations = durations;
    this.show = show;
    this.index = 0;
    this.speed = 1;
    this.playing = false;
    this.spent = 0;
    this.tick = (time) => {
      if (!this.playing) return;
      if (this.last == null) this.last = time;
      this.spent += (time - this.last) * this.speed;
      this.last = time;
      // A tab left in the background comes back with minutes to make up: what is left of one turn is enough.
      this.spent = Math.min(this.spent, this.durations.reduce((sum, ms) => sum + ms, 0));
      let changed = false;
      while (this.spent >= this.durations[this.index]) {
        this.spent -= this.durations[this.index];
        this.index = (this.index + 1) % this.durations.length;
        changed = true;
      }
      if (changed) this.show(this.index);
      this.request = requestAnimationFrame(this.tick);
    };
  }

  play() {
    if (this.playing || this.durations.length < 2) return;
    this.playing = true;
    this.last = null;
    this.request = requestAnimationFrame(this.tick);
  }

  pause() {
    this.playing = false;
    cancelAnimationFrame(this.request);
  }

  seek(index) {
    const count = this.durations.length;
    this.index = ((index % count) + count) % count;
    this.spent = 0;
    this.show(this.index);
  }

  step(by) {
    this.pause();
    this.seek(this.index + by);
  }
}

const loaded = new Map();

export function loadPicture(address) {
  if (!loaded.has(address)) {
    loaded.set(address, new Promise((resolve, reject) => {
      const picture = new Image();
      picture.onload = () => resolve(picture);
      picture.onerror = () => { loaded.delete(address); reject(new Error(address)); };
      picture.src = address;
    }));
  }
  return loaded.get(address);
}

/** The pictures of an item: one, or one per frame. */
export function picturesOf(item) {
  const addresses = item.frames ? item.frames.map((frame) => frame.file) : item.type === 'audio' ? [] : [item.file];
  return Promise.all(addresses.map(loadPicture));
}

/** The natural size of a picture. A drawing without one of its own gets a square. */
export function sizeOf(picture) {
  return [picture.naturalWidth || 256, picture.naturalHeight || 256];
}

/** A canvas that shows the frames of an item. fit(width, height, most) sizes it for the room there is. */
export class Screen {
  constructor(item, label) {
    this.item = item;
    // As small as can be until the picture is there: an empty canvas would be 300 pixels wide.
    this.element = h('canvas', { class: 'screen', role: 'img', 'aria-label': label || item.full || '', width: 1, height: 1 });
    this.width = this.height = this.scale = 1;
    this.index = 0;
    this.ready = picturesOf(item).then((pictures) => {
      this.pictures = pictures;
      if (!pictures.length) return;
      this.width = Math.max(...pictures.map((picture) => sizeOf(picture)[0]));
      this.height = Math.max(...pictures.map((picture) => sizeOf(picture)[1]));
      this.element.width = this.width;
      this.element.height = this.height;
      this.show(this.index);
      if (this.room) this.fit(...this.room);
    }).catch(() => { this.element.classList.add('broken'); });
  }

  show(index) {
    this.index = index;
    const picture = this.pictures && this.pictures[index];
    if (!picture) return;
    const context = this.element.getContext('2d');
    const [width, height] = sizeOf(picture);
    context.clearRect(0, 0, this.width, this.height);
    // Frames of different sizes stand on the same ground, centred.
    context.drawImage(picture, Math.floor((this.width - width) / 2), this.height - height, width, height);
  }

  fit(roomX, roomY, most) {
    this.room = [roomX, roomY, most];
    if (!this.pictures || roomX < 1 || roomY < 1) return;
    this.scale = scaleToFit(this.width, this.height, roomX, roomY, most);
    this.element.style.width = this.width * this.scale + 'px';
    this.element.style.height = this.height * this.scale + 'px';
    this.element.classList.toggle('px', this.scale >= 1);
  }
}

/** The durations of an item's frames. */
export const durationsOf = (item) => (item.frames || []).map((frame) => frame.ms);

/** A button that plays the sound of an item. One sound at a time. */
let sounding = null;
export function soundButton(item, words) {
  const audio = new Audio(item.file);
  audio.preload = 'none';
  const button = h('button', { class: 'btn sound', type: 'button', 'aria-label': `${words.listen}: ${item.full}` }, icon('play'), words.listen);
  const paint = () => button.replaceChildren(icon(audio.paused ? 'play' : 'pause'), audio.paused ? words.listen : words.pause);
  button.addEventListener('click', (event) => {
    event.stopPropagation();
    if (!audio.paused) { audio.pause(); return; }
    if (sounding && sounding !== audio) sounding.pause();
    sounding = audio;
    audio.currentTime = 0;
    audio.play().catch(paint);
  });
  for (const name of ['play', 'pause', 'ended']) audio.addEventListener(name, paint);
  return button;
}
