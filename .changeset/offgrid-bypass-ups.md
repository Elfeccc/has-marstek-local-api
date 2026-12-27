---
"ha-marstek-release-tools": patch
---

Stop showing the off-grid load as battery discharge while the grid feeds it through the bypass relay in UPS mode. On firmware without bat_power that answers Energy.GetData, the load is left out of battery power once 50 Wh of it passes without the discharge counter moving, and it is counted again when the counter moves by more than export explains or the state of charge falls 2 points.
