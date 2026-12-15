# Source analysis and context data

## Contents
1. Text extraction and the patch contract
2. Region alignment
3. Speakers
4. Addressee table
5. Walkthrough context
6. Data layout
7. Fonts, boxes and rebuild

## 1. Text extraction and the patch contract

- Find the tokenizer in the executable (control byte ranges, multi-byte lead bytes, terminators, page/line codes,
  voice/colour/name-insert codes). Write an encoder/decoder pair and a round-trip test on every table before
  translating anything.
- Decide which version you patch; its tags are the contract. A tag that exists only in the other region's text must
  not appear in the translation.
- Extract limits as data: glyph set of the font (often no lowercase Latin, no typographic quotes/dashes), pixel widths
  per glyph, box width with and without a portrait, lines per page, byte budgets of fixed-size tables. Feed them to
  the validator.
- Mark rows that are labels (window names, menu headers) vs dialogue; labels often precede dialogue in the same
  table and are where regional differences hide.
- Export rows in execution order (follow the bytecode/script flow), not in storage order; keep engine identifiers that
  look like words (`MoveU`, `case1`) out of the translation set.
- Fixed-size records: store the byte budget per row (slot size including the terminator, shared budgets of packed
  fields), validate encoded length, and never truncate on insertion.
- Subtitles that exist as a full cue plus split parts (A/B) must split the translated content the same way; a
  translation of the whole sentence in every part shows the sentence two or three times.
- Subtitles without script data (burned-in or audio-only): the speaker comes from audio and picture per cue; a mentioned
  name or voice pitch is not enough, and a cache keyed by source text alone reuses a line with the wrong gender.
- A full decompile dump (e.g. Ghidra headless → one C file) is searchable from the shell and survives without a
  running GUI; use it to locate handlers before opening an interactive session.
- Script-command engines (inline commands for "set speaker", "show window", "wait for key", "new page", "insert name"
  mixed into the text): count every command head over the whole script with one example each, write the tokenizer
  from that list, and assert that no command character is left in any text run. Store per row the commands of the
  turn's start and end in a rebuild skeleton; assert skeleton + original rows == original archive for every message
  before translating.
- Container layers are usually standard and documented (disc/package image → filesystem → compressed files →
  message archives); write small readers for them rather than depending on GUI tools, and prove each layer round-trips.
- Message labels and file names often carry facts the text does not (scene ids, per-gender variants of a scene, which
  character a one-liner belongs to); read them before deciding how to group scenes or handle the hero.

## 2. Region alignment

Symptoms of a shift: the authoritative-language text of row i means the reference-language text of row i±1; system
lines with fixed meaning sit on the wrong row; names in the two languages disagree; a translation is fluent but
answers a different question.

Checks, cheapest first:
1. Marker lines: recurring system strings with a known meaning in both languages (a "party defeated" message, a
   save prompt). Any scene where a marker pair is broken is shifted somewhere.
2. Names: a row whose reference text names someone the translation lacks, while the translation names someone from
   the neighbouring reference row.
3. Voice anchors and page counts per row.
4. Label counts at the top of each table per region.

