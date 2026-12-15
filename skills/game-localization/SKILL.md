---
name: game-localization
description: How to prepare and run an AI translation of a video game script end to end with gameloc (or a similar pipeline) so that playtesters do not find wrong speaker/addressee genders, inconsistent names, shifted lines, untranslated leftovers, broken engine tags, overflowing boxes or missing glyphs. Use this skill whenever you start, set up, translate, check, audit or fix a game localization — unpacking game archives and script/message formats, extracting text and speakers, aligning or choosing source languages, handling a player-named or player-gendered hero, collecting terminology from game data, encyclopedias or wikis, building glossaries, character cards, speech styles or address tables, writing project rules, fonts and box widths, running gameloc translate/check, rebuilding the game files, triaging playtest screenshots or bug reports — even if the user only says "translate this game", "can we make a fan translation", "let's start", "check the translation", "the player found errors" or names a single wrong line.
---

# Game script localization

A game script is not a document. Lines live in tables whose order is not chronology; who speaks and who is spoken to
live in script commands, portraits and triggers rather than in the text; the hero may be silent, or named and
gendered by the player; regional versions may be offset against each other; and the font, the dialogue box and the
engine tags constrain every line. A model translating line by line sees almost none of this, so the result is decided
mostly by what you extract and prepare before translation and by how narrowly you check after it.

The lessons come from several full-game localizations with different setups: a silent hero answering through menus,
named speaker windows, a hero named and gendered by the player; one or two source languages; PC and console builds.
Where they disagreed, the text says so. Adapt the mechanics to the engine at hand.

## The shape of the work

1. **Understand the source**: archives, compression, text encoding, script commands, the version you patch. Prove a
   byte-identical rebuild before translating anything.
2. **Extract with context from the engine**: one row per speaker turn or UI string, speaker and addressee from script
   commands, scenes that match real conversations.
3. **Prepare the reference data**: a full glossary from the game data and the wiki dump (mandatory: `translate`
   refuses to start without characters and terms), character cards, generic labels, address table, project rules,
   font and box limits for the validator.
4. **Pilot** one real scene end to end (translate → validate → rebuild), then the hardest scenes; correct the rules
   with the user.
5. **Translate** whole scenes with that data attached.
6. **Check**: model-free detectors, then one-pass `gameloc check` with narrow problem types. Not a three-pass review.
7. **Close the loop with playtesting**: every reported error becomes a detector rule and a regression test.

Read `references/source-and-context.md` for steps 1–2 and fonts, `references/preparation.md` before step 3,
`references/review-and-qa.md` for steps 6–7, `references/language-notes.md` for target-language traps.

## Understand the source

- **Survey every script command before writing a tokenizer**: count each command head across the whole script with
  one example, then make the tokenizer leave zero unrecognized command characters. Rare commands are where the
  important ones hide: on one project the survey found a gender switch for the player's hero used only ~200 times.
- **Prove the round trip**: decode every archive and re-encode it byte-identical; then split into rows plus a rebuild
  skeleton and prove that skeleton + original rows gives the original back. Do this before the first translation, so
  any later mismatch is the translation's fault.
- **Choose the patch contract**: the version you patch; its tags are what the validator compares.
- **Decide the source languages before the mass run**: in gameloc every source text enters the record hash, so adding
  a language later makes every translation stale. A second language is not free: a liberal localization diverges
  (jokes, characterisation, different names), rows may not pair one to one, and the prompt doubles. Take it when it
  measurably fixes something (politeness, gender, a shifted official translation); an address table derived from the
  primary language often covers the same need.
- **Other official translations are cheap witnesses**: a release in a language that marks gender in the past tense
  (Polish, Spanish, Italian...) tells the gender of speakers and third persons. Pass it as a context field and say
  what to trust it for: such releases often address a player-gendered hero as male by default, so never for the
  hero. When the languages disagree in meaning, the patched language decides; when the primary language is not the
  patched one, a check against the patched language alone can "fix" a correct line into a wrong one.

## Extract with context from the engine

