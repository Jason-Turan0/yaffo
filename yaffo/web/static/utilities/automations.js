// @ts-check

/**
 * A single host-API action intercepted during a dry-run test.
 * @typedef {Object} AutomationTestAction
 * @property {string} name - host-API function name, e.g. "tag_media_items".
 * @property {string} summary - human-readable one-line description.
 * @property {unknown[]} [args] - the raw arguments the action was called with.
 *
 * The payload rendered by a Test dry-run.
 * @typedef {Object} AutomationTestResult
 * @property {boolean} success
 * @property {string} code_source - which code version ran (working/published).
 * @property {{ media_item_ids?: number[] }} context
 * @property {AutomationTestAction[]} actions
 * @property {string} [error]
 * @property {unknown} [value] - the automation's return value, if any.
 *
 * The last file/folder the user picked for a scoped Test run.
 * @typedef {Object} AutomationTestSelection
 * @property {string} path
 * @property {string} mode
 */

const automationsWindow = window;

automationsWindow.PHOTO_ORGANIZER = automationsWindow.PHOTO_ORGANIZER || {};
automationsWindow.PHOTO_ORGANIZER.automations = automationsWindow.PHOTO_ORGANIZER.automations || {};

const automations = automationsWindow.PHOTO_ORGANIZER.automations;

// Open the in-app path picker in the chosen mode (folder|file|any); returns the
// selected path or null. Shared by the Test and Run controls, which both scope an
// action to a user-picked file/folder. Opens at `defaultPath` (the first configured
// media dir) when given, so the user starts in their library rather than at home.
/**
 * @param {AppConfig} config
 * @param {FolderPickerMode} mode
 * @param {string | null} [defaultPath]
 * @returns {Promise<string | null>}
 */
const pickAutomationPath = async (config, mode, defaultPath = null) => {
    return automationsWindow.PHOTO_ORGANIZER.pickFolder({ mode, startPath: defaultPath });
};

// Confirm + submit the hidden delete form for the selected automation. (The "New
// automation" modal is wired globally in utilities/_base.js.)
/**
 * @param {string} selectedName
 * @param {I18nService} i18n
 */
automations.initAutomationDelete = (selectedName, i18n) => {
    const deleteButton = document.getElementById('delete-automation-button');
    if (!deleteButton) return;
    deleteButton.addEventListener('click', async () => {
        const confirmed = await automationsWindow.PHOTO_ORGANIZER.confirmDialog({
            title: i18n.t('utilities:automations.delete.title'),
            message: i18n.t('utilities:automations.delete.message', { name: selectedName }),
            confirmText: i18n.t('common:delete'),
            confirmClass: 'btn-danger'
        });
        if (confirmed) {
            const form = /** @type {HTMLFormElement | null} */ (document.getElementById('delete-automation-form'));
            form?.submit();
        }
    });
};

// Wire the "Edit details" button to the name/description modal (custom automations
// only). The modal posts a normal form that redirects back, refreshing the header
// and the sidebar name.
automations.initAutomationDetails = () => {
    const button = document.getElementById('edit-automation-button');
    const components = automationsWindow.PHOTO_ORGANIZER.COMPONENTS;
    if (!button || !components || !components.modal) return;
    const modal = components.modal.init('editAutomationModal');
    button.addEventListener('click', modal.open);
};

/**
 * Face counts per threshold, indexed by the 0-100 value in the form.
 * @typedef {Object} MatchOutcomes
 * @property {number[]} same_person
 * @property {number[]} other_person
 * @property {number[]} unclear
 * @property {number[]} no_match
 *
 * @typedef {Object} MatchPreview
 * @property {number} total
 * @property {MatchOutcomes} clear_winner
 * @property {MatchOutcomes} best_match
 */

/**
 * What a setting's preview says for the value being chosen: a line under the field and
 * lines for its helper icon, or only a hint when there is nothing to preview.
 * @typedef {{ summary: string, details: string[] } | { hint: string }} ConfigPreviewText
 */

