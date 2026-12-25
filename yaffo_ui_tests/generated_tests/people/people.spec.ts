import { test, expect, Page, Locator } from '@playwright/test';
import {
  CONTRACT_WIDTHS,
  VIEWPORTS,
  expectFitsViewport,
  expectNoPageOverflow,
  expectPanelContract,
  expectRouteFits,
  withTouchContext,
} from '../_support/responsive';

const UNIQ = Date.now();
const LIST_NAME = `SpecTestList-${UNIQ}`;
const ADD_NAME = `SpecTestPerson-${UNIQ}`;
const EDIT_NAME = `SpecTestEdit-${UNIQ}`;
const RENAMED_NAME = `SpecTestRenamed-${UNIQ}`;
const DELETE_NAME = `SpecTestDelete-${UNIQ}`;
const FACES_NAME = `SpecTestFaces-${UNIQ}`;
const MOVE_FROM_NAME = `SpecTestMoveFrom-${UNIQ}`;
const MOVE_TO_NAME = `SpecTestMoveTo-${UNIQ}`;
// One unbroken run of characters — the long-content case a person's name can
// actually produce, and the one that widens a table if nothing breaks it.
const LONG_NAME = `SpecTestUnbrokenPersonName${'x'.repeat(60)}-${UNIQ}`;
const ALL_TEST_NAMES = [LIST_NAME, ADD_NAME, EDIT_NAME, RENAMED_NAME, DELETE_NAME, FACES_NAME, MOVE_FROM_NAME, MOVE_TO_NAME, LONG_NAME];

// Generous per-test budget: the face-assignment waits can sit behind minutes of
// queued model work when the whole suite runs in parallel.
test.describe.configure({ mode: 'serial' });

function flashSuccess(page: Page): Locator {
  return page.locator('.flash-messages .alert-success');
}

function personCard(page: Page, name: string): Locator {
  return page.locator('.people-card').filter({ hasText: name });
}

// The menu opens natively, so wait for the scripts that make its Edit and Delete work.
async function openCardMenu(card: Locator): Promise<void> {
  await expect(card.page().locator('html')).toHaveAttribute('data-app-ready', 'true');
  await card.locator('.people-card-menu summary').click();
}

/**
 * Creates a person through the browser's fetch (which automatically includes
 * the CSRF token via security.js). Navigates to /people first to ensure
 * APP_CONFIG.csrfToken is loaded into the page context.
 */
async function createPersonViaApi(page: Page, name: string): Promise<number> {
  await page.goto('/people');

  const result = await page.evaluate(async (personName) => {
    const response = await fetch('/faces/people/create', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: personName }),
    });
    const body = await response.json().catch(() => null);
    return { status: response.status, ok: response.ok, body };
  }, name);

  expect(result.ok, `Failed to create person "${name}": HTTP ${result.status} ${JSON.stringify(result.body)}`).toBeTruthy();
  return result.body.person_id as number;
}

/**
 * Deletes a person through the browser's fetch (includes CSRF token via
 * security.js). NOTE: fetch() follows redirects silently, which consumes
 * any server-side flash message. Use this for cleanup only — the
 * people_can_delete_person test body confirms through the real dialog instead
 * so the flash message renders on the navigated page.
 */
async function deletePersonViaApi(page: Page, personId: number): Promise<void> {
  await page.evaluate(async (id) => {
    await fetch(`/people/${id}/delete`, { method: 'POST' });
  }, personId);
}

// Pick an option from the custom searchable-select widget that wraps a native
// <select> (the native element is display:none, so selectOption won't work).
async function pickSearchableOption(scope: Locator, selectSelector: string, optionText: string): Promise<void> {
  const wrapper = scope.locator(`${selectSelector} + .searchable-select-wrapper`);
  await wrapper.locator('.searchable-select-display').click();
  await wrapper.locator('.searchable-select-option').filter({ hasText: optionText }).first().click();
}

// Type into the intl-date-input's visible field and blur so the component parses
// the locale-formatted text into the hidden ISO input the form actually submits.
async function setBirthdate(scope: Locator, visibleInputId: string, localeText: string, expectedIso: string): Promise<void> {
  const visible = scope.locator(`#${visibleInputId}`);
  await visible.fill(localeText);
  await visible.blur();
  await expect(scope.locator('.intl-date-input-control input[name="birthdate"]')).toHaveValue(expectedIso);
}

