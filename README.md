# gameloc

**English** | [Українська](https://github.com/dreikk91/gameloc/blob/master/README.uk.md)

**gameloc** (game localization) is an engine-agnostic library and CLI for AI translation, checking and
editing of video game text. One TOML file describes a game: where the strings live,
which source languages they come in, which engine tags they contain and which AI API to use.
From there the pipeline is the same for Unity, Unreal Engine 5 and custom engines.

## Features

- **Any game files**: JSON (list, `id → object`, `id → string`, nested path), JSONL, CSV/TSV, gettext PO
  (Unreal Engine export); globs over hundreds of files; custom formats through a `module:factory` plugin.
- **Multiple source languages**: e.g. Japanese as the authoritative source plus English as a reference;
  languages may live in separate files joined by id.
- **Any API**: OpenAI-compatible (OpenAI, Anthropic, OpenRouter, DeepSeek, Mistral, Groq, Ollama, LM Studio,
  vLLM, Copilot proxies), native Gemini, any command-line tool (`codex exec`, `claude -p`, `gemini`...).
  `codex exec` (the default, `gpt-6-luna` with high reasoning) translates in sessions: a scene goes whole into one
  session, short scenes share one up to 16000 characters, the system prompt is sent once and later prompts carry only
  new data; no user config, MCP servers, AGENTS.md, skills, plugins, hooks or agent tools reach the model.
  Third-party providers plug in through entry points.
- **Checkpoints**: every accepted line is written to `translations.jsonl` immediately (fsync). Interrupt it,
  run it again, and it continues where it stopped. When the source text changes, the line is translated again.
- **Tag protection**: `<color>`, `{0}`, `{Name}`, `%d`, `\n` and your own regexes are masked as `{0}`, `{1}`…
  and verified after translation.
- **Validation**: tags, forbidden characters (CJK; Russian-only letters for Ukrainian), characters missing from the
  game font, dialogue box fit (pixel widths, word wrap, line count), byte limits, untranslated Latin words,
  line length limits. Rejected lines go back to the model together with the error.
- **Glossary first**: `wiki` turns a WikiTeam3 / `Special:Export` dump into glossary candidates (characters, races,
  items, locations, skills, terms) and counts what the glossary still misses; `translate` needs characters and terms.
- **Context**: whole scenes per batch, speaker with grammatical gender and the addressee from the game script, the
  scene's full cast, an optional address table (ти/ви per pair, changing from a given scene on), character profiles
  and glossary entries relevant to the batch. Parts of a long scene go in order through one worker and see
  the already translated earlier lines.
- **One-pass check** (the default review): `check` reads whole scenes and fixes only lines with a concrete problem;
  `edit` is the same single pass with an editor's prompt for style and flow.
- **Optional three-pass proofreading** `meaning → edit → verify` (`proofread --three-pass`) with an immutable snapshot
  and a manual mode for any chat UI.
- **Optional texture redrawing**: `textures` measures the style of text drawn into textures (gradient, rim, glow,
  shadow, spacing, weight) and redraws it with the translation; `pip install gameloc[textures]`.
- **Hand edits stay**: `set`, `fix`, `sheet-import` and `names --apply` are never overwritten by later proofreading runs.
- Deduplication of identical lines, batch splitting on context overflow, parallel workers, rate limits/RPM,
  fallback model chains, token statistics, audit, CSV sheets for human editors.
- **Zero dependencies** for the text pipeline: Python ≥ 3.11 standard library only. Fully typed (`mypy --strict`).

## Installation

```bash
uv tool install gameloc        # as a CLI
uv add gameloc                 # as a library in your project
pip install gameloc            # or with pip
```

## Quick start

```bash
gameloc init                   # writes a commented gameloc.toml
# edit [source] to point at your files; the default provider is codex exec (gpt-6-luna, high) in sessions
gameloc wiki dump.xml          # glossary candidates from a WikiTeam3 / Special:Export dump, and what is missing
gameloc status                 # how many lines were found and translated
gameloc translate --dry-run    # print the first prompt, send nothing
gameloc translate              # translate everything (Ctrl+C is safe; needs characters and terms in the glossary)
gameloc check                  # one-pass check (also what a bare "gameloc proofread" runs)
gameloc edit                   # optional one-pass editing for style and flow
gameloc export                 # write translations into copies of the game files
```

Minimal configuration for Unity JSON files:

```toml
game = "My Game"
target_lang = "uk"
provider = "gemini"

[source]
path = "Assets/Localization/en/*.json"
scene = "@file"

[source.langs]
en = "text"

[providers.gemini]
type = "gemini"
models = ["gemini-flash-latest", "gemini-flash-lite-latest"]
rpm = 10
```

## Commands

| Command | What it does |
|---|---|
| `init` | write a `gameloc.toml` template |
| `status` | progress: translated / pending / stale, top pending scenes |
| `translate [--scene S] [--ids ...] [--limit N] [--provider P] [--model M] [--workers N] [--retranslate] [--dry-run]` | translate |
| `test [--provider P]` | send a tiny request to a provider |
| `audit [--requeue] [--terms]` | re-validate stored translations, find forbidden glossary variants (and missing terms) |
| `show ID [--context N]` / `grep REGEX` | a line with its neighbours / search sources and translations |
| `export` | write translations into the game files (`[output]`) |
| `sheet-export FILE.csv` / `sheet-import FILE.csv` | spreadsheet round trip for human editors |
| `check [--scene S] [--limit N] [--provider P] [--model M] [--workers N] [--dry-run]` | one pass over stored translations: the model reports only real problems, valid fixes are stored, glossary proposals are logged |
| `set ID TEXT` | store a hand edit of one line (e.g. after a play test); proofreading leaves hand edits alone |
| `fix FILE.json [--dry-run] [--force]` | apply a reviewed list of `[id, old, new]` substitutions as hand edits; safe to repeat |
| `names [--apply]` | one spelling per short name (items, places, skills) translated differently in different batches |
| `proofread auto` | continue the latest run or start a new one, run every stage, export |
| `edit` (same options as `check`) | one editing pass: rewrites lines that do not read like a native game script; status `edited` |
| `textures [NAME...]` | optional: redraw the text of textures in the original style (`[textures]`, `pip install gameloc[textures]`) |
| `wiki DUMP.xml... [--out F]` | glossary candidates from MediaWiki XML dumps, counted per kind against the glossary |
| `proofread` / `proofread --three-pass` | the one-pass `check` / the optional three-pass review (`proofread auto`) |
| `proofread prepare / run / advance / next / submit / status / export / resolve` | three-pass proofreading actions; `resolve` settles `review.json` |
| `stats` | requests and tokens per provider/model |

Global options: `-c path/to/config.toml`, `-v` (verbose log).

## Documentation

- [Configuration](https://github.com/dreikk91/gameloc/blob/master/docs/en/configuration.md) — full `gameloc.toml` reference
- [Engines and formats](https://github.com/dreikk91/gameloc/blob/master/docs/en/engines.md) — ready-made recipes for Unity, UE5 and custom engines
- [Providers](https://github.com/dreikk91/gameloc/blob/master/docs/en/providers.md) — APIs, CLI tools, limits, fallback models
- [Proofreading](https://github.com/dreikk91/gameloc/blob/master/docs/en/proofreading.md) — one-pass check and edit, optional three-pass review, manual mode
- [Extending and library use](https://github.com/dreikk91/gameloc/blob/master/docs/en/extending.md) — Python API, custom formats and providers, publishing to PyPI

## Development

```bash
uv sync
uv run pytest
uv run mypy
uv run ruff check src
```

License: MIT.
