// @ts-check

window.PHOTO_ORGANIZER = window.PHOTO_ORGANIZER || {};
window.PHOTO_ORGANIZER.people = window.PHOTO_ORGANIZER.people || {};

/**
 * Show the suggested people a page at a time: one row of them, however many columns
 * list.css gives the window, or two people on a phone, where they stack.
 * @param {HTMLElement} panel
 * @param {I18nService} i18n
 */
const initSuggestionPages = (panel, i18n) => {
    const placeKey = 'people-suggestions-first';
    const cards = /** @type {HTMLElement[]} */ (Array.from(panel.querySelectorAll('.people-suggestion')));
    const nav = /** @type {HTMLElement} */ (panel.querySelector('.page-navigation'));
    const previous = /** @type {HTMLButtonElement} */ (nav.querySelector('.suggestions-prev'));
    const next = /** @type {HTMLButtonElement} */ (nav.querySelector('.suggestions-next'));
    const label = /** @type {HTMLElement} */ (nav.querySelector('.page-info'));
    const phone = window.matchMedia?.('(max-width: 640px)') ?? { matches: false };
    const list = /** @type {HTMLElement} */ (panel.querySelector('.people-suggestion-list'));
    const columns = () => getComputedStyle(list).gridTemplateColumns.split(' ').length;

    // Saving a name or dismissing someone reloads the page: come back to the same place.
    let first = Number(sessionStorage.getItem(placeKey)) || 0;
    sessionStorage.removeItem(placeKey);
    panel.addEventListener('submit', () => sessionStorage.setItem(placeKey, String(first)));

    /** @param {number} change - how many pages to move */
    const show = (change) => {
        const size = phone.matches ? 2 : columns();
        const pages = Math.ceil(cards.length / size);
        const page = Math.min(Math.max(Math.floor(first / size) + change, 0), pages - 1);
        first = page * size;
        cards.forEach((card, i) => { card.hidden = i < first || i >= first + size; });
        nav.hidden = pages < 2;
        label.textContent = i18n.t('common:pageOf', { page: i18n.number(page + 1), total: i18n.number(pages) });
        [{ button: previous, off: page === 0 }, { button: next, off: page === pages - 1 }].forEach(({ button, off }) => {
            button.disabled = off;
            button.classList.toggle('disabled', off);
        });
    };
    previous.addEventListener('click', () => show(-1));
    next.addEventListener('click', () => show(1));
    window.addEventListener('resize', () => show(0));
    show(0);
};

/**
 * A suggestion's card can be saved once it has a name.
 * @param {HTMLElement} panel
 */
const initSuggestionNames = (panel) => {
    panel.querySelectorAll('.people-suggestion-name').forEach((form) => {
        const name = /** @type {HTMLSelectElement} */ (form.querySelector('[name="name"]'));
        const save = /** @type {HTMLButtonElement} */ (form.querySelector('[type="submit"]'));
        const update = () => { save.disabled = !name.value; };
        name.addEventListener('change', update);
        update();  // browsers can restore the choice when the page is revisited
    });
};

/**
 * The dialog that shows every face of a suggestion, to leave out any that aren't that
 * person before naming them.
 * @param {HTMLElement} panel
 * @param {I18nService} i18n
 * @param {AppConfig} config
 */
