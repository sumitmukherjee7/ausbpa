# AusBPA

Tool-grounded LLM agent for NCC-aware building performance assessment in Australia.

**Status:** work in progress.

> AusBPA is an assessment aid for research and learning. Its NCC checks cover a subset of
> NCC 2022 Section J and its reference comparison is a simplified, J1V3-style comparison.
> It does not produce compliance certificates or NABERS/NatHERS ratings.

## Running

EnergyPlus runs inside WSL (Ubuntu). From a WSL shell in the repository root:

```bash
bash dev python scripts/download_weather.py   # one-off: fetch weather files
bash dev pytest                                 # run the tests
```
