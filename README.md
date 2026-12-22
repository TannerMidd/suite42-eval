# Suite42 · fresh 4-arm evaluation

Private review draft. Do not publish until the rights holder confirms release terms. See [NOTICES.md](NOTICES.md).

42 SWE-bench Verified tasks × 3 passes × 4 arms = **504 fresh slots**. This is an availability-constrained, Django-heavy sample (31 Django, 6 SymPy, 3 xarray, 2 pytest), not a full Verified score. The harness does not import prior runs or benchmark answers. It has no remote dashboard, uploader or automatic paid mode.

## Conditions

| Arm | Native path | Effective profile |
| --- | --- | --- |
| `base` | Pi 1.10.0 `dist/bundle/cli.js --mode json` | Upstream prompt and native `read, bash, edit, write`; exact schema pin. |
| `pocket` | Pi Pocket 0.36.12 `bin/pi-pocket.js --desktop` | Clean desktop defaults, normal `/api/sessions`, `/configure` and `/submit`. |
| `roam` | Same Pocket commit and profile | Local `/api/roam/v1`: select `this_device`, create `/testbed` session, PATCH config, POST `followUp`. Check the target and mapped Pocket conversation. No remote worker. |
| `pocket-bare` | Same Pocket server and web API | Disable all optional extension modules in a fresh native `ConfigStore`. Require only `prompt.ts` active and only the 4 Pi Durable coding tools. Substitute the exact CLI system content, as described below. |

The required Pocket `prompt.ts` cannot be switched off. **Bare is an adapted control, not Pi CLI.** Before each bare attempt the runner opens a separate, offline native Pi CLI on the same image, task and input. It captures the opening system content before any provider call. For the bare owner only, the broker replaces only the original system content with that value, leaving the Pocket model request and native schemas otherwise intact. Raw system text is not exported. Private proof includes both system hashes, tool order, full and per-tool schema hashes, and enabled/disabled module lists. CLI and bare system content must match exactly. Tool names match, but native Durable order (`read, write, edit, bash`) and each schema differ. Pocket still owns the conversation, settlement and automatic titles. Pocket and Roam use the same default modules and must have matching probe prompt/tool signatures. Title behavior can differ by API. No human answers or automatic approvals.

The input is the pinned UTF-8 `instruction.md`, with native outer whitespace trimming only. Issue order is fixed. Within a paired task, the starting arm rotates by task and pass; two distinct tasks can run in parallel. Every slot is a fresh independent checkout, with no host profiles or other attempts mounted. No cherry-picking, best-of-3 scoring or historical comparison.

**Limits per attempt:** `opencode-go/deepseek-v4.1-flash`, high owner reasoning, 384,000 output tokens per completion (native titles can ask for less), 80 requests shared by owners, helpers and titles, 2,700 s solver, 3,000 s verifier command, 600 s broker socket timeout. Each solver uses 2 CPUs, 6 GiB, 512 PIDs, no network, dropped capabilities, no Docker socket, read-only application/runtime mounts. A separate, fresh offline verifier receives a candidate diff and private tests, never the solver profile. At most 2 lanes. The broker only forwards the fixed model endpoint. No dollar cap: a maximum of 1,008 attempts × 80 calls is possible.

## Prerequisites

Use a trusted, disposable Linux x86-64 host with local Docker, Git, Python 3.12+ (stdlib), Node.js compatible with the app and image glibc (a patched Node 24 or 26 recommended), sufficient free storage and RAM for two 6 GiB containers plus the host. Treat Docker access as privileged. Review provider and dataset terms in [NOTICES.md](NOTICES.md). The solver and verifier execute untrusted code: isolate this host from production workloads. Do not mount personal directories. Use `rsvg-convert` for optional PNG output. A paid launch requires Zenity and a local Wayland or X11 desktop. No credentials are needed offline.

Supply your own clean Pocket Git checkout and dependency tree installed from its committed lockfile (`npm ci` in a dedicated checkout). Do not point to a running user's profile. `git archive` stages only committed app files, using the specified **full approved commit**. Supply a compatible Linux Node executable and, where needed, `libatomic.so.1`. Files mounted read-only must be readable by the unprivileged container. Freeze all runtime inputs during the study. Do not store runtimes, profiles, data or results in this source tree.

```sh
umask 077
export S42_POCKET=/path/to/pi-pocket-checkout
export S42_COMMIT=$(git -C "$S42_POCKET" rev-parse HEAD) # verify this is the reviewed commit
export S42_NODE=/path/to/linux-x64/node
export S42_LIBATOMIC=/path/to/libatomic.so.1            # optional
export S42_DATASET=/path/to/harbor/swebench-verified
export S42_RESULTS=/path/to/private-results             # mode 0700, dedicated to this study
# Optional: S42_MODULES=/path/to/node_modules, S42_DOCKER=/path/to/docker
# Optional: S42_GRADER='pocket-swe-grader:{id}'  (environment ID, not trial ID)
```

`S42_DATASET/<issue-id>/` must contain the Harbor Verified `instruction.md`, `task.toml`, `environment/Dockerfile`, `solution/solve.sh`, `tests/config.json` and `tests/test.sh` matching the manifest SHA-256 values. Do not substitute another dataset revision or silently rewrite checksums. The public manifest does not supply the data. Six digest-pinned compatible environments cover all 42 tasks; the solver and verifier check out each issue's actual `base_commit`.

Stage the base and verifier images **before** qualification. `python -B images.py` lists the six environment IDs. `python -B images.py ID` prints an inspectable grader Dockerfile using the pinned base and parser dependency metadata from that environment. This does not run Docker. On a clean host, after reviewing those recipes, an example online build is:

```sh
set -eu
for id in $(python -B images.py); do
  python -B images.py "$id" | docker build -t "pocket-swe-grader:$id" -
done
```

