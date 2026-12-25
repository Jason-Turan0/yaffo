/**
 * Labels walkthrough — docs/guide/organize-review/labels.md
 *
 * Saving and deleting are answered in the browser, so the docs library keeps its labels.
 * Searching, matching, filtering, and the photo's page are real, read-only requests.
 */
import type {Page} from "@playwright/test";
import {defineWalkthrough} from "../../_support";

const LABELED_IMAGE = "2017-09-12_162200_blowing-candles.png";
// The first search loads the model, slowly in an emulated container.
const MODEL_TIMEOUT = 120_000;

const waitForLine = async (page: Page): Promise<void> => {
    await page.locator("#label-save:enabled").waitFor({timeout: MODEL_TIMEOUT});
    await page.locator(".label-line").waitFor();
};

const answerWrites = async (page: Page, pattern: string): Promise<void> => {
    await page.route(pattern, async (route) => {
        if (route.request().method() === "POST") await route.fulfill({contentType: "text/html", body: "Saved"});
        else await route.fallback();
    });
};

export default defineWalkthrough({
    page: "organize-review/labels",

    shots: {
        "new-label.webp": {
            annotations: {
                "label-name": ".label-field:has(#label-name)",
                "looks-for": ".label-field:has(#label-phrase)",
                "slider": ".label-cutoff",
                "the-line": ".label-line",
            },
            viewport: {width: 1400, height: 900},
            goto: "/labels/new?phrase=beach",
            clip: "#label-page",
            rows: {grid: "#label-photos", item: ".label-photo", count: 3},
            setup: async (page) => {
                await waitForLine(page);
                await page.mouse.move(0, 0);
            },
        },
        "media-labels.webp": {
            viewport: {width: 1400, height: 1100},
            goto: ({mediaIdByFilename}) =>
                mediaIdByFilename(LABELED_IMAGE).then((id) => `/media/view/${id}`),
            clip: ".detail-section:has(.labels-chips)",
            setup: async (page) => {
                const section = page.locator(".detail-section:has(.labels-chips)");
                await section.locator(".label-chip").first().waitFor();
                await section.scrollIntoViewIfNeeded();
            },
        },
    },

    flows: async ({page, visit}) => {
        // "Create a Label": from a search that has no label yet.
        await visit("/?view=grid&density=comfortable&q=kids+building+a+sandcastle");
        await page.getByRole("link", {name: "Save as label"}).click();
        await waitForLine(page);
        await page.locator("#label-cut").press("ArrowLeft");
        await page.locator("#label-phrase").fill("playing volleyball");
        await page.locator("#label-phrase").press("Enter");
        await page.locator('[data-note="moved"]:visible').waitFor({timeout: MODEL_TIMEOUT});
        await answerWrites(page, "**/labels/new");
        const saved = page.waitForRequest((request) => request.method() === "POST");
        await page.locator("#label-save").click();
        await saved;

        // "Edit or Delete a Label", from the filter.
        await visit("/?view=grid");
        const labels = page.locator(".multi-select-wrapper").filter({has: page.locator("input[name=labels]")});
        await labels.locator(".multi-select-header").click();
        await labels.locator(".multi-select-option").filter({hasText: "beach"}).locator("input[name=labels]").check();
        await Promise.all([
            page.waitForURL((url) => url.searchParams.getAll("labels").length === 1, {waitUntil: "domcontentloaded"}),
            page.locator("#filter-form .filter-btn").click(),
        ]);
        await page.getByRole("link", {name: "Edit label"}).click();
        await waitForLine(page);

        // "Filter by Label": a label picked from the search box.
        await visit("/?view=grid&labels=");
        await page.locator("#photo-search input").pressSequentially("bea");
        await page.locator("#photo-search-suggestions [data-name=beach]").click();
        await page.waitForURL((url) => url.searchParams.getAll("labels").length === 1, {waitUntil: "domcontentloaded"});

        // "Labels on New Photos"
        await visit("/utilities/automations/prepare_search");
    },
});
