import {writeFileSync} from "fs";
import {join} from "path";
import {compareLayouts} from "./layout";
import {committedLockShot} from "./lockfile";
import type {LockShot} from "./lockfile";
import type {ShotResult, WalkthroughResult} from "./runner";

/**
 * The share of an image that may differ before a shot showing the same text and
 * controls is worth replacing: 0.01%, about 550 px of a 2244x2450 shot. The differ's
 * own budget is a flat pixel count, which a large shot exceeds on glyph edges alone.
 */
export const RENDERING_NOISE_MAX_RATIO = 0.0001;

/**
 * Whether a changed shot differs from the committed one only in ways no reader could
 * see: a trace of pixels, no content moved, added, or removed, and every element
 * present with the same text and size. Replacing the image would only add noise to
 * the healing PR. Without both layouts there is no telling, so the change stands.
 *
 * Always measured against the committed image, so small differences cannot add up
 * unnoticed over several runs.
 */
export const isRenderingNoise = (shot: ShotResult, committed: LockShot | null): boolean => {
    const {status, diff, layout} = shot;
    return status === "changed" &&
        diff?.change === "changed" &&
        diff.reason !== "size" &&
        !diff.hunks?.some((hunk) => hunk.op !== "equal") &&
        !diff.blocks?.some((block) => block.op !== "equal") &&
        diff.ratio !== undefined && diff.ratio <= RENDERING_NOISE_MAX_RATIO &&
        !!layout?.length && !!committed?.layout?.length &&
        compareLayouts(committed.layout, layout).same;
};

/**
 * Report such shots as unchanged, which keeps the committed image and spares the
 * page a second capture. Rewrites the capture report the healer reads.
 */
export const keepIndistinguishableShots = (
    results: WalkthroughResult[],
    {contentDir, guideDir, stagingDir}: {contentDir: string; guideDir: string; stagingDir: string}
): WalkthroughResult[] => {
    let kept = 0;
    const settled = results.map((result) => result.error ? result : {
        ...result,
        shots: result.shots.map((shot): ShotResult => {
            if (shot.status !== "changed" ||
                !isRenderingNoise(shot, committedLockShot(contentDir, guideDir, result.page, shot.target))) return shot;
            kept++;
            console.log(`  kept ${shot.target}: same text and controls, ` +
                `${shot.diff?.diffPixels} px (${((shot.diff?.ratio ?? 0) * 100).toFixed(4)}%) differ`);
            return {...shot, status: "unchanged"};
        }),
    });
    if (!kept) return results;
    writeFileSync(join(stagingDir, "report.json"),
        JSON.stringify({generatedAt: new Date().toISOString(), results: settled}, null, 2));
    return settled;
};
