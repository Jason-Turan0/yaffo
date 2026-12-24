// @ts-check

window.PHOTO_ORGANIZER = window.PHOTO_ORGANIZER || {};
window.PHOTO_ORGANIZER.people = window.PHOTO_ORGANIZER.people || {};

/**
 * Show the suggested people a page at a time: one row of them (the columns in list.css),
 * or two on a phone, where they stack.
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
    const tablet = window.matchMedia?.('(max-width: 1200px)') ?? { matches: false };

    // Saving a name or dismissing someone reloads the page: come back to the same place.
    let first = Number(sessionStorage.getItem(placeKey)) || 0;
    sessionStorage.removeItem(placeKey);
    panel.addEventListener('submit', () => sessionStorage.setItem(placeKey, String(first)));

    /** @param {number} change - how many pages to move */
    const show = (change) => {
        const size = phone.matches ? 2 : tablet.matches ? 3 : 5;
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
    [phone, tablet].forEach((width) => width.addEventListener?.('change', () => show(0)));
    show(0);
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

    /** @param {Element | null} [except] */
    const closeMenus = (except) => {
        document.querySelectorAll('.people-card-menu[open]').forEach((menu) => {
            if (menu !== except) menu.removeAttribute('open');
        });
    };
    document.addEventListener('click', (event) => {
        closeMenus(event.target instanceof Element ? event.target.closest('.people-card-menu') : null);
    });
    document.addEventListener('keydown', (event) => {
        if (event.key !== 'Escape') return;
        const summary = document.activeElement?.closest('.people-card-menu[open]')?.querySelector('summary');
        closeMenus();
        summary?.focus();
    });

    document.querySelector('.people-cards')?.addEventListener('click', (event) => {
        if (!(event.target instanceof Element)) return;
        const action = event.target.closest('[data-action]');
        if (!(action instanceof HTMLElement)) return;
        closeMenus();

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
