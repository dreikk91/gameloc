# Configuration

**English** | [Українська](../uk/configuration.md)

A project is described by a single `gameloc.toml` file (or `.json` with the same structure).
Relative paths are resolved from the config file's directory. Unknown keys are an error, so typos are caught at once.

## Top level

| Key | Default | Description |
|---|---|---|
| `game` | `""` | game title used in prompts |
| `target_lang` | `"uk"` | target language code; sets the language name in prompts and the language checks |
| `workdir` | `"gameloc_work"` | working directory: checkpoints, logs, proofreading runs, output |
| `provider` | `"openai"` | active profile from `[providers.*]`, or a bare provider type |

## `[source]` — where the strings are

| Key | Description |
|---|---|
| `path` | file or glob (`text/**/*.json`). With several files, ids become `relative/path::id` |
| `format` | `auto` (by extension), `json`, `jsonl`, `csv`, `tsv`, `po` or `package.module:factory` |
| `records` | JSON only: dotted path to the record list/map, e.g. `"strings"` or `"data.lines"` |
| `id` | id field (default `id`; for PO `msgctxt\|msgid`). Without it: the JSON map key or the row number |
| `scene` | scene field; `@file` uses the file name. With several files and no `scene`, the file name is the scene |
| `scene_pattern` | regex that extracts the scene from the `scene` field (or the id): group 1 if present |
| `speaker` | speaker field (character name/key from the glossary) |
| `addressee` | field naming whom the line is said to, from the game script (a name or a list); optional, leave empty when the script does not settle it |
| `context` | list of fields with explanations for the model (developer comments, `extracted` for PO) |
| `max_length` | field holding the maximum visible length of the line |
| `target` | field with an existing translation — imported instead of translated again |
| `skip_pattern` | regex over the primary text: matching records are not translated (technical lines) |
| `tag_lang` | language whose tags form the technical contract (default: the first language) |
| `encoding` | file encoding (`utf-8-sig`; a BOM is preserved as it was) |
| `delimiter` | CSV delimiter |
| `options` | arbitrary table passed to plugin formats |

**Field paths** are dotted: `dialogue_context.speaker.id`. Alternatives are separated by `|` —
the first non-empty one wins: `"speaker_id|speaker"`.

### `[source.langs]` — source languages

Order matters: **the first language is the authoritative source of meaning**, the others are references.

```toml
[source.langs]
ja = "jp"          # Japanese from the "jp" field — primary source
en = "en"          # English — reference (and the tag contract if tag_lang = "en")
```

A language can live in a separate file; records are joined by id:

```toml
[source.langs.en]
field = "text"

[source.langs.ja]
path = "text/ja/{relpath}"   # {relpath}, {stem}, {name} of the current source file
field = "text"
# format, records, id — as in [source], if needed
```

For languages other than `tag_lang`, tags are stripped from the prompt so the model sees one set of markers only.

`replace` cleans a language's text on load, e.g. spaces the game uses to wrap Japanese lines:

```toml
[source.langs.ja]
field = "ja"
replace = [['(?<=[、。！？…])\s+', '']]   # [regex, replacement] pairs
```

The cleaned text is what the model sees and what the checkpoint hashes: changing `replace` later marks
the affected lines as stale.

## `[output]` — where to write

| Key | Description |
|---|---|
| `path` | path template: `{workdir}`, `{relpath}`, `{stem}`, `{name}`. Default `{workdir}/output/{relpath}` |
| `field` | field for the translation. Default: `source.target`, otherwise the first language's field (replaces the original) |

> Do not write output over the source when the translation replaces the original field: the next read would see translated text as the source.

## `[glossary]`

Required: `translate` refuses to start until the glossary holds characters and terms (`--no-glossary-check` for
tests). `gameloc wiki <dump.xml>` lists the wiki articles it still misses, by kind.

```toml
[glossary]
characters = ["glossary/characters.json"]
terms = ["glossary/*.json"]
max_terms = 30
address = ["glossary/address.json"]   # optional
max_characters = 12
```

`address` (optional) is a table of forms of address between characters, which may change over the game:

```json
[{"speaker": "Kuon", "to": "Haku", "form": "ви", "note": "-san, desu/masu"},
 {"speaker": "Kuon", "to": "Haku", "form": "ти", "from": "ch05"}]
```

