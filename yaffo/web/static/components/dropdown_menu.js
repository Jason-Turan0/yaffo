// @ts-check

/**
 * Closes `<details class="dropdown-menu">` menus as menus are expected to: on a click
 * elsewhere, on Escape (returning focus to the button), or when another one opens.
 * The browser opens them, so they work before any script has run.
 */
window.PHOTO_ORGANIZER = window.PHOTO_ORGANIZER || {};
window.PHOTO_ORGANIZER.COMPONENTS = window.PHOTO_ORGANIZER.COMPONENTS || {};

/** @param {Element | null} [except] */
const closeDropdownMenus = (except) => {
    document.querySelectorAll('.dropdown-menu[open]').forEach((menu) => {
        if (menu !== except) menu.removeAttribute('open');
    });
};

const initDropdownMenus = () => {
    document.addEventListener('click', (event) => {
        closeDropdownMenus(event.target instanceof Element ? event.target.closest('.dropdown-menu') : null);
    });
    document.addEventListener('keydown', (event) => {
        if (event.key !== 'Escape') return;
        const summary = document.activeElement?.closest('.dropdown-menu[open]')?.querySelector('summary');
        closeDropdownMenus();
        summary?.focus();
    });
};

window.PHOTO_ORGANIZER.COMPONENTS.initDropdownMenus = initDropdownMenus;
window.PHOTO_ORGANIZER.COMPONENTS.closeDropdownMenus = closeDropdownMenus;
