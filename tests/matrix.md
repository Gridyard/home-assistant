# State matrix: repair issue *No power reading?*

Many meters send power only after a PIN. The issue shows when the meter profile reads power, but the meter has sent
valid records without it for 5 minutes. A detection that finds a locked meter raises the same issue at once.

- **The profile reads power:** `ProfileValues.reads_power` of the library: any `power`, `power_import` or
  `power_export`, also of one phase, as the device decides during a detection (`reduced`).
- **The meter sends power:** `Record.sends_power`: any of the same three. A locked meter sends none of them. This covers every record with `Record.power`, and also meters that send only import, for which there is
  no `Record.power`; they would otherwise show the issue forever.

Each row has a test in `test_issues.py`, named after its ID.

| ID | Situation | Issue |
| --- | --- | --- |
| NP1 | The profile reads power (total, L1 to L3, import and export, only import or export, fewer than three phases); 5 min of valid records without power | shown, with name and help link |
| NP2 | The profile reads no power: only meter readings, or also other values such as voltage | none |
| NP3 | The meter sends power, also 0 W, only import, only export or only one phase | none |
| NP4 | Less than 5 min without power | none |
| NP5 | Record `partial`, `stale`, `unavailable`, `invalid` or unknown, or no record | a gap (NP7): it neither raises the issue nor starts the 5 min anew, such as between the telegrams of a meter that sends every 3 to 4 s |
| NP6 | Power arrives, then goes missing again | gone at once; back after another 5 min |
| NP7 | Gap between two valid records: up to 1 min, such as one failed poll; longer, such as offline or during a firmware update | the time goes on; it starts anew |
| NP8 | Firmware without `profile-values` | none from the time; a detection still raises it |
| NP9 | The profile changes or is removed | gone; another profile gets its own 5 min |
| NP10 | The profile changed while the options dialog is open: the list is still that of the old profile | none |
| NP11 | The entry reloads while it is shown (over a restart of Home Assistant it stays because it is persistent, see NP1) | stays until power arrives or the profile changes |
| NP12 | The user ignores it | stays ignored while power is missing |

# State matrix: repair issues about the meter itself

The device reports `meter_hint` when it suspects a new meter, and in `meter_hint_reason` what it noticed. At most one of
these issues shows at a time. Each row has a test in `test_issues.py`, named after its ID.

| ID | Hint and reason | Issue |
| --- | --- | --- |
| NM1 | New meter suspected, without a reason (older firmware) or with an unknown one | *New meter?*, names both older reasons |
| NM2 | New meter suspected, no valid values for 30 min | *New meter?*, also for a reading head that came off |
| NM3 | New meter suspected, another meter number | *New meter?*, detect it |
| NM4 | New meter suspected, reading jumped, no meter number to tell | *New meter?*, detect it or compare with the display |
| NM5 | No new meter, reading jumped: the meter number is the same | *Meter reading jumped*, compare with the display |
| NM6 | No hint, any other reason or none | none |
| NM7 | A hint unknown to the library | none |
| NM8 | The reason changes, also after the user ignored the issue | the new one replaces the old one and is not ignored |
| NM9 | The entry is removed | gone |

# State matrix: repair issue *Values do not fit together*

The device checks itself whether power, meter readings and phases fit together, and reports the result in `check`. Only
`mismatch` raises the issue. After a restart the device reports a stored mismatch as `open` until the meter has sent some
telegrams, so `open` changes nothing. Each row has a test in `test_issues.py`, named after its ID.

| ID | Situation | Issue |
| --- | --- | --- |
| SC1 | `mismatch`, cause `scale`, factor above 1 | power too high, with the factor |
| SC2 | `mismatch`, cause `scale`, factor below 1 | power too low, with the inverse of the factor |
| SC3 | `mismatch`, cause `sign` | wrong sign; the options have a check for it for a custom profile |
| SC4 | `mismatch`, cause `swapped` | readings for import and export swapped |
| SC5 | `mismatch`, cause `unknown`, none, or `scale` without a usable factor | names no cause |
| SC6 | Any other result, or no `check` (older firmware, no profile) | none |
| SC7 | Shown, then `ok` | gone |
| SC8 | Shown, then `not_checkable`: the meter no longer sends the values | gone, `ok` may never come |
| SC9 | Shown, then `open`, such as after a restart of the device, then `mismatch` again | stays, also ignored |
| SC10 | Shown, then no `check` with the same profile, or a result unknown to the library | stays |
| SC11 | The profile changes or is removed | gone, the check starts anew |
| SC12 | Ignored, then `mismatch` with another profile | a new one, not ignored |
| SC13 | Ignored, then another cause | the text follows, stays ignored |
| SC14 | The entry reloads while the device reports `open` (over a restart of Home Assistant it stays because it is persistent, see SC1) | stays |
| SC15 | The entry is removed | gone |
