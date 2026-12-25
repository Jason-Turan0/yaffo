/**
 * Faces and people walkthrough — docs/guide/organize-review/faces-and-people.md
 *
 * The screenshots cover the two overview screens and the auto-assign settings. The flow safely opens the
 * creation, review/removal, help, and automation surfaces without changing the
 * shared documentation fixture.
 */
import {defineWalkthrough} from "../../_support";

const REVIEW_PERSON = "Maya Bennett";

export default defineWalkthrough({
    page: "organize-review/faces-and-people",

    shots: {
        "faces-review.webp": {
            annotations: {
                "unassigned-count": ".main-content[data-unassigned-count] .page-header",
                "assign-or-ignore": ".person-assign-select, #sidebar-assign-selected-btn, #sidebar-ignore-btn",
                "create-person": ".new-person-controls",
                "keyboard-shortcuts": ".keyboard-shortcuts-list:has(.shortcuts-heading)",
                "include-ignored-faces": ".filter-group:has(input[name=include_ignored])",
                "grouping": ".filter-group:has(#group-by-people), .filter-group:has(#threshold-range)",
                "cluster": "#clusters .suggestion-group:visible >> nth=0",
            },
            viewport: {width: 1400, height: 1600},
            // At 80% the fixture's first cluster is one person (Maya), not a family mix.
            goto: "/faces?group_by=similarity&threshold=80",
            clip: ".main-container-layout",
            setup: async (page) => {
                await page.locator(".suggestion-group:visible .face").first().waitFor();
            },
        },
        "people-list.webp": {
            annotations: {
                "add-person": ".main-content .js-add-person >> nth=0",
                "search-people": "#people-search",
                "person": ".people-card >> nth=0",
                "edit-or-delete": ".people-card-menu >> nth=0",
                "people-you-may-know": ".people-suggestions",
            },
            viewport: {width: 1400, height: 1100},
            goto: "/people",
            clip: ".main-content",
            setup: async (page) => {
                await page.locator("a.person-name").filter({hasText: REVIEW_PERSON}).waitFor();
                await page.locator(".people-suggestion img").first().waitFor();
            },
        },
        "auto-assign-settings.webp": {
            annotations: {
                "match-threshold": ".slider:has(#config-threshold)",
                "what-to-expect": ".config-preview",
                "several-matches": ".form-group:has(#config-assign_multiple_matches)",
                "ignore-strangers": ".form-group:has(#config-ignore_unknown)",
            },
            viewport: {width: 1400, height: 1000},
            goto: "/utilities/automations/auto_assign_faces",
            clip: "#automation-configure-panel",
            setup: async (page) => {
                await page.locator("#automation-configure-panel > summary").click();
                await page.locator(".config-preview").filter({hasText: "assigned automatically"}).waitFor();
                await page.mouse.move(0, 0);
            },
        },
    },

    flows: async ({page, visit}) => {
        // The help modal contains the page's grouping concepts and recommended
        // threshold workflow. Observe it and close it without changing state.
        await visit("/faces?group_by=similarity&threshold=50");
        await page.keyboard.press("?");
        await page.locator("#keyboardHelpModal.active").waitFor();
        await page.locator("#keyboardHelpModal [name=cancel]").last().click();

        // The alternate grouping mode and inline create-person controls are part
        // of the same review surface.
        await visit("/faces?group_by=people&threshold=50");
        await page.locator("#create-person-name").waitFor();

        // Ignored faces can be folded back into the review pile; reading the
        // page with the filter on changes nothing.
        await visit("/faces?group_by=similarity&threshold=50&include_ignored=1");
        await page.locator("input[name=include_ignored]:checked").waitFor();

        // Open the full person form, then cancel so the fixture stays pristine.
        await visit("/people");
        await page.locator(".js-add-person").first().click();
        await page.locator("#addModal.active").waitFor();
        await page.locator("#addModal [name=cancel]").last().click();

        // Check a suggested group and leave a face out, then close without naming it.
        await page.locator(".js-check-faces:visible").first().click();
        const faces = page.locator("#suggestionModal.active .suggestion-face");
        await faces.first().waitFor();
        await faces.first().locator(".suggestion-face-toggle").click();
        await page.locator("#suggestionModal .suggestion-face:not(.selected)").waitFor();
        await page.locator("#suggestionModal [name=cancel]").click();

        // Person IDs are reseed-dependent. Follow the stable fixture name to the
        // review page, exercise the removal confirmation, and cancel it.
        const personHref = await page.locator("a.person-name")
            .filter({hasText: REVIEW_PERSON})
            .getAttribute("href");
        if (!personHref) {
            throw new Error(`Seeded person ${REVIEW_PERSON} is missing from People`);
        }
        await visit(personHref);
        await page.locator(".face-card").first().click();
        await page.locator("#remove-selected-faces").click();
        await page.locator("#global-confirm-dialog.active").waitFor();
        await page.locator("#confirm-dialog-cancel").click();

        // The background behavior is configurable on its built-in automation.
        await visit("/utilities/automations/auto_assign_faces");
    },
});
