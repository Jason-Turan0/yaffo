import {afterEach, beforeEach, describe, expect, it, jest} from "@jest/globals";
import {createHash} from "crypto";
import {existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync} from "fs";
import {tmpdir} from "os";
import {dirname, join} from "path";
import {isRenderingNoise, keepIndistinguishableShots, RENDERING_NOISE_MAX_RATIO} from "../rendering_noise";
import type {LockShot} from "../lockfile";
import type {ShotResult, WalkthroughResult} from "../runner";

const layout = ["heading \"Duplicates\" 200×27", "button \"Move to Trash\" 120×36"];
const committed = {width: 1122, height: 1225, sha256: "x", layout} as LockShot;
const target = "organize-review/assets/duplicates/results.webp";
const shot = (over: Record<string, unknown> = {}, diff: Record<string, unknown> = {}): ShotResult => ({
    target, staged: "/staged.webp", width: 1122, height: 1225, ignore: [], layout, status: "changed",
    diff: {status: "changed", change: "changed", diffPixels: 119, ratio: 0.00002165, hunks: [], blocks: [], ...diff},
    ...over,
} as unknown as ShotResult);

describe("isRenderingNoise", () => {
    it("accepts a trace of pixels under identical text and controls", () => {
        expect(isRenderingNoise(shot(), committed)).toBe(true);
        expect(isRenderingNoise(shot({}, {ratio: RENDERING_NOISE_MAX_RATIO}), committed)).toBe(true);
    });

    it("leaves a visible repaint, a move, or a resize as a change", () => {
        expect(isRenderingNoise(shot({}, {ratio: RENDERING_NOISE_MAX_RATIO * 1.01}), committed)).toBe(false);
        expect(isRenderingNoise(shot({}, {ratio: undefined}), committed)).toBe(false);
        expect(isRenderingNoise(shot({}, {reason: "size"}), committed)).toBe(false);
        expect(isRenderingNoise(shot({}, {change: "content-added"}), committed)).toBe(false);
        const edit = {op: "insert", baseline: [5, 5], candidate: [5, 9]};
        expect(isRenderingNoise(shot({}, {hunks: [edit]}), committed)).toBe(false);
        expect(isRenderingNoise(shot({}, {blocks: [{...edit, axis: "columns"}]}), committed)).toBe(false);
    });

    it("leaves changed or unknown text and controls as a change", () => {
        expect(isRenderingNoise(shot({layout: [layout[0], "button \"Delete\" 120×36"]}), committed)).toBe(false);
        expect(isRenderingNoise(shot({layout: undefined}), committed)).toBe(false);
        expect(isRenderingNoise(shot(), {...committed, layout: undefined})).toBe(false);
        expect(isRenderingNoise(shot(), null)).toBe(false);
        expect(isRenderingNoise(shot({status: "new", diff: undefined}), committed)).toBe(false);
    });
});

describe("keepIndistinguishableShots", () => {
    let root: string;
    let dirs: {contentDir: string; guideDir: string; stagingDir: string};
    const write = (path: string, text: string): void => {
        mkdirSync(dirname(path), {recursive: true});
        writeFileSync(path, text);
    };
    const result = (over: Record<string, unknown> = {}): WalkthroughResult =>
        ({page: "organize-review/duplicates", shots: [shot()], observation: {}, ...over} as unknown as WalkthroughResult);

    beforeEach(() => {
        jest.spyOn(console, "log").mockImplementation(() => undefined);
        root = mkdtempSync(join(tmpdir(), "yaffo-noise-"));
        dirs = {contentDir: join(root, "content"), guideDir: join(root, "guide"), stagingDir: join(root, "staging")};
        mkdirSync(dirs.stagingDir);
        write(join(dirs.guideDir, target), "image");
        const sha256 = createHash("sha256").update("image").digest("hex");
        write(join(dirs.contentDir, "organize-review", "duplicates", "duplicates.lock.json"),
            JSON.stringify({shots: {[target]: {...committed, sha256}}}));
    });
    afterEach(() => {
        jest.restoreAllMocks();
        rmSync(root, {recursive: true, force: true});
    });

    it("reports the shot unchanged and rewrites the report the healer reads", () => {
        const [kept] = keepIndistinguishableShots([result()], dirs);
        expect(kept.shots[0].status).toBe("unchanged");
        const report = JSON.parse(readFileSync(join(dirs.stagingDir, "report.json"), "utf8"));
        expect(report.results[0].shots[0].status).toBe("unchanged");
        expect(readFileSync(join(dirs.guideDir, target), "utf8")).toBe("image");
    });

    it("changes nothing for a failed walkthrough or a lock describing another image", () => {
        const failed = [result({error: "timed out"})];
        expect(keepIndistinguishableShots(failed, dirs)).toBe(failed);
        write(join(dirs.guideDir, target), "replaced by hand");
        const stale = [result()];
        expect(keepIndistinguishableShots(stale, dirs)).toBe(stale);
        expect(existsSync(join(dirs.stagingDir, "report.json"))).toBe(false);
    });
});
