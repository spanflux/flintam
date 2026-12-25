---
name: diff
description: Replay the recorded experiments and show which rules changed
argument-hint: [--config FOLDER] [--accept]
disable-model-invocation: true
---

Run `flint diff $ARGUMENTS`.

Show the user each rule and each record that changed, the experiments that show it, and anything it says it did not compare. Only add `--accept` if the user asks you to rewrite `behaviour.flint`. Never add `--allow-host` yourself.
