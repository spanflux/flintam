# Troubleshooting

Use this guide to narrow down FlintAM installation, runtime, evidence and scoreboard problems before opening an issue.

## Record the context first

- Note the commit, operating system, Python version and how you installed the project.
- Say whether you ran the library, a plugin or skill integration, the GitHub Action, or a local experiment.
- Keep API keys, Supabase credentials, private evidence and personal data out of logs and screenshots.
- Reduce the problem to the smallest command, input or test that still fails.

## Installation and import problems

- Confirm the Python version matches `pyproject.toml` and reinstall from the locked dependencies if imports look inconsistent.
- Check that you are running commands from the repository root and using the intended virtual environment.
- If an optional integration is missing, verify that its extra or plugin was installed rather than assuming the core package includes it.

## Unexpected learning or scoring results

- Record the seed, configuration, input data version and number of steps. Small changes can produce different trajectories.
- Compare the evidence and scoreboard artefacts from the same run, not files left over from an earlier experiment.
- Run the relevant test or a shorter deterministic example before changing thresholds or rules.
- State the invariant or expected behaviour you relied on, with a link to the relevant document in `docs/` when possible.

## Reporting a problem

Include the command, configuration with secrets removed, expected result, actual result and first relevant error lines. Follow SECURITY.md for vulnerabilities and SAFETY.md for safety concerns that should not be posted as ordinary public issues.
