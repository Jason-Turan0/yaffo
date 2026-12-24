# Testing Strategy

Status: **proposal** (November 2026). Nothing here is adopted yet. It describes
where Yaffo's testing stands today, what a review of it turned up, and a ladder of
options for strengthening it, cheapest first. Each level is useful by itself;
none requires the ones above it.

For the conventions of the existing suites, see
[Frontend Testing and TypeScript](frontend-testing-and-typescript.md),
[Task Queue Standards](task-queue.md#testing-standards), and `yaffo_ui_tests/README.md`.

## Current state

### What exists

| Layer | Tool | Size | Runs in CI |
|---|---|---|---|
| Python unit and integration tests | pytest (`tests/`) | About 3,390 tests | All except the 22 marked `integration` or `slow` (see [finding 1](#1-a-fifth-of-the-python-suite-never-runs-in-ci)) |
| Python lint | ruff, rules `E4 E7 E9 F` | — | Yes (`checks.yml`) |
| Python type checking | mypy | Listed in dev dependencies; no config | No |
| Frontend unit tests | Vitest + jsdom (`tests_js/`) | 31 test files | Yes, with coverage |
| Frontend lint and types | ESLint, `tsc` over JSDoc (`checkJs`) | — | Yes |
| UI test framework's own tests | Jest (`yaffo_ui_tests/lib`) | — | Yes |
| Browser end-to-end | Playwright; 17 YAML specs in `yaffo_ui_tests/specs/` turned into generated tests | 17 features | Yes, when relevant files change; 2 retries in CI |
| Self-healing | `playwright-auto-heal.yml`, `documentation-auto-heal.yml` | — | Open PRs that fix failing specs and doc captures |
| Documentation screenshots | Docs capture container (byte-stable fixture + browser) | Every guide page | Yes (`docs.yml`) |
| Accuracy benchmarks | `benchmarks/face/` against a labeled private test set | 800 photos, 123 videos | No; run by hand (see `benchmarks/face/FINDINGS.md`) |

CI runs on `ubuntu-latest` only. The macOS DMG build in `release.yml` is
commented out.

### Coverage

A full local run (all 3,352 tests, November 2026) covers **85.5% of lines** and
**76.8% of branches** in `yaffo/`. Most packages are at 84–96%. CI publishes a
coverage summary on each PR but enforces no minimum.

Coverage shows which lines ran during the tests, not whether any test checked
what they did. [Finding 2](#2-covered-code-can-still-be-wrong-the-folder-grant-leak)
shows the difference.

### Findings from the review

#### 1. A fifth of the Python suite never runs in CI

**Fixed in December 2026.** CI now runs `inv test --ci`, which runs every test not
marked `integration` or `slow`. The description is of CI as reviewed.

`checks.yml` ran `pytest -m unit`. **665 tests in 28 files** carried no `unit`
marker, so CI never ran them. The marker seems to have been left off by
accident rather than on purpose: the suite has only 2 `integration` and 2 `slow`
markers in total. The skipped files include:

- `tests/yaffo/test_design_tokens.py` (173 tests): the theme drift guard;
- `tests/yaffo/utils/test_photo_dates.py`, `test_index_photos.py` and
  `test_write_metadata.py`: core indexing and metadata;
- route tests for home, faces, themes, locations, errors and media serving;
- sync adapter tests and `tests/yaffo/p2p/test_service_integration.py`.

All of them pass today: 664 passed and 1 skipped, in about 60 seconds locally. But
nothing stops them from breaking without anyone noticing.

#### 2. Covered code can still be wrong: the folder-grant leak

**Fixed in December 2026** with an exact range comparison and regression tests for
the cases below. The description is of the code as reviewed.

`under_path()` in `yaffo/p2p/handlers/sharing.py` decides whether a file is inside
a granted folder. It uses `full_file_path.like(f"{path}/%")`. In SQLite's `LIKE`,
`_` and `%` are wildcards and ASCII letters match regardless of case. So:

- a grant on `2019_06` also serves a sibling folder `2019-06`;
- a folder name containing `%` serves every sibling folder that starts with the
  same characters;
- on case-sensitive filesystems, a grant on `Kids` also serves `kids`;
- a media dir whose path contains `_` matches similarly named sibling
  directories.

`granted_media_query()` is the single place file access is decided, used for both
listings and pulls, so the leak covers downloads too. It contradicts the user
guide's promise that "a folder share limits access to that folder's subtree."

The function is 100% covered by tests (`sharing.py` as a whole is at 85%). The
existing tests use ordinary folder names like `trip`, so they run the code without
ever producing an input that exposes the bug. The leak was found by reading the
code. A property-based test then confirmed it and reduced it to the smallest
failing example. A random-input version of that test, with no hint about which
names to try, did **not** find it in 2,000 examples. See
[Level 2](#level-2-property-based-and-model-based-tests) for what that means.

#### 3. Generated tests can optimize for passing

Generated Playwright specs have in the past worked around real bugs with in-page
workarounds, instead of failing. The current rule: generated tests may only make
direct calls in setup and cleanup. Any check written or repaired by an agent needs
a way to confirm it would still fail on a real bug (see
[Level 3](#level-3-test-the-tests-with-mutation-testing)).

#### 4. CI only covers Linux

The app ships on macOS, but CI runs only on Linux. Code that differs by platform,
such as ONNX Runtime provider selection, the proposed CoreML speedup and file path
handling, only ever runs on developers' machines.

#### 5. Nobody tracks where bugs are caught or missed

Nothing records which check catches which bugs, or which bugs reach a release
anyway. So there's no way to tell which checks earn their cost, or which kind of
check would have stopped a given escaped bug.

#### 6. A crash or a store error at the wrong moment can stall a chord forever

A design model of the task queue (see
[Level 4](#level-4-model-check-the-concurrent-designs-selective)) found that a
chord never completes when one member's result is recorded but never counted.
That happens if the host is killed between `mark_done` and `add_group_result`,
or if either of those writes raises (the host swallows the error). The
orphaned-job sweeper doesn't rescue it, because the group still looks like it's
waiting for members. Indexing and import Jobs then stay "running" for ever, and
the state needs manual repair.

## Principles

- **Use the cheapest check that catches the kind of bug.** An example test for a
  bug you can name. A property test when many combinations interact. A design
  model for timing and protocol bugs.
- **Concentrate effort on the security boundary.** P2P authorization (grants,
  paths, ids), request security, and the task queue's guarantees get the strongest
  checks. Most other code doesn't need more than it has.
- **Checks must be independent of the code they check.** Whoever writes the code,
  a person or an agent, should not be able to make a failing check pass without
  fixing the code.
- **Measure what escapes.** A check is worth its cost if it catches bugs nothing
  else would.

## Levels

### Level 1: close the gaps (days)

1. **Run every test in CI (mostly done).** CI runs `inv test --ci`, so a test is
   included unless it is marked `slow` or `integration`. Those 22 tests still need a
   place to run in CI. The full suite takes about a minute locally with
   `inv test`, which runs it in parallel and without coverage.
2. **Fix the folder-grant leak (done).** Compare path prefixes exactly instead of with
   `LIKE`. For example, a range check is index-friendly, case-sensitive and has
   no wildcards: `full_file_path >= prefix + "/"` and
   `full_file_path < prefix + "0"`, where `0` is the character right after `/`.
   Apply the same change to `indexed_media_query()`. Add plain example tests for
   `_`, `%` and case variants.
3. **Make `LIKE` path checks hard to write.** Add a test that fails if
   `.like(` is used on `full_file_path` under `yaffo/p2p/`, so the mistake can't
   come back unnoticed.
4. **Set a coverage floor at today's level** (`fail_under` in
   `[tool.coverage.report]`, and Vitest's `thresholds`), then raise it as coverage
   improves. This only prevents backsliding; it doesn't show tests are good.
5. **Widen static checks a step at a time:**
   - Add ruff's `B` (bugbear) rules, and review its `S` (security) rules for
     `yaffo/p2p` and `yaffo/web/routes`.
   - Turn on mypy with a config limited to modules that are already well typed:
     `yaffo/p2p`, `yaffo/taskq`, `yaffo/lib/faces`, `yaffo/lib/filters`, `yaffo/lib/db/repositories`.

### Level 2: property-based and model-based tests

Add **Hypothesis** as a dev dependency. A property test states a rule ("the SQL
query and a simple reference version always agree") and Hypothesis generates
hundreds of inputs to try to break it. When one fails, it shrinks it to the
smallest example that still fails.

Candidates, in priority order:

| Target | Property |
|---|---|
| `granted_media_query()` | Agrees with a ~10-line pure-Python reference version of "what's granted" across random files, folder, media-dir and album grants, and revocations. The reference version also documents the rules, including that granting the same scope twice keeps one grant |
| `clean_relative_path()`, `path_inside()`, `grant_target()` | No accepted path resolves outside its root, for random strings including `..`, separators, Unicode and absolute paths |
| Task queue (`yaffo/taskq`) | A stateful test (Hypothesis `RuleBasedStateMachine`) runs random sequences of enqueue, claim, worker crash, retry and complete. Invariants: no job lost, no job completed twice, repeated runs have no extra effect |
| Photo date parsing (`yaffo/lib/media/photo_dates`) | Format, then parse, gives back the same date; parsing never crashes on arbitrary EXIF strings |
| Face matching (`benchmarks/face/facebench/evaluate.py`, app matching code) | IoU is symmetric and between 0 and 1; assignment never gives the same face to two people |
| ONNX Runtime provider selection (when the CoreML change lands) | Always returns a non-empty list with CPU last; `ctx_id >= 0` exactly when a non-CPU provider is chosen |

Lessons from trying this on the grant query:

- **The inputs have to come from knowing the domain.** Random names didn't find
  the leak; a short list of collision-prone names (`Kids`, `kids`, `ki_s`, `k%`)
  found it in under two seconds. Choosing the inputs is where the skill lies.
- **The reference version is the specification.** Writing it surfaced a wrong
  assumption: that granting a scope twice creates two grants. That was useful even
  though it wasn't an app bug.
- **Keep CI predictable.** Use a `ci` profile with `derandomize=True` so a PR is
  never failed by an input it didn't cause. Let local runs and a nightly job use
  random seeds and more examples. Pin every bug found as an `@example(...)` so CI
  checks it from then on.

Hypothesis saves failing examples in `.hypothesis/`, which is already in
`.gitignore`.

### Level 3: test the tests with mutation testing

A mutation tool makes many small, deliberate bugs in the code, one at a time:
flipping `<` to `<=`, `and` to `or`, deleting a call, returning `None`. It runs the
tests against each one. A bug the tests don't notice (a **surviving mutant**) is a
line the tests run without checking.

- **Where:** `mutmut` on `yaffo/p2p/handlers/sharing.py` (about 400 mutants),
  `yaffo/taskq`, and the grant functions in `yaffo/lib/db/repositories/p2p_repository.py`.
  Stryker, which has a Vitest runner, on the few static modules that matter most.
- **When:** run by hand or nightly, not on every PR. Use only the tests that cover
  each mutated line, and derandomize Hypothesis during mutation runs.
- **How to use the results:** review survivors and add tests for the ones that
  matter. Don't aim for 100%: some mutants change nothing about behavior and can
  never be caught.
- **Why it matters more now:** when agents write both the code and its tests,
  this is the independent check that the tests actually fail on bugs.

Mutation testing would **not** have found the folder-grant leak. It assumes the
code is correct and grades the tests. Missing logic, like escaping wildcards,
isn't a small change to existing code, so no mutant represents it.

### Level 4: model-check the concurrent designs (selective)

For protocols where the bugs are about timing and ordering, write a small model
of the **design** and let a model checker explore every way its steps can
interleave, including crashes, in a small configuration (two chord members and
one host crash; two devices and one dropped connection). The model is a separate
spec file of about 100–200 lines. It describes the state, the actions that change
it, and the properties that must always hold. It is not Python and doesn't run
against the app.

#### Worked example: task queue chords

A Quint model of the task queue's success path, its host crash recovery and the
orphaned-job sweeper found a way a chord can stall forever. The model follows
`Host._collect_results`, `core.on_task_finished`, `Host.setup` and
`find_orphaned_jobs`.

When a chord member finishes, the host makes three separate commits, because the
store connection autocommits (`isolation_level=None`):

1. `mark_done(member)`
2. `add_group_result()`, which increments `task_group.finished`
3. `insert_task(callback)`, once `finished == total`

The checker's counterexample, found in about 20 ms:

| Step | What happens | Durable state afterwards |
|---|---|---|
| 1–4 | Member m2 runs; the host commits `mark_done(m2)` | m2 done, finished = 0 |
| 5 | The host is killed before `add_group_result` | m2's result is lost from host memory |
| 6 | Restart: `requeue_running()` finds nothing to requeue, since m2 is `done` | m2 done, finished = 0 |
| 7–10 | m1 runs and is counted | Both done, finished = 1 of 2 |
| End | No callback. The sweeper skips the Job because `open_references` treats a group with `finished < total` as still waiting | Stalled forever |

- **What a stall breaks:** chords drive indexing and import
  (`tasks/implementations/index_stage.py`, `indexing/index_jobs.py`). A stall
  leaves the Job "running" for ever. After an import stall, the chained index
  stage never starts.
- **What the sweeper already covers:** a crash between commits 2 and 3. The group
  then reads `finished == total`, so the sweeper finalizes the Job after its grace
  period. A crash between commits 1 and 2 is not covered.
- **The same stall happens without a crash.** Two store errors reach the same
  state:
  - `add_group_result` raises (for example, "database is locked" after the
    30-second busy timeout), and `Host._advance` logs and swallows it;
  - `mark_done` raises, and the outer `except` in `_collect_results` marks the
    task errored without ever calling `_advance`.

  Adding these two failure modes to the model takes a few lines and a re-run of
  about a second.
- **Fixes, checked in the model:**

  | Design | Crash | Store errors |
  |---|---|---|
  | Today: three autocommits | Stalls | Stalls |
  | One `BEGIN IMMEDIATE` transaction for all three writes | Safe | **Stalls:** the rollback leaves the task errored and never counted |
  | Sweeper decides "still waiting" from the member task rows: a group is waiting only while one of its members is still `ready` or `running` (`task.group_id` already links them) | Safe | Safe |

  Recommended: change `open_references` so a group counts as waiting only while
  a member is unfinished. That handles every lost write, whatever caused it.
  Keeping the single transaction as well is optional; it shortens the time
  before recovery. Whoever implements it should add the enqueue step to the
  model first. A group created moments before its members are inserted has no
  unfinished members yet, so the check relies on the sweeper's grace period to
  cover that gap.
- **How likely:** a crash in the gap between two commits is rare. A busy-timeout
  error is more plausible, and it leaves the same stalled chord. Either way it
  persists and needs manual repair.

The model, trimmed:

```quint
module taskq_chord {
  pure val MEMBERS = Set("m1", "m2")
  pure val TOTAL = 2
  pure val MAX_CRASHES = 1

  var status: str -> str     // durable: ready | running | done
  var finished: int          // durable: task_group.finished
  var callback: bool         // durable: callback row inserted
  var inflight: str -> str   // host memory: none | result | marked | counted (lost on crash)
  var hostUp: bool

  action markDone(m: str): bool = all {          // commit 1
    hostUp, inflight.get(m) == "result",
    status' = status.set(m, "done"), inflight' = inflight.set(m, "marked"), ...
  }
  action countResult(m: str): bool = ...         // commit 2
  action insertCallback(m: str): bool = ...      // commit 3
  action hostCrash = ...                         // memory and IPC outbox lost
  action hostRestart = ...                       // requeue_running()
  action sweeper = ...                           // finalize when finished >= total and nothing refers to the Job

  val callbackOnlyAfterAllDone = callback implies allDone
  val noPermanentStall = not(allDone and hostQuiet and not(callback) and finished < TOTAL)
}
```

#### Running it

| Mode | Command | Use |
|---|---|---|
| Typecheck | `npx quint typecheck design_models/taskq/chord.qnt` | Catches type and update mistakes early |
| Simulate | `npx quint run chord.qnt --invariant=noPermanentStall --max-steps=20 --max-samples=100000` | Random runs through the model. Fast at finding bugs, but can't prove their absence |
| Exhaustive (Apalache) | `npx quint verify chord.qnt --invariant=noPermanentStall` | Symbolic check up to a set number of steps. Needs Java |
| Exhaustive (TLC) | `java -jar tla2tools.jar -config Chord.cfg Chord.tla` | Visits every reachable state, for TLA+ models. Needs Java |
| Replay | `--seed=<seed> --backend=rust` | Reproduces a reported failure |
| Export a trace | `--out-itf trace.json` | Machine-readable trace to build a regression test from |

In CI, a job runs only when `yaffo/taskq/**`, the sweeper, or the models change.
It installs Quint from npm (plus Java for exhaustive runs), runs every invariant,
and fails the PR with the counterexample trace attached.

Measured on the chord model:

| Run | Time |
|---|---|
| Typecheck | 0.3 s |
| Find the stall | 13–22 ms (0.4 s including startup) |
| 100,000 runs of the fixed design | About 1 s per invariant |

An exhaustive breadth-first search of this configuration (two members, one fault)
reaches only 46–111 distinct states, depending on the design, and visits all of
them in milliseconds. Each extra member, fault or action multiplies the state
count, so keep configurations small and values abstract.

#### Connecting the model to the code

The model checks the design, not the Python. Three ways to connect them, from
cheapest to strongest:

1. **Turn each counterexample into a regression test.** For the chord stall:
   - make `add_group_result` raise once, then run the sweeper and assert the Job
     is finalized;
   - the same with `mark_done` raising;
   - a simulated host crash right after `mark_done`, followed by a restart.

   All three fail today and land with the fix. Add one more for the commit 2→3
   window, which the sweeper already handles.
2. **A Level 2 Hypothesis state machine** with the same actions and crash points,
   run against the real `Store` and coordinator.
3. **Trace replay:** export model traces (`--out-itf`) and replay them step by
   step against the implementation.

#### Keeping the model current

A model that silently falls behind the code is worse than none, because it
reassures. A drift guard makes changes to the modeled code visible:

- **Hash the functions, not the files.** Hash each function the model represents
  from its parsed code (`ast.dump` without docstrings), so comments and formatting
  don't trip it. Whole-file hashes fire on unrelated edits until everyone ignores
  them.
- **Keep the hashes in a manifest next to the spec**, mapping each function to
  the model action it corresponds to:

  ```toml
  spec = "design_models/taskq/chord.qnt"
  spec_sha = "…"
  checked_with = "quint 0.34.0"
  invariants = ["callbackOnlyAfterAllDone", "noPermanentStall"]

  [covers]
  "yaffo/taskq/store.py::Store.add_group_result" = { sha = "9355ccb1ccfd", models = "countResult" }
  "yaffo/taskq/core.py::on_task_finished"        = { sha = "20540666b9c7", models = "insertCallback" }
  "yaffo/taskq/host.py::Host.setup"              = { sha = "411119865ee3", models = "hostRestart" }
  ```

- **A guard test** (about 30 lines) recomputes the hashes. On a mismatch, it names
  the changed function and the model action to re-read, and says how to re-check
  and re-hash.
- **The update script re-checks the model.** It runs every invariant and refuses
  to write new hashes if any fails. CI recomputes everything, so a hand-edited
  manifest fails too.
- **Agent instructions:** a line in `AGENTS.md` saying that when the spec guard
  fails, the model is updated before the hashes.

What the guard can't catch, and what covers it:

| Gap | Covered by |
|---|---|
| New code outside the hashed functions, such as another place writing `UPDATE task SET status` | A test that only the allowed functions contain status-writing SQL |
| Re-hashing without updating the model | CI re-running the model, plus the manifest change showing up in review |
| A model that was never accurate (an early version of the chord model left out the sweeper and reported stalls that the sweeper actually resolves) | The regression tests built from counterexamples, which check behavior rather than hashes |

The hash guard is a cheap tripwire that says when to look at the model again.
The counterexample-derived tests are what fail when the behavior actually
diverges. Use both.

#### Where to use it

- **Candidates:**
  - task queue chords and recovery (above);
  - what happens if two hosts ever run at once (the single-writer guarantee
    assumes one host, and a second host's startup recovery would requeue the
    first host's running tasks and clear its locks);
  - P2P batch transfer, resume and revocation in the middle of a transfer;
  - pairing.
- **Rule for using it:** only when a design changes, or when a timing bug escapes.
- **Cost:** the chord model took about an hour, including reading the code, and
  needs updating whenever the commit order, recovery or sweeper logic changes.

### Level 5: platforms and accuracy

- **macOS CI job.** Run the Python unit suite and the platform-specific tests on
  `macos-latest`. As far as is known, hosted macOS runners are virtual machines
  without access to the Apple GPU or Neural Engine. So this checks that the code
  runs and falls back correctly, not CoreML speed. Speed numbers come from the
  benchmark on a physical Mac.
- **Face recognition accuracy as a release check.** The labeled test set is drawn
  from a private library and can't go into CI. Instead, make running
  `benchmarks/face` and recording the result a required step for any change to
  face models, thresholds, galleries or providers. Use the honest dev→test
  threshold method from `FINDINGS.md`.
- **GPU providers** (CUDA, DirectML): only if they're ever shipped. Then a spot
  GPU VM for an afternoon is enough to confirm each one works and matches CPU's
  embeddings.

### Alongside every level: measure the process

These measure where bugs are caught and missed, so each level can be judged on
evidence rather than intuition.

1. **Local results log.** A small `conftest.py` hook (`pytest_sessionfinish`)
   appends one line per run to a git-ignored file: time, commit, branch, passed
   and failed counts, failing test ids. Add the same as a Vitest reporter. The
   test runner records its own result, so it doesn't matter how tests were
   started. (Scraping agent transcripts doesn't work: piping output through
   `grep` or `tail` hides the failing exit code.)
2. **CI history.** Use the GitHub API to record, per PR, which jobs failed and how
   many pushes it took to go green.
3. **Escaped bugs.** For every bug found after merge, write a short note: what
   happened, which check should have caught it, and what changes. To find where
   past bugs came from, use an SZZ-style pass (PyDriller's
   `get_commits_last_modified_lines`) and review its results by hand. It blames
   whatever commit last touched a line, so refactors get blamed instead of the
   real origin. `under_path()` traces to "Sharing Albums!" (2026-07-12), but the
   pattern was first written in a WIP commit on 2026-07-10. Merge commits that
   link PRs make the results much more useful than WIP commits do.
4. **Optional LLM labeling.** Have a model label failures (real bug, problem in
   the test, environment) and review comments by category. Hand-label about 50
   first and check the model agrees before relying on it. Use the labels to decide
   where to look, never as a score to aim for: anything graded by a score learns to
   please the score.

## Suggested order

| Step | Effort | Catches |
|---|---|---|
| Level 1.1: run all tests in CI | An hour | Regressions in the 665 tests CI skips today |
| Level 1.2–1.3: fix the leak (done), block `LIKE` path checks | A day | The known authorization leak, and that kind of mistake coming back |
| Process step 1: local results log | An hour | Starts building evidence for every later decision |
| Level 2: Hypothesis on the grant query and path functions | A few days | Disagreements with the rules for what a grant covers |
| Level 1.4–1.5: coverage floor, wider static checks | A few days, gradually | Backsliding, common Python mistakes, type errors in core modules |
| Level 2: task queue state machine | About a week | Lost, duplicated or repeated jobs under crashes and retries |
| Level 3: mutation run on `sharing.py` and `taskq` | A day to set up, then review time | Code the tests run without checking |
| Level 5: macOS CI job | A day | Platform-specific breakage |
| Chord fix: sweeper decides "waiting" from member rows, plus crash and store-error regression tests | A day | The chord stall in finding 6 |
| Level 4: commit the chord model, drift guard and CI job | A day | Future changes to the queue's commit order or recovery breaking chords |
| Level 4: further design models | Per design | Ordering bugs in transfers, pairing, and two-host scenarios |

## Not recommended now

- **Full formal proof** (Lean, Coq/Rocq, Dafny, Nagini). Python's dynamic
  semantics and C extensions put whole-app proofs out of reach. If a small core
  ever needs a proof, Dafny can compile to Python.
- **GPU CI runners.** They cost money per minute, and tests check behavior, not
  speed.
- **100% coverage or mutation-score targets.** The last few percent costs the
  most, and the targets invite tests written for the number.
- **Per-PR LLM quality scores used as targets or for comparing people.** Measure
  the process, not individuals.

## Reproducing the numbers

```bash
pytest --collect-only -q --no-cov -m "integration or slow"   # tests CI skips today
pytest -m "integration or slow" -q --no-cov                  # do they pass?
pytest -q -o addopts="" --cov=yaffo --cov-branch --cov-report=json:/tmp/cov.json   # full-suite coverage
git blame -L 287,293 yaffo/p2p/handlers/sharing.py # where under_path() was last changed
git log -G'full_file_path\.like\(' --format='%h %ad %s' --date=short -- yaffo/p2p   # where the pattern started
```
