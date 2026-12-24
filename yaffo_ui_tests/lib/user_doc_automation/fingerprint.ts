import {createHash} from "crypto";
import {existsSync, readdirSync, readFileSync, statSync} from "fs";
import {extname, join} from "path";
import ts from "typescript";
import {jsonStrings} from "./strings";

/**
 * Hashes of what a source file does rather than of its bytes, so an edited comment or a
 * moved module does not send a page through a sandbox and a capture.
 *
 * Every rule here errs towards "changed". A file type without a rule, or one that does
 * not parse, is hashed as it stands.
 */

const digest = (contents: string | Buffer): string => createHash("sha256").update(contents).digest("hex");

/** Drop trailing whitespace and blank lines, which removing a comment leaves behind. */
const tidy = (source: string): string =>
    source.split("\n").map((line) => line.trimEnd()).filter(Boolean).join("\n");

/**
 * Python without comments and import statements. Strings are copied verbatim, so a `#`
 * or an `import` inside SQL or a prompt still counts. Imports are left out because
 * moving a module rewrites them in every file that uses it.
 */
export const normalizePython = (source: string): string => {
    const statements: string[] = [];
    let statement = "";
    let depth = 0;
    const finish = (): void => {
        const isImport = /^\s*(?:from\s+\S+\s+import\b|import\s)/.test(statement) && !statement.includes(";");
        if (statement.trim() && !isImport) statements.push(statement.trimEnd());
        statement = "";
    };
    for (let i = 0; i < source.length;) {
        const char = source[i];
        if (char === "#") {
            while (i < source.length && source[i] !== "\n") i++;
            continue;
        }
        if (char === "\"" || char === "'") {
            const quote = source.startsWith(char.repeat(3), i) ? char.repeat(3) : char;
            const start = i;
            i += quote.length;
            while (i < source.length && !source.startsWith(quote, i)) {
                // A one-line string that never closes is not a string this understands.
                if (quote.length === 1 && source[i] === "\n") break;
                i += source[i] === "\\" ? 2 : 1;
            }
            if (source.startsWith(quote, i)) i += quote.length;
            statement += source.slice(start, i);
            continue;
        }
        if ("([{".includes(char)) depth++;
        if (")]}".includes(char)) depth = Math.max(0, depth - 1);
        if (char === "\n" && depth === 0 && !statement.endsWith("\\")) finish();
        else statement += char;
        i++;
    }
    finish();
    return statements.join("\n");
};

/** JavaScript or TypeScript reprinted by the compiler without comments. */
export const normalizeScript = (path: string, source: string): string => {
    const file = ts.createSourceFile(path, source, ts.ScriptTarget.Latest, false);
    const {parseDiagnostics} = file as unknown as {parseDiagnostics?: unknown[]};
    if (parseDiagnostics?.length) return source;
    return ts.createPrinter({removeComments: true}).printFile(file).trimEnd();
};

