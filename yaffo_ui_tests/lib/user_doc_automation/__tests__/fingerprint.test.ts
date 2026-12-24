import {afterEach, beforeEach, describe, expect, it} from "@jest/globals";
import {existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync} from "fs";
import {tmpdir} from "os";
import {dirname, join, resolve} from "path";
import {
    captureInputs,
    CLIENT_CATALOGUE,
    FIXTURE_CODE,
    FIXTURE_MEDIA,
    fingerprintCatalogue,
    fingerprintFile,
    HARNESS_CODE,
    normalizeCss,
    normalizePython,
    normalizeScript,
    normalizeTemplate,
    RENDERER_CODE,
    usedStrings,
} from "../fingerprint";

const REPO = resolve(process.cwd(), "..");
let repoDir: string;

const write = (path: string, contents: string): void => {
    mkdirSync(dirname(join(repoDir, path)), {recursive: true});
    writeFileSync(join(repoDir, path), contents, "utf8");
};

beforeEach(() => { repoDir = mkdtempSync(join(tmpdir(), "yaffo-fingerprint-")); });
afterEach(() => { rmSync(repoDir, {recursive: true, force: true}); });

describe("normalizePython", () => {
    it("ignores comments, blank lines, and moved imports", () => {
        const before = [
            "import os", "from yaffo.utils.dates import (", "    parse,  # used below", "    show,", ")", "",
            "def run():", "    # Old note", "    return parse(1)  # why", "",
        ].join("\n");
        const after = [
            "from yaffo.lib.dates import parse, show", "def run():", "    from os import path",
            "    return parse(1)",
        ].join("\n");
        expect(normalizePython(before)).toBe("def run():\n    return parse(1)");
        expect(normalizePython(after)).toBe(normalizePython(before));
    });

    it("keeps comment and import look-alikes inside strings", () => {
        const source = [
            'COLOR = "#fff"', "SQL = \"\"\"", "import this", "# not a comment", "\"\"\"",
            "ESCAPED = 'it\\'s # here'",
        ].join("\n");
        expect(normalizePython(source)).toBe(source);
    });

    it("keeps code that shares a line with an import, and indentation", () => {
        expect(normalizePython("import os; start()")).toBe("import os; start()");
        expect(normalizePython("if a:\n    b()\nc()")).not.toBe(normalizePython("if a:\n    b()\n    c()"));
        expect(normalizePython("important = 1")).toBe("important = 1");
    });
});

describe("other normalizers", () => {
    it("ignores script comments but not comment-like strings", () => {
        const url = 'const url = "http://x"; // where';
        expect(normalizeScript("a.js", url)).toBe('const url = "http://x";');
        expect(normalizeScript("a.js", "/* note */\nrun(1);")).toBe("run(1);");
        expect(normalizeScript("a.js", "run(1);")).not.toBe(normalizeScript("a.js", "run(2);"));
    });

    it("leaves a script that does not parse alone", () => {
        expect(normalizeScript("a.js", "const = ; // x")).toBe("const = ; // x");
    });

    it("ignores CSS and Jinja comments", () => {
        expect(normalizeCss('/* a */\n.x { content: "/* kept */"; }')).toBe('.x { content: "/* kept */"; }');
        expect(normalizeTemplate("{# a\n b #}\n<p>Hi</p>")).toBe("<p>Hi</p>");
    });
});

describe("client catalogue", () => {
    const catalogue = JSON.stringify({
        common: {save: "Save", cancel: "Cancel"},
        jobs: {count_one: "{{count}} job", count_other: "{{count}} jobs", errors: {disk: "Disk full"}},
    });

    it("finds literal, plural, and computed keys", () => {
        expect(usedStrings(catalogue, ["i18n.t('common:save')"])).toEqual([["common.save", "Save"]]);
        expect(usedStrings(catalogue, ["t('jobs:count', {count})"]).map(([key]) => key))
            .toEqual(["jobs.count_one", "jobs.count_other"]);
        expect(usedStrings(catalogue, ["t(`jobs:errors.${code}`)"])).toEqual([["jobs.errors.disk", "Disk full"]]);
    });

    it("changes only for a page that uses the string", () => {
        write(CLIENT_CATALOGUE, catalogue);
        write("save.js", "t('common:save')");
        write("jobs.js", "t('jobs:count')");
        const [save, jobs] = [["save.js"], ["jobs.js"]].map((files) => fingerprintCatalogue(repoDir, files));
        write(CLIENT_CATALOGUE, catalogue.replace('"Save"', '"Store"'));
        expect(fingerprintCatalogue(repoDir, ["save.js"])).not.toBe(save);
        expect(fingerprintCatalogue(repoDir, ["jobs.js"])).toBe(jobs);
    });
});

describe("files", () => {
    it("distinguishes a missing file, and hashes unknown types as they stand", () => {
        write("a.toml", "x = 1  # note");
        const before = fingerprintFile(repoDir, "a.toml");
        write("a.toml", "x = 1");
        expect(fingerprintFile(repoDir, "a.toml")).not.toBe(before);
        expect(fingerprintFile(repoDir, "gone.py")).toBeNull();
    });

    it("tracks the installed packages but not the rest of pyproject.toml", () => {
        const project = (dependency: string, line: number) =>
            `dependencies = [\n    "${dependency}",\n]\n[tool.ruff]\nline-length = ${line}\n`;
        const renderer = () => captureInputs("area/page", repoDir).renderer;
        write("pyproject.toml", project("flask[async]==3", 100));
        const before = renderer();
        write("pyproject.toml", project("flask[async]==3", 120));
        expect(renderer()).toBe(before);
        write("pyproject.toml", project("flask[async]==4", 120));
        expect(renderer()).not.toBe(before);
    });
});

describe("capture inputs in this repository", () => {
    // A renamed file would otherwise hash as missing forever and stop being watched.
    it("all exist", () => {
        expect([...FIXTURE_MEDIA, ...FIXTURE_CODE, ...RENDERER_CODE, ...HARNESS_CODE]
            .filter((path) => !existsSync(join(REPO, path)))).toEqual([]);
    });

    it("cover the files the workflow's fixture cache key hashes", () => {
        const workflow = readFileSync(join(REPO, ".github/workflows/documentation-auto-heal.yml"), "utf8");
        const key = /hashFiles\((.*?)\)/.exec(workflow)?.[1] ?? "";
        const hashed = [...key.matchAll(/'([^']+)'/g)].map((match) => match[1]);
        const watched = [...FIXTURE_MEDIA.map((path) => `${path}/**`), ...FIXTURE_CODE, ...RENDERER_CODE];
        // The key uses one wildcard form besides whole directories: `prefix*suffix`.
        const matches = (pattern: string, path: string) => {
            const [prefix, suffix] = pattern.split("*");
            return pattern === path || (!pattern.endsWith("/**") && suffix !== undefined &&
                path.startsWith(prefix) && path.endsWith(suffix));
        };
        expect(hashed.length).toBeGreaterThan(5);
        expect(hashed.filter((pattern) =>
            pattern !== "pyproject.toml" && !watched.some((path) => matches(pattern, path)))).toEqual([]);
        expect(watched.filter((path) => !hashed.some((pattern) => matches(pattern, path)))).toEqual([]);
    });
});
