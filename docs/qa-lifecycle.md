# QA lifecycle

Every markup carries a status in the register. It moves one step at a time.

```
AI_PROPOSED -> MEASURED -> QA_CHECKED -> ESTIMATOR_REVIEWED -> APPROVED
any of these -> REJECTED-REWORK -> (AI_PROPOSED | MEASURED)
```

| State | Meaning | Who may set it |
|---|---|---|
| `AI_PROPOSED` | Geometry proposed, nothing verified | agent or person |
| `MEASURED` | The tool has computed a quantity for it, at a scale that was tested at this spot | agent or person |
| `QA_CHECKED` | Rendered and looked at; reconciled against an independent source | agent or person |
| `ESTIMATOR_REVIEWED` | A qualified person has reviewed it | **person only** |
| `APPROVED` | Cleared for use in an estimate | **person only** |
| `REJECTED-REWORK` | Sent back, with a reason in the register | agent or person; after `APPROVED` **person only** |

The register keeps every step. If the scale, the source, the geometry or the quantity of a measured row changes later, the status is stale: the row has to be sent back and measured again. A row that was sent back stays open until something in it has changed and it is recorded again. As long as its geometry is still the same, a person has to confirm it as well.

## Why the last two are closed to automation

Not a technical limit — a rule. The tools here refuse the step to an agent, but they cannot see who is typing.

Research on automation bias is the reason. A systematic review of 74 studies found that people over-rely on automated advice, that inexperience and time pressure make it worse, and that the mitigations which help are showing confidence alongside the output and keeping accountability with the user ([Goddard, Roudsari & Wyatt, JAMIA 2012](https://academic.oup.com/jamia/article/19/1/121/732254)).

An estimating department on bid day has time pressure by design. So the mitigations go into the file: a `CHECK` flag that shows both numbers instead of choosing, a `DO NOT SUM` layer, and tools that refuse an approval by an agent and report one by a person as a decision to confirm, never as an approved quantity.

## Checking a step

```bash
python tools/qa_state_transitions.py MEASURED QA_CHECKED --actor automation      # ok
python tools/qa_state_transitions.py QA_CHECKED APPROVED --actor automation      # refused
python tools/qa_state_transitions.py AI_PROPOSED APPROVED --actor human          # refused: skips states
```

A skipped state is refused as well as a forbidden one. `QA_CHECKED` straight to `APPROVED` means nobody reviewed it, and that is exactly the gap this ladder exists to keep visible.

These three commands check the rule only. `--actor human` does not show that a person was involved. The record itself is made with `tools/markup_register.py event`, which also asks for the evidence behind each step and takes a person's decision only at a terminal. What that can and cannot show is in [markup-register-v2.md](markup-register-v2.md).
