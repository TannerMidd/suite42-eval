"""Public Suite42 results. Only protocol identifiers and numeric trial data leave the runner."""

import csv
import json
import math
import shutil
import subprocess
import textwrap
from collections import Counter
from html import escape
from pathlib import Path


_METRICS = ("cost", "requests", "missing_usage", "seconds", "input", "output", "cache_read", "cache_write")
_STATES = ("graded", "infra", "budget", "human-block", "error", "not_run")
_NOTES = (
    "Base Pi uses 4 native CLI tools. Pocket and Roam use the same default tools via distinct APIs.",
    "Pocket bare uses the CLI system text and 4 Pi Durable tools. All optional modules are off.",
    "Original uses the first attempt. Final uses the last attempt and includes the cost and time of all attempts.",
    "Every planned slot counts. Missing usage makes reported costs and token counts lower bounds.",
)


def _key(slot):
    return slot["arm"], slot["pass"], slot["task"]


def _attempt(raw):
    status = raw["status"].lower().replace("_", "-")
    if status.startswith("infra"):
        status = "infra"
    elif status.startswith("budget"):
        status = "budget"
    elif status.startswith("human-block"):
        status = "human-block"
    elif status != "graded":
        status = "error"
    resolved = raw["resolved"]
    if (status == 'graded' and type(resolved) is not bool) or (status != 'graded' and resolved is not None):
        raise ValueError('only graded attempts have a boolean outcome')
    safe = {"status": status, "resolved": resolved}
    for name in _METRICS:
        value = raw[name]
        types = (int, float) if name in ("cost", "seconds") else (int,)
        if type(value) not in types or not math.isfinite(value) or value < 0:
            raise ValueError(f"invalid {name}")
        safe[name] = value
    return safe


def _trials(protocol, rows):
    planned = {}
    ordinals = {}
    for slot in protocol["slots"]:
        key = _key(slot)
        if key in planned or key[0] not in protocol["labels"]:
            raise ValueError("duplicate slot or unknown arm")
        task = ordinals.setdefault(key[2], len(ordinals) + 1)
        planned[key] = {"arm": key[0], "pass": key[1], "task": task, "attempts": []}
    for row in rows:
        trial = planned.get(_key(row))
        if trial is None or trial["attempts"]:
            raise ValueError("unplanned or duplicate row")
        attempts = [_attempt(a) for a in row["attempts"]]
        if not (len(attempts) == 1 or (len(attempts) == 2 and attempts[0]["status"] == "infra")):
            raise ValueError("expected one attempt or one infrastructure retry")
        trial["attempts"] = attempts
    return list(planned.values())


def _stats(trials, final):
    counts = Counter(dict.fromkeys(_STATES, 0))
    included = []
    solved = 0
    for trial in trials:
        attempts = trial["attempts"]
        if not attempts:
            counts["not_run"] += 1
            continue
        outcome = attempts[-1] if final else attempts[0]
        included.extend(attempts if final else [outcome])
        counts[outcome["status"]] += 1
        solved += outcome["status"] == "graded" and outcome["resolved"] is True
    totals = {name: sum(a[name] for a in included) for name in _METRICS}
    return {
        "slots": len(trials),
        "completed": len(trials) - counts['not_run'],
        "ungraded": len(trials) - counts['graded'] - counts['not_run'],
        "fully_graded": bool(trials) and counts['graded'] == len(trials),
        "resolved": solved,
        "accuracy": solved / len(trials) if trials else None,
        "statuses": dict(counts),
        "attempts": len(included),
        "usage_lower_bound": totals["missing_usage"] > 0,
        **totals,
    }


def _pair(trials):
    return {"original": _stats(trials, False), "final": _stats(trials, True)}


