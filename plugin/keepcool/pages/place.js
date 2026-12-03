/* An item in its place: composed here, so that what moves moves in its place too.

A place is what keepcool.scenes wrote in data.json: a still picture with a point, a row of pictures, or
something the project drew by itself. It is shown as large as it really is: when the scene is larger than
the room there is, a part of it around the item; when it is smaller, enlarged a whole number of times. */

import { h } from './kit.js';
import { loadPicture, picturesOf, sizeOf } from './motion.js';

export class PlaceScreen {
  constructor(item, place) {
    this.item = item;
    this.place = place;
    this.element = h('canvas', { class: 'screen px', role: 'img', 'aria-label': item.full || '', width: 1, height: 1 });
    this.index = 0;
    this.scale = 1;
    this.ready = this.load().catch(() => { this.element.classList.add('broken'); });
  }

  /** The frames that play: the item's own, or those of what the project drew. */
  static framesOf(item, place) {
    return place.type === 'drawn' ? place.frames || [] : item.frames || [];
  }

  async load() {
    const { item, place } = this;
    this.shown = await picturesOf(place.type === 'drawn' ? { file: place.file, frames: place.frames } : item);
    const sizes = this.shown.map(sizeOf);
    const width = Math.max(...sizes.map((size) => size[0])), height = Math.max(...sizes.map((size) => size[1]));
    if (place.type === 'image') {
      const ground = await loadPicture(place.file);
      [this.width, this.height] = sizeOf(ground);
      const [wide, high] = [width * place.scale, height * place.scale];
      const left = place.anchor === 'top-left' ? place.x : place.x - wide / 2;
      const top = place.anchor === 'top-left' ? place.y : place.anchor === 'center' ? place.y - high / 2 : place.y - high;
      this.box = [Math.round(left), Math.round(top), wide, high];
      this.grounds = [[ground, 0, 0, this.width, this.height]];
    } else if (place.type === 'row') {
      const others = await Promise.all(place.files.map(loadPicture));
      const all = [...others.slice(0, place.position).map((picture) => [picture, ...sizeOf(picture)]), [null, width, height], ...others.slice(place.position).map((picture) => [picture, ...sizeOf(picture)])];
      this.width = all.reduce((sum, [, wide]) => sum + wide, 0) + place.gap * (all.length - 1);
      this.height = Math.max(...all.map(([, , high]) => high));
      this.grounds = [];
      let x = 0;
      for (const [picture, wide, high] of all) {
        const spot = [x, this.height - high, wide, high];  // everything stands on the same ground
        if (picture) this.grounds.push([picture, ...spot]); else this.box = spot;
        x += wide + place.gap;
      }
    } else {
      [this.width, this.height] = [width, height];
      this.box = [0, 0, width, height];
      this.grounds = [];
    }
    if (this.room) this.fit(...this.room);
    this.show(this.index);
  }

  show(index) {
    this.index = index;
    const picture = this.shown && this.shown[index];
    if (!picture || !this.view) return;
    const context = this.element.getContext('2d');
    const [x, y, width, height] = this.view;
    context.imageSmoothingEnabled = false;
    context.setTransform(1, 0, 0, 1, 0, 0);
    context.clearRect(0, 0, width, height);
    context.translate(-x, -y);
    for (const [ground, ...spot] of this.grounds) context.drawImage(ground, ...spot);
    const [left, top, wide, high] = this.box;
    const [ownWidth, ownHeight] = sizeOf(picture);
    const grown = this.place.type === 'image' ? this.place.scale : 1;
    context.drawImage(picture, left + (wide - ownWidth * grown) / 2, top + high - ownHeight * grown, ownWidth * grown, ownHeight * grown);
  }

  fit(roomX, roomY) {
    this.room = [roomX, roomY];
    if (!this.grounds || roomX < 1 || roomY < 1) return;
    this.scale = Math.max(1, Math.min(8, Math.floor(Math.min(roomX / this.width, roomY / this.height))));
    const width = Math.min(this.width, Math.floor(roomX)), height = Math.min(this.height, Math.floor(roomY));
    const around = (middle, size, whole) => Math.max(0, Math.min(whole - size, Math.round(middle - size / 2)));
    this.view = [around(this.box[0] + this.box[2] / 2, width, this.width), around(this.box[1] + this.box[3] / 2, height, this.height), width, height];
    this.element.width = width;
    this.element.height = height;
    this.element.style.width = width * this.scale + 'px';
    this.element.style.height = height * this.scale + 'px';
    this.show(this.index);
  }
}
