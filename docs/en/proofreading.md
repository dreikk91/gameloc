# Proofreading

**English** | [Українська](../uk/proofreading.md)

The default review is the [one-pass check](#one-pass-check): `gameloc check`, which a bare `gameloc proofread` also
runs. Editing for style and flow is the same single pass with an editor's prompt: `gameloc edit`. The three-pass
review described first below is optional: `gameloc proofread --three-pass` (the same as `proofread auto`) or its
actions.

Proofreading runs as three independent passes, each with its own prompt and answer validation:

| Stage | What the model does | Decision |
|---|---|---|
| `meaning` | compares the translation with the source: omissions, additions, negations, numbers, participants, idioms, jokes | `ok` / `issue` / `needs_review` + note |
| `edit` | polishes the language using the `meaning` note: calques, syntax, gender, forms of address, glossary | `keep` / `change` (+ new text) / `needs_review` |
| `verify` | independently checks the proposed text against the source, the previous version and the notes | `accept` / `reject` / `needs_review` |

Lines marked `needs_review` do not move to the next stage. Only lines that receive `accept` reach the game.

## Quick path

```bash
gameloc proofread prepare               # snapshot of all translated lines
gameloc proofread run                   # meaning → edit → verify, stages advance automatically
gameloc proofread export                # accepted → checkpoint with status "proofread"
gameloc export                          # into the game files
```

`prepare` accepts `--scene` (review chapter by chapter), `--include-proofread` (review already reviewed lines again)
and `--include-manual` (hand edits are skipped by default: status `manual` from `sheet-import` or `set`,
`unified` from `names --apply`).

`gameloc proofread auto` does all of it in one command: it continues the latest run while it has unanswered packets,
otherwise prepares a new run with every translated line not yet proofread (lines translated since the last run
join the next one), runs every stage and exports. Safe to stop: run it again to continue. `--new` starts a new run
anyway, `--scene` limits a new run, `--limit N` is a trial with at most N packets per stage.
Without an explicit path it creates `gameloc_work/proofread/<date-time>`; other commands use the latest run.

Proofreading may use a stronger model than translation:

```toml
[proofread]
provider = "claude"
max_chars = 12000
workers = 4
```

## How it works

```
gameloc_work/proofread/20260924-101500/
  snapshot.json               immutable snapshot: texts, drafts, stage prompts
  meaning/packets.jsonl       packets (batch_id = content hash)
  meaning/responses/<id>.json validated answers (with the prompt hash)
  meaning/invalid/            rejected answers with the reason
  edit/ ...  verify/ ...
  review.json                 after export: everything that needs a human
```

- Every answer is validated: same stage, every id exactly once, an allowed decision,
  a non-empty note; for `change` also tag markers and full text validation. A rejected answer goes back
  to the model with the error description (`attempts`). `submit` also requires the same `batch_id`;
  `run` does not, since models often garble it while the ids already prove the answer is for this packet.
- `export` refuses to run while a stage has no packets or unanswered ones: run `proofread run` again first.
- Answers are bound to the prompt hash, which covers everything under review (the lines, the
  glossary, the stage prompt): if a packet changed, an old answer is never silently reused.
  `earlier` is read-only context built when the packet is sent, so it is not part of the hash.
- `export` skips lines whose draft or source changed after the snapshot — they go to `review.json`.
- A run can be interrupted at any time: `run` only answers packets that have no answer yet.
- Packets follow scenes: a scene that fits stays whole in one packet (small scenes share one);
  a larger scene is split into consecutive packets that carry the scene's preceding lines as
  `earlier` (`proofread.context_lines`) and are answered in order by one worker. `earlier` is built
  when the packet is sent, so it shows the previous part as the edit stage already corrected it,
  and it includes the scene's lines the run left out (already proofread or hand-edited ones) as stored.

## Manual mode (any chat UI)

When no API is available, or you want to review a critical scene yourself or in a web chat:

```bash
gameloc proofread next meaning            # writes next-<batch>.txt with the full prompt
# paste it into a chat, save the reply as answer.json
gameloc proofread submit meaning <batch> answer.json --reviewer "Olena"
gameloc proofread advance edit            # once meaning is complete
gameloc proofread status
```

Manual and automatic answers can be mixed within one run.

## Resolving the rest

`export` leaves lines that stages could not settle (verify `reject`, `needs_review`, a failed check) in `review.json`.
`resolve` is a fourth stage for them: the model sees the sources, the current text, the rejected proposal, the reason
and every reviewer note, and writes the final text (`final` + translation, validated like `change`) or `needs_review`.

```bash
gameloc proofread export                 # writes review.json
gameloc proofread resolve                # answers resolve packets, then exports again
gameloc proofread next resolve           # or by hand / with an outside agent: next + submit
```

Edit `review.json` before `resolve` to drop lines a human should handle. Lines whose draft changed since
the snapshot are skipped.

## One-pass edit

`gameloc edit` works exactly like `check` (same scenes, sessions, validation and one retry of a rejected fix) with an
editor's prompt: besides the check's problem types it rewrites `style` (flat or over-literal wording, a voice that does
not fit the speaker, a joke that does not land). Fixes get status `edited`; the log is `edit.jsonl`, the list
`edit_changes.csv`, the prompt `[prompt] edit_file`. Run it after `check` and read a sample of the changes.

## One-pass check

`gameloc check` is a cheaper review of the whole game. The model reads each scene and reports only lines with a
concrete problem (`gender`, `address`, `unnatural`, `meaning`, `term`; Ukrainian also `russism`), with the corrected
line. A fix that passes validation is stored at once with status `checked` and the previous text.

```bash
gameloc check --limit 200                 # a trial: read check_changes.csv before going on
gameloc check                             # the rest; rerun to resume
```

- It uses the `[proofread]` provider, `workers`, `attempts`, `max_chars`, `batch_chars` and `max_records` (default 40).
- `check.jsonl` remembers lines by their wording: a rerun skips them until the text changes. Hand edits are skipped.
- `term` proposals are never applied, only logged in `check_changes.csv` with `review:` in the `rejected` column.
  On a 26,000-line visual novel 17 of 65 such fixes were harmful: they forced the dictionary form, broke the vocative
  or replaced a nickname with the full name. Apply the good ones with `gameloc fix`.
- The check found 1,754 fixes there. Only a sample of them was read, so read a sample in your project too; it is
  compared with neither three-pass proofreading nor a human review.
- `[prompt] check_file` replaces the prompt; `[prompt] rules` and `rules_file` are appended to it, so put the table
  of ти/ви pairs and the narration rules there.

## After proofreading

`review.json` lists, for every line that did not pass, the reason, the source, the draft, the proposal and the notes of all stages.
A convenient loop for a human editor:

```bash
gameloc sheet-export review.csv --scene chapter1
# the translator edits the "translation" column
gameloc sheet-import review.csv           # validation + status "manual"
gameloc set ev12_034 "Fixed line"         # one line, e.g. after a play test
gameloc fix fixes.json                    # a reviewed list: [["ev12_034", "old words", "new words"], ...]
```

`fix` keeps the corrections in one file you can read and rerun, for example after a retranslation: a done fix is
skipped; a fix whose old text is gone or whose result fails validation is reported and the exit code is 1. Ids of another project file only count as `unknown_ids`, so one list can serve several streams.

Hand edits are never sent to proofreading again unless `prepare --include-manual` is given, so a later
run does not overwrite what a human fixed. The checkpoint keeps who decided: `manual` for a person
(`sheet-import`, `set`, `fix`), `unified` for `names --apply`, `proofread` for the review itself.

Item, skill and place names are translated batch by batch, so one source name may end up with several
spellings. `gameloc names` lists them in `names.json` with the spelling it would choose: the first one that
passes validation (length, `[fit]`) in every line — the glossary target, then the spellings the lines use,
most used first, ties going to the shortest. Only single-line, tag-free source texts up to `--max-len`
characters (40) outside dialogue scenes count. `names --apply` stores the choice with status `unified`.

`gameloc audit` checks the whole checkpoint (tags, scripts, Latin words, length, forbidden glossary variants);
`audit --terms` also reports glossary terms of the source whose translation (by word start, so inflected forms
count) is missing; `audit --requeue` sends problematic lines back for translation.

To look a line up: `gameloc show <id> --context 3` prints it with its neighbours, sources and translations;
`gameloc grep 'regex'` searches sources and translations.