/**
 * Renderers by the name in ConfigField.preview. Each gets that preview's data from
 * yaffo/web/helpers/config_previews.py, the field's value and the form.
 * @type {Record<string, (data: any, value: string, form: FormData, i18n: I18nService) => ConfigPreviewText>}
 */
const configPreviews = {
    face_match: (/** @type {MatchPreview} */ data, value, form, i18n) => {
        /**
         * @param {string} key
         * @param {Record<string, unknown>} [options]
         */
        const text = (key, options) => i18n.t(`utilities:automations.matchPreview.${key}`, options);
        const { total } = data;
        if (!total) return { hint: text('empty') };

        const bestMatch = form.has('assign_multiple_matches');
        const outcomes = bestMatch ? data.best_match : data.clear_winner;
        const index = Number(value);
        const same = outcomes.same_person[index];
        const other = outcomes.other_person[index];
        const assigned = Math.round(((same + other) / total) * 100);
        const otherFaces = { count: other, formattedCount: i18n.number(other) };
        /** @param {number} count */
        const share = (count) => ({ percent: i18n.percent(count / total) });
        return {
            summary: text('summary', {
                assigned: i18n.percent(assigned / 100),
                left: i18n.percent((100 - assigned) / 100),
                mistakes: text('mistakes', otherFaces),
            }),
            details: [
                text('breakdown'),
                text('samePerson', share(same)),
                text('otherPerson', otherFaces),
                ...(bestMatch ? [] : [text('unclear', share(outcomes.unclear[index]))]),
                text('noMatch', share(outcomes.no_match[index])),
            ],
        };
    },
};

// Show what the settings being chosen would do. Each preview loads when the
// Configuration panel first opens, then follows the form without the server.
/** @param {I18nService} i18n */
automations.initConfigPreviews = (i18n) => {
    const panel = /** @type {HTMLDetailsElement | null} */ (document.getElementById('automation-configure-panel'));
    const form = panel?.querySelector('form');
    if (!panel || !form) return;

    /** @type {NodeListOf<HTMLElement>} */ (form.querySelectorAll('.config-preview')).forEach((container) => {
        const group = container.closest('.form-group');
        const input = /** @type {HTMLInputElement | null | undefined} */ (group?.querySelector('[name]'));
        const helpTip = group?.querySelector('.help-tip');
        const renderPreview = configPreviews[container.dataset.preview || ''];
        if (!input || !renderPreview) return;
        const helper = helpTip?.getAttribute('data-tooltip') || '';
        /** @type {unknown} */
        let data = null;
        let loading = false;

        /** @param {ConfigPreviewText} preview */
        const show = (preview) => {
            const isHint = 'hint' in preview;
            const line = document.createElement('p');
            line.className = isHint ? 'hint-text' : 'config-preview-summary';
            line.textContent = isHint ? preview.hint : preview.summary;
            container.replaceChildren(line);
            const details = isHint ? '' : preview.details.join('\n');
            const text = [helper, details].filter(Boolean).join('\n\n');
            helpTip?.setAttribute('data-tooltip', text);
            helpTip?.setAttribute('aria-label', text);
        };
        const render = () => {
            if (data) show(renderPreview(data, input.value, new FormData(form), i18n));
        };
        const load = async () => {
            if (!panel.open || data || loading) return;
            loading = true;
            show({ hint: i18n.t('utilities:automations.configPreview.loading') });
            try {
                const response = await fetch(container.dataset.url || '');
                if (!response.ok) throw new Error(String(response.status));
                data = await response.json();
                render();
            } catch {
                show({ hint: i18n.t('utilities:automations.configPreview.failed') });
            } finally {
                loading = false;
            }
        };

        panel.addEventListener('toggle', load);
        form.addEventListener('input', render);
        load();
    });
};

