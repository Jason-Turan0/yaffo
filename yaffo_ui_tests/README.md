# Yaffo UI Test Framework

AI-augmented UI testing framework using Playwright + MCP (Model Context Protocol) with self-healing capabilities.

## Architecture Overview

```
┌──────────────────────────────────────────────────────────────────────────────┐
│                            TEST WORKFLOW                                     │
│                                                                              │
│  ┌──────────────┐    ┌──────────────┐    ┌──────────────┐    ┌────────────┐  │
│  │   DEFINE     │───▶│   GENERATE   │───▶│   EXECUTE    │───▶│   HEAL     │  │
│  │  (specs/)    │    │(generated_   │    │ (playwright) │    │  (triage   │  │
│  │              │    │  tests/)     │    │              │    │   + fix)   │  │
│  └──────────────┘    └──────────────┘    └──────────────┘    └────────────┘  │
│                                                                              │
│  Human writes        AI generates        Deterministic       AI triages      │
│  high-level specs    Playwright code     test execution      then fixes      │
└──────────────────────────────────────────────────────────────────────────────┘
```

### Layer 1: Test Definition (specs/)

High-level, human-readable test specifications in YAML format. These describe **what** to test, not **how**.

```yaml
# specs/face_assignment.yaml
feature: face_assignment
description: User is shown all the faces that have not been assigned to people
tags:
  - smoke
  - core
context:
  - tag: face_assignment-template
    path: web/templates/faces/index.html
    description: Main template for face assignment
data:
  - Faces 1,11,13,18,26,37,41 belong to person Obama
scenarios:
  - name: face_assignment_can_be_done
    goal: Should be able to assign faces to people
    priority: high
    steps:
      - Create a person named 'Obama' if needed
      - Select Obama from the 'Assign to Person' dropdown
      - Click on face 1
      - Click the Assign Selected button
    verify:
      - Face 1 is removed from the view
      - Success message is displayed
    cleanup:
      - Delete person Obama
```

### Layer 2: Code Generation (generated_tests/)

AI-generated Playwright test scripts. Created from specs using an LLM with MCP tool access (filesystem + Playwright browser).

- Each feature gets its own directory under `generated_tests/{feature}/`
- Generated `.spec.ts` files and a `{feature}.json` metadata file
- A `memories/` subdirectory stores investigation notes from the AI
- Test result history tracked in `{feature}.history.json`

See [Generated Tests](./lib/test_generator/README.md) for more details.

### Layer 3: Execution (Playwright)

Standard Playwright test execution via `@playwright/test`:
- Chromium browser (headless by default)
- Screenshot on failure, video retained on failure
- HTML + JSON reporters
- Configurable base URL and isolated Flask server

### Layer 4: Failure Analysis & Self-Healing (lib/)

When tests fail, the auto-healer runs a **two-phase** process using a single model session:

```
┌─────────────────────────────────────────────────────────────────┐
│              PHASE 1: TRIAGE (Classification)                   │
│                                                                 │
│  AI investigates using filesystem + Playwright browser tools,   │
│  then classifies the failure:                                   │
│                                                                 │
│  ┌───────────────────────────────────────────────────────┐      │
│  │  test_code_defect                                     │      │
│  │  • Wrong selectors, logic errors, missing waits       │      │
│  │  • Action: proceed to Phase 2 (fix)                   │      │
│  └───────────────────────────────────────────────────────┘      │
│  ┌───────────────────────────────────────────────────────┐      │
│  │  application_regression                               │      │
│  │  • The test is correct, the app has a real bug        │      │
│  │  • Action: record failure, exit with error code       │      │
│  └───────────────────────────────────────────────────────┘      │
│  ┌───────────────────────────────────────────────────────┐      │
│  │  environment_instability                              │      │
│  │  • Flaky infra, missing test data, timing issues      │      │
│  │  • Action: record failure, exit with error code│      │      │
│  └───────────────────────────────────────────────────────┘      │
│                                                                 │
├─────────────────────────────────────────────────────────────────┤
│              PHASE 2: FIX (same model session)                  │
│                                                                 │
│  The model retains all investigation context from triage and    │
│  generates corrected test code. Both phases share a single      │
│  iteration budget (max 50 API calls).                           │
└─────────────────────────────────────────────────────────────────┘
```

