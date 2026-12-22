# License and attribution

Suite42 and its documentation are available under the [MIT License](LICENSE), copyright © 2026 Tanner Middleton. That grant includes the evaluator source adapted here from the author's earlier `pocket-swe-eval` work:

- Docker execution and synthetic transport from `runner`;
- session handling and accounting from `default16/runner`;
- Pi and Pocket adapters, task selection and environment mapping from `suite42`;
- parsing, controls and grading checks from `medium` and `suite42`.

The grant covers the material in this repository, not the separate earlier repository or the external inputs below. The results table reports aggregates from a fresh four-arm run. No previous grades are used to fill slots.

## Pi Pocket and Pi

[Pi Pocket](https://github.com/TannerMidd/pi-pocket) provides the launcher, configuration and APIs used by the Pocket and Roam adapters. Its MIT notice is reproduced below. [Pi](https://github.com/earendil-works/pi) packages `@earendil-works/pi-coding-agent`, `@earendil-works/pi-ai` and `@earendil-works/pi-durable` declare MIT at version 1.10.0. Supply these packages and the app separately. Their dependencies retain their own terms.

### Pi Pocket notice

```text
MIT License

Copyright (c) 2026 Tanner Middleton

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Benchmark, data and images

- [SWE-bench](https://github.com/SWE-bench/SWE-bench), [SWE-bench Verified](https://huggingface.co/datasets/princeton-nlp/SWE-bench_Verified), [Harbor](https://github.com/harbor-framework/harbor) and the [Harbor task conversion](https://github.com/harbor-framework/harbor-datasets/tree/c627b2132e02bb4eb09e27f0829440fce97b4651/datasets/swebench-verified) are separate works. Review their terms and those of the source projects ([Django](https://github.com/django/django), [SymPy](https://github.com/sympy/sympy), [xarray](https://github.com/pydata/xarray) and [pytest](https://github.com/pytest-dev/pytest)) before use. This is an independent subset evaluation, not an official Verified score.
- `manifest.json` identifies tasks, versions, base revisions, counts, file digests and compatible images. It does not include prompts, test inventories, test configurations, patches or reference answers. `grade.py` transforms local Harbor templates at run time. The SWE-bench parser runs in an external verifier image.
- Obtain [Docker](https://www.docker.com/legal/), registry access, the [SWE-bench images](https://hub.docker.com/u/swebench), and their contents under their respective terms. The generated Dockerfiles reference external components. This repository grants no rights to redistribute images, packages or benchmark data.

## Other dependencies and services

Node.js, Python, Git, npm, uv, Zenity and librsvg are separate tools. This repository supplies no runtime, container image, proprietary binary, account, subscription or API key. Review the [OpenCode Go](https://opencode.ai/go) terms and your rights to send issue text, repository content and tool output to the model provider before using paid mode.
