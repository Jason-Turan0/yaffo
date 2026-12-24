import {afterAll, afterEach, beforeEach, describe, expect, it, jest} from "@jest/globals";
import {createHash} from "crypto";
import {mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync} from "fs";
import {tmpdir} from "os";
import {dirname, join} from "path";

const root = mkdtempSync(join(tmpdir(), "yaffo-heal-"));
const CONTENT_DIR = join(root, "content");
const GUIDE_DIR = join(root, "guide");
const STAGING_DIR = join(root, "staging");
const CAPTURE_DIR = join(STAGING_DIR, "captures");
const RUN_LOG_DIR = join(STAGING_DIR, "heal-logs", "run");
const BASE_URL = "http://app.test:5002";
const APP_ROOT = join(root, "app");

const applyFix = jest.fn<(...args: unknown[]) => Promise<unknown>>();
const buildEvidence = jest.fn<(...args: unknown[]) => unknown>();
const openSession = jest.fn<(...args: unknown[]) => unknown>();
const triageShot = jest.fn<(...args: unknown[]) => Promise<unknown>>();
const changedStrings = jest.fn<(base: string) => Array<Record<string, unknown>>>();
const changesQuotedBy = jest.fn<(
    markdown: string, changes: Array<Record<string, unknown>>
) => Array<Record<string, unknown>>>();
const changedDependencies = jest.fn<(
    lock: Record<string, unknown>, alsoDependsOn?: string[]
) => Array<Record<string, unknown>>>();
const createFilesystemClient = jest.fn<(...args: unknown[]) => Promise<unknown>>();
const createPlaywrightClient = jest.fn<(...args: unknown[]) => Promise<unknown>>();
const localFilesystemMemoryToolFactory = jest.fn<(pageDir: string) => unknown>();
const newRunLogDir = jest.fn(() => RUN_LOG_DIR);

await jest.unstable_mockModule("../index", () => ({
    applyFix, buildEvidence, openSession, triageShot,
}));
await jest.unstable_mockModule("../strings", () => ({changedStrings, changesQuotedBy}));
const captureInputHashes = jest.fn(() => ({walkthrough: "fresh"}));
await jest.unstable_mockModule("../dependency_changes", () => ({
    changedDependencies, captureInputHashes,
    currentHead: () => "head-sha",
    dependencyHashes: () => ({"yaffo/web/templates/base.html": "new"}),
}));
await jest.unstable_mockModule("@lib/tool_providers/mcp_filesystem_client", () => ({
    createFilesystemClient,
}));
await jest.unstable_mockModule("@lib/tool_providers/mcp_playwright_client", () => ({
    createPlaywrightClient,
}));
await jest.unstable_mockModule("@lib/tool_providers/local_filesystem_memory_tool", () => ({
    localFilesystemMemoryToolFactory,
}));
await jest.unstable_mockModule("@lib/types", () => ({YAFFO_APP_ROOT: APP_ROOT}));
await jest.unstable_mockModule("../paths", () => ({
    BASE_URL, CAPTURE_DIR, CONTENT_DIR, GUIDE_DIR, newRunLogDir, STAGING_DIR,
}));

const {
    acceptMinorEnvironmentVariation,
    layoutOnlyVerdict,
    layoutVerifiedVerdict,
    main,
    MINOR_VARIATION_MAX_RATIO,
    runCli,
} = await import("../heal");

let filesystem: {disconnect: jest.Mock<() => Promise<void>>};
let browser: {disconnect: jest.Mock<() => Promise<void>>};
let memory: {disconnect: jest.Mock<() => Promise<void>>};
let log: jest.SpiedFunction<typeof console.log>;
let error: jest.SpiedFunction<typeof console.error>;
const savedExitCode = process.exitCode;

const write = (path: string, contents: string): void => {
    mkdirSync(dirname(path), {recursive: true});
    writeFileSync(path, contents, "utf8");
};

const writeSpec = (pages = "  area/page: {covers: Page charter}\n"): void => {
    write(join(CONTENT_DIR, "spec.yaml"), `version: 1\npages:\n${pages}`);
};

const observation = {routes: [], templates: [], static: []};
const shot = (over: Record<string, unknown> = {}) => ({
    target: "area/assets/page/gallery.webp",
    staged: join(CAPTURE_DIR, "area", "assets", "page", "gallery.webp"),
    status: "changed",
    width: 100,
    height: 80,
    ignore: [],
    ...over,
});
const result = (over: Record<string, unknown> = {}) => ({
    page: "area/page",
    shots: [shot()],
    observation,
    ...over,
});
const writeReport = (results: unknown[]): void => {
    write(join(CAPTURE_DIR, "report.json"), JSON.stringify({results}));
};

