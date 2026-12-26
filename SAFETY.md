# Safety

FlintAM is a research project at an early stage, and it is built to be safe by design. This note says how, in plain terms.

## FlintAM acts only in the worlds it is given

FlintAM lives inside the worlds you hand it. In a grid game, it sees the frames, presses the five buttons (up, down, left, right and act) and can restart a level, and that is all it can do. It has no access to the internet, to files, or to anything outside the game it is playing.

When you give it a service to learn ([FlintAM finds out](docs/finds-out.md)), the service is its world. It makes only the calls your `flint.toml` allows, to that one service, runs the reset you set there before every try (the reset is yours, and FlintAM runs it as written: a `cmd:` reset runs that command on your machine), and stops at a call budget. It works only on local and test hosts unless you name another on the command line and type `yes`, and it never writes your tokens to a file. The [sandbox](docs/finds-out.md#the-sandbox) section lists every limit.

Every new kind of world, such as a spreadsheet or a physics simulation, is added on purpose and keeps the same boundary.

## It rewrites its world, never itself

When FlintAM invents, it changes rules of its own model of a world and checks the result inside that model. It never rewrites its own goals, its learning code or its limits. Inventions are new game files that a person can read, play and throw away.

## Its thinking is visible

FlintAM's rules are explicit and printable, and it keeps a record of what it believed and when it changed its mind (`uv run flint learn <game>` prints the rules and saves that record). We treat this as part of how the engine works: anyone can see why FlintAM did what it did.

## Is it conscious?

FlintAM borrows ideas from the brain's architecture. Whether any machine can have experience is an open scientific question. We don't claim FlintAM does.

## Reporting a concern

If you find a way FlintAM could act outside the worlds it is given, or any other safety problem, please open an issue. If it shouldn't be public, follow [SECURITY.md](SECURITY.md).
