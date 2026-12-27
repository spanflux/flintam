# Frequently asked questions

## What is FlintAM trying to build?

FlintAM is a research prototype for an artificial mind that learns the rules of its world and rewrites them. It is not a general purpose chatbot, and its behaviour is meant to be studied through the experiments in this repository.

## How do I run the tests?

Install the development dependencies and run the test suite before changing the mind, scoring, or plugin code:

```bash
uv sync --extra dev
uv run pytest
```

If a test depends on optional services or credentials, note that in your report instead of sharing secrets.

## Where should new behaviour be documented?

Put user facing guidance in the README or `docs/`, and keep experiment evidence with the relevant files under `evidence/` or `scoreboard/`. A claim about improved behaviour should point to the run or test that supports it.

## What should I include in a bug report?

Include the commit you tested, your Python version, the exact command, and the smallest input that reproduces the problem. Remove API keys, tokens, and private data from logs before posting them.

## Where do safety concerns belong?

Read `SAFETY.md` first. Report a security vulnerability through the process in `SECURITY.md` rather than opening a public issue with exploit details.
