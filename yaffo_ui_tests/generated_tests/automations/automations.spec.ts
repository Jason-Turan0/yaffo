import { VIEWPORTS, expectNoPageOverflow, expectFitsViewport, expectPanelContract, withTouchContext } from '../_support/responsive';
import { test, expect, Page, Locator } from '@playwright/test';

type DryRunAction = {
  name: string;
  summary: string;
  args?: unknown[];
};

type DryRunPayload = {
  success: boolean;
  code_source: string;
  context: { media_item_ids?: number[] };
  actions: DryRunAction[];
  error?: string;
  value?: unknown;
};

const CUSTOM_AUTOMATION_NAME = `UI Test Automation ${Date.now()}`;

// Shared across the serial suite: the slug of the custom automation created in the
// first test and deleted in the last one.
let customSlug: string | null = null;

test.describe.configure({ mode: 'serial' });

async function openAutomation(page: Page, slug: string): Promise<void> {
  await page.goto(`/utilities/automations/${slug}`);
  await expect(page.locator('.page-header')).toBeVisible();
}

function automationsSidebar(page: Page): Locator {
  return page.locator('nav.utilities-sidebar').filter({
    has: page.locator('h2', { hasText: 'Automations' }),
  });
}

function enableSwitch(page: Page): Locator {
  // The header's on/off switch (components/switch.html): its state is aria-checked.
  return page.locator('.automation-actions [role="switch"]');
}

// Flip the enable switch and follow the HX-Refresh reload through: wait for the
// POST to actually fire, for the state to flip, and for the reloaded document to
// reach 'load' — htmx re-binds on DOMContentLoaded, so clicking again earlier can hit
// an unbound control and silently do nothing.
async function toggleEnabledTo(page: Page, expectedChecked: 'true' | 'false'): Promise<void> {
  await Promise.all([
    page.waitForResponse(response =>
      response.url().includes('/enabled') && response.request().method() === 'POST'),
    enableSwitch(page).click(),
  ]);
  await expect(enableSwitch(page)).toHaveAttribute('aria-checked', expectedChecked, { timeout: 15_000 });
  await page.waitForLoadState('load');
}

function triggerAddArea(page: Page): Locator {
  return page.locator('#automation-triggers .automation-trigger-add');
}

function triggerRows(page: Page, kind: 'Schedule' | 'Event'): Locator {
  return page.locator('.automation-trigger-row').filter({
    has: page.locator('.automation-trigger-kind', { hasText: kind }),
  });
}

// Create the shared custom automation through the sidebar's "New automation" modal
// if this suite hasn't already; returns its slug.
async function ensureCustomAutomation(page: Page): Promise<string> {
  if (customSlug) return customSlug;
  await page.goto('/utilities/automations');
  await page.locator('#new-automation-button').click();
  const modal = page.locator('#newAutomationModal');
  await expect(modal).toHaveClass(/active/);
  await modal.locator('#new-automation-name').fill(CUSTOM_AUTOMATION_NAME);
  await modal.locator('button[type="submit"]').click();
  await expect(page.locator('.page-header')).toContainText(CUSTOM_AUTOMATION_NAME);
  customSlug = new URL(page.url()).pathname.split('/').pop()!;
  return customSlug;
}

async function readAssignFacesThreshold(page: Page): Promise<string> {
  await openAutomation(page, 'auto_assign_faces');
  const panel = page.locator('#automation-configure-panel');
  await panel.locator('summary').click();
  await expect(panel).toHaveAttribute('open', '');
  const value = await panel.locator('#config-threshold').inputValue();
  await panel.locator('summary').click();
  return value;
}

async function saveAssignFacesThreshold(page: Page, threshold: string): Promise<void> {
  await openAutomation(page, 'auto_assign_faces');
  const panel = page.locator('#automation-configure-panel');
  await panel.locator('summary').click();
  await panel.locator('#config-threshold').fill(threshold);
  await Promise.all([
    page.waitForResponse(response =>
      response.url().includes('/utilities/automations/auto_assign_faces/config')
      && response.request().method() === 'POST'),
    panel.locator('button[type="submit"]').click(),
  ]);
  await expect(page).toHaveURL(/\/utilities\/automations\/auto_assign_faces$/);
}

