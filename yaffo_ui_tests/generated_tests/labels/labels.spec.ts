import { test, expect, Page, Locator } from '@playwright/test';
import { expectNoPageOverflow } from '../_support/responsive';

type GalleryLabelOption = {
  label: string;
  value: string;
};

const SEARCH = 'a beach';
const NAME = `ui-label-${Date.now()}`;

test.describe.configure({ mode: 'serial' });

/** The label page has looked up the phrase in "Looks for" and drawn the line. */
async function expectMatched(page: Page): Promise<void> {
  await expect(page.locator('#label-save')).toBeEnabled({ timeout: 30_000 });  // the first search loads the model
}

async function openNewLabel(page: Page): Promise<void> {
  await page.goto(`/labels/new?phrase=${encodeURIComponent(SEARCH)}`);
  await expectMatched(page);
}

/** How many photos are above the line. */
async function photosAboveLine(page: Page): Promise<number> {
  return page.locator('#label-photos').evaluate(grid =>
    Array.from(grid.children).findIndex(child => child.classList.contains('label-line')));
}

async function firstGalleryCard(page: Page): Promise<Locator> {
  await page.goto('/');
  const firstCard = page.locator('.photo-card').first();
  await expect(firstCard).toBeVisible();
  return firstCard;
}

async function firstMediaViewUrl(page: Page): Promise<string> {
  const card = await firstGalleryCard(page);
  const onclick = await card.getAttribute('onclick');
  const mediaUrl = onclick?.match(/window\.open\('([^']+)'/)?.[1];
  expect(mediaUrl).toMatch(/\/media\/view\/\d+/);
  return mediaUrl!;
}

async function availableGalleryLabels(page: Page, requestedCount = 2): Promise<GalleryLabelOption[]> {
  await page.goto('/');
  const options = page.locator('.multi-select-option input[name="labels"]');
  const optionCount = await options.count();
  const labels: GalleryLabelOption[] = [];
  for (let index = 0; index < optionCount && labels.length < requestedCount; index += 1) {
    const option = options.nth(index);
    const label = await option.getAttribute('data-label');
    const value = await option.getAttribute('value');
    if (label && value) labels.push({ label, value });
  }
  return labels;
}