const intended = {
    classification: "intended_change",
    confidence: "high" as const,
    summary: "The app changed intentionally.",
    reasoning: "The new control matches the implementation.",
    proseImpact: [{quote: "Old label", issue: "It is now New label"}],
    recommendedAction: "promote",
};
const environmentInstability = {
    ...intended,
    classification: "environment_instability" as const,
    summary: "Minor renderer variation.",
    reasoning: "Only anti-aliased text edges changed.",
    proseImpact: [],
    recommendedAction: "quarantine" as const,
};
const outcome = {
    fix: {files: [], explanation: "Updated the prose."},
    written: ["docs/guide/area/page.md"],
    attempts: 2,
    failures: [],
    reverted: false,
};

beforeEach(() => {
    rmSync(CONTENT_DIR, {recursive: true, force: true});
    rmSync(GUIDE_DIR, {recursive: true, force: true});
    rmSync(STAGING_DIR, {recursive: true, force: true});
    mkdirSync(CONTENT_DIR, {recursive: true});
    mkdirSync(GUIDE_DIR, {recursive: true});
    mkdirSync(CAPTURE_DIR, {recursive: true});
    writeSpec();
    write(join(GUIDE_DIR, "area", "page.md"), "Click **Old label**.\n");
    write(join(CONTENT_DIR, "area", "page", "page.ts"), "export default {};\n");

    filesystem = {disconnect: jest.fn(async () => undefined)};
    browser = {disconnect: jest.fn(async () => undefined)};
    memory = {disconnect: jest.fn(async () => undefined)};
    for (const mock of [
        applyFix, buildEvidence, openSession, triageShot, changedStrings, changesQuotedBy,
        changedDependencies, createFilesystemClient, createPlaywrightClient,
        localFilesystemMemoryToolFactory,
        newRunLogDir,
    ]) mock.mockReset();
    buildEvidence.mockImplementation((rawResult, rawShot, options) => ({
        page: (rawResult as {page: string}).page,
        target: (rawShot as {target: string}).target,
        ...(options as object),
    }));
    triageShot.mockResolvedValue({triage: intended, client: {}, model: "vision-model"});
    applyFix.mockResolvedValue(outcome);
    openSession.mockReturnValue({client: {}, model: "vision-model"});
    changedStrings.mockReturnValue([]);
    changesQuotedBy.mockReturnValue([]);
    changedDependencies.mockReturnValue([]);
    createFilesystemClient.mockResolvedValue(filesystem);
    createPlaywrightClient.mockResolvedValue(browser);
    localFilesystemMemoryToolFactory.mockReturnValue(memory);
    newRunLogDir.mockReturnValue(RUN_LOG_DIR);
    log = jest.spyOn(console, "log").mockImplementation(() => undefined);
    error = jest.spyOn(console, "error").mockImplementation(() => undefined);
});

afterEach(() => {
    process.exitCode = savedExitCode;
    log.mockRestore();
    error.mockRestore();
});

afterAll(() => {
    rmSync(root, {recursive: true, force: true});
});

describe("minor environment variation policy", () => {
    const diff = (over: Record<string, unknown> = {}) => shot({
        diff: {
            status: "changed",
            diffPixels: 80,
            ratio: MINOR_VARIATION_MAX_RATIO,
            box: {x: 10, y: 10, width: 20, height: 8},
            ...over,
        },
    });

    it("promotes a semantic-free variation at the pixel limit", () => {
        const accepted = acceptMinorEnvironmentVariation(
            environmentInstability, diff() as never);

        expect(accepted.recommendedAction).toBe("promote");
        expect(accepted.classification).toBe("environment_instability");
        expect(accepted.reasoning).toContain("within the 0.1% limit");
    });

    it("keeps material, reframed, and prose-affecting variations quarantined", () => {
        expect(acceptMinorEnvironmentVariation(
            environmentInstability,
            diff({ratio: MINOR_VARIATION_MAX_RATIO + 0.000001}) as never
        ).recommendedAction).toBe("quarantine");
        expect(acceptMinorEnvironmentVariation(
            environmentInstability,
            diff({reason: "size"}) as never
        ).recommendedAction).toBe("quarantine");
        expect(acceptMinorEnvironmentVariation(
            {...environmentInstability, proseImpact: [{quote: "Old", issue: "Changed"}]},
            diff() as never
        ).recommendedAction).toBe("quarantine");
        expect(acceptMinorEnvironmentVariation(
            {...environmentInstability, recommendedAction: "report_regression"},
            diff() as never
        ).recommendedAction).toBe("report_regression");
    });
});

