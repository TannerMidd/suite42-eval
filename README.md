# Suite42

Run the same 42 SWE-bench Verified issues through **Base Pi, Pi Pocket, Pocket bare and Pi Roam**. Each arm gets 3 independent attempts per issue: 126 slots per arm, 504 in all. The harness checks the clients and graders offline before it permits a paid run.

**Start here:** the unit tests and plan need no Docker images, dataset or API key. A full run needs a **Roam-enabled Pi Pocket development checkout**. The release tag `v0.36.12` alone lacks the required Roam API. This repository does not include that checkout, benchmark data, model answers or a hosted dashboard.

## Results from one complete run

All **504 fresh trials** received a grade: 411 passed and 93 failed. No attempt was retried, so first and final scores were identical.

[![Four-arm Suite42 results: pass rates, repeatability, cost per task and per solve, token use, requests, time and task mix](results/suite42-fresh-4arm-poster.png)](results/suite42-fresh-4arm-poster.png)

[Full-size PNG](results/suite42-fresh-4arm-poster.png) · [Vector SVG](results/suite42-fresh-4arm-poster.svg)

All chart axes start at zero. Cost per task divides each arm’s total cost by all 126 graded trials, including failures. Cost per solve divides the same total by successful trials.

| Arm | Resolved / planned | Rate | Model requests | Estimated USD |
| --- | ---: | ---: | ---: | ---: |
| Base Pi | 104 / 126 | 82.5% | 1,698 | ≥ 1.185 |
| Pi Pocket | 103 / 126 | 81.7% | 2,065 | ≥ 1.374 |
| Pocket bare | 104 / 126 | 82.5% | 1,858 | 1.156 |
| Pi Roam | 100 / 126 | 79.4% | 2,006 | ≥ 1.379 |

The table shows catalog estimates rounded to 3 decimals, not invoices. **Total estimated cost was at least $5.09.** Usage was missing for 5 of 7,627 requests: 1 Base Pi, 2 Pocket and 2 Roam. For those arms, total cost, cost per task and cost per solve are lower bounds.

The run used Pi 1.10.0, a Roam-enabled Pi Pocket 0.36.12 development build (`ea3460292159c40179c2007ea294a02b15674e14`) and `opencode-go/deepseek-v4.1-flash` with high reasoning. The development commit was not available from the public upstream at publication. A different compatible build is a new comparison, not an exact reproduction.

This is **not a full SWE-bench Verified score**. The sample reflects available environments: 31 Django, 6 SymPy, 3 xarray and 2 pytest issues. The 3 passes repeat the same issues; they are not 126 distinct issues or a best-of-3 score. Small differences here do not establish a general ranking.

## Try it offline

Run these commands from the repository root on Linux with Python 3.12+ and Node.js. The sample commit below only labels the plan. `plan` checks its syntax and the manifest, not the availability or compatibility of an app checkout.

```sh
python -B -m unittest discover -v
for f in adapter/*.mjs; do node --check "$f" || exit 1; done
S42_COMMIT=ea3460292159c40179c2007ea294a02b15674e14 python -B suite42.py plan
python -B images.py  # list the six environment IDs without running Docker
```

## What the four arms measure

| Arm ID | Client and entry point | Conditions |
| --- | --- | --- |
| `base` | Pi CLI 1.10.0, `dist/bundle/cli.js --mode json` | Upstream system prompt and the native `read`, `bash`, `edit`, `write` tools. |
| `pocket` | Pi Pocket 0.36.12, `bin/pi-pocket.js --desktop` | Fresh desktop defaults. Create a session with `/api/sessions`, then configure and submit through the conversation API. |
| `pocket-bare` | Same Pocket server and conversation API | Disable all optional extension modules. Keep mandatory `prompt.ts`, 4 Pi Durable tools and the CLI system text. |
| `roam` | Same Pocket build and default modules, local `/api/roam/v1` | Select `this_device`, create a `/testbed` session, configure it and send a `followUp`. Verify the target and mapped Pocket conversation. No remote worker. |