Test run history (last 5 results per feature) is recorded in `{feature}.history.json` and provided to the model for trend analysis.

## Folder Structure

```
yaffo_ui_tests/
├── README.md
├── package.json
├── playwright.config.ts
├── tsconfig.json
├── jest.config.js
├── .env / .env.example
│
├── specs/                           # Human-written YAML test specs
├── generated_tests/                 # AI-generated Playwright tests
│   ├── {SPEC}/
│   │   ├── face-assignment.spec.ts
│   │   ├── {SPEC}.json     # Generation metadata
│   │   ├── {SPEC}.history.json  # Test run history
│   │   ├── face-assignment.triage_analysis.json  # Failure triage, one per spec file
│   │   └── memories/               # AI investigation notes
├── lib/                             # Framework library code
│   ├── test_generator/
│   │   ├── index.ts                 # CLI entry: generate tests from specs
│   │   └── prompt/                  # Generation prompt builder
│   ├── model_clients/               # Implementations for AI Model Clients
│   ├── tool_providers/              # Implementation for ToolProviders 
│   ├── services/                    #
│   └── __tests__/                        # Unit tests (Jest)
├── docker/
│   └── mcp-filesystem/              # Dockerized MCP filesystem server
├── test_data/                       # Test data for creating isolated test environemtn
└── .playwright/                     # Playwright browser cache
```

## Installation

### Prerequisites

