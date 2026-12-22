"""Record `flint demo` as an animated terminal picture for the README.

    uv run python docs/demo/make_svg.py

It runs the demo for real, then writes docs/demo/flint-demo.svg: the command is
typed, the output appears section by section, holds, and starts again. The
learning pause is shortened (the real run takes about 20 seconds); the text is
the run's own output, with the temporary folder shown as flint-demo."""
from __future__ import annotations

import html
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).parent
FONT = 13.0
CHAR = FONT * 0.6          # monospace advance
LINE = FONT * 1.45
PAD = 18
COMMAND = "uv run flint demo"

DEEP, TEXT, DIM, RULE, SPARK, WHITE = "#081a15", "#b9cdc2", "#8fa89b", "#7cf2a4", "#ff7a2f", "#ffffff"


def run_demo() -> list[str]:
    with tempfile.TemporaryDirectory() as tmp:
        out = subprocess.run([sys.executable, "-m", "flint.cli", "demo", "--out", tmp],
                             capture_output=True, text=True, check=True).stdout
        return out.replace(tmp, "flint-demo").rstrip("\n").splitlines()


def colour(line: str) -> tuple[str, str]:
    s = line.strip()
    if re.match(r"\d  ", line):
        return RULE, "600"
    if s.startswith(("crash ", "broken ", "after ")):
        return SPARK, "400"
    if s.startswith(("call ", "case ", "else", "before ", "outcome ", "unreachable ")) or set(s) <= set("#.*ABo@"):
        return WHITE, "400"
    if s.startswith(("Saved from", "The rules and", "Imagine your", "Learn your")):
        return DIM, "400"
    return TEXT, "400"


def timeline(lines: list[str]) -> list[float]:
    """When each output line appears, in seconds from the start."""
    t, at = 1.0 + 0.06 * len(COMMAND) + 0.5, []
    for i, line in enumerate(lines):
        if re.match(r"1  ", line):
            t += 2.6               # learning: about 11 s, shortened
        elif re.match(r"2  ", line):
            t += 2.0               # imagining: about 10 s, shortened
        elif re.match(r"[3]  ", line) or line.startswith("The rules and"):
            t += 1.2
        t += 0.07
        at.append(t)
    return at


def svg(lines: list[str]) -> str:
    at = timeline(lines)
    hold = 9.0
    total = at[-1] + hold
    cols = max(len(l) for l in lines + ["$ " + COMMAND])
    width = int(PAD * 2 + cols * CHAR)
    height = int(PAD * 2 + 30 + (len(lines) + 1) * LINE)
    pct = lambda s: f"{100 * s / total:.3f}%"

    css = [f"text{{font:{FONT}px ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;white-space:pre}}",
           f".l{{opacity:0;animation:{total:.2f}s linear infinite}}"]
    body = []
    y = PAD + 30 + LINE
    # the typed command: one clip rectangle that widens character by character
    typed = 1.0 + 0.06 * len(COMMAND)
    steps = len(COMMAND)
    css.append(f"@keyframes cmd{{0%{{width:{2 * CHAR:.1f}px}}{pct(1.0)}{{width:{2 * CHAR:.1f}px}}"
               f"{pct(typed)}{{width:{(2 + steps) * CHAR:.1f}px}}100%{{width:{(2 + steps) * CHAR:.1f}px}}}}")
    css.append(f"#cmdclip rect{{animation:cmd {total:.2f}s steps({steps}) infinite}}")
    body.append(f'<clipPath id="cmdclip"><rect x="{PAD}" y="{y - LINE}" height="{LINE * 1.2:.1f}" width="0"/></clipPath>')
    body.append(f'<text x="{PAD}" y="{y:.1f}" clip-path="url(#cmdclip)"><tspan fill="{RULE}">$ </tspan>'
                f'<tspan fill="{WHITE}">{html.escape(COMMAND)}</tspan></text>')
    for i, (line, t) in enumerate(zip(lines, at)):
        y += LINE
        if not line.strip():
            continue
        fill, weight = colour(line)
        css.append(f"@keyframes a{i}{{0%,{pct(t - 0.001)}{{opacity:0}}{pct(t)},99.5%{{opacity:1}}100%{{opacity:0}}}}")
        body.append(f'<text class="l" style="animation-name:a{i}" x="{PAD}" y="{y:.1f}" fill="{fill}" '
                    f'font-weight="{weight}">{html.escape(line)}</text>')
    dots = "".join(f'<circle cx="{PAD + 6 + 18 * k}" cy="{PAD + 4}" r="5.5" fill="{c}"/>'
                   for k, c in enumerate(("#ff5f57", "#febc2e", "#28c840")))
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
            f'viewBox="0 0 {width} {height}" role="img" aria-label="flint demo: FlintAM learns a sample '
            f'orders API, imagines a rule change, and shows a game it invented">\n'
            f'<style>{"".join(css)}</style>\n'
            f'<rect width="100%" height="100%" rx="12" fill="{DEEP}"/>\n{dots}\n' + "\n".join(body) + "\n</svg>\n")


if __name__ == "__main__":
    lines = run_demo()
    (HERE / "flint-demo.svg").write_text(svg(lines))
    print(f"wrote {HERE / 'flint-demo.svg'} ({len(lines)} lines)")