**Bare is an adapted control, not a copy of the CLI.** Before each bare attempt a separate offline CLI opens the same issue on the same image. The broker captures its system text before any provider call and substitutes it only for the bare owner's system text. Pocket still controls the conversation, completion and automatic titles. The tool names match the CLI, but Durable orders them `read, write, edit, bash` and its schemas differ. The private proofs record hashes, tool order and module selections, not exported prompt text. Pocket and Roam must match on the opening probe and profile. Title behavior can differ by API.

Every slot starts from the issue's `base_commit` and the pinned UTF-8 `instruction.md`, subject to native outer whitespace trimming. Task order is fixed. The starting arm rotates by task and pass. Two distinct tasks can run in parallel. No other attempt, host profile, verifier data or reference answer is mounted in the solver. The harness does not answer approval requests, import earlier grades or select the best attempt.

### Limits and spending

| Limit | Value per attempt unless noted |
| --- | --- |
| Model | `opencode-go/deepseek-v4.1-flash`; high owner reasoning |
| Requests | 80 total, including helpers and titles |
| Output | Up to 384,000 tokens per completion; native titles can request less |
| Time | 2,700 s solver interaction; 3,000 s verifier command; 600 s broker socket timeout |
| Solver | 2 CPUs, 6 GiB RAM, 512 PIDs; at most 2 lanes |
| Retry | At most 1 fresh attempt for a confirmed transient provider failure |

**There is no dollar cap.** The upper request bound is 1,008 attempts × 80 = 80,640 calls. Check provider limits and set a spending limit externally before launching. Catalog USD per million tokens: $0.15 uncached input, $0.60 output, $0.003 cache read, $0 cache write. Missing usage makes totals lower bounds.

## Prepare a full run

### 1. Isolate the host and stage the clients

Use a disposable Linux x86-64 host with local Docker Engine, Git, Python 3.12+ (standard library), npm, and a patched Linux x64 Node.js compatible with the image glibc and the app (24 or 26 recommended). Allow storage for the images, build cache and private evidence, and memory for two 6 GiB containers plus the host. Paid mode needs Zenity and a local Wayland or X11 session. `rsvg-convert` is optional for PNG charts.

Docker access is privileged. Both the solver and grader run untrusted code. Keep the host away from production workloads, personal directories and sensitive networks. Solver containers have no network, no Docker socket, dropped capabilities and read-only runtime mounts. A fresh offline verifier receives the candidate diff and private tests, not the solver profile. During paid runs the host broker sends model requests, including issue and repository content, to the fixed OpenCode Go endpoint. Read [NOTICES.md](NOTICES.md) before downloading inputs or sending data.

Supply a clean, dedicated Git checkout with the Roam API, app version `0.36.12` and lockfile versions `1.10.0` of `@earendil-works/pi-coding-agent`, `pi-ai` and `pi-durable`. Review the commit and dependencies before installing. `git archive` stages committed app files only. Do not use a live user profile. Put all data, runtimes and results **outside this repository**.

```sh
# Replace these example paths. Use absolute paths without commas.
export S42_POCKET=/path/to/clean/roam-enabled-pi-pocket
export S42_COMMIT=$(git -C "$S42_POCKET" rev-parse HEAD)  # verify all 40 hex digits
export S42_NODE=/path/to/linux-x64/node
export S42_DATASET=/path/to/harbor-data/datasets/swebench-verified
export S42_RESULTS=/path/to/private-results
# Optional overrides:
# export S42_LIBATOMIC=/path/to/libatomic.so.1    # if the images need it for Node
# export S42_MODULES=/path/to/node_modules        # default: $S42_POCKET/node_modules
# export S42_DOCKER=/path/to/docker               # default: docker on PATH
# export S42_GRADER='pocket-swe-grader:{id}'     # {id} is the environment ID

(cd "$S42_POCKET" && npm ci)
umask 077
mkdir -m 700 "$S42_RESULTS"  # new directory owned by the current user
```

