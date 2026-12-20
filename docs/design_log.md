# Design log

Decisions, the reason for each, and facts checked along the way. Newest entries at the bottom
of each section.

## Environment

- **Windows Smart App Control blocks unsigned executables and DLLs.** It blocked uv's
  downloaded Python and the EnergyPlus engine (`energyplusapi.dll` from `pyenergyplus-lbnl`).
  We did not change any security setting. Instead everything runs in **WSL (Ubuntu 26.04)**,
  where the Linux wheel works. `bash dev <cmd>` runs a command with the project's Linux venv
  (`~/.venvs/ausbpa`, kept on WSL's own disk for speed and so it never clashes with Windows).
- **Engine:** `pyenergyplus-lbnl==26.1.0` (pip wheel), which bundles **EnergyPlus 25.2.0**.
  No separate install is needed. The engine embeds its input schema, so epJSON works without
  extra files. Verified by `scripts/smoke_energyplus.py`: a bundled US reference model was
  converted to epJSON and simulated for a full year, and Total Site Energy from SQLite
  matched the HTML report (317.18 GJ).
- That smoke test first "passed" with 0 GJ because the example model has its weather-file run
  switched off. It now forces the annual run and fails on zero energy. Lesson: assert on
  values, not just on "no error".

## Scope (one-week version)

- **Building type:** NCC Class 5 office only.
- **Geometry:** rectangular, compass-aligned footprint; 1–6 storeys.
- **Locations:** 8 cities, one per NCC climate zone, each checked against ABCB's own climate
  zone map service on 2026-12-21:

  | Zone | City |
  |---|---|
  | 1 | Darwin |
  | 2 | Brisbane |
  | 3 | Alice Springs |
  | 4 | Wagga Wagga |
  | 5 | Sydney |
  | 6 | Melbourne |
  | 7 | Canberra |
  | 8 | Thredbo |

- **Weather:** climate.onebuilding.org "TMYx 2011–2025" EPW files, with SHA-256 checksums
  pinned in `data/weather_checksums.json`.
- **NCC checks:** a subset of NCC 2022 Section J Part J4 (see below). Solar admittance,
  roof lights, floors, sealing and services are listed as "not assessed" in every report.

## Modelling decisions (src/ausbpa/model.py)

| Decision | Why |
|---|---|
| Build the model as **epJSON (a Python dict)**, not IDF text | Dict edits are safer than string templates; field names were taken from the official Energy+.idd (v25.2.0) and from a converted example |
| **Perimeter/core zoning**: 4 perimeter zones + 1 core per storey; perimeter depth = min(4.5 m, 25% of the short side) | Standard practice for office energy models; separates solar-exposed and internal zones |
| Paired **interzone surfaces** for partitions and intermediate floors (not adiabatic shortcuts) | Physically correct heat flow between zones; unit-tested for pairing and mirrored vertices |
| **Strip windows** sized so window area = WWR × gross wall area exactly | Makes the NCC wall-glazing arithmetic and the simulation use the same areas |
| Constructions: precast concrete + insulation + plasterboard walls; membrane + insulation + 150 mm concrete roof. The insulation R is set so the nominal total R (layers + ISO 6946 air films 0.17 walls / 0.14 roof) equals the spec | NCC R-values are *total* R-values including air films. EnergyPlus uses dynamic film coefficients, so simulated U differs slightly; code checks use the nominal value |
| **Ideal loads HVAC** per zone with **electric heating/cooling at the spec's COP**, computed by EnergyPlus itself (fuel type + efficiency schedule) | No HVAC sizing or plant modelling needed; electricity end uses come straight from EnergyPlus. Fans and pumps are not modelled (documented limitation) |
| Operation weekdays 07:00–18:00, setpoints 21/24 °C | Spec 34 reference building targets 21–24 °C |
| **Infiltration (Spec 34 S34C2):** 0.7 ACH when no outdoor air is supplied, 0.35 ACH while the HVAC runs, in all zones | Taken directly from the reference-building rules instead of a guess |
| Outdoor air 10 L/s/person; 10 m²/person; lighting 6 W/m² and equipment 10 W/m² by default | Typical office assumptions; defaults are visible in the spec |
| Ground: uninsulated slab, ground temperature = annual mean of the EPW's 0.5 m ground temperatures | Simple and transparent; no detailed slab model in v1 |
| Building object name is constant ("AusBPA Building") | The spec's label must not change the model, so the simulation cache hits whenever two specs describe the same building |

## Simulation runner (src/ausbpa/simulate.py)

- Each run is a separate `python -m ausbpa.simulate` subprocess, with a thread pool for
  parallelism (default 2 workers; WSL has about 3.7 GB RAM).
  - **Why:** EnergyPlus keeps global state in its library. A first version used
    multiprocessing "spawn", which crashes when the caller's script lacks an
    `if __name__ == "__main__"` guard, too fragile for scripts and agent code.
- Results are cached by SHA-256 of (model JSON, weather file, engine version, result schema).
- Results read from SQLite:
  - end-use electricity from the annual utility performance table;
  - peak demand from the hourly `Electricity:Facility` meter;
  - heating and cooling thermal loads from ideal-loads output variables.
- **Hand checks on the Sydney example:**
  - heating and cooling electricity = thermal load ÷ COP 3 exactly;
  - lighting energy matches a hand calculation from the schedule (57.06 vs 56.95 MWh).
- **Runtime:** about 3 s for a 1-storey model, about 7 s for 3 storeys.

## NCC 2022 rules encoded (src/ausbpa/rules/ncc2022_j4.yaml)

Read from the ABCB's online NCC 2022 Volume One on 2026-12-21, using national clauses only.
The ABCB page shows NSW variation tables inline; I checked the national Table J4D6a
separately. For Class 5 its values happen to match NSW's.

| Clause | Requirement (Class 5) |
|---|---|
| J4D4(1) | Roof Total R ≥ R3.7 (zones 1–5, heat flow down), R3.2 (zone 6, down), R3.7 (zone 7, up), R4.8 (zone 8, up) |
| J4D4(2) | Roof solar absorptance ≤ 0.45 in zones 1–7 |
| J4D6(1) | Wall-glazing Total System U-Value ≤ U2.0 |
| J4D6(4) | Wall component R ≥ R1.0 if the wall is < 80% of the wall-glazing area, otherwise Table J4D6a (zone 1 R2.4, zones 2–8 R1.4) |
| Spec 37 S37C3 / S37C4 | Method 1 assesses each aspect; Method 2 assesses all aspects together (allows trading). U = area-weighted average; wall U = 1/R |
| Spec 34 Table S34C3 | Electricity emission factors, kgCO2-e/GJ: NSW 236, NT 162, QLD 254, SA 101, TAS 44, VIC 279, WA 191; ACT has no national factor |

Correction to the original project spec: the roof clause is **J4D4**; J4D3 is the general
thermal-construction clause.

## Reference building (src/ausbpa/reference.py)

- Same building, but with fabric at the DTS limits:
  - roof at the J4D4(1) minimum;
  - roof absorptance 0.45 (zones 1–7);
  - walls at the J4D6(4) minimum;
  - glazing U solved so the wall-glazing U is exactly 2.0 (Method 2), clamped to 0.8–7.0;
  - SHGC as proposed, because solar admittance isn't modelled.
- Only the fabric differs, so the comparison isolates fabric performance.
- **Finding (kept as a test comment):** a Canberra building with an under-insulated roof
  (R2.0) but better-than-reference walls and glazing used *no more* energy than the
  reference (85.96 vs 86.03 kWh/m²). This trade-off is exactly what a performance
  (J1V3-style) pathway allows, while the DTS roof check still fails.

## Retrofits (src/ausbpa/retrofit.py)

- **Measures**, each simulated on its own:
  - roof +R2.0
  - wall +R1.5
  - glazing U1.8 / SHGC 0.30
  - cool roof (absorptance 0.30)
  - LED lighting (4.5 W/m²)
  - HVAC COP 4.5
- **Ranking:** by electricity saved, with no costs.
- **Observed in Sydney (cooling-dominated):**
  - LED lighting and HVAC efficiency save most (about 6–7% each);
  - extra wall insulation slightly *increases* use (−0.03%), a known effect in offices
    dominated by internal heat gains (insulation traps heat that must then be removed);
  - roof insulation barely matters for a 3-storey building, since only the top floor sees
    the roof.

## Results so far (1-storey 20 × 20 m test office, same fabric everywhere)

| City | Zone | EUI | Heating load | Cooling load |
|---|---|---|---|---|
| Darwin | 1 | 136.7 | 0.0 | 222.8 |
| Brisbane | 2 | 78.2 | 1.5 | 45.8 |
| Alice Springs | 3 | 83.1 | 2.5 | 59.5 |
| Wagga Wagga | 4 | 77.7 | 35.0 | 10.8 |
| Sydney | 5 | 72.0 | 7.7 | 21.0 |
| Melbourne | 6 | 80.2 | 50.2 | 2.9 |
| Canberra | 7 | 85.3 | 66.7 | 1.9 |
| Thredbo | 8 | 105.3 | 128.6 | 0.2 |

All values are in kWh/m²·yr; heating and cooling loads are thermal. Refreshed on
2026-12-21 with the current model (Spec 34 infiltration); the building is the one in
`tests/physics/test_physics.py`. Cooling dominates in the north; heating rises with
latitude and altitude.

## Unknown roof colour (changed after the first live agent run)

The roof solar absorptance first defaulted to 0.6, which is above the J4D4(2) limit of
0.45, so every building whose roof colour was not stated "failed" J4D4(2) because of an
assumption. Now the field is optional:

- **Not given:** the simulation assumes 0.6 and J4D4(2) is reported as *not assessed*.
- **Reference building:** uses the same assumed value, so the guess cannot skew the
  comparison.

Lesson: a default that decides a compliance verdict should be surfaced, not hidden.

## LLM client (src/ausbpa/llm/client.py)

- **One client for both providers:** Groq and Gemini both offer OpenAI-compatible
  endpoints, so the `openai` SDK with a different `base_url` covers both.
- **Models:** `openai/gpt-oss-120b` (Groq) and `gemini-3.5-flash` (Gemini).
  `gemini-2.5-flash` is no longer offered to new keys.
- **Free-tier limits seen on 2026-12-21:**
  - Groq: 100 requests/day and 8,000 tokens/minute per model (from response headers).
  - Gemini: sends no limit headers; about 10 s per call.
- **Replies:** temperature 0. Each reply is cached on disk by a hash of the full request,
  so re-runs cost no quota and work offline.
- **Pacing:** a minimum gap between calls per provider, plus the SDK's retry with back-off.
- **Gemini 3 thought signatures:** its tool calls carry a `thought_signature` that must be
  sent back on the next turn, so assistant messages are replayed exactly as received.
  Fields Groq rejects (e.g. `reasoning`) are dropped.
- **Keys:** read from `.env` by Python itself, never logged.
  - A shell-based attempt failed because `wsl.exe` hands the command to a second shell,
    which expanded `$GROQ_API_KEY` too early (the key arrived empty).

## Agent (src/ausbpa/agent/)

- **Three tools:** `assess_building`, `ask_user`, `final_answer`.
  - `assess_building` validates the spec *and* runs only the analyses the question
    needs, all in one call.
  - **Why so few:** free tiers count requests. A typical task now takes 2–3 LLM calls.
- **Validation-repair:** invalid specs return Pydantic's errors (field, problem, input) to
  the model, which fixes the spec and calls again. Example: a WWR of 40 instead of 0.4.
- **Defaults:** the tool reports which optional fields fell back to defaults, so the
  answer can state its assumptions.
- **`tool_choice="auto"`, not `"required"`:** Groq rejects the whole request (HTTP 400)
  when gpt-oss answers in text despite `"required"`. A text reply is nudged once
  instead, and the prompt says the user only sees `final_answer`.
- **Fair baseline (A0):** gets the same scope prompt, but its only tool is `final_answer`.
  - Both see the same scope, the city list, the clause IDs and the retrofit menu. The
    only difference is access to the tools.
- **Provenance reviewer (deterministic):**
  - Every number in the answer must match a number in the system prompt, the user's
    text or a tool result: within 1% or 0.05, after removing clause IDs and unit tokens.
    Small integers (0–10) are ignored.
  - Only two unit conversions are accepted: kWh→MWh, and fraction→percent.
  - First draft allowed any ×100/×1000 rescaling. A test showed an invented "140"
    passing because R1.4 was in the text, so rescaling is now restricted.
  - **Repair round:** an answer with unsupported numbers gets one chance to fix them.

## Benchmark (src/ausbpa/bench/, benchmark/tasks_v1.jsonl)

- **30 tasks, 15 dev and 15 test** (types alternate between splits):

  | Type | Tasks |
  |---|---|
  | energy | 8, one per climate zone |
  | compliance | 8, balanced pass/fail |
  | retrofit | 6 |
  | missing information | 4 |
  | out of scope | 4 (Hobart, 12 storeys, apartments, hospital) |

- **Where the text comes from:** seeded random specs, rendered in three writing styles
  (formal, conversational, bullet list).
- **Oracle answers come from the deterministic core, never from an LLM.**
- **Retrofit tasks are designed, not sampled.** With random buildings, "better heat pump"
  won 5 of 6 tasks, so a model could score highly by always guessing it. The designed
  scenarios (e.g. efficient services already installed) give four different winners.
- **Scoring:**
  - energy: within 10% of the simulation;
  - compliance: correct verdict *and* exactly the failed clauses;
  - retrofit: the best measure, or one within 5% of it;
  - missing info / out of scope: the system must decline.
- **Diagnostics:** exact spec extraction; unsupported numbers per answer; LLM calls and
  tokens per task.
- **Running:** the runner appends results task by task and resumes after interruptions
  (e.g. an exhausted quota).
- **Discipline:** prompts are developed on dev only; the test split runs once, with
  prompts frozen.

## What the dev split caught (before the test run)

| Problem found | Fix |
|---|---|
| gpt-oss sent `null` for optional `final_answer` fields; Groq rejected the whole request (HTTP 400) | Optional fields accept null; a rejected tool call is shown to the model, which retries |
| gpt-oss sometimes returned a completely empty reply after a tool result (2 of 11 answerable dev tasks lost) | Nudge once, without keeping the empty message; if still empty, resample once without the cache. A forced named tool choice is not an option on Groq: it failed to parse gpt-oss output even for "2+2" |
| gpt-oss left stated but unneeded values (e.g. LED lighting on a compliance question) out of the spec | Prompt asks for every stated value. gpt-oss still omits some (89% exact extraction on test); answers are unaffected |

Gemini's free tier turned out to be **20 requests per day per project and model** (from
the 429 body: `GenerateRequestsPerDayPerProjectPerModel-FreeTier`, value 20). So:

