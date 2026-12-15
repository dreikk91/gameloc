"""Command line interface: ``gameloc --help``."""

from __future__ import annotations

import argparse
import csv
import io
import json
import logging
import re
import sys
from collections import Counter
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from shutil import rmtree
from typing import Any

from . import __version__, wiki
from .check import Checker
from .config import Config, load_config
from .glossary import Glossary
from .proofread import ALL_STAGES, RESOLVE, Proofreader
from .providers import Provider, create_provider
from .records import Project, Record
from .store import Store
from .text import TagMasker, make_validator
from .translate import Translator
from .util import read_json, read_text, write_json, write_text_atomic

log = logging.getLogger("gameloc")

TEMPLATE = '''# gameloc project file. Paths are relative to this file.
game = "My Game"
target_lang = "uk"
workdir = "gameloc_work"            # checkpoints, logs, proofreading runs, output
provider = "codex-luna-high"   # a [providers.NAME] profile below or a bare type

[source]
path = "strings/*.json"        # file or glob: .json .jsonl .csv .tsv .po
id = "id"
scene = "@file"                # field, or @file to group by file name
# speaker = "speaker"
# context = ["comment"]
# max_length = "max_len"
# target = "uk"                # existing translations to import
# tag_lang = "en"              # language whose tags are the contract

[source.langs]                 # order = priority, first is the primary source
en = "text"
# ja = "ja"

[output]
path = "{workdir}/output/{relpath}"
# field = "uk"                 # default: source.target or the primary text field

[glossary]                     # required: translate refuses to start without characters and terms
characters = ["glossary/characters.json"]
terms = ["glossary/terms.json"]   # races and clans, items, locations, skills, game terminology
# Build them from the game's data and the wiki dump first: gameloc wiki <dump.xml> lists what is missing.
# address = ["glossary/address.json"]   # optional: ти/ви per pair, may change from a given scene on

[tags]
# patterns = ['\\[[^\\]]+\\]']   # engine-specific tags on top of the defaults

[translate]                    # each scene goes whole into one session; short scenes share a session
group_by_scene = true
merge_scenes = false
session_chars = 16000          # characters of line data per shared session (conversation providers)
max_records = 40
batch_chars = 12000
context_lines = 12
workers = 4

[proofread]                    # gameloc check / gameloc edit: one pass, same sessions
max_records = 40
batch_chars = 24000
context_lines = 12
workers = 4

[prompt]
# rules = "Use the informal 'ти' between friends."

[providers.codex-luna-high]
# codex exec in sessions: the system prompt goes once per session, later prompts carry only new data.
# gameloc adds the isolation flags itself (no user config, MCP, plugins, hooks, skills, AGENTS.md or tools).
type = "cli"
model = "gpt-6-luna"
conversation = true
timeout = 900
retries = 2
command = ["codex", "exec", "--model", "{model}", "--sandbox", "read-only", "--skip-git-repo-check",
           "--color", "never", "-c", 'model_reasoning_effort="high"', "--output-last-message", "{output_file}", "-"]

[providers.openai]
type = "openai"
model = "gpt-5-mini"

[providers.gemini]
type = "gemini"
models = ["gemini-flash-latest", "gemini-flash-lite-latest"]
rpm = 10

[providers.local]
type = "ollama"
model = "qwen3:14b"
'''


def require_glossary(glossary: Glossary) -> None:
    """A translation without locked names and terms has to be repaired line by line afterwards."""
    missing = [name for name, found in (("characters", glossary.characters),
                                        ("terms", len(glossary.terms) > len(glossary.characters))) if not found]
    if missing:
        raise ValueError(f"the glossary has no {' and no '.join(missing)}: build [glossary] from the game data and "
                         "the wiki first (gameloc wiki <dump.xml> lists the articles it misses), "
                         "or pass --no-glossary-check")


