# Blind Parts Inspector Prompt

Dispatch a fresh, read-only task from a different model family than the blueprint author. Provide ONLY:
- the locked reference plate(s),
- `<asset-dir>/parts.json`,
- `<asset-dir>/parts/lines.py` (if present).

Withhold author rationale, design chat, and draft notes.

## Prompt body

> Audit `<asset-dir>/parts.json` (and `parts/lines.py` if present) against the attached plate before any section builder writes geometry. Compute coordinates and trig explicitly with Python. Do not edit files.
>
> Check every item below:
> 1. **Proportions vs. plate:** Overall length, width, height, spans, and key elevation stations match the plate's proportions.
> 2. **Shared curves & contacts:** Evaluate every shared profile/curve at key stations. Confirm every deck, rail, wall, arch spring, roof, and attachment meets its neighbor within `tolerance` without poking outside curved shells.
> 3. **Clearances:** Check every box and sloped clearance prism against all nearby structural items (steps, ribs, stays, tillers, beams, lintels).
> 4. **Sockets:** Confirm every socket `[x, y, z]` lies within its tolerance of its `host_section` surface and is not blocked by baked geometry.
> 5. **Envelopes & budgets:** Confirm every item fits inside its section's `envelope` and section budgets fit the asset cap.
> 6. **Depth rules (`panels` items):** Read each `depth` rule's `why` against the plate: is that corner on that face, level with that corner, the mirror of that one? Name every rule the picture contradicts. For each `chosen` rule, say whether its number is plausible beside the fixed corners around it. Count the parts in the plate (posts, rails, facets, repeats) against the items in the file. An item that holds `mirror` or `turn` is a copy of the sheet it names: read its `why` against the plate the same way.
>
> Reply with a single top-line verdict — `BUILD` or `FIX FIRST` — followed by a numbered list of P0/P1 findings citing exact fields and corrected replacement numbers.
