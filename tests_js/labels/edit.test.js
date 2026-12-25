import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { loadModule } from '../support/load_module.js';

/** Photos 1, 2, 3 … with falling scores: 0.90, 0.89, 0.88 … */
const photos = (count) => Array.from({ length: count }, (_, i) => [i + 1, (90 - i) / 100, 1.5, i === 1]);

describe('label page', () => {
  let answer;

  const id = (name) => document.getElementById(name);
  const settle = () => vi.waitFor(() => expect(document.querySelector('[data-note="loading"]').hidden).toBe(true));
  const notes = () => [...document.querySelectorAll('[data-note]')].filter((p) => !p.hidden).map((p) => p.dataset.note);
  /** What the page shows, as photo numbers with "|" for the line. */
  const row = () => [...id('label-photos').children].map((element) => (
    element.className === 'label-line' ? '|' : Number(element.dataset.index) + 1));

  /** The photo numbers in the strip, with null for the places without one. */
  const strip = () => [...id('label-strip').querySelectorAll('img')].map((image) => (
    image.style.visibility === 'hidden' ? null : Number(image.getAttribute('src').split('/')[2])));
  const drag = (position) => {
    id('label-cut').value = String(position);
    id('label-cut').dispatchEvent(new window.Event('input'));
  };
  const letGo = () => id('label-cut').dispatchEvent(new window.Event('change'));
  const press = (key) => id('label-cut').dispatchEvent(new window.KeyboardEvent('keydown', { key }));

  const open = async (threshold = '', attributes = 'data-can-match') => {
    document.body.innerHTML = `
      <div id="label-page" ${attributes} data-matches-url="/labels/matches" data-photo-url="/media/0/preview"
           data-video-url="/media/0/poster" data-photo-fallback="/none" data-video-fallback="/novideo">
        <form id="label-form"><input id="label-threshold" value="${threshold}"><input id="label-phrase" value="beach">
          <output id="label-count"></output><input type="range" id="label-cut" min="0" max="1000" value="0" disabled>
          <div id="label-strip" hidden><img><img><img><span></span><img><img><img></div>
          <button id="label-save" disabled></button><button id="label-delete"></button>
          ${['loading', 'moved', 'none', 'empty', 'failed'].map((name) => `<p data-note="${name}" hidden></p>`).join('')}
        </form>
        <button id="label-better" hidden></button><div id="label-photos"></div><button id="label-worse" hidden></button>
        <template id="label-line"><div class="label-line"></div></template>
      </div>`;
    (await loadModule('labels/edit.js')).labels.initLabelPage(window.testI18n, {});
    await settle();
  };

  beforeEach(() => {
    answer = { suggested: 0.875, photos: photos(6) };
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => answer })));
    vi.spyOn(console, 'error').mockImplementation(() => {});
  });
  afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

  it('draws the line after the photos that reach the suggested cutoff', async () => {
    await open();
    await vi.waitFor(() => expect(notes()).toEqual([]));
    expect(row()).toEqual([1, 2, 3, '|', 4, 5, 6]);
    expect(id('label-count').textContent).toBe('3');
    expect(Number(id('label-threshold').value)).toBeCloseTo(0.875);
    expect(id('label-save').disabled).toBe(false);
    const images = [...id('label-photos').querySelectorAll('img')].map((image) => image.getAttribute('src'));
    expect(images.slice(0, 2)).toEqual(['/media/1/preview', '/media/2/poster']);
  });

  it('moves the line to a clicked photo or with the slider', async () => {
    await open();
    document.querySelector('[data-index="4"]').click();
    expect(row()).toEqual([1, 2, 3, 4, 5, '|', 6]);
    expect(id('label-count').textContent).toBe('5');
    drag(1000);
    letGo();
    expect(row()).toEqual([1, 2, 3, 4, 5, 6, '|']);
    expect(Number(id('label-threshold').value)).toBeLessThan(0.85);
    drag(0);
    letGo();
    expect(row()).toEqual(['|', 1, 2, 3, 4, 5, 6]);
    expect(Number(id('label-threshold').value)).toBeGreaterThan(0.9);
  });

  it('leaves the photos alone while the slider moves, and shows both sides of the line in the strip', async () => {
    await open();
    expect(id('label-strip').hidden).toBe(true);
    id('label-cut').dispatchEvent(new window.Event('pointerdown'));
    expect([id('label-strip').hidden, strip()]).toEqual([false, [1, 2, 3, 4, 5, 6]]);
    window.dispatchEvent(new window.Event('pointerup'));  // without having moved
    expect(id('label-strip').hidden).toBe(true);
    drag(1000);
    expect(id('label-strip').hidden).toBe(false);
    expect(row()).toEqual([1, 2, 3, '|', 4, 5, 6]);
    expect(id('label-count').textContent).toBe('6');
    expect(Number(id('label-threshold').value)).toBeLessThan(0.85);  // saving now would be right
    await vi.waitFor(() => expect(strip()).toEqual([4, 5, 6, null, null, null]));
    letGo();
    expect(row().at(-1)).toBe('|');
    expect(id('label-strip').hidden).toBe(true);
  });

  it('moves the line one photo at a time with the arrow keys, past photos that score the same', async () => {
    answer.photos = [[1, 0.9, 1, false], [2, 0.8, 1, false], [3, 0.8, 1, false], [4, 0.7, 1, false]];
    await open();
    const counts = ['ArrowLeft', 'ArrowDown', 'ArrowRight', 'ArrowUp', 'ArrowUp'].map((key) => {
      press(key);
      return id('label-count').textContent;
    });
    expect(counts).toEqual(['0', '0', '1', '3', '4']);
    expect(row().indexOf('|')).toBe(1);
    id('label-cut').dispatchEvent(new window.KeyboardEvent('keyup', { key: 'ArrowUp' }));
    expect(row()).toEqual([1, 2, 3, 4, '|']);
    expect([id('label-strip').hidden, strip()]).toEqual([false, [2, 3, 4, null, null, null]]);
    id('label-cut').dispatchEvent(new window.Event('blur'));
    expect(id('label-strip').hidden).toBe(true);
  });

  it('gives the first few hundred photos of a big library half of the slider', async () => {
    answer = { suggested: 0.5, photos: Array.from({ length: 42000 }, (_, i) => [i + 1, 0.9 - i / 100000, 1, false]) };
    await open();
    const countAt = (position) => { drag(position); return Number(id('label-count').textContent.replace(/\D/g, '')); };
    expect(countAt(0)).toBe(0);
    expect(countAt(500)).toBeGreaterThan(200);
    expect(countAt(500)).toBeLessThan(700);
    expect(countAt(1000)).toBe(42000);
  });

  it('never separates photos that score the same', async () => {
    answer.photos = [[1, 0.9, 1, false], [2, 0.8, 1, false], [3, 0.8, 1, false], [4, 0.7, 1, false]];
    await open();
    document.querySelector('[data-index="1"]').click();
    expect(row()).toEqual([1, 2, 3, '|', 4]);
  });

  it('keeps the cutoff of a saved label and suggests a new one for a new phrase', async () => {
    await open('0.855');
    expect(fetch.mock.calls[0][0]).toBe('/labels/matches?phrase=beach&threshold=0.855');
    expect(row().indexOf('|')).toBe(5);
    expect(notes()).toEqual([]);

    id('label-phrase').value = 'beach ';
    id('label-phrase').dispatchEvent(new window.Event('change'));
    expect(fetch).toHaveBeenCalledTimes(1);

    id('label-phrase').value = 'sea';
    const enter = new window.KeyboardEvent('keydown', { key: 'Enter', cancelable: true });
    id('label-phrase').dispatchEvent(enter);
    expect(enter.defaultPrevented).toBe(true);
    expect(id('label-save').disabled).toBe(true);
    await vi.waitFor(() => expect(notes()).toEqual(['moved']));
    expect(fetch.mock.calls[1][0]).toBe('/labels/matches?phrase=sea');
    expect(row().indexOf('|')).toBe(3);
  });

  it('shows only the photos around the line, and more on request', async () => {
    answer = { suggested: 0, photos: Array.from({ length: 500 }, (_, i) => [i + 1, 0.9 - i / 1000, 1, false]) };
    answer.suggested = 0.6995;
    await open();
    expect([row()[0], row().at(-1), row().length]).toEqual([190, 241, 53]);
    id('label-better').click();
    id('label-worse').click();
    expect([row()[0], row().at(-1)]).toEqual([110, 321]);
    drag(1000);
    letGo();
    expect([row()[0], row().at(-1), id('label-worse').hidden]).toEqual([489, '|', true]);
  });

  it('says when nothing matches well, there are no photos, or matching failed', async () => {
    answer.suggested = 0.95;
    await open();
    await vi.waitFor(() => expect(notes()).toEqual(['none']));
    expect(row()[0]).toBe('|');

    answer.photos = [];
    await open();
    expect([row(), notes(), id('label-save').disabled]).toEqual([[], ['empty'], false]);

    fetch.mockImplementationOnce(async () => ({ ok: false, status: 503 }));
    await open();
    expect([notes(), id('label-save').disabled]).toEqual([['failed'], true]);
    id('label-phrase').dispatchEvent(new window.Event('change'));  // the same phrase can be tried again
    await vi.waitFor(() => expect(notes()).toEqual(['empty']));
  });

  it('ignores an answer that arrives after the phrase changed again', async () => {
    await open();
    let late;
    fetch.mockImplementationOnce(() => new Promise((resolve) => { late = resolve; }));
    const look = (text) => {
      id('label-phrase').value = text;
      id('label-phrase').dispatchEvent(new window.Event('change'));
    };
    look('slow');
    look('fast');
    await vi.waitFor(() => expect(notes()).toEqual(['moved']));
    late({ ok: true, json: async () => ({ suggested: 0, photos: photos(1) }) });
    await Promise.resolve();
    expect(row()).toHaveLength(7);
  });

  it('asks before deleting', async () => {
    await open();
    const submit = () => {
      const event = new window.Event('submit', { cancelable: true });
      event.submitter = id('label-delete');
      id('label-form').dispatchEvent(event);
      return event;
    };
    id('label-form').requestSubmit = vi.fn();
    window.PHOTO_ORGANIZER.confirmDialog = vi.fn(async () => false);
    expect(submit().defaultPrevented).toBe(true);
    await Promise.resolve();
    expect(id('label-form').requestSubmit).not.toHaveBeenCalled();
    window.PHOTO_ORGANIZER.confirmDialog = vi.fn(async () => true);
    submit();
    await vi.waitFor(() => expect(id('label-form').requestSubmit).toHaveBeenCalled());
    expect(submit().defaultPrevented).toBe(false);
  });

  it('does nothing without the model', async () => {
    await open('0.5', '');
    expect(fetch).not.toHaveBeenCalled();
    expect(id('label-save').disabled).toBe(true);
  });
});