def _status(cfg: Config) -> dict[str, Any]:
    project, store = Project(cfg), Store(cfg.work_dir)
    translatable = [r for r in project.records if r.translatable]
    statuses: Counter[str] = Counter()
    pending_by_scene: Counter[str] = Counter()
    stale = 0
    for record in translatable:
        status = store.status(record)
        if status and store.translation(record) is not None:
            statuses[status] += 1
        else:
            if store.entries.get(record.id, {}).get("text"):
                stale += 1
            pending_by_scene[record.scene or "-"] += 1
    errors = sum(1 for _ in open(store.errors_path, encoding="utf-8")) if store.errors_path.exists() else 0
    dialogue = [r for r in translatable if r.scene in project.dialogue_scenes]
    return {"records": len(project.records), "translatable": len(translatable),
            # who speaks and to whom, as resolved from the game script: gaps are lines the model must guess
            "dialogue_lines": len(dialogue), "with_speaker": sum(1 for r in dialogue if r.speaker),
            "with_addressee": sum(1 for r in dialogue if r.addressee),
            "done": sum(statuses.values()), "by_status": dict(statuses),
            "pending": sum(pending_by_scene.values()), "stale_source_changed": stale,
            "error_log_lines": errors, "pending_top_scenes": dict(pending_by_scene.most_common(10))}


def _term_stems(target: str) -> list[re.Pattern[str]]:
    """Word starts of a glossary translation, short enough to match inflected forms ("Білдер" -> "білд")."""
    words = re.findall(r"\w+", target.casefold())
    return [re.compile(rf"(?<!\w){re.escape(w if len(w) <= 3 else w[: max(3, len(w) - 2)])}") for w in words]


def audit(cfg: Config, requeue: bool = False, terms: bool = False) -> dict[str, Any]:
    """Re-validate every stored translation and look for forbidden glossary variants
    (``terms``: also for glossary terms of the source whose translation is missing)."""
    project, store = Project(cfg), Store(cfg.work_dir)
    masker = TagMasker.from_config(cfg.tags)
    validator = make_validator(cfg, masker)
    glossary = Glossary.load(cfg)
    # a variant matches at the start of a word, so inflected forms count but "Ех" does not hit "брехуне"
    forbidden = [(term, variant, re.compile(rf"(?<!\w){re.escape(variant.casefold())}"))
                 for term in glossary.terms for variant in term.forbidden]
    stems: dict[str, list[re.Pattern[str]]] = {}
    issues: list[dict[str, Any]] = []
    for record in project.records:
        text = store.translation(record)
        if text is None or not record.translatable:
            continue
        problems = validator.problems(record, text)
        folded = masker.strip(text).casefold()
        problems += [f"'{variant}' should be '{term.target}'" for term, variant, pattern in forbidden
                     if pattern.search(folded)]
        if terms:
            characters, found = glossary.relevant(record.texts.values())
            for term in characters + found:
                patterns = stems.setdefault(term.target, _term_stems(term.target))
                if not all(pattern.search(folded) for pattern in patterns):
                    problems.append(f"glossary: '{term.source}' should be '{term.target}'")
        if problems:
            issues.append({"id": record.id, "scene": record.scene, "source": record.source,
                           "translation": text, "problems": problems})
            if requeue:
                store.requeue(record, "; ".join(problems))
    path = cfg.work_dir / "audit.json"
    write_json(path, issues)
    return {"issues": len(issues), "requeued": len(issues) if requeue else 0, "report": str(path)}


def _row(record: Record, store: Store) -> dict[str, Any]:
    return {"id": record.id, "scene": record.scene, "speaker": record.speaker, **record.texts,
            "translation": store.translation(record), "status": store.status(record)}


def show(cfg: Config, record_id: str, context: int = 3) -> list[dict[str, Any]]:
    """A record with its neighbours in source order; the record itself is marked with ``"this": true``."""
    project, store = Project(cfg), Store(cfg.work_dir)
    index = next((i for i, r in enumerate(project.records) if r.id == record_id), None)
    if index is None:
        raise ValueError(f"unknown record id {record_id!r}")
    return [{**_row(project.records[i], store), **({"this": True} if i == index else {})}
            for i in range(max(0, index - context), min(len(project.records), index + context + 1))]