When a shift is found, move the drafts (row i gets row i−1's draft), then repair the boundary rows by hand; a shift
usually ends where one region has an extra repeated line. Re-run the marker scan over the whole game afterwards.

## 3. Speakers

- Find the dialogue window opcode; it usually holds window id, mode bits, actor id, portrait/position parameters and
  a text reference. Map text references to table indices exactly (offsets such as "label count + 2" are common).
- Store per row: actor, displayed label, status (confirmed / dynamic / ambiguous / unresolved), evidence offset.
- Runtime actors (the hero's name, a party member chosen at runtime) stay "dynamic"; do not guess.
- Build the cast from the executable's name tables plus wiki/fan data (`preparation.md` has the card format and source
  rules); record a global gender only for real characters, never for pooled generic labels.

## 4. Addressee table

First take what the engine states for free: characters entering, leaving and clearing the screen give the people
present at each turn; one other person present is normally the addressee; a camera "look at" command names whom the
speaker turns to; a name in the vocative, a talk command with a target actor or a reply window opened for one
character settle it too. Put the settled addressee into `[source] addressee` (`to`) and the rest into context fields
(`present`, `looks_at`); without `to` the model takes the participants from the scene's cast. When the script does
not settle it (a crowd, an off-screen voice, a branch whose target is set at runtime), leave `to` empty: an empty
field costs nothing, a wrong one forces a wrong gender. Check what each field really encodes (a model id is not a
gender).

Build a model-annotated table only after an A/B on hard scenes shows that translating whole scenes with engine speakers and the cast
gets addressees wrong (see SKILL.md); with named speaker windows it may add nothing but cost.

Annotate once per scene on source languages only; cache per scene; run in parallel workers; resumable.

Prompt essentials (adapt names):
- data: every row in table order with id, speaker ("CHOICE" for hero menu rows, "-" for narration), source texts,
  displayed label, walkthrough excerpt for menus, and the cast entries of the scene's speakers plus the hero;
- how the script works: silent hero; choices answer the asker; variants/branches/separate NPC talks in table order;
  NPC approached by the player talks to the hero; minor characters address the hero; companions who call the hero
  "Master" talk to him unless they name someone;
- allowed answers: participant, hero, "group", "none", "unknown", or a name present in the line;
- JSON only: participants + id → addressee.

Validate in code; anything else becomes "unknown". Measure on a gold set built from playtest reports before running
the whole game. About one minute per 400-line scene at high reasoning effort; whole scenes up to ~140k characters
fit one request.

Engine refinements (optional): portrait slot/side per window (two-portrait conversations), the actor that triggered
the event (talk target), portrait-clear commands as conversation boundaries.

## 5. Walkthrough context

- Parse numbered choice blocks ("1. …", "2. …") and the prose above them.
- Normalize: lowercase alphanumerics only; drop the default hero name and engine name tags; drop "(grayed out)".
- Match a block when at least max(2, n−1) of its choices equal a consecutive run of choice rows; anchor on any
  choice, not only the first (guides contain typos).
- Attach the excerpt to the choice rows and to the row just before the menu.
- Expect ~90% coverage; do not fuzzy-match the rest blindly.

## 6. Data layout

Keep each kind of context as its own file keyed by row id (speakers, addressees, walkthrough excerpts, locks), merged
into the source as context fields that do not enter the record hash. Then every later tool — translation,
detectors, judge — reads the same facts, and improving one table does not invalidate translations.
The speaker label and every source language do enter the hash: settle them before the mass run.

## 7. Fonts, boxes and rebuild

- **Read the font format and coverage** before choosing typography: list which code ranges exist and their advances.
  Ranges outside Latin-1 (Japanese JIS Cyrillic, fullwidth punctuation) are often monospaced at the CJK cell width,
  and the renderer may treat any code above 0xFF as a full cell. Count which Latin-1 characters the source text really
  uses (one English script used 8 of them, 24 times in all); the free Latin-1 slots are drawn proportionally like
  English, so remapping the target alphabet into them avoids the monospace problem. The translation stays in real
  letters; only the exporter maps them to slots.
- **Choose the replacement typeface by rendering**, not by eye on an atlas crop: decode the atlas (console GPU textures
  are often tiled, e.g. 8×8 tiles in Z/Morton order; try that before assuming a corrupt or encrypted file), draw a line of the game's own glyphs and the candidates at the matching cap
  height and 16 grey levels, and show the image to the user. A crop of rare Latin-1 glyphs once looked like a serif face
  while the dialogue font was a bold rounded sans.
- **Box size from the original, in pixels**: measure every original line with the font's advances; the box width is
  the widest line, the lines per page the dominant count (a maximum over 63,000 pages picked up two outliers with
  three lines). Wrap translations by pixels at export and insert page breaks when a turn overflows; reserve a width
  for inserted names and take the wider form of a gender switch; never break inside a switch.
- **Take only letters from a donor font**: a CJK-oriented face (such as one with Japanese coverage) draws `…`, `・` and
  fullwidth punctuation at mid-height or on a full cell. Copy an explicit whitelist (the target alphabet, apostrophe,
  quotes), keep the game's own punctuation, write the ellipsis as three full stops, align every copied glyph to the
  game's baseline, and check a rendered line containing "...", apostrophes and quotes before building.
- **Glyphs the font lacks** (for example one dash shape of three) go into `[validate] forbid` so the model gets the
  error.
- **Other font shapes**: vector fonts in shipped resources (Flash/Scaleform, OTF) can get the missing outlines from a
  matching Unicode face while keeping font names and resource links; fixed single-byte encodings get a charmap that
  maps the target letters to remapped glyph slots, shared by every encoder (dialogue, executable, menus).
- **One game, several render paths**: subtitles may work while battle captions or big titles show "?" because they use
  a separate cached glyph set. Find each path from a screenshot before patching code; an executable/DLL patch that
  crashes is rolled back to the verified originals, and the affected strings stay in the source language meanwhile.
- **Box width varies inside one box**: a portrait, an icon or a name plate narrows the line, and some engines break a
  too-wide line by themselves even mid-word. Measure the narrow case separately and validate against it.
- **Saved games keep text**: some games store names (party, class, custom) encoded with the glyph map of the build
  that wrote the save; changing the map later corrupts them in old saves. Note it for testers or redirect known
  strings.
- **Input**: key names shown in prompts may come from the keyboard layout; test with the target-language layout
  active and document the workaround if the game misreads it.
- **Rebuild into an overlay** rather than the original files when the platform has one (a mod/overlay folder of the
  console loader or emulator, a patch archive the game loads last), write only changed archives, and re-read what you
  wrote.
