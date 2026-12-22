# Suite42

Suite42 measures how efficiently four coding harnesses solve the same issues:
**42 SWE-bench Verified issues × 4 harnesses × 3 passes**. The model and budgets
stay fixed. We measure estimated cost per task and per solve, token and cache
use, API requests, and solver wall time.

## Efficiency results

| Harness | USD/task | USD/solve | Requests | Tokens | Mean time | Solved |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Base Pi | 0.009403\* | 0.011392\* | 1,698 | 41.67M\* | 89.9 s | 104/126 |
| Pi Pocket | 0.010907\* | 0.013343\* | 2,065 | 59.97M\* | 105.9 s | 103/126 |
| Pocket bare | 0.009176 | 0.011117 | 1,858 | 40.53M | 82.5 s | 104/126 |
| Pi Roam | 0.010947\* | 0.013793\* | 2,006 | 63.46M\* | 106.4 s | 100/126 |

Pocket bare had the lowest estimated cost per solve and shortest mean time.
Base Pi made the fewest requests. Both solved 104 of 126 trials.

- **Per task** divides total cost by all 126 trials. **Per solve** divides the same total, including failed trials, by the number solved.
- Requests and tokens are totals per harness. Tokens include cache reads. Mean time excludes grading.
- **\* Lower bound.** Usage was missing for 5 of 7,627 requests: Base Pi 1, Pi Pocket 2, Pi Roam 2. Costs use catalog prices, not invoices.

All 504 fresh trials were graded without retries. The three passes repeat the
same 42 issues, 31 from Django. This is not a full Verified score or a general ranking.

[Results poster with cache breakdown and repeatability (PNG)](results/suite42-fresh-4arm-poster.png) · [SVG](results/suite42-fresh-4arm-poster.svg)

## Quick start

From the repository root on Linux with Python 3.12+ and Node.js, check the
harness and print the plan. No Docker, dataset or API key is needed.

```sh
python -B -m unittest discover
for f in adapter/*.mjs; do node --check "$f" || exit 1; done
S42_COMMIT=ea3460292159c40179c2007ea294a02b15674e14 python -B suite42.py plan
```

For a full run, [prepare the clients, dataset and Docker images](docs/SETUP.md).
Then check all four clients and run the 84 offline grading controls:

```sh
python -B suite42.py probe
id=$(python -B suite42.py new | awk '/^Run:/ {print $2}')
printf 'Run ID: %s\n' "$id"
python -B suite42.py qualify "$id"
python -B suite42.py check "$id"
```

After checking the run ID, seal and budget, start the paid run in the same
shell. Enter the key only in the masked desktop dialog. **There is no dollar cap.**

```sh
python -B suite42.py run "$id" --pay
python -B suite42.py report "$id"
```

## Harnesses and limits

- **Base Pi:** Pi CLI 1.10.0 with its native prompt and four coding tools.
- **Pi Pocket:** the standard Pocket session API with desktop defaults.
- **Pocket bare:** the same Pocket session API with optional modules off, CLI system text and four Pi Durable tools. Its tool schemas differ from the CLI’s.
- **Pi Roam:** the local API of the frozen Roam development build, with no remote worker.

All four used `opencode-go/deepseek-v4.1-flash` with high reasoning, up to
80 requests per attempt, 384,000 output tokens per completion and 45 minutes
of solver time per attempt.

The three non-CLI arms shared development build `ea346029`. Only the Roam arm
used the Roam API. Pi Pocket `v0.36.12` lacks that API, and `v0.37.0-beta.1`
contains no Roam code. [Using a different build](docs/SETUP.md#clients) changes the comparison.

[MIT license](LICENSE) · [Credits and external terms](NOTICES.md)