const initSuggestionCheck = (panel, i18n, config) => {
    if (!document.getElementById('suggestionModal')) return;
    const modal = window.PHOTO_ORGANIZER.COMPONENTS.modal.init('suggestionModal');
    /** @param {string} selector */
    const find = (selector) => /** @type {HTMLElement} */ (modal.element.querySelector(selector));
    const form = /** @type {HTMLFormElement} */ (find('form'));
    const faces = find('.suggestion-faces');
    const count = find('.suggestion-count');
    const name = /** @type {HTMLSelectElement} */ (find('[name="name"]'));
    const save = /** @type {HTMLButtonElement} */ (find('.js-save'));
    const dismiss = /** @type {HTMLButtonElement} */ (find('.js-dismiss'));
    let opened = 0;

    /** @param {boolean} kept */
    const faceIds = (kept) => Array.from(faces.querySelectorAll(`.suggestion-face:has([aria-pressed="${kept}"])`))
        .map((face) => /** @type {HTMLElement} */ (face).dataset.faceId || '');

    const update = () => {
        const kept = faceIds(true).length;
        const total = kept + faceIds(false).length;
        save.disabled = kept === 0 || !name.value;
        dismiss.disabled = total === 0;
        count.textContent = total ? i18n.t('people:suggestion.selected', { selected: i18n.number(kept), total: i18n.number(total) }) : '';
    };

    /** @param {string} suggestionId */
    const open = async (suggestionId) => {
        opened += 1;
        const request = opened;
        form.action = config.buildUrl('people_suggestion_name', { suggestion_id: suggestionId });
        dismiss.formAction = config.buildUrl('people_suggestion_dismiss', { suggestion_id: suggestionId });
        name.value = '';
        name.dispatchEvent(new Event('change', { bubbles: true }));
        faces.textContent = i18n.t('people:suggestion.loading');
        update();
        modal.open();
        try {
            const response = await fetch(config.buildUrl('people_suggestion_faces', { suggestion_id: suggestionId }));
            const body = await response.text();
            if (request !== opened) return;  // another suggestion was opened meanwhile
            if (response.ok) faces.innerHTML = body;
            else faces.textContent = response.status === 404 ? body : i18n.t('people:suggestion.loadFailed');
        } catch {
            if (request === opened) faces.textContent = i18n.t('people:suggestion.loadFailed');
        }
        if (request === opened) update();
    };

    panel.addEventListener('click', (event) => {
        if (!(event.target instanceof Element)) return;
        const opener = event.target.closest('.js-check-faces');
        if (opener instanceof HTMLElement) {
            open(opener.dataset.suggestionId || '');
            return;
        }
        const toggle = event.target.closest('.suggestion-face-toggle');
        if (!toggle) return;
        const kept = toggle.getAttribute('aria-pressed') !== 'true';
        toggle.setAttribute('aria-pressed', String(kept));
        toggle.closest('.suggestion-face')?.classList.toggle('selected', kept);
        update();
    });

    name.addEventListener('change', update);
    form.addEventListener('submit', () => {
        /** @type {[string, string[]][]} */
        const fields = [['chosen', faceIds(true)], ['left_out', faceIds(false)], ['faces', faceIds(true).slice(-4)]];
        find('.suggestion-choices').replaceChildren(...fields.flatMap(([field, ids]) => ids.map((id) => {
            const input = document.createElement('input');
            input.type = 'hidden';
            input.name = field;
            input.value = id;
            return input;
        })));
    });
};

/**
 * @param {I18nService} i18n
 * @param {AppConfig} config
 * @returns {PeopleListApi}
 */