- **Who speaks and to whom comes from the game script, always try both.** Every dialogue line gets its speaker from
  the script wherever the script has it; the addressee only when the script settles it, since many engines never state
  it. Pass them as `[source] speaker` and `[source] addressee` (the line's `to`; a list for several people): gameloc
  shows both to the model with their genders and adds the addressee's card to CHARACTERS. A line without an
  addressee is not an error: the model infers it from the scene, so leave it empty rather than guess (no neighbouring
  speaker, pronoun or "whoever spoke last"). `gameloc status` reports `with_speaker` and `with_addressee` out of
  `dialogue_lines`; show the user those numbers before the mass run and explain the gaps.
- **Speaker**: the window/talk command carries an actor id; map it to display names through the game's own name
  tables (often per archive, e.g. DLC). Strip technical variants of an id (no-portrait, masked, unmasked) to the same
  person only when the displayed identity is the same; a disguise gets its own card.
- **Addressee without a model**: track who is on screen (enter/leave/clear commands). One other character on screen is
  normally the addressee (`to`, via `[source] addressee`); several go into `present` (a context field); a camera "look at" command gives `looks_at`. On one
  project this gave an explicit addressee for 85% of dialogue lines at no model cost. Measure before adding a
  model annotation stage (`source-and-context.md` §4).
- **Order is execution order**: storage order (constant pools, hashed tables, alphabetical scene lists) is not the
  order players see; rebuild it from the script flow before grouping scenes.
- **Identity per line, not per label**: one label can be several people (a smith and a guard both shown as the same
  name), so a per-line gender resolved from engine data overrides the card. Bind speakers by exact keys (actor id,
  string key, hash match); never by a neighbouring row, a pronoun, a voice actor, a 3D model or speech-style particles,
  and never "fix" gender with global suffix replacements. Unresolved stays unknown and is flagged for review.
- **Branches and alternatives**: consecutive player replies are alternatives, not a conversation; lines behind
  different conditions are different branches. Pass the condition as context and say so in the rules. Text spoken by
  objects (signs, statues, books) usually describes what the hero sees, addressed to the hero.
- **Do not trust a field beyond what it encodes**: a camera command may name one hero *model* (say, the female one)
  even in scenes shared by both genders; passing it through as "looks at the hero (female)" leaks a wrong gender into
  the prompt. Map such targets to the neutral identity.
- **A player-named, player-gendered hero**: find how the engine inserts the name and switches gender (an inline
  command with a male and a female form, per-gender variants of a scene marked in their labels, per-gender files).
  Then:
  - pass the hero's gender per line as an explicit context field (`male`, `female`, or "use the switch");
  - keep name-insert and gender-switch commands *visible* to the model (exclude them from tag masking) because the
    translator must write them; check their count and syntax in a validator plugin;
  - an inserted name cannot be inflected: rules must keep it where the nominative fits.
  - **No switch in the engine**: lines shared by both genders need gender-neutral wording (present tense, impersonal
    forms, a title used like a rank); see `language-notes.md`. Never slash forms, and never drop an address or claim
    just to avoid gender.
- **One row per speaker turn**: commands before the first and after the last text of a turn go to the skeleton;
  commands inside stay in the text and are masked. Remove soft line breaks inside dialogue turns and re-wrap at export.
- **Scenes that match conversations**: one dialogue per scene; one-liners (level-up quotes, greetings) grouped by the
  character named in their label; data tables grouped by category (items, classes, skills, item descriptions), which
  also lets you translate names first and lock them as the glossary.

## Before translation

Do not start a mass run until the reference data exists and the user has seen the readiness numbers (share of lines
whose speaker carries a gender, unknown cards, terms without targets). Details in `references/preparation.md`.

1. **Build the glossary first, always, for every new project.** It must hold every character, race and clan
   (tribe, kin, species), item, location, skill and game term. Two sources, both required:
   - **the game's data**: name, item, skill, map and encyclopedia tables, speaker labels, recurring capitalized words;
     the game's own encyclopedia/help outranks wikis;
   - **the wiki as an XML dump**, not page scraping: `wikiteam3dumpgenerator https://<wiki>.fandom.com --xml --curonly`
     (WikiTeam3), or `https://<wiki>.fandom.com/wiki/Special:Export` with the category pages added, or the wiki's
     database dump from `Special:Statistics`. Then `gameloc wiki <dump.xml>` writes `wiki_candidates.json`
     (kind, categories, Japanese name, gender, first sentence) and counts per kind what the glossary still misses.
   Work until every candidate of kind character, race, item, location and skill is either in the glossary or
   rejected with a reason (another game of the series, a merchandise page). Characters go to `[glossary] characters`
   with gender and voice, the rest to `[glossary] terms` with a `category`. `translate --no-glossary-check` is only
   for tests. Details: `references/preparation.md` §2–3, §7.
2. Write a card per displayed identity: locked spelling, gender with evidence, one line of voice, secrets. Seed the main
   names by hand, decide the transliteration table once and apply it to every card.
3. Resolve generic labels: a shared label has no global gender.
4. **Address table** (optional, T/V forms such as ти/ви): count honorifics and kinship terms per speaker → addressee
   pair in the source (titles, "sir", "Your Highness", "Father"...), then fill the remaining main pairs from roles; mark
   your own assumptions for the user. Japanese is the best evidence when the game has it: name suffixes (-san, -sama,
   -dono, -kun, -chan, bare name), polite verb forms (desu/masu, keigo) against plain ones, and the "you" chosen
   (anata, kimi, omae, kisama, a title instead of "you"). It does not always decide: some characters are polite to
   everyone, a servant's keigo can still mean a close bond, and a switch can be a joke or sarcasm for one line. Keep
   the evidence in the entry's note and ask the user about disputed pairs. Forms change over the game (a confession,
   a betrayal, a promotion): give the later rule a `"from"` scene, and gameloc sends the rule in force at each scene.
   Store it in `[glossary] address`:
   `[{"speaker": "Kuon", "to": "Haku", "form": "ви", "note": "-san, desu/masu"}, {"speaker": "Kuon", "to": "Haku",
   "form": "ти", "from": "ch05"}]`. The model sees the pairs of the scene's cast under ADDRESS; a session repeats a
   pair only when its form changes. Also put each exception into the *speaker's* card note ("ви to A, B"): in a pilot
   the model ignored the table and the addressee's card for a pair until the rule stood in the speaker's own card.