const layoutOnly = (over: Record<string, unknown> = {}) => shot({
    diff: {
        status: "changed",
        change: "layout-only",
        diffPixels: 65664,
        residualPixels: 0,
        reason: "size",
        baselineSize: [912, 1846],
        candidateSize: [912, 1918],
        hunks: [
            {op: "equal", baseline: [0, 1445], candidate: [0, 1445], offset: 0},
            {op: "insert", baseline: [1445, 1445], candidate: [1445, 1517], added: "blank"},
            {op: "equal", baseline: [1445, 1846], candidate: [1517, 1918], offset: 72},
        ],
    },
    stability: {status: "reproduced", diff: {status: "unchanged", diffPixels: 0}},
    ...over,
});

describe("layout-only gate", () => {
    it("promotes a reproduced layout-only shot with no prose impact", () => {
        expect(layoutOnlyVerdict(layoutOnly() as never)).toMatchObject({
            classification: "intended_change",
            confidence: "high",
            recommendedAction: "promote",
            proseImpact: [],
            summary: "Same content, re-laid out: 72 blank row(s) added at y=1445.",
        });
    });

    it("leaves a layout-only shot that has not reproduced to triage", () => {
        expect(layoutOnlyVerdict(layoutOnly({stability: undefined}) as never)).toBeNull();
    });

    it("summarizes bands found along columns, and moves once", () => {
        const candidate = layoutOnly() as unknown as {diff: Record<string, unknown>};
        const verdict = layoutOnlyVerdict({...candidate, diff: {
            ...candidate.diff,
            hunks: [{op: "equal", baseline: [0, 470], candidate: [0, 470], offset: 0}],
            blocks: [
                {axis: "columns", op: "insert", baseline: [363, 363], candidate: [363, 403], added: "blank"},
                {axis: "columns", op: "delete", baseline: [999, 1089], candidate: [999, 999], removed: "blank"},
                {axis: "rows", op: "delete", baseline: [10, 24], candidate: [10, 10], removed: "moved", moved: true},
                {axis: "rows", op: "insert", baseline: [40, 40], candidate: [40, 54], added: "moved", moved: true},
            ],
        }} as never);
        expect(verdict?.summary).toBe("Same content, re-laid out: 40 blank column(s) added at x=363; " +
            "90 blank column(s) removed at x=999; content moved to y=40 (14 rows).");
        expect(verdict?.reasoning).toContain("and the columns of strips that still differed");
    });

    it("leaves revealed or hidden content to triage", () => {
        for (const change of ["content-added", "content-removed", "changed"]) {
            const candidate = layoutOnly() as unknown as {diff: Record<string, unknown>};
            expect(layoutOnlyVerdict(
                {...candidate, diff: {...candidate.diff, change}} as never
            )).toBeNull();
        }
    });
});

const ELEMENTS = ['heading "People" 92×31', 'button "Add Person" 150×44', 'cell "Female" 53×18'];

// A shot the pixel test calls changed (columns moved by a fraction of a pixel, so the
// glyphs repaint) while its text and controls are exactly what is committed.
const rerendered = (over: Record<string, unknown> = {}) => shot({
    diff: {status: "changed", change: "changed", diffPixels: 13352, residualPixels: 13352, hunks: []},
    stability: {status: "reproduced", diff: {status: "unchanged", diffPixels: 0}},
    layout: ELEMENTS,
    ...over,
});

describe("element-verified gate", () => {
    const committed = {width: 100, height: 80, sha256: "x", layout: ELEMENTS};

    it("promotes a reproduced change whose elements are all unchanged", () => {
        expect(layoutVerifiedVerdict(rerendered() as never, committed)).toMatchObject({
            classification: "intended_change",
            confidence: "high",
            recommendedAction: "promote",
            proseImpact: [],
            summary: "Same text and controls, re-rendered: all 3 elements present with the same roles, text, and sizes.",
        });
    });

    it("leaves a renamed, added, or resized element to triage", () => {
        for (const layout of [
            ['heading "People" 92×31', 'button "Add someone" 150×44', 'cell "Female" 53×18'],
            [...ELEMENTS, 'button "Import" 90×44'],
            ['heading "People" 92×31', 'button "Add Person" 180×44', 'cell "Female" 53×18'],
        ]) {
            expect(layoutVerifiedVerdict(rerendered({layout}) as never, committed)).toBeNull();
        }
    });

    it("needs a reproduced change and both layouts", () => {
        expect(layoutVerifiedVerdict(rerendered({stability: undefined}) as never, committed)).toBeNull();
        expect(layoutVerifiedVerdict(rerendered({layout: undefined}) as never, committed)).toBeNull();
        expect(layoutVerifiedVerdict(rerendered() as never, null)).toBeNull();
        expect(layoutVerifiedVerdict(rerendered() as never, {...committed, layout: undefined})).toBeNull();
    });
});