- Node.js 18+
- Yaffo application source code (expected at `../../yaffo` relative to this directory)
- An API key for the model provider you use: Anthropic (default), Google (Gemini), OpenAI (GPT), DeepSeek, Moonshot AI (Kimi), or xAI (Grok)
- Docker — required by `npm run generate`, optional elsewhere. See [Docker](#docker) below.

### Setup

```bash
cd yaffo_ui_tests

# Install dependencies
npm install

# Install Playwright browsers
npx playwright install

# Set up environment variables
cp .env.example .env
# Edit .env with your API keys
```

## Usage

### 1. Define a Test Spec

Create a YAML file in `specs/`:

```yaml
feature: my_feature
description: Brief description of what this tests
tags:
  - smoke

context:
  - tag: my-template
    path: web/templates/my_feature/index.html
    description: Main template for this feature

data:
  - Any test data hints for the AI

scenarios:
  - name: scenario_name
    goal: What this scenario verifies
    priority: high
    steps:
      - Step 1 in natural language
      - Step 2 in natural language
    verify:
      - Expected outcome 1
      - Expected outcome 2
    cleanup:
      - Cleanup step (optional)
```

### 2. Generate Playwright Tests

```bash
# Generate tests from a spec (uses claude-sonnet-5 by default)
npm run generate specs/my_feature.yaml

# Generate and run tests in an isolated environment
npm run generate:test specs/my_feature.yaml

# Generate with a specific model
npm run generate:test -- specs/my_feature.yaml -m gemini-2.5-pro

# Generate with Gemini shortcut
npm run generate:test:gemini specs/my_feature.yaml
```

### 3. Run Tests

For a manual local run, use the interactive launcher:

```bash
npm run test:local
```

Choose a suite by number, then choose a headed browser (default), headless run,
or Playwright UI. The launcher starts a disposable standard environment for
most suites and two paired-capable instances for sharing. It keeps the app
running while Playwright UI is open, then stops the app and removes its test
data when Playwright exits or you press Ctrl+C. Enter `q` at either menu to quit.
Sharing scenarios depend on earlier scenarios: run the complete sharing suite
in order in UI mode.

Playwright uses the same primary seed content as documentation capture: the Bennett
photos and beach video, "Maya's Big Game" album, example page drafts and Flickr
service, plus duplicate samples outside the indexed library. Synthetic test videos
are not copied into the sandbox.

Build the seed cache once with `npm run seed:build`, or pass `--fresh` to seed
new data. Reports are written to `reports/local__<suite>/`.

```bash
npm run test:local -- --port 5202
npm run test:local -- --fresh
# Skip the menus when you already know what to run:
npm run test:local -- --suite sharing --mode ui
npm run test:local -- --suite photo_details --mode headless
npm run test:local -- --help
```

```bash
# Start the seeded isolated app manually
npm run isolatedEnvironment:start

# Start it with the public-demo boundary (instance A uses the source role)
npm run isolatedEnvironment:start -- --demo

# Start two demo instances (A is source, B is receiver)
npm run isolatedEnvironment:start:sharing -- --demo

# Run all generated tests (against an already-running environment)
npm test

# Run in headed mode (see browser)
npm run test:headed

# Run with Playwright UI mode
npm run test:ui

# Run unit tests
npm run test:unit
```

#### Per-spec runs with the seed cache

CI runs each spec file in its own isolated environment restored from a **seed
cache** — the seeded data dir (indexing, faces, labels, models) built once and
reused, so the expensive pipeline runs only when its inputs change. You can run
the same way locally:

```bash
# Build the seed cache once (real indexing/labeling; seeds A + B). Re-run only
# after changing fixtures, the seed script, or indexing/model code.
npm run seed:build

# Run one spec against its own environment restored from the cache. The project
# (chromium/sharing) and whether a peer is needed are derived from the path.
npm run test:spec -- generated_tests/albums/albums.spec.ts
npm run test:spec -- generated_tests/sharing/sharing.spec.ts

# Skip the cache and seed inline instead (no seed:build needed):
npm run test:spec -- generated_tests/albums/albums.spec.ts --fresh
```

`test:spec` starts the environment, runs the single spec, and tears it down.
Its report lands in `reports/<spec-id>/` (e.g. `reports/albums__albums/`), the
same per-spec layout CI uploads.

Sync-provider specs automatically start local OneDrive, Immich, and Flickr
fixtures; provider API calls from both Flask and the task-queue host use their
local origins. To replace or add origin mappings for a run, pass a JSON object
whose keys are the provider's real origins and whose values are reachable
`http://` or `https://` URLs:

```bash
npm run test:spec -- generated_tests/sync_automations/sync_automations.spec.ts \
  --sync-origin-overrides '{"https://graph.microsoft.com":"http://127.0.0.1:5098"}'
```

### 4. Self-Heal Failing Tests

```bash
# Auto-heal a feature: runs every generated test for the spec, heals failures
npm run test:heal specs/face_assignment.yaml

# With custom port for isolated server
npm run test:heal -- specs/my_feature.yaml -p 5002

# Reuse the seed cache instead of seeding inline (run `npm run seed:build` first)
npm run test:heal -- specs/my_feature.yaml --preseeded
```

The healer will:
1. Start an isolated Flask environment (two instances for a `sharing` spec)
2. Run the test to capture failures
3. **Triage** the failure (classify root cause using tools)
4. **Fix** if it's a test code defect (reusing investigation context)
5. Validate the fix (type check + re-run)

## Configuration

### Environment Variables

Create a `.env` file (see `.env.example`):

```bash
# Required for Claude models
ANTHROPIC_API_KEY=sk-ant-...

# Required for Gemini models
GOOGLE_GENERATIVE_AI_API_KEY=...

# Required for GPT models
OPENAI_API_KEY=sk-...

# Required for DeepSeek models
DEEPSEEK_API_KEY=sk-...

# Required for Kimi models (Moonshot AI)
MOONSHOT_API_KEY=sk-...

# Required for Grok models (xAI)
XAI_API_KEY=xai-...

# Model alias generation and healing use when no --model flag is given
# (any alias from the Supported Models table; default: claude-sonnet-5)
MODEL_ALIAS=claude-sonnet-5

# Model-turn budget per test file for auto-heal (default: 50); also
# settable per run with --max-iterations
HEAL_MAX_ITERATIONS=50

# Application base URL (default: http://127.0.0.1:5001)
BASE_URL=http://127.0.0.1:5001
```

### Playwright Configuration

See `playwright.config.ts`:
- Test directory: `./generated_tests`
- Browser: Chromium only
- Timeout: 5 seconds per test
- Screenshot on failure, video retained on failure
- HTML + JSON reporters
- Auto-starts Flask server if `BASE_URL` is not set

## CLI Commands

| Command | Description |
|---------|-------------|
| `npm run generate <spec>` | Generate Playwright test from YAML spec |
| `npm run generate:test <spec>` | Generate + run in isolated environment |
| `npm run generate:test:gemini <spec>` | Generate with Gemini 2.5 Pro |
| `npm test` | Run all generated tests |
| `npm run test:unit` | Run Jest unit tests |
| `npm run test:ui` | Run tests with Playwright UI |
| `npm run test:headed` | Run tests in headed browser |
| `npm run seed:build` | Build the seed cache (seeds A + B once) for `--preseeded` runs |
| `npm run test:spec -- <spec>` | Run one spec in its own cache-restored environment |
| `npm run test:spec -- <spec> --sync-origin-overrides '<json>'` | Override/add provider origin mappings for Flask and task-queue requests |
| `npm run validate:specs` | Verify all `specs/*.yaml` are valid YAML |
| `npm run test:sandboxed [-- <directory-or-spec> ...]` | Run generated-test directories concurrently, each against a disposable copy of the seed sandbox |
| `npm run isolatedEnvironment:start [-- --demo]` | Start a seeded isolated app, optionally in source demo mode |
| `npm run isolatedEnvironment:start:sharing [-- --demo]` | Start isolated A/B apps, optionally as source/receiver demos |
| `npm run test:heal <spec> [--preseeded]` | Auto-heal a feature's failing tests (YAML spec path) |
| `npm run logs` | Browse AI model API logs |
| `npm run typecheck` | TypeScript type check |
| `npm run docker:build:mcp-filesystem` | Build MCP filesystem Docker image |

## Continuous integration

Two workflows drive CI (`.github/workflows/`):

**`playwright.yml`** — one environment per spec file:

1. `validate-specs` — every `specs/*.yaml` parses (`npm run validate:specs`).
2. `list-specs` — enumerates spec files into a fan-out matrix (`scripts/list_specs.ts`)
   and computes the seed cache key.
3. `seed-cache` — builds the seed once (real indexing/faces/labels for A + B) and
   stores it via `actions/cache`, keyed on the fixtures + seed script + indexing /
   model code. It only rebuilds when those inputs change.
4. `playwright` — a matrix job **per spec file**: restores the seed cache, starts
   that spec's own isolated environment (`--preseeded`, plus `--peer` for sharing
   specs), and runs just that spec with the derived project. Each leg uploads its
   report as `playwright-reports-<spec-id>`.

