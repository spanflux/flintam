# How FlintAM works

FlintAM is an artificial mind that learns the rules of a small world by acting in it, and then invents new worlds by changing those rules. This page explains how it does that, what ideas it borrows from the brain, and how it relates to earlier work. The [results](results.md) page shows how well it works today, failures included.

## The loop

Everything FlintAM does follows one loop. It builds a model of the situation (understand), changes something in that model (imagine), runs the changed model forward to see what happens (test), picks what worked (choose), and keeps it for later (learn). Words play no part in it. FlintAM's model is a set of explicit rules you can print and read, and its thinking is the record of how those rules changed.

## The world it lives in

FlintAM's first world is a set of small grid games. Each game is a grid of coloured cells and five actions: up, down, left, right and act. Some games are written in FlintAM's [rule language](rule-language.md), a small language of pattern rules in the spirit of PuzzleScript, such as "when the player moves into a crate, the crate moves too". The rest, including every game in the blind tests, are written as plain Python, so they can use rules the language can't express. Either way, FlintAM never reads a game's code.

FlintAM sees only what a person playing the game would see: the grid of colour numbers before and after each action, and whether a level was won or lost. It is never told the rules, the names of things, or which colour is the player. The benchmark also shuffles the colours with every seed, so nothing FlintAM learned about a colour in one run carries over by accident.

## How it learns

FlintAM learns while it plays. After each action it compares what happened with what its rules predicted. Where they disagree, it is surprised, and it writes candidate rules around the cells that changed: short lines of one to three cells, at three levels of detail, from "exactly these objects" down to "only what changed". It also proposes rules that repeat until something blocks them (sliding on ice, say) and rules that move a second piece along with the player.

Candidates are judged against everything FlintAM has seen. A set of rules is run, with the real engine, on every stored step, and scored by how many cells it gets wrong. FlintAM keeps the rules it already believes unless they make things worse, adds the candidate that fixes the most wrong cells, prefers fewer and simpler rules when two fit equally well, and finally drops any rule that turned out not to be needed.

At the end of each try, FlintAM learns again with hindsight. Some things only make sense later: what lay under a moving piece shows up only once it moves away. Relearning over the whole try lets FlintAM keep an explanation that fits the past better than the one it formed step by step.

It also learns what winning and losing look like. Before its first win it guesses from rare things on screen; after a win it keeps the smallest set of conditions, such as "no gems left" or "the player is on the goal", that held when it won and never when it didn't. And it groups colours that behave the same way into one kind, so a rule learned for two shades of the player also covers a third.

What FlintAM carries from one game to the next is a library of roles found from behaviour, such as "moves with the arrows", "stops me", or "can be pushed". In a new game these come back as cheap first guesses, which still have to predict what FlintAM sees. So far the library has not measurably helped, and the results page says so.

## How it plays

Once its rules are good enough that it can win a level in its own model, FlintAM plans: it searches its learned game for a sequence of actions that reaches its learned win condition, and plays it. When the plan fails because its model was wrong, the surprise feeds back into learning. While it can't yet win in its own model, it explores, going for situations it hasn't tried.

## How it invents

To invent, FlintAM first learns a game and checks that its learned model can win every original level. Then it rewrites its model, one change at a time: one rule changed, one win condition changed, or one new way to lose. Each changed game needs levels, so FlintAM builds small ones from pieces of the levels it saw. A changed game is kept only if it gets three levels that pass every check:

- the new game can win them;
- the old game can't, neither FlintAM's learned version nor the real one, so the change actually matters;
- they take real thought: at least 8 moves, and random play rarely wins;
- the three levels need different numbers of moves.

The survivors are ranked by how deep they are and how rarely random play wins, and every rejected change is kept with its reason, so you can see what FlintAM considered and dropped. The result is a new game file you can play. In one example, FlintAM learned that walking into a door with a key opens it, and invented a game where a key breaks walls instead, so the doors become decoys.

## The ideas behind it

FlintAM is built on a few findings about how minds work.

Thinking does not run on language. Brain imaging shows that the regions that handle language are separate from those that handle reasoning, planning and problem solving (Fedorenko, Piantadosi and Gibson, [Language is primarily a tool for communication rather than thought](https://www.nature.com/articles/s41586-024-07522-w), Nature, 2024). So FlintAM thinks in a model of its world, and language can come later as an interface.

The brain predicts, but what it predicts is the world. A large body of work describes the brain as constantly predicting its next sensations and learning from the errors (Clark, [Whatever next? Predictive brains, situated agents, and the future of cognitive science](https://doi.org/10.1017/S0140525X12000477), Behavioral and Brain Sciences, 2013). FlintAM predicts the next state of its world after each action, and its surprises drive its learning.

People learn new things from a handful of examples, by building models that explain what they see (Lake, Ullman, Tenenbaum and Gershman, [Building machines that learn and think like people](https://doi.org/10.1017/S0140525X16001837), Behavioral and Brain Sciences, 2017). FlintAM aims for the same: a few tries per game, rules it can explain.

Creativity can also mean changing the rules of the space you work in. Margaret Boden calls this transformational creativity (Boden, The Creative Mind, 2004). FlintAM's inventions are exactly that: one rule of a learned world, changed on purpose.

## Related work and what is new

Several systems learn the rules of games or small worlds from play. EMPA learns theories of video games and plans with them ([Tsividis et al., 2021](https://arxiv.org/abs/2107.12544)). AutumnSynth synthesises programs that explain small interactive grid worlds ([Das et al., POPL 2023](https://doi.org/10.1145/3571249)). WorldCoder has a language model write a world model as code from interaction ([Tang, Key and Ellis, NeurIPS 2024](https://arxiv.org/abs/2402.12275)). Copycat ([Hofstadter and Mitchell](https://en.wikipedia.org/wiki/Copycat_(software))) and DreamCoder ([Ellis et al., PLDI 2021](https://doi.org/10.1145/3453483.3454080)) showed how concepts can be built and reused.

Other systems invent games. Ludi evolved board games from rule sets and produced Yavalath, one of the first computer-designed games to be published commercially ([Browne, Evolutionary Game Design, 2011](https://doi.org/10.1007/978-1-4471-2179-4)). ANGELINA designs complete video games, rules and levels together ([Cook, 2017](https://arxiv.org/abs/1707.09661)). GAVEL generates new board games with a language model and evolution ([Todd et al., NeurIPS 2024](https://arxiv.org/abs/2407.09388)).

One earlier system did both in another way. Conceptual Game Expansion ([Guzdial and Riedl, 2020](https://arxiv.org/abs/2002.09636)) learned the rules of existing games from gameplay video and made new games by combining and changing them. FlintAM learns by playing instead of watching, and it invents by rewriting rules it learned from its own play.

## What FlintAM is not

FlintAM is not a language model and does not compete with one. Language models are very good at many things; FlintAM reasons and creates differently, from an explicit model of its world. Whether any machine can have experience is an open scientific question, and we don't claim FlintAM does: see [SAFETY.md](../SAFETY.md).
