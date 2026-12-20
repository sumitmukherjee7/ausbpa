# Primer: the domain ideas behind AusBPA

Short explanations of every concept the code relies on, so you can explain the project
without a building-science background.

## Heat flow through the building fabric

- **R-value (m²·K/W):** thermal *resistance*. Higher means better insulated. For layers in
  series, the R-values simply add. NCC uses the **Total R-Value**, which includes the thin
  air films on each surface (about 0.17 for walls and 0.14 for roofs in our model).
- **U-value (W/m²·K):** thermal *transmittance*, equal to 1/R. Lower means better. Heat
  flow = U × area × temperature difference. Windows are described by U-value because glass
  is thin.
- **Area-weighted U:** a facade with 70% wall at U0.5 and 30% glass at U4.0 has
  U = 0.7×0.5 + 0.3×4.0 = 1.55. This is the "Total System U-Value" that J4D6(1) limits to
  U2.0 for offices. Windows usually dominate it.
- **SHGC:** the solar heat gain coefficient, the fraction of sunlight hitting a window that
  ends up as heat inside (0–1). Low SHGC is good in hot climates.
- **WWR:** the window-to-wall ratio, meaning glazed area ÷ gross wall area, per facade.
- **Solar absorptance:** how much sunlight a surface absorbs (0.3 light roof, 0.85 dark
  roof). J4D4(2) caps the roof at 0.45 in climate zones 1–7, to keep roofs cool.

## The National Construction Code (NCC) and Section J

- The NCC is Australia's building code. **Volume One** covers commercial buildings, and
  **Section J** covers energy efficiency.
- Buildings are grouped by **class**. Class 5 is offices, Class 2 is apartments, Class 9a
  covers health care such as hospitals. AusBPA supports Class 5 only.
- There are **two ways to comply**:
  1. **Deemed-to-Satisfy (DTS):** meet prescriptive limits such as "roof at least R3.7".
     AusBPA checks a subset of Part J4 (building fabric).
  2. **Performance solution (Verification):** for example **J1V3**, which shows by
     simulation that the proposed building's greenhouse-gas emissions are no higher than
     those of a **reference building** built exactly to DTS (rules in **Specification 34**).
     This route allows *trading*: a weaker roof can be offset by better glazing.
     AusBPA's reference comparison is a simplified version that varies only the fabric.
- **Climate zones 1–8:** 1 is hot and humid (Darwin), 8 is alpine (Thredbo). Most limits
  depend on the zone.
- **Specification 37:** how to calculate the wall-glazing U-value.
  - Method 1 checks each facade separately.
  - Method 2 checks all facades together, which also allows trading.

## Building energy simulation

- **EnergyPlus** is the US Department of Energy's open-source simulation engine and the
  standard research tool. It solves the heat balance of every zone, every 15 minutes, for
  a whole year of hourly weather.
- **Weather file (EPW):** a "typical meteorological year" of hourly data for one place. We
  use TMYx files built from 2011–2025 observations.
- **Perimeter/core zoning:** each storey is split into four perimeter zones (about 4.5 m
  deep, which get sun and outdoor heat loss) and one core zone (internal gains only). This
  is the standard simplification for offices.
- **Ideal loads HVAC:** a perfect system that delivers exactly the heating or cooling each
  zone needs. Electricity = thermal load ÷ COP.
- **COP:** coefficient of performance. A heat pump with COP 3 delivers 3 kWh of heat per
  kWh of electricity.
- **EUI:** energy use intensity, meaning annual energy ÷ floor area (kWh/m²·yr). It is the
  headline metric. Offices typically fall around 70–150 kWh/m²·yr, depending on climate
  and services.
- **Internal gains:** people, lights and equipment all emit heat. In offices this often
  dominates, which is why extra wall insulation can slightly *increase* cooling energy.

## The AI part

- **Tool calling (function calling):** the model receives JSON schemas for the tools. It
  replies with a tool name and arguments, our code runs the tool, and the result goes back
  to the model. This repeats until the model calls `final_answer`.
- **Grounding:** the LLM only translates language into a structured spec and explains the
  results. Physics and code checks are deterministic Python. This is the main design
  choice.
- **Validation-repair:** Pydantic rejects impossible inputs (for example a WWR of 40
  instead of 0.4). The errors go back to the model, which fixes them.
- **Provenance reviewer:** a deterministic check that every number in the answer appears in
  a tool result or the user's request. It catches hallucinated numbers without needing
  another LLM.
- **Baseline (A0):** the same model with the same instructions but no tools. Comparing the
  two isolates what the tools add.
- **Dev/test split:** prompts are adjusted only on dev tasks. The test split is run once
  at the end, so the reported numbers are not tuned to the test.