// Wire "Run...": pick a file or folder and run over the indexed photos under it.
// The run is enqueued async and shows up in Run history once a worker records it.
/**
 * @param {string} runUrl
 * @param {AppConfig} config
 * @param {string | null} defaultPath
 * @param {I18nService} i18n
 */
automations.initAutomationRunNow = (runUrl, config, defaultPath = null, i18n) => {
    /**
     * @param {HTMLButtonElement} button
     * @param {{ path: string } | null} body
     */
    const post = async (button, body) => {
        button.disabled = true;
        try {
            const response = await fetch(runUrl, {
                method: 'POST',
                headers: body ? { 'Content-Type': 'application/json' } : {},
                body: body ? JSON.stringify(body) : undefined,
            });
            if (response.ok) {
                automationsWindow.notification.success(i18n.t('utilities:automations.run.started'));
            } else {
                const data = await response.json().catch(() => ({}));
                automationsWindow.notification.failure(data.error || i18n.t('utilities:automations.run.startFailed'));
            }
        } catch {
            automationsWindow.notification.failure(i18n.t('utilities:automations.run.startFailed'));
        } finally {
            button.disabled = false;
        }
    };

    document.querySelectorAll('.js-run-files').forEach((element) => {
        const button = /** @type {HTMLButtonElement} */ (element);
        button.addEventListener('click', async () => {
            const mode = /** @type {FolderPickerMode} */ (button.dataset.mode || 'any');
            const path = await pickAutomationPath(config, mode, defaultPath);
            if (path) post(button, { path });
        });
    });
};

// Run the automation's code in a sandbox dry-run and render what it did: the host-API
// actions intercepted during the run, the captured output, and any error. Changes
// nothing (no Job recorded; the host surface is read-only).
/**
 * @param {string} slug
 * @param {AppConfig} config
 * @param {string | null} defaultPath
 * @param {I18nService} i18n
 */
