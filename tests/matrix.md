# State matrix: repair issue *No power reading?*

Many meters send power only after a PIN. The issue shows when the meter profile reads power, but the meter has sent
valid records without it for 5 minutes. A detection that finds a locked meter raises the same issue at once.

- **The profile reads power:** `ProfileValues.reads_power` of the library: `power` or `power_import`, as a total or on
  all of L1 to L3, as in the gridyard app.
- **The meter sends power:** `Record.sends_power`: any `power`, `power_import` or `power_export`. A locked meter sends
  none of them. This covers every record with `Record.power`, and also meters that send only import, for which there is
  no `Record.power`; they would otherwise show the issue forever.

Each row has a test in `test_issues.py`, named after its ID.

| ID | Situation | Issue |
| --- | --- | --- |
| NP1 | The profile reads power (total, L1 to L3, import and export, import only); 5 min of valid records without power | shown, with name and help link |
| NP2 | The profile reads no total power: only meter readings, only export, or fewer than three phases | none |
| NP3 | The meter sends power, also 0 W, only import, only export or only one phase | none |
| NP4 | Less than 5 min without power | none |
| NP5 | Record `partial`, `stale`, `unavailable`, `invalid` or unknown, or no record | none; the 5 min start anew with the next valid record |
| NP6 | Power arrives, then goes missing again | gone at once; back after another 5 min |
| NP7 | Gap between two records: one failed poll; more than 1 min, such as offline or during a firmware update | the time goes on; it starts anew |
| NP8 | Firmware without `profile-values` | none from the time; a detection still raises it |
| NP9 | The profile changes or is removed | gone; another profile gets its own 5 min |
| NP10 | The profile changed while the options dialog is open: the list is still that of the old profile | none |
| NP11 | Home Assistant restarts or the entry reloads while it is shown | stays until power arrives or the profile changes |
| NP12 | The user ignores it | stays ignored while power is missing |