def grep(cfg: Config, pattern: str, limit: int = 50) -> list[dict[str, Any]]:
    """Records whose source texts or translation match a regex (case-insensitive)."""
    project, store = Project(cfg), Store(cfg.work_dir)
    regex = re.compile(pattern, re.IGNORECASE)
    found = []
    for record in project.records:
        if any(regex.search(text) for text in [*record.texts.values(), store.translation(record) or ""]):
            found.append(_row(record, store))
            if len(found) >= limit:
                break
    return found


def sheet_export(cfg: Config, path: Path, scenes: list[str] | None = None) -> int:
    """Spreadsheet for human translators/editors: edit the ``translation`` column, then sheet-import."""
    project, store = Project(cfg), Store(cfg.work_dir)
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow(["id", "scene", "speaker", *cfg.langs, "translation", "status"])
    count = 0
    for record in project.records:
        if not record.translatable:
            continue
        if scenes and not any(record.scene.startswith(s) for s in scenes):
            continue
        writer.writerow([record.id, record.scene, record.speaker, *(record.texts.get(lang, "") for lang in cfg.langs),
                         store.translation(record) or "", store.status(record) or ""])
        count += 1
    write_text_atomic(path, buffer.getvalue(), "utf-8-sig")
    return count


def sheet_import(cfg: Config, path: Path) -> dict[str, int]:
    project, store = Project(cfg), Store(cfg.work_dir)
    validator = make_validator(cfg, TagMasker.from_config(cfg.tags))
    changed = rejected = 0
    for row in csv.DictReader(io.StringIO(read_text(path)[0], newline="")):
        record = project.by_id.get(row.get("id", ""))
        text = (row.get("translation") or "").strip()
        if record is None or not text or text == store.translation(record):
            continue
        problems = validator.problems(record, text)
        if problems:
            log.warning("%s: %s", record.id, "; ".join(problems))
            rejected += 1
            continue
        store.put(record, text, "manual")
        changed += 1
    return {"imported": changed, "rejected": rejected}


def set_translation(cfg: Config, record_id: str, text: str, force: bool = False) -> dict[str, Any]:
    """Store a hand edit (status ``manual``: proofreading leaves it alone)."""
    project, store = Project(cfg), Store(cfg.work_dir)
    record = project.by_id.get(record_id)
    if record is None:
        raise ValueError(f"unknown record id {record_id!r}")
    problems = make_validator(cfg, TagMasker.from_config(cfg.tags)).problems(record, text)
    if problems and not force:
        raise ValueError(f"{record_id}: " + "; ".join(problems) + " (use --force to store it anyway)")
    previous = store.translation(record)
    store.put(record, text, "manual", previous=previous)
    return {"id": record_id, "previous": previous, "translation": text, "problems": problems}


def apply_fixes(cfg: Config, path: Path, dry_run: bool = False, force: bool = False) -> dict[str, Any]:
    """Apply a reviewed list of ``[id, old, new]`` substitutions as hand edits. Repeatable: a done fix is
    skipped, a fix whose old text is gone or whose result fails validation counts as failed."""
    project, store = Project(cfg), Store(cfg.work_dir)
    validator = make_validator(cfg, TagMasker.from_config(cfg.tags))
    fixes: dict[str, list[tuple[str, str]]] = {}
    for record_id, old, new in read_json(path):
        if not old:
            raise ValueError(f"{record_id}: empty old text")
        fixes.setdefault(record_id, []).append((old, new))
    changed = failed = unknown = 0
    for record_id, pairs in fixes.items():
        record = project.by_id.get(record_id)
        if record is None:  # one list may serve several project files
            log.warning("%s: not in this project", record_id)
            unknown += len(pairs)
            continue
        before = store.translation(record)
        if before is None:
            log.warning("%s: no current translation", record_id)
            failed += len(pairs)
            continue
        text = before
        for old, new in pairs:
            if not new and old not in text:  # a deletion already done
                continue
            # done when the new text is there and the old one is gone, or the old one is only part of the new
            # ("Кром" -> "Кроме"); a new text inside the old one ("Дракон" -> "Драко") still has to be applied
            if new and new in text and (old not in text or old in new):
                continue
            if old in text:
                text = text.replace(old, new)
            else:
                log.warning("%s: not found: %r", record_id, old)
                failed += 1
        if text == before:
            continue
        problems = validator.problems(record, text)
        if problems and not force:
            log.warning("%s: %s", record_id, "; ".join(problems))
            failed += 1
            continue
        changed += 1
        if not dry_run:
            store.put(record, text, "manual", previous=before)
    return {("would_change" if dry_run else "changed"): changed, "failed": failed, "unknown_ids": unknown}


