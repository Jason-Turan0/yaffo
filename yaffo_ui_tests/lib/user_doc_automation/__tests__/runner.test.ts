import {afterEach, beforeEach, describe, expect, it, jest} from "@jest/globals";
import {existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync} from "fs";
import {tmpdir} from "os";
import {dirname, join} from "path";
import type {Walkthrough} from "../types";
import type {CompareResult} from "../compare";
import type {Box} from "../framing";

const launch = jest.fn<() => Promise<unknown>>();
const compareShots = jest.fn<(
    baseline: string,
    candidate: string,
    ignore?: Box[],
    diffOut?: string
) => CompareResult>();
const renderReviewSheet = jest.fn<(
    baseline: string,
    candidate: string,
    ignore: Box[],
    out: string,
    name: string
) => boolean>();
const captureLayout = jest.fn<(page: unknown, shot: {clip?: string}) => Promise<string[]>>();
const resolveClip = jest.fn<(page: unknown, shot: unknown) => Promise<Box | undefined>>();
const resolveAnnotations = jest.fn(async () => ({}));
const resolveIgnoreRegions = jest.fn<(
    page: unknown,
    shot: unknown,
    clip: Box | undefined,
    deviceScaleFactor: number
) => Promise<Box[]>>();
const toWebp = jest.fn<(pngPath: string) => string>();
const observerAttach = jest.fn<(context: unknown) => void>();
const observerResult = jest.fn<(server?: unknown) => unknown>();
const createObserver = jest.fn<(page: string, baseUrl: string) => unknown>();
const takeServerObservation = jest.fn<(baseUrl: string, runId: string) => Promise<unknown>>();
const mediaIdByFilename = jest.fn<(baseUrl: string, filename: string) => Promise<number>>();
const blockOsSideEffects = jest.fn<(context: unknown) => Promise<void>>();
const settle = jest.fn<(page: unknown) => Promise<void>>();

await jest.unstable_mockModule("@playwright/test", () => ({
    chromium: {launch},
}));
await jest.unstable_mockModule("../compare", () => ({compareShots, renderReviewSheet}));
await jest.unstable_mockModule("../layout", () => ({captureLayout}));
await jest.unstable_mockModule("../framing", () => ({resolveAnnotations, resolveClip, resolveIgnoreRegions}));
await jest.unstable_mockModule("../encode", () => ({toWebp}));
await jest.unstable_mockModule("../observe", () => ({
    createObserver,
    PAGE_HEADER: "X-Yaffo-Doc-Page",
    RUN_HEADER: "X-Yaffo-Doc-Run",
    takeServerObservation,
}));
await jest.unstable_mockModule("../media_lookup", () => ({mediaIdByFilename}));
await jest.unstable_mockModule("../side_effects", () => ({blockOsSideEffects}));
await jest.unstable_mockModule("../settle", () => ({settle}));
const waitForApp = jest.fn(async () => true);
await jest.unstable_mockModule("../app_reachability", () => ({APP_UNREACHABLE: "app_unreachable", waitForApp}));

const {
    captureWalkthroughs,
    DEVICE_SCALE_FACTOR,
    finalizeStability,
    pagesNeedingStability,
    processResults,
    RAW_FILENAME,
    runWalkthroughs,
} = await import("../runner");
type RawResult = import("../runner").RawResult;

const observation = {
    page: "library/browsing",
    urls: ["/"],
    static: ["yaffo/web/static/js/gallery.js"],
    templates: ["yaffo/web/templates/home.html"],
    routes: ["yaffo/web/routes/home.py"],
    serverObserver: "recorded" as const,
};

let testDir: string;
let stagingDir: string;
let guideDir: string;

const pageFake = () => ({
    setViewportSize: jest.fn<(size: {width: number; height: number}) => Promise<void>>(
        async () => undefined),
    goto: jest.fn<(url: string, options?: unknown) => Promise<void>>(async () => undefined),
    screenshot: jest.fn<(options: unknown) => Promise<void>>(async () => undefined),
    close: jest.fn<() => Promise<void>>(async () => undefined),
});

const browserFake = (...pages: ReturnType<typeof pageFake>[]) => {
    const context = {
        newPage: jest.fn<() => Promise<ReturnType<typeof pageFake>>>(),
        close: jest.fn<() => Promise<void>>(async () => undefined),
    };
    for (const page of pages) context.newPage.mockResolvedValueOnce(page);
    const browser = {
        newContext: jest.fn<(options: unknown) => Promise<typeof context>>(async () => context),
        close: jest.fn<() => Promise<void>>(async () => undefined),
    };
    return {browser, context};
};

