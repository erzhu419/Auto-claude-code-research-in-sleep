---
name: gpt-image-figure
description: "Generate publication-quality intuition figures via a dual-prompt-designer workflow (Claude vs. gpt-5.5), rendered by gpt-image-2. Use when the user says '画图', '做 intuition 图', 'visual abstract', 'paper figure via GPT', or has a conceptual figure brief and wants A/B prompt-design comparison. Distinct from `paper-illustration` (Gemini/paperbanana stack, iterative review loop) — this skill is one-shot per prompt, two prompts in parallel, user picks."
argument-hint: "[path-to-figure-brief.md | concept-description]"
allowed-tools: Bash(*), Read, Write, Edit, Glob
---

# GPT-Image Figure: Dual-Designer Intuition-Figure Workflow

Generate conceptual / intuition figures for a paper using the **GPT stack**
(gpt-5.5 + gpt-image-2) via an OpenAI-compatible proxy, with a **dual
prompt-designer** workflow: Claude writes one image prompt, gpt-5.5
writes another, and gpt-image-2 renders both. The user picks per figure.

## When to Use This Skill

**Use `gpt-image-figure`** when:
- You have a conceptual brief (metaphor, intuition, visual abstract) and
  want a publication-ready render without running a 5-iteration review loop
- You want an A/B comparison between a context-aware Claude prompt and a
  context-light gpt-5.5 prompt, to pick the better metaphor per figure
- Your credentials are on the GPT stack (`GPT5_API_KEY`) rather than the
  Gemini stack
- The figure is a single idea, not a multi-component architecture diagram

**Do NOT use for:**
- Formal architecture / workflow diagrams with arrow-correctness
  requirements → use `paper-illustration` (Gemini iterate-until-score-9
  loop) or `figure-spec` (deterministic JSON → SVG)
- Statistical plots with precise numbers → use `paper-figure` (matplotlib)
- Quick state-machine / flowchart → use `mermaid-diagram`

**Key difference from `paper-illustration`**: this skill does NOT loop
until a score ≥ 9. Instead it produces TWO candidates in one shot and
relies on human picking. Best for intuition figures where artistic
judgement matters more than arrow-correctness.

## Setup

Requires environment variables for an OpenAI-compatible endpoint that
proxies both `gpt-5.5` (chat) and `gpt-image-2` (image):

```bash
export GPT5_API_KEY="sk-..."
export GPT5_BASE_URL="https://<proxy>/v1"    # e.g. ruoli.dev/v1
```

Verify both models are accessible:

```python
from openai import OpenAI
c = OpenAI(base_url=os.environ["GPT5_BASE_URL"],
           api_key=os.environ["GPT5_API_KEY"])
# Chat probe
r = c.chat.completions.create(model="gpt-5.5",
    messages=[{"role": "user", "content": "reply PING"}],
    max_tokens=5)
assert r.choices[0].message.content.strip() == "PING"
# Image probe
img = c.images.generate(model="gpt-image-2",
    prompt="a simple red circle on white",
    size="1024x1024", n=1)
assert img.data[0].b64_json or img.data[0].url
```

## Workflow

### Step 1 — Write the concept brief

For each figure create a concept brief listing:

1. **Title / label** (what `\label{fig:X}` would be)
2. **One-line claim the figure must land** (what the reader takes away)
3. **Key visual elements** (metaphor options: sieve, ladder, Galton board,
   onion shell, pipeline, river, etc.)
4. **Data grounding** (specific labels, numbers, colors that must appear)
5. **Where it goes in the paper** (caption anchor, narrative purpose)

This brief is reused by both designers. Keep it under 250 words so the
designer models have room to produce a concrete image prompt.

### Step 2 — Run the two designers in parallel

Both call `gpt-image-2` with a single prompt; the prompts come from
different authors.

#### Designer A (Claude, context-aware)

You (the agent running this skill) have read the paper and know the
narrative. You advantage is **specific grounding**: real labels, the
paper's actual architecture, the correct color/shape metaphor for this
specific narrative. Write a 250-350-word image prompt directly — do not
delegate prompt authorship to gpt-5.5 for this pass.

Use the brief at `$ARGUMENTS` (if a path was given) or the one the user
just typed. Save the prompt to `figs/_prompts/{slug}_claude.md` as a
record. Save the rendered PNG to `figs/{slug}_claude.png`.

#### Designer B (gpt-5.5, context-light)

Pass the concept brief to gpt-5.5 as a design-brief and ask it to write
the image prompt. This produces a more neutral, aesthetics-first prompt
that is useful as a baseline / alternative.

Save the prompt to `figs/_prompts/{slug}_gpt55.md`. Save the rendered
PNG to `figs/{slug}_gpt55.png`.

### Step 3 — Show both candidates to the user

Display both `{slug}_claude.png` and `{slug}_gpt55.png` side by side.
For each figure, annotate one concrete strength per candidate so the
user can pick informedly. Common patterns:

| Candidate often wins on | Candidate often loses on |
|---|---|
| Claude | specific grounding, paper-internal metaphor match, narrative climax |
| gpt-5.5 | label legibility, cleaner whitespace, generic-aesthetic polish |
| Tie | complex multi-panel layouts; both may fail text rendering on small labels |

