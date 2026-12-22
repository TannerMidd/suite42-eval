# Running Suite42

Run commands from the repository root. For checks that need no external inputs, see [Quick start](../README.md#quick-start).

## Host

Use a disposable Linux x86-64 host. Docker access is privileged. Both the solver and verifier execute untrusted code. Keep personal directories, production services and private networks off this host.

| Requirement | Details |
| --- | --- |
| Tools | Local Docker Engine, Git, Python 3.12+ (standard library), npm, Linux x64 Node.js compatible with the app and image glibc (24 or 26 recommended) |
| Capacity | Two 6 GiB containers plus the host; disk for images, build cache and private evidence |
| Paid runs | Zenity, a local Wayland or X11 session and an OpenCode Go account |
| Optional | `rsvg-convert` for PNG charts |

Solvers have no network or Docker socket. They drop capabilities and mount runtimes read-only. A separate offline verifier receives the diff and private tests, never the solver profile. The host broker sends issue text, repository content and tool output to OpenCode Go during paid runs. Review [external terms](../NOTICES.md) first.

## Clients

The three non-CLI arms shared the frozen Roam development build `ea3460292159c40179c2007ea294a02b15674e14` (app version `0.36.12`). Pi Pocket and Pocket bare used the standard Pocket session API. Only Pi Roam used `/api/roam/v1`, locally on `this_device` without a remote worker.

This development build was separate from the Pi Pocket releases and unavailable from public upstream at publication. The `v0.36.12` tag lacks the Roam API. Pi Pocket `v0.37.0-beta.1` contains no Roam code. The offline `plan` command checks the commit format and manifest, not checkout availability.

Use a dedicated, clean Git checkout with Roam, app version `0.36.12` and lockfile versions `1.10.0` of `@earendil-works/pi-coding-agent`, `@earendil-works/pi-ai` and `@earendil-works/pi-durable`. Review the commit and dependencies before installation. The runner stages committed app files with `git archive`, not a live profile.

`S42_COMMIT` selects the checkout revision, not arbitrary clients. For other harnesses, adapt the [clients](../adapter/), [protocol pins](../protocol.py) and [request checks](../wire.py) in a fork. Record the changes and qualify a new comparison.

```sh
# Replace the paths. Use absolute paths without commas, outside this repository.
export S42_POCKET=/path/to/clean/roam-enabled-pi-pocket
export S42_COMMIT=$(git -C "$S42_POCKET" rev-parse HEAD)
export S42_NODE=/path/to/linux-x64/node
export S42_HARBOR=/path/to/harbor-data
export S42_DATASET="$S42_HARBOR/datasets/swebench-verified"
export S42_RESULTS=/path/to/new-private-results

(cd "$S42_POCKET" && npm ci)
umask 077
mkdir -m 700 "$S42_RESULTS"
```

| Optional variable | Default or purpose |
| --- | --- |
| `S42_LIBATOMIC` | Absolute path to `libatomic.so.1` if Node needs it in the images |
| `S42_MODULES` | `$S42_POCKET/node_modules` |
| `S42_DOCKER` | `docker` on `PATH`; use the default local daemon, not a context override |
| `S42_GRADER` | `pocket-swe-grader:{id}` where `{id}` is the environment ID |

Verify the full commit. Keep Node and dependencies readable from the containers. Freeze these inputs and images during the study.

## Dataset

The [pinned Harbor checkout](https://github.com/harbor-framework/harbor-datasets/tree/c627b2132e02bb4eb09e27f0829440fce97b4651/datasets/swebench-verified) used Git's automatic CRLF conversion. Scope that setting to the new clone. Do not rewrite mixed line endings or edit [manifest hashes](../manifest.json) to bypass drift.

```sh
git clone --filter=blob:none --no-checkout --config core.autocrlf=true \
  https://github.com/harbor-framework/harbor-datasets.git "$S42_HARBOR"
git -C "$S42_HARBOR" sparse-checkout set --cone datasets/swebench-verified
git -C "$S42_HARBOR" checkout --detach c627b2132e02bb4eb09e27f0829440fce97b4651
```

Check all 252 files before building. Each task needs `instruction.md`, `task.toml`, `environment/Dockerfile`, `solution/solve.sh`, `tests/config.json` and `tests/test.sh`.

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

## Images

`python -B images.py` lists six environment IDs. `python -B images.py ID` prints the verifier Dockerfile for one ID. Review the recipes before this networked setup step. The example uses the default grader tags.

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

Each base digest and verifier tag must resolve locally with `docker image inspect`. Build dependencies can vary. Qualification records actual image IDs. The evaluator never pulls or builds images.

## Offline qualification

```sh
python -B suite42.py probe
id=$(python -B suite42.py new | awk '/^Run:/ {print $2}')
printf 'Run ID: %s\n' "$id"
python -B suite42.py qualify "$id"
python -B suite42.py check "$id"
```

- `probe` checks inputs, then uses deterministic offline responses on the first issue. All four clients must complete the tool sequence and produce matching synthetic diffs. Pocket and Roam must match on profile and opening request.
- `new` creates a private run directory. Keep the 32-character ID for resume and export.
- `qualify` repeats the probe and runs 84 controls. The empty patch must fail every regression and preserve all existing passes. The reference must pass everything. Each control class covers 79 `FAIL_TO_PASS` and 5,341 `PASS_TO_PASS` IDs.
- `check` verifies runtime pins, evidence hashes and control verdicts. Save the printed seal separately. It detects drift but is not a signature.

The verifier restores incomplete diff context from the local test patch. It recovers supported Django subtests only with matching traceback evidence. Test IDs, report, reward and exit code must agree. If a control fails, fix the inputs and start a new run.

## Run and budget

| Per attempt | Limit |
| --- | --- |
| Model | `opencode-go/deepseek-v4.1-flash`, high owner reasoning |
| Requests | 80 across owner, helpers and titles; up to 384,000 output tokens per completion |
| Time | 2,700 s solver interaction, 3,000 s verifier command, 600 s broker socket timeout |
| Solver | 2 CPUs, 6 GiB, 512 PIDs; up to two tasks in parallel |
| Retries | One fresh attempt only for a confirmed transient provider failure |

The worst case is 1,008 attempts × 80 calls. **Set a spending limit externally.** Catalog USD per million tokens: $0.15 uncached input, $0.60 output, $0.003 cache read, $0 cache write.

```sh
python -B suite42.py run "$id" --pay
```

Paid launches recheck the seal. If work remains, enter the key in the masked Zenity dialog within 300 seconds. The broker uses it in memory; clients receive a dummy credential. No keyring is used. Keep keys out of commands, environment variables, files, logs and chat.

Each trial starts at the issue's `base_commit` with the same UTF-8 instruction and a fresh profile. Task order is fixed; the starting arm rotates by task and pass. No automatic approvals or human answers are supplied.

For Pocket bare, an offline CLI captures the initial system text before any provider call. The broker replaces only the bare owner's system text. Mandatory `prompt.ts` remains active. Pocket still manages the conversation and titles. Durable tool order and schemas differ from the CLI.

## Stop, resume and retry

SIGINT or SIGTERM stops dispatch and lets active attempts finish. After a hard stop, check for orphaned study containers and inspect the evidence. Never run simultaneous coordinators or edit claims. Use the same ID to resume:

```sh
python -B suite42.py resume "$id" --pay
```

A claim is spent before dispatch. Recovery uses a complete verified verdict if available; otherwise it records an ungraded error and keeps known usage. A missing claim blocks resume and export.

Only a recorded timeout, connection reset/refusal, temporary DNS failure, remote disconnect, incomplete response, HTTP 408, 429 or 5xx can trigger a retry. Wait time is 30 s, or 60 s after any concurrent 429. Local faults, non-transient errors, unsettled calls, invalid requests or malformed streams veto retry. Grades, budget stops, approval blocks and verifier errors never authorize a retry.

## Reports and optional dashboard

Keep `S42_RESULTS` private. Never serve the directory. Copy only reviewed exports or the status snapshot. To regenerate a paid run's report, set `S42_RESULTS` and `S42_DATASET` and run:

```sh
python -B suite42.py report "$id"  # optional: --out "$S42_RESULTS/export-$id"
```

`report` rechecks probes, claims and graded evidence. The default output is `$S42_RESULTS/$id/public/`. Custom output must stay under the results root.

| File | Contents |
| --- | --- |
| `summary.json` | Original and final aggregates per arm |
| `trials.json`, `trials.csv` | Task ordinals, not issue IDs. CSV rows are attempts; `0` means not run. |
| `chart.svg`, `cost.svg` | Resolution and cost charts; optional PNGs with `rsvg-convert` |
| `../status.json` | Atomic snapshot of run phase, timestamps, arm summaries and slots |

Original uses the first outcome. Final uses the last outcome and all attempts' usage. Both count 126 planned slots per arm. Missing usage makes cost and token totals lower bounds. Never treat an incomplete study as a finished comparison.

A dashboard can read `$S42_RESULTS/$id/status.json` directly. Check `updated_at` before inferring activity. Only `complete` means every slot has a grade. `drained` means dispatch stopped with work unfinished or ungraded. See [status.py](../status.py) for the fields and states.