beforeEach(() => {
    testDir = mkdtempSync(join(tmpdir(), "yaffo-runner-"));
    stagingDir = join(testDir, "staging");
    guideDir = join(testDir, "guide");
    mkdirSync(stagingDir, {recursive: true});
    mkdirSync(guideDir, {recursive: true});

    for (const mock of [
        launch, compareShots, renderReviewSheet, captureLayout, resolveClip, resolveIgnoreRegions, toWebp,
        observerAttach, observerResult, createObserver, takeServerObservation,
        mediaIdByFilename, blockOsSideEffects, settle,
    ]) mock.mockReset();

    createObserver.mockReturnValue({attach: observerAttach, result: observerResult});
    observerResult.mockReturnValue(observation);
    takeServerObservation.mockResolvedValue({
        routes: observation.routes,
        templates: observation.templates,
        serverObserver: "recorded",
    });
    mediaIdByFilename.mockResolvedValue(42);
    blockOsSideEffects.mockResolvedValue(undefined);
    settle.mockResolvedValue(undefined);
    resolveClip.mockResolvedValue(undefined);
    resolveIgnoreRegions.mockResolvedValue([]);
    captureLayout.mockImplementation(async (_page, shot) => [`text "${shot.clip ?? "viewport"}" 10×10`]);
    toWebp.mockImplementation((pngPath) => {
        const webpPath = pngPath.replace(/\.png$/, ".webp");
        mkdirSync(dirname(webpPath), {recursive: true});
        writeFileSync(webpPath, `encoded:${pngPath}`, "utf8");
        return webpPath;
    });
});

afterEach(() => {
    rmSync(testDir, {recursive: true, force: true});
});