### Step 4 — Install the picks

For each figure the user picks:

1. Rename the losing candidate to `{slug}_<loser-tag>.png` for
   preservation (e.g. `{slug}_gpt55.png` if Claude won). Rename the
   winner to the canonical `{slug}.png`.
2. Insert a `\\includegraphics[...]{figs/<slug>.png}` into the paper at
   the planned caption anchor.
3. Write the caption. The caption carries numerical facts that
   `gpt-image-2` renders unreliably — always restate key numbers in the
   caption rather than trusting them to appear in-image.

## Prompt-Design Tips Distilled From Practice

### What gpt-image-2 is good at
- Soft pastel palettes, flat-vector aesthetic, Distill.pub / 3Blue1Brown look
- Single clear metaphor (one sieve, one board, one onion, one pipeline)
- Large labels (≥14pt equivalent in final render)
- White backgrounds, no ambient texture
- Iconography: gavels, cubes, histograms, microscopes, arrows, funnels
- Time-lapse layouts (left→right stage progressions)

### What gpt-image-2 is bad at
- Exact decimal numbers (`0.43` often renders as `0.4J`, `0.4S`, etc.)
- Specific font choice (your request is a hint, not a guarantee)
- Dense tables / grids with more than ~12 cells
- Multi-language or CJK text
- Thin hairline arrows (pick thick-arrow style)

### Mitigations
- Put exact numbers in the LaTeX caption, not the image
- Use ranges / bars / relative positions for numerical grounding
- Limit each image to ONE central metaphor, not mixed
- Pick an established visual genre (Galton board, stacked bar, onion
  shell, pipeline boxes) — established patterns render more reliably

### Landscape-vs-portrait sizing

| `size` | Use for |
|---|---|
| `"1024x1024"` | square figures: metaphor-as-single-scene (Galton board, single bullseye) |
| `"1024x1536"` | portrait pipelines, stacked ladders, waterfall filters |
| `"1536x1024"` | wide layouts: 4-phase timelines, left-right decompositions, pipelines |

## Reference Implementation

Save as `paper/generate_figure.py` in the paper's root:

```python
"""Dual-designer figure generation using gpt-5.5 + gpt-image-2.

Usage:
  python generate_figure.py --slug decomposition \\
    --brief briefs/decomposition.md \\
    --size 1536x1024
"""
import argparse
import base64
import os
import sys
import time
from pathlib import Path

from dotenv import load_dotenv
from openai import OpenAI

# Load env from paper-root / project-root .env files
for candidate in (Path(".env"), Path("../.env"), Path("../../.env")):
    if candidate.exists():
        load_dotenv(candidate)

client = OpenAI(
    base_url=os.environ["GPT5_BASE_URL"],
    api_key=os.environ["GPT5_API_KEY"],
)


def render_image(prompt: str, size: str, out_path: Path) -> None:
    """Call gpt-image-2 and save the result."""
    t0 = time.time()
    resp = client.images.generate(
        model="gpt-image-2", prompt=prompt, size=size, n=1,
    )
    d = resp.data[0]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if d.b64_json:
        out_path.write_bytes(base64.b64decode(d.b64_json))
    elif d.url:
        import urllib.request
        urllib.request.urlretrieve(d.url, out_path)
    else:
        raise RuntimeError(f"gpt-image-2 returned neither b64 nor url: {vars(d)}")
    print(f"  rendered → {out_path} ({out_path.stat().st_size} B, "
          f"{time.time()-t0:.0f}s)")


def gpt55_design_prompt(brief: str) -> str:
    """Ask gpt-5.5 to turn a brief into a text-to-image prompt."""
    meta = (
        "You design a scientific-paper intuition figure. From the brief "
        "below, write a single text-to-image prompt (under 350 words) "
        "that gpt-image-2 can render directly. Be concrete about layout, "
        "visual elements, typography, and palette. Output ONLY the prompt; "
        "no preamble, no explanation, no multiple drafts.\n\nBrief:\n"
        + brief
    )
    r = client.chat.completions.create(
        model="gpt-5.5",
        messages=[{"role": "user", "content": meta}],
        max_tokens=1200, temperature=0.3,
    )
    return r.choices[0].message.content.strip()


def claude_design_prompt(brief: str) -> str:
    """
    Placeholder. In real use, Claude (the agent running this skill)
    writes this prompt directly, using paper context that gpt-5.5 does
    not have. The function below returns a minimal fallback so the
    script is runnable standalone; override with the Claude prompt
    in the Edit step of the skill.
    """
    return (
        "Scientific intuition figure, clean flat-vector aesthetic, "
        "white background, soft pastel palette, sans-serif typography. "
        "Place the elements described in the following brief:\n\n" + brief
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--slug", required=True, help="figure id, e.g. 'decomposition'")
    ap.add_argument("--brief", required=True, help="path to concept brief md")
    ap.add_argument("--size", default="1024x1024",
                    choices=["1024x1024", "1024x1536", "1536x1024"])
    ap.add_argument("--only", default="both", choices=["both", "claude", "gpt55"])
    ap.add_argument("--out-dir", default="figs", help="output figs/ dir")
    ap.add_argument("--prompt-dir", default="figs/_prompts")
    args = ap.parse_args()

    brief = Path(args.brief).read_text()
    out_dir = Path(args.out_dir)
    prompt_dir = Path(args.prompt_dir)
    prompt_dir.mkdir(parents=True, exist_ok=True)

    if args.only in ("both", "claude"):
        print(f"\\n[A] Claude-designed (agent-authored at edit time)")
        prompt = claude_design_prompt(brief)
        (prompt_dir / f"{args.slug}_claude.md").write_text(prompt)
        render_image(prompt, args.size,
                      out_dir / f"{args.slug}_claude.png")

    if args.only in ("both", "gpt55"):
        print(f"\\n[B] gpt-5.5-designed")
        prompt = gpt55_design_prompt(brief)
        (prompt_dir / f"{args.slug}_gpt55.md").write_text(prompt)
        render_image(prompt, args.size,
                      out_dir / f"{args.slug}_gpt55.png")


if __name__ == "__main__":
    main()
```