def _chart(summary, spending=False):
    parts = ['<rect width="100%" height="100%" fill="#ffffff"/>']
    y = 42

    def line(value, size=17, width=100, bold=False):
        nonlocal y
        for chunk in textwrap.wrap(value, width):
            weight = "bold" if bold else "normal"
            parts.append(f'<text x="32" y="{y}" font-size="{size}" font-weight="{weight}">{escape(chunk)}</text>')
            y += size + 9

    line('Estimated cost by attempt (USD)' if spending else 'Resolved tasks by attempt', 28, 53, True)
    final = summary['overall']['final']
    if not final['fully_graded']:
        line('INCOMPLETE — not a final comparison', 24, 58, True)
    line(f"{final['completed']}/{final['slots']} slots completed · {final['ungraded']} ungraded · "
         f"{final['statuses']['not_run']} not run", 18, 85, True)
    peak = max((pair['final']['cost'] for pair in summary['arms'].values()), default=0) or 1
    line(f'{summary["run_id"]}  /  {summary["model"]}', 17, 86)
    for arm, pair in summary["arms"].items():
        y += 20
        line(summary["labels"][arm], 20, 72, True)
        for stage, color in (("original", "#526780"), ("final", "#00766b")):
            stats = pair[stage]
            ratio = stats["accuracy"]
            pct = f"{ratio:.1%}" if ratio is not None else "N/A"
            count = f'{stats["resolved"]}/{stats["slots"]}'
            if spending:
                ratio = stats['cost'] / peak
                pct = ('≥ ' if stats['usage_lower_bound'] else '') + f"${stats['cost']:.3f}"
                count = f"{stats['requests']:,} calls"
            parts.extend([
                f'<text x="32" y="{y}">{stage.title()}</text>',
                f'<rect x="128" y="{y-15}" width="560" height="18" fill="#e8edf2"/>',
                f'<rect x="128" y="{y-15}" width="{560*(ratio or 0):.2f}" height="18" fill="{color}"/>',
                f'<text x="712" y="{y}" font-weight="bold">{pct}</text>',
                f'<text x="960" y="{y}" text-anchor="end">{count}</text>',
            ])
            y += 31
        stats = pair["final"]
        line(f"{stats['completed']}/{stats['slots']} slots completed · {stats['ungraded']} ungraded · "
             f"{stats['statuses']['not_run']} not run", 15)
        bound = "at least " if stats["usage_lower_bound"] else ""
        line(f'Cost: {bound}${stats["cost"]:.4f}    |    Requests: {stats["requests"]}    |    '
             f'Missing usage: {stats["missing_usage"]}    |    Time: {stats["seconds"]:.1f} s', 15)
    y += 24
    for note in summary["notes"]:
        line(note, 15, 104)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="992" height="{y}" viewBox="0 0 992 {y}">\n'
            '<g font-family="DejaVu Sans, sans-serif" font-size="17" fill="#172639">\n'
            + "\n".join(parts) + "\n</g></svg>\n")


def report(protocol, rows, out):
    """Write public files in out. Accuracy is a fraction of planned slots, or null for zero slots."""
    trials = _trials(protocol, rows)
    summary = {
        "run_id": protocol["run_id"],
        "model": protocol["model"],
        "labels": dict(protocol["labels"]),
        "notes": list(_NOTES),
        "overall": _pair(trials),
        "arms": {arm: _pair([t for t in trials if t["arm"] == arm]) for arm in protocol["labels"]},
    }
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    for name, data in (("summary", summary), ("trials", trials)):
        (out / f"{name}.json").write_text(json.dumps(data, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    with (out / 'trials.csv').open('w', newline='', encoding='utf-8') as stream:
        writer = csv.writer(stream)
        writer.writerow(['run_id', 'arm', 'pass', 'task', 'attempt', 'status', 'resolved', *_METRICS])
        for trial in trials:
            prefix = [protocol['run_id'], trial['arm'], trial['pass'], trial['task']]
            if not trial['attempts']:
                writer.writerow([*prefix, 0, 'not_run', '', *[''] * len(_METRICS)])
            for i, attempt in enumerate(trial['attempts'], 1):
                writer.writerow([*prefix, i, attempt['status'], attempt['resolved'], *[attempt[k] for k in _METRICS]])
    converter = shutil.which('rsvg-convert')
    for name in ('chart','cost'):
        svg = _chart(summary, spending=name == 'cost')
        (out / (name + '.svg')).write_text(svg, encoding='utf-8')
        png = out / (name + '.png')
        png.unlink(missing_ok=True)
        if converter:
            result = subprocess.run([converter], input=svg.encode(), capture_output=True, timeout=20, check=True)
            png.write_bytes(result.stdout)
    return summary