automations.initAutomationTest = (slug, config, defaultPath = null, i18n) => {
    // Code-version toggle (working draft vs active/published). The visible view is the
    // version a Test runs against. The toggle is only rendered when there's an
    // unpublished draft; otherwise there's a single (published) view.
    const toggleButtons = document.querySelectorAll('.js-code-toggle');
    const codeViews = document.querySelectorAll('.js-code-view');
    const activeToggle = /** @type {HTMLElement | null} */ (document.querySelector('.js-code-toggle.active'));
    let currentVersion = toggleButtons.length
        ? (activeToggle?.dataset.version || 'working')
        : 'published';
    toggleButtons.forEach((element) => {
        const toggle = /** @type {HTMLElement} */ (element);
        toggle.addEventListener('click', () => {
            currentVersion = toggle.dataset.version || 'working';
            toggleButtons.forEach((b) => b.classList.toggle('active', b === toggle));
            codeViews.forEach((viewElement) => {
                const view = /** @type {HTMLElement} */ (viewElement);
                view.hidden = view.dataset.version !== currentVersion;
            });
        });
    });

    const button = /** @type {HTMLButtonElement | null} */ (document.getElementById('automation-test-button'));
    const resultEl = document.getElementById('automation-test-result');
    if (!button || !resultEl) return;

    // The last file/folder picked, displayed with the dry-run output.
    /** @type {AutomationTestSelection | null} */
    let selection = null;

    /**
     * @param {string} tag
     * @param {string | null} [className]
     * @param {string} [text]
     * @returns {HTMLElement}
     */
    const el = (tag, className, text) => {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined) node.textContent = text;
        return node;
    };

    /** @param {{ media_item_ids?: number[] }} ctx */
    const photoCount = (ctx) => {
        const n = (ctx.media_item_ids || []).length;
        return i18n.t('utilities:automations.test.photoCount', {
            count: n,
            formattedCount: i18n.number(n),
        });
    };

    // Action name -> a generic label for a grouped run, e.g. "tag_media_items" -> "Tag media items".
    // Names without a catalog entry fall back to the humanized name via defaultValue:
    // on a miss i18next returns the key without its namespace, so comparing the result
    // to the namespaced key never detected one and leaked the raw key into the page.
    /** @param {string} name */
    const humanize = (name) => {
        const words = name.replace(/_/g, ' ');
        return i18n.t(`utilities:automations.test.actionNames.${name}`, {
            defaultValue: words.charAt(0).toUpperCase() + words.slice(1),
        });
    };

    /** @param {AutomationTestResult} data */
    const render = (data) => {
        resultEl.replaceChildren();
        resultEl.hidden = false;
        resultEl.classList.toggle('is-error', !data.success);

        if (selection) {
            resultEl.append(el('p', 'automation-test-meta', i18n.t('utilities:automations.test.testingOn', {
                mode: selection.mode,
                path: selection.path,
            })));
        }
        resultEl.append(el('p', 'automation-test-meta',
            i18n.t('utilities:automations.test.ranCode', {
                source: data.code_source,
                photoCount: photoCount(data.context),
            })));
        if (data.error) resultEl.append(el('pre', 'automation-test-error', data.error));

        const head = el('div', 'automation-test-actions-head');
        head.append(el('h4', 'automation-test-heading', i18n.t('utilities:automations.test.actions', {
            count: data.actions.length,
            formattedCount: i18n.number(data.actions.length),
        })));
        if (data.actions.length) {
            const label = el('label', 'automation-test-toggle');
            const toggle = document.createElement('input');
            toggle.type = 'checkbox';
            toggle.addEventListener('change', () => resultEl.classList.toggle('show-details', toggle.checked));
            label.append(toggle, document.createTextNode(` ${i18n.t('utilities:automations.test.showDetails')}`));
            head.append(label);
        }
        resultEl.append(head);

        if (data.actions.length) {
            // Collapse a run of the same action into one row with a × count; the
            // per-item detail lives behind "Show details".
            /** @type {AutomationTestAction[][]} */
            const groups = [];
            data.actions.forEach((action) => {
                const last = groups[groups.length - 1];
                if (last && last[0].name === action.name) last.push(action);
                else groups.push([action]);
            });

            const table = el('table', 'automation-test-table');
            const tbody = el('tbody');
            groups.forEach((group) => {
                const row = el('tr');
                const summary = el('td', 'test-action-summary');
                const detail = el('td', 'test-action-detail automation-test-advanced');
                if (group.length === 1) {
                    summary.textContent = group[0].summary;
                    const args = (group[0].args || []).map((a) => JSON.stringify(a, null , 2)).join(', ');
                    detail.append(el('code', null, `${group[0].name}(${args})`));
                } else {
                    summary.append(document.createTextNode(`${humanize(group[0].name)} `));
                    summary.append(el('span', 'automation-test-count', `× ${i18n.number(group.length)}`));
                    const list = el('ul', 'automation-test-group');
                    group.forEach((action) => list.append(el('li', null, action.summary)));
                    detail.append(list);
                }
                row.append(summary, detail);
                tbody.append(row);
            });
            table.append(tbody);
            const tableContainer = el('div', 'table-container thin-scrollbar');
            tableContainer.append(table);
            resultEl.append(tableContainer);
        } else {
            resultEl.append(el('p', 'no-data', i18n.t('utilities:automations.test.noActions')));
        }

        if (data.value !== null && data.value !== undefined) {
            resultEl.append(el('h4', 'automation-test-heading automation-test-advanced',
                i18n.t('utilities:automations.test.result')));
            resultEl.append(el('pre', 'automation-test-output thin-scrollbar automation-test-advanced',
                JSON.stringify(data.value, null, 2)));
        }
    };

    /**
     * @param {HTMLButtonElement} clicked
     * @param {() => Promise<Response>} doFetch
     */
    const run = async (clicked, doFetch) => {
        const label = clicked.textContent;
        clicked.disabled = true;
        clicked.textContent = i18n.t('utilities:automations.test.running');
        try {
            const response = await doFetch();
            const data = await response.json().catch(() => ({}));
            if (response.ok) {
                render(data);
            } else {
                resultEl.replaceChildren(el('p', 'automation-test-error',
                    data.error || i18n.t('utilities:automations.test.failed')));
                resultEl.hidden = false;
                resultEl.classList.add('is-error');
            }
        } catch {
            automationsWindow.notification.failure(i18n.t('utilities:automations.test.runFailed'));
        } finally {
            clicked.disabled = false;
            clicked.textContent = label;
        }
    };

    /**
     * @param {HTMLButtonElement} clicked
     * @param {string} path
     */
    const runFiles = (clicked, path) => run(clicked, () =>
        fetch(config.buildUrl('automations_test_files', { slug }), {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ path, version: currentVersion }),
        }));

    /**
     * @param {string} path
     * @param {string} mode
     */
    const setSelection = (path, mode) => {
        selection = { path, mode };
    };

    // Pick a file/folder, remember it, and run against it.
    button.addEventListener('click', async () => {
        const mode = /** @type {FolderPickerMode} */ (button.dataset.mode || 'any');
        const path = await pickAutomationPath(config, mode, defaultPath);
        if (!path) return;
        setSelection(path, 'path');
        runFiles(button, path);
    });
};