// Pick the folder the picker opens on (the sandbox's first media dir). Used by the
// dry-run Test control, which scopes the run to a picked file/folder.
async function pickCurrentFolder(page: Page): Promise<void> {
  const picker = page.locator('#folder-picker-modal');
  await expect(picker).toHaveClass(/active/);
  await expect(page.locator('#folder-picker-path')).not.toHaveText('');
  await page.locator('#folder-picker-select').click();
  await expect(picker).not.toHaveClass(/active/);
}

test.describe('Automations', () => {
  test.afterAll(async ({ browser }) => {
    if (!customSlug) return;
    const baseURL = process.env.BASE_URL || 'http://127.0.0.1:5001';
    const context = await browser.newContext({ baseURL });
    await context.request.post(`/utilities/automations/${customSlug}/delete`).catch(() => {});
    await context.close();
  });

  test('automations_list_shows_system_and_custom', async ({ page }) => {
    const slug = await ensureCustomAutomation(page);

    // Sidebar groups system and custom automations under their own headings.
    const nav = automationsSidebar(page);
    const systemList = nav.locator('h3:has-text("System") + ul.panel-nav');
    await expect(systemList.locator('a').filter({ hasText: 'File sync' })).toBeVisible();
    await expect(systemList.locator('a').filter({ hasText: 'Auto-assign faces' })).toBeVisible();
    const customList = nav.locator('h3:has-text("Custom") + ul.panel-nav');
    await expect(customList.locator('a').filter({ hasText: CUSTOM_AUTOMATION_NAME })).toBeVisible();
    await expect(customList.locator('a').filter({ hasText: 'File favorite kid photos' }))
      .toBeVisible();

    // Selecting the custom automation shows its details and the custom-only actions.
    await openAutomation(page, slug);
    await expect(page.locator('.page-header')).toContainText(CUSTOM_AUTOMATION_NAME);
    await expect(page.locator('.page-header')).toContainText(/Edit details|No description yet/);
    await expect(page.getByRole('link', { name: 'Edit', exact: true })).toBeVisible();
    await expect(page.locator('#edit-automation-button')).toBeVisible();
    await expect(page.locator('#delete-automation-button')).toBeVisible();
    await expect(page.locator('#automation-trigger-panel summary')).toBeVisible();

    // A system automation shows its description but no Edit/Delete controls.
    await openAutomation(page, 'file_sync');
    await expect(page.locator('.page-header')).toContainText('File sync');
    await expect(page.locator('.page-header')).toContainText('Reconcile the photo index');
    await expect(page.getByRole('link', { name: 'Edit', exact: true })).toHaveCount(0);
    await expect(page.locator('#edit-automation-button')).toHaveCount(0);
    await expect(page.locator('#delete-automation-button')).toHaveCount(0);
    await expect(page.locator('#automation-trigger-panel summary')).toBeVisible();

    // Note: the "No automation selected" empty state only renders when the database
    // holds zero automations; the seeded system automations make it unreachable here.
  });

  test('automations_enable_disable_toggle', async ({ page }) => {
    // geotag_from_neighbors ships disabled and its only trigger is an event, so
    // briefly enabling it cannot start a run.
    await openAutomation(page, 'geotag_from_neighbors');
    const before = (await enableSwitch(page).getAttribute('aria-checked')) === 'true' ? 'true' : 'false';
    const after = before === 'true' ? 'false' : 'true';

    // The toggle posts and the server answers with HX-Refresh, reloading the page.
    await toggleEnabledTo(page, after);
    await toggleEnabledTo(page, before);
  });

  test('automations_edit_schedule_trigger', async ({ page }) => {
    const slug = await ensureCustomAutomation(page);
    await openAutomation(page, slug);
    await page.locator('#automation-trigger-panel summary').click();
    await expect(page.locator('#automation-triggers')).toBeVisible();

    const area = triggerAddArea(page);
    await page.locator('.js-add-schedule').click();
    await expect(area).toHaveClass(/adding-schedule/);

    // The cron builder renders and describes the default preset in plain language.
    await expect(area.locator('.cron-preview')).toHaveText('Every hour');
    const save = area.locator('.js-save-schedule');
    await expect(save).toBeEnabled();

    // The advanced cron field is server-validated; Save stays disabled while invalid.
    await area.locator('.cron-mode').selectOption('custom');
    await area.locator('.cron-cadence').selectOption('advanced');
    await area.locator('.cron-raw').fill('definitely not cron');
    await expect(save).toBeDisabled({ timeout: 10_000 });
    await expect(area.locator('.schedule-editor-error')).toBeVisible();

    await area.locator('.cron-raw').fill('*/30 * * * *');
    await expect(area.locator('.cron-preview')).toHaveText('Every 30 minutes');
    await expect(save).toBeEnabled({ timeout: 10_000 });
    await expect(area.locator('.schedule-editor-error')).toBeHidden();

    // Saving re-renders the trigger list with the new schedule, described in English.
    await save.click();
    const row = triggerRows(page, 'Schedule');
    await expect(row).toHaveCount(1);
    await expect(row.locator('.automation-trigger-desc')).toHaveText('Every 30 minutes');

    // Cleanup: remove the schedule trigger that was added.
    await row.locator('.btn-danger').click();
    await expect(page.locator('.automation-trigger-row')).toHaveCount(0);
    await expect(page.locator('#automation-triggers .no-data')).toBeVisible();
  });

  test('automations_add_event_trigger', async ({ page }) => {
    const slug = await ensureCustomAutomation(page);
    await openAutomation(page, slug);
    await page.locator('#automation-trigger-panel summary').click();
    await expect(page.locator('#automation-triggers')).toBeVisible();

    // Only one trigger panel is open at a time: an open panel replaces the add
    // buttons, and opening the event panel leaves the schedule panel closed.
    const area = triggerAddArea(page);
    await page.locator('.js-add-schedule').click();
    await expect(area).toHaveClass(/adding-schedule/);
    await expect(area.locator('.js-add-event')).toBeHidden();
    await area.locator('.schedule-editor .js-cancel').click();
    await expect(area).not.toHaveClass(/adding-schedule/);

    await page.locator('.js-add-event').click();
    await expect(area).toHaveClass(/adding-event/);
    await expect(area).not.toHaveClass(/adding-schedule/);
    await expect(area.locator('.schedule-editor')).toBeHidden();

    await area.locator('#new-event-type').selectOption('media_imported');
    await area.getByRole('button', { name: 'Add event' }).click();

    const row = triggerRows(page, 'Event');
    await expect(row).toHaveCount(1);
    await expect(row.locator('.automation-trigger-event')).toHaveText('Media imported');

    // Cleanup: remove the event trigger that was added.
    await row.locator('.btn-danger').click();
    await expect(page.locator('.automation-trigger-row')).toHaveCount(0);
  });

  test('automations_run_now', async ({ page }) => {
    // The reviewed seed intentionally starts disabled with no trigger. The Run
    // control may choose a scope, but cancelling it must leave history untouched.
    await openAutomation(page, 'file-favorite-kid-photos');
    await expect(enableSwitch(page)).toHaveAttribute('aria-checked', 'false');
    await page.locator('.js-run-files').click();
    const picker = page.locator('#folder-picker-modal');
    await expect(picker).toHaveClass(/active/);
    await picker.locator('#folder-picker-cancel').click();
    await expect(picker).not.toHaveClass(/active/);
    await expect(page.locator('#automation-runs .run-history-row')).toHaveCount(0);

    await openAutomation(page, 'file-favorite-kid-photos');
    await page.locator('#automation-trigger-panel summary').click();
    await expect(page.locator('#automation-triggers .automation-trigger-row')).toHaveCount(0);
    await expect(page.locator('#automation-triggers .no-data')).toBeVisible();
  });

  test('automations_test_dry_run', async ({ page }) => {
    // The seed uses the reviewed _FILE_KIDS_CODE example with published code only.
    await page.goto('/utilities/automations/file-favorite-kid-photos/edit');
    await expect(page.locator('.js-code-toggle')).toHaveCount(0);
    const code = page.locator('.automation-code code');
    await expect(code).toContainText('Maya Bennett');
    await expect(code).toContainText('Theo Bennett');
    await expect(code).toContainText('move_media_items(moves)');

    const conversation = page.locator('#automation-chat-messages');
    await expect(conversation.locator('.chat-message-user')).toHaveCount(2);
    await expect(conversation.locator('.chat-message-assistant')).toHaveCount(2);
    await expect(conversation.locator('.chat-message-user').last()).toContainText('only move once');
    await expect(conversation.locator('.chat-message-assistant').last())
      .toContainText('disabled with no trigger');

    // Real dry-run over the photos under the picked folder: intercepted host-API
    // actions are rendered, nothing changes. The fresh seed has no favorites, so
    // the reviewed code truthfully records an empty batched move.
    await page.locator('#automation-test-button').click();
    await pickCurrentFolder(page);
    const result = page.locator('#automation-test-result');
    await expect(result).toBeVisible({ timeout: 15_000 });
    await expect(result).not.toHaveClass(/is-error/);
    await expect(result.locator('.automation-test-meta').first()).toContainText('Testing on');
    await expect(result).toContainText(/Ran published code · \d+ photos?/);
    await expect(result).toContainText(/Actions \(\d+\)/);
    const moveRow = result.locator('tr').filter({ hasText: /Move 0 photo/ });
    await expect(moveRow).toHaveCount(1);

    // Per-action details are hidden until "Show details" is toggled.
    await expect(moveRow.locator('.test-action-detail')).toBeHidden();
    await result.locator('.automation-test-toggle input').check();
    await expect(result).toHaveClass(/show-details/);
    await expect(moveRow.locator('.test-action-detail')).toContainText('move_media_items(');

    // The sandbox has no AI key for a run that returns a value or fails, so
    // simulate one client-side to verify grouped actions, the captured return
    // value, and the error rendering.
    const failedPayload: DryRunPayload = {
      success: false,
      code_source: 'published',
      context: { media_item_ids: [1, 2, 3] },
      actions: [
        { name: 'move_media_items', summary: 'Move photo 1 into Maya Bennett/2021', args: [[1]] },
        { name: 'move_media_items', summary: 'Move photo 2 into Maya Bennett/2021', args: [[2]] },
        { name: 'move_media_items', summary: 'Move photo 3 into Theo Bennett/2021', args: [[3]] },
      ],
      value: { moved: 3 },
      error: 'RuntimeError: boom',
    };
    await page.route('**/utilities/automations/file-favorite-kid-photos/test-files', route => route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(failedPayload),
    }));
    await page.locator('#automation-test-button').click();
    await pickCurrentFolder(page);

    await expect(result).toHaveClass(/is-error/);
    await expect(result.locator('.automation-test-error')).toContainText('RuntimeError: boom');

    // A run of the same action collapses into one row with a count and per-item list.
    const groupedRow = result.locator('tr').filter({ hasText: 'Move media items' });
    await expect(groupedRow.locator('.automation-test-count')).toHaveText('× 3');
    await expect(groupedRow.locator('.automation-test-group li')).toHaveCount(3);

    // The captured return value shows behind "Show details".
    await result.locator('.automation-test-toggle input').check();
    await expect(result.locator('.automation-test-output')).toContainText('"moved": 3');
  });

  test('automations_configure_system_automation', async ({ page }) => {
    const original = await readAssignFacesThreshold(page);
    const updated = original === '50' ? '55' : '50';

    try {
      // The configuration panel opens with the automation's declared fields.
      await openAutomation(page, 'auto_assign_faces');
      const panel = page.locator('#automation-configure-panel');
      await panel.locator('summary').click();
      await expect(panel).toHaveAttribute('open', '');
      await expect(panel).toContainText('Match threshold');
      await expect(panel.locator('#config-threshold')).toBeVisible();
      await expect(panel.locator('#config-assign_multiple_matches')).toBeAttached();

      // The preview follows the threshold as it is typed, before anything is saved.
      const summary = panel.locator('.config-preview-summary');
      await expect(summary).toContainText('assigned automatically');
      await panel.locator('#config-threshold').fill('0');
      const loosest = await summary.innerText();
      await panel.locator('#config-threshold').fill('100');
      await expect(summary).not.toHaveText(loosest);
      await expect(panel.locator('.slider-value')).toHaveText('100%');

      // The breakdown is in the slider's help icon.
      await panel.locator('.slider .help-tip').hover();
      await expect(page.getByRole('tooltip')).toContainText('Same person as now');
      await panel.locator('#config-threshold').fill(original);
      await panel.locator('summary').click();
      await expect(panel).not.toHaveAttribute('open', '');

      // Saving persists the new value; reopening the panel reflects it.
      await saveAssignFacesThreshold(page, updated);
      expect(await readAssignFacesThreshold(page)).toBe(updated);
    } finally {
      await saveAssignFacesThreshold(page, original);
    }
  });

  test('automations_create_custom_automation', async ({ page }) => {
    // The sandbox has no AI API key, so the chat and status endpoints are
    // intercepted client-side to simulate the assistant's generation run.
    const slug = await ensureCustomAutomation(page);
    const userPrompt = 'Tag every beach photo with "beach"';
    const generatedCode = 'def run(host, context):\n    host.tag_media_items(context.media_item_ids, "beach")\n';
    let statusCalls = 0;

    await page.route(`**/utilities/automations/${slug}/chat`, route => route.fulfill({
      status: 202,
      contentType: 'application/json',
      body: JSON.stringify({ slug }),
    }));
    await page.route(`**/utilities/automations/${slug}/status`, route => {
      statusCalls += 1;
      const running = statusCalls < 3;
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          slug,
          status: running ? 'IN_PROGRESS' : 'READY',
          started_at: new Date().toISOString(),
          working_code: running ? null : generatedCode,
          published_code: null,
          messages: [
            { type: 'user', content: userPrompt },
            { type: 'assistant', content: 'I wrote an automation that tags beach photos with "beach".' },
          ],
        }),
      });
    });

    await page.goto(`/utilities/automations/${slug}/edit`);
    await expect(page.locator('#automation-chat')).toBeVisible();

    // The new automation appears in the sidebar as a custom automation.
    const customList = automationsSidebar(page).locator('h3:has-text("Custom") + ul.panel-nav');
    await expect(customList.locator('a').filter({ hasText: CUSTOM_AUTOMATION_NAME })).toBeVisible();

    const reloaded = page.waitForEvent('load', { timeout: 20_000 });
    await page.locator('#automation-chat-message').fill(userPrompt);
    await page.locator('#automation-chat-form button[type="submit"]').click();

    // While generating: busy status bar, locked input, and the polled transcript
    // showing the conversation.
    await expect(page.locator('#automation-chat-status')).toBeVisible();
    await expect(page.locator('#automation-chat-message')).toBeDisabled();
    await expect(page.locator('#automation-chat-messages .chat-message-user')).toContainText('beach photo');
    await expect(page.locator('#automation-chat-messages .chat-message-assistant'))
      .toContainText('tags beach photos');

    // A finished generation reloads the editor to show the published code/draft
    // (here the server state is unchanged, so the editor simply re-renders).
    await reloaded;
    await expect(page.locator('.automation-edit-screen')).toBeVisible();
    await expect(page.locator('.automation-code-section')).toBeVisible();
  });


  test('automation_routes_fit_phone_tablet_and_desktop', async ({ page }) => {
    const slug = await ensureCustomAutomation(page);
    const errors: string[] = [];
    page.on('pageerror', error => errors.push(error.message));
    for (const viewport of Object.values(VIEWPORTS)) {
      await page.setViewportSize(viewport);
      for (const suffix of ['', '/edit']) {
        const response = await page.goto(`/utilities/automations/${slug}${suffix}`);
        expect(response?.ok()).toBe(true);
        await expectNoPageOverflow(page);
      }
    }
    expect(errors).toEqual([]);
    await expectPanelContract(page, {
      route: `/utilities/automations/${slug}`, panelId: 'automations-nav',
    });
  });

  test('automation_editor_stacks_on_a_narrow_viewport', async ({ page }) => {
    await page.goto('/utilities/automations/file-favorite-kid-photos/edit');
    await page.locator('#automation-chat-message').fill('Keep this unsent request while rotating');
    for (const viewport of Object.values(VIEWPORTS)) {
      await page.setViewportSize(viewport);
      await expectNoPageOverflow(page);
      await expect(page.locator('#automation-chat-message')).toHaveValue('Keep this unsent request while rotating');
      const chat = (await page.locator('.automation-conversation').boundingBox())!;
      const code = (await page.locator('.automation-code-section').boundingBox())!;
      if (viewport.width <= 1200) {
        expect(code.y).toBeGreaterThanOrEqual(chat.y + chat.height);
        expect(Math.abs(code.width - chat.width)).toBeLessThan(2);
      } else {
        expect(code.x).toBeGreaterThan(chat.x);
      }
      const pre = page.locator('.automation-code').first();
      expect(await pre.evaluate(el => getComputedStyle(el).overflowX)).toBe('auto');
    }
  });

  test('automation_trigger_input_survives_rotation_and_touch_save', async ({ browser, page }) => {
    const slug = await ensureCustomAutomation(page);
    await withTouchContext(browser, VIEWPORTS.minimum, async phone => {
      await phone.goto(`/utilities/automations/${slug}`);
      await phone.locator('#automation-trigger-panel summary').tap();
      await phone.locator('.js-add-schedule').tap();
      await phone.locator('.cron-mode').selectOption('custom');
      await phone.locator('.cron-cadence').selectOption('advanced');
      await phone.locator('.cron-raw').fill('*/20 * * * *');
      await expect(phone.locator('.js-save-schedule')).toBeEnabled();
      for (const viewport of [VIEWPORTS.narrowLandscape, VIEWPORTS.tabletPortrait, VIEWPORTS.desktop, VIEWPORTS.minimum]) {
        await phone.setViewportSize(viewport);
        await expect(phone.locator('.cron-raw')).toHaveValue('*/20 * * * *');
        await expectNoPageOverflow(phone);
      }
      await phone.locator('.js-save-schedule').tap();
      await expect(phone.locator('.automation-trigger-row')).toHaveCount(1);
      const buttons = await phone.locator('.automation-trigger-row button').evaluateAll(els => els.map(el => el.getBoundingClientRect().height));
      expect(buttons.every(height => height >= 44)).toBe(true);
      await phone.locator('.automation-trigger-row .btn-danger').tap();
      await expect(phone.locator('.automation-trigger-row')).toHaveCount(0);
      await phone.locator('.js-add-event').tap();
      await phone.locator('#new-event-type').selectOption('media_imported');
      await phone.setViewportSize(VIEWPORTS.tabletPortrait);
      await expect(phone.locator('#new-event-type')).toHaveValue('media_imported');
      await expectNoPageOverflow(phone);
      await phone.locator('.event-editor .js-cancel').tap();
    });
  });

  test('automation_test_results_scroll_locally_with_long_content', async ({ browser }) => {
    await withTouchContext(browser, VIEWPORTS.minimum, async page => {
      const longPath = '/photos/' + 'unbroken-path'.repeat(40);
      await page.route('**/utilities/automations/file-favorite-kid-photos/test-files', route => route.fulfill({
        contentType: 'application/json', body: JSON.stringify({success: true, code_source: 'published',
          context: {media_item_ids: [1]}, actions: [{name: 'move_media_items', summary: 'Move a photo', args: [longPath]}], value: longPath}),
      }));
      await page.goto('/utilities/automations/file-favorite-kid-photos/edit');
      await page.locator('#automation-test-button').tap();
      await expectFitsViewport(page, '#folder-picker-modal .modal-content');
      await pickCurrentFolder(page);
      await expect(page.locator('#automation-test-result')).toBeVisible();
      await page.locator('.automation-test-toggle input').check();
      for (const viewport of [VIEWPORTS.minimum, VIEWPORTS.tabletPortrait, VIEWPORTS.desktop]) {
        await page.setViewportSize(viewport);
        await expectNoPageOverflow(page);
        const scroller = page.locator('.automation-test-result .table-container');
        expect(await scroller.evaluate(el => getComputedStyle(el).overflowX)).toBe('auto');
        await scroller.evaluate(el => { el.scrollLeft = el.scrollWidth; });
        expect(await scroller.evaluate(el => el.scrollLeft)).toBeGreaterThan(0);
        await expect(page.locator('.automation-test-toggle input')).toBeChecked();
      }
    });
  });

  test('automation_long_names_and_detail_dialog_fit_narrow_screens', async ({ page }) => {
    const slug = await ensureCustomAutomation(page);
    await openAutomation(page, slug);
    // Stress server-rendered text without persisting a rename outside this fixture.
    await page.locator('.page-header h1').evaluate(el => { el.textContent = 'Automatisierungsbeschreibung'.repeat(8); });
    for (const viewport of [VIEWPORTS.minimum, VIEWPORTS.tabletPortrait, VIEWPORTS.desktop]) {
      await page.setViewportSize(viewport);
      await expectNoPageOverflow(page);
      for (const button of await page.locator('.automation-actions > *').all()) {
        await button.scrollIntoViewIfNeeded();
        const box = (await button.boundingBox())!;
        expect(box.x).toBeGreaterThanOrEqual(0);
        expect(box.x + box.width).toBeLessThanOrEqual(viewport.width);
      }
    }
    await page.setViewportSize(VIEWPORTS.minimum);
    await page.locator('#edit-automation-button').click();
    await expectFitsViewport(page, '#editAutomationModal .modal-content');
    await page.locator('#editAutomationModal .modal-actions [name="cancel"]').click();
  });

  test('automation_translated_controls_fit_and_preserve_edits', async ({ page }, testInfo) => {
    await page.goto('/utilities/automations/file-favorite-kid-photos/edit');
    const originalLocale = await page.locator('html').getAttribute('lang') || 'en';
    const setLocale = async (locale: string) => {
      const ok = await page.evaluate(async value => {
        const response = await fetch('/settings/locale', {
          method: 'POST',
          headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
          body: new URLSearchParams({ locale: value }).toString(),
        });
        return response.ok;
      }, locale);
      expect(ok).toBe(true);
    };
    try {
      for (const locale of ['en', 'de', 'ar']) {
        await setLocale(locale);
        await page.goto('/utilities/automations/file-favorite-kid-photos/edit');
        await expect(page.locator('html')).toHaveAttribute('lang', locale);
        await expect(page.locator('html')).toHaveAttribute('dir', locale === 'ar' ? 'rtl' : 'ltr');
        await page.locator('#automation-chat-message').fill('Unsaved request / طلب غير محفوظ');
        for (const viewport of Object.values(VIEWPORTS)) {
          await page.setViewportSize(viewport);
          await expectNoPageOverflow(page);
          await expect(page.locator('#automation-chat-message')).toHaveValue('Unsaved request / طلب غير محفوظ');
          for (const button of await page.locator('.page-header-actions > *, .automation-test-controls > *').all()) {
            await button.scrollIntoViewIfNeeded();
            const box = (await button.boundingBox())!;
            expect(box.x).toBeGreaterThanOrEqual(-1);
            expect(box.x + box.width).toBeLessThanOrEqual(viewport.width + 1);
          }
          const code = page.locator('.automation-code').first();
          expect(await code.evaluate(el => getComputedStyle(el).direction)).toBe('ltr');
          expect(await code.evaluate(el => getComputedStyle(el).textAlign)).toBe('left');
          await code.evaluate(el => { el.scrollLeft = 0; });
          const firstCharacter = await code.locator('code').evaluate(el => {
            const range = document.createRange();
            range.setStart(el.firstChild!, 0);
            range.setEnd(el.firstChild!, 1);
            return range.getBoundingClientRect().x;
          });
          const codeBox = (await code.boundingBox())!;
          expect(firstCharacter).toBeGreaterThanOrEqual(codeBox.x);
          expect(firstCharacter).toBeLessThan(codeBox.x + codeBox.width);
          if (viewport === VIEWPORTS.minimum || viewport === VIEWPORTS.desktop) {
            await page.evaluate(() => window.scrollTo(0, 0));
            await testInfo.attach(`automation-editor-${locale}-${viewport.width}`, {
              body: await page.screenshot({ fullPage: true }), contentType: 'image/png',
            });
          }
        }
      }
    } finally {
      await setLocale(originalLocale);
    }
  });

  test('automations_delete_custom_automation', async ({ page }) => {
    const slug = await ensureCustomAutomation(page);

    // System automations offer no delete action.
    await openAutomation(page, 'file_sync');
    await expect(page.locator('#delete-automation-button')).toHaveCount(0);

    // Deleting a custom automation asks for confirmation first.
    await openAutomation(page, slug);
    await page.locator('#delete-automation-button').click();
    const dialog = page.locator('#global-confirm-dialog');
    await expect(dialog).toHaveClass(/active/);
    await expect(dialog).toContainText(CUSTOM_AUTOMATION_NAME);

    await Promise.all([
      page.waitForURL(/\/utilities\/automations\//),
      page.locator('#confirm-dialog-confirm').click(),
    ]);

    // After confirming, the automation is gone from the sidebar.
    const nav = automationsSidebar(page);
    await expect(nav.locator('a').filter({ hasText: CUSTOM_AUTOMATION_NAME })).toHaveCount(0);
    customSlug = null;
  });
});