def names(cfg: Config, apply: bool = False, max_len: int = 40) -> dict[str, Any]:
    """One spelling per short name.

    Item, skill and place names are translated batch by batch, so one source
    name ends up with several spellings.  For every single-line, tag-free source
    text of at most ``max_len`` characters outside dialogue scenes that has more
    than one translation, take the first spelling that passes validation (``[fit]``,
    ``max_length``...) in every record: the glossary target, then the spellings the
    records use, most used first, ties going to the shortest.  ``apply`` stores the
    choice with status ``unified``, which proofreading leaves alone like a hand edit.
    """
    project, store = Project(cfg), Store(cfg.work_dir)
    masker = TagMasker.from_config(cfg.tags)
    validator = make_validator(cfg, masker)
    glossary = {term.source.casefold(): term.target for term in Glossary.load(cfg).terms}
    groups: dict[str, list[tuple[Record, str]]] = {}
    for record in project.records:
        text = store.translation(record)
        source = record.source
        if (text is None or not record.translatable or record.scene in project.dialogue_scenes
                or "\n" in source or len(source) > max_len or masker.mask(source)[1]):
            continue
        groups.setdefault(source, []).append((record, text))
    report: list[dict[str, Any]] = []
    changed = 0
    for source, rows in sorted(groups.items()):
        spellings = Counter(text for _, text in rows)
        if len(spellings) < 2:
            continue
        target = glossary.get(source.casefold())
        candidates = ([target] if target else []) + sorted(spellings, key=lambda t: (-spellings[t], len(t)))
        chosen = next((c for c in candidates if all(not validator.problems(r, c) for r, _ in rows)), None)
        report.append({"source": source, "chosen": chosen, "glossary": target, "variants": dict(spellings)})
        if chosen is None:
            continue
        for record, text in rows:
            if text != chosen:
                changed += 1
                if apply:
                    store.put(record, chosen, "unified", previous=text)
    path = cfg.work_dir / "names.json"
    write_json(path, report)
    return {"names": len(report), "unresolved": sum(1 for item in report if item["chosen"] is None),
            ("changed" if apply else "would_change"): changed, "report": str(path)}


def _new_run(cfg: Config) -> Path:
    """A fresh run folder named by the time (with a suffix when two runs start in the same second)."""
    base = cfg.work_dir / "proofread" / datetime.now().strftime("%Y%m%d-%H%M%S")
    path, number = base, 1
    while path.exists():
        number += 1
        path = base.with_name(f"{base.name}-{number}")
    return path


def proofread_auto(cfg: Config, *, new: bool = False, scenes: list[str] | None = None, limit: int | None = None,
                   provider_factory: Callable[[], Provider] | None = None) -> dict[str, Any]:
    """Continue the latest run while it is unfinished, else start a new one with every
    translated line not yet proofread; run all stages, then export."""
    root = cfg.work_dir / "proofread"
    runs = sorted(p for p in root.glob("*") if (p / "snapshot.json").exists())
    run_dir = runs[-1] if runs else None
    report: dict[str, Any] = {}
    if run_dir is None or new or scenes or not Proofreader(cfg, run_dir).unfinished():
        run_dir = _new_run(cfg)
        report["prepare"] = Proofreader(cfg, run_dir).prepare(scenes=scenes)
        if not report["prepare"]["records"]:
            rmtree(run_dir)  # an empty run would look like the unfinished latest one for ever
            return {**report, "result": "nothing to proofread"}
    proofreader = Proofreader(cfg, run_dir, provider_factory=provider_factory)
    report["run"] = proofreader.run(limit=limit)
    stage = proofreader.unfinished()
    if stage:
        return {**report, "result": f"not finished (stage {stage}): run again to continue"}
    return {**report, "export": proofreader.export()}