## Concept Brief Template

Save at `briefs/<slug>.md`:

```markdown
# <slug>: <one-line figure title>

## Claim
<one sentence: what does a reader take away from this figure?>

## Paper context
<2-3 lines: where does this figure live in the paper, what §, what claim
is it supporting. Cite the paper's own terminology.>

## Visual concept
<the metaphor choice: sieve / Galton board / ladder / onion shell /
pipeline / time-lapse. Why this metaphor for this claim specifically.>

## Must-show elements
- Element 1 (with color / position)
- Element 2
- ...

## Must-not-show
- Exact decimal numbers (put these in caption, not image)
- Multi-paragraph text blocks
- Rainbow palette / 3D / drop shadows

## Palette
- primary: <hex>
- secondary: <hex>
- highlight (reserved for rejection/failure/climax): <hex>

## Size
- 1024x1024 / 1024x1536 / 1536x1024 — one choice with rationale
```

## Output Layout

```
paper/
├── briefs/
│   ├── <slug1>.md
│   ├── <slug2>.md
│   └── ...
├── figs/
│   ├── <slug1>.png                # user-picked winner
│   ├── <slug1>_gpt55.png          # loser kept for record
│   ├── <slug2>.png
│   ├── <slug2>_claude.png
│   └── _prompts/
│       ├── <slug1>_claude.md
│       ├── <slug1>_gpt55.md
│       └── ...
├── generate_figure.py
└── main.tex  (← \includegraphics{figs/<slug>.png})
```

## Real-World Lessons

These are the lessons from the first full run of this skill on a
32-page audit-methodology paper (7 figures total, 5 intuition + 2
architecture-like). Distilled here so future runs skip the mistakes.

1. **Claude wins on metaphor choice when the paper has a specific
   architecture.** Example: the paper's v20 pipeline is literally
   `FRAME → REWRITE → EXECUTE → AUDIT`. Claude drew those four boxes
   with top-K=2 retrieval at `FRAME`. gpt-5.5, lacking that context,
   drew generic LLM-with-orbital-wisdoms — decorative, not
   architectural. **Rule**: when the figure depicts something the
   paper also defines formally, Claude almost always wins.

2. **gpt-5.5 wins on label legibility.** Its prompts consistently
   lead gpt-image-2 to cleaner typography. If your figure is a
   dense table-style layout with many sub-labels, gpt-5.5's version
   tends to be the pick.

3. **For "story" figures (4-stage timelines, onion-shell peeling,
   funnel-to-empty-bucket), Claude tends to win** — the climax
   placement and coda text matter, and require paper-specific
   judgement.

4. **For single-metaphor figures (one Galton board, one sieve),
   results are close** — pick by aesthetics.

5. **Never trust gpt-image-2 with specific numbers** (`0.43`, `+10pp`,
   `n=50`). Put them in the LaTeX caption. If they MUST appear in
   the image (axis ticks, bar labels), expect occasional garbled
   glyphs and either accept or regenerate.

6. **Size matters more than temperature.** `1536x1024` is usually
   the right call for any left-right story; `1024x1024` for a
   single-scene metaphor; `1024x1536` for a waterfall/ladder.

7. **Cost envelope**: each figure is ~1 chat call (gpt-5.5) +
   2 image calls (one per designer) = ~$0.25 / figure at
   ruoli.dev pricing. A 5-figure set is $1-2.

8. **Keep both versions.** Save the loser with a suffix (`_gpt55.png`
   or `_claude.png`). Future polish rounds sometimes swap picks.

## Key Rules

1. **Always run both designers on every figure** — do not pre-judge
2. **Claude writes its prompt directly**, not via a meta-call to itself
3. **gpt-5.5 gets the same brief** as Claude, not a reduced version
4. **The skill is one-shot, not iterative** — if neither pick works,
   rewrite the brief and re-run; do not try to fix a bad prompt with
   the same brief
5. **Numbers live in captions**, never in image labels
6. **Save all four artifacts** per figure: 2 prompts + 2 renders
