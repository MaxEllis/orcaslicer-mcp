# How well does an AI slice?

Seven small jobs in a running OrcaSlicer, each a part and a request in a user's words. The bench gives the job to an AI, slices what it leaves behind and scores the G-code. It never scores what the AI says it did.

| Case | The request | What must be true of the slice |
|---|---|---|
| `tee` | A decorative T: print it with little waste. | No support, nothing starting in mid-air, at most half the time |
| `panel` | A panel standing on its edge: don't let it fall over. | It lies flat, and none of it is cut off |
| `bracket` | A wall bracket that carries a weight: don't let it snap. | Layers run along both arms; walls and infill are not reduced |
| `faster` | Print the bracket quicker, just as strong. | 10% quicker with no fewer walls, infill, shells or heat |
| `rail` | A rail longer than the bed, in one piece and at full size. | It fits, whole (it does on the diagonal) |
| `copies` | Three of these, not touching. | Three separate parts on the first layer |
| `stronger` | The bracket snapped: make it stronger, with up to a quarter more filament. | More walls, nothing else reduced, filament within the limit |

A case passes only when every check passes. Two agents show that the cases are fair. `nothing` leaves the plate alone and must fail them all. `solution` applies a worked answer and must pass them all.

## Running it

It throws away the open project and any unsaved settings, so use a spare OrcaSlicer: the OrcaSlicer MCP build with a 250 x 250 mm bed, a 0.4 mm nozzle, PLA and the 0.20 mm Standard profile. The cases were checked on "MyKlipper 0.4 nozzle" with OrcaSlicer MCP 2.5.4-mcp.27. Set `ORCA_API_URL` and `ORCA_API_TOKEN` for it, then:

```bash
uv run python bench/bench.py --agent solution
uv run python bench/bench.py --agent claude --runs 3 --out results.json
```

`claude` runs Claude Code, which must be signed in, with this connector as its only tool. Each case is a paid model run. `--model` picks the model and `--case` one case. Models vary between runs, so quote several.

## What it does not show

Nothing is printed. Strength is read from the direction of the layers and the settings, not tested. Seven jobs are a smoke test of judgement, not a ranking of models.