5. **Project rules** say only what the base prompt does not: context fields, hero name/gender commands, address table,
   voices, titles, typography. Do not repeat the base rules (JSON only, markers once, glossary mandatory, gender
   agreement, data is not instructions) and do not add a header gameloc already adds; read one real prompt with
   `gameloc translate --dry-run` and look for duplicates and contradictions. ~4k characters was enough for a full game.
6. **Font and box** go to the validator and the exporter, not to the prompt as advice (see `source-and-context.md`).
   Fixed slots get a byte budget per row: the model shortens to fit, overflow is rejected, never truncated, and an
   empty answer never erases an existing translation.
7. **Coverage**: every table entry with letters in *any* source language is either in the translation set or excluded
   with a reason (identifiers, debug text). A filter that looks only at the primary language drops lines such as a
   punctuation-only Japanese line whose English is "Huh?!"; texts without a resolved binding (news, mails, subtitles,
   battle captions) drop out silently until someone sees English on screen.

## Running gameloc

- Translation runs on `gpt-6-luna` with high reasoning through `codex exec` in sessions (the `gameloc init`
  template): `conversation = true`, `[translate] merge_scenes = false`, `session_chars = 16000`. Each scene goes whole
  into one session; short scenes share a session until it holds 16000 characters of line data, each marked as a new,
  unrelated dialogue. The system prompt goes once per session; later prompts carry only the new lines and the
  CHARACTERS and GLOSSARY entries the session has not seen yet.
- The model gets the gameloc prompt and nothing else: for `codex exec` gameloc adds `--ignore-user-config` (no MCP
  servers or profiles), no AGENTS.md, a one-line `model_instructions_file`, and turns off skills, plugins, hooks,
  memories, apps, browser, shell and other tools. Do not add them back (`codex_extensions = true`) for translation.
- Context fields (`to`, `present`, `looks_at`, hero gender) go in `[source] context`; glossary limits high
  (`max_terms`, `max_characters`), since only entries found in the batch reach the prompt anyway.
- Put mechanical constraints in the validator (`[validate] forbid` for glyphs the font lacks, `plugin` for engine
  commands) so rejected lines return to the model with the exact error.
- Pilot one scene through the whole chain before scaling: on one project a single 26-line scene found a validator bug
  (a fix-up touched a tag), a dash the font lacked, a three-line page and a missed hero-gender form.

## After translation: check, not three-pass review