`speaker` and `to` are character names from the glossary; `from` is a scene-name prefix: the rule holds from the first
matching scene (in source order) until a later rule for the same pair. Prompts list the rules in force for the scene's
cast under ADDRESS. Rules with an unknown character or scene are skipped with a warning.

The file layout is free-form — fields are looked up by common names:

| What | Candidate fields |
|---|---|
| source | `source`, `term`, `original`, `<lang>`, `name_<lang>`, `en`, `name_en`, `name`, `key` |
| translation | `<target_lang>`, `name_<target>`, `preferred_<target>`, `target`, `translation`, `translated` |
| aliases | `aliases`, `alias`, fields of the other source languages; `"A / B"` is split |
| description | `description`, `description_<target>`, `note`, `role`, `voice`, `category` |
| gender | `gender`, `sex` (`male/female/m/f/чоловіча/жіноча/...`) |
| speech gender | `speech_gender`, `speaks_as`: how the character talks about themselves when it differs from `gender` (prompt label `[male; speaks as female]`) |
| forbidden variants | `forbidden`, `consistency_rules[].variant` (used by `audit`) |

Container: a list, an object with a `terms`/`characters`/`entries`/`glossary`/`items` list, or a map `"Shion": "Шіон"`.
An entry with `gender` counts as a character. Prompts only include terms that occur in the batch texts
plus the speaking characters.

## `[tags]` — technical tags

| Key | Default | Description |
|---|---|---|
| `patterns` | `[]` | extra regexes for engine tags |
| `defaults` | `true` | built-in: `<...>` (HTML, Unity rich text, TMP, UE rich text), `{...}`, printf `%s %1$d`, literal `\n \r \t` |
| `newlines` | `true` | real line breaks are markers too (the line count is preserved) |
| `strict_order` | `false` | require the same tag order (for engines where order matters) |

Examples: `'\[[a-z_]+=[^\]]*\]'` (`[flag=x]`), `'#\w+#'`, `'\$[A-Z_]+\$'`, `'&[a-z]+;'` (HTML entities).

## `[validate]`

