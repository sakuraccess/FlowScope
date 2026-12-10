# Third-party notices

FlowScope's own code and documentation are licensed under the [MIT licence](LICENSE).
The third-party materials listed below retain their respective licences and
copyright notices. Their inclusion does not imply endorsement of FlowScope.

## SWE-bench-Live and task materials

The task records in `datasets/instances/` are derived from
[SWE-bench-Live](https://github.com/microsoft/SWE-bench-Live) and its
[dataset](https://huggingface.co/datasets/SWE-bench-Live/SWE-bench-Live).
SWE-bench-Live is distributed under the MIT licence (Copyright (c) Microsoft
Corporation); see [its licence text](LICENSES/SWE-bench-Live-MIT.txt).

FlowScope selected three records, added task instructions and study-specific
metadata, and removed one malformed pass-to-pass entry from the Haystack
record. The issue statements and upstream code and test patches originate
from their respective projects and are attributable to their authors and
contributors under the projects' own terms. The projects use the Apache
License 2.0; a [copy of the licence](LICENSES/Apache-2.0.txt) is included.

| Upstream project | Issue and pull request | Project licence |
|---|---|---|
| Falcon (Falcon contributors) | [Issue 2243](https://github.com/falconry/falcon/issues/2243), [PR 2450](https://github.com/falconry/falcon/pull/2450) | [Apache-2.0](https://github.com/falconry/falcon/blob/master/LICENSE) |
| Haystack (Copyright 2021 deepset GmbH and contributors) | [Issue 9612](https://github.com/deepset-ai/haystack/issues/9612), [PR 9688](https://github.com/deepset-ai/haystack/pull/9688) | [Apache-2.0](https://github.com/deepset-ai/haystack/blob/main/LICENSE) |
| Hugging Face Datasets (Hugging Face Datasets contributors) | [Issue 7515](https://github.com/huggingface/datasets/issues/7515), [PR 7522](https://github.com/huggingface/datasets/pull/7522) | [Apache-2.0](https://github.com/huggingface/datasets/blob/main/LICENSE) |

## Fonts and dependencies

- Source Sans 3, Source Serif 4 and Source Code Pro (Adobe): the bundled fonts
  retain their [SIL Open Font License 1.1 and copyright notices](app/public/fonts/OFL.txt).
- The interface dependencies are identified in [app/package.json](app/package.json)
  and [app/package-lock.json](app/package-lock.json). Their respective licences
  and notices apply.
- Claude Code, the base container images and other software installed during
  image builds are subject to their own upstream terms.
