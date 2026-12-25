import { test, expect, Page } from '@playwright/test';
import { expectNoPageOverflow } from '../_support/responsive';

const SEARCH = 'playing volleyball';
const FIRST_SEARCH = 30_000;  // loads the model

const searchBox = (page: Page) => page.locator('#photo-search input[name="q"]');
const chips = (page: Page) => page.locator('.active-filters a.chip');
const cards = (page: Page) => page.locator('.photo-card');

async function search(page: Page, text: string): Promise<void> {
  await searchBox(page).fill(text);
  await searchBox(page).press('Enter');
  await page.waitForURL(url => url.searchParams.get('q') === text, { timeout: FIRST_SEARCH });
}

/** The ids of the photos shown, in order. */
async function shown(page: Page): Promise<string[]> {
  return cards(page).locator('img').evaluateAll(images =>
    images.map(image => /\/media\/(\d+)\//.exec(image.getAttribute('src') ?? '')?.[1])
      .filter((id): id is string => id !== undefined));
}

test.describe('Photo search', () => {
  test('search_finds_photos_by_description', async ({ page }) => {
    await page.goto('/?view=grid&density=comfortable');
    const all = await cards(page).count();
    await search(page, SEARCH);
    await expect(chips(page)).toHaveText([/“playing volleyball”/]);
    const found = await shown(page);
    expect(found.length).toBeGreaterThan(0);
    expect(found.length).toBeLessThan(all);
    for (const id of found) {
      const details = await page.request.get(`/media/view/${id}`);
      expect(await details.text()).toContain('volleyball');  // its file name
    }

    await page.goto(`/?view=timeline&q=${encodeURIComponent(SEARCH)}`);
    await expect(cards(page)).toHaveCount(found.length);
    expect((await shown(page)).sort()).toEqual([...found].sort());
    await page.goto('/?view=grid');  // the view is remembered
  });

  test('search_applies_with_the_filters', async ({ page }) => {
    await page.goto('/?year=2015');
    await expect(chips(page)).toHaveText([/2015/]);
    await search(page, SEARCH);
    await expect(chips(page)).toHaveText([/“playing volleyball”/, /2015/]);
    await expect(page.getByText('No good matches with these filters')).toBeVisible();
    await expect(cards(page)).toHaveCount(0);

    await page.getByRole('link', { name: 'Search all photos' }).click();
    await expect(chips(page)).toHaveText([/“playing volleyball”/]);
    await expect(cards(page).first()).toBeVisible();

    await chips(page).first().click();
    await expect(page.locator('.active-filters')).toHaveCount(0);
    await expect(searchBox(page)).toHaveValue('');
  });

  test('search_says_when_nothing_fits', async ({ page }) => {
    await page.goto('/');
    await search(page, 'elephant');
    await expect(page.getByText('No good matches', { exact: true }).first()).toBeVisible();
    await expect(cards(page)).toHaveCount(0);
    await expect(page.getByRole('link', { name: 'Save as label' })).toHaveCount(0);
  });

  test('search_suggests_labels', async ({ page }) => {
    await page.goto('/');
    const suggestions = page.locator('#photo-search-suggestions');
    await searchBox(page).pressSequentially('bea');
    await expect(suggestions.locator('[data-name="beach"]')).toBeVisible();
    await searchBox(page).press('ArrowDown');
    await searchBox(page).press('Enter');
    await page.waitForURL(url => url.searchParams.getAll('labels').length === 1);
    await expect(chips(page)).toHaveText([/^\s*beach/]);
    await expect(searchBox(page)).toHaveValue('');

    await searchBox(page).pressSequentially('bea');
    await expect(suggestions).toBeVisible();
    await searchBox(page).press('Escape');
    await expect(suggestions).toBeHidden();
    await expect(searchBox(page)).toHaveValue('bea');
  });

  for (const viewport of [{ width: 320, height: 568 }, { width: 390, height: 844 }]) {
    test(`search_fits_a_phone at ${viewport.width}px`, async ({ page }) => {
      await page.setViewportSize(viewport);
      await page.goto('/');
      await search(page, SEARCH);
      await expect(cards(page).first()).toBeVisible();
      await expect(searchBox(page)).toBeInViewport();
      await expect(page.locator('#photo-search button')).toBeInViewport({ ratio: 1 });
      await expectNoPageOverflow(page);
    });
  }
});