| Key | Default | Description |
|---|---|---|
| `forbid` | per language | regexes that must not match the visible text. Default: CJK for non-CJK targets; for `uk` also `ыэёъ` |
| `latin` | `true` for Cyrillic targets | Latin words absent from the source are an error. Before validation, Latin look-alikes inside Cyrillic words (`Несiть` with a Latin `i`) are replaced with Cyrillic letters, in translations and proofreading edits alike |
| `allowed_latin` | `[]` | allowed Latin words (`HP`, `OK`, brand names) |
| `max_length` | `true` | check the length limit from `source.max_length` |
| `length_encoding` | — | count `max_length` in bytes of this codec (`cp1251`, `shift_jis`...), tags included: for fixed-size records |
| `charset` | — | regex character-class body of every character the game font has, e.g. `' -~А-ЩЬЮЯҐЄІЇа-щьюяґєії’«»—…'`; anything else is an error |
| `plugin` | — | `module:Class`, a `Validator` subclass used by every command (translate, proofread, audit, sheet-import). Modules next to the config file are importable. See [extending](extending.md#custom-validation-rules) |

## `[fit]` — does the text fit its box

For games with fixed dialogue boxes, subtitles or buttons. Off until `max_width` or `max_lines` is set.

```toml
[fit]
widths = "font_widths.json"   # {"A": 7, "і": 3, ...}; without it every character is 1 wide
default_width = 8             # width of characters missing from the file
max_width = 440               # widest line (pixels, or characters without widths)
max_lines = 3
wrap = true                   # the game wraps at spaces; false: only existing line breaks count

[[fit.rules]]                 # the first rule whose scene glob matches overrides the keys above
scene = "LSD_*"
widths = "subtitle_widths.json"
max_width = 480
max_lines = 2
```

Tags have no width; line-break tags (`\n`, literal `\\n`) start a new line. A translation that does not fit
goes back to the model with the reason ("3 lines, the box shows 2"), like any other validation error.

## `[textures]` — text in textures (optional)

`gameloc textures [names]` redraws the text of textures in the translation, in the style measured from the original.
Needs `pip install gameloc[textures]` (Pillow, NumPy, SciPy).

| Key | Default | Description |
|---|---|---|
| `spec` | — | JSON list of banners (`file`, `en`, `uk` or `id`, `font`, `case`...) and atlases (`file`, `groups`); the format is in the docstring of `gameloc/textures/redraw.py` |
| `source` | `gfx` | the original textures as PNG: `<source>/<file>.png` |
| `output` | `{workdir}/textures` | redrawn PNGs, and before/after previews in `_preview/` |
| `fonts` | `["fonts"]` | project font folders, searched before the system fonts |
| `pack` | — | `module:function(img, file, cfg)` writing the engine's texture format |

## `[translate]`

| Key | Default | Description |
|---|---|---|
| `provider` | — | profile used for translation only |
| `max_chars` | 6000 | request character budget (system + batch) |
| `max_records` | 40 | maximum lines per batch |
| `attempts` | 3 | attempts per line (failed ones return with the error description) |
| `workers` | 1 | parallel requests |
| `group_by_scene` | `true` | keep scenes together in file order |
| `merge_scenes` | `true` | small scenes may share a batch (each scene starts with a SCENE line) |
| `merge_max_lines` | `0` | only scenes with at most this many lines are merged; longer scenes get their own batch (0 = any). A scene is split only when it alone exceeds the budget. Also used by proofreading |
| `dedupe` | `true` | identical lines of the same speaker are translated once |
| `reuse` | `true` | reuse the translation of an identical line from the checkpoint |
| `log_responses` | `true` | write raw replies to `responses.jsonl` |
| `batch_chars` | `0` | characters of line data per batch; replaces the budget derived from `max_chars` (0 = derive) |
| `scene_cast` | `true` | in scenes with speakers, CHARACTERS lists everyone who speaks or is named anywhere in the scene, not only in the batch (also used by proofreading) |
| `context_lines` | 0 | when a batch starts mid-scene, show up to this many earlier lines of the scene (speaker, source, existing translation) as read-only context. Batches of one dialogue scene run in order in one worker, so the earlier lines are already translated |
| `session_chars` | 16000 | conversation providers only: neighbouring dialogue scenes share one session until it holds this many characters of line data, so short dialogues fill a session. Scenes are never cut; each new scene is marked as a new, unrelated dialogue. Within a session CHARACTERS, GLOSSARY and EARLIER LINES are not repeated. 0 = one session per scene |
| `session_by_file` | false | with `session_chars`: only scenes of the same source file share a session |

## `[proofread]`

`provider`, `max_chars` (12000), `attempts` (2), `workers` (1), `context_lines` (12: preceding lines a packet that continues a scene receives),
`max_records` (0: lines per packet; long packets get a shallower review),
`batch_chars` (0: characters of record data per packet,
e.g. `8000` for whole scenes of about that size, instead of subtracting the prompt from `max_chars`),
`check_chars` (0: `check` and `edit` put several short scenes into one message up to this many characters, each under
its own `=== SCENE n/N ===` line). See [proofreading](proofreading.md).

## `[prompt]`

| Key | Description |
|---|---|
| `rules` | extra project rules (text) |
| `rules_file` | the same, from a file |
| `translate_file` | full replacement of the translation system prompt |
| `proofread_file` | replacement of the shared proofreading prompt (stage instructions are appended) |
| `check_file` | full replacement of the `gameloc check` prompt |
| `edit_file` | full replacement of the `gameloc edit` prompt |
| `note_language` | language of reviewer notes (default: the target language) |

Custom prompts may use the placeholders `{game}`, `{target}`, `{sources}`, `{priority}`, `{rules}`, `{note_language}`.
`{0}` markers and JSON braces are left untouched.

## `[providers.NAME]`

See [providers](providers.md).

## Working directory

```
gameloc_work/
  translations.jsonl   checkpoint: the last line for an id wins
  errors.jsonl         lines that failed all attempts (the next translate run retries them)
  responses.jsonl      raw model replies
  stats.json           requests / tokens per provider:model
  audit.json           audit report
  proofread/<run>/     proofreading runs
  output/              export result
```
