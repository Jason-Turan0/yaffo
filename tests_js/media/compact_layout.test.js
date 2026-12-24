import { loadModule } from '../support/load_module.js';

const load = async () => (await loadModule('media/compact_layout.js')).media.compactLayout;

describe('rows', () => {
  const widthOf = (ratios, row, gap) =>
    ratios.slice(row.start, row.end).reduce((total, ratio) => total + ratio * row.height, 0)
    + gap * (row.end - row.start - 1);

  it('places every photo once, in order, and fills every row but the last', async () => {
    const { rows } = await load();
    const ratios = Array.from({ length: 60 }, (_, i) => [1.5, 0.67, 1.33, 1, 1.78, 0.56][(i * 7) % 6]);

    const result = rows(ratios, 1100, 4, 180);

    expect(result[0].start).toBe(0);
    expect(result.at(-1).end).toBe(60);
    result.forEach((row, i) => {
      if (i) expect(row.start).toBe(result[i - 1].end);
      if (i < result.length - 1) {
        expect(widthOf(ratios, row, 4)).toBeCloseTo(1100, 3);
        expect(row.height).toBeGreaterThan(140);
        expect(row.height).toBeLessThan(235);
      }
    });
    expect(result.at(-1).height).toBeLessThanOrEqual(180);
  });

  it('avoids the one giant photo that filling rows greedily leaves', async () => {
    const { rows } = await load();
    // On a phone: three fit the first row, which leaves the wide one stretched alone.
    const result = rows([0.67, 1.5, 1.2, 0.9, 0.9, 1.4, 1.5, 1.5, 1.5], 350, 4, 117);

    result.forEach((row) => expect(row.height).toBeLessThan(180));
  });

  it('fits a photo wider than the screen, and copes with none', async () => {
    const { rows } = await load();
    expect(rows([3], 300, 4, 180)).toEqual([{ start: 0, end: 1, height: 100 }]);
    expect(rows([], 300, 4, 180)).toEqual([]);
  });
});

describe('layout', () => {
  const day = (count) => `<section class="timeline-section"><div class="photo-grid">${
    '<div class="photo-card" style="--ratio: 1.5"></div>'.repeat(count)}</div></section>`;

  it('sizes short days to their photos, and widens one that streaming adds to', async () => {
    document.body.innerHTML = `<div class="photo-gallery is-compact" style="--compact-row-height: 180px; --compact-gap: 4px">
      <div class="timeline">${day(2)}${day(5)}</div></div>`;
    Object.defineProperty(document.querySelector('.timeline'), 'clientWidth', { value: 1000 });
    const { layout } = await load();

    layout();

    const [short, long] = document.querySelectorAll('.timeline-section');
    expect(short.classList.contains('is-short')).toBe(true);
    expect(short.style.getPropertyValue('--section-width')).toBe('544px');
    expect(short.querySelector('.photo-card').style.getPropertyValue('--card-width')).toBe('270px');
    expect(long.classList.contains('is-short')).toBe(false);

    short.querySelector('.photo-grid').append(...[1, 2].map(() => long.querySelector('.photo-card').cloneNode()));
    layout();
    expect(short.classList.contains('is-short')).toBe(false);
  });

  it('leaves the comfortable layout alone', async () => {
    document.body.innerHTML = `<div class="photo-gallery"><div class="photo-grid">
      <div class="photo-card" style="--ratio: 1.5"></div></div></div>`;
    const { init } = await load();
    init();
    expect(document.querySelector('.is-laid-out')).toBeNull();
  });
});
