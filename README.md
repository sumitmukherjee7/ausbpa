# AusBPA

**A tool-grounded LLM agent for building performance assessment in Australia.** You describe
an office building in plain English. AusBPA turns the description into a validated building
model and simulates a full year with **EnergyPlus** using local weather data. It checks the
fabric against encoded **NCC 2022 Section J** provisions, compares it with a
Deemed-to-Satisfy reference building, ranks retrofit options and writes a report.

Every number in the answer comes from a tool and is checked by a deterministic provenance
reviewer. The LLM interprets and explains, but never calculates.

> AusBPA is an assessment aid for research and learning. Its NCC checks cover a subset of
> NCC 2022 Section J and its reference comparison is a simplified, J1V3-style comparison.
> It does not produce compliance certificates or NABERS/NatHERS ratings.

## How it works

```
plain-language request
        │
        ▼
  LLM agent (Groq gpt-oss-120b or Gemini 3.5 Flash)
        │  tool call: assess_building(spec, analyses)          ask_user(question)
        ▼
  BuildingSpec (Pydantic) ── invalid? errors go back to the model, which repairs the spec
        │
        ├── EnergyPlus 25.2.0: perimeter/core zones, ideal-loads HVAC, TMYx weather, 8 zones
        ├── NCC 2022 J4 checks: J4D4(1)-(2) roof, J4D6(1) wall-glazing U (Spec 37), J4D6(4)
        ├── DTS reference building (fabric at the code minimum) + Spec 34 emission factors
        └── retrofit ranking (6 measures, each simulated)
        │
        ▼
  final_answer ── reviewer: every number must match a tool result, the request or a stated
        │          prompt fact (defaults, limits), and the structured fields must agree with
        │          the tool results (one repair round if not)
        ▼
  answer + Markdown/DOCX report
```

## Results

The agent was compared with an LLM-only baseline: the same model, prompt and scope, but no
tools. The comparison used the held-out **test split** (15 tasks) of a 30-task benchmark.
The tasks cover energy use, NCC compliance, retrofit choice, missing information and
out-of-scope requests. The oracle answers come from the deterministic core, never from an
LLM. Full tables and per-task outcomes are in [results/results.md](results/results.md).

| Gemini 3.5 Flash (test split) | Tasks correct | Energy: median error | Compliance verdict | Numbers with no source, per answer |
|---|---|---|---|---|
| LLM only | 7 / 15 (47%) | 13% | 75% | 3.4 |
| **Agent** | **15 / 15 (100%)** | **0%** | **100%** | **0** |

The open-weight `gpt-oss-120b` (Groq) shows the same pattern more sharply. On its own it
solved 3 of 15 tasks and overestimated energy use by a median of 146%. With the tools it
solved 14 of 15 (93%), with no unsupported numbers. Its one miss was the self-contradictory
request (see finding 4).

**Findings**

1. **Numbers need tools.** Without simulation, models guess "typical office" values.
   gpt-oss guessed 170–210 kWh/m² for buildings that simulate at about 75.
2. **Code checks need arithmetic.** Both baselines failed compliant facades on J4D6(1).
   That check is an area-weighted U-value across wall and glass, which can't be judged
   by eye. The agent got every verdict and clause list right.
