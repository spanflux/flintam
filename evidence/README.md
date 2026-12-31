# Evidence

The files behind every number on the [results](../docs/results.md) page. The result files of the games are JSON, one entry per game, player, setting and seed, with every level's tries, moves and score. To print one as a table:

```bash
uv run python -c "from flint.bench.report import read_results, table; print(table(read_results('evidence/blind2/results.json')))"
```

## blind2: the second blind test

- [results.json](blind2/results.json): Flint (blank and library), the explorer and the random player on the ten blind-test games, 5 seeds each. Run on 2026-12-09 on the code of Dec 9, 2026.
- [first-run.json](blind2/first-run.json): the first time Flint played these games, earlier on 2026-12-09, on the code from before the final review and its fixes. Every run learned or failed the same way as in results.json; scores differ a little, and 8 runs were cut short by the safety time limit on a busy machine (1 in results.json).
- [brief.md](blind2/brief.md): the brief the games' author, an AI coding agent, worked from.
- [fingerprints.txt](blind2/fingerprints.txt): the SHA-256 of each game file as frozen on 2026-12-09, before Flint played them. `tests/test_evidence.py` checks the files in the repository still match.

## heldout: the held-out test games

- [results.json](heldout/results.json): the same players on bridge, balloons, miner, switchdoor and portals, 5 seeds each. Run on 2026-12-09 on the code of Dec 9, 2026.

## hardtest: the first hard test

- [2026-12-08.json](hardtest/2026-12-08.json): the first blind test as it was recorded on 2026-12-08, on the code of that day, including 41 runs that were cut short at the time.
- [now.json](hardtest/now.json): Flint, blank, on the same ten games with the code of Dec 9, 2026. These games became Flint's practice set after the first test, so this file measures progress on known games.

## invented: games Flint invented

The 40 invention runs of 2026-12-10 (8 games, seeds 0 to 4, 600 seconds of work each, timed by Flint's count of its work so a rerun gives the same games). Each run has a report (`<game>-s<seed>-<time>.json`) with the change Flint kept, or, when it kept none, every change it tried and why each was rejected. Rocks seed 3 has none: Flint never won its second level, so it had no model solid enough to rewrite and stopped before inventing. The 23 runs that invented a game also have the game itself (`.flint`), which you can play:

```bash
uv run flint play evidence/invented/keys-s0-20261210-002739.flint
```

`tests/test_evidence.py` checks that every level of every invented game can be won.

## software: the sample services

The three sample services of the [software benchmark](../docs/results.md#software-benchmark), in `src/flint/bench/services/`.

- [brief.md](software/brief.md): the brief the services' author, an AI coding agent, worked from, word for word except an internal note dropped from its first lines.
- [FINGERPRINTS](software/FINGERPRINTS): the SHA-256 of each service file as frozen on 2026-12-10, before Flint ran on them. `tests/bench/test_software.py` checks the files in the repository still match.
- [goals.json](software/goals.json) and [goals-short.json](software/goals-short.json): the goal test, after lessons of 1,000 calls and of 150 calls (2 seeds each). For each goal: what FlintAM said, the way it took, its tries and experiments, and whether that was right. Run on 2026-12-25 with version 0.1.13.
- [goals-spree.json](software/goals-spree.json): goals in Spree 6.1.1, an open-source shop, in a test copy on our own computer. For each goal: how many of its tries there FlintAM remembered, what it said, whether the shop agreed, the way it took, and the way that a later try in the recording had taken. Run on 2026-12-25 with the code as it was a few hours before version 0.1.13. Nine of these goals were asked again with nearly all of the later repairs in, and went exactly the same way.
- [goals-spree-0.1.14.json](software/goals-spree-0.1.14.json): the same 102 goals in the same test copy of Spree, asked again of version 0.1.14 as published. Run on 2026-12-26.
- [goals-spree-0.1.14-checks.json](software/goals-spree-0.1.14-checks.json): each different way that 0.1.14 found there, 49 in all, made once more without FlintAM, with what the goal's field held before and after. Run on 2026-12-26.
- [goals-spree-checks.json](software/goals-spree-checks.json): what stands behind the other sentences about Spree on the results page. The 75 goals of the first test there, FlintAM's way to each of the 41 different goals it reached in the second, made once more without FlintAM, and the nine goals asked again. Run on 2026-12-25.
- [questions-8-seeds.json](software/questions-8-seeds.json): the question test over eight seeds. Run on 2026-12-24 with version 0.1.11.
- [release-questions.json](software/release-questions.json): the question test over three seeds, with a second run from memory. Run on 2026-12-15.
- [release-software.json](software/release-software.json): the bugs that FlintAM and Schemathesis found, over five seeds with 1,000 calls each.
- [release-experience-3.json](software/release-experience-3.json): learning a third service with the rule shapes of two others, over three seeds.
- [agent-release.json](software/agent-release.json): the bugs a coding agent found with and without FlintAM's rules file, over three seeds. Run on 2026-12-21 with version 0.1.2. [agent-3-flint.json](software/agent-3-flint.json) and [agent-3-alone.json](software/agent-3-alone.json) hold an earlier run, of 2026-12-10.