/** CSS without comments; quoted strings are matched first so they survive. */
export const normalizeCss = (source: string): string =>
    tidy(source.replace(/("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')|\/\*[\s\S]*?\*\//g, (_, quoted) => quoted ?? ""));

/** A template without Jinja comments, which never reach the browser. */
export const normalizeTemplate = (source: string): string => tidy(source.replace(/\{#[\s\S]*?#\}/g, ""));

/** Printing a script is the slow rule, and most pages share most scripts. */
const scripts = new Map<string, string>();

const normalize = (path: string, source: string): string => {
    switch (extname(path)) {
        case ".py": return normalizePython(source);
        case ".css": return normalizeCss(source);
        case ".html": return normalizeTemplate(source);
        case ".js":
        case ".ts": {
            if (path.includes("/vendor/")) return source;
            const key = `${extname(path)}:${digest(source)}`;
            if (!scripts.has(key)) scripts.set(key, normalizeScript(path, source));
            return scripts.get(key) as string;
        }
        default: return source;
    }
};

export const fingerprintFile = (repoDir: string, path: string): string | null => {
    const absolute = join(repoDir, path);
    return existsSync(absolute) ? digest(normalize(path, readFileSync(absolute, "utf8"))) : null;
};

/** The client catalogue. Every page loads it, and each uses a small part of it. */
export const CLIENT_CATALOGUE = "yaffo/web/static/locales/en.json";

/**
 * The client strings some sources can show, as `[key, text]`.
 *
 * Code names a string as `namespace:dotted.key`, sometimes building the end of it
 * (`` `assistant:errors.${code}` ``, or a prefix held in a variable) and leaving plural
 * suffixes to i18next. So whatever follows a namespace is read as a prefix.
 */
export const usedStrings = (catalogue: string, sources: string[]): Array<[string, string]> => {
    const strings = [...jsonStrings(catalogue)];
    const namespaces = [...new Set(strings.map(([key]) => key.split(".")[0]))];
    if (!namespaces.length) return [];
    const named = new RegExp(`\\b(${namespaces.join("|")}):([\\w.-]*)`, "g");
    const prefixes = new Set(sources.flatMap((source) =>
        [...source.matchAll(named)].map((match) => `${match[1]}.${match[2]}`)));
    return strings
        .filter(([key]) => [...prefixes].some((prefix) => key.startsWith(prefix)))
        .sort(([a], [b]) => (a < b ? -1 : 1));
};

/** The catalogue as one page sees it: only the strings its scripts and templates name. */
export const fingerprintCatalogue = (repoDir: string, dependencies: string[]): string | null => {
    const absolute = join(repoDir, CLIENT_CATALOGUE);
    if (!existsSync(absolute)) return null;
    const sources = dependencies
        .filter((path) => [".js", ".html"].includes(extname(path)) && existsSync(join(repoDir, path)))
        .map((path) => readFileSync(join(repoDir, path), "utf8"));
    return digest(JSON.stringify(usedStrings(readFileSync(absolute, "utf8"), sources)));
};

const UI_TESTS = "yaffo_ui_tests";
const AUTOMATION = `${UI_TESTS}/lib/user_doc_automation`;

/** Media the fixture is built from. Hashed as bytes, once per process. */
export const FIXTURE_MEDIA = [`${UI_TESTS}/test_data/bennett`, `${UI_TESTS}/test_data/obama`];
/** Code that decides what the fixture holds. Keep in step with the workflow's seed key. */
export const FIXTURE_CODE = [
    `${UI_TESTS}/scripts/seed_database.py`,
    `${UI_TESTS}/scripts/seed_flickr_service.py`,
    `${UI_TESTS}/scripts/seed_flickr_sync.py`,
    `${UI_TESTS}/scripts/seed_peer_database.py`,
    `${UI_TESTS}/lib/services/isolated_runner.ts`,
    "yaffo/lib/indexing/index_photos.py",
    "yaffo/lib/indexing/index_video.py",
    "yaffo/lib/faces/face_analysis.py",
    "yaffo/lib/labeling/image_classifier.py",
    "yaffo/install/download_assets.py",
    "yaffo/lib/db/models.py",
];
/** The packages the docs image installs, without the rest of pyproject.toml. */
const pythonDependencies = (repoDir: string): string | null => {
    const path = join(repoDir, "pyproject.toml");
    if (!existsSync(path)) return null;
    const source = readFileSync(path, "utf8");
    return digest(/^dependencies\s*=\s*\[[\s\S]*?^\]/m.exec(source)?.[0] ?? source);
};
/** What draws the page: the image, whose base is pinned to the Playwright version. */
export const RENDERER_CODE = [`${UI_TESTS}/docker/docs-capture/Dockerfile`];
/** What drives the browser and frames, settles, and encodes a shot. */
export const HARNESS_CODE = [
    ...["runner", "capture_worker", "settle", "framing", "layout", "encode", "media_lookup", "side_effects"]
        .map((name) => `${AUTOMATION}/${name}.ts`),
    `${UI_TESTS}/user_doc_automation/_support/index.ts`,
    `${UI_TESTS}/user_doc_automation/_support/doc-fixtures.ts`,
    `${UI_TESTS}/user_doc_automation/_support/sharing-fixtures.ts`,
];

const filesUnder = (directory: string): string[] => readdirSync(directory, {withFileTypes: true})
    .flatMap((entry) => entry.isDirectory()
        ? filesUnder(join(directory, entry.name)) : [join(directory, entry.name)])
    .sort();

const media = new Map<string, string | null>();
const fingerprintMedia = (repoDir: string, path: string): string | null => {
    const absolute = join(repoDir, path);
    if (!media.has(absolute)) {
        media.set(absolute, existsSync(absolute) && statSync(absolute).isDirectory()
            ? digest(filesUnder(absolute)
                .filter((file) => !file.endsWith(".DS_Store"))
                .map((file) => `${file.slice(absolute.length)} ${digest(readFileSync(file))}`).join("\n"))
            : null);
    }
    return media.get(absolute) as string | null;
};

const combine = (entries: Array<[string, string | null]>): string =>
    digest(entries.map(([path, hash]) => `${path} ${hash}`).join("\n"));

/**
 * What a page's shots depend on besides the app's own source: its walkthrough, the
 * fixture it photographs, the image that renders it, and the code that captures it.
 */
export const captureInputs = (page: string, repoDir: string): Record<string, string | null> => {
    const files = (paths: string[]): Array<[string, string | null]> =>
        paths.map((path) => [path, fingerprintFile(repoDir, path)]);
    const name = page.slice(page.indexOf("/") + 1);
    return {
        walkthrough: fingerprintFile(repoDir, `${UI_TESTS}/user_doc_automation/${page}/${name}.ts`),
        fixture: combine([
            ...FIXTURE_MEDIA.map((path): [string, string | null] => [path, fingerprintMedia(repoDir, path)]),
            ...files(FIXTURE_CODE),
        ]),
        renderer: combine([...files(RENDERER_CODE), ["python dependencies", pythonDependencies(repoDir)]]),
        harness: combine(files(HARNESS_CODE)),
    };
};
