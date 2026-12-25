// @ts-check

window.PHOTO_ORGANIZER = window.PHOTO_ORGANIZER || {};
window.PHOTO_ORGANIZER.filters = window.PHOTO_ORGANIZER.filters || {};

/**
 * The gallery's search box, part of the filter form. Enter searches for the text. Existing
 * labels whose name fits it are suggested above that.
 * @param {I18nService} i18n
 * @param {AppConfig} _config
 */
window.PHOTO_ORGANIZER.filters.initPhotoSearch = (i18n, _config) => {
    const input = document.querySelector('#photo-search input');
    const list = document.getElementById('photo-search-suggestions');
    if (!(input instanceof HTMLInputElement) || !list) return;  // the search model isn't installed

    const maxLabels = 5;
    // Ignores case and accents, so "noel" finds "Noël".
    const plain = (/** @type {string} */ text) => text.normalize('NFD').replace(/\p{M}/gu, '').toLowerCase();
    const labels = /** @type {HTMLElement[]} */ ([...list.querySelectorAll('[data-url]')]);
    const searchFor = /** @type {HTMLElement} */ (list.querySelector('[data-search]'));
    const button = document.querySelector('#photo-search button');
    const searched = input.value;
    /** @type {HTMLElement | null} */
    let selected = null;

    /** @param {HTMLElement | null} option */
    const select = (option) => {
        selected?.removeAttribute('aria-selected');
        selected = option;
        option?.setAttribute('aria-selected', 'true');
        if (option) input.setAttribute('aria-activedescendant', option.id);
        else input.removeAttribute('aria-activedescendant');
    };

    /** @param {boolean} open */
    const setOpen = (open) => {
        list.hidden = !open;
        input.setAttribute('aria-expanded', String(open));
        if (!open) select(null);
    };

    const suggest = () => {
        const text = plain(input.value.trim());
        let shown = 0;
        for (const label of labels) {
            const fits = text !== '' && shown < maxLabels && plain(label.dataset.name ?? '').includes(text);
            label.hidden = !fits;
            if (fits) shown += 1;
        }
        select(null);
        searchFor.textContent = i18n.t('media:filters.searchFor', { text: input.value.trim() });
        // Without a label to offer, Enter does all the list could.
        setOpen(shown > 0);
    };

    /** @param {HTMLElement} option */
    const choose = (option) => {
        setOpen(false);
        if (option.dataset.url) window.location.assign(option.dataset.url);
        else input.form?.requestSubmit();
    };

    input.addEventListener('input', suggest);
    input.addEventListener('blur', () => setOpen(false));
    // The browser's own clear button: an emptied box means no search.
    input.addEventListener('search', () => {
        if (input.value === '' && searched !== '') input.form?.requestSubmit();
    });
    // The first search loads the model, which takes a few seconds: show that it started.
    input.form?.addEventListener('submit', () => {
        if (input.value.trim() !== '') button?.setAttribute('aria-busy', 'true');
    });
    // Coming back with the browser's Back button can show the page as it was left.
    window.addEventListener('pageshow', () => button?.removeAttribute('aria-busy'));
    input.addEventListener('keydown', (event) => {
        if (event.isComposing) return;  // this Enter only finishes a character being composed
        if (event.key === 'Enter') {
            event.preventDefault();
            choose(selected ?? searchFor);
            return;
        }
        if (list.hidden) return;
        const options = [...labels.filter((label) => !label.hidden), searchFor];
        const at = selected ? options.indexOf(selected) : -1;
        if (event.key === 'ArrowDown') select(options[(at + 1) % options.length]);
        else if (event.key === 'ArrowUp') select(options[at <= 0 ? options.length - 1 : at - 1]);
        else if (event.key === 'Escape') setOpen(false);  // and keep the text, which the browser would clear
        else return;
        event.preventDefault();
    });
    // Pressing a suggestion must not blur the box first, which would hide it.
    list.addEventListener('mousedown', (event) => event.preventDefault());
    list.addEventListener('click', (event) => {
        const option = event.target instanceof Element ? event.target.closest('li') : null;
        if (option) choose(option);
    });
};