- the client takes a comma-separated list of keys and moves to the next on a 429;
- the last 7 Gemini dev tasks were skipped to save quota for the test split (Gemini had
  scored 8/8 on dev, and Groq had covered the skipped task types);
- a transient Gemini 503 stopped the test run once; it resumed from the saved results.

## Test-split results (prompts frozen, run once)

The full tables are in results/results.md.

| Configuration | Tasks correct |
|---|---|
| Gemini 3.5 Flash, LLM only | 7/15 (47%), median EUI error 13% |
| Gemini 3.5 Flash, agent | 15/15, with 0 unsupported numbers |
| gpt-oss-120b, LLM only | 3/15 (20%), median EUI error 146% |
| gpt-oss-120b, agent | 14/15 (93%), 0 unsupported numbers; missed the contradictory request T26 (assumed 2 storeys and answered instead of asking) |

What the baselines got wrong:
- both flagged J4D6(1) on compliant facades;
- both chose an envelope retrofit (glazing or roof insulation) in all three test
  scenarios, where the simulation's winners were LED lighting twice (in scenarios
  designed with efficient heat pumps or old 10 W/m² lighting) and wall insulation once;
- the gpt-oss baseline answered a self-contradictory request.

Honest reading: the template tasks state every value, so the agent's 100% partly reflects
easy extraction (a ceiling effect). The reviewer's repair round never fired on test.