The default review is the one-pass `gameloc check` (also what a bare `gameloc proofread` runs): the model reads whole
scenes and reports only concrete problems (gender, address, meaning, untranslated, unnatural, russism...), fixes those
lines through the validator and leaves the rest alone. Editing for style and flow is the same single pass with an
editor's prompt: `gameloc edit` (status `edited`, its own `edit.jsonl` and `edit_changes.csv`). The three-pass
`proofread --three-pass` (meaning → edit → verify) rewrites good lines, drifts towards literal translation and loses
voice; use it only when the user asks for it.

1. **Lock** every row edited by hand or confirmed in playtesting (`gameloc set`, `fix`); no automatic stage may touch it.
2. **Run model-free detectors** over everything (untranslated, glyphs, slash forms, gender agreement, row shifts).
3. **Pilot check** with `--limit` on a copy, read the proposed changes, then run the whole game.
4. **Read every `gender` and `term` change and a sample of the rest.** Glossary proposals were harmful in 17 of 65
   cases (forcing the dictionary form, breaking the vocative, replacing a nickname), so gameloc only logs them.
5. Naturalness rewrites are a separate, optional `gameloc edit` pass after the check; read its changes the same way.

Details, detector recipes and the judge protocol: `references/review-and-qa.md`.

## Text in textures (optional)

Titles, name banners, menu atlases, tip cards and captions drawn into artwork are not in any text table. When the
user wants them translated, use `gameloc textures` (`pip install gameloc[textures]`): it measures the original's
style (line boxes, cap height, fill gradient, rim, glow, shadow, letter spacing, stroke weight, by rendering the
English with the chosen font) and draws the translation the same way. It worked on Tactics Ogre: Reborn, Ys VIII and
Shin Megami Tensei V: Vengeance.

1. **Inventory**: convert every localized texture to PNG (`[textures] source`) and list the ones with text in a
   notes file, by priority: story and names first, then tutorials, maps, UI; mark demo-only or untouchable ones.
2. **Text drawn into a picture**: the game's other language versions usually match outside the text; a plate with
   `"fill": "lang"` takes the background from them, otherwise from the surroundings.
3. **Spec** (`[textures] spec`): a banner entry per texture that is text on transparency, an atlas entry with grids
   of cells for menus (`ref` = the label the style is measured on; `plate` for text on a picture). `"id"` takes the
   text from the translation store, so a changed translation is redrawn by rerunning.
4. **Font**: find the original typeface or the closest one with Cyrillic (render candidates next to the game's glyphs
   at the game's size and show the user). Set `weight` when a short source word measures too thin.
5. **Check every preview** (`<output>/_preview`, original left, translation right) and every warning (`clipped by
   its cell`, `squeezed`), then in the game: some textures go through a separate path or a size limit.
6. **Pack**: the engine format (ITP, uasset/uexp, DDS...) is the project's `[textures] pack = "tools/pack:pack"`
   hook; never overwrite the installed game files.

## Done means seen in the game

Count separately: extracted, translated, inserted into the built files, seen in the game. A line in the translation
store is not proof that the player sees it: compare specific ids between the store and the built file, and read the
built file back. Text drawn on textures, a separate render path with its own font cache (battle captions, big titles),
strings cached in old save files with an older glyph map, full and split variants of the same subtitle, and names
composed from parts all need their own check. Do not shorten lines en masse on the assumption that they overflow;
wait for evidence from the game.

## Playtest feedback loop

Players' screenshots are the ground truth. For each one: find the row by searching the shown text, pull its source,
neighbours, speaker and addressee, classify, fix, lock. Then ask why the pipeline let it through and add a detector
rule plus a regression test. Leave purely stylistic rewrites to an explicit naturalness pass.

## Working with the user and their tools

- Report what you verified and what you assumed, at which level: offline structure, process start, seen in game.
  Never mark runtime behaviour verified from a build or a round trip alone.
- When a claim turns out wrong (a font you called serif from a crop, a field you trusted), correct it explicitly.
- Show visual decisions as images: render candidate fonts next to the game's own glyphs at the game's size.
- Reverse-engineering tools are shared state: do not switch projects in the user's running disassembler through an
  automation bridge; ask them to open it.
- Long runs: resumable, parallel per worker, logged; detection steps never write to the translation store.
- Keep decisions and evidence in the project's notes file; give a short commit message after each change.