window.PHOTO_ORGANIZER.people.initList = (i18n, config) => {
    const addModal = window.PHOTO_ORGANIZER.COMPONENTS.modal.init('addModal');
    const editModal = window.PHOTO_ORGANIZER.COMPONENTS.modal.init('editModal');
    window.PHOTO_ORGANIZER.COMPONENTS.intlDateInput?.initAll(i18n, addModal.element);
    window.PHOTO_ORGANIZER.COMPONENTS.intlDateInput?.initAll(i18n, editModal.element);

    /**
     * @param {ModalControl} modal
     * @param {string} name
     * @returns {HTMLInputElement}
     */
    const getInput = (modal, name) => {
        const input = modal.element.querySelector(`[name="${name}"]`);
        if (!(input instanceof HTMLInputElement)) {
            throw new Error(`Expected input ${name} in modal`);
        }
        return input;
    };

    /**
     * @param {ModalControl} modal
     * @param {string} name
     * @returns {HTMLSelectElement | null}
     */
    const getSelect = (modal, name) => {
        const select = modal.element.querySelector(`[name="${name}"]`);
        return select instanceof HTMLSelectElement ? select : null;
    };

    /**
     * @param {ModalControl} modal
     * @param {string | null | undefined} value
     */
    const setBirthdate = (modal, value) => {
        const control = modal.element.querySelector('.intl-date-input-control');
        if (control instanceof HTMLElement && control.intlDateInput) {
            control.intlDateInput.setValue(value || '');
        }
    };

    const openAddModal = () => {
        const personNameInput = getInput(addModal, 'name');
        const genderSelect = getSelect(addModal, 'gender');
        personNameInput.value = '';
        setBirthdate(addModal, '');
        if (genderSelect) {
            genderSelect.value = '';
            genderSelect.dispatchEvent(new Event('change', { bubbles: true }));
        }
        personNameInput.focus();
        addModal.open();
    };

    /**
     * @param {number} personId
     * @param {string} personName
     * @param {string | undefined} birthdate
     * @param {number | null | undefined} gender
     */
    const openEditModal = (personId, personName, birthdate, gender) => {
        const personNameInput = getInput(editModal, 'name');
        const genderSelect = getSelect(editModal, 'gender');
        editModal.setFormAction(config.buildUrl('people_update', {person_id: personId}));
        personNameInput.value = personName;
        setBirthdate(editModal, birthdate);
        if (genderSelect) {
            genderSelect.value = gender === null ? '' : String(gender);
            genderSelect.dispatchEvent(new Event('change', { bubbles: true }));
        }
        personNameInput.focus();
        editModal.open();
    };

    /**
     * @param {number} personId
     * @param {string} personName
     */
    const confirmDelete = async (personId, personName) => {
        const confirmed = await window.PHOTO_ORGANIZER.confirmDialog({
            title: i18n.t('people:delete.title'),
            message: i18n.t('people:delete.message', { name: personName }),
            confirmText: i18n.t('common:delete'),
            confirmClass: 'btn-danger',
        });
        if (!confirmed) return;

        const form = document.createElement('form');
        form.method = 'POST';
        form.action = config.buildUrl('people_delete', { person_id: personId });
        // A native form submit bypasses the fetch/htmx hooks in security.js that
        // attach X-CSRF-Token, so carry the token as a field like the server-
        // rendered forms do.
        const csrfInput = document.createElement('input');
        csrfInput.type = 'hidden';
        csrfInput.name = 'csrf_token';
        csrfInput.value = config.csrfToken || '';
        form.appendChild(csrfInput);
        document.body.appendChild(form);
        form.submit();
    };

    document.querySelectorAll('.js-add-person').forEach((button) => {
        button.addEventListener('click', openAddModal);
    });

    // Only on the page when there are suggested people.
    const suggestions = document.querySelector('.people-suggestions');
    if (suggestions instanceof HTMLElement) {
        window.PHOTO_ORGANIZER.COMPONENTS.initFacePreview?.(suggestions, i18n, config);
        initSuggestionPages(suggestions, i18n);
        initSuggestionNames(suggestions);
        initSuggestionCheck(suggestions, i18n, config);
    }

    const search = document.getElementById('people-search');
    if (search instanceof HTMLInputElement) {
        const cards = /** @type {NodeListOf<HTMLElement>} */ (document.querySelectorAll('.people-card'));
        const empty = document.querySelector('.people-search-empty');
        // Ignores case and accents, so "zoe" finds "Zoë".
        const plain = (/** @type {string} */ text) => text.normalize('NFD').replace(/\p{M}/gu, '').toLowerCase();
        const filter = () => {
            const query = plain(search.value.trim());
            let found = 0;
            cards.forEach((card) => {
                card.hidden = !plain(card.querySelector('.person-name')?.textContent || '').includes(query);
                if (!card.hidden) found += 1;
            });
            if (empty instanceof HTMLElement) empty.hidden = found > 0;
        };
        search.addEventListener('input', filter);
        // Browsers can restore the typed text when the page is revisited.
        filter();
    }

    document.querySelector('.people-cards')?.addEventListener('click', (event) => {
        if (!(event.target instanceof Element)) return;
        const action = event.target.closest('[data-action]');
        if (!(action instanceof HTMLElement)) return;
        window.PHOTO_ORGANIZER.COMPONENTS?.closeDropdownMenus?.();

        if (action.dataset.action === 'edit') {
            const gender = action.dataset.personGender === ''
                ? null
                : Number(action.dataset.personGender);
            openEditModal(
                Number(action.dataset.personId),
                action.dataset.personName || '',
                action.dataset.personBirthdate,
                gender,
            );
        } else if (action.dataset.action === 'delete') {
            confirmDelete(Number(action.dataset.personId), action.dataset.personName || '');
        }
    });

    return {
        openAddModal,
        openEditModal,
        confirmDelete
    }
};