// The ids of all currently unassigned faces. Grouping by people at the strictest
// threshold puts every face in a rendered group (including DBSCAN noise), making
// this helper independent of the fixture's similarity distribution.
async function unassignedFaceIdsByGroup(page: Page): Promise<number[][]> {
  await page.goto('/faces?group_by=people&threshold=100');
  await expect(page.locator('.main-content')).toBeVisible();
  const groups = page.locator('.suggestion-group');
  const byGroup: number[][] = [];
  for (let i = 0; i < await groups.count(); i += 1) {
    const json = await groups.nth(i).getAttribute('data-faces');
    if (!json) continue;
    byGroup.push((JSON.parse(json) as { id: number }[]).map(face => face.id));
  }
  return byGroup;
}

async function unassignedFaceIds(page: Page): Promise<number[]> {
  return (await unassignedFaceIdsByGroup(page)).flat();
}

// Each suite runs against its own disposable sandbox. A loose similarity cluster
// can contain the whole pool, so it must not be excluded from setup choices.
async function pickPoolFaceId(page: Page): Promise<number> {
  const byGroup = await unassignedFaceIdsByGroup(page);
  const candidates = byGroup.flat();
  expect(candidates.length, 'expected an unassigned face in this suite’s sandbox').toBeGreaterThan(0);
  return candidates[candidates.length - 1];
}

// Face assignment runs as a background task behind the shared taskq worker;
// parallel suites can queue slow model work ahead of it, so poll generously.
async function waitForFaceAssigned(page: Page, personId: number, faceId: number): Promise<void> {
  await expect(async () => {
    await page.goto(`/people/${personId}/faces`);
    await expect(page.locator(`[data-face-id="${faceId}"]`)).toBeVisible({ timeout: 1000 });
  }).toPass({ timeout: 20_000 });
}

async function waitForFaceBackInPool(page: Page, faceId: number): Promise<void> {
  await expect(async () => {
    const ids = await unassignedFaceIds(page);
    expect(ids).toContain(faceId);
  }).toPass({ timeout: 20_000 });
}

/**
 * Assigns a face to a person through the browser's fetch (includes CSRF token).
 * The server enqueues a background task, so completion is asynchronous —
 * use waitForFaceAssigned() before depending on the result.
 */
async function assignFaceToPersonViaApi(page: Page, faceId: number, personId: number): Promise<void> {
  const result = await page.evaluate(async (params) => {
    const response = await fetch('/api/faces', {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ids: [params.faceId], person_id: params.personId }),
    });
    return { ok: response.ok, status: response.status };
  }, { faceId, personId });
  expect(result.ok, `Failed to assign face ${faceId} to person ${personId}: HTTP ${result.status}`).toBeTruthy();
}

// UI delete used by afterAll cleanup: people list -> Delete -> global confirm.
async function deletePersonByNameUI(page: Page, name: string): Promise<void> {
  await page.goto('/people');
  const card = personCard(page, name);
  if (await card.count() === 0) return;
  await openCardMenu(card);
  await card.locator('[data-action="delete"]').click();
  await page.locator('#confirm-dialog-confirm').click();
  await expect(personCard(page, name)).toHaveCount(0);
}

