"""An allow-listed, atomic view. This module never serializes the private rows themselves."""
from collections import Counter
import threading
import time

from protocol import save
from wire import metrics


class Feed:
    def __init__(self, root, protocol, rows):
        self.path = root / 'status.json'
        self.lock = threading.Lock()
        self.labels = protocol['labels']
        self.meta = dict(run_id=protocol['run_id'], model=protocol['model'], labels=self.labels,
                         total=len(protocol['slots']), tasks=42, passes=3)
        self.slots = []
        ordinals = {}
        for i, s in enumerate(protocol['slots']):
            task = ordinals.setdefault(s['task'], len(ordinals)+1)
            slot = {'arm': s['arm'], 'pass': s['pass'], 'task': task, 'updated_at': 0}
            self.slots.append(slot)
            attempts = rows[i]['attempts'] if i in rows else []
            self.update(i, attempts)

    def update(self, i, attempts, current=None):
        slot = self.slots[i]
        if current is not None:
            status = 'running'
        elif not attempts:
            status = 'queued'
        else:
            last = attempts[-1]
            status = {'graded': 'passed' if last['resolved'] else 'failed', 'human-block': 'blocked',
                      'budget': 'budget', 'error': 'error', 'infra': 'infra'}[last['status']]
        values = attempts + ([current] if current is not None else [])
        totals = {k: sum(a[k] for a in values) for k in metrics([])}
        slot.update(status=status, attempts=len(values), elapsed=round(sum(a['seconds'] for a in values), 3),
                    lower_bound=bool(totals['missing_usage']), **totals)
        if values:
            slot['updated_at'] = values[-1].get('ended_at', time.time())

    def finish(self):
        graded = self.slots and all(s['status'] in ('passed', 'failed') for s in self.slots)
        self.refresh('complete' if graded else 'drained')

    def refresh(self, phase, idx=None, attempts=None, current=None):
        with self.lock:
            if idx is not None:
                self.update(idx, attempts, current)
            summaries = {}
            for arm in self.labels:
                group = [s for s in self.slots if s['arm'] == arm]
                totals = {k: sum(s[k] for s in group) for k in (*metrics([]), 'attempts', 'elapsed')}
                summaries[arm] = dict(total=len(group), statuses=Counter(s['status'] for s in group),
                                      lower_bound=bool(totals['missing_usage']), **totals)
            paid = self.path.parent / 'paid.json'
            start = paid.stat().st_mtime if paid.is_file() else None
            save(self.path, dict(**self.meta, updated_at=time.time(), started_at=start, phase=phase,
                                 summary=summaries, slots=self.slots))