describe("heal CLI", () => {
    it("reports a missing capture without terminating the test process", async () => {
        await expect(main([])).resolves.toBe(1);
        expect(error).toHaveBeenCalledWith(expect.stringContaining("Run: npm run docs:capture"));
        expect(triageShot).not.toHaveBeenCalled();
    });

    it("requires a value after --page", async () => {
        await expect(main(["--page"])).resolves.toBe(1);
        expect(error).toHaveBeenCalledWith("--page requires a page id");
    });

    it("returns cleanly when every capture is unchanged", async () => {
        writeReport([result({shots: [shot({status: "unchanged"})]})]);

        await expect(main([])).resolves.toBe(0);

        expect(log).toHaveBeenCalledWith("Nothing to triage — every shot matched what is committed.");
        expect(newRunLogDir).not.toHaveBeenCalled();
    });

    it("quarantines a non-reproducing shot without a model call", async () => {
        writeReport([result({shots: [shot({
            status: "unstable",
            stability: {
                status: "unstable",
                diff: {status: "changed", diffPixels: 37},
                repeated: join(CAPTURE_DIR, "area", "assets", "page", "gallery.repeat.webp"),
            },
        })]})]);

        await expect(main(["--apply", "--model", "vision-model"])).resolves.toBe(2);

        expect(triageShot).not.toHaveBeenCalled();
        expect(openSession).not.toHaveBeenCalled();
        expect(applyFix).not.toHaveBeenCalled();
        const saved = JSON.parse(readFileSync(join(STAGING_DIR, "triage.json"), "utf8"));
        expect(saved.verdicts[0]).toMatchObject({
            target: shot().target,
            triage: {
                classification: "environment_instability",
                confidence: "high",
                recommendedAction: "quarantine",
                reasoning: expect.stringContaining("37 pixel(s) differed"),
            },
        });
    });

    it("reports a failed walkthrough as unresolved in dry-run mode", async () => {
        writeReport([result({shots: [], error: "locator.waitFor timed out"})]);

        await expect(main([])).resolves.toBe(2);

        expect(openSession).not.toHaveBeenCalled();
        expect(log).toHaveBeenCalledWith(
            "   → would send the failure to the repair agent (re-run with --apply)\n");
        const saved = JSON.parse(readFileSync(join(STAGING_DIR, "triage.json"), "utf8"));
        expect(saved.verdicts[0]).toMatchObject({
            triage: {
                classification: "walkthrough_defect",
                recommendedAction: "fix_walkthrough",
            },
        });
        expect(saved.verdicts[0]).not.toHaveProperty("resolved");
    });

    it("sends a failed walkthrough to the agent and accepts a gated repair", async () => {
        writeReport([result({shots: [], error: "locator.waitFor timed out"})]);

        await expect(main(["--apply", "--docker", "--model", "vision-model"]))
            .resolves.toBe(0);

        expect(openSession).toHaveBeenCalledWith(expect.objectContaining({
            page: "area/page",
            target: "",
            walkthroughError: "locator.waitFor timed out",
            diffSummary: expect.stringContaining("Walkthrough failed before capture completed"),
        }), expect.objectContaining({
            model: "vision-model",
            toolProviders: [filesystem, browser, memory],
        }));
        expect(applyFix).toHaveBeenCalledWith(expect.anything(), expect.objectContaining({
            walkthroughError: "locator.waitFor timed out",
        }), expect.objectContaining({useDocker: true}));
        expect(triageShot).not.toHaveBeenCalled();
        expect(log).toHaveBeenCalledWith("   → repaired and verified");
        const saved = JSON.parse(readFileSync(join(STAGING_DIR, "triage.json"), "utf8"));
        expect(saved.verdicts[0]).toMatchObject({
            resolved: true,
            triage: {
                classification: "walkthrough_defect",
                reasoning: expect.stringContaining("Repair agent: Updated the prose."),
            },
        });
    });

    it("never sends an unreachable app to the repair agent and fails the run", async () => {
        writeReport([result({shots: [], error: "page.goto: net::ERR_CONNECTION_REFUSED at http://yaffo-docs-app:5002/settings"})]);

        await expect(main(["--apply", "--docker"])).resolves.toBe(2);

        expect(openSession).not.toHaveBeenCalled();
        expect(applyFix).not.toHaveBeenCalled();
        const saved = JSON.parse(readFileSync(join(STAGING_DIR, "triage.json"), "utf8"));
        expect(saved.verdicts[0]).toMatchObject({
            triage: {classification: "environment_instability", recommendedAction: "quarantine"},
        });
        expect(saved.verdicts[0]).not.toHaveProperty("resolved");
    });

    it("reports a walkthrough that passes again unchanged as environment, not a repair", async () => {
        writeReport([result({shots: [], error: "locator.waitFor timed out"})]);
        applyFix.mockResolvedValue({...outcome, written: []});

        await expect(main(["--apply", "--docker"])).resolves.toBe(0);

        expect(log).not.toHaveBeenCalledWith("   → repaired and verified");
        expect(log).toHaveBeenCalledWith("   → passed on re-run with no changes; not a walkthrough defect");
        const saved = JSON.parse(readFileSync(join(STAGING_DIR, "triage.json"), "utf8"));
        expect(saved.verdicts[0]).toMatchObject({
            resolved: true,
            triage: {classification: "environment_instability", recommendedAction: "quarantine"},
        });
    });

    it("keeps a failed walkthrough unresolved when the repair gates fail", async () => {
        writeReport([result({shots: [], error: "locator.waitFor timed out"})]);
        applyFix.mockResolvedValue({...outcome, failures: ["capture failed"], reverted: true});

        await expect(main(["--apply", "--docker"])).resolves.toBe(2);

        expect(error).toHaveBeenCalledWith("   → walkthrough remains unresolved");
        const saved = JSON.parse(readFileSync(join(STAGING_DIR, "triage.json"), "utf8"));
        expect(saved.verdicts[0].resolved).toBe(false);
    });

    it("triages a changed shot in dry-run mode and records its verdict", async () => {
        writeReport([result()]);

        await expect(main(["--model", "vision-model"])).resolves.toBe(0);

        expect(buildEvidence).toHaveBeenCalledWith(expect.objectContaining({page: "area/page"}),
            expect.objectContaining({status: "changed"}), expect.objectContaining({
                guideDir: GUIDE_DIR,
                stagingDir: CAPTURE_DIR,
                covers: "Page charter",
                stringChanges: [],
            }));
        expect(triageShot).toHaveBeenCalledWith(expect.anything(), {
            model: "vision-model", runLogDir: RUN_LOG_DIR, toolProviders: [],
        });
        expect(createFilesystemClient).not.toHaveBeenCalled();
        expect(log).toHaveBeenCalledWith(
            "   → would promote and update the page (re-run with --apply)");
        const saved = JSON.parse(readFileSync(join(STAGING_DIR, "triage.json"), "utf8"));
        expect(saved.verdicts).toEqual([{page: "area/page", target: shot().target, triage: intended}]);
    });

    it("returns 2 when a verdict requires human attention", async () => {
        writeReport([result()]);
        triageShot.mockResolvedValue({
            triage: {
                ...intended,
                classification: "application_regression",
                recommendedAction: "report_regression",
            },
        });

        await expect(main([])).resolves.toBe(2);

        expect(log).toHaveBeenCalledWith(
            "   → report_regression: left for a human, nothing written");
    });

    it("accepts a minor environment variation without requiring a human", async () => {
        writeReport([result({shots: [shot({
            diff: {
                status: "changed",
                diffPixels: 40,
                ratio: 0.0005,
                box: {x: 1, y: 2, width: 3, height: 4},
            },
        })]})]);
        triageShot.mockResolvedValue({triage: environmentInstability});

        await expect(main([])).resolves.toBe(0);

        expect(log).toHaveBeenCalledWith(
            "   → would promote and update the page (re-run with --apply)");
        const saved = JSON.parse(readFileSync(join(STAGING_DIR, "triage.json"), "utf8"));
        expect(saved.verdicts[0].triage).toMatchObject({
            classification: "environment_instability",
            recommendedAction: "promote",
        });
    });

    it("promotes a layout-only shot under --apply without a model call", async () => {
        const changed = layoutOnly();
        write(changed.staged as string, "new image");
        writeReport([result({shots: [changed]})]);

        await expect(main(["--apply", "--model", "vision-model"])).resolves.toBe(0);

        expect(triageShot).not.toHaveBeenCalled();
        expect(buildEvidence).not.toHaveBeenCalled();
        expect(applyFix).not.toHaveBeenCalled();
        expect(readFileSync(join(GUIDE_DIR, changed.target as string), "utf8")).toBe("new image");
        const saved = JSON.parse(readFileSync(join(STAGING_DIR, "triage.json"), "utf8"));
        expect(saved.verdicts[0]).toMatchObject({
            target: changed.target,
            triage: {classification: "intended_change", recommendedAction: "promote"},
        });
    });

    const writeLock = (layout: string[]): string => {
        const target = shot().target as string;
        write(join(GUIDE_DIR, target), "committed image");
        const lock = join(CONTENT_DIR, "area", "page", "page.lock.json");
        write(lock, JSON.stringify({page: "area/page", lastVerifiedSha: "abc", shots: {
            [target]: {width: 100, height: 80, layout,
                       sha256: createHash("sha256").update("committed image").digest("hex")},
        }}));
        return lock;
    };

    it("promotes an element-verified shot under --apply and records it in the lock", async () => {
        const lock = writeLock(ELEMENTS);
        const changed = rerendered();
        write(changed.staged as string, "new image");
        writeReport([result({shots: [changed]})]);

        await expect(main(["--apply", "--model", "vision-model"])).resolves.toBe(0);

        expect(triageShot).not.toHaveBeenCalled();
        expect(readFileSync(join(GUIDE_DIR, changed.target as string), "utf8")).toBe("new image");
        const saved = JSON.parse(readFileSync(lock, "utf8"));
        // Every shot now matches the guide, so the whole page is verified.
        expect(saved.lastVerifiedSha).toBe("head-sha");
        expect(saved.shots[changed.target as string]).toMatchObject({
            layout: ELEMENTS,
            sha256: createHash("sha256").update("new image").digest("hex"),
        });
    });

    it("sends a renamed control to triage with the committed elements as evidence", async () => {
        writeLock(ELEMENTS);
        const renamed = ['heading "People" 92×31', 'button "Add someone" 150×44', 'cell "Female" 53×18'];
        writeReport([result({shots: [rerendered({layout: renamed})]})]);

        await expect(main([])).resolves.toBe(0);

        expect(triageShot).toHaveBeenCalledTimes(1);
        expect(buildEvidence).toHaveBeenCalledWith(expect.anything(), expect.anything(),
            expect.objectContaining({committedLayout: ELEMENTS}));
    });

    it("still triages a content-added shot", async () => {
        const candidate = layoutOnly() as unknown as {diff: Record<string, unknown>};
        writeReport([result({shots: [{...candidate, diff: {...candidate.diff, change: "content-added"}}]})]);

        await expect(main([])).resolves.toBe(0);

        expect(triageShot).toHaveBeenCalledTimes(1);
    });

    it("records an inconclusive verdict when a changed shot cannot be triaged", async () => {
        writeReport([result()]);
        triageShot.mockRejectedValue(new Error("model unavailable"));

        // 2, not 1: the shot changed and still needs a human, so it blocks like any
        // other unresolved verdict rather than being written off as a run error.
        await expect(main([])).resolves.toBe(2);

        expect(error).toHaveBeenCalledWith(expect.stringContaining("model unavailable"));
        const saved = JSON.parse(readFileSync(join(STAGING_DIR, "triage.json"), "utf8"));
        // Silence here is what made a failed triage indistinguishable, in the PR body,
        // from a shot nobody ever looked at.
        expect(saved.verdicts).toHaveLength(1);
        expect(saved.verdicts[0].triage).toMatchObject({
            classification: "inconclusive",
            confidence: "low",
            recommendedAction: "quarantine",
        });
        expect(saved.verdicts[0].triage.reasoning).toContain("model unavailable");
    });

    it("promotes and fixes intended changes under --apply, then disconnects providers", async () => {
        const changed = shot();
        write(changed.staged as string, "new image");
        writeReport([result({shots: [changed]})]);

        await expect(main(["--apply", "--docker", "--model", "vision-model"])).resolves.toBe(0);

        expect(createFilesystemClient).toHaveBeenCalledWith(
            [APP_ROOT, GUIDE_DIR, CONTENT_DIR], {readonly: false});
        expect(createPlaywrightClient).toHaveBeenCalledWith(expect.objectContaining({
            baseUrl: BASE_URL,
            artifacts: expect.objectContaining({outputDir: RUN_LOG_DIR}),
        }));
        expect(localFilesystemMemoryToolFactory).toHaveBeenCalledWith(
            join(CONTENT_DIR, "area", "page"));
        expect(applyFix).toHaveBeenCalledWith(expect.objectContaining({triage: intended}),
            expect.anything(), expect.objectContaining({baseUrl: BASE_URL, useDocker: true}));
        expect(readFileSync(join(GUIDE_DIR, changed.target as string), "utf8")).toBe("new image");
        expect(filesystem.disconnect).toHaveBeenCalledTimes(1);
        expect(browser.disconnect).toHaveBeenCalledTimes(1);
    });

    it("limits capture results and dependency checks to --page", async () => {
        writeSpec([
            "  area/page: {covers: First}",
            "  area/other: {covers: Second}",
            "",
        ].join("\n"));
        for (const page of ["page", "other"]) {
            write(join(CONTENT_DIR, "area", page, `${page}.lock.json`), "{}");
        }
        writeReport([result(), result({page: "area/other"})]);

        await expect(main(["--page", "area/page"])).resolves.toBe(0);

        expect(triageShot).toHaveBeenCalledTimes(1);
        expect(buildEvidence).toHaveBeenCalledWith(
            expect.objectContaining({page: "area/page"}), expect.anything(), expect.anything());
        expect(changedDependencies).toHaveBeenCalledTimes(1);
    });

    it("caches catalogue diffs by watermark and handles prose-only pages", async () => {
        writeSpec([
            "  area/page: {covers: First}",
            "  area/other: {covers: Second}",
            "",
        ].join("\n"));
        write(join(GUIDE_DIR, "area", "other.md"), "Click **Old label**.\n");
        for (const page of ["page", "other"]) {
            write(join(CONTENT_DIR, "area", page, `${page}.lock.json`),
                JSON.stringify({lastVerifiedSha: "same-base"}));
        }
        writeReport([]);
        const changes = [{was: "Old label", now: "New label", source: "en.json"}];
        changedStrings.mockReturnValue(changes);
        changesQuotedBy.mockImplementation((markdown) =>
            markdown.includes("Old label") ? changes : []);

        await expect(main([])).resolves.toBe(0);

        expect(changedStrings).toHaveBeenCalledTimes(1);
        expect(changedStrings).toHaveBeenCalledWith("same-base");
        expect(triageShot).not.toHaveBeenCalled();
        expect(log).toHaveBeenCalledWith("✏️  area/page");
        expect(log).toHaveBeenCalledWith("✏️  area/other");
    });

    it("updates prose-only pages under --apply and reports caught fix failures", async () => {
        write(join(CONTENT_DIR, "area", "page", "page.lock.json"),
            JSON.stringify({lastVerifiedSha: "base"}));
        writeReport([]);
        const changes = [{was: "Old label", now: "New label", source: "en.json"}];
        changedStrings.mockReturnValue(changes);
        changesQuotedBy.mockReturnValue(changes);
        applyFix.mockRejectedValue(new Error("gates unavailable"));

        await expect(main(["--apply"])).resolves.toBe(1);

        expect(openSession).toHaveBeenCalledWith(expect.objectContaining({
            page: "area/page",
            diffSummary: expect.stringContaining("names a control the app has renamed"),
            stringChanges: changes,
        }), expect.objectContaining({toolProviders: [filesystem, browser, memory]}));
        expect(error).toHaveBeenCalledWith(expect.stringContaining("gates unavailable"));
        expect(filesystem.disconnect).toHaveBeenCalledTimes(1);
        expect(browser.disconnect).toHaveBeenCalledTimes(1);
    });

    describe("pages whose capture shows nothing new", () => {
        const lockFile = join(CONTENT_DIR, "area", "page", "page.lock.json");
        const template = {path: "yaffo/web/templates/base.html", before: "old", after: "new"};
        const readLock = () => JSON.parse(readFileSync(lockFile, "utf8"));
        const readTriage = () => JSON.parse(readFileSync(join(STAGING_DIR, "triage.json"), "utf8"));
        const unchanged = (over: Record<string, unknown> = {}) =>
            result({shots: [shot({status: "unchanged"})], ...over});

        beforeEach(() => {
            write(lockFile, JSON.stringify({page: "area/page", lastVerifiedSha: "old-sha"}));
            changedDependencies.mockReturnValue([template]);
        });

        it("refreshes changed fingerprints without a model", async () => {
            writeReport([unchanged()]);
            await expect(main(["--apply"])).resolves.toBe(0);

            expect(openSession).not.toHaveBeenCalled();
            expect(triageShot).not.toHaveBeenCalled();
            expect(createPlaywrightClient).not.toHaveBeenCalled();
            expect(readLock()).toMatchObject({
                lastVerifiedSha: "head-sha",
                dependencyHashes: {"yaffo/web/templates/base.html": "new"},
                captureInputs: {walkthrough: "fresh"},
            });
            expect(readTriage()).toMatchObject({verdicts: [], reviews: []});
        });

        it("writes nothing in a dry run", async () => {
            writeReport([unchanged()]);
            await expect(main([])).resolves.toBe(0);
            expect(readLock().lastVerifiedSha).toBe("old-sha");
        });

        it("refreshes a page whose only changes were promoted mechanically", async () => {
            const moved = shot({
                diff: {status: "changed", change: "layout-only", diffPixels: 1},
                stability: {status: "reproduced"},
            });
            write(moved.staged as string, "new image");
            writeReport([result({shots: [moved]})]);
            await expect(main(["--apply"])).resolves.toBe(0);
            expect(readLock()).toMatchObject({
                lastVerifiedSha: "head-sha",
                shots: {[moved.target as string]: {
                    sha256: createHash("sha256").update("new image").digest("hex"),
                }},
            });
        });

        it.each([
            ["an unstable shot", {shots: [shot({status: "unstable"})]}],
            ["a failed walkthrough", {error: "page.goto: net::ERR_CONNECTION_REFUSED at http://app"}],
            ["no server observation", {
                shots: [shot({status: "unchanged"})], observation: {...observation, serverObserver: "unavailable"},
            }],
        ])("keeps a page stale after %s", async (_, over) => {
            writeReport([result(over)]);
            await main(["--apply"]);
            expect(readLock().lastVerifiedSha).toBe("old-sha");
        });

        it("keeps a page stale while a shot is quarantined", async () => {
            const changed = shot();
            write(changed.staged as string, "new image");
            triageShot.mockResolvedValue({triage: environmentInstability, client: {}, model: "vision-model"});
            writeReport([result({shots: [changed]})]);
            await expect(main(["--apply"])).resolves.toBe(2);
            expect(readLock().lastVerifiedSha).toBe("old-sha");
        });

        it("lists changed files only the prose describes, without a model", async () => {
            writeSpec("  area/page: {also_depends_on: [yaffo/install/setup.py]}\n");
            changedDependencies.mockReturnValue([
                template, {path: "yaffo/install/setup.py", before: "old", after: "new"},
            ]);
            writeReport([unchanged()]);
            await expect(main(["--apply"])).resolves.toBe(0);
            expect(readTriage().reviews).toEqual([{page: "area/page", paths: ["yaffo/install/setup.py"]}]);
            expect(openSession).not.toHaveBeenCalled();
        });

        it("still sends a quoted rename to the model after a mechanical promotion", async () => {
            const changes = [{was: "Old label", now: "New label", source: "en.json"}];
            changedStrings.mockReturnValue(changes);
            changesQuotedBy.mockReturnValue(changes);
            const moved = shot({
                diff: {status: "changed", change: "layout-only", diffPixels: 1},
                stability: {status: "reproduced"},
            });
            write(moved.staged as string, "new image");
            writeReport([result({shots: [moved]})]);
            await expect(main(["--apply"])).resolves.toBe(0);
            expect(triageShot).not.toHaveBeenCalled();
            expect(openSession).toHaveBeenCalledWith(
                expect.objectContaining({stringChanges: changes}), expect.anything());
        });
    });

    it("fails the run when correctness gates revert a fix", async () => {
        const changed = shot();
        write(changed.staged as string, "new image");
        writeReport([result({shots: [changed]})]);
        applyFix.mockResolvedValue({
            ...outcome,
            failures: ["capture failed"],
            reverted: true,
        });

        await expect(main(["--apply"])).resolves.toBe(1);
        expect(error).toHaveBeenCalledWith("   → edits reverted; gates failed");
    });

    it("disconnects initialized providers and lets the wrapper report uncaught failures", async () => {
        writeReport([result()]);
        const changed = shot();
        write(changed.staged as string, "new image");
        writeReport([result({shots: [changed]})]);
        applyFix.mockRejectedValue(new Error("fix crashed"));

        await runCli(["--apply"]);

        expect(process.exitCode).toBe(1);
        expect(error).toHaveBeenCalledWith(expect.objectContaining({message: "fix crashed"}));
        expect(filesystem.disconnect).toHaveBeenCalledTimes(1);
        expect(browser.disconnect).toHaveBeenCalledTimes(1);
    });
});