test.describe('Labels', () => {
  test('labels_save_edit_and_delete_from_a_search', async ({ page }) => {
    await page.goto('/');
    await page.locator('#photo-search input[name="q"]').fill(SEARCH);
    await page.locator('#photo-search input[name="q"]').press('Enter');
    const saveAsLabel = page.getByRole('link', { name: 'Save as label' });
    await expect(saveAsLabel).toBeVisible({ timeout: 30_000 });
    const found = await page.locator('.photo-card').count();
    await saveAsLabel.click();

    await expectMatched(page);
    await expect(page.locator('#label-count')).toHaveText(String(found));
    await expect(page.locator('#label-name')).toHaveValue(SEARCH);
    await expect(page.locator('#label-phrase')).toHaveValue(SEARCH);
    await page.locator('#label-name').fill(NAME);
    const second = page.locator('.label-photo').nth(1);  // on the page, not of all matches
    const labeled = String(Number(await second.getAttribute('data-index')) + 1);
    await second.click();
    expect(await photosAboveLine(page)).toBe(2);
    await expect(page.locator('#label-count')).toHaveText(labeled);
    await page.locator('#label-save').click();

    await expect(page).toHaveURL(/[?&]q=a(\+|%20)beach/);
    await expect(page.locator('.alert')).toContainText(`${labeled} photos have the label “${NAME}”`);
    await page.getByRole('link', { name: 'Edit label' }).click();
    await expectMatched(page);
    await expect(page.locator('#label-count')).toHaveText(labeled);

    await page.locator('#label-phrase').fill('a birthday cake');
    await page.locator('#label-phrase').press('Enter');
    await expect(page.locator('[data-note="moved"], [data-note="none"]').filter({ visible: true })).toHaveCount(1);
    await page.getByRole('link', { name: 'Cancel' }).click();
    await page.getByRole('link', { name: 'Edit label' }).click();
    await expectMatched(page);
    await expect(page.locator('#label-phrase')).toHaveValue(SEARCH);
    await expect(page.locator('#label-count')).toHaveText(labeled);

    const labelUrl = new URL(page.url()).pathname;
    await page.goto(`/?q=${NAME}&labels=${labelUrl.split('/').pop()}`);
    await expect(page.locator('.active-filters .chip')).toHaveText([new RegExp(NAME)]);  // one chip: the label
    await expect(page.locator('#photo-search input[name="q"]')).toHaveValue('');
    await page.goto(`/?q=${encodeURIComponent(SEARCH)}`);
    await page.getByRole('link', { name: 'Edit label' }).click();
    await expectMatched(page);
    await page.locator('#label-delete').click();
    await page.getByRole('button', { name: 'Delete' }).last().click();
    await expect(page.locator('.alert')).toContainText(`Deleted the label “${NAME}”`);
    await expect(page.getByRole('link', { name: 'Save as label' })).toBeVisible();
  });

  test('labels_page_stays_still_while_the_slider_moves', async ({ page }) => {
    await openNewLabel(page);
    const slider = page.locator('#label-cut');
    const layout = () => page.evaluate(() => [
      window.scrollY, document.querySelector('.label-line')!.getBoundingClientRect().top,
      document.querySelectorAll('.label-photo').length]);
    const [before, box, count] = [await layout(), (await slider.boundingBox())!, await page.locator('#label-count').innerText()];
    const strip = page.locator('#label-strip');
    await expect(strip).toBeHidden();
    await page.mouse.move(box.x + box.width * 0.3, box.y + box.height / 2);
    await page.mouse.down();
    await expect(strip).toBeVisible();
    for (const at of [0.5, 0.7, 0.9]) {
      await page.mouse.move(box.x + box.width * at, box.y + box.height / 2);
      expect(await layout()).toEqual(before);
    }
    await expect(page.locator('#label-count')).not.toHaveText(count);
    await page.mouse.up();
    await expect(strip).toBeHidden();
    await expect(page.locator('.label-line')).toBeInViewport();
    expect((await slider.boundingBox())!.y).toBeCloseTo(box.y, 0);

    const dragged = Number(await page.locator('#label-count').innerText());
    await slider.press('ArrowLeft');
    expect(Number(await page.locator('#label-count').innerText())).toBeLessThan(dragged);
  });

  test('labels_page_refuses_a_duplicate_name', async ({ page }) => {
    const [existing] = await availableGalleryLabels(page, 1);
    await openNewLabel(page);
    await page.locator('#label-name').fill(existing.label.toUpperCase());
    await page.locator('#label-save').click();
    await expect(page.locator('.alert')).toContainText(`You already have a label called “${existing.label}”`);
    await expect(page.locator('#label-name')).toHaveValue(existing.label.toUpperCase());
  });

  test('labels_page_fits_a_phone', async ({ page }) => {
    for (const viewport of [{ width: 320, height: 568 }, { width: 390, height: 844 }]) {
      await page.setViewportSize(viewport);
      await openNewLabel(page);
      await expectNoPageOverflow(page);
      const [line, grid] = await Promise.all([
        page.locator('.label-line').boundingBox(), page.locator('#label-photos').boundingBox()]);
      expect(line!.width).toBeCloseTo(grid!.width, 0);
    }
  });

  test('photo_details_shows_labels_or_no_labels_state', async ({ page }) => {
    const mediaUrl = await firstMediaViewUrl(page);
    await page.goto(mediaUrl);

    const labelsSection = page.locator('.detail-section').filter({ has: page.locator('h3', { hasText: /Labels?/ }) });
    await expect(labelsSection).toBeVisible();

    const chips = labelsSection.locator('.labels-chips .label-chip');
    if (await chips.count() > 0) {
      await expect(labelsSection.locator('h3')).toContainText(/Labels? \(\d+\)/);
      await expect(chips.first()).not.toHaveText('');
    } else {
      await expect(labelsSection.locator('.no-data')).toContainText('No labels');
    }
  });

  test('gallery_filter_by_label_ui_preserves_selected_label_and_match_type', async ({ page }) => {
    const labelNames = await availableGalleryLabels(page, 2);
    test.skip(labelNames.length < 2, 'At least two labels are required to expose the label match type selector.');

    await page.goto('/');
    const wrapper = page.locator('.multi-select-wrapper').filter({
      has: page.locator('input[name="labels"]'),
    });
    await expect(wrapper).toBeVisible();

    await wrapper.locator('.multi-select-header').click();
    for (const { label } of labelNames) {
      const labelName = label;
      await wrapper.locator('.multi-select-option').filter({ hasText: labelName }).locator('input[name="labels"]').check();
    }
    await expect(wrapper.locator('.selected-text')).toContainText(String(labelNames.length));

    await expect(page.locator('#labels-match-type')).toBeVisible();
    await page.locator('#labels-match-type .match-option').filter({ hasText: 'All of these' }).click();
    await Promise.all([
      page.waitForURL(url => url.searchParams.getAll('labels').length >= labelNames.length),
      page.locator('#filter-form button[type="submit"]').click(),
    ]);

    const filteredUrl = new URL(page.url());
    expect(filteredUrl.searchParams.get('labels-match-type')).toBe('all');
    expect(filteredUrl.searchParams.getAll('labels')).toEqual(expect.arrayContaining(labelNames.map(({ value }) => value)));
    for (const { label } of labelNames) {
      const labelName = label;
      await expect(page.locator(`input[name="labels"][data-label="${labelName}"]`)).toBeChecked();
    }
    await page.goto('/');
    await expect(page.locator('.photo-card').first()).toBeVisible();
  });
});