describe("captureWalkthroughs", () => {
    it("captures shots and flows with deterministic browser settings", async () => {
        const clippedPage = pageFake();
        const viewportPage = pageFake();
        const flowPage = pageFake();
        const {browser, context} = browserFake(clippedPage, viewportPage, flowPage);
        launch.mockResolvedValue(browser);
        resolveClip
            .mockResolvedValueOnce({x: 10, y: 20, width: 500.4, height: 240.6})
            .mockResolvedValueOnce(undefined);
        resolveIgnoreRegions
            .mockResolvedValueOnce([{x: 3, y: 4, width: 20, height: 10}])
            .mockResolvedValueOnce([]);
        const setup = jest.fn<(page: unknown) => Promise<void>>(async () => undefined);
        const dynamicGoto = jest.fn(async ({mediaIdByFilename: lookup}: {
            mediaIdByFilename: (filename: string) => Promise<number>;
        }) => `/media/view/${await lookup("stable-photo.jpg")}`);
        const flows = jest.fn(async ({visit, mediaIdByFilename: lookup}: {
            visit: (path: string) => Promise<void>;
            mediaIdByFilename: (filename: string) => Promise<number>;
        }) => {
            const id = await lookup("flow-photo.jpg");
            await visit(`/media/view/${id}/edit`);
        });
        const walkthrough: Walkthrough = {
            page: "library/browsing",
            shots: {
                "clipped.webp": {
                    viewport: {width: 1400, height: 900},
                    goto: "/?page=2",
                    clip: "#gallery",
                    setup: setup as Walkthrough["shots"][string]["setup"],
                },
                "detail.webp": {
                    viewport: {width: 1000, height: 700},
                    goto: dynamicGoto as Walkthrough["shots"][string]["goto"],
                },
            },
            flows: flows as Walkthrough["flows"],
        };
        writeFileSync(join(stagingDir, "stale.txt"), "old capture", "utf8");

        const captured = await captureWalkthroughs([walkthrough], {
            baseUrl: "http://app.test:5002",
            stagingDir,
        });

        expect(existsSync(join(stagingDir, "stale.txt"))).toBe(false);
        expect(browser.newContext).toHaveBeenCalledWith(expect.objectContaining({
            baseURL: "http://app.test:5002",
            deviceScaleFactor: DEVICE_SCALE_FACTOR,
            locale: "en-US",
            timezoneId: "America/Chicago",
            colorScheme: "light",
            reducedMotion: "reduce",
            extraHTTPHeaders: {
                "X-Yaffo-Doc-Page": "library/browsing",
                "X-Yaffo-Doc-Run": expect.any(String),
            },
        }));
        expect(createObserver).toHaveBeenCalledWith("library/browsing", "http://app.test:5002");
        expect(observerAttach).toHaveBeenCalledWith(context);
        expect(blockOsSideEffects).toHaveBeenCalledWith(context);
        expect(clippedPage.goto).toHaveBeenCalledWith(
            "http://app.test:5002/?page=2", {waitUntil: "domcontentloaded"});
        expect(viewportPage.goto).toHaveBeenCalledWith(
            "http://app.test:5002/media/view/42", {waitUntil: "domcontentloaded"});
        expect(flowPage.goto).toHaveBeenCalledWith(
            "http://app.test:5002/media/view/42/edit", {waitUntil: "domcontentloaded"});
        expect(mediaIdByFilename).toHaveBeenCalledWith(
            "http://app.test:5002", "stable-photo.jpg");
        expect(mediaIdByFilename).toHaveBeenCalledWith(
            "http://app.test:5002", "flow-photo.jpg");
        expect(setup).toHaveBeenCalledWith(clippedPage);
        expect(resolveIgnoreRegions).toHaveBeenNthCalledWith(
            1,
            clippedPage,
            walkthrough.shots["clipped.webp"],
            {x: 10, y: 20, width: 500.4, height: 240.6},
            DEVICE_SCALE_FACTOR
        );
        expect(settle).toHaveBeenCalledTimes(4);
        expect(clippedPage.screenshot).toHaveBeenCalledWith({
            path: join(stagingDir, "library", "assets", "browsing", "clipped.png"),
            clip: {x: 10, y: 20, width: 500.4, height: 240.6},
            scale: "device",
        });
        expect(viewportPage.screenshot).toHaveBeenCalledWith({
            path: join(stagingDir, "library", "assets", "browsing", "detail.png"),
            clip: undefined,
            scale: "device",
        });
        expect(captured).toEqual([{
            page: "library/browsing",
            shots: [
                {
                    target: "library/assets/browsing/clipped.webp",
                    width: 500,
                    height: 241,
                    ignore: [{x: 3, y: 4, width: 20, height: 10}],
                    layout: [`text "${walkthrough.shots["clipped.webp"].clip}" 10×10`],
                },
                {
                    target: "library/assets/browsing/detail.webp",
                    width: 1000,
                    height: 700,
                    ignore: [],
                    layout: ['text "viewport" 10×10'],
                },
            ],
            observation,
            error: undefined,
        }]);
        expect(clippedPage.close).toHaveBeenCalledTimes(1);
        expect(viewportPage.close).toHaveBeenCalledTimes(1);
        expect(flowPage.close).toHaveBeenCalledTimes(1);
        expect(context.close).toHaveBeenCalledTimes(1);
        expect(browser.close).toHaveBeenCalledTimes(1);
        expect(takeServerObservation).toHaveBeenCalledWith(
            "http://app.test:5002", expect.any(String));

        const raw = JSON.parse(readFileSync(join(stagingDir, RAW_FILENAME), "utf8"));
        expect(raw.capturedAt).toEqual(expect.any(String));
        expect(raw.results).toEqual(captured);
    });

    it("records a walkthrough failure while still closing resources and observing the server", async () => {
        const page = pageFake();
        const {browser, context} = browserFake(page);
        launch.mockResolvedValue(browser);
        const setup = jest.fn(async () => { throw new Error("fixture was not ready"); });
        const walkthrough: Walkthrough = {
            page: "library/broken",
            shots: {
                "broken.webp": {
                    viewport: {width: 800, height: 600},
                    goto: "/broken",
                    setup,
                },
            },
        };

        const [captured] = await captureWalkthroughs([walkthrough], {
            baseUrl: "http://app.test",
            stagingDir,
        });

        expect(captured.error).toContain("Error: fixture was not ready");
        expect(captured.error).toContain("runner.test.ts");
        expect(captured.shots).toEqual([]);
        expect(page.screenshot).not.toHaveBeenCalled();
        expect(page.close).toHaveBeenCalledTimes(1);
        expect(context.close).toHaveBeenCalledTimes(1);
        expect(takeServerObservation).toHaveBeenCalledTimes(1);
        expect(observerResult).toHaveBeenCalledTimes(1);
        expect(browser.close).toHaveBeenCalledTimes(1);
    });

    it("records an unreachable app without running the walkthrough", async () => {
        const {browser} = browserFake();
        launch.mockResolvedValue(browser);
        waitForApp.mockResolvedValueOnce(false);
        const setup = jest.fn(async () => undefined);
        const walkthrough: Walkthrough = {
            page: "library/offline",
            shots: {"offline.webp": {viewport: {width: 800, height: 600}, goto: "/", setup}},
        };

        const [captured] = await captureWalkthroughs([walkthrough], {baseUrl: "http://app.test", stagingDir});

        expect(captured.error).toMatch(/^app_unreachable: the app at http:\/\/app\.test didn't answer/);
        expect(captured.shots).toEqual([]);
        expect(browser.newContext).not.toHaveBeenCalled();
        expect(setup).not.toHaveBeenCalled();
        expect(browser.close).toHaveBeenCalledTimes(1);
    });

    it("closes the browser when context creation fails", async () => {
        const {browser} = browserFake();
        browser.newContext.mockRejectedValue(new Error("Chromium context failed"));
        launch.mockResolvedValue(browser);
        const walkthrough: Walkthrough = {
            page: "library/broken",
            shots: {},
        };

        await expect(captureWalkthroughs([walkthrough], {
            baseUrl: "http://app.test", stagingDir,
        })).rejects.toThrow("Chromium context failed");
        expect(browser.close).toHaveBeenCalledTimes(1);
    });

    it("skips dependency-only flows during a stability recapture", async () => {
        const {browser, context} = browserFake();
        launch.mockResolvedValue(browser);
        const flows = jest.fn(async () => undefined);

        await captureWalkthroughs([{
            page: "library/browsing",
            shots: {},
            flows,
        }], {
            baseUrl: "http://app.test",
            stagingDir,
            skipFlows: true,
        });

        expect(flows).not.toHaveBeenCalled();
        expect(context.newPage).not.toHaveBeenCalled();
    });
});

describe("processResults", () => {
    const raw = (over: Partial<RawResult> = {}): RawResult => ({
        page: "library/browsing",
        shots: [{
            target: "library/assets/browsing/gallery.webp",
            width: 1400,
            height: 800,
            ignore: [{x: 10, y: 20, width: 30, height: 40}],
        }],
        observation,
        ...over,
    });

    it("encodes a new capture and writes the machine-readable report", () => {
        const [processed] = processResults([raw()], {guideDir, stagingDir});
        const [shot] = processed.shots;

        expect(toWebp).toHaveBeenCalledWith(
            join(stagingDir, "library", "assets", "browsing", "gallery.png"));
        expect(compareShots).not.toHaveBeenCalled();
        expect(shot).toMatchObject({
            target: "library/assets/browsing/gallery.webp",
            staged: join(stagingDir, "library", "assets", "browsing", "gallery.webp"),
            status: "new",
            diff: undefined,
        });
        const report = JSON.parse(readFileSync(join(stagingDir, "report.json"), "utf8"));
        expect(report.generatedAt).toEqual(expect.any(String));
        expect(report.results).toEqual([processed]);
    });

    it("compares an existing capture and leaves an unchanged baseline alone", () => {
        const target = "library/assets/browsing/gallery.webp";
        const committed = join(guideDir, target);
        mkdirSync(dirname(committed), {recursive: true});
        writeFileSync(committed, "committed baseline", "utf8");
        compareShots.mockReturnValue({status: "unchanged", diffPixels: 0, box: null});

        const [processed] = processResults([raw()], {guideDir, stagingDir, promote: true});
        const staged = join(stagingDir, target);

        expect(compareShots).toHaveBeenCalledWith(
            committed,
            staged,
            [{x: 10, y: 20, width: 30, height: 40}],
            staged.replace(/\.webp$/, ".diff.png")
        );
        expect(processed.shots[0]).toMatchObject({
            status: "unchanged",
            diff: {status: "unchanged", diffPixels: 0},
        });
        expect(existsSync(staged.replace(/\.webp$/, ".baseline.webp"))).toBe(false);
        expect(readFileSync(committed, "utf8")).toBe("committed baseline");
    });

    it("copies the committed baseline beside a generated diff", () => {
        const target = "library/assets/browsing/gallery.webp";
        const committed = join(guideDir, target);
        mkdirSync(dirname(committed), {recursive: true});
        writeFileSync(committed, "committed baseline", "utf8");
        compareShots.mockImplementation((_baseline, _candidate, _ignore, diffOut) => {
            if (!diffOut) throw new Error("Expected a diff output path");
            writeFileSync(diffOut, "diff overlay", "utf8");
            return {
                status: "changed",
                diffPixels: 200,
                ratio: 0.01,
                box: {x: 1, y: 2, width: 3, height: 4},
                diffImage: diffOut,
            };
        });

        const [processed] = processResults([raw()], {guideDir, stagingDir, promote: true});
        const staged = join(stagingDir, target);

        expect(processed.shots[0].status).toBe("changed");
        expect(readFileSync(staged.replace(/\.webp$/, ".baseline.webp"), "utf8"))
            .toBe("committed baseline");
        expect(readFileSync(staged.replace(/\.webp$/, ".diff.png"), "utf8"))
            .toBe("diff overlay");
        expect(readFileSync(committed, "utf8")).toContain("encoded:");
    });

    it("promotes a changed candidate only when requested", () => {
        const target = "library/assets/browsing/gallery.webp";
        const committed = join(guideDir, target);
        mkdirSync(dirname(committed), {recursive: true});
        writeFileSync(committed, "old baseline", "utf8");
        compareShots.mockReturnValue({
            status: "changed",
            diffPixels: 200,
            ratio: 0.01,
            box: {x: 1, y: 2, width: 3, height: 4},
        });

        processResults([raw()], {guideDir, stagingDir, promote: false});
        expect(readFileSync(committed, "utf8")).toBe("old baseline");

        const [promoted] = processResults([raw()], {guideDir, stagingDir, promote: true});
        expect(promoted.shots[0].status).toBe("changed");
        expect(readFileSync(committed, "utf8")).toContain("encoded:");
    });

    it("promotes a new candidate into a newly created guide directory", () => {
        const target = "new-area/assets/new-page/new.webp";
        const [processed] = processResults([raw({
            page: "new-area/new-page",
            shots: [{target, width: 600, height: 400, ignore: []}],
        })], {guideDir, stagingDir, promote: true});

        expect(processed.shots[0].status).toBe("new");
        expect(readFileSync(join(guideDir, target), "utf8")).toContain("encoded:");
    });
});

describe("stability recapture", () => {
    const result = (staged: string, status: "new" | "changed" | "unchanged") => ({
        page: "library/browsing",
        shots: [{
            target: "library/assets/browsing/gallery.webp",
            width: 1400,
            height: 800,
            ignore: [],
            staged,
            status,
            ...(status === "changed"
                ? {diff: {status: "changed" as const, diffPixels: 200}}
                : {}),
        }],
        observation,
    });

    it("selects only successful pages with initially actionable shots", () => {
        expect(pagesNeedingStability([
            result("/one.webp", "changed"),
            {...result("/two.webp", "new"), page: "library/new"},
            {...result("/three.webp", "changed"), page: "library/broken", error: "failed"},
            {...result("/four.webp", "unchanged"), page: "library/same"},
        ])).toEqual(["library/browsing", "library/new"]);
    });

    it("promotes the second candidate when the change reproduces", () => {
        const target = "library/assets/browsing/gallery.webp";
        const committed = join(guideDir, target);
        const first = join(stagingDir, target);
        const second = join(stagingDir, ".recheck", target);
        for (const [path, content] of [[committed, "baseline"], [first, "first"], [second, "second"]]) {
            mkdirSync(dirname(path), {recursive: true});
            writeFileSync(path, content, "utf8");
        }
        const diffImage = first.replace(/\.webp$/, ".diff.png");
        writeFileSync(diffImage, "overlay", "utf8");
        compareShots
            .mockReturnValueOnce({status: "unchanged", diffPixels: 0})
            .mockReturnValueOnce({status: "changed", diffPixels: 220, diffImage});

        const [final] = finalizeStability(
            [{...result(first, "changed"), shots: [{...result(first, "changed").shots[0], layout: ['text "first" 1×1']}]}],
            [{...result(second, "changed"), shots: [{...result(second, "changed").shots[0], layout: ['text "second" 1×1']}]}],
            {guideDir, stagingDir, promote: true}
        );

        expect(final.shots[0]).toMatchObject({
            status: "changed",
            staged: first,
            // The kept image is the second capture's, so its layout goes with it.
            layout: ['text "second" 1×1'],
            stability: {status: "reproduced", diff: {status: "unchanged", diffPixels: 0}},
        });
        expect(readFileSync(first, "utf8")).toBe("second");
        expect(readFileSync(committed, "utf8")).toBe("second");
        expect(compareShots).toHaveBeenNthCalledWith(1,
            first, second, [], first.replace(/\.webp$/, ".repeat.diff.png"));
        expect(compareShots).toHaveBeenNthCalledWith(2,
            committed, first, [], first.replace(/\.webp$/, ".diff.png"));
        // The sheet is drawn from the capture that may ship, after the swap.
        expect(renderReviewSheet).toHaveBeenCalledTimes(1);
        expect(renderReviewSheet).toHaveBeenCalledWith(
            committed, first, [], first.replace(/\.webp$/, ".review.webp"), target);
    });

    it("quarantines two candidates that disagree and preserves both", () => {
        const target = "library/assets/browsing/gallery.webp";
        const committed = join(guideDir, target);
        const first = join(stagingDir, target);
        const second = join(stagingDir, ".recheck", target);
        for (const [path, content] of [[committed, "baseline"], [first, "first"], [second, "second"]]) {
            mkdirSync(dirname(path), {recursive: true});
            writeFileSync(path, content, "utf8");
        }
        compareShots.mockReturnValue({status: "changed", diffPixels: 180});

        const [final] = finalizeStability(
            [result(first, "changed")],
            [result(second, "changed")],
            {guideDir, stagingDir, promote: true}
        );

        expect(final.shots[0]).toMatchObject({
            status: "unstable",
            stability: {
                status: "unstable",
                diff: {status: "changed", diffPixels: 180},
                repeated: first.replace(/\.webp$/, ".repeat.webp"),
            },
        });
        expect(readFileSync(first, "utf8")).toBe("first");
        expect(readFileSync(first.replace(/\.webp$/, ".repeat.webp"), "utf8")).toBe("second");
        expect(readFileSync(committed, "utf8")).toBe("baseline");
        const report = JSON.parse(readFileSync(join(stagingDir, "report.json"), "utf8"));
        expect(report.results[0].shots[0].status).toBe("unstable");
        // What was flagged, and what differed between the two captures.
        expect(renderReviewSheet).toHaveBeenCalledWith(
            committed, first, [], first.replace(/\.webp$/, ".review.webp"), target);
        expect(renderReviewSheet).toHaveBeenCalledWith(
            first, first.replace(/\.webp$/, ".repeat.webp"), [],
            first.replace(/\.webp$/, ".repeat.review.webp"), `${target} (first vs second capture)`);
    });
});

describe("runWalkthroughs", () => {
    it("composes capture and processing for an empty walkthrough set", async () => {
        const {browser} = browserFake();
        launch.mockResolvedValue(browser);

        await expect(runWalkthroughs([], {
            baseUrl: "http://app.test",
            stagingDir,
            guideDir,
        })).resolves.toEqual([]);

        expect(browser.close).toHaveBeenCalledTimes(1);
        expect(existsSync(join(stagingDir, RAW_FILENAME))).toBe(true);
        expect(existsSync(join(stagingDir, "report.json"))).toBe(true);
    });

    it("recaptures only after an initial mismatch and promotes the repeated candidate", async () => {
        const firstPage = pageFake();
        const secondPage = pageFake();
        const firstBrowser = browserFake(firstPage);
        const secondBrowser = browserFake(secondPage);
        launch
            .mockResolvedValueOnce(firstBrowser.browser)
            .mockResolvedValueOnce(secondBrowser.browser);
        const target = "library/assets/browsing/gallery.webp";
        const committed = join(guideDir, target);
        mkdirSync(dirname(committed), {recursive: true});
        writeFileSync(committed, "baseline", "utf8");
        compareShots
            .mockReturnValueOnce({status: "changed", diffPixels: 150})
            .mockReturnValueOnce({status: "changed", diffPixels: 150})
            .mockReturnValueOnce({status: "unchanged", diffPixels: 0})
            .mockReturnValueOnce({status: "changed", diffPixels: 150});

        const [processed] = await runWalkthroughs([{
            page: "library/browsing",
            shots: {"gallery.webp": {viewport: {width: 800, height: 600}, goto: "/"}},
        }], {
            baseUrl: "http://app.test",
            stagingDir,
            guideDir,
            promote: true,
        });

        expect(launch).toHaveBeenCalledTimes(2);
        expect(secondPage.screenshot).toHaveBeenCalledWith(expect.objectContaining({
            path: join(stagingDir, ".recheck", "library", "assets", "browsing", "gallery.png"),
        }));
        expect(processed.shots[0]).toMatchObject({
            status: "changed",
            stability: {status: "reproduced"},
        });
        expect(readFileSync(committed, "utf8")).toContain(join(stagingDir, ".recheck"));
    });
});