Ensure `docker image inspect` can resolve each manifest `image` digest locally; `docker pull` the pinned reference separately if needed. Build-time transitive dependencies may vary. Qualification seals the actual local IDs, not just tags, and requires fresh controls. The evaluation never pulls or builds images. The solver never mounts the external dataset, grader, logs, answers or a host key. The verifier mounts only its own ephemeral test script and scrubbed config; no reference solution is present in that config.

## Offline, then paid

```sh
python -B -m unittest discover -v
for f in adapter/*.mjs; do node --check "$f"; done
python -B suite42.py plan
python -B suite42.py probe      # all source hashes/images; 4 real clients, deterministic offline SSE
python -B suite42.py new        # record the generated 32-hex run ID, no paid calls
id=...                          # the printed ID
python -B suite42.py qualify "$id"  # independent 4-arm probe + 84 native controls
python -B suite42.py check "$id"    # recompute pins, evidence hashes and control verdicts
```

`qualify` is mandatory. The empty patch must fail every regression and preserve every passing case. The reference must pass everything. Across the 42 tasks each control class covers 79 FAIL_TO_PASS and 5,341 PASS_TO_PASS IDs. The verifier uses the local SWE-bench parser, fixes incomplete diff context from the local test patch, recovers supported Django subtests only with matching traceback evidence, and checks exact expected IDs, parser success, report, reward and exit agreement. Inconsistent or incomplete evidence is not a grade. Do not suppress failed controls; investigate and create a new run after correcting the inputs. Keep the printed seal outside the output tree for independent comparison. These are drift checks, not tamper-proof signatures.

Only after approval of the commit, seal, budget and provider use:

```sh
python -B suite42.py run "$id" --pay
# After a stop, inspect evidence and confirm there are no orphaned containers, then:
python -B suite42.py resume "$id" --pay
python -B suite42.py report "$id"  # optional --out "$S42_RESULTS/export-$id"
```

Each paid invocation rechecks the seal and asks for the key via a masked Zenity dialog (300 s). Only the broker uses that key, in process memory; never supply it via arguments, environment, shell history, files, keyring or chat. Container clients see a dummy credential. The desktop environment is captured before host environment isolation. Do not run concurrent coordinators or reuse IDs. SIGINT/SIGTERM drains active attempts. On a hard kill, inspect and remove only confirmed orphaned study containers before resuming. An interrupted claim remains spent: the runner recovers a complete verified verdict when possible, otherwise records an ungraded error and retains known usage. Resume never discards an outcome.

An independent ledger records each claim before dispatch. A missing claim directory blocks resume and export. One automatic fresh retry is permitted only after journaled transient provider failure (timeout, connection reset/refused, temporary DNS failure, remote disconnect, incomplete response, HTTP 408, 429 or 5xx). TLS or certificate failures, permanent DNS failures, malformed HTTP, local resource exhaustion and unrecognized I/O failures never authorize a retry. A concurrent local error or non-transient provider error vetoes a retry even if a transient failure was also recorded. Every call must have completed or ended with an eligible transport error. Pending or aborted calls, malformed streams, explicit stream errors, invalid requests and reader faults veto a retry in either completion order. Delay is 30 s, or 60 s if **any** concurrent call returned HTTP 429, regardless of arrival order. No retry of a local solver pipe failure, grade, budget, human block, uncertain outcome or verifier error. Unrecoverable errors and exhausted retries drain the coordinator for inspection. Do not edit claims or evidence. A fresh study must start with `new` and must never merge old grades.

## Outputs and dashboard contract

Standalone export requires both `S42_RESULTS` and `S42_DATASET`. It rechecks the original probe files, claim ledger and private graded evidence against the pinned expected test IDs. Missing or inconsistent graded evidence blocks export. Charts mark incomplete studies whenever any planned slot lacks a final grade.

The **entire results directory is private**. Only the allow-listed `status.json` and reviewed files in `<id>/public/` are suitable for sharing. Never expose a directory listing, private controls, claims, patches, shell logs, provider data or runtime state.

- `<id>/status.json` is atomically replaced at creation, qualification, claim, broker journal update, completion and drain. Root fields: `run_id`, `model`, `labels`, `total` (504), `tasks` (42), `passes` (3), `phase` (`planned`, `qualified`, `running`, `drained`, `complete`), `started_at` (Unix seconds or null before paid launch), `updated_at`, `summary` keyed by arm, `slots`. Only a fully graded run is `complete`. If execution stops or ends with any ungraded slot, the phase is `drained`, even when no retry is available.
- Each slot has `arm`, `pass` (1–3), `task` (ordinal 1–42, **not** issue ID), `status` (`queued`, `running`, `passed`, `failed`, `budget`, `error`, `blocked`, `infra`), `attempts`, `elapsed` (solver seconds), `requests`, `input` (uncached), `output`, `cache_read`, `cache_write`, `cost` (catalog USD), `missing_usage`, `lower_bound`, `updated_at` (Unix seconds or 0 for untouched). Metrics include retries. Running elapsed is a snapshot, not a clock. Pending requests count as unknown until settled. A reader must treat a stale snapshot as stale, not as proof of activity.
- `public/summary.json`, `trials.json`, `trials.csv`, `chart.svg`, `cost.svg` and optional PNGs contain only this run. CSV has an attempt column; do not sum rows as slots. Original = first outcome. Final = last outcome, counting **all** attempts' usage, including failed calls. Both use the same fixed 126-slot denominator per arm; ungraded and not-run slots are disclosed and never credited. Never compare an incomplete study as a finished score. Costs use the sealed catalog rates per million tokens, not invoices. Missing usage does not erase a grade; affected costs and token totals are lower bounds.
