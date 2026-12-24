import {execFileSync} from "child_process";
import {resolve} from "path";
import {captureInputs, CLIENT_CATALOGUE, fingerprintCatalogue, fingerprintFile} from "./fingerprint";

export interface DependencyObservation {
    routes?: string[];
    templates?: string[];
    static?: string[];
}

export interface PageLock {
    page?: string;
    lastVerifiedSha?: string | null;
    observed?: DependencyObservation;
    dependencyHashes?: Record<string, string | null>;
    /** Fingerprints of the walkthrough, fixture, renderer, and capture code. */
    captureInputs?: Record<string, string | null>;
}

export interface DependencyChange {
    path: string;
    before: string | null | undefined;
    after: string | null;
}

const REPO = resolve(process.cwd(), "..");

/** Everything a page says it depends on, observed or hand-declared. */
export const pageDependencies = (
    observation: DependencyObservation | undefined,
    alsoDependsOn: string[] = []
): string[] => [...new Set([
    ...(observation?.routes ?? []),
    ...(observation?.templates ?? []),
    ...(observation?.static ?? []),
    ...alsoDependsOn,
])].sort();

/** Snapshot dependency contents when a successful capture writes its lockfile. */
export const dependencyHashes = (
    observation: DependencyObservation | undefined,
    alsoDependsOn: string[] = [],
    repoDir = REPO
): Record<string, string | null> => {
    const paths = pageDependencies(observation, alsoDependsOn);
    return Object.fromEntries(paths.map((path) => [path, path === CLIENT_CATALOGUE
        ? fingerprintCatalogue(repoDir, paths)
        : fingerprintFile(repoDir, path)]));
};

/** Snapshot what a page's capture depends on outside the app's source. */
export const captureInputHashes = (page: string, repoDir = REPO): Record<string, string | null> =>
    captureInputs(page, repoDir);

const differing = (
    previous: Record<string, string | null>, current: Record<string, string | null>, prefix = ""
): DependencyChange[] => Object.entries(current)
    .filter(([path, hash]) => previous[path] !== hash)
    .map(([path, hash]) => ({path: `${prefix}${path}`, before: previous[path], after: hash}));

/**
 * Compare the lockfile snapshot with the checked-out feature branch. Changes to the
 * capture's own inputs are reported as `capture:<input>`.
 */
export const changedDependencies = (
    lock: PageLock,
    alsoDependsOn: string[] = [],
    repoDir = REPO
): DependencyChange[] => [
    ...differing(lock.dependencyHashes ?? {}, dependencyHashes(lock.observed, alsoDependsOn, repoDir)),
    ...(lock.page ? differing(lock.captureInputs ?? {}, captureInputHashes(lock.page, repoDir), "capture:") : []),
];

/** Commit represented by a capture running in this checkout. */
export const currentHead = (repoDir = REPO): string =>
    execFileSync("git", ["rev-parse", "HEAD"], {cwd: repoDir, encoding: "utf8"}).trim();