test.describe('People', () => {
  test.afterAll(async ({ browser }) => {
    const baseURL = process.env.BASE_URL || 'http://127.0.0.1:5001';
    const context = await browser.newContext({ baseURL });
    const page = await context.newPage();
    for (const name of ALL_TEST_NAMES) {
      await deletePersonByNameUI(page, name).catch(() => {});
    }
    await context.close();
  });

  test('people_list_displays_all_people', async ({ page }) => {
    const personId = await createPersonViaApi(page, LIST_NAME);

    await page.goto('/people');
    await expect(page.locator('.page-header')).toContainText('People');

    // A fresh person has no photos; Edit and Delete are in the card's menu.
    const card = personCard(page, LIST_NAME);
    await expect(card.locator('a.person-name')).toHaveText(LIST_NAME);
    await expect(card.locator('.person-photos')).toHaveText(/^0/);
    await expect(card.locator('[data-action="edit"]')).toBeHidden();
    await openCardMenu(card);
    await expect(card.locator('[data-action="edit"]')).toBeVisible();
    await expect(card.locator('[data-action="delete"]')).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(card.locator('[data-action="edit"]')).toBeHidden();

    // Searching narrows the cards by name.
    const search = page.getByRole('searchbox', { name: 'Search people…' });
    await search.fill(LIST_NAME.toLowerCase());
    await expect(page.locator('.people-card:visible')).toHaveCount(1);
    await expect(card).toBeVisible();
    await search.fill('nobody has this name');
    await expect(page.locator('.people-card:visible')).toHaveCount(0);
    await expect(page.locator('.people-search-empty')).toBeVisible();

    // Note: the "No people yet" empty state only renders with zero people in the
    // database; concurrent suites create people at will, so it is not asserted here.

    await deletePersonViaApi(page, personId);
  });

  test('people_can_add_new_person', async ({ page }) => {
    await page.goto('/people');
    await page.locator('.js-add-person').first().click();
    const modal = page.locator('#addModal');
    await expect(modal).toHaveClass(/active/);

    // Name, Birthdate, and Gender fields are present.
    await expect(modal.locator('#addPersonName')).toBeVisible();
    await expect(modal.locator('#addPersonBirthdate')).toBeVisible();
    await expect(modal.locator('select[name="gender"] + .searchable-select-wrapper')).toBeVisible();

    await modal.locator('#addPersonName').fill(ADD_NAME);
    await pickSearchableOption(modal, 'select[name="gender"]', 'Male');
    await setBirthdate(modal, 'addPersonBirthdate', '01/15/1990', '1990-01-15');

    await modal.locator('button[type="submit"]').click();
    // Flash text is locale-dependent (a parallel suite may briefly switch the
    // app language); the interpolated person name is stable in every locale.
    await expect(flashSuccess(page)).toContainText(ADD_NAME);
    await expect(personCard(page, ADD_NAME)).toHaveCount(1);

    // Cleanup: remove the created person.
    const editLink = personCard(page, ADD_NAME).locator('[data-action="edit"]');
    const personId = Number(await editLink.getAttribute('data-person-id'));
    await deletePersonViaApi(page, personId);
  });

  // The seed stores the suggestions. Never submits: saving or dismissing would take faces
  // other specs need (tests/yaffo/routes/test_people_suggestions.py covers both).
  test('people_suggests_unknown_faces_to_name', async ({ page }) => {
    await page.goto('/people');
    const first = page.locator('.people-suggestion').first();
    const face = first.locator('.face').first();
    await expect(face.locator('img')).toBeVisible();
    await first.getByLabel('More actions').click();
    await expect(first.getByRole('button', { name: "Don't suggest again" })).toBeVisible();
    await page.keyboard.press('Escape');

    // A name that isn't listed can be added, and only then can it be saved.
    const save = first.getByRole('button', { name: 'Save' });
    await expect(save).toBeDisabled();
    await first.locator('.searchable-select-display').click();
    await first.locator('.searchable-select-search').fill('Somebody New');
    await page.keyboard.press('Enter');
    await expect(first.locator('.searchable-select-text')).toHaveText('Somebody New');
    await expect(save).toBeEnabled();
    await expect(first.locator('.people-suggestion-name')).toHaveAttribute('action', /\/people\/suggestions\/\d+\/name$/);

    // Pointing at a face shows the photo it came from, with the face outlined.
    await face.hover();
    const preview = page.locator('.face-tooltip');
    await expect(preview.locator('.face-source-region')).toBeVisible();
    await page.mouse.move(0, 0);
    await expect(preview).not.toHaveClass(/visible/);
  });

  // Closes without saving, for the same reason as above.
  test('people_checks_every_face_of_a_suggestion', async ({ page }) => {
    await page.goto('/people');
    await page.locator('.people-suggestion').first().getByRole('button', { name: 'See all faces' }).click();
    const dialog = page.locator('#suggestionModal');
    const faces = dialog.locator('.suggestion-face');
    await expect(faces.first()).toBeVisible();
    const total = await faces.count();
    await expect(dialog.locator('.suggestion-face.selected')).toHaveCount(total);
    await expect(dialog.locator('.face-preview-button').first()).toBeHidden();

    // The tick is drawn over the face, and has to be as clickable as the rest of it.
    await faces.first().click({ position: { x: 14, y: 14 } });
    await expect(dialog.locator('.suggestion-face.selected')).toHaveCount(total - 1);
    await expect(dialog.locator('.suggestion-count')).toHaveText(`${total - 1} of ${total} faces selected`);

    // The list of names has to be inside the dialog, which would cut it off.
    await dialog.locator('.searchable-select-display').click();
    const list = (await dialog.locator('.searchable-select-dropdown').boundingBox())!;
    const box = (await dialog.locator('.modal-content').boundingBox())!;
    expect(list.y).toBeGreaterThanOrEqual(box.y);
    expect(list.y + list.height).toBeLessThanOrEqual(box.y + box.height);
    await page.keyboard.press('Escape');
    await expect(dialog).toHaveClass(/active/);

    await dialog.getByRole('button', { name: 'Close' }).click();
    await expect(dialog).not.toHaveClass(/active/);
  });

  test('people_can_edit_person', async ({ page }) => {
    const personId = await createPersonViaApi(page, EDIT_NAME);

    await page.goto('/people');
    await openCardMenu(personCard(page, EDIT_NAME));
    await personCard(page, EDIT_NAME).locator('[data-action="edit"]').click();
    const modal = page.locator('#editModal');
    await expect(modal).toHaveClass(/active/);

    // The edit modal is pre-populated with the person's current details.
    await expect(modal.locator('#editPersonName')).toHaveValue(EDIT_NAME);

    await modal.locator('#editPersonName').fill(RENAMED_NAME);
    await pickSearchableOption(modal, 'select[name="gender"]', 'Female');
    await setBirthdate(modal, 'editPersonBirthdate', '03/20/1985', '1985-03-20');
    await modal.locator('button[type="submit"]').click();

    await expect(flashSuccess(page)).toContainText(RENAMED_NAME);
    await expect(personCard(page, RENAMED_NAME)).toHaveCount(1);
    await expect(personCard(page, EDIT_NAME)).toHaveCount(0);

    // The saved details round-trip: reopening the modal shows them.
    await openCardMenu(personCard(page, RENAMED_NAME));
    await personCard(page, RENAMED_NAME).locator('[data-action="edit"]').click();
    await expect(modal.locator('#editPersonName')).toHaveValue(RENAMED_NAME);
    await expect(modal.locator('select[name="gender"]')).toHaveValue('0');
    await expect(modal.locator('.intl-date-input-control input[name="birthdate"]')).toHaveValue('1985-03-20');
    await modal.locator('.modal-actions [name="cancel"]').click();

    await deletePersonViaApi(page, personId);
  });

  test('people_can_delete_person', async ({ page }) => {
    const personId = await createPersonViaApi(page, DELETE_NAME);
    const faceId = await pickPoolFaceId(page);
    await assignFaceToPersonViaApi(page, faceId, personId);
    await waitForFaceAssigned(page, personId, faceId);

    await page.goto('/people');

    // Clicking delete shows the confirmation dialog.
    await openCardMenu(personCard(page, DELETE_NAME));
    await personCard(page, DELETE_NAME).locator('[data-action="delete"]').click();
    const dialog = page.locator('#global-confirm-dialog');
    await expect(dialog).toHaveClass(/active/);
    await expect(dialog).toContainText(DELETE_NAME);

    // Confirm through the real dialog: people/list.js submits its own form, which
    // must carry the CSRF token or the server answers "Request not verified".
    await page.locator('#confirm-dialog-confirm').click();

    // The delete redirects back to /people with the flash message rendered.
    await page.waitForURL('**/people');
    await expect(flashSuccess(page)).toContainText(DELETE_NAME);
    await expect(personCard(page, DELETE_NAME)).toHaveCount(0);

    // The person's face returns to the unassigned pool.
    await waitForFaceBackInPool(page, faceId);
  });

  test('people_can_view_and_remove_faces', async ({ page }) => {
    const personId = await createPersonViaApi(page, FACES_NAME);
    const faceId = await pickPoolFaceId(page);
    await assignFaceToPersonViaApi(page, faceId, personId);
    await waitForFaceAssigned(page, personId, faceId);

    // The people list reflects the assignment.
    await page.goto('/people');
    await expect(personCard(page, FACES_NAME).locator('.person-photos')).toHaveText(/^1/);

    // The person's faces view shows the assigned face thumbnail.
    await personCard(page, FACES_NAME).locator('a.person-name').click();
    const card = page.locator(`.face-card[data-face-id="${faceId}"]`);
    await expect(card).toBeVisible();
    await expect(card.locator('img')).toBeVisible();

    // Select the face and remove it from the person (confirm dialog in between).
    await card.click();
    await expect(card).toHaveClass(/selected/);
    await page.locator('#remove-selected-faces').click();
    await expect(page.locator('#global-confirm-dialog')).toHaveClass(/active/);
    await page.locator('#confirm-dialog-confirm').click();

    // "Person updated" carries no interpolated values, so only the success
    // category is locale-independent; the empty state is asserted structurally.
    await expect(flashSuccess(page)).toBeVisible();
    await expect(page.locator('.empty-state')).toBeVisible();
    await expect(page.locator('.face-card')).toHaveCount(0);

    // The face count decreases and the face is available for assignment again.
    await page.goto('/people');
    await expect(personCard(page, FACES_NAME).locator('.person-photos')).toHaveText(/^0/);
    await waitForFaceBackInPool(page, faceId);

    await deletePersonViaApi(page, personId);
  });

  test('people_can_move_faces_to_another_person', async ({ page }) => {
    const fromId = await createPersonViaApi(page, MOVE_FROM_NAME);
    const toId = await createPersonViaApi(page, MOVE_TO_NAME);
    const faceId = await pickPoolFaceId(page);
    await assignFaceToPersonViaApi(page, faceId, fromId);
    await waitForFaceAssigned(page, fromId, faceId);

    // Select the face, pick the other person in the searchable picker, move it.
    const card = page.locator(`.face-card[data-face-id="${faceId}"]`);
    await card.click();
    await expect(card).toHaveClass(/selected/);
    // The open picker must not be clipped by the short Actions panel (it once was,
    // with a scrollbar on the panel): its last option is really drawn on top.
    const picker = page.locator('#move-form .searchable-select-wrapper');
    await picker.locator('.searchable-select-display').click();
    const lastOption = picker.locator('.searchable-select-option').last();
    await expect(lastOption).toBeVisible();
    expect(await lastOption.evaluate((option) => {
      const box = option.getBoundingClientRect();
      const hit = document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2);
      return option === hit || option.contains(hit);
    })).toBe(true);
    await picker.locator('.searchable-select-display').click();  // close; the helper reopens it
    await pickSearchableOption(page.locator('#move-form'), '#move-target-person', MOVE_TO_NAME);
    await expect(page.locator('#move-target-person')).toHaveValue(String(toId));
    await page.locator('#move-selected-faces').click();
    await expect(page.locator('#global-confirm-dialog')).toHaveClass(/active/);
    await expect(page.locator('#global-confirm-dialog')).toContainText(MOVE_TO_NAME);
    await page.locator('#confirm-dialog-cancel').click();
    await expect(card).toHaveClass(/selected/);
    await page.reload();
    await expect(card).toBeVisible();
    await card.click();
    await pickSearchableOption(page.locator('#move-form'), '#move-target-person', MOVE_TO_NAME);
    await page.locator('#move-selected-faces').click();
    await expect(page.locator('#global-confirm-dialog')).toHaveClass(/active/);
    await page.locator('#confirm-dialog-confirm').click();

    // The move is synchronous: the face leaves this person and is the other's now.
    await expect(flashSuccess(page)).toBeVisible();
    await expect(page.locator('.face-card')).toHaveCount(0);
    await page.goto(`/people/${toId}/faces`);
    await expect(page.locator(`.face-card[data-face-id="${faceId}"]`)).toBeVisible();

    // Deleting the person unassigns the face, restoring the shared pool.
    await deletePersonViaApi(page, toId);
    await deletePersonViaApi(page, fromId);
    await waitForFaceBackInPool(page, faceId);
  });

  test('people_can_show_likely_misassigned_or_unmatched_faces', async ({ page }) => {
    // Read-only: whatever the fixture's people look like, each "Show" option must
    // render checked, explain itself through an info tip, and list only its faces.
    const personId = await firstPersonId(page);
    const option = (value: string) => page.locator(`input[name="show"][value="${value}"]`);

    await page.goto(`/people/${personId}/faces`);
    await expect(option('all')).toBeChecked();
    await expect(page.locator('.show-filter .filter-option-row .help-tip[data-tooltip]')).toHaveCount(3);
    await expect(page.locator('.face-closer-to')).toHaveCount(0);

    await option('misassigned').check();
    await page.locator('#filter-form button[type="submit"]').click();
    await expect(page).toHaveURL(/show=misassigned/);
    await expect(option('misassigned')).toBeChecked();
    const flagged = page.locator('.face-card');
    if (await flagged.count() === 0) {
      await expect(page.locator('.empty-state')).toBeVisible();
    } else {
      await expect(flagged.locator('.face-closer-to')).toHaveCount(await flagged.count());
    }

    await option('nobody').check();
    await page.locator('#filter-form button[type="submit"]').click();
    await expect(page).toHaveURL(/show=nobody/);
    await expect(option('nobody')).toBeChecked();
    await expect(page.locator('.face-closer-to')).toHaveCount(0);
    if (await page.locator('.face-card').count() === 0) {
      await expect(page.locator('.empty-state')).toBeVisible();
    }
    await option('all').check();
    await page.locator('#filter-form button[type="submit"]').click();
    await expect(page).toHaveURL(/show=all/);
    await expect(option('all')).toBeChecked();
  });
});

