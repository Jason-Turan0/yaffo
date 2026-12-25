import {defineWalkthrough} from "../../_support";

export default defineWalkthrough({
    page: "reference-maintenance/settings",

    shots: {
        "settings-overview.webp": {
            annotations: {
                "media-directories-section": ".settings-section:has(> h2:text-is(\"Media Directories\"))",
                "thumbnail-directory-section": ".settings-section:has(> h2:text-is(\"Thumbnail Directory\"))",
                "language-section": ".settings-section:has(> h2:text-is(\"Language\"))",
                "units-section": ".settings-section:has(> h2:text-is(\"Units\"))",
                "ai-generation-section": "#llm-section",
                "assistant-section": "#assistant-section",
            },
            viewport: {width: 1400, height: 2200},
            goto: "/settings",
            clip: ".main-content",
            // These values legitimately vary by host or by build: macOS canonicalizes
            // /tmp to /private/tmp, the thumbnail count and size reflect whatever
            // thumbnails the test library happened to generate, and the build version
            // and timestamp describe the build being run (a source build says
            // "development build" instead of a timestamp). Keep them visible in the
            // guide while excluding them from pixel comparison.
            ignoreRegions: [
                ".media-dir-path",
                "#current-thumbnail-dir",
                "#thumbnail-count",
                "#thumbnail-size",
                ".system-path-item:has(> label:text-is(\"Build Version:\")) > code",
                ".system-path-item:has(> label:text-is(\"Build Timestamp:\")) > code",
            ],
            setup: async (page) => {
                // Wait for thumbnail stats stream to settle so count and size are rendered
                await page.waitForFunction(() => {
                    const el = document.getElementById("thumbnail-size");
                    return el && el.textContent !== "Counting…";
                });
            },
        },
    },

    flows: async ({visit}) => {
        await visit("/settings");
    },
});