3. **Retrofit rules of thumb miss the specifics.** In the three test scenarios, both
   baselines recommended a textbook envelope upgrade every time (glazing or roof
   insulation). The simulations ranked LED lighting first in two of them and wall
   insulation in the third (T20, Thredbo).
   - The two LED wins reflect how the scenarios were designed: one building already had
     efficient heat pumps (so that upgrade wasn't offered), and the other had old
     10 W/m² lighting. It is not a general rule.
   - Across all six retrofit scenarios (dev and test), four different measures came out
     on top.
   - Model caveats: no fan energy, and lights stay at 10% outside working hours. Both
     favour lighting measures.
4. **Contradictions are the weak spot.** Both agents declined every out-of-scope request
   and the request with a missing input.
   - The request "a 2-storey office… all four floors are open-plan office space" (T26)
     split them: the Gemini agent asked which was right, while the gpt-oss agent assumed
     2 storeys and answered. Its baseline answered too.
   - Tools ground the numbers, but noticing that the request itself is inconsistent is
     still down to the model.
5. **Grounding costs tokens.** The agent used 1.7–2.6 LLM calls per task and 3.2–3.5×
   the tokens of a single answer.

**Caveats**
- The tasks are template-generated and state every value explicitly. They test tool
  grounding more than hard language understanding, so 100% is a ceiling effect, not proof
  of robustness.
- The reviewer's repair round was never triggered on the test split. Here it acted as a
  verifier (zero unsupported numbers), not as a corrector.
- Each configuration was run once, on 15 test tasks.

## Quick start

EnergyPlus ships inside the `pyenergyplus-lbnl` 26.1.0 wheel (which bundles EnergyPlus
25.2.0), so no separate install is needed. On Linux or macOS, run the commands below with
`uv run …` instead of `bash dev …`. On Windows, use WSL (Ubuntu): Windows Smart App
Control can block the engine's unsigned DLL. `bash dev …` is a small wrapper around
`uv run` that keeps the virtual environment on the Linux file system.

```bash
bash dev python scripts/download_weather.py      # one-off: 8 EPW files (~13 MB)
bash dev ausbpa locations                        # supported cities / NCC climate zones
bash dev ausbpa assess examples/sydney_office.yaml --out out/sydney.docx

# agent (put GROQ_API_KEY and/or GEMINI_API_KEY in .env first)
bash dev ausbpa agent "A 3-storey office in Melbourne, 36 m east-west by 24 m north-south, \
50% glazing on the north and 25% elsewhere, roof R3.6, walls R1.8, windows U3.2 SHGC 0.4. \
What is the annual EUI and does the fabric meet NCC 2022?" --provider groq --report out/m.docx

# benchmark
bash dev ausbpa bench generate                   # tasks + oracle answers
bash dev ausbpa bench run --provider groq --mode agent --split test
bash dev ausbpa bench run --provider groq --mode llm_only --split test
bash dev ausbpa bench report                     # writes results/results.md

bash dev pytest                                  # fast tests (no network, no keys)
bash dev pytest -m slow                          # EnergyPlus physics tests
```

## Repository map

| Path | What it does |
|---|---|
| `src/ausbpa/spec.py` | `BuildingSpec`: the validated building description every tool uses |
| `src/ausbpa/geometry.py`, `model.py` | Perimeter/core zoning and the EnergyPlus (epJSON) model |
| `src/ausbpa/simulate.py` | Isolated, cached, parallel EnergyPlus runs; SQLite results |
| `src/ausbpa/rules/ncc2022_j4.yaml`, `compliance.py` | NCC thresholds with clause IDs; the checks |
| `src/ausbpa/reference.py`, `retrofit.py` | DTS reference comparison; retrofit ranking |
| `src/ausbpa/llm/client.py` | Groq/Gemini client: cache, pacing, retries |
| `src/ausbpa/agent/` | Tools, prompts, agent loop, provenance reviewer |
| `src/ausbpa/bench/` | Task generator with oracle, runner, metrics, results report |
| `docs/design_log.md` | Every design decision and the reason for it |

## Limitations

- **Scope:** NCC Class 5 offices only, rectangular and compass-aligned, 1–6 storeys,
  8 cities (one per climate zone).
- **NCC checks:** a subset of Part J4. Solar admittance, roof lights, floors and services
  (J5–J9) are not assessed.
- **HVAC:** modelled as ideal loads with a fixed COP. Fans and pumps are not modelled, so
  absolute energy use is understated. The proposed and reference buildings are treated
  identically.
- **Benchmark:** 30 template-generated tasks, each configuration run once on free-tier
  models. Treat it as a careful pilot study, not a definitive evaluation.

## Licence

MIT. Weather files (climate.onebuilding.org) and NCC text are not redistributed.