// ---------------------------------------------------------------------------
// Responsive behaviour of the people family (P3). The shell contract itself is
// exercised on Home; these cases are about this family's own narrow-screen
// behaviour. Contract assertions are imported from _support/responsive.ts.
// ---------------------------------------------------------------------------

/**
 * A person id for the person-faces route. Prefers someone who actually has faces
 * so the gallery, not the empty state, is what gets measured; falls back to the
 * first row when the parallel suites have emptied everyone out.
 */
async function firstPersonId(page: Page): Promise<number> {
  await page.goto('/people');
  const rows = page.locator('.people-card');
  await expect(rows.first()).toBeAttached();
  const candidates = await rows.evaluateAll(elements => elements.map((row) => {
    const href = row.querySelector('a.person-name')?.getAttribute('href') ?? '';
    const photos = Number(row.querySelector('.person-photos')?.textContent?.replace(/\D/g, '') || '0');
    return { id: Number(href.match(/\/people\/(\d+)\/faces/)?.[1] ?? 0), photos };
  }));
  const withPhotos = candidates.filter(candidate => candidate.id && candidate.photos > 0);
  const chosen = withPhotos.sort((a, b) => b.photos - a.photos)[0] ?? candidates.find(c => c.id);
  expect(chosen, 'expected at least one person on the people list').toBeTruthy();
  return chosen!.id;
}

