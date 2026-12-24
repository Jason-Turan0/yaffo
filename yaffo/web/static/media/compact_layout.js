// @ts-check

/**
 * The Compact library layout: rows of whole photos that fill the width, each row one
 * height. CSS alone gets close (index.css), but leaves the odd row of one giant photo;
 * this picks the row breaks that keep every row nearest the wanted height.
 *
 * In the timeline, days with only a few photos are sized to their photos, so several
 * share a line.
 */

window.PHOTO_ORGANIZER = window.PHOTO_ORGANIZER || {};
window.PHOTO_ORGANIZER.media = window.PHOTO_ORGANIZER.media || {};
const compactLayoutApi = window.PHOTO_ORGANIZER.media.compactLayout =
    /** @type {CompactLayoutNamespace} */ (window.PHOTO_ORGANIZER.media.compactLayout || {});

// A day with at most this many photos shares its line with its neighbours.
const SHORT_DAY_PHOTOS = 3;
// Room for the day's date above a single narrow photo.
const SHORT_DAY_MIN_WIDTH = 220;
// Rows further than this from the wanted height are never considered.
const MIN_ROW_SCALE = 0.4;

/** @param {number[]} ratios */
const sum = (ratios) => ratios.reduce((total, ratio) => total + ratio, 0);

/**
 * Split photos, in order, into rows and give each row its height.
 * @param {number[]} ratios - width / height of each photo
 * @param {number} width
 * @param {number} gap
 * @param {number} target - the wanted row height
 * @returns {{ start: number, end: number, height: number }[]} `end` is exclusive
 */
compactLayoutApi.rows = (ratios, width, gap, target) => {
    const count = ratios.length;
    // best[i]: the least total unevenness of rows covering the first i photos.
    const best = [0, ...new Array(count).fill(Infinity)];
    const startOf = new Array(count + 1).fill(0);
    const heights = new Array(count + 1).fill(target);
    for (let end = 1; end <= count; end++) {
        let ratioSum = 0;
        for (let start = end - 1; start >= 0; start--) {
            ratioSum += ratios[start];
            const filled = (width - gap * (end - start - 1)) / ratioSum;
            if (filled < target * MIN_ROW_SCALE && start < end - 1) break;
            // The last row isn't stretched: it ends early at the wanted height.
            const height = end === count ? Math.min(filled, target) : filled;
            const cost = best[start] + ((height - target) / target) ** 2;
            if (cost < best[end]) {
                best[end] = cost;
                startOf[end] = start;
                heights[end] = height;
            }
        }
    }
    const rows = [];
    for (let end = count; end > 0; end = startOf[end]) {
        rows.unshift({ start: startOf[end], end, height: heights[end] });
    }
    return rows;
};

/**
 * @param {Element} grid
 * @param {number} width
 * @param {number} gap
 * @param {number} target
 */
const layoutGrid = (grid, width, gap, target) => {
    const cards = /** @type {HTMLElement[]} */ (Array.from(grid.querySelectorAll('.photo-card')));
    const ratios = cards.map(ratioOf);
    for (const row of compactLayoutApi.rows(ratios, width, gap, target)) {
        for (let index = row.start; index < row.end; index++) {
            // Rounded down, so a row never wraps over a fraction of a pixel.
            const cardWidth = Math.floor(ratios[index] * row.height * 100) / 100;
            cards[index].style.setProperty('--card-width', `${cardWidth}px`);
            cards[index].style.setProperty('--card-height', `${row.height.toFixed(2)}px`);
        }
    }
    grid.classList.add('is-laid-out');
};

/** @param {HTMLElement} card */
const ratioOf = (card) => parseFloat(card.style.getPropertyValue('--ratio')) || 1;

/** @returns {void} */
compactLayoutApi.layout = () => {
    const gallery = document.querySelector('.photo-gallery.is-compact');
    const container = gallery?.querySelector('.timeline') || gallery?.querySelector('.photo-grid');
    if (!gallery || !container) return;
    const width = container.clientWidth;
    if (!width) return;
    const style = getComputedStyle(gallery);
    const target = parseFloat(style.getPropertyValue('--compact-row-height')) || 180;
    const gap = parseFloat(style.getPropertyValue('--compact-gap')) || 0;

    if (!container.classList.contains('timeline')) {
        layoutGrid(container, width, gap, target);
        return;
    }
    container.querySelectorAll('.timeline-section').forEach((section) => {
        const grid = section.querySelector('.photo-grid');
        if (!(section instanceof HTMLElement) || !grid) return;
        const cards = /** @type {HTMLElement[]} */ (Array.from(grid.querySelectorAll('.photo-card')));
        const isShort = SHORT_DAY_PHOTOS >= cards.length;
        section.classList.toggle('is-short', isShort);
        if (!isShort) {
            layoutGrid(grid, width, gap, target);
            return;
        }
        const natural = sum(cards.map(ratioOf)) * target + gap * (cards.length - 1);
        const sectionWidth = Math.min(width, Math.max(SHORT_DAY_MIN_WIDTH, Math.ceil(natural)));
        section.style.setProperty('--section-width', `${sectionWidth}px`);
        layoutGrid(grid, sectionWidth, gap, target);
    });
};

/** @returns {void} */
compactLayoutApi.init = () => {
    const gallery = document.querySelector('.photo-gallery.is-compact');
    if (!gallery) return;
    compactLayoutApi.layout?.();
    let width = gallery.clientWidth;
    let frame = 0;
    new ResizeObserver(() => {
        if (gallery.clientWidth === width) return;
        width = gallery.clientWidth;
        cancelAnimationFrame(frame);
        frame = requestAnimationFrame(() => compactLayoutApi.layout?.());
    }).observe(gallery);
};
