# Contributing

Thank you for your interest in contributing to **Record-and-Run**! We welcome
issues, pull requests, and discussions.

## Contributor License Agreement

This project welcomes contributions and suggestions. Most contributions require
you to agree to a Contributor License Agreement (CLA) declaring that you have
the right to, and actually do, grant us the rights to use your contribution. For
details, visit <https://cla.opensource.microsoft.com>.

When you submit a pull request, a CLA bot will automatically determine whether
you need to provide a CLA and decorate the PR appropriately (e.g., status check,
comment). Simply follow the instructions provided by the bot. You will only need
to do this once across all repos using our CLA.

## Code of Conduct

This project has adopted the
[Microsoft Open Source Code of Conduct](https://opensource.microsoft.com/codeofconduct/).
For more information see the
[Code of Conduct FAQ](https://opensource.microsoft.com/codeofconduct/faq/) or
contact <opencode@microsoft.com> with any additional questions or comments.

## How to contribute

1. **File an issue** before starting non-trivial work so we can discuss the
   approach.
2. **Fork** the repository and create a topic branch from `main`.
3. **Make your changes** with clear, focused commits.
4. **Test locally** &mdash; run a record / generate / execute cycle on a small
   demo to make sure nothing is broken.
5. **Open a pull request** describing the motivation and the change.

## Development setup

Record-and-Run currently supports **Windows** only.

```bash
# 1. Create a Python environment (Python 3.10+ recommended)
conda create -n recordandrun python=3.10
conda activate recordandrun

# 2. Install dependencies
pip install -e .

# 3. Copy and edit the config
copy configs\config.template.yaml configs\config.yaml
# Edit configs/config.yaml with your LLM provider details

# 4. Try the CLI
python -m app.cli
```

## Coding conventions

- **Python style:** Follow [PEP 8](https://peps.python.org/pep-0008/). Prefer
  type hints on new public functions.
- **Imports:** Standard library first, then third-party, then local.
- **Docstrings:** Use short, descriptive docstrings on public classes and
  functions.
- **Comments:** Only comment code that benefits from clarification &mdash; do
  not narrate trivial logic.
- **License header:** Include the MIT license header at the top of every new
  source file (see existing files for the exact wording).

## Reporting issues

- For **security vulnerabilities**, please follow the process in
  [SECURITY.md](SECURITY.md). Do **not** open a public issue.
- For **bugs and feature requests**, open a GitHub issue with a clear
  reproduction or description.

## Project structure

See [README.md](README.md) for an architecture overview. Key directories:

| Path | Purpose |
|---|---|
| `src/recorder/` | Captures keyboard, mouse, and screenshots |
| `src/instructor/` | Converts events into a natural-language playbook |
| `src/actor/` | Executes the playbook autonomously (AgentR2 + grounder) |
| `src/llm/` | Multi-provider LLM client (LiteLLM) |
| `app/cli.py` | Command-line entry point |
| `configs/` | Provider configuration templates |

## Trademarks

See the trademark notice in [README.md](README.md#trademarks).
