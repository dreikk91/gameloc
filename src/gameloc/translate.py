"""Batch translation engine: scene batching, dedupe, masking, partial acceptance,
validation with error feedback, overflow splitting, parallel workers, checkpoints."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from .config import Config
from .glossary import Glossary, Term
from .prompts import ADDRESS_HEADER, translate_system
from .providers import AuthError, ContextOverflow, Provider, ProviderError, QuotaExhausted, create_provider
from .records import Project, Record
from .store import Store
from .text import TagMasker, make_validator, strip_reply
from .util import chain_by_scene, dumps, extract_json, pack_scenes

log = logging.getLogger("gameloc")

_HEADER_RESERVE = 2000  # characters kept free for the scene, character and glossary header
_EARLIER_LINE_COST = 200  # rough size of one EARLIER LINES entry


@dataclass
class Report:
    selected: int = 0
    imported: int = 0
    reused: int = 0
    translated: int = 0
    failed: int = 0
    batches: int = 0
    stopped: str | None = None


class Translator:
    """Translate every pending record of a project.

    ``provider_factory`` lets library users inject any :class:`Provider`; one
    instance is created per worker thread.
    """

    def __init__(self, cfg: Config, *, project: Project | None = None, store: Store | None = None,
                 provider_factory: Callable[[], Provider] | None = None, provider: str | None = None,
                 model: str | None = None) -> None:
        self.cfg = cfg
        self.project = project or Project(cfg)
        self.store = store or Store(cfg.work_dir)
        self.masker = TagMasker.from_config(cfg.tags)
        self.validator = make_validator(cfg, self.masker)
        self.glossary = Glossary.load(cfg)
        self._address = self._address_rules()
        options = cfg.provider_options(provider or cfg.translate.provider, model)
        self.provider_factory = provider_factory or (lambda: create_provider(options))
        self.system = translate_system(cfg)
        self._local = threading.local()
        self._lock = threading.Lock()
        self._stop = threading.Event()

    # -- selection -------------------------------------------------------

    def pending(self, *, scenes: list[str] | None = None, ids: set[str] | None = None,
                retranslate: bool = False) -> list[Record]:
        result = []
        for record in self.project.records:
            if not record.translatable:
                continue
            if scenes and not any(record.scene == s or record.scene.startswith(s) for s in scenes):
                continue
            if ids and record.id not in ids:
                continue
            if not retranslate and self.store.translation(record) is not None:
                continue
            result.append(record)
        return result

    def batches(self, records: list[Record]) -> list[list[Record]]:
        """Split records into prompts: whole scenes in file order, small scenes packed together.

        A scene is split only when it alone exceeds the budget; a scene longer than
        ``merge_max_lines`` never shares a batch with another scene.
        """
        opts = self.cfg.translate
        if opts.group_by_scene:
            order: dict[str, int] = {}
            records = sorted(records, key=lambda r: order.setdefault(r.scene, len(order)))
        reserve = _HEADER_RESERVE + opts.context_lines * _EARLIER_LINE_COST
        budget = opts.batch_chars or max(500, opts.max_chars - len(self.system) - reserve)
        return pack_scenes(records, lambda r: r.scene, lambda r: len(dumps(self._item(r, "0", False)[0])) + 1,
                           budget, max_items=opts.max_records, merge=opts.merge_scenes,
                           merge_max=opts.merge_max_lines)

    # -- prompt ----------------------------------------------------------

    def _item(self, record: Record, local_id: str, with_scene: bool) -> tuple[dict[str, Any], list[str]]:
        item: dict[str, Any] = {"id": local_id}
        if with_scene and record.scene:
            item["scene"] = record.scene
        if record.speaker:
            item["speaker"] = self.glossary.speaker_label(record.speaker)
        if record.addressee:
            item["to"] = self.addressee_label(record)
        tag_lang = self.cfg.tag_lang if self.cfg.tag_lang in record.texts else next(iter(record.texts))
        tokens: list[str] = []
        for lang, text in record.texts.items():
            if lang == tag_lang:
                item[lang], tokens = self.masker.mask(text)
            else:
                item[lang] = self.masker.strip(text)
        if tokens:
            item["markers"] = [f"{{{index}}}" for index in range(len(tokens))]
        if record.context:
            item["context"] = record.context
        if record.max_length:
            item["max_len"] = record.max_length
        return item, tokens

    def addressee_label(self, record: Record) -> str:
        return ", ".join(self.glossary.speaker_label(name) for name in record.addressee.split(", "))

    def _address_rules(self) -> list[tuple[str, str, int, str]]:
        """``(speaker key, addressee key, first scene position, prompt line)`` per address rule."""
        order = list(self.project.by_scene)
        rules = []
        for rule in self.glossary.address:
            speaker, to = self.glossary.find_character(rule.speaker), self.glossary.find_character(rule.to)
            start = next((pos for pos, scene in enumerate(order) if scene.startswith(rule.start)), None)
            if speaker is None or to is None or start is None:
                log.warning("address rule %s -> %s (from %r): unknown character or scene, ignored",
                            rule.speaker, rule.to, rule.start)
                continue
            line = f"- {speaker.target} → {to.target}: {rule.form}" + (f" ({rule.note})" if rule.note else "")
            rules.append((speaker.key, to.key, start if rule.start else -1, line))
        return rules

    def address_lines(self, scenes: list[str], characters: list[Term]) -> list[str]:
        """The form of address in force at each scene for every pair of the listed characters."""
        if not self._address:
            return []
        keys = {term.key for term in characters}
        positions = {scene: pos for pos, scene in enumerate(self.project.by_scene)}
        per_scene: dict[str, dict[tuple[str, str], str]] = {}
        for scene in scenes or [""]:
            pos = positions.get(scene, 0)
            best: dict[tuple[str, str], tuple[int, str]] = {}
            for speaker, to, start, line in self._address:
                if speaker in keys and to in keys and start <= pos and start >= best.get((speaker, to), (-2, ""))[0]:
                    best[speaker, to] = (start, line)
            per_scene[scene] = {pair: line for pair, (_, line) in best.items()}
        lines: dict[str, None] = {}
        for scene, pairs in per_scene.items():
            for pair, line in pairs.items():
                # a pair whose form changes between the batch's scenes says which scene each form belongs to
                varies = len({other.get(pair) for other in per_scene.values()}) > 1
                lines[f"{line} [in {scene}]" if varies else line] = None
        return list(lines)

    def _scene_rows(self, scenes: list[str]) -> list[Record]:
        """Records of the batch's dialogue scenes for the cast lookup."""
        if not self.cfg.translate.scene_cast:
            return []
        return [row for scene in scenes if scene in self.project.dialogue_scenes
                for row in self.project.by_scene[scene]]

    def _earlier_lines(self, records: list[Record], skip: set[str] | None = None) -> list[str]:
        """Lines shown before each scene's first batch record that are not in the batch
        (``skip``: scenes the conversation has already seen)."""
        count = self.cfg.translate.context_lines
        if count <= 0:
            return []
        in_batch = {record.id for record in records}
        multi = len({record.scene for record in records}) > 1
        seen: set[str] = set(skip or ())
        lines: list[str] = []
        for record in records:
            if not record.scene or record.scene in seen:
                continue
            seen.add(record.scene)
            for row in self.project.preceding(record, count):
                if row.id in in_batch or not row.texts:
                    continue
                item: dict[str, Any] = {}
                if multi:
                    item["scene"] = row.scene
                if row.speaker:
                    item["speaker"] = self.glossary.speaker_label(row.speaker)
                if row.addressee:
                    item["to"] = self.addressee_label(row)
                item[next(iter(row.texts))] = self.masker.strip(row.source)
                done = self.store.translation(row)
                if done is not None:
                    item[self.cfg.target_lang] = self.masker.strip(done)
                lines.append(dumps(item))
        return lines

    def build_prompt(self, records: list[Record], errors: dict[str, str] | None = None,
                     memory: dict[str, Any] | None = None) -> tuple[str, dict[str, tuple[Record, list[str]]]]:
        """``memory``: what the current conversation session has already been sent (see :meth:`_memory`);
        scenes, characters and terms it holds are not repeated, and it is updated with this prompt."""
        scenes = list(dict.fromkeys(r.scene for r in records if r.scene))
        known_scenes: set[str] = memory["scenes"] if memory else set()
        known_lines: set[str] = memory["lines"] if memory else set()
        seen_before = set(known_scenes)

        def scene_line(scene: str) -> str:
            if scene in seen_before:
                return f"SCENE: {scene} (continued)"
            if seen_before:
                return f"SCENE: {scene} (new dialogue, unrelated to the earlier ones in this conversation)"
            return f"SCENE: {scene}"

        lines: list[str] = []
        if len(scenes) == 1:
            lines.append(scene_line(scenes[0]))
        elif scenes:
            lines.append(f"{len(scenes)} unrelated scenes, each item list starts with its SCENE line; "
                         "keep dialogue flow within each scene only.")
        if known_lines:
            lines.append("CHARACTERS and GLOSSARY entries given earlier in this conversation still apply; "
                         "only new entries follow.")
        scene_rows = self._scene_rows(scenes)
        characters, terms = self.glossary.relevant(
            (text for r in records for text in r.texts.values()), (name for r in records for name in r.people),
            (text for r in scene_rows for text in r.texts.values()), (name for r in scene_rows for name in r.people))
        char_lines = [line for line in (term.line() for term in characters) if line not in known_lines]
        term_lines = [line for line in (term.line() for term in terms) if line not in known_lines]
        if char_lines:
            lines += ["CHARACTERS:", *char_lines]
        if term_lines:
            lines += ["GLOSSARY:", *term_lines]
        address = [line for line in self.address_lines(scenes, characters) if line not in known_lines]
        if address:
            lines += [ADDRESS_HEADER, *address]
        if memory is not None:
            known_lines.update(char_lines, term_lines, address)
        earlier = self._earlier_lines(records, skip=known_scenes)
        if memory is not None:
            known_scenes.update(scenes)
        if earlier:
            lines += ["EARLIER LINES (context only, do not translate):", *earlier]
        lines.append("ITEMS:")
        local: dict[str, tuple[Record, list[str]]] = {}
        for index, record in enumerate(records, 1):
            if len(scenes) > 1 and (index == 1 or record.scene != records[index - 2].scene):
                lines.append(scene_line(record.scene) if record.scene else "SCENE: -")
            item, tokens = self._item(record, str(index), False)
            lines.append(dumps(item))
            local[str(index)] = (record, tokens)
        if errors:
            lines.append("YOUR PREVIOUS ANSWER WAS REJECTED BY VALIDATION. Fix these items:")
            lines += [f"- {lid}: {errors[rec.id]}" for lid, (rec, _) in local.items() if rec.id in errors]
        lines.append('Answer with a JSON array only: [{"id":"1","text":"..."}]')
        return "\n".join(lines), local

    def parse(self, reply: str) -> dict[str, str]:
        """``local id -> text``; raises ValueError when the reply holds no usable JSON."""
        data = extract_json(reply)
        if isinstance(data, dict):
            data = next((data[k] for k in ("items", "translations", "results", "records", "data")
                         if isinstance(data.get(k), list)), [data])
        if not isinstance(data, list):
            raise ValueError("expected a JSON array")
        result: dict[str, str] = {}
        for item in data:
            if not isinstance(item, dict):
                continue
            local_id = str(item.get("id", "")).strip()
            for key in ("text", "translation", self.cfg.target_lang, "t"):
                if isinstance(item.get(key), str):
                    result.setdefault(local_id, item[key])
                    break
        return result

    # -- execution -------------------------------------------------------

    def _memory(self, provider: Provider) -> dict[str, Any] | None:
        """What this worker's conversation session has been sent so far, or ``None`` without a
        conversation provider. A new or reset session (other session id) starts an empty memory,
        so its first prompt carries the full header again."""
        if not getattr(provider, "conversation", False):
            return None
        session = getattr(provider, "_session_id", None)
        memory = getattr(self._local, "memory", None)
        if memory is None or memory["session"] != session or session is None:
            memory = {"session": session, "scenes": set(), "lines": set()}
            self._local.memory = memory
        return memory

    def _provider(self) -> Provider:
        if not hasattr(self._local, "provider"):
            self._local.provider = self.provider_factory()
        provider: Provider = self._local.provider
        return provider

    def _count(self, report: Report, field: str, amount: int = 1) -> None:
        with self._lock:
            setattr(report, field, getattr(report, field) + amount)

    def translate_records(self, provider: Provider, records: list[Record]) -> tuple[int, int]:
        """Translate one batch; returns ``(translated, failed)`` record counts."""
        groups: dict[str, list[Record]] = {}
        for record in records:
            key = record.content_key if self.cfg.translate.dedupe else record.id
            groups.setdefault(key, []).append(record)
        members = {group[0].id: group for group in groups.values()}
        return self._translate_unique(provider, [group[0] for group in groups.values()], members)

    def _translate_unique(self, provider: Provider, remaining: list[Record],
                          members: dict[str, list[Record]]) -> tuple[int, int]:
        errors: dict[str, str] = {}
        translated = 0
        for attempt in range(1, self.cfg.translate.attempts + 1):
            if self._stop.is_set():
                return translated, 0
            memory = self._memory(provider)
            prompt, local = self.build_prompt(remaining, errors if attempt > 1 else None, memory)
            errors = {}
            try:
                completion = provider.complete(self.system, prompt)
            except ContextOverflow:
                self._local.memory = None
                if len(remaining) > 1:
                    middle = len(remaining) // 2
                    log.warning("prompt too large, splitting %d records", len(remaining))
                    first = self._translate_unique(provider, remaining[:middle], members)
                    second = self._translate_unique(provider, remaining[middle:], members)
                    return translated + first[0] + second[0], first[1] + second[1]
                errors = {remaining[0].id: "prompt too large for the model even for one line"}
                break
            except (AuthError, QuotaExhausted):
                raise
            except ProviderError as exc:
                errors = {record.id: str(exc) for record in remaining}
                provider.reset()
                continue
            if memory is not None:
                # the provider may have opened a new session for this prompt (first call, or after a retry);
                # the memory belongs to the session that actually received it
                memory["session"] = getattr(provider, "_session_id", None)
            self.store.add_usage(provider.type, completion.model, completion.usage, len(prompt) + len(self.system))
            if self.cfg.translate.log_responses:
                self.store.log_response({"ids": [r.id for r in remaining], "model": completion.model,
                                         "reply": completion.text})
            try:
                results = self.parse(completion.text)
            except ValueError as exc:
                results, errors = {}, {record.id: str(exc) for record in remaining}
            failed: list[Record] = []
            for local_id, (record, tokens) in local.items():
                raw = results.get(local_id)
                if raw is None:
                    errors[record.id] = errors.get(record.id) or "missing from the answer"
                    failed.append(record)
                    continue
                try:
                    text = self.masker.unmask(strip_reply(record.source, raw), tokens, self.cfg.tags.strict_order)
                except ValueError as exc:
                    errors[record.id] = str(exc)
                    failed.append(record)
                    continue
                text = self.validator.normalize(text)
                problems = self.validator.problems(record, text)
                if problems:
                    errors[record.id] = "; ".join(problems)
                    failed.append(record)
                    continue
                for member in members[record.id]:
                    self.store.put(member, text, "translated", provider=provider.type, model=completion.model)
                    translated += 1
            remaining = failed
            if not remaining:
                return translated, 0
            if getattr(provider, "conversation", False):
                continue  # the session keeps the scene; the retry only lists the rejected items
            provider.reset()
        failed_count = 0
        for record in remaining:
            for member in members[record.id]:
                self.store.error(member, errors.get(record.id, "not translated"))
                failed_count += 1
        return translated, failed_count

    def _run_batch(self, batch: list[Record], index: int, total: int, report: Report) -> None:
        if self._stop.is_set():
            return
        try:
            translated, failed = self.translate_records(self._provider(), batch)
        except (AuthError, QuotaExhausted) as exc:
            if not self._stop.is_set():
                log.error("stopping: %s", exc)
                report.stopped = str(exc)
            self._stop.set()
            return
        self._count(report, "translated", translated)
        self._count(report, "failed", failed)
        scenes = ", ".join(dict.fromkeys(r.scene for r in batch if r.scene))[:60]
        log.info("[%d/%d] %s%d/%d translated", index, total, f"{scenes}: " if scenes else "",
                 translated, len(batch))

    def run(self, *, scenes: list[str] | None = None, ids: set[str] | None = None,
            limit: int | None = None, retranslate: bool = False, dry_run: bool = False) -> Report:
        report = Report()
        todo: list[Record] = []
        for record in self.pending(scenes=scenes, ids=ids, retranslate=retranslate):
            if not retranslate and record.existing:
                if not dry_run:
                    self.store.put(record, record.existing, "imported")
                report.imported += 1
                continue
            reused = self.store.reusable(record) if self.cfg.translate.reuse and not retranslate else None
            if reused and not self.validator.problems(record, reused):
                if not dry_run:
                    self.store.put(record, reused, "reused")
                report.reused += 1
                continue
            todo.append(record)
        if limit:
            todo = todo[:limit]
        report.selected = len(todo)
        batches = self.batches(todo)
        report.batches = len(batches)
        if dry_run:
            if batches:
                prompt = self.build_prompt(batches[0])[0]
                print(f"=== SYSTEM ({len(self.system)} chars) ===\n{self.system}\n")
                print(f"=== USER, batch 1/{len(batches)} ({len(prompt)} chars) ===\n{prompt}")
            return report
        log.info("%d records to translate in %d batches", len(todo), len(batches))
        workers = max(1, self.cfg.translate.workers)
        numbered = list(enumerate(batches, 1))
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="translate") as pool:
            futures = [pool.submit(self._run_chain, chain, len(batches), report)
                       for chain in self.chains(numbered)]
            for future in futures:
                future.result()
        return report

    def chains(self, numbered: list[tuple[int, list[Record]]]) -> list[list[tuple[int, list[Record]]]]:
        """Batches that share a dialogue scene run one after another in one worker, so a batch
        that continues a scene sees the previous one's translations in its EARLIER LINES;
        other batches, and menus or tables without speakers, still run in parallel.

        With ``session_chars`` and a conversation provider, neighbouring dialogue chains (short
        dialogues) are joined into one chain, i.e. one session, up to that many characters of line
        data; a scene is never cut, so one longer scene still gets a session of its own."""
        dialogue = self.project.dialogue_scenes
        chains = chain_by_scene(numbered, lambda item: {r.scene for r in item[1]} & dialogue)
        opts = self.cfg.translate
        if opts.session_chars <= 0 or not getattr(self._provider(), "conversation", False):
            return chains

        def records(chain: list[tuple[int, list[Record]]]) -> list[Record]:
            return [record for _, batch in chain for record in batch]

        result: list[list[tuple[int, list[Record]]]] = []
        size, files = 0, set[str]()
        joinable = False
        for chain in chains:
            rows = records(chain)
            is_dialogue = any(record.scene in dialogue for record in rows)
            cost = sum(len(dumps(self._item(record, "0", False)[0])) for record in rows)
            chain_files = {record.file for record in rows}
            if joinable and is_dialogue and size + cost <= opts.session_chars:
                if not opts.session_by_file or chain_files == files:
                    result[-1] = result[-1] + chain
                    size += cost
                    continue
            result.append(chain)
            size, files, joinable = cost, chain_files, is_dialogue
        return result

    def _run_chain(self, chain: list[tuple[int, list[Record]]], total: int, report: Report) -> None:
        self._provider().reset()  # unrelated scene chains must not share conversation history
        for index, batch in chain:
            self._run_batch(batch, index, total, report)