// Drive the "add a trigger" area: two buttons ("Add a schedule" / "Add an event")
// each reveal their own panel (only one at a time, via .adding-schedule /
// .adding-event on the .automation-trigger-add container); a row's "Edit" opens the
// schedule panel pre-populated; Cancel collapses back to the buttons. Delegated off
// document so it survives the #automation-triggers HTMX re-renders. Save/Add-event
// are plain HTMX (edit_trigger_id tells the server add vs update for a schedule).
/**
 * @param {I18nService} [i18n]
 * @param {CronBuilderApi} [cronBuilder]
 */
automations.initTriggerEditor = (
    i18n = automationsWindow.PHOTO_ORGANIZER.i18n,
    cronBuilder = /** @type {CronBuilderApi} */ (automationsWindow.PHOTO_ORGANIZER.COMPONENTS.cronBuilder),
) => {
    /**
     * @param {EventTarget | Element | null} target
     * @returns {HTMLElement | null}
     */
    const areaFor = (target) => {
        const origin = target instanceof Element ? target : null;
        const container = origin?.closest('#automation-triggers');
        return /** @type {HTMLElement | null} */ (container?.querySelector('.automation-trigger-add') ?? null);
    };

    /** @param {HTMLElement} area */
    const showScope = (area) => {
        const type = /** @type {HTMLSelectElement} */ (area.querySelector('[name="scope_type"]')).value;
        /** @type {HTMLElement} */ (area.querySelector('.schedule-scope-media-dirs')).hidden = type !== 'media_dirs';
        /** @type {HTMLElement} */ (area.querySelector('.schedule-scope-paths')).hidden = type !== 'paths';
        /** @type {HTMLElement} */ (area.querySelector('.schedule-scope-everything')).hidden = type !== 'everything';
    };

    /** @param {HTMLElement} area @param {string} path */
    const addScopePath = (area, path) => {
        const list = /** @type {HTMLElement} */ (area.querySelector('.schedule-scope-path-list'));
        if ([...list.querySelectorAll('input[name="folder_paths"]')].some((input) => /** @type {HTMLInputElement} */ (input).value === path)) return;
        const row = document.createElement('div');
        row.className = 'schedule-scope-path';
        const input = document.createElement('input');
        input.type = 'hidden';
        input.name = 'folder_paths';
        input.value = path;
        const value = document.createElement('input');
        value.type = 'text';
        value.className = 'form-control schedule-scope-path-value';
        value.value = path;
        value.readOnly = true;
        value.setAttribute('aria-label', area.dataset.selectedFolderLabel || '');
        const remove = document.createElement('button');
        remove.type = 'button';
        remove.className = 'btn-secondary js-remove-scope-path';
        remove.textContent = area.dataset.removeLabel || '';
        remove.setAttribute('aria-label', `${remove.textContent} ${path}`);
        row.append(input, value, remove);
        list.append(row);
    };

    /**
     * @param {HTMLElement | null} area
     * @param {{ cron?: string, triggerId?: string, title: string, scope?: {scope_type?: string, media_dir_ids?: string[], folder_paths?: string[]} }} opts
     */
    const openSchedule = (area, { cron, triggerId, title, scope = {} }) => {
        if (!area) return;
        /** @type {HTMLInputElement} */ (area.querySelector('[name="edit_trigger_id"]')).value = triggerId || '';
        /** @type {HTMLElement} */ (area.querySelector('.schedule-editor-title')).textContent = title;
        const mount = /** @type {HTMLElement} */ (area.querySelector('[data-cron-builder]'));
        cronBuilder.initAll(mount);
        if (cron) cronBuilder.setCron(mount, cron); else cronBuilder.reset(mount);
        const selectedDirs = new Set(scope.media_dir_ids || []);
        area.querySelectorAll('[name="media_dir_ids"]').forEach((input) => {
            const checkbox = /** @type {HTMLInputElement} */ (input);
            checkbox.checked = selectedDirs.has(checkbox.value);
        });
        const scopeType = scope.scope_type || (scope.folder_paths?.length ? 'paths' : (scope.media_dir_ids?.length ? 'media_dirs' : 'everything'));
        /** @type {HTMLSelectElement} */ (area.querySelector('[name="scope_type"]')).value = scopeType;
        /** @type {HTMLElement} */ (area.querySelector('.schedule-scope-path-list')).replaceChildren();
        (scope.folder_paths || []).forEach((path) => addScopePath(area, path));
        showScope(area);
        area.classList.remove('adding-event');
        area.classList.add('adding-schedule');
        area.scrollIntoView({ block: 'nearest' });
    };

    /** @param {HTMLElement | null} area */
    const openEvent = (area) => {
        if (!area) return;
        area.classList.remove('adding-schedule');
        area.classList.add('adding-event');
        area.scrollIntoView({ block: 'nearest' });
    };

    /** @param {HTMLElement | null} area */
    const collapse = (area) => {
        if (!area) return;
        /** @type {HTMLInputElement} */ (area.querySelector('[name="edit_trigger_id"]')).value = '';
        area.classList.remove('adding-schedule', 'adding-event');
    };

    // Gate Save on cron validity. The builder reports preset/builder output as valid
    // outright; only the Advanced field is checked against the server (croniter is the
    // authoritative source), debounced and guarded against stale responses. Save is
    // disabled whenever the cron is invalid; the error line shows only for a non-empty
    // invalid expression (an empty field already reads "Enter a cron…").
    /**
     * @param {HTMLElement} area
     * @param {{ valid: boolean, showError: boolean }} state
     */
    const applyValidity = (area, { valid, showError }) => {
        /** @type {HTMLButtonElement} */ (area.querySelector('.js-save-schedule')).disabled = !valid;
        /** @type {HTMLElement} */ (area.querySelector('.schedule-editor-error')).hidden = !showError;
    };

    /** @type {number | undefined} */
    let validateTimer;
    /**
     * @param {HTMLElement} area
     * @param {string} cron
     */
    const validateOnServer = (area, cron) => {
        clearTimeout(validateTimer);
        if (!cron) { applyValidity(area, { valid: false, showError: false }); return; }
        validateTimer = setTimeout(async () => {
            const url = `${automationsWindow.APP_CONFIG.urls.automations_validate_cron}?cron=${encodeURIComponent(cron)}`;
            try {
                const { valid } = await (await fetch(url)).json();
                if (/** @type {HTMLInputElement} */ (area.querySelector('[name="cron"]')).value === cron) {
                    applyValidity(area, { valid, showError: !valid });
                }
            } catch { /* leave Save as-is on a network error; the server still re-validates on save */ }
        }, 250);
    };

    document.addEventListener('cron:change', (event) => {
        const area = areaFor(event.target);
        if (!area) return;
        if (event.detail.valid === null) validateOnServer(area, event.detail.cron);
        else { clearTimeout(validateTimer); applyValidity(area, { valid: true, showError: false }); }
    });

    document.addEventListener('change', (event) => {
        if (event.target instanceof Element && event.target.matches('[name="scope_type"]')) {
            const area = areaFor(event.target);
            if (area) showScope(area);
        }
    });

    document.addEventListener('click', (event) => {
        const origin = event.target instanceof Element ? event.target : null;
        if (!origin) return;
        const add = origin.closest('.js-add-schedule');
        const edit = /** @type {HTMLElement | null} */ (origin.closest('.js-edit-schedule'));
        const addEvent = origin.closest('.js-add-event');
        const cancel = origin.closest('.js-cancel');
        const addPath = origin.closest('.js-add-scope-path');
        const removePath = origin.closest('.js-remove-scope-path');
        if (add) {
            openSchedule(areaFor(add), { title: i18n.t('utilities:automations.triggers.addSchedule') });
        } else if (edit) {
            openSchedule(areaFor(edit), {
                cron: edit.dataset.cronValue,
                triggerId: edit.dataset.triggerId,
                scope: JSON.parse(edit.dataset.scope || '{}'),
                title: i18n.t('utilities:automations.triggers.editSchedule'),
            });
        } else if (addEvent) {
            openEvent(areaFor(addEvent));
        } else if (cancel) {
            collapse(areaFor(cancel));
        } else if (removePath) {
            removePath.closest('.schedule-scope-path')?.remove();
        } else if (addPath) {
            const area = areaFor(addPath);
            const previous = /** @type {HTMLInputElement | null} */ (area?.querySelector('.schedule-scope-path input:last-of-type') ?? null)?.value;
            automationsWindow.PHOTO_ORGANIZER.pickFolder({
                mode: 'folder', startPath: previous || area?.dataset.defaultPath || null,
            }).then((path) => { if (path && area?.isConnected) addScopePath(area, path); });
        }
    });
};

