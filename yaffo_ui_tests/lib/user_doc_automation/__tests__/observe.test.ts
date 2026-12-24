import {afterEach, describe, expect, it, jest} from "@jest/globals";
import type {BrowserContext, Request} from "@playwright/test";
import {
    createObserver,
    normalize,
    PAGE_HEADER,
    RUN_HEADER,
    takeServerObservation,
} from "../observe";

const realFetch = global.fetch;

afterEach(() => {
    global.fetch = realFetch;
});

describe("takeServerObservation", () => {
    it("requests the encoded run bucket and records the server dependencies", async () => {
        const fetchMock = jest.fn<typeof fetch>(async () => ({
            ok: true,
            json: async () => ({routes: ["yaffo/web/routes/home.py"], templates: ["yaffo/web/templates/home.html"]}),
        } as Response));
        global.fetch = fetchMock as typeof fetch;

        await expect(takeServerObservation("http://app.test", "run/id"))
            .resolves.toEqual({
                routes: ["yaffo/web/routes/home.py"],
                templates: ["yaffo/web/templates/home.html"],
                serverObserver: "recorded",
            });
        expect(fetchMock).toHaveBeenCalledWith("http://app.test/__doc_observer__/run%2Fid");
    });

    it("defaults omitted dependency arrays", async () => {
        global.fetch = jest.fn(async () => ({
            ok: true,
            json: async () => ({}),
        } as Response)) as typeof fetch;
        await expect(takeServerObservation("http://app.test", "run"))
            .resolves.toEqual({routes: [], templates: [], serverObserver: "recorded"});
    });

    it.each([
        ["an unavailable endpoint", async () => ({ok: false} as Response)],
        ["a network failure", async () => { throw new Error("ECONNREFUSED"); }],
    ])("reports %s without failing capture", async (_label, implementation) => {
        global.fetch = jest.fn(implementation) as typeof fetch;
        await expect(takeServerObservation("http://app.test", "run"))
            .resolves.toEqual({routes: [], templates: [], serverObserver: "unavailable"});
    });
});

describe("createObserver", () => {
    it("normalizes numeric, UUID and 32-hex id segments but not names", () => {
        expect(normalize("/media/view/42")).toBe("/media/view/:id");
        expect(normalize("/utilities/remove-duplicates/results/e807a864-8575-445d-945b-40600ec7015f"))
            .toBe("/utilities/remove-duplicates/results/:id");
        expect(normalize("/pages/3/widgets/95c9e75269fd413895110f99e26e5912/frame")).toBe("/pages/:id/widgets/:id/frame");
        expect(normalize("/themes/classic")).toBe("/themes/classic");
        expect(normalize("/static/abc123/app.css")).toBe("/static/abc123/app.css");
    });

    it("collects, normalizes, deduplicates, and sorts same-origin dependencies", () => {
        let record: ((request: Request) => void) | undefined;
        const context = {
            on: jest.fn((_event: string, handler: (request: Request) => void) => { record = handler; }),
        } as unknown as BrowserContext;
        const observer = createObserver("library/browsing", "http://app.test:5002/root");
        observer.attach(context);

        const request = (url: string): Request => ({url: () => url} as Request);
        for (const url of [
            "http://app.test:5002/media/view/42",
            "http://app.test:5002/media/view/7",
            "http://app.test:5002/settings/labels",
            "http://app.test:5002/static/js/gallery.js?v=1",
            "http://app.test:5002/static/css/app.css",
            "https://cdn.example.com/library.js",
            "not a URL",
        ]) record?.(request(url));

        expect(observer.result({
            routes: ["yaffo/web/routes/home.py"],
            templates: ["yaffo/web/templates/home.html"],
            serverObserver: "recorded",
        })).toEqual({
            page: "library/browsing",
            urls: ["/media/view/:id", "/settings/labels"],
            static: ["yaffo/web/static/css/app.css", "yaffo/web/static/js/gallery.js"],
            routes: ["yaffo/web/routes/home.py"],
            templates: ["yaffo/web/templates/home.html"],
            serverObserver: "recorded",
        });
    });

    it("uses explicit request headers for page and run isolation", () => {
        expect(PAGE_HEADER).toBe("X-Yaffo-Doc-Page");
        expect(RUN_HEADER).toBe("X-Yaffo-Doc-Run");
    });

    it("reports unavailable server data by default", () => {
        expect(createObserver("page", "http://app.test").result()).toMatchObject({
            routes: [], templates: [], serverObserver: "unavailable",
        });
    });
});
