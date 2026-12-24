// @ts-check

window.PHOTO_ORGANIZER = window.PHOTO_ORGANIZER || {};
window.PHOTO_ORGANIZER.COMPONENTS = window.PHOTO_ORGANIZER.COMPONENTS || {};

/**
 * Keep each slider's displayed value (templates/components/slider.html) in step with
 * its input.
 * @param {I18nService} i18n
 */
window.PHOTO_ORGANIZER.COMPONENTS.initSliders = (i18n) => {
    document.querySelectorAll('.slider').forEach((slider) => {
        const input = /** @type {HTMLInputElement | null} */ (slider.querySelector('input[type="range"]'));
        const output = slider.querySelector('.slider-value');
        if (!input || !output) return;
        const update = () => { output.textContent = i18n.number(Number(input.value)); };
        input.addEventListener('input', update);
        // Browsers restore a changed input when the page is revisited.
        update();
    });
};