Because every spec gets a fresh, isolated instance, cross-file state interference
is impossible and the core specs run in parallel across jobs.

**`playwright-auto-heal.yml`** — fans out the same way. On a failed Playwright
run it downloads the per-spec reports, builds a matrix of only the **failed**
specs (`scripts/failed_spec_matrix.ts`), heals each one in its own cache-restored
environment (`heal_test.ts --preseeded`), then collects the per-spec patches into
a single pull request.

Each heal writes a machine-readable assessment (`heal_test.ts --assessment-out`)
with its classification (`test_code_defect` / `application_regression` /
`environment_instability`), which is published to the job summary, summarized in
the PR body, and — for `application_regression` (a real app bug, no fix) — filed
as a GitHub issue. Because artifacts expire (90-day max), each run's assessments
are also archived permanently as an asset on a rolling `auto-heal-history`
prerelease.

The seed cache path is pinned with `YAFFO_SEED_CACHE_ROOT` so the build and
restore jobs agree on the absolute location — required because the seeded
database stores absolute media paths (see `seedCacheDir` in
`lib/services/isolated_runner.ts`). Run the local fan-out with `npm run
seed:build` followed by `npm run test:sandboxed`. It groups specs by their
containing directory, gives each directory a disposable copy of the cached
database/media tree, and cleans that copy after the directory finishes. Set
`TEST_SANDBOX_CONCURRENCY` to change the number of simultaneous directories
(default `5`), or pass one or more directories/specs after `--` to run a subset.
The runner searches for free port pairs starting at 5002, skipping occupied
ports automatically. Sharing suites also check the corresponding peer transport
ports. To change where the search starts, set `TEST_SANDBOX_BASE_PORT` or pass
`--base-port <port>` after `--`.

