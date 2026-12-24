/**
 * Discover documentation pages that are ready for repository-level healing.
 *
 *   npm run docs:heal:repo
 *   npm run docs:heal:repo -- --all         # every ready page, stale or not
 *   npm run docs:heal:repo -- --github
 *   npm run docs:heal:repo -- --github library-basics/browsing-filtering
 *
 * Only pages with something changed under them are listed: a source file, the
 * walkthrough, the fixture, the renderer, a committed screenshot, or a string the page
 * quotes. Each costs a sandbox and a capture, and whether it looks different is known
 * only after that. A change the fingerprints cannot see (a helper under yaffo/lib that
 * no page declares) is caught by an occasional --all run. Naming a page always includes
 * it.
 */
import {appendFileSync, existsSync, readFileSync} from "fs";
import {join, resolve} from "path";
import {pathToFileURL} from "url";
import {parse as parseYaml} from "yaml";
import {detect} from "./detect";
import type {DetectionOptions, DetectionResult} from "./detect";
import {CONTENT_DIR} from "./paths";

interface PageSpec {
    walkthrough?: boolean;
}

interface DocumentationSpec {
    pages?: Record<string, PageSpec>;
}

export interface HealPageEntry {
    id: string;
    page: string;
}

export interface SkippedPage {
    page: string;
    issues: string[];
}

export interface HealRepoDiscovery {
    include: HealPageEntry[];
    skipped: SkippedPage[];
    /** Ready pages with nothing changed under them. */
    fresh: string[];
}

export interface HealRepoOptions {
    contentDir?: string;
    githubOutput?: string;
    /** Include pages with nothing changed under them. */
    all?: boolean;
    detect?: (options: DetectionOptions) => DetectionResult;
}

const split = (page: string): [string, string] => {
    const slash = page.indexOf("/");
    return slash === -1 ? [page, page] : [page.slice(0, slash), page.slice(slash + 1)];
};

const entryFor = (page: string): HealPageEntry => ({
    id: page.replace(/[^a-zA-Z0-9]+/g, "__"),
    page,
});

/** Pages with everything a matrix job needs to capture and heal them. */
export const discoverHealPages = (
    requested: string[] = [],
    options: HealRepoOptions = {}
): HealRepoDiscovery => {
    const contentDir = options.contentDir ?? CONTENT_DIR;
    const spec = parseYaml(readFileSync(join(contentDir, "spec.yaml"), "utf8")) as DocumentationSpec;
    const pages = spec.pages ?? {};
    const targets = requested.length ? [...new Set(requested)] : Object.keys(pages);
    const stale = requested.length || options.all
        ? null
        : new Set((options.detect ?? detect)({contentDir}).flagged.map(({page}) => page));
    const include: HealPageEntry[] = [];
    const fresh: string[] = [];
    const skipped: SkippedPage[] = [];

    for (const page of targets.sort()) {
        const issues: string[] = [];
        const pageSpec = pages[page];
        if (!pageSpec) issues.push("not declared in spec.yaml");
        else if (pageSpec.walkthrough === false) issues.push("walkthrough disabled by spec.yaml");

        const [area, name] = split(page);
        const pageDir = join(contentDir, area, name);
        if (!existsSync(join(pageDir, `${name}.ts`))) issues.push("missing walkthrough");
        if (!existsSync(join(pageDir, `${name}.lock.json`))) issues.push("missing lockfile");

        if (issues.length) skipped.push({page, issues});
        else if (stale && !stale.has(page)) fresh.push(page);
        else include.push(entryFor(page));
    }

    return {include, skipped, fresh};
};

export const main = (
    args: string[] = process.argv.slice(2),
    options: HealRepoOptions = {}
): number => {
    const emitGithub = args.includes("--github");
    const requested = args.filter((arg) => !arg.startsWith("--"));
    const discovery = discoverHealPages(requested, {...options, all: options.all ?? args.includes("--all")});
    const matrix = JSON.stringify({include: discovery.include});
    process.stdout.write(`${matrix}\n`);

    for (const skipped of discovery.skipped) {
        console.error(`Skipping ${skipped.page}: ${skipped.issues.join("; ")}`);
    }
    if (discovery.fresh.length) {
        console.error(`Nothing changed under ${discovery.fresh.length} page(s): ${discovery.fresh.join(", ")}`);
    }

    const githubOutput = options.githubOutput ?? process.env.GITHUB_OUTPUT;
    if (emitGithub && githubOutput) {
        appendFileSync(githubOutput, `matrix=${matrix}\n`);
        appendFileSync(githubOutput, `has_pages=${discovery.include.length > 0}\n`);
    }
    return 0;
};

export const runCli = (
    args: string[] = process.argv.slice(2),
    options: HealRepoOptions = {}
): void => {
    try {
        process.exitCode = main(args, options);
    } catch (error) {
        console.error(error);
        process.exitCode = 1;
    }
};

const isDirectRun = process.argv[1] !== undefined &&
    import.meta.url === pathToFileURL(resolve(process.argv[1])).href;

if (isDirectRun) runCli();
