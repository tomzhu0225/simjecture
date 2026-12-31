# Should we replace a planned measurement?

Two settings are being considered. Each setting has to work under two operating
conditions. The four unknown outcomes are a, b, c and d. The question is whether
either setting works under both conditions. We can afford two measurements.

Run the example at the repository root with `uv run python demos/measurement_choice/replay.py`.
It needs no model, solver, account or persistent workspace.

| Plan | First measurement | Next on failure | Next on pass | Tables decided | Previous answers lost |
|---|---|---|---|---:|---:|
| Reference | a | b | b | 4 of 16 | 0 |
| Keep | b | c | a | 8 of 16 | 0 |
| Trade | c | a | d | 8 of 16 | 3 |

The reference decides only when a and b both pass. Keep preserves that evidence.
If b fails, measuring c instead can establish that neither setting works. Trade
decides equally many tables overall but loses three of the four original answers.
For example, if a and b pass while c and d fail, Trade sees c fail and a pass.
The missing b could still change the verdict.

The local enumerator supplies the results. The ledger applies two scalar checks
to each report and restores the records after reopening the file.

```text
keep.json  resolved=8/16  lost=0  contract=True
trade.json  resolved=8/16  lost=3  contract=False
```

The counts weight all complete tables equally. They are not measured success
frequencies. A matching scalar report needs an independently trusted calculation.
Both attachments are untracked and the claim remains open. The temporary
directory disappears after the example.
