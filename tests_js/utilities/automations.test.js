import { loadModule } from '../support/load_module.js';

const loadAutomations = async () => {
  await loadModule('utilities/automations.js');
  return window.PHOTO_ORGANIZER;
};

const triggerFixture = () => {
  document.body.innerHTML = `
    <div id="automation-triggers">
      <button type="button" class="js-add-schedule">Add schedule</button>
      <button type="button" class="js-edit-schedule" data-cron-value="0 9 * * 1" data-trigger-id="trigger-1"
        data-scope='{"scope_type":"media_dirs","media_dir_ids":["dir-1"],"folder_paths":[]}'>Edit</button>
      <button type="button" class="js-add-event">Add event</button>
      <button type="button" class="js-cancel">Cancel</button>
      <div class="automation-trigger-add" data-default-path="/photos" data-remove-label="Remove" data-selected-folder-label="Selected folder">
        <input type="hidden" name="edit_trigger_id">
        <h3 class="schedule-editor-title"></h3>
        <div data-cron-builder></div>
        <select name="scope_type">
          <option value="everything">Everything</option><option value="media_dirs">Media directories</option><option value="paths">Paths</option>
        </select>
        <p class="schedule-scope-everything"></p>
        <div class="schedule-scope-media-dirs" hidden><input type="checkbox" name="media_dir_ids" value="dir-1"></div>
        <div class="schedule-scope-paths" hidden>
          <div class="schedule-scope-path-list"></div>
          <button type="button" class="js-add-scope-path">Choose folder</button>
        </div>
        <button type="submit" class="js-save-schedule"></button>
        <p class="schedule-editor-error"></p>
      </div>
    </div>`;
  Element.prototype.scrollIntoView = vi.fn();
};

describe('automations trigger editor', () => {
  it('opens schedule editors with the injected cron builder', async () => {
    triggerFixture();
    const PO = await loadAutomations();
    const cronBuilder = {
      initAll: vi.fn(),
      reset: vi.fn(),
      setCron: vi.fn(),
    };

    PO.automations.initTriggerEditor(window.testI18n, cronBuilder);
    document.querySelector('.js-add-schedule').click();

    const area = document.querySelector('.automation-trigger-add');
    const mount = document.querySelector('[data-cron-builder]');
    expect(cronBuilder.initAll).toHaveBeenCalledWith(mount);
    expect(cronBuilder.reset).toHaveBeenCalledWith(mount);
    expect(area.classList.contains('adding-schedule')).toBe(true);

    document.querySelector('.js-edit-schedule').click();

    expect(document.querySelector('[name="edit_trigger_id"]').value).toBe('trigger-1');
    expect(cronBuilder.setCron).toHaveBeenCalledWith(mount, '0 9 * * 1');
    expect(document.querySelector('[name="scope_type"]').value).toBe('media_dirs');
    expect(document.querySelector('[name="media_dir_ids"]').checked).toBe(true);
    expect(document.querySelector('.schedule-scope-media-dirs').hidden).toBe(false);
  });

  it('adds and removes folders selected by the picker', async () => {
    triggerFixture();
    const PO = await loadAutomations();
    PO.pickFolder = vi.fn().mockResolvedValue('/photos/trip');
    PO.automations.initTriggerEditor(window.testI18n, {
      initAll: vi.fn(), reset: vi.fn(), setCron: vi.fn(),
    });
    document.querySelector('.js-add-schedule').click();
    const scope = document.querySelector('[name="scope_type"]');
    scope.value = 'paths';
    scope.dispatchEvent(new Event('change', { bubbles: true }));
    expect(document.querySelector('.schedule-scope-paths').hidden).toBe(false);

    document.querySelector('.js-add-scope-path').click();
    await vi.waitFor(() => expect(document.querySelector('[name="folder_paths"]')?.value).toBe('/photos/trip'));
    expect(PO.pickFolder).toHaveBeenCalledWith({ mode: 'folder', startPath: '/photos' });
    document.querySelector('.js-remove-scope-path').click();
    expect(document.querySelector('[name="folder_paths"]')).toBeNull();
  });
});

