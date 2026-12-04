/* What the page says next to a sound: its measures, how it is heard (at the common loudness or as it is), what the checks marked with their numbers, the
note of "almost", and how many of a series are chosen. The sound is judged by listening: these are what a person can read while they do. */

import { h, icon } from './kit.js';
import { soundButton } from './sound.js';

const number = (value, digits = 3) => Number(value).toLocaleString(document.documentElement.lang, { maximumSignificantDigits: digits });
const has = (value) => typeof value === 'number' && Number.isFinite(value);

/** The measures of a sound as [name, text] pairs, for a chip each; nothing for a sound that was not measured. */
export function measureChips(words, item) {
  const measures = item.measures;
  if (!measures) return [];
  const chips = [];
  if (has(measures.duration_s)) chips.push([words.measureNames.duration, `${number(measures.duration_s)} s`]);
  if (has(measures.loudness_lufs)) chips.push([words.measureNames.loudness, `${number(measures.loudness_lufs)} LUFS`]);
  else if (has(measures.active_rms_dbfs)) chips.push([words.measureNames.loudness, `${number(measures.active_rms_dbfs)} dBFS RMS`]);
  if (has(measures.true_peak_dbfs)) chips.push([words.measureNames.peak, `${number(measures.true_peak_dbfs)} dBTP`]);
  const pitch = measures.pitch;
  if (pitch && has(pitch.median_hz)) {
    const spread = has(pitch.p10_hz) && has(pitch.p90_hz) ? ` (${number(pitch.p10_hz)}–${number(pitch.p90_hz)})` : '';
    chips.push([words.measureNames.pitch, `${number(pitch.median_hz)} Hz${spread}`]);
  }
  return chips;
}

/** The numbers that led to a mark, as a short line. */
export function markNumbers(measures) {
  return Object.entries(measures || {}).filter(([, value]) => value !== null && value !== '' && typeof value !== 'object')
    .slice(0, 8).map(([name, value]) => `${name.replace(/_/g, ' ')} ${typeof value === 'number' ? number(value) : value}`).join(' · ');
}

/** How the sound is heard, said in a line: from the copy at the common loudness, or as it is. */
export function heardLine(words, item) {
  const copy = item.listening;
  if (!copy) return words.playedOriginal;
  // A copy at the common loudness is what the note at the top of the page says: only what is out of the ordinary is said again, here.
  return copy.limited ? words.levelled(has(copy.level) ? number(copy.level) : '', true) : '';
}

/** What to read next to a sound: measures, how it is heard, and the marks of the checks with their numbers. */
export function soundDetails(words, item, marks) {
  const sound = item.sound || {};
  const chips = measureChips(words, item).map(([name, text]) => h('span', { class: 'mchip' }, h('small', {}, name), text));
  if (sound.loop) chips.push(h('span', { class: 'mchip loop' }, icon('loop'), words.loops));
  const said = [heardLine(words, item), sound.loop ? words.loopHint : ''].filter(Boolean).join(' ');
  const shown = (marks || []).map((mark) => h('div', { class: 'mk' }, icon('warn'), h('div', {}, h('span', { class: 'mkt' }, mark.text), mark.measures && markNumbers(mark.measures) ? h('span', { class: 'mkm' }, markNumbers(mark.measures)) : '')));
  return h('div', { class: 'sinfo', 'data-id': item.id },
    chips.length ? h('div', { class: 'mchips' }, chips) : '',
    said ? h('p', { class: 'slevel' + (item.listening ? '' : ' own') }, said) : '',
    shown.length ? h('div', { class: 'marks', role: 'group', 'aria-label': words.soundChecks }, shown) : '');
}

/** The note that goes with "almost" on a sound: it is added to the words that make the new one. text is what is written now; onInput gets each change. */
export function almostBox(words, item, text, onInput) {
  const field = h('input', { type: 'text', maxlength: '300', placeholder: words.almostSoundHint, 'aria-label': `${words.almostSoundHint}: ${item.full}`, oninput: () => onInput(field.value) });
  field.value = text || '';
  return h('div', { class: 'anote' }, h('p', { class: 'mut small' }, words.almostSound), field);
}

/** Shows or takes away the note of "almost" in its place, and keeps what is written in it as the choices have it (the large view may have changed it). */
export function showAlmost(place, words, item, choices) {
  const on = choices.get(item.id) === 'almost';
  place.classList.toggle('hidden', !on);
  if (!on) { place.replaceChildren(); return; }
  const text = (choices.marks[item.id] || {}).text || '';
  if (!place.firstChild) place.append(almostBox(words, item, text, (written) => choices.setMarks(item.id, { marks: [], text: written })));
  const field = place.querySelector('input');
  if (document.activeElement !== field) field.value = text;
}

/** A button that plays the sound that was there before this one was made again, if the item says it. */
export function beforePlayer(words, item) {
  const before = item.before;
  if (!before || !before.file || item.type !== 'audio') return '';
  const asked = (before.almost || {}).text;
  return h('div', { class: 'sbefore' }, asked ? h('p', { class: 'mut small' }, `${words.asked}: ${asked}`) : '',
    soundButton({ id: `${item.id}-before`, file: before.file, listening: before.listening, sound: item.sound, type: 'audio', full: `${item.full} · ${words.before}` }, words));
}

/** How many of a series are approved, as a line under the subject. */
export function seriesText(words, size, chosen) {
  return `${words.seriesOf(size)} · ${words.seriesCount(chosen, size)}`;
}
