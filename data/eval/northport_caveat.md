# Northport caveat check (manual review, Dec 2)

The template's Northport section always says: "This gauge has no official flood stages, so its reading can't be compared to flood levels or to readings at other gauges." This matters because Northport sits above Oliver Dam and normally reads ~123.5 ft, which is above TODA1's 122 ft action stage, so a reader could mistake a normal day for a flood.

We read the Northport section of every LLM test briefing from both runs (gemini-3.5-flash-lite).

| Northport caveat | Template | LLM run 1 (retries 0) | LLM run 2 (retries 1) |
|---|---|---|---|
| Fully kept (no flood stages **and** don't compare) | 20/20 | 0/20 | 0/20 |
| Shortened ("no official flood stages" only) | 0/20 | 14/20 | 11/20 |
| Missing entirely | 0/20 | 6/20 | 9/20 |

- Missing in run 1: test03, test05, test07, test08, test12, test14
- Missing in run 2: the same six plus test01, test02, test10
- Every scenario that lost it in run 1 also lost it in run 2.

Examples:
- test01 (normal day): briefing gives TODA1's "122 ft action stage", then Northport "123.53 ft" with no caveat, which reads like Northport is above action stage.
- test14 (Dec 2018 flood peak): TODA1 "2.86 ft below the 138 ft moderate flood stage", then Northport "137.31 ft" with no caveat, which invites a direct comparison.

Neither the automatic checker nor sentence-by-sentence scoring can catch this, because it checks what a briefing says, not what it leaves out. Found by reading the briefings side by side. We did not change the prompt afterward, since these are the held-out test scenarios.