#### Troubleshooting local failures

`npm test` expects an app already running on port 5002. For a reproducible
failure, use a disposable copy of the seed cache instead:

```bash
npm run test:spec -- generated_tests/sharing/sharing.spec.ts --port 5202
# Reduce simultaneous app/browser instances when investigating connection failures.
TEST_SANDBOX_CONCURRENCY=1 npm run test:sandboxed -- --base-port 5202
```

The sharing command starts both instances and selects the sharing project.
Run its complete spec: the scenarios depend on pairing, grants, and downloads
created by earlier scenarios. A missing `Maya's Big Game` can mean the tests are
using a modified or different library; inspect the failure's `error-context.md`
before changing the locator. If the cache itself is stale, rebuild it with
`npm run seed:build` before rerunning.

Reports live under `reports/<suite>/`: `html/` contains the browsable report,
`results/test-results.json` contains test errors, and `artifacts/` contains
failure screenshots, videos, and page snapshots. Inspect the first error as
well as cleanup errors, which can obscure the original failure after a timeout.
Helpers used by locale tests should locate controls by stable structure when
their visible text changes with the locale.

## Spec File Format

### Full Schema

```yaml
feature: string              # Unique feature identifier (required)
description: string          # Human-readable description (required)
tags:                        # Optional tags for filtering
  - smoke
  - regression

context:                     # Source code context hints for the AI
  - tag: string              # Reference tag name
    path: string             # Template/source file path (path or attribute required)
    attribute: string        # HTML attribute to search for
    description: string      # What this context provides

preconditions:               # Optional setup requirements
  - condition 1

data:                        # Optional test data hints
  - Faces 1,11,13 belong to person Obama

scenarios:
  - name: string             # Unique scenario name (required)
    goal: string             # What this scenario verifies (required)
    priority: high|medium|low  # Default: medium

    steps:                   # Natural language steps (required)
      - Navigate to page
      - Click element
      - Enter text

    verify:                  # Expected outcomes (required)
      - Element is visible
      - Success message shown

    cleanup:                 # Optional teardown steps
      - Delete created data
```

## Supported Models

| Provider | Model | Alias |
|----------|-------|-------|
| Anthropic | Claude Opus 5 | `claude-opus-5` |
| Anthropic | Claude Sonnet 5 | `claude-sonnet-5` |
| Anthropic | Claude Haiku 4.5 | `claude-haiku-4-5` |
| Google | Gemini 2.0 Flash | `gemini-2.0-flash` |
| Google | Gemini 2.5 Flash | `gemini-2.5-flash` |
| Google | Gemini 2.5 Pro | `gemini-2.5-pro` |
| OpenAI | GPT-5.6 Sol | `gpt-5.6-sol` |
| OpenAI | GPT-5.6 Terra | `gpt-5.6-terra` |
| OpenAI | GPT-5.6 Luna | `gpt-5.6-luna` |
| DeepSeek | DeepSeek V4 Pro | `deepseek-v4-pro` |
| DeepSeek | DeepSeek V4 Flash | `deepseek-v4-flash` |
| Moonshot AI | Kimi K3 | `kimi-k3` |
| xAI | Grok 4.5 | `grok-4.5` |
| xAI | Grok 4.3 | `grok-4.3` |