test.describe('People — responsive', () => {
  test('the people list renders without page-level overflow at every contract width', async ({ page }) => {
    for (const width of CONTRACT_WIDTHS) {
      await page.setViewportSize({ width, height: 900 });
      await expectRouteFits(page, '/people');
    }
    await page.setViewportSize(VIEWPORTS.narrowLandscape);
    await expectRouteFits(page, '/people');
  });

  test('a face preview holds still at the bottom of a short page', async ({ page }) => {
    // Regression: the hidden preview made the page taller and could cover the face, so
    // showing it moved the face from under the pointer, hid it, and began again.
    for (const viewport of [{ width: 1240, height: 500 }, { width: 820, height: 600 }]) {
      await page.setViewportSize(viewport);
      await page.goto('/people');
      await expect(page.locator('html')).toHaveAttribute('data-app-ready', 'true');
      await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
      const preview = page.locator('.face-tooltip');
      await preview.evaluate((element) => {
        element.dataset.changes = '0';
        new MutationObserver((changes) => {
          element.dataset.changes = String(Number(element.dataset.changes) + changes.length);
        }).observe(element, { attributes: true, attributeFilter: ['class'] });
      });

      const face = await page.locator('.people-suggestion').first().locator('.face').nth(2).boundingBox();
      await page.mouse.move(face!.x + face!.width / 2, face!.y + face!.height / 2);
      await expect(preview.locator('.face-source-region')).toBeVisible();
      await page.waitForTimeout(500);
      await expect(preview).toHaveClass(/visible/);
      expect(Number(await preview.getAttribute('data-changes'))).toBeLessThanOrEqual(2);

      // It fades out in place rather than jumping to a corner first.
      const shown = await preview.boundingBox();
      await page.mouse.move(0, 0);
      await expect(preview).not.toHaveClass(/visible/);
      expect(await preview.boundingBox()).toEqual(shown);
    }
  });

  test('a phone pages through two suggestions at a time and opens the photo in a dialog', async ({ page }) => {
    await page.setViewportSize(VIEWPORTS.narrow);
    await page.goto('/people');
    const suggestions = page.locator('.people-suggestion');
    const total = await suggestions.count();
    expect(total, 'the seed stores more than two suggestions').toBeGreaterThan(2);
    await expect(suggestions.nth(1)).toBeVisible();
    await expect(suggestions.nth(2)).toBeHidden();

    const nav = page.locator('.people-suggestions .page-navigation');
    await nav.getByRole('button', { name: 'Next' }).click();
    await expect(suggestions.first()).toBeHidden();
    await expect(suggestions.nth(2)).toBeVisible();
    await expectNoPageOverflow(page);
    await nav.getByRole('button', { name: 'Previous' }).click();

    await suggestions.first().locator('.face').first().click();
    await expect(page.locator('.face-preview-modal')).toHaveClass(/active/);
    await expectFitsViewport(page, '.face-preview-modal .modal-content');
    await page.locator('.face-preview-modal-close').click();
    await expect(page.locator('.face-preview-modal')).not.toHaveClass(/active/);
  });

  test('a long unbroken person name does not widen the people list', async ({ page }) => {
    const personId = await createPersonViaApi(page, LONG_NAME);
    try {
      for (const width of [320, 390, 768, 1440]) {
        await page.setViewportSize({ width, height: 900 });
        await page.goto('/people');
        await expect(personCard(page, LONG_NAME)).toHaveCount(1);
        await expectNoPageOverflow(page);
      }

      // Regression: the same name is interpolated into the person-faces heading
      // AND into that page's empty-state sentence ("No faces have been assigned
      // to <name> yet."). The unbroken run there set the page's minimum width —
      // 672px at a 320px viewport — until both were made breakable.
      await page.setViewportSize(VIEWPORTS.minimum);
      await page.goto(`/people/${personId}/faces`);
      await expect(page.locator('.page-header h1')).toContainText('SpecTestUnbrokenPersonName');
      await expect(page.locator('.empty-state p')).toContainText('SpecTestUnbrokenPersonName');
      await expectNoPageOverflow(page);
    } finally {
      await deletePersonViaApi(page, personId);
    }
  });

  test('the add-person dialog fits a 320px viewport and keeps its body as the only scroll region', async ({ page }) => {
    await page.setViewportSize(VIEWPORTS.minimum);
    await page.goto('/people');
    await page.locator('.js-add-person').first().click();

    const modal = page.locator('#addModal');
    await expect(modal).toHaveClass(/active/);
    await expectFitsViewport(page, '#addModal .modal-content');

    const body = await modal.locator('.modal-body').evaluate(element => ({
      clientWidth: element.clientWidth,
      scrollWidth: element.scrollWidth,
    }));
    expect(body.scrollWidth).toBeLessThanOrEqual(body.clientWidth + 1);

    // Footer actions stack rather than overflowing, and stay full-size targets.
    const actions = await modal.locator('.modal-actions button').evaluateAll(
      buttons => buttons.map(button => button.getBoundingClientRect()),
    );
    for (const box of actions) {
      expect(box.height).toBeGreaterThanOrEqual(40);
      expect(box.right).toBeLessThanOrEqual(320 + 1);
    }
    await expectNoPageOverflow(page);
  });

  test('an in-progress add-person edit survives a resize through the breakpoint', async ({ page }) => {
    await page.setViewportSize(VIEWPORTS.narrow);
    await page.goto('/people');
    await page.locator('.js-add-person').first().click();

    const modal = page.locator('#addModal');
    await expect(modal).toHaveClass(/active/);
    await modal.locator('#addPersonName').fill('HalfTypedPerson');

    await page.setViewportSize(VIEWPORTS.desktop);
    // Nothing reloads, so the dialog and the half-typed name are both still there.
    await expect(modal).toHaveClass(/active/);
    await expect(modal.locator('#addPersonName')).toHaveValue('HalfTypedPerson');
    await expectFitsViewport(page, '#addModal .modal-content');

    await modal.locator('.modal-actions [name="cancel"]').click();
  });

  test('the Actions panel stays in view while the faces grid scrolls', async ({ page }) => {
    // The sidebar column sticks and scrolls as one; Actions used to scroll away while
    // only Filters stuck.
    await page.setViewportSize({ width: 1440, height: 420 });  // short, so a few faces scroll
    const personId = await firstPersonId(page);
    await page.goto(`/people/${personId}/faces?page-size=1000`);
    await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
    const scrolled = await page.evaluate(() => window.scrollY);
    test.skip(scrolled < 200, 'not enough faces in the fixture to scroll the page');

    const actions = await page.locator('#person-faces-actions').boundingBox();
    expect(actions).not.toBeNull();
    expect(actions!.y).toBeGreaterThanOrEqual(0);
    expect(actions!.y).toBeLessThan(420);
    await expect(page.locator('#move-selected-faces')).toBeInViewport();
  });

  test('the person faces route renders without page-level overflow at every contract width', async ({ page }) => {
    const personId = await firstPersonId(page);
    for (const width of CONTRACT_WIDTHS) {
      await page.setViewportSize({ width, height: 900 });
      await expectRouteFits(page, `/people/${personId}/faces`);
    }
  });

  test('the person faces Actions panel satisfies the peer-panel contract', async ({ page }) => {
    const personId = await firstPersonId(page);
    await expectPanelContract(page, {
      route: `/people/${personId}/faces`,
      panelId: 'person-faces-actions',
    });
  });

  test('the person faces Filters panel satisfies the peer-panel contract', async ({ page }) => {
    const personId = await firstPersonId(page);
    await expectPanelContract(page, {
      route: `/people/${personId}/faces`,
      panelId: 'person-faces-filters',
    });
  });

  test('person faces declares Actions and Filters as peers of Menu, Actions first', async ({ page }) => {
    const personId = await firstPersonId(page);
    await page.setViewportSize(VIEWPORTS.narrow);
    await page.goto(`/people/${personId}/faces`);

    const toggleIds = await page.locator('[data-nav-panel-toggle], #nav-menu-toggle').evaluateAll(
      elements => elements.map(element => element.id),
    );
    expect(toggleIds).toEqual([
      'person-faces-actions-toggle',
      'person-faces-filters-toggle',
      'nav-menu-toggle',
    ]);

    // A filter value entered on narrow survives the trip back to desktop.
    await page.locator('#person-faces-filters-toggle').click();
    await page.locator('#person-faces-filters input[name="min_similarity"]').first().fill('42');
    await page.setViewportSize(VIEWPORTS.desktop);
    await expect(page.locator('#person-faces-filters input[name="min_similarity"]').first()).toHaveValue('42');
    await expectNoPageOverflow(page);
  });

  test('the person face gallery keeps its selection controls usable with a coarse pointer', async ({ browser }) => {
    const setup = await browser.newContext({ baseURL: process.env.BASE_URL || 'http://127.0.0.1:5001' });
    const setupPage = await setup.newPage();
    const personId = await firstPersonId(setupPage);
    await setup.close();

    await withTouchContext(browser, VIEWPORTS.narrow, async (page) => {
      await page.goto(`/people/${personId}/faces`);
      await expectNoPageOverflow(page);

      const cards = page.locator('.face-card');
      if (await cards.count() === 0) {
        // No assigned faces for this person: the empty state is the whole page,
        // and there is nothing further to exercise here.
        await expect(page.locator('.empty-state')).toBeVisible();
        return;
      }

      // Select all / Clear selection are real touch targets, not 16px links.
      for (const id of ['select-all', 'deselect-all']) {
        const box = await page.locator(`#${id}`).boundingBox();
        expect(box!.height, `#${id} is too small to tap`).toBeGreaterThanOrEqual(44);
      }

      // Tapping a card selects it — the card hover lift is not the affordance.
      const card = cards.first();
      await card.tap();
      await expect(card).toHaveClass(/selected/);
      await page.locator('#deselect-all').tap();
      await expect(card).not.toHaveClass(/selected/);
      await expectNoPageOverflow(page);
    });
  });
});
