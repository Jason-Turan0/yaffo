// @ts-check

window.PHOTO_ORGANIZER = window.PHOTO_ORGANIZER || {};
window.PHOTO_ORGANIZER.COMPONENTS = window.PHOTO_ORGANIZER.COMPONENTS || {};

/**
 * Show the photo a face was cropped from, with the face outlined: a popover on hover,
 * the same popover from a button on a touch tablet, and a dialog from it on a phone.
 *
 * Each `.face` in `container` describes itself with data-face-id, data-source (its
 * photo's URL, empty for a video), data-media-type and data-region (its detection box
 * as JSON, in source pixels). Clicking a `.face-preview-button` inside it, or the face
 * itself when it is a <button>, opens the preview without a hover.
 * @param {HTMLElement} container
 * @param {I18nService} i18n
 * @param {AppConfig} config
 * @param {(faceEl: HTMLElement) => Node[]} [detailsFor] - what to show under the photo
 */
window.PHOTO_ORGANIZER.COMPONENTS.initFacePreview = (container, i18n, config, detailsFor = () => []) => {
    // Edge length of the source-photo preview in either presentation, in CSS pixels.
    const defaultSize = 320;
    // Breathing room around the detection box, as a fraction of its own size — a box
    // drawn tight to the crop reads as if it's cutting the face off.
    const regionPadding = 0.1;
    const opener = '.face-preview-button, button.face';

    const previewModal = document.createElement('div');
    previewModal.className = 'modal face-preview-modal';
    previewModal.setAttribute('role', 'dialog');
    previewModal.setAttribute('aria-modal', 'true');
    previewModal.setAttribute('aria-labelledby', 'face-preview-modal-title');

    const previewModalContent = document.createElement('div');
    previewModalContent.className = 'modal-content';
    const previewHeader = document.createElement('div');
    previewHeader.className = 'modal-header';
    const previewTitle = document.createElement('h2');
    previewTitle.id = 'face-preview-modal-title';
    previewTitle.textContent = i18n.t('common:preview');
    const previewClose = document.createElement('button');
    previewClose.type = 'button';
    previewClose.className = 'modal-close face-preview-modal-close';
    previewClose.setAttribute('aria-label', i18n.t('common:close'));
    previewClose.textContent = '×';
    previewHeader.append(previewTitle, previewClose);
    const previewBody = document.createElement('div');
    previewBody.className = 'modal-body face-preview-modal-body';
    previewModalContent.append(previewHeader, previewBody);
    previewModal.appendChild(previewModalContent);
    document.body.appendChild(previewModal);
    const previewTooltip = document.createElement('div');
    previewTooltip.className = 'tooltip face-tooltip';
    document.body.appendChild(previewTooltip);
    /** @type {HTMLElement | null} */
    let previewOpener = null;

    const placeholderUrl = config.urls.placeholder;
    const phoneViewport = window.matchMedia?.('(max-width: 640px)') ?? { matches: false };
    const precisePointer = window.matchMedia?.('(hover: hover) and (pointer: fine)') ?? { matches: true };

    /**
     * @param {string | undefined} raw
     * @returns {FaceRegion | null}
     */
    const parseRegion = (raw) => {
        if (!raw) return null;
        try {
            return /** @type {FaceRegion} */ (JSON.parse(raw));
        } catch {
            return null;
        }
    };

    // The source photo, box-fitted into a square with the detection
    // outlined on it. The outline is placed once the image reports its natural
    // size: `contain` letterboxes the photo inside the square, so the region — in
    // source-image pixels — has to be scaled and offset onto the *drawn* area
    // rather than the frame.
    /**
     * @param {string} source
     * @param {FaceRegion | null} region
     * @returns {HTMLElement}
     */
    const buildPreview = (source, region) => {
        const preview = document.createElement('div');
        preview.className = 'face-source-preview';

        const image = document.createElement('img');
        image.className = 'face-source-image';
        image.alt = '';
        preview.appendChild(image);

        const box = document.createElement('div');
        box.className = 'face-source-region';
        box.hidden = true;  // until placed, so it can't flash in the corner
        if (region) preview.appendChild(box);

        image.addEventListener('load', () => {
            const { naturalWidth, naturalHeight } = image;
            if (!region || !naturalWidth || !naturalHeight) return;
            // Pad the box by regionPadding of its own size, clamped to the photo so
            // a face at the edge of the frame doesn't push the outline off the image.
            const padX = (region.right - region.left) * regionPadding;
            const padY = (region.bottom - region.top) * regionPadding;
            const left = Math.max(0, region.left - padX);
            const top = Math.max(0, region.top - padY);
            const right = Math.min(naturalWidth, region.right + padX);
            const bottom = Math.min(naturalHeight, region.bottom + padY);

            const previewSize = preview.clientWidth || defaultSize;
            const scale = Math.min(previewSize / naturalWidth, previewSize / naturalHeight);
            const offsetX = (previewSize - naturalWidth * scale) / 2;
            const offsetY = (previewSize - naturalHeight * scale) / 2;
            box.style.left = offsetX + left * scale + 'px';
            box.style.top = offsetY + top * scale + 'px';
            box.style.width = (right - left) * scale + 'px';
            box.style.height = (bottom - top) * scale + 'px';
            box.hidden = false;
        });
        image.addEventListener('error', () => {
            if (image.src !== placeholderUrl) image.src = placeholderUrl;
            box.hidden = true;  // the placeholder isn't the photo; nothing to outline
        }, { once: true });
        image.src = source;  // set last: the listeners have to be attached first

        return preview;
    };

    /**
     * @param {HTMLElement} faceEl
     * @returns {Node[]}
     */
    const previewPartsFor = (faceEl) => {
        const source = faceEl.dataset.source;
        if (source) return [buildPreview(source, parseRegion(faceEl.dataset.region)), ...detailsFor(faceEl)];
        // A video's poster frame is rarely the frame the face came from.
        if (faceEl.dataset.mediaType === 'video') {
            const note = document.createElement('div');
            note.className = 'face-preview-note';
            note.textContent = i18n.t('faces:assignment.videoPreviewUnavailable');
            return [note, ...detailsFor(faceEl)];
        }
        return detailsFor(faceEl);
    };

    /** @param {HTMLElement} faceEl */
    const showTooltip = (faceEl) => {
        previewTooltip.replaceChildren(...previewPartsFor(faceEl));
        previewTooltip.dataset.faceId = faceEl.dataset.faceId || '';
        previewTooltip.classList.add('visible');

        const anchor = faceEl.getBoundingClientRect();
        const tooltipWidth = previewTooltip.offsetWidth;
        const tooltipHeight = previewTooltip.offsetHeight;
        const gutter = 12;
        const gap = 10;
        const maximumCenter = Math.max(
            tooltipWidth / 2 + gutter,
            window.innerWidth - tooltipWidth / 2 - gutter
        );
        const centerX = Math.min(
            Math.max(anchor.left + anchor.width / 2, tooltipWidth / 2 + gutter),
            maximumCenter
        );
        const spaceAbove = anchor.top - gutter;
        const spaceBelow = window.innerHeight - anchor.bottom - gutter;
        const below = spaceAbove < tooltipHeight + gap && spaceBelow > spaceAbove;
        const unclampedTop = below
            ? anchor.bottom + gap
            : anchor.top - tooltipHeight - gap;
        const viewportTop = Math.min(
            Math.max(unclampedTop, gutter),
            Math.max(gutter, window.innerHeight - tooltipHeight - gutter)
        );

        previewTooltip.classList.toggle('tooltip-below', below);
        previewTooltip.style.left = centerX + 'px';
        previewTooltip.style.top = viewportTop + 'px';
        previewTooltip.style.transform = 'translateX(-50%)';
    };

    // Leaves its position alone, so it fades out where it is.
    const hideTooltip = () => {
        previewTooltip.classList.remove('visible');
        delete previewTooltip.dataset.faceId;
    };

    /**
     * @param {HTMLElement} faceEl
     * @param {HTMLElement} opener
     */
    const showModal = (faceEl, opener) => {
        hideTooltip();
        const previewParts = previewPartsFor(faceEl);
        previewBody.replaceChildren(...previewParts);
        previewModal.dataset.faceId = faceEl.dataset.faceId || '';
        previewOpener = opener;
        previewModal.classList.add('active');
        document.body.classList.add('face-preview-modal-open');
        previewClose.focus();
    };

    const hideModal = () => {
        if (!previewModal.classList.contains('active')) return;
        previewModal.classList.remove('active');
        document.body.classList.remove('face-preview-modal-open');
        delete previewModal.dataset.faceId;
        previewOpener?.focus();
        previewOpener = null;
    };

    previewClose.addEventListener('click', hideModal);
    previewModal.addEventListener('click', (event) => {
        if (event.target === previewModal) hideModal();
    });

    /** @param {Event} event */
    const faceOf = (event) => /** @type {HTMLElement | null} */ (
        event.target instanceof Element ? event.target.closest('.face') : null);

    container.addEventListener('click', (event) => {
        const button = event.target instanceof Element ? event.target.closest(opener) : null;
        const faceEl = faceOf(event);
        if (!(button instanceof HTMLElement) || !faceEl) return;
        event.preventDefault();
        if (phoneViewport.matches) {
            showModal(faceEl, button);
        } else if (!precisePointer.matches && previewTooltip.classList.contains('visible')
            && previewTooltip.dataset.faceId === faceEl.dataset.faceId) {
            hideTooltip();
        } else {
            showTooltip(faceEl);
        }
    });

    // Desktop/fine-pointer previews follow hover. Tablets retain the explicit
    // preview button and use the same anchored popover rather than a dialog.
    container.addEventListener('mouseover', (event) => {
        if (phoneViewport.matches || !precisePointer.matches) return;
        const faceEl = faceOf(event);
        if (faceEl) showTooltip(faceEl);
    });
    container.addEventListener('mouseout', (event) => {
        if (phoneViewport.matches || !precisePointer.matches) return;
        if (faceOf(event)) hideTooltip();
    });
    document.addEventListener('click', (event) => {
        const origin = event.target instanceof Element ? event.target : null;
        if (!origin?.closest(`${opener}, .face-tooltip`)) hideTooltip();
    });
    document.addEventListener('keydown', (event) => {
        if (event.key === 'Escape') {
            hideModal();
            hideTooltip();
        }
    });
    // It stays put on screen, so once opened by a tap it would come away from its face.
    window.addEventListener('scroll', () => {
        if (!precisePointer.matches) hideTooltip();
    }, { passive: true });
    phoneViewport.addEventListener?.('change', () => {
        hideModal();
        hideTooltip();
    });
};