Anthropic models support native structured output and prompt caching. Generation defaults to `claude-sonnet-5`, healing uses `claude-sonnet-5`.

## Docker

Docker does two jobs here: it confines the parts of this harness that hand filesystem
access to a model, and it pins the whole documentation environment (the Yaffo sandbox
and the browser) so a guide image does not depend on which machine captured it.

### What needs it

| Uses Docker | Why |
|---|---|
| `npm run generate` | Passes `useDocker: true`, so the MCP filesystem server the model reads source through runs in a container with the repo mounted **read-only** and `--network none` |
| `npm run test:heal` | No. Runs the filesystem server directly via `npx` |
| `npm run docs:sandbox:build` / `docs:sandbox:start` | Builds the docs fixture and serves the app from the pinned image |
| `npm run docs:capture:docker` | Runs the browser in the same image, against that app container |
| `npm run docs:capture` | No. Captures on the host — fine locally, but see the drift below |

Everything except `generate`, the `docs:sandbox:*` scripts, and `docs:capture:docker`
works without Docker installed.

### Why the docs environment is containerized when the Playwright suite is not

The test suite confines generated specs with `sandbox-exec` (macOS) or `bwrap` (Linux),
which is cheaper and enough for *safety*. Docs capture has a second requirement the
tests do not: its output is a committed image, compared per-pixel on the next run, so it
has to be reproducible.

macOS and Linux disagree on font metrics. That changes line wrapping, which moves
layout. Measured on `library-basics/browsing-filtering` against the same sandbox:

| | `gallery-home` | `gallery-filter-sidebar` |
|---|---|---|
| container, run A vs run B | **0 px differ** | **0 px differ** |
| container vs macOS host | 1392×**777** vs 1392×**782** | 312×**1326** vs 312×**1359** |

Two container runs are byte-identical. The same page captured on the host is a
different size, so every CI run would report every shot as reframed and the comparison
would be noise. The container pins the whole rendering stack — Chromium build, fonts,
freetype — so the two agree.

Pinning only the browser is not enough, though. The app decides what the browser
draws, and a macOS app differs from CI's Linux one in thumbnail pixels (Pillow and
libwebp builds), face boxes and label scores (ONNX Runtime kernels), video poster
frames (the ffmpeg build the seed downloads), and fixture paths (`/private/tmp` on
macOS). So the fixture is built, and the app served, from the same image the browser
runs in, everywhere.

Everything runs as `linux/amd64`, CI's architecture, even on Apple Silicon: Skia and
ONNX Runtime take different SIMD paths per architecture. Without Rosetta in the Docker
VM that means QEMU emulation, so the fixture build and captures are noticeably slower
locally. `DOCS_DOCKER_PLATFORM=linux/arm64` runs natively for a quick look, but those
captures are not comparable with CI's and should not be promoted.

Encoding and comparison stay on the host either way: they use Pillow and NumPy from the
project virtualenv, which is not in the Playwright image and should not be.

### Install

