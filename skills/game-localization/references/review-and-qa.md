# Review and QA

## Contents
1. Why full review passes fail
2. Locks
3. Model-free detectors
4. One-pass check (default)
5. Targeted model review
6. Judge protocol
7. Naturalness pass
8. Playtest triage

## 1. Why full review passes fail

**Three-pass proofreading** (`gameloc proofread`: meaning → edit → verify) is not the default any more. Every stage
gets licence to "improve" lines, so good translations drift towards the source wording: more literal, flatter voice,
jokes explained instead of played. Use it only when the user asks.

Observed on a 37k-row review with whole scenes, speakers, cast and relationship notes in every packet:
- it did not catch addressee-gender errors that were obvious from the line above (the stage asked "is the meaning
  conveyed?", never "who is addressed and do the forms agree?");
- packets of 27–57k characters with dozens of rows spread attention thin;
- many relationship notes per row said nothing decisive;
- choice rows had no speaker and no rule saying whom they address;
- in a shifted scene it followed the authoritative language into the wrong row;
- every pass also rewrites some good lines, so human fixes get lost unless locked.

A narrower whole-game pass did better on a game with reliable speaker windows: it reported only named problem types
and left other lines alone (see SKILL.md). The failure above is about broad questions and unreliable context.

## 2. Locks

Derive the lock set from the translation history (reviewer = hand edit / playtest fix / capture fix). Every automated
stage skips locked rows; detectors report them separately if at all.

## 3. Model-free detectors

| Class | How |
|---|---|
| untranslated | target empty while source has letters — includes rows the translatable filter skipped (source is punctuation only, e.g. "……" with English "Hrm...") and duplicates left behind |
| font | characters the font lacks (e.g. lowercase Latin "x9" when only capitals exist) |
| slash forms | `word/word` alternatives such as "tired(m)/tired(f)" |
| speaker gender | gendered words agreeing with "I" vs the speaker's gender (hero choices use the hero) |
| addressee gender | gendered words agreeing with "you" vs the addressee table |
| row shift | names from the neighbouring reference row instead of this one; marker-line pairs |

Gender agreement for inflected languages: use a morphological analyzer (Ukrainian/Russian: pymorphy3 with the
language dictionary). Rules that kept precision high:
- split into clauses on punctuation and dashes before looking near the pronoun (subordinate clauses agree with other
  subjects: "she said that I…");
- count past-tense verbs; count adjectives/participles only predicatively (not followed by a noun — "all the time"
  is not about the speaker); of pronouns count only "myself/yourself" (сам/сама);
- ignore abbreviation readings; skip words that also have a noun/adverb reading;
- pronoun-less cases worth adding: "yourself + 2nd-person verb" (сам знаєш), imperative "be + instrumental
  adjective" (будь таким/такою).
Keep a regression test with every error players reported.

## 4. One-pass check (default)

`gameloc check` sends whole scenes with sources, speakers and current translations and asks only for concrete
problems of named types (gender, address, meaning, untranslated, unnatural, russism, term). Lines without a problem
are not returned, so they cannot be damaged.

1. Lock hand edits first (`gameloc set` / `fix`); check never touches them.
2. Pilot: `gameloc check --limit N` (or `--scene`) on a copy of the store, read `check_changes.csv`.
3. Run the whole game; it resumes from `check.jsonl`.
4. Read every `gender` change and every `term` proposal, and a sample of the others. On one project: 1,754 fixes
   over 26,455 lines; `term` fixes were wrong in 17 of 65 (forced dictionary forms, broken vocative, a nickname
   replaced by the full name), so gameloc only logs them as `review:` lines for a person. In the catalog pass 1 of 14
   gender/address changes was wrong.
5. Reject wrong fixes with `gameloc fix` (list of `[id, old, new]`), which also locks them.

**Gender-only pass with a second witness**: when an official translation in a gendered language exists, send only
the lines where it or the target marks gender, with that translation as context, and ask about gender alone. Keep
its own log so the general check does not skip those lines, and exclude the player-gendered hero, whom such
translations often default to male.

**Address pairs with forbidden variants**: keep a relationships file (from, to, period of the story, source form,
target form, register, forbidden variants such as a wrong title) and let `gameloc audit` flag the forbidden ones.

## 5. Targeted model review

Input per flagged row: a small window (5–15 rows) around it with source texts, speaker, addressee, label, walkthrough
excerpt, the current translation, and the detector's reason. Ask one question per error class and require a
structured answer before any verdict:

```json
{"id": "...", "speaker": "...", "addressee": "...", "addressee_gender": "...",
 "gendered_words": ["..."], "error": true, "fix": "minimal edited line", "why": "..."}
```

Minimal means: change only what the error requires; keep register, tags and page breaks.

## 6. Judge protocol

- A different model family from the proposer (errors correlate less).
- Sees the same window plus original and proposed text; answers accept / reject / rewrite with a reason.
- Default reject when uncertain; rewrite only with a stated error.
- Apply through the validator; store previous text and reviewer id for rollback.
- First batch: show the human 20–30 random decisions; continue automatically only if the sample is clean.

## 7. Naturalness pass

Separate and optional. Score each line 1–5 for idiomatic, in-voice target-language dialogue; propose 2–3 rewrites
only below a threshold; a judge or human picks one or keeps the original. Never run it on locked rows.

## 8. Playtest triage

1. Find the row: search the visible text in the output; mind that screenshots may show an older build.
2. Pull context: source languages, neighbours, speaker, addressee, walkthrough excerpt, choice menu.
3. Classify: addressee/speaker gender, choice fit, shift, untranslated, font/UI placeholder, meaning, naturalness.
4. Fix and lock; note sibling rows with the same issue (same speaker pair, same menu).
5. Ask why the pipeline missed it; add a detector rule and a test.
6. Do not rewrite lines that are only unusual-looking; when the player says some screenshots were sent by mistake,
   revert purely stylistic edits and keep error fixes.