Keep the Node executable and dependency files readable from the containers. The runner clears most host environment variables, including Docker context overrides. Use the local default Docker daemon. Freeze the checkout, dependencies, Node and images during the study.

### 2. Obtain the pinned Harbor data

The [Harbor dataset revision](https://github.com/harbor-framework/harbor-datasets/tree/c627b2132e02bb4eb09e27f0829440fce97b4651/datasets/swebench-verified) and **working-tree line endings** both matter. The recorded checkout used Git's automatic CRLF conversion. Use a separate clone with that setting scoped to the clone, not your global Git configuration. Set `S42_DATASET` above to match the resulting directory.

```sh
git clone --filter=blob:none --no-checkout --config core.autocrlf=true \
  https://github.com/harbor-framework/harbor-datasets.git /path/to/harbor-data
git -C /path/to/harbor-data sparse-checkout set --cone datasets/swebench-verified
git -C /path/to/harbor-data checkout --detach c627b2132e02bb4eb09e27f0829440fce97b4651
```

Each `S42_DATASET/<issue-id>/` must contain `instruction.md`, `task.toml`, `environment/Dockerfile`, `solution/solve.sh`, `tests/config.json` and `tests/test.sh`. Check all 252 raw file hashes before building. Do not normalize mixed line endings by hand or change the manifest to bypass a mismatch.

```sh
python -B - <<'PY'
import os
from pathlib import Path
from protocol import digest, tasks
root = Path(os.environ['S42_DATASET']).resolve(strict=True)
for task in tasks():
    for name, expected in task['sha256'].items():
        path = root / task['id'] / name
        if path.resolve(strict=True) != path or digest(path.read_bytes()) != expected:
            raise SystemExit(f'Dataset drift: {task["id"]}/{name}')
print('All 42 tasks match the manifest.')
PY
```

### 3. Prepare six base images and six verifiers

The 42 issues share six compatible environments. `python -B images.py ID` prints a Dockerfile for one environment using its pinned base and local parser dependency metadata. Inspect the recipes first. The following example uses the default grader tags and requires network access **during setup only**:

```sh
(
  set -eu
  python -B -c 'from protocol import tasks; print(*sorted({t["image"] for t in tasks()}), sep="\n")' |
    while read -r image; do docker pull "$image"; done
  for id in $(python -B images.py); do
    python -B images.py "$id" | docker build -t "pocket-swe-grader:$id" -
  done
)
```

Each digest must resolve locally with `docker image inspect`. Build-time transitive dependencies can vary, so qualification records the local image IDs and requires fresh controls. The evaluator never pulls or builds images.

### 4. Probe and qualify without a provider key

```sh
python -B suite42.py probe       # check pins; exercise all four clients with offline SSE
python -B suite42.py new         # record the generated run ID
id=...                           # replace with the printed 32 hexadecimal characters
python -B suite42.py qualify "$id"
python -B suite42.py check "$id"
```

`probe` exercises the clients on the first task with deterministic synthetic responses. It checks the opening requests, tool round trips and matching synthetic diffs. **`qualify` is mandatory**: it independently probes the run, then checks 84 controls. On every task the empty patch must fail every regression and preserve all existing passes. The reference patch must pass everything. Each control class covers 79 `FAIL_TO_PASS` and 5,341 `PASS_TO_PASS` IDs.

The verifier uses the local SWE-bench parser, restores missing diff context from the local test patch and recovers supported Django subtests only with matching traceback evidence. It checks the exact expected test IDs and agreement between the report, reward and exit code. Incomplete or inconsistent evidence is not a grade. If a control fails, investigate and start a new run after fixing the inputs. Never suppress a control.

`check` recomputes runtime pins, evidence hashes and control verdicts. Keep the printed seal separately for comparison. This detects drift; it is not a tamper-proof signature.

### 5. Authorize paid requests and export

Only after reviewing the commit, seal, budget and provider terms:

```sh
python -B suite42.py run "$id" --pay
```

Each paid launch rechecks the seal and, if work remains, asks for an OpenCode Go key in a **masked Zenity dialog** with a 300-second timeout. No keyring integration is required or used. Do not put the key in shell arguments, environment variables, source files, logs or chat. The host broker uses it in memory; clients see a dummy credential.

Send SIGINT or SIGTERM to stop dispatch and let active attempts finish. After a hard stop, inspect private evidence and check for orphaned study containers before resuming. Do not run concurrent coordinators or edit the ledger. Use the same ID for a resume, and `new` for a new study.

```sh
# Only for a stopped paid run:
python -B suite42.py resume "$id" --pay
# To regenerate a paid run's report, including an incomplete report:
python -B suite42.py report "$id"  # optional: --out "$S42_RESULTS/export-$id"
```

The ledger records a claim before dispatch. An interrupted claim stays spent. The runner recovers a complete verified verdict when possible; otherwise it records an ungraded error and retains known usage. A missing claim blocks resume and export.

Only a journaled transient provider failure can trigger a fresh retry: timeout, connection reset/refused, temporary DNS failure, remote disconnect, incomplete response, HTTP 408, 429 or 5xx. The delay is 30 s, or 60 s if any concurrent call returned 429. A local fault, non-transient provider error, pending or aborted call, invalid request or malformed stream vetoes retry. Grades, budget limits, approval blocks, uncertain outcomes and verifier errors never authorize a retry. Unrecoverable errors and exhausted retries stop dispatch for inspection.

## Read the output or connect a dashboard

Treat **all of `S42_RESULTS` as private**. Never serve it as a directory. Only copy reviewed exports or the single status snapshot to a separate location. No uploader or dashboard service is required.

- `<id>/public/summary.json` reports original and final aggregates. `trials.json` and `trials.csv` use task ordinals rather than issue IDs. CSV rows represent attempts, with attempt `0` for an unrun slot. Do not count rows as slots.
- `chart.svg` and `cost.svg` show resolution and estimated cost. `rsvg-convert` adds PNGs. Charts identify incomplete studies.
- Standalone `report` needs `S42_RESULTS` and `S42_DATASET`. It validates the original probes, ledger and private graded evidence against the pinned expected tests. `--out` must name a subdirectory of the results root.

**Original** uses the first outcome. **Final** uses the last outcome and includes usage from all attempts, including failed calls. Both use a fixed denominator of 126 per arm. Ungraded and unrun slots are disclosed, not credited. Do not present an incomplete study as a finished score.

### Optional status reader

Read `<id>/status.json` as an atomically replaced snapshot. Top-level fields are `run_id`, `model`, `labels`, `total`, `tasks`, `passes`, `phase`, `started_at`, `updated_at`, `summary` keyed by arm, and `slots`. Phases are `planned`, `qualified`, `running`, `drained` and `complete`. Only a fully graded run is `complete`. Timestamps are Unix seconds; `started_at` is null before paid launch.

Each slot has `arm`, `pass` (1–3), `task` (1–42), `status` (`queued`, `running`, `passed`, `failed`, `budget`, `error`, `blocked`, `infra`), `attempts`, `elapsed` (solver seconds), `requests`, `input` (uncached), `output`, `cache_read`, `cache_write`, `cost`, `missing_usage`, `lower_bound` and `updated_at` (0 if untouched). Metrics include retries. Pending calls count as unknown until settled. Elapsed time is a snapshot, not a live clock. Check freshness before claiming a run is active.

## License

[MIT](LICENSE) for the harness and documentation. See [NOTICES.md](NOTICES.md) for evaluator and Pi Pocket attribution and the separate terms for datasets, software, images and services.
