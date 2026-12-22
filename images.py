"""Print a verifier-image Dockerfile for a manifest environment; do not pull or build anything."""
import argparse
import os
from pathlib import Path
import re
import shlex

from protocol import digest, require, tasks


def dockerfile(task, dataset):
    raw = (dataset / task['id'] / 'tests/test.sh').read_bytes()
    require(digest(raw) == task['sha256']['tests/test.sh'], 'Template mismatch')
    text = raw.decode().replace('\r\n','\n')
    metadata = re.search(r'# /// script\n.*?# ///\n', text, re.S)
    require(metadata, 'Missing parser dependency metadata')
    stub = metadata.group() + 'from swebench.harness.grading import get_logs_eval\n'
    arg = shlex.quote(stub.replace('\n', '\\n'))
    return f'''FROM {task['image']}
WORKDIR /testbed
RUN /opt/miniconda3/bin/python -m pip install --no-cache-dir --target /opt/eval uv==0.7.13
ENV PATH=/opt/eval/bin:$PATH UV_PYTHON=3.11
RUN printf '%b' {arg} > /parser.py
RUN uv run /parser.py && uv run --offline /parser.py'''


if __name__ == '__main__':
    environments = {t['id']: t for t in tasks() if t['environment'] == t['id']}
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('environment', nargs='?', choices=sorted(environments))
    args = parser.parse_args()
    if args.environment:
        print(dockerfile(environments[args.environment], Path(os.environ['S42_DATASET'])))
    else:
        print(*sorted(environments), sep='\n')
