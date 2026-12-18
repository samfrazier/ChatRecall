# Contributing to ChatRecall

Thank you for helping. The repository is private for now; this guide is ready for when it opens.

## Before you start

- **License:** ChatRecall is published under the [GNU AGPL, version 3 only](LICENSE). Contributions are
  accepted under the same license.
- **Contributor License Agreement:** before your first pull request is merged, please agree to the
  [CLA](CLA.md) by adding the comment it describes to your pull request. You keep the copyright in your
  work. The CLA lets the project ship its apps in app stores and offer other licenses as well.
- For anything larger than a small fix, please open an issue first so we can agree on the approach.

## Making a change

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/pytest
.venv/bin/ruff check . && .venv/bin/ruff format --check .
cargo fmt --check && cargo clippy && cargo test
```

- **License tag:** start every new `.py`, `.pyi` and `.rs` file with
  `# SPDX-License-Identifier: AGPL-3.0-only` (`//` instead of `#` in Rust). A test checks this.
- **Never use real chats or personal data** in code, tests, docs or comments. Use made-up examples.
- Keep the promises in the [design notes](docs/design.md): fully local, no telemetry, deletions really
  erase, incognito chats are left out of recall.

## Security problems

Please don't open a public issue for a security problem; contact the owner privately instead.