describe('automation dry-run results', () => {
  it('keeps raw action details in a scroll container when details are toggled', async () => {
    document.body.innerHTML = `
      <button id="automation-test-button">Test</button>
      <div id="automation-test-result" hidden></div>`;
    const PO = await loadAutomations();
    PO.pickFolder = vi.fn().mockResolvedValue('/photos');
    const longPath = '/photos/' + 'long-directory'.repeat(30);
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ success: true, code_source: 'published', context: { media_item_ids: [1] },
        actions: [{name: 'move_media_items', summary: 'Move photo', args: [longPath]}] }),
    }));
    try {
      PO.automations.initAutomationTest('test', {buildUrl: () => '/test-files'}, '/photos', window.testI18n);
      document.getElementById('automation-test-button').click();
      await vi.waitFor(() => expect(document.querySelector('.automation-test-table')).not.toBeNull());
      const result = document.getElementById('automation-test-result');
      const table = result.querySelector('.table-container .automation-test-table');
      expect(table.textContent).toContain(longPath);
      const toggle = result.querySelector('input[type="checkbox"]');
      toggle.click();
      expect(result.classList.contains('show-details')).toBe(true);
      toggle.click();
      expect(result.classList.contains('show-details')).toBe(false);
      expect(result.querySelector('.table-container .automation-test-table')).toBe(table);
      expect(document.getElementById('automation-test-button').disabled).toBe(false);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  const renderGroups = async (actions, i18n) => {
    document.body.innerHTML = `
      <button id="automation-test-button">Test</button>
      <div id="automation-test-result" hidden></div>`;
    const PO = await loadAutomations();
    PO.pickFolder = vi.fn().mockResolvedValue('/photos');
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ success: true, code_source: 'published', context: { media_item_ids: [1] }, actions }),
    }));
    PO.automations.initAutomationTest('test', {buildUrl: () => '/test-files'}, '/photos', i18n);
    document.getElementById('automation-test-button').click();
    await vi.waitFor(() => expect(document.querySelector('.automation-test-table')).not.toBeNull());
    return [...document.querySelectorAll('.test-action-summary')].map((cell) => cell.textContent);
  };

  // Real i18next on a miss: the defaultValue if one was given, otherwise the key with
  // its namespace stripped. The shared test stub echoes the full key, which is why a
  // check against the namespaced key passed here while leaking raw keys in the app.
  const i18nextMiss = (translations = {}) => ({
    ...window.testI18n,
    t: (key, options = {}) => translations[key] ?? options.defaultValue ?? key.replace(/^[^:]+:/, ''),
  });

  it('humanizes a grouped action that has no catalog entry instead of showing its key', async () => {
    const query = { name: 'data_query', summary: 'Query people', args: [] };
    try {
      const summaries = await renderGroups([query, query, query, query], i18nextMiss());
      expect(summaries).toEqual(['Data query × 4']);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('uses the catalog label for a grouped action when one exists', async () => {
    const move = { name: 'move_media_items', summary: 'Move photo', args: [] };
    try {
      const summaries = await renderGroups([move, move], i18nextMiss({
        'utilities:automations.test.actionNames.move_media_items': 'Move media items',
      }));
      expect(summaries).toEqual(['Move media items × 2']);
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

describe('setting previews', () => {
  const counts = (at50, at80) => Array.from({ length: 101 }, (_, value) => (value === 80 ? at80 : at50));
  const preview = {
    total: 1000,
    clear_winner: {
      same_person: counts(780, 220), other_person: counts(4, 0), unclear: counts(96, 0), no_match: counts(120, 780),
    },
    best_match: {
      same_person: counts(860, 220), other_person: counts(20, 0), unclear: counts(0, 0), no_match: counts(120, 780),
    },
  };
  const container = () => document.querySelector('.config-preview');
  const panel = () => document.getElementById('automation-configure-panel');
  const type = (value) => {
    const input = document.getElementById('config-threshold');
    input.value = value;
    input.dispatchEvent(new Event('input', { bubbles: true }));
  };
  const open = async () => {
    panel().open = true;
    panel().dispatchEvent(new Event('toggle'));
    await new Promise((resolve) => setTimeout(resolve));
  };
  const setup = async (response) => {
    document.body.innerHTML = `
      <details id="automation-configure-panel"><form>
        <div class="form-group">
          <button type="button" class="help-tip" data-tooltip="Help"></button>
          <input type="range" id="config-threshold" name="threshold" min="0" max="100" step="1" value="50">
          <div class="config-preview" data-preview="face_match" data-url="/preview"></div>
        </div>
        <input type="checkbox" id="config-assign_multiple_matches" name="assign_multiple_matches">
      </form></details>`;
    vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(response)));
    window.testI18n.t = (key, options = {}) => `${key.split('.').pop()} ${Object.values(options).join(' ')}`.trim();
    const PO = await loadAutomations();
    PO.automations.initConfigPreviews(window.testI18n);
  };
  const line = () => container().textContent;
  const tooltip = () => {
    const tip = document.querySelector('.help-tip');
    expect(tip.getAttribute('aria-label')).toBe(tip.getAttribute('data-tooltip'));
    return tip.getAttribute('data-tooltip').split('\n');
  };

  it('loads once, when the panel opens, and follows the form without the server', async () => {
    await setup({ ok: true, json: () => Promise.resolve(preview) });
    expect(fetch).not.toHaveBeenCalled();

    await open();
    expect(line()).toBe('summary 78% 22% mistakes 4 4');
    expect(tooltip()).toEqual([
      'Help', '', 'breakdown', 'samePerson 78%', 'otherPerson 4 4', 'unclear 10%', 'noMatch 12%',
    ]);

    type('80');
    expect(line()).toBe('summary 22% 78% mistakes 0 0');
    type('50');
    document.getElementById('config-assign_multiple_matches').click();
    expect(line()).toBe('summary 88% 12% mistakes 20 20');
    expect(tooltip()).toEqual(['Help', '', 'breakdown', 'samePerson 86%', 'otherPerson 20 20', 'noMatch 12%']);

    await open();
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it('says so when nothing is assigned yet', async () => {
    await setup({ ok: true, json: () => Promise.resolve({ ...preview, total: 0 }) });
    await open();
    expect(line()).toBe('empty');
    expect(tooltip()).toEqual(['Help']);
  });

  it('reports a failed load and tries again when reopened', async () => {
    await setup({ ok: false, status: 500 });
    await open();
    expect(line()).toBe('failed');
    fetch.mockResolvedValue({ ok: true, json: () => Promise.resolve(preview) });
    await open();
    expect(line()).toContain('summary');
  });
});
