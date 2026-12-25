// @ts-check

window.PHOTO_ORGANIZER = window.PHOTO_ORGANIZER || {};
window.PHOTO_ORGANIZER.labels = window.PHOTO_ORGANIZER.labels || {};

/**
 * The label page: photos from best to worst match, and a line after the last one that gets
 * the label. Only the photos around the line are on the page, since there can be thousands.
 *
 * While the slider moves, the page stays still and a small strip over it shows the photos on
 * both sides of the line. The page follows when the slider is let go.
 * @param {I18nService} i18n
 * @param {AppConfig} _config
 */
window.PHOTO_ORGANIZER.labels.initLabelPage = (i18n, _config) => {
    const page = document.getElementById('label-page');
    if (!page) return;

    /** @typedef {[id: number, score: number, ratio: number, isVideo: boolean]} Match */

    const above = 12;  // photos above the line at first, or fewer so the line is in view
    const fewestAbove = 3;
    const below = 40;
    const more = 80;  // photos added by a "show more" button
    const curve = 5;  // smaller gives the low counts more of the slider
    const stripDelay = 80;  // ms between strips while dragging, so each has time to load
    const stripLinger = 1000;  // ms the strip stays after an arrow key, so it doesn't flash
    const find = (/** @type {string} */ id) => /** @type {HTMLElement} */ (document.getElementById(id));
    const form = /** @type {HTMLFormElement} */ (find('label-form'));
    const phrase = /** @type {HTMLInputElement} */ (find('label-phrase'));
    const slider = /** @type {HTMLInputElement} */ (find('label-cut'));
    const threshold = /** @type {HTMLInputElement} */ (find('label-threshold'));
    const save = /** @type {HTMLButtonElement} */ (find('label-save'));
    const grid = find('label-photos');
    const strip = find('label-strip');
    const stripPhotos = [...strip.querySelectorAll('img')];
    const better = find('label-better');
    const worse = find('label-worse');
    const line = /** @type {HTMLElement} */ (
        /** @type {HTMLTemplateElement} */ (find('label-line')).content.firstElementChild);

    /** @type {Match[]} */
    let matches = [];
    let suggested = 0;
    let cut = 0;    // how many photos get the label
    let start = 0;  // the photos on the page: matches[start] up to matches[end]
    let end = 0;
    let looked = '';
    let request = 0;
    let stripTimer = 0;
    let hideTimer = 0;

    /** @param {string} [name] */
    const note = (name) => {
        /** @type {NodeListOf<HTMLElement>} */ (page.querySelectorAll('[data-note]')).forEach((element) => {
            element.hidden = element.dataset.note !== name;
        });
    };

    /** The score that a photo needs, between the last one above the line and the first below. */
    const cutoff = () => {
        if (cut === 0) return Math.max(suggested, (matches[0]?.[1] ?? 0) + 0.0001);
        const last = matches[cut - 1][1];
        return cut === matches.length ? last - 0.000001 : (last + matches[cut][1]) / 2;
    };

    // Most labels are a small part of the library, so half of the slider covers the first few
    // hundred photos of tens of thousands.
    const steps = Number(slider.max);
    const countAt = (/** @type {number} */ position) => (
        Math.round(curve * ((1 + matches.length / curve) ** (position / steps) - 1)));
    const positionOf = (/** @type {number} */ count) => (
        matches.length ? Math.round(steps * Math.log1p(count / curve) / Math.log1p(matches.length / curve)) : 0);

    /**
     * @param {HTMLImageElement} image
     * @param {number} index
     */
    const showImage = (image, index) => {
        const [id, , , isVideo] = matches[index];
        image.onerror = () => {
            image.onerror = null;
            image.src = (isVideo ? page.dataset.videoFallback : page.dataset.photoFallback) ?? '';
        };
        image.src = ((isVideo ? page.dataset.videoUrl : page.dataset.photoUrl) ?? '').replace('/0/', `/${id}/`);
    };

    /** @param {number} index */
    const photo = (index) => {
        const ratio = matches[index][2];
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'label-photo';
        button.dataset.index = String(index);
        button.style.setProperty('--ratio', String(ratio));
        button.setAttribute('aria-label', grid.dataset.photoText ?? '');
        const image = document.createElement('img');
        image.loading = 'lazy';
        image.alt = '';
        showImage(image, index);
        button.append(image);
        return button;
    };

    const drawStrip = () => {
        window.clearTimeout(stripTimer);
        stripTimer = 0;
        stripPhotos.forEach((image, i) => {
            const index = cut - stripPhotos.length / 2 + i;
            const exists = matches[index] !== undefined;
            // Hidden, not removed: the line in the strip stays where it is.
            image.style.visibility = exists ? '' : 'hidden';
            if (exists) showImage(image, index);
        });
    };

    const showStrip = () => {
        window.clearTimeout(hideTimer);
        if (!strip.hidden || !matches.length) return;
        drawStrip();
        strip.hidden = false;
    };

    const hideStrip = () => {
        window.clearTimeout(hideTimer);
        window.clearTimeout(stripTimer);
        stripTimer = 0;
        strip.hidden = true;
    };

    const drawCount = () => {
        const count = i18n.number(cut);
        find('label-count').textContent = count;
        slider.setAttribute('aria-valuetext', count);
        threshold.value = String(cutoff());
    };

    const drawLine = () => {
        const onPage = matches.length && Math.min(Math.max(cut, start), end) === cut;
        if (onPage) grid.insertBefore(line, grid.querySelector(`[data-index="${cut}"]`));
        else line.remove();
        slider.value = String(positionOf(cut));
        drawCount();
    };

    const draw = () => {
        line.remove();
        grid.replaceChildren(...Array.from({ length: end - start }, (_, i) => photo(start + i)));
        better.hidden = start === 0;
        worse.hidden = end === matches.length;
        drawLine();
    };

    /** @param {number} count */
    const setCut = (count) => {
        cut = count;
        // Copies of a photo score the same, so a line can't go between them.
        while (cut > 0 && cut !== matches.length && matches[cut][1] === matches[cut - 1][1]) cut += 1;
    };

    const showAroundLine = () => {
        start = Math.max(0, cut - above);
        end = Math.min(matches.length, cut + below);
        draw();
    };

    /** Leave out photos above the line until it is in view, so nobody has to scroll to it. */
    const fitLine = () => {
        while (cut - start > fewestAbove && line.getBoundingClientRect().bottom > window.innerHeight) {
            grid.firstElementChild?.remove();
            start += 1;
            better.hidden = false;
        }
    };

    /** Bring the photos in line with the slider once it is let go. */
    const follow = () => {
        const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
        showAroundLine();
        if (!reduced) grid.animate?.([{ opacity: 0 }, { opacity: 1 }], 200);
        // The slider can be used from further down the page, because it stays in view.
        const hidden = form.getBoundingClientRect().bottom - grid.getBoundingClientRect().top;
        if (window.scrollY > 0 && hidden > 0) window.scrollBy({ top: -hidden, behavior: 'instant' });
        fitLine();
    };

    /** @param {string} startAt the label's cutoff, or empty for Yaffo's suggestion */
    const load = async (startAt) => {
        const text = phrase.value.trim();
        looked = text;
        const current = ++request;
        save.disabled = true;
        slider.disabled = true;
        if (!text) {
            matches = [];
            cut = 0;
            showAroundLine();
            note();
            return;
        }
        note('loading');
        const query = new URLSearchParams({ phrase: text });
        if (startAt) query.set('threshold', startAt);
        try {
            const response = await fetch(`${page.dataset.matchesUrl}?${query}`);
            if (!response.ok) throw new Error(`HTTP ${response.status}`);
            const found = await response.json();
            if (current !== request) return;  // the phrase changed again meanwhile
            matches = found.photos;
            suggested = found.suggested;
        } catch (error) {
            if (current !== request) return;
            console.error('Could not match the phrase', error);
            looked = '';  // so the same phrase can be tried again
            note('failed');
            return;
        }
        const from = startAt ? Number(startAt) : suggested;
        setCut(matches.filter((match) => match[1] >= from).length);
        slider.disabled = !matches.length;
        save.disabled = false;
        showAroundLine();
        if (!matches.length) note('empty');
        else if (!startAt && cut === 0) note('none');
        else note(startAt ? undefined : 'moved');
        fitLine();
    };

    const lookAgain = () => {
        if (phrase.value.trim() !== looked) void load('');
    };

    phrase.addEventListener('change', lookAgain);
    phrase.addEventListener('keydown', (event) => {
        if (event.key !== 'Enter') return;
        event.preventDefault();  // look at the photos before saving
        lookAgain();
    });
    slider.addEventListener('input', () => {
        setCut(countAt(Number(slider.value)));
        note();
        drawCount();
        showStrip();
        if (!stripTimer) stripTimer = window.setTimeout(drawStrip, stripDelay);
    });
    slider.addEventListener('change', () => {
        hideStrip();
        follow();
    });
    slider.addEventListener('pointerdown', showStrip);
    // Let go where it started, there is no change event.
    window.addEventListener('pointerup', hideStrip);
    window.addEventListener('pointercancel', hideStrip);
    slider.addEventListener('blur', hideStrip);
    // The arrow keys move the line by one photo, which a step of the slider usually isn't.
    const towardMore = getComputedStyle(slider).direction === 'rtl' ? 'ArrowLeft' : 'ArrowRight';
    slider.addEventListener('keydown', (event) => {
        if (!event.key.startsWith('Arrow')) return;
        event.preventDefault();
        if (event.key === 'ArrowUp' || event.key === towardMore) {
            setCut(Math.min(matches.length, cut + 1));
        } else {
            cut = Math.max(0, cut - 1);
            while (cut > 0 && matches[cut][1] === matches[cut - 1][1]) cut -= 1;
        }
        note();
        slider.value = String(positionOf(cut));
        drawCount();
        showStrip();
        drawStrip();
    });
    slider.addEventListener('keyup', (event) => {
        if (!event.key.startsWith('Arrow')) return;
        follow();
        hideTimer = window.setTimeout(hideStrip, stripLinger);
    });
    grid.addEventListener('click', (event) => {
        const button = event.target instanceof Element ? event.target.closest('.label-photo') : null;
        if (!(button instanceof HTMLElement)) return;
        setCut(Number(button.dataset.index) + 1);
        end = Math.max(end, cut);
        note();
        if (end > start + grid.querySelectorAll('.label-photo').length) draw();
        else drawLine();
    });
    better.addEventListener('click', () => {
        start = Math.max(0, start - more);
        draw();
    });
    worse.addEventListener('click', () => {
        end = Math.min(matches.length, end + more);
        draw();
    });

    let confirmed = false;
    form.addEventListener('submit', async (event) => {
        const button = event.submitter;
        if (button?.id !== 'label-delete' || confirmed) return;
        event.preventDefault();
        confirmed = await window.PHOTO_ORGANIZER.confirmDialog({
            title: i18n.t('media:labels.deleteTitle'),
            message: i18n.t('media:labels.deleteMessage'),
            confirmText: i18n.t('media:labels.delete'),
            confirmClass: 'btn-danger',
        });
        if (confirmed) form.requestSubmit(button);
    });

    if (!('canMatch' in page.dataset)) return;
    const isNew = !threshold.value;
    void load(threshold.value).then(() => {
        if (isNew && cut > 0) note();  // nothing moved: this is the first suggestion
    });
};