// Wire the automation-builder conversation to the shared chat dialog controller. Only
// the automation-specific glue lives here -- the URLs, and the policy that a finished
// (or cancelled) generation reloads so the published code / draft and server-rendered
// transcript take effect, while a FAILED run stays open for a follow-up. System
// automations render a read-only transcript (no form), so initChatDialog returns null.
/**
 * @param {string} slug
 * @param {string} startStatus
 * @param {AppConfig} config
 * @param {I18nService} i18n
 * @returns {ChatDialogApi | null}
 */
automations.initAutomationChat = (slug, startStatus, config, i18n) => {
    if (!automationsWindow.PHOTO_ORGANIZER.COMPONENTS.initChatDialog) return null;
    return automationsWindow.PHOTO_ORGANIZER.COMPONENTS.initChatDialog('automation-chat', {
        startStatus,
        statusUrl: () => config.buildUrl('automations_status', { slug }),
        onSend: async (message) => {
            const response = await fetch(config.buildUrl('automations_chat', { slug }), {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ message })
            });
            if (response.ok) return { ok: true };
            const body = await response.json().catch(() => ({}));
            return { ok: false, error: body.error };
        },
        onCancel: () => fetch(config.buildUrl('automations_cancel', { slug }), { method: 'POST' }),
        onSettled: (body) => {
            if (body.status !== 'FAILED') window.location.reload();
        },
        cancelConfirm: {
            title: i18n.t('components:chat.cancelGeneration'),
            message: i18n.t('utilities:automations.chat.cancelMessage'),
            confirmText: i18n.t('components:chat.cancelGeneration'),
        },
    });
};
