# The first 100 goals

On [flintam.com/goal](https://flintam.com/goal/) you give FlintAM a goal in a small game and watch it think. Do its answers hold up when the goals come from other people instead of us? To find out, we count the first 100 goals that visitors choose. FlintAM passes if at least 90 of its 100 answers are right.

We fixed these rules before the page opened, and they never change.

1. The count starts on the day the page opens. Our own tries stay out, and so does the shop, because we tried its three goals ourselves.
2. A goal counts when the visitor has changed the game by hand first. We tried every goal on the starting games, so only a changed game is new to FlintAM and to us. A change that the page suggests isn't enough, and the goal can't be true already when the game starts.
3. The same goal in the same game counts once. At most five count from one visit and at most twenty from one day, so that no single person decides the result.
4. FlintAM is right when its way works in the real game the first time, or when it says there is no way and there really is none. Everything else is wrong, and so is "It isn't sure". A game ends only the way the visitor asks, never by itself.
5. When the 100 are in, we publish every goal and every answer. If fewer have come by March 31, 2027, we publish those and say that the question is still open.

## How we check an answer

FlintAM thinks with the rules it learned by playing each game. The real game has rules of its own, which FlintAM never reads. Both are in [the page's code](https://flintam.com/goal/js/rules.js).

The page runs in the visitor's browser, so the count doesn't rely on what a browser said. A script takes the goals in the order they came, with days in UTC, and lets FlintAM think about each one again. If FlintAM finds a way, the script plays it in the real game. If FlintAM says there is no way, the script looks at every situation the real game can reach. If a browser said something else, we find out why and publish both answers.

If we change how FlintAM thinks on the page, every goal is still judged by the version it was given to.

## What we keep

We keep the game as you changed it, your goal, FlintAM's answer, the number of moves and situations, when the goal first came in and how often. We keep nothing about you.

## Where the count stands

The page opened on December 25, 2026, and the count is running.