**macOS** — [Docker Desktop](https://www.docker.com/products/docker-desktop/), or
[Rancher Desktop](https://rancherdesktop.io/) with the container engine set to
**dockerd (moby)** rather than containerd. Either way the daemon has to be *running*,
not merely installed:

```bash
docker info
```

A `Cannot connect to the Docker daemon` or `dial unix /var/run/docker.sock` error means
the desktop app is not started.

**Linux** — Docker Engine from your distribution, plus your user in the `docker` group so
the harness can talk to the socket without `sudo`:

```bash
sudo usermod -aG docker "$USER"    # log out and back in for this to take effect
```

### Build the images

Both are local and have to be built once:

```bash
npm run docker:build:mcp-filesystem
npm run docker:build:docs-capture
```

`yaffo-mcp-filesystem` is `node:22-slim` with `@modelcontextprotocol/server-filesystem`
pinned, running as a non-root user. Rebuild it if that pin changes.

`yaffo-docs-capture` is the official Playwright image with Python 3.13 (from `uv`),
Yaffo's dependencies from `pyproject.toml`, and this project's `node_modules` installed
inside it. It is pinned to the `@playwright/test` version in `package.json` — **bump
both together**, or the browser in the image stops matching the one the harness
expects. Rebuild it after changing a Python or npm dependency; source changes need no
rebuild, because the repo is mounted read-only at run time. `node_modules` and the
venv are built into the image rather than mounted because the host's are compiled for
darwin and will not execute on Linux; runs mask the mounted `node_modules` with an
anonymous volume and point the runner at `/opt/venv` with `YAFFO_VENV`.

Verify:

```bash
docker image inspect yaffo-mcp-filesystem:latest yaffo-docs-capture:latest --format '{{.Id}}'
```

### Running a containerized capture

Build the fixture once, then serve it. Both run in the docs image:

```bash
npm run docs:sandbox:build     # slow, especially emulated; reused until rebuilt
npm run docs:sandbox:start     # Ctrl-C stops it; add -- --detach to background it
```

For sharing documentation, build and start both installations:

```bash
npm run docs:sandbox:stop
npm run docs:sandbox:build -- --peer
npm run docs:sandbox:start -- --peer --detach
```

The primary is at `http://127.0.0.1:5002`; the peer is at
`http://127.0.0.1:5003`. Both run inside `yaffo-docs-app`, with separate databases,
workers, and P2P ports. From the capture container, the peer is
`http://yaffo-docs-app:5003`. Pair the devices through the Sharing UI; they start
unpaired. The peer data lives at `/tmp/yaffo-docs/peer` inside the existing data
volume. Sandbox device keys persist there and in the primary directory, so pairing
survives a stop/start; rebuilding replaces the fixture and resets pairing.
`docs:sandbox:stop` stops both instances. Starting with `--peer` requires a fixture
built with `--peer`; stop an already-running single-instance sandbox before switching.

```bash
npm run docs:capture:docker
npm run docs:capture:docker -- --promote library-basics/browsing-filtering
```

The app container (`yaffo-docs-app`) and each capture container join a private Docker
network, `yaffo-docs`, and the capture reaches the app by name. The app is also
published on `127.0.0.1:5002` for the host's own tools: the healer's and generator's
browser, `curl`, and your own browser. Nothing binds beyond loopback on the host.

The fixture lives in Docker volumes (`yaffo-docs-data`, `yaffo-docs-assets`) mounted at
`/tmp/yaffo-docs` and `/tmp/yaffo-assets` inside the container, so paths the guide shows
are the same on every machine. Named volumes rather than bind mounts, because SQLite in
WAL mode over a macOS bind mount is slow and its locking unreliable. CI sets
`DOCS_DATA_MOUNT` and `DOCS_ASSET_MOUNT` to host paths instead, so `actions/cache` can
save the built fixture. A `--docker` capture refuses to run unless `yaffo-docs-app` is
up: a host sandbox would bring back every difference the container removes.

Generation takes the same flag. It shells out to the capture above, so `--docker` makes
the walkthrough it just wrote get verified *and* promoted from the same environment CI
uses — otherwise the first CI run reframes every shot the generator produced:

```bash
npm run docs:generate -- --docker library-basics/photo-details
```

`docs:heal` needs no flag: it reads the staging a prior capture produced rather than
capturing itself.

Both containers get the repo mounted **read-only**. The capture container has exactly
one writable hole, at `.doc-staging/captures`. Walkthroughs are model-generated code
and staging is the only place they have any business writing; images are promoted into
`docs/guide/` by the host, after they have been compared. The app container writes only
to its data and asset volumes. Neither gets a provider key, and the capture's
environment is an allowlist (see `lib/user_doc_automation/env.ts`) that deliberately
carries no `DOCKER_HOST` — the daemon socket is root on the host, and handing it to
generated code would make the container pointless. The app uses keyring's null
backend: the container has no OS keychain. With a peer, sandbox device keys are
stored only in the fixture data directories.

`npm run isolatedEnvironment:start:docs` still serves a host-built fixture on
`127.0.0.1:5002` for quick host-side work with `npm run docs:capture`. Never promote
from it.

### How the filesystem container is run

Worth knowing when debugging a path the model claims it cannot read. Each allowed
directory is mounted at `/data/0`, `/data/1`, … in the order given, and the client
translates paths in both directions, so the model sees container paths while the harness
works in host paths.

```
docker run --rm -i --network none -v <hostDir>:/data/0:ro … yaffo-mcp-filesystem:latest /data/0 …
```

- `--network none` — the server has no reason to reach the network, and the code it
  serves was written by a model.
- `:ro` — mounts are read-only unless `readonly: false` is passed. Note that
  `getTools()` filters out the write tools **regardless** of that flag, so the model is
  never offered one; generated artifacts come back as its answer and the harness writes
  them.

### Troubleshooting

| Symptom | Cause |
|---|---|
| `dial unix /var/run/docker.sock` | Daemon not running — start Docker Desktop |
| `Unable to find image 'yaffo-…:latest'` | Build it — see [Build the images](#build-the-images) |
| `The yaffo-docs-app container is not running` | Start it: `npm run docs:sandbox:start` |
| `Preseeded data dir has no yaffo.db` | Build the fixture first: `npm run docs:sandbox:build` |
| `port is already allocated` on start | A host sandbox holds 5002; stop it (`isolatedEnvironment:start:docs`) |
| Every shot reports `reframed` | Baselines came from another environment (host, or arm64); re-promote once from an amd64 container run |
| `read-only file system` or `bad message` from the daemon | The Docker VM's disk hit an ext4 error and was remounted `emergency_ro`; restart Rancher/Docker Desktop |
| Model reports a file missing that exists | A path outside `allowedDirectories` is not mounted, so it does not exist inside the container |
| `permission denied` on the socket (Linux) | User not in the `docker` group |

## MCP Tool Providers

The framework gives the AI model access to three tool providers via MCP:

| Tool Provider | Purpose |
|---------------|---------|
| **Filesystem** | Read-only access to Yaffo source code (templates, routes, models) |
| **Playwright** | Browser automation — navigate, click, fill forms, take screenshots |
| **Memory** | Local scratchpad for the AI to store investigation notes |

## Development

### Running Unit Tests

```bash
npm run test:unit
```

Tests are in `lib/__tests__/` using Jest with `ts-jest`, in ESM mode. Run them through
the npm script, not a bare `jest` — the script sets
`NODE_OPTIONS='--experimental-vm-modules'`, without which ts-jest falls back to
CommonJS and every suite using `import.meta` fails with a misleading `TS1343` that
looks like a tsconfig problem. `jest.config.js` checks for the flag and says so.

### Type Checking

```bash
npm run typecheck
```

### Adding a New Feature Test

1. Create spec: `specs/new_feature.yaml`
2. Generate test: `npm run generate:test specs/new_feature.yaml`
3. Review generated code in `generated_tests/new_feature/`
4. If tests fail, heal: `npm run test:heal generated_tests/new_feature/new-feature.spec.ts`

## References

- [Playwright Documentation](https://playwright.dev/)
- [Playwright MCP Server](https://github.com/microsoft/playwright-mcp)
- [Anthropic Claude API](https://docs.anthropic.com/)
- [Model Context Protocol](https://modelcontextprotocol.io/)
- [Vercel AI SDK](https://sdk.vercel.ai/)