def test_provider(cfg: Config, name: str | None, model: str | None) -> str:
    provider = create_provider(cfg.provider_options(name or cfg.translate.provider, model))
    completion = provider.complete(
        f"Translate the item into {cfg.target_name}. Reply with a JSON array only: "
        '[{"id":"1","text":"..."}]',
        '{"id":"1","en":"Hello, {0}! Ready to go?","markers":["{0}"]}')
    return f"{provider.type}:{completion.model} -> {completion.text}"


def _latest_run(cfg: Config) -> Path:
    runs = sorted(p for p in (cfg.work_dir / "proofread").glob("*") if (p / "snapshot.json").exists())
    if not runs:
        raise ValueError("no proofreading run found; use: proofread prepare")
    return runs[-1]


def _print(value: Any) -> None:
    print(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gameloc", description="gameloc: AI translation and one-pass checking and editing of game text.")
    parser.add_argument("-c", "--config", type=Path, default=Path("gameloc.toml"),
                        help="project file (default: gameloc.toml)")
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("init", help="write a commented project file template")
    commands.add_parser("status", help="translation progress")
    commands.add_parser("stats", help="API usage per provider/model")

    p = commands.add_parser("translate", help="translate pending records")
    p.add_argument("--scene", nargs="+", help="only these scenes (prefix match)")
    p.add_argument("--ids", nargs="+", help="only these record ids")
    p.add_argument("--limit", type=int, help="translate at most N records")
    p.add_argument("--provider", help="provider profile name")
    p.add_argument("--model", help="override the model")
    p.add_argument("--workers", type=int, help="parallel requests")
    p.add_argument("--retranslate", action="store_true", help="redo already translated records")
    p.add_argument("--dry-run", action="store_true", help="print the first prompt, call nothing")
    p.add_argument("--no-glossary-check", action="store_true",
                   help="translate even without characters and terms in the glossary")

    p = commands.add_parser("wiki", help="glossary candidates from MediaWiki XML dumps, and what the glossary misses")
    p.add_argument("dumps", type=Path, nargs="+", help="Special:Export or WikiTeam3 --xml --curonly dumps")
    p.add_argument("--out", type=Path, help="default: {workdir}/wiki_candidates.json")

    p = commands.add_parser("textures", help="redraw the text of textures in the original style ([textures] spec)")
    p.add_argument("names", nargs="*", help="only these files (path or file name)")

    p = commands.add_parser("test", help="send a tiny request to check a provider")
    p.add_argument("--provider")
    p.add_argument("--model")

    p = commands.add_parser("audit", help="re-validate stored translations")
    p.add_argument("--requeue", action="store_true", help="mark failing lines for re-translation")
    p.add_argument("--terms", action="store_true", help="also report glossary terms missing from translations")

    p = commands.add_parser("show", help="a record with its neighbours, sources and translations")
    p.add_argument("id")
    p.add_argument("--context", type=int, default=3, help="neighbouring records on each side")
    p = commands.add_parser("grep", help="search sources and translations (regex, case-insensitive)")
    p.add_argument("pattern")
    p.add_argument("--limit", type=int, default=50)

    for name, help_text in (("check", "one pass over stored translations: fix lines with a concrete problem"),
                            ("edit", "one editing pass: rewrite lines that do not read like a native game script")):
        p = commands.add_parser(name, help=help_text)
        p.add_argument("--scene", nargs="+", help="only these scenes (prefix match)")
        p.add_argument("--limit", type=int, help=f"{name} at most N lines")
        p.add_argument("--provider")
        p.add_argument("--model")
        p.add_argument("--workers", type=int)
        p.add_argument("--dry-run", action="store_true", help="print the first prompt, call nothing")

    commands.add_parser("export", help="write translations into copies of the game files")

    p = commands.add_parser("set", help="store a hand edit of one line (proofreading leaves it alone)")
    p.add_argument("id")
    p.add_argument("text")
    p.add_argument("--force", action="store_true", help="store it even if validation fails")
    p = commands.add_parser("fix", help="apply a JSON list of [id, old, new] substitutions as hand edits")
    p.add_argument("path", type=Path)
    p.add_argument("--dry-run", action="store_true", help="count the changes, store nothing")
    p.add_argument("--force", action="store_true", help="store fixes even if validation fails")
    p = commands.add_parser("names", help="one spelling per short name (items, places, skills)")
    p.add_argument("--apply", action="store_true", help="store the chosen spellings as hand edits")
    p.add_argument("--max-len", type=int, default=40, help="longest source text treated as a name")

    p = commands.add_parser("sheet-export", help="CSV for human review")
    p.add_argument("path", type=Path)
    p.add_argument("--scene", nargs="+")
    p = commands.add_parser("sheet-import", help="import edited translations from a review CSV")
    p.add_argument("path", type=Path)

    p = commands.add_parser("proofread", help="review: a one-pass check by default; --three-pass or an action "
                                              "below for meaning -> edit -> verify runs")
    p.add_argument("--three-pass", action="store_true", help="same as 'proofread auto'")
    proof = p.add_subparsers(dest="action")
    p = proof.add_parser("prepare", help="snapshot translated lines and create meaning packets")
    p.add_argument("run", type=Path, nargs="?")
    p.add_argument("--scene", nargs="+")
    p.add_argument("--include-proofread", action="store_true")
    p.add_argument("--include-manual", action="store_true", help="also review hand edits")
    p = proof.add_parser("auto", help="continue the latest run or start a new one, run every stage, export")
    p.add_argument("--new", action="store_true", help="start a new run even if the latest is unfinished")
    p.add_argument("--scene", nargs="+", help="a new run covers only these scenes (prefix match)")
    p.add_argument("--limit", type=int, help="at most N packets per stage")
    p.add_argument("--workers", type=int)
    p = proof.add_parser("run", help="answer packets with the provider (all stages by default)")
    p.add_argument("run", type=Path, nargs="?")
    p.add_argument("--stage", choices=ALL_STAGES)
    p.add_argument("--limit", type=int, help="at most N packets per stage")
    p.add_argument("--provider")
    p.add_argument("--model")
    p.add_argument("--workers", type=int)
    p = proof.add_parser("resolve", help="settle the lines of review.json with the provider, then export again")
    p.add_argument("run", type=Path, nargs="?")
    p.add_argument("--limit", type=int, help="at most N packets")
    p.add_argument("--provider")
    p.add_argument("--model")
    p.add_argument("--workers", type=int)
    for name, help_text in (("advance", "create packets of the next stage"),
                            ("next", "write the next packet prompt for manual review")):
        p = proof.add_parser(name, help=help_text)
        p.add_argument("stage", choices=ALL_STAGES[1:] if name == "advance" else ALL_STAGES)
        p.add_argument("run", type=Path, nargs="?")
    p = proof.add_parser("submit", help="submit a manual answer file")
    p.add_argument("stage", choices=ALL_STAGES)
    p.add_argument("batch")
    p.add_argument("response", type=Path)
    p.add_argument("run", type=Path, nargs="?")
    p.add_argument("--reviewer", default="manual")
    for name in ("status", "export"):
        proof.add_parser(name).add_argument("run", type=Path, nargs="?")
    return parser


def run(args: argparse.Namespace) -> Any:
    if args.command == "init":
        if args.config.exists():
            raise ValueError(f"{args.config} already exists")
        write_text_atomic(args.config, TEMPLATE)
        return f"created {args.config}"
    cfg = load_config(args.config)
    if args.command == "status":
        return _status(cfg)
    if args.command == "stats":
        path = cfg.work_dir / "stats.json"
        return read_json(path) if path.exists() else {}
    if args.command == "translate":
        if not (args.dry_run or args.no_glossary_check):
            require_glossary(Glossary.load(cfg))
        if args.workers:
            cfg.translate.workers = args.workers
        report = Translator(cfg, provider=args.provider, model=args.model).run(
            scenes=args.scene, ids=set(args.ids) if args.ids else None, limit=args.limit,
            retranslate=args.retranslate, dry_run=args.dry_run)
        return vars(report)
    if args.command == "wiki":
        try:
            glossary: Glossary | None = Glossary.load(cfg)
        except FileNotFoundError:
            glossary = None
        rows = wiki.candidates(args.dumps, glossary)
        out = args.out or cfg.work_dir / "wiki_candidates.json"
        write_json(out, rows)
        return {"candidates": str(out), "by_kind": wiki.summary(rows)}
    if args.command == "textures":
        try:
            from .textures.redraw import Redrawer
        except ImportError as exc:
            raise RuntimeError(f"{exc.name} is missing: pip install gameloc[textures]") from exc
        return Redrawer(cfg).run(args.names)
    if args.command == "test":
        return test_provider(cfg, args.provider, args.model)
    if args.command in ("check", "edit"):
        if args.workers:
            cfg.proofread.workers = args.workers
        return Checker(cfg, provider=args.provider, model=args.model, mode=args.command).run(
            scenes=args.scene, limit=args.limit, dry_run=args.dry_run)
    if args.command == "audit":
        return audit(cfg, args.requeue, args.terms)
    if args.command == "show":
        return show(cfg, args.id, args.context)
    if args.command == "grep":
        return grep(cfg, args.pattern, args.limit)
    if args.command == "export":
        return [str(path) for path in Project(cfg).export(Store(cfg.work_dir))]
    if args.command == "sheet-export":
        return f"{sheet_export(cfg, args.path, args.scene)} rows -> {args.path}"
    if args.command == "sheet-import":
        return sheet_import(cfg, args.path)
    if args.command == "set":
        return set_translation(cfg, args.id, args.text, args.force)
    if args.command == "fix":
        return apply_fixes(cfg, args.path, args.dry_run, args.force)
    if args.command == "names":
        return names(cfg, args.apply, args.max_len)

    # proofread
    if args.action is None:
        return proofread_auto(cfg) if args.three_pass else Checker(cfg).run()
    if args.action == "prepare":
        run_dir = args.run or _new_run(cfg)
        return Proofreader(cfg, run_dir).prepare(scenes=args.scene, include_proofread=args.include_proofread,
                                                 include_manual=args.include_manual)
    if args.action == "auto":
        if args.workers:
            cfg.proofread.workers = args.workers
        return proofread_auto(cfg, new=args.new, scenes=args.scene, limit=args.limit)
    run_dir = args.run or _latest_run(cfg)
    if args.action in ("run", "resolve"):
        if args.workers:
            cfg.proofread.workers = args.workers
        proofreader = Proofreader(cfg, run_dir, provider=args.provider, model=args.model)
        if args.action == "run":
            return proofreader.run(args.stage, limit=args.limit)
        result = proofreader.run(RESOLVE, limit=args.limit)
        return result if result[RESOLVE]["pending"] else {**result, "export": proofreader.export()}
    proofreader = Proofreader(cfg, run_dir)
    if args.action == "advance":
        return proofreader.advance(args.stage)
    if args.action == "next":
        found = proofreader.next_prompt(args.stage)
        return {"batch": found[0], "prompt": str(found[1])} if found else "no pending packets"
    if args.action == "submit":
        reply = read_text(args.response)[0]
        return {"records": proofreader.submit(args.stage, args.batch, reply, args.reviewer)}
    if args.action == "status":
        return {"run": str(run_dir), **proofreader.status()}
    return proofreader.export()


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure:
            reconfigure(encoding="utf-8", errors="backslashreplace")
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    try:
        result = run(args)
        _print(result)
        if isinstance(result, dict) and (result.get("failed") or result.get("stopped")):
            return 1  # scripts must not take an unfinished run for a finished one
    except KeyboardInterrupt:
        print("interrupted; progress is saved, run the same command to resume", file=sys.stderr)
        return 130
    except (OSError, ValueError, RuntimeError) as exc:
        if args.verbose:
            raise
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
