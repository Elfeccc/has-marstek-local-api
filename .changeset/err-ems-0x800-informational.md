---
"ha-marstek-release-tools": patch
---

Fault no longer turns on for EMS code 0x800 alone. A Venus E 3.0 on firmware 401 reports it the whole time it runs in UPS mode while the Marstek app shows no error, and it is the value in the vendor's own Err.Get example. The raw EMS code sensor still shows it.