## Independent review (2026-12-21): what held up and what changed

An independent read-only review raised the points below. Each one was checked against the
code and the stored run logs before anything was changed.

| # | Point | Verdict | What was done |
|---|---|---|---|
| 1 | Empty or plain-text reply after the nudge ends as "answered" and skips the reviewer | **Confirmed** in code (`loop.py`); in the logs only the two pre-fix dev records (Groq T05/T07), never on the test split | Empty after nudge and resample → `no_answer`. Plain text is reviewed like a `final_answer`; if the review fails, the model is asked to call `final_answer` |
| 2a | System prompt in the ledger makes example numbers count as sources | **Confirmed** ("40% means 0.4" put 40 and 0.4 in the ledger) | Ledger uses `PROMPT_FACTS` (NCC edition, scope limits, defaults, retrofit parameters) instead of the prompt text |
| 2b | Any fraction validates its ×100 anywhere | **Confirmed** | Fraction→percent only when the answer writes "%"; kWh→MWh only with "MWh"; a percent stated in a source may be restated as a fraction. That last rule was added after v2 flagged gpt-oss restating the user's "40%" as "0.40" |
| 2c | Signs ignored; small integers skipped; only `eui_kwh_m2` cross-checked | **Confirmed** | Explicit signs must match. Small integers are checked when a unit follows. Field consistency covers EUI, verdict, failed clauses and best retrofit (ties within 1%). Signs expressed in words remain unchecked (documented) |
| 3 | Reference building vs per-facade J4D6(4); clamp not noted | **Confirmed, and wider**: the reference failed its own checks for 24 of 30 benchmark buildings (per-facade wall R; glazing U rounded *up* past U2.0; unknown roof colour set to a non-compliant 0.6) | Strictest per-facade wall R; glazing U rounded down; unknown roof colour stays unknown in both buildings; clamping noted in the comparison. A test checks the reference over 330 buildings. No benchmark run requested the reference analysis, so no result changed |
| 4 | Roof air films use the upward value in all zones | **Confirmed** | Measured: per-zone films change the 8 energy-task EUIs by at most 0.02%. Kept as a documented simplification (`model.py`), because changing it invalidates every cached simulation and oracle for no material gain |
| 5 | Rejected tool calls not counted as LLM calls | **Confirmed** (Groq baseline T30: 1 rejection, `llm_calls` = 1) | Rejected requests now count. Stored runs corrected offline (`llm_calls += tool_rejections`) |
| 6a | `defaults_used` shows `None` for the roof colour | **Confirmed** | **Deferred.** It changes what the model sees, so it would alter the remaining Groq test tasks mid-run. Change it after the run (or before any re-run) |
| 6b | Report uses `specs[-1]` | Intentional: the last *valid* spec is the corrected one after a clarification | The report now says so when several buildings were assessed |
| 6c | `max_retries=6` stalls on daily 429s | **Confirmed** | SDK retries cut to 2. A daily quota moves to the next key at once; per-minute limits wait the suggested delay; 5xx gets spaced retries (the earlier Gemini 503 stop) |
| 6d | sqlite handle not closed; weather file re-hashed | **Confirmed**, harmless in practice | `contextlib.closing`; memoised weather-file hash (cache keys unchanged) |
| 6e | `out/sydney_office.md` stale | **Confirmed** (git-ignored) | Regenerated |
| R1 | Partial Groq run shown as bold 100% | **Confirmed** | Partial runs show "k/n done correct (partial)", with a note on skewed tokens |
| R2 | Retrofit finding too broad | **Confirmed** | Reworded to what the scenarios show, including how they were designed |
| R3 | Version and portability wording; `python-preference` | **Confirmed** | README states both versions and gives non-Windows instructions. `only-system` moved from `pyproject.toml` into the `dev` wrapper |
| R4 | Stale 8-zone table | **Confirmed** (it was caveated) | Refreshed from cached simulations |

**Re-scoring:** stored runs were re-scored offline with reviewer v2 (`ausbpa bench
rescore`), with no LLM calls. No task outcome changed.
- Both agents: 0 unsupported numbers and 0 field contradictions.
- Baselines: 3.4 (Gemini) and 4.9 (gpt-oss) unsourced numbers per answer. (A follow-up
  tightening, which checks small numbers written as "R5" or after a metric name such as
  "COP 5", found one more in the Gemini baseline: 3.3 → 3.4.)
- The answers themselves were not regenerated, and the repair round was not re-run.

## Known limitations (v1)

- No solar admittance, shading, roof lights or floor checks; no services checks (J5–J9).
- Ideal-loads HVAC: no fans or pumps, so total energy is understated. Proposed and
  reference are treated identically.
- Own schedules rather than Specification 35 profiles; reference services equal the
  proposed services.
- Rectangular, compass-aligned offices of 1–6 storeys only; 8 fixed locations.
