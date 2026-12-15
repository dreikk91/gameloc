from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from gameloc import (
    Completion,
    Proofreader,
    Provider,
    Store,
    TagMasker,
    Translator,
    config_from_dict,
)
from gameloc.check import Checker
from gameloc.cli import apply_fixes, audit, grep, main, names, proofread_auto, set_translation, show
from gameloc.config import Config
from gameloc.formats import load_table
from gameloc.glossary import Glossary
from gameloc.providers import QuotaExhausted
from gameloc.records import Project, Record
from gameloc.text import Validator, make_validator
from gameloc.util import extract_json, pack_scenes, read_json, write_json


class FakeProvider(Provider):
    type = "fake"

    def __init__(self, answer: Callable[[str, str], str]) -> None:
        super().__init__({"model": "fake"})
        self.answer = answer
        self.calls = 0
        self.resets = 0

    def reset(self) -> None:
        self.resets += 1

    def _send(self, model: str, system: str, user: str) -> Completion:
        self.calls += 1
        return Completion(self.answer(system, user), model, {"total_tokens": 1})


def test_masking_roundtrip() -> None:
    masker = TagMasker.from_config(config_from_dict(
        {"source": {"path": "x", "langs": {"en": "t"}}}, Path(".")).tags)
    masked, tokens = masker.mask("<color=red>Hi</color>, {name}!\n%d coins")
    assert masked == "{0}Hi{1}, {2}!{3}{4} coins"
    assert masker.unmask("｛0｝Привіт{1}, { 2 }!{3}{4} монет", tokens).startswith("<color=red>Привіт</color>")
    with pytest.raises(ValueError):
        masker.unmask("{0}Привіт{1}", tokens)
    assert masker.mask_like("</color>x<color=red>", tokens) == "{1}x{0}"
    assert extract_json('```json\n[{"id":"1","text":"a"},{"id":"2","te') == [{"id": "1", "text": "a"}]


def test_formats_roundtrip(tmp_path: Path) -> None:
    csv_path = tmp_path / "s.csv"
    csv_path.write_bytes(b'Key,English\nk1,"Line one\nline two"\n')
    table = load_table(csv_path)
    table.rows[0]["Ukrainian"] = "Рядок"
    table.save(tmp_path / "out.csv")
    assert load_table(tmp_path / "out.csv").rows[0] == {
        "Key": "k1", "English": "Line one\nline two", "Ukrainian": "Рядок"}

    po_path = tmp_path / "game.po"
    po_path.write_text('msgid ""\nmsgstr ""\n"Language: uk\\n"\n\n#. Key: Hello\nmsgctxt "UI,Hello"\n'
                       'msgid "Hello \\"you\\""\nmsgstr ""\n', encoding="utf-8")
    table = load_table(po_path)
    assert table.rows[0]["msgid"] == 'Hello "you"' and table.rows[0]["extracted"] == "Key: Hello"
    table.rows[0]["msgstr"] = "Привіт\nтобі"
    table.save(tmp_path / "out.po")
    again = load_table(tmp_path / "out.po")
    assert again.rows[0]["msgstr"] == "Привіт\nтобі" and len(again.entries) == 2  # type: ignore[attr-defined]

    flat = tmp_path / "flat.json"
    flat.write_text('{"a": "Hi"}', encoding="utf-8")
    table = load_table(flat)
    table.rows[0]["text"] = "Привіт"
    table.save(flat)
    assert json.loads(flat.read_text(encoding="utf-8")) == {"a": "Привіт"}


def _project(tmp_path: Path) -> dict[str, object]:
    (tmp_path / "strings.json").write_text(json.dumps({"strings": [
        {"id": "a", "en": "Hello <b>Shion</b>!", "who": "Shion", "scene": "s1"},
        {"id": "b", "en": "Hello <b>Shion</b>!", "who": "Shion", "scene": "s1"},
        {"id": "c", "en": "See you, {name}.", "scene": "s2"},
        {"id": "d", "en": "...", "scene": "s2"},
    ]}), encoding="utf-8")
    (tmp_path / "chars.json").write_text(json.dumps(
        [{"en": "Shion", "uk": "Шіон", "gender": "female"}]), encoding="utf-8")
    return {"game": "Test", "target_lang": "uk",
            "source": {"path": "strings.json", "records": "strings", "scene": "scene", "speaker": "who",
                       "langs": {"en": "en"}},
            "output": {"field": "uk"}, "glossary": {"characters": "chars.json"}}


def _translation_answer() -> Callable[[str, str], str]:
    state = {"calls": 0}

    def answer(system: str, user: str) -> str:
        state["calls"] += 1
        items = [json.loads(line) for line in user.splitlines() if line.startswith('{"id"')]
        # the first reply drops a marker to exercise validation feedback and retry
        broken = state["calls"] == 1
        return json.dumps([{"id": item["id"], "text": "Привіт" + ("" if broken else "".join(item.get("markers", [])))}
                           for item in items], ensure_ascii=False)

    return answer


def test_translate_resume_export(tmp_path: Path) -> None:
    cfg = config_from_dict(_project(tmp_path), tmp_path)
    provider = FakeProvider(_translation_answer())
    report = Translator(cfg, provider_factory=lambda: provider).run()
    assert (report.translated, report.failed) == (3, 0)  # "a" and "b" deduplicated, "d" has no text
    assert provider.calls == 2  # small scenes merged into one prompt, retried once after validation

    again = Translator(cfg, provider_factory=lambda: provider).run()
    assert again.selected == 0 and provider.calls == 2  # resumed from the checkpoint

    Project(cfg).export(Store(cfg.work_dir))
    out = json.loads((tmp_path / "gameloc_work/output/strings.json").read_text(encoding="utf-8"))["strings"]
    assert [row.get("uk") for row in out] == ["Привіт<b></b>", "Привіт<b></b>", "Привіт{name}", None]


def test_cyrillic_homoglyphs() -> None:
    cfg = config_from_dict({"source": {"path": "x", "langs": {"en": "t"}}}, Path("."))
    validator = Validator(cfg, TagMasker.from_config(cfg.tags))
    assert validator.normalize("[panel=1]Несiть, сер Victor. OK, Pаз!") == "[panel=1]Несіть, сер Victor. OK, Раз!"
    tagged = config_from_dict({"source": {"path": "x", "langs": {"en": "t"}},
                               "tags": {"patterns": [r"\$k\$p"]}}, Path("."))
    validator = Validator(tagged, TagMasker.from_config(tagged.tags))
    assert validator.normalize("Так.$k$pАле нi.") == "Так.$k$pАле ні."  # a tag touching a word keeps its Latin


def test_scene_packing(tmp_path: Path) -> None:
    rows = ([{"id": f"s{s}_{i}", "en": f"Line {i}", "scene": f"small{s}"} for s in range(3) for i in range(2)]
            + [{"id": f"big_{i}", "en": f"Line {i}", "scene": "big"} for i in range(5)]
            + [{"id": "tail", "en": "Bye", "scene": "small3"}])
    (tmp_path / "strings.json").write_text(json.dumps({"strings": rows}), encoding="utf-8")
    cfg = config_from_dict({"source": {"path": "strings.json", "records": "strings", "scene": "scene",
                                       "langs": {"en": "en"}},
                            "translate": {"merge_max_lines": 3, "max_records": 5}}, tmp_path)
    translator = Translator(cfg, provider_factory=lambda: FakeProvider(lambda s, u: "[]"))
    batches = translator.batches(translator.pending())
    assert [[r.scene for r in b] for b in batches] == [
        ["small0"] * 2 + ["small1"] * 2,  # a third small scene would exceed max_records
        ["small2"] * 2,                   # big scene (> merge_max_lines) goes alone
        ["big"] * 5,
        ["small3"],
    ]
    prompt = translator.build_prompt(batches[0])[0]
    assert "SCENE: small0" in prompt and "SCENE: small1" in prompt and '"scene"' not in prompt
def test_scene_cast_and_earlier_lines(tmp_path: Path) -> None:
    (tmp_path / "strings.json").write_text(json.dumps({"strings": [
        {"id": "1", "en": "Rufus, wait! Odin is coming!", "who": "Alicia", "scene": "ev1"},
        {"id": "2", "en": "What now?", "who": "Rufus", "scene": "ev1"},
        {"id": "3", "en": "Where have you been?", "who": "Rufus", "scene": "ev1"},
        {"id": "4", "en": "Potion", "scene": "menu"},
    ]}), encoding="utf-8")
    (tmp_path / "chars.json").write_text(json.dumps([
        {"en": "Alicia", "uk": "Алісія", "gender": "female"},
        {"en": "Rufus", "uk": "Руфус", "gender": "male"},
        {"en": "Odin", "uk": "Одін", "gender": "male"}]), encoding="utf-8")
    data = {"game": "Test", "target_lang": "uk",
            "source": {"path": "strings.json", "records": "strings", "scene": "scene", "speaker": "who",
                       "langs": {"en": "en"}},
            "output": {"field": "uk"}, "glossary": {"characters": "chars.json", "terms": "chars.json"},
            "translate": {"context_lines": 2}}
    translator = Translator(config_from_dict(data, tmp_path),
                            provider_factory=lambda: FakeProvider(lambda s, u: "[]"))
    translator.store.put(translator.project.by_id["1"], "Руфусе, стривай!", "translated")
    prompt, _ = translator.build_prompt([translator.project.by_id["3"]])
    # Alicia only speaks outside the batch, yet she is in the cast and in the earlier lines
    assert "- Alicia → Алісія [female]" in prompt and "- Rufus → Руфус [male]" in prompt
    assert prompt.count("- Odin → Одін") == 1  # mentioned elsewhere in the scene, listed once
    earlier = prompt.split("EARLIER LINES")[1].split("ITEMS:")[0]
    assert '"speaker":"Алісія [female]","en":"Rufus, wait! Odin is coming!","uk":"Руфусе, стривай!"' in earlier
    assert '"What now?"' in earlier and "Where have you been" not in earlier
    # scenes without speakers get no cast from the rest of the scene
    menu, _ = translator.build_prompt([translator.project.by_id["4"]])
    assert "CHARACTERS" not in menu and "EARLIER LINES" not in menu


def test_three_pass_proofread(tmp_path: Path) -> None:
    cfg = config_from_dict(_project(tmp_path), tmp_path)
    Translator(cfg, provider_factory=lambda: FakeProvider(_translation_answer())).run()

    def reviewer(system: str, user: str) -> str:
        packet = json.loads(user.removeprefix("DATA="))
        stage = packet["stage"]
        records = []
        for view in packet["records"]:
            decision = {"meaning": "ok", "edit": "keep", "verify": "accept"}[stage]
            record = {"id": view["id"], "decision": decision, "note": "Добре."}
            if stage == "edit" and len(view.get("markers", [])) == 2:
                record.update(decision="change", translation="Вітаю{0}{1}!")
            records.append(record)
        return json.dumps({"batch_id": packet["batch_id"], "stage": stage, "records": records}, ensure_ascii=False)

    proofreader = Proofreader(cfg, cfg.work_dir / "proofread" / "r1", provider_factory=lambda: FakeProvider(reviewer))
    assert proofreader.prepare()["records"] == 3
    report = proofreader.run()
    assert all(stage["pending"] == 0 for stage in report.values()) and len(report) == 3
    result = proofreader.export()
    assert (result["exported"], result["changed"], result["needs_review"]) == (3, 2, 0)
    store = Store(cfg.work_dir)
    assert store.entries["a"]["text"] == "Вітаю<b></b>!" and store.entries["a"]["status"] == "proofread"


def test_validator_charset_bytes_fit_plugin(tmp_path: Path) -> None:
    (tmp_path / "widths.json").write_text(json.dumps({"ш": 3}), encoding="utf-8")
    (tmp_path / "gl_test_checks.py").write_text(
        "from gameloc.text import Validator\n\n"
        "class NoX(Validator):\n"
        "    def problems(self, record, text):\n"
        "        return super().problems(record, text) + (['x is banned'] if 'x' in text else [])\n",
        encoding="utf-8")
    cfg = config_from_dict({"source": {"path": "x", "langs": {"en": "t"}},
                            "validate": {"charset": "а-яіїєґА-ЯІЇЄҐ.,!", "length_encoding": "koi8-r",
                                         "latin": False, "plugin": "gl_test_checks:NoX"},
                            "fit": {"widths": "widths.json", "max_width": 5, "max_lines": 2,
                                    "rules": [{"scene": "menu*", "wrap": False, "max_lines": 1}]}}, tmp_path)
    validator = make_validator(cfg, TagMasker.from_config(cfg.tags))
    assert type(validator).__name__ == "NoX"
    line = Record(id="1", texts={"t": "Hi"}, scene="talk")
    assert validator.problems(line, "аб вг") == []
    assert validator.problems(line, "аб вг де жз ий") == ["too long: 3 lines, the box shows 2; make it shorter"]
    assert validator.problems(line, "шш") == ["line 1 is 6 wide, max 5: shorten it"]  # widths file
    assert validator.problems(line, "а@x") == ["characters missing from the game font: @x", "x is banned"]
    assert validator.problems(Record(id="2", texts={"t": "A\nB"}, scene="menu1"), "аб\nвг") == [
        "too long: 2 lines, the box shows 1; make it shorter"]  # scene rule: no wrap, one line
    assert validator.problems(Record(id="3", texts={"t": "Hi"}, max_length=3), "абв") == []
    assert validator.problems(Record(id="3", texts={"t": "Hi"}, max_length=3), "аі") == [
        "cannot be encoded in koi8-r: 'і'"]


def test_resolve_speech_replace_audit(tmp_path: Path) -> None:
    data = _project(tmp_path)
    (tmp_path / "chars.json").write_text(json.dumps(
        [{"en": "Shion", "uk": "Шіон", "gender": "male", "speaks_as": "female"}]), encoding="utf-8")
    (tmp_path / "terms.json").write_text(json.dumps([{"en": "Bye", "uk": "Бувай"}]), encoding="utf-8")
    data["source"]["langs"] = {"en": {"field": "en", "replace": [["See you", "Bye"]]}}  # type: ignore[index]
    data["glossary"]["terms"] = "terms.json"  # type: ignore[index]
    cfg = config_from_dict(data, tmp_path)
    assert Project(cfg).by_id["c"].texts["en"] == "Bye, {name}."
    assert Glossary.load(cfg).speaker_label("Shion") == "Шіон [male; speaks as female]"
    Translator(cfg, provider_factory=lambda: FakeProvider(_translation_answer())).run()
    assert audit(cfg)["issues"] == 0
    assert audit(cfg, terms=True)["issues"] == 3  # "Шіон" is lost in a and b, "Бувай" in c
    assert [row.get("this") for row in show(cfg, "b", 1)] == [None, True, None]
    assert [row["id"] for row in grep(cfg, r"привіт\{")] == ["c"]

    def reviewer(system: str, user: str) -> str:
        packet = json.loads(user.removeprefix("DATA="))
        stage, records = packet["stage"], []
        for view in packet["records"]:
            decision = {"meaning": "ok", "edit": "keep", "verify": "accept", "resolve": "final"}[stage]
            record = {"id": view["id"], "decision": decision, "note": "Добре."}
            if stage == "verify" and view.get("markers") == ["{0}"]:
                record["decision"] = "reject"
            if stage == "resolve":
                assert view["reason"] == "verify: reject" and view["review"]["verify"] == "Добре."
                record["translation"] = "Бувай, {0}."
            records.append(record)
        return json.dumps({"stage": stage, "records": records}, ensure_ascii=False)

    proofreader = Proofreader(cfg, cfg.work_dir / "proofread" / "r1", provider_factory=lambda: FakeProvider(reviewer))
    proofreader.prepare()
    proofreader.run()
    assert proofreader.export()["needs_review"] == 1
    assert proofreader.run("resolve")["resolve"]["pending"] == 0
    assert proofreader.export()["needs_review"] == 0
    entry = Store(cfg.work_dir).entries["c"]
    assert (entry["text"], entry["status"]) == ("Бувай, {name}.", "proofread") and "resolve" in entry["notes"]


def test_dialogue_scene_batches_run_in_order(tmp_path: Path) -> None:
    rows = [{"id": str(i), "en": f"Line number {i}.", "who": "Rufus", "scene": "ev1"} for i in range(6)]
    rows += [{"id": f"m{i}", "en": f"Menu item {i}", "scene": "menu"} for i in range(6)]
    (tmp_path / "strings.json").write_text(json.dumps({"strings": rows}), encoding="utf-8")
    data = {"game": "Test", "target_lang": "uk",
            "source": {"path": "strings.json", "records": "strings", "scene": "scene", "speaker": "who",
                       "langs": {"en": "en"}},
            "output": {"field": "uk"}, "translate": {"max_records": 2, "merge_scenes": False,
                                                     "context_lines": 2, "workers": 4}}
    seen: list[str] = []

    def answer(system: str, user: str) -> str:
        seen.append(user)
        items = [json.loads(line) for line in user.splitlines() if line.startswith('{"id"')]
        return json.dumps([{"id": item["id"], "text": "Рядок " + item["en"][-2]} for item in items])

    translator = Translator(config_from_dict(data, tmp_path), provider_factory=lambda: FakeProvider(answer))
    chains = translator.chains(list(enumerate(translator.batches(translator.pending()), 1)))
    assert [len(chain) for chain in chains] == [3, 1, 1, 1]  # ev1 in one chain, menu batches apart
    translator.run()
    later = [u for u in seen if '"en":"Line number 4."' in u][0]
    assert '"uk":"Рядок 3"' in later  # the previous batch was already translated


def test_translation_resets_conversation_between_scene_chains(tmp_path: Path) -> None:
    data = _project(tmp_path)
    data["translate"] = {"max_records": 1, "merge_scenes": False, "workers": 1}
    provider = FakeProvider(lambda s, u: json.dumps([
        {"id": item["id"], "text": "Привіт " + "".join(item.get("markers", []))}
        for line in u.splitlines() if line.startswith('{"id"') for item in [json.loads(line)]]))
    translator = Translator(config_from_dict(data, tmp_path), provider_factory=lambda: provider)
    report = translator.run()
    assert report.failed == 0 and report.translated == 3
    assert provider.resets == 2  # two scene chains; split s1 stays in one conversation


def test_proofread_keeps_scenes_together(tmp_path: Path) -> None:
    long = "A fairly long line of dialogue that takes some room in a packet."
    rows = [{"id": f"a{i}", "en": f"{long} {i}", "who": "Rufus", "scene": "ev1"} for i in range(3)]
    rows += [{"id": f"b{i}", "en": f"{long} {i}", "who": "Alicia", "scene": "ev2"} for i in range(40)]
    (tmp_path / "strings.json").write_text(json.dumps({"strings": rows}), encoding="utf-8")
    data = {"game": "Test", "target_lang": "uk",
            "source": {"path": "strings.json", "records": "strings", "scene": "scene", "speaker": "who",
                       "langs": {"en": "en"}},
            "output": {"field": "uk"}, "proofread": {"max_chars": 8000, "context_lines": 2}}
    cfg = config_from_dict(data, tmp_path)
    store = Store(cfg.work_dir)
    for record in Project(cfg).records:
        store.put(record, "Переклад " + record.id.lstrip("ab"), "translated")
    edit_messages: list[dict[str, object]] = []

    def reviewer(system: str, user: str) -> str:
        packet = json.loads(user.removeprefix("DATA="))
        stage = packet["stage"]
        if stage == "edit":
            edit_messages.append(packet)
        records = []
        for view in packet["records"]:
            decision = {"meaning": "ok", "edit": "change", "verify": "accept"}[stage]
            item = {"id": view["id"], "decision": decision, "note": "Добре."}
            if stage == "edit":
                item["translation"] = "Виправлено " + view["translation"]
            records.append(item)
        return json.dumps({"batch_id": packet["batch_id"], "stage": stage, "records": records}, ensure_ascii=False)

    providers: list[FakeProvider] = []

    def factory() -> FakeProvider:
        provider = FakeProvider(reviewer)
        providers.append(provider)
        return provider

    proofreader = Proofreader(cfg, cfg.work_dir / "proofread" / "r1", provider_factory=factory)
    proofreader.prepare()
    packets = list(proofreader.packets("meaning").values())
    scenes = [{proofreader.snapshot["records"][rid]["scene"] for rid in p["ids"]} for p in packets]
    assert "ev1" in scenes[0]
    assert len(packets) > 2 and sum("ev1" in s for s in scenes) == 1  # the small scene is never split
    split = [p for p, s in zip(packets, scenes, strict=True) if s == {"ev2"}][1:]
    assert split and all(len(p["earlier_ids"]) == 2 for p in split)
    assert max(len(c) for c in proofreader.chains(packets)) == len([s for s in scenes if "ev2" in s])

    proofreader.run()
    assert sum(provider.resets for provider in providers) == 6  # two scene chains in each of three stages
    continued = [m for m in edit_messages if m.get("earlier")]
    # a part that continues ev2 sees the previous part's corrections, not the drafts
    assert continued and all(line["translation"].startswith("Виправлено ")
                             for m in continued for line in m["earlier"])  # type: ignore[union-attr]


def test_proofread_max_records(tmp_path: Path) -> None:
    rows = [{"id": f"r{i}", "en": f"Short line {i}.", "who": "Rufus", "scene": "ev1"} for i in range(25)]
    (tmp_path / "strings.json").write_text(json.dumps({"strings": rows}), encoding="utf-8")
    data = {"game": "Test", "target_lang": "uk",
            "source": {"path": "strings.json", "records": "strings", "scene": "scene", "speaker": "who",
                       "langs": {"en": "en"}},
            "output": {"field": "uk"}, "proofread": {"max_records": 10, "context_lines": 3}}
    cfg = config_from_dict(data, tmp_path)
    store = Store(cfg.work_dir)
    for record in Project(cfg).records:
        store.put(record, "Рядок", "translated")
    proofreader = Proofreader(cfg, cfg.work_dir / "proofread" / "r1",
                              provider_factory=lambda: FakeProvider(lambda s, u: "{}"))
    proofreader.prepare()
    packets = list(proofreader.packets("meaning").values())
    assert [len(p["ids"]) for p in packets] == [10, 10, 5]
    assert [len(p.get("earlier_ids", [])) for p in packets] == [0, 3, 3]


def test_earlier_lines_include_lines_outside_the_run(tmp_path: Path) -> None:
    rows = [{"id": f"r{i}", "en": f"Short line {i}.", "who": "Rufus", "scene": "ev1"} for i in range(4)]
    (tmp_path / "strings.json").write_text(json.dumps({"strings": rows}), encoding="utf-8")
    cfg = config_from_dict({"game": "Test", "target_lang": "uk",
                            "source": {"path": "strings.json", "records": "strings", "scene": "scene",
                                       "speaker": "who", "langs": {"en": "en"}},
                            "output": {"field": "uk"},
                            "proofread": {"max_records": 2, "context_lines": 2}}, tmp_path)
    store, project = Store(cfg.work_dir), Project(cfg)
    for record in project.records:
        store.put(record, "Рядок " + record.id, "translated")
    store.put(project.by_id["r1"], "Ручна правка", "manual")  # a hand edit: left out of the run
    proofreader = Proofreader(cfg, cfg.work_dir / "proofread" / "r1")
    assert proofreader.prepare()["records"] == 3
    packet = next(p for p in proofreader.packets("meaning").values() if p["ids"] == ["r3"])
    # the hand edit is context, in its stored version, although it is not reviewed
    assert packet["earlier_ids"] == ["r1", "r2"]
    assert "Ручна правка" in proofreader.message(packet)


def test_pack_scenes_continued_budget() -> None:
    items = [("ev", i) for i in range(6)] + [("menu", i) for i in range(6)]
    groups = pack_scenes(items, lambda item: item[0], lambda item: 10, 30,
                         continued=lambda first: 20 if first[0] == "ev" else 30)
    # the first part of a split dialogue scene gets the full budget, its continuations less room
    assert [len(group) for group in groups] == [3, 2, 1, 3, 3]


def _proofread_project(tmp_path: Path) -> Config:
    cfg = config_from_dict(_project(tmp_path), tmp_path)
    Translator(cfg, provider_factory=lambda: FakeProvider(_translation_answer())).run()
    return cfg


def _approver(system: str, user: str) -> str:
    packet = json.loads(user.removeprefix("DATA="))
    stage = packet["stage"]
    decision = {"meaning": "ok", "edit": "keep", "verify": "accept"}[stage]
    records = [{"id": view["id"], "decision": decision, "note": "Добре."} for view in packet["records"]]
    return json.dumps({"batch_id": packet["batch_id"], "stage": stage, "records": records}, ensure_ascii=False)


def test_hand_edits_skip_proofreading(tmp_path: Path) -> None:
    cfg = _proofread_project(tmp_path)
    with pytest.raises(ValueError, match="markers|tag"):
        set_translation(cfg, "c", "Бувай.")  # {name} is lost
    assert set_translation(cfg, "c", "Бувай, {name}.")["previous"] == "Привіт{name}"
    proofreader = Proofreader(cfg, cfg.work_dir / "proofread" / "r1",
                              provider_factory=lambda: FakeProvider(_approver))
    report = proofreader.prepare()
    assert (report["records"], report["manual_skipped"]) == (2, 1)
    proofreader.run()
    proofreader.export()
    entry = Store(cfg.work_dir).entries["c"]
    assert (entry["text"], entry["status"]) == ("Бувай, {name}.", "manual")


def test_proofread_auto_continues_then_starts_new(tmp_path: Path) -> None:
    cfg = _proofread_project(tmp_path)
    calls = {"n": 0}

    def flaky(system: str, user: str) -> str:
        calls["n"] += 1
        if calls["n"] == 1:
            raise QuotaExhausted("stop")
        return _approver(system, user)

    first = proofread_auto(cfg, provider_factory=lambda: FakeProvider(flaky))
    assert first["prepare"]["records"] == 3 and first["result"].startswith("not finished")
    second = proofread_auto(cfg, provider_factory=lambda: FakeProvider(_approver))
    assert "prepare" not in second and second["export"]["exported"] == 3  # the same run continued
    third = proofread_auto(cfg, provider_factory=lambda: FakeProvider(_approver))
    assert third["result"] == "nothing to proofread"
    fourth = proofread_auto(cfg, provider_factory=lambda: FakeProvider(_approver))
    # an empty run is not left behind: it would look like the unfinished latest one for ever
    assert fourth["result"] == "nothing to proofread"
    assert len(list((cfg.work_dir / "proofread").iterdir())) == 1


def test_next_prompt_of_a_run_without_that_stage_prompt(tmp_path: Path) -> None:
    cfg = _proofread_project(tmp_path)
    run = cfg.work_dir / "proofread" / "r1"
    Proofreader(cfg, run).prepare()
    snapshot = read_json(run / "snapshot.json")
    snapshot["prompts"].pop("meaning")  # a run prepared before that stage existed
    write_json(run / "snapshot.json", snapshot)
    found = Proofreader(cfg, run).next_prompt("meaning")
    assert found and "DATA=" in found[1].read_text(encoding="utf-8")


def test_names_one_spelling(tmp_path: Path) -> None:
    rows = [{"id": f"m{i}", "en": "Lost Forest", "scene": f"menu{i}"} for i in range(3)]
    rows += [{"id": "p", "en": "Potion", "scene": "items"}, {"id": "q", "en": "Potion", "scene": "shop"},
             {"id": "t", "en": "Lost Forest", "who": "Rufus", "scene": "ev1"}]
    (tmp_path / "strings.json").write_text(json.dumps({"strings": rows}), encoding="utf-8")
    (tmp_path / "terms.json").write_text(json.dumps([{"en": "Potion", "uk": "Зілля"}]), encoding="utf-8")
    cfg = config_from_dict({"game": "Test", "target_lang": "uk",
                            "source": {"path": "strings.json", "records": "strings", "scene": "scene",
                                       "speaker": "who", "langs": {"en": "en"}},
                            "output": {"field": "uk"}, "glossary": {"terms": "terms.json"}}, tmp_path)
    store = Store(cfg.work_dir)
    project = Project(cfg)
    for rid, text in {"m0": "Загублений ліс", "m1": "Забутий ліс", "m2": "Загублений ліс",
                      "p": "Мікстура", "q": "Зілля", "t": "Забутий ліс"}.items():
        store.put(project.by_id[rid], text, "translated")
    assert names(cfg)["would_change"] == 2
    assert names(cfg, apply=True)["changed"] == 2
    store = Store(cfg.work_dir)
    assert {rid: store.entries[rid]["text"] for rid in ("m1", "p", "t")} == {
        "m1": "Загублений ліс", "p": "Зілля", "t": "Забутий ліс"}  # dialogue lines are left alone
    assert store.entries["m1"]["status"] == "unified"
    report = Proofreader(cfg, cfg.work_dir / "proofread" / "r1").prepare()
    assert report["manual_skipped"] == 2  # unified names are left alone like hand edits


def test_check_stores_fixes_logs_terms_and_resumes(tmp_path: Path) -> None:
    cfg = _proofread_project(tmp_path)
    set_translation(cfg, "c", "Бувай, {name}.")

    def answer(system: str, user: str) -> str:
        assert "russism" in system and "Бувай" not in user  # a hand edit is not sent
        return json.dumps([{"id": "1", "type": "gender", "note": "рід", "fix": "Вітаю{0}Шіон{1}!"},
                           {"id": "2", "type": "term", "note": "термін", "fix": "Вітання{0}Шіон{1}!"}],
                          ensure_ascii=False)

    provider = FakeProvider(answer)
    report = Checker(cfg, provider_factory=lambda: provider).run()
    assert (report["fixed"], report["rejected"], report["failed"]) == (1, 1, 0)
    store = Store(cfg.work_dir)
    assert (store.entries["a"]["text"], store.entries["a"]["status"]) == ("Вітаю<b>Шіон</b>!", "checked")
    assert store.entries["b"]["status"] != "checked"  # term proposals wait for a person
    assert "review: Вітання" in Path(report["changes"]).read_text(encoding="utf-8-sig")
    assert Checker(cfg, provider_factory=lambda: provider).run()["selected"] == 0
    assert provider.calls == 1


def test_check_rejects_invalid_fix_and_retries_lost_numbering(tmp_path: Path) -> None:
    cfg = _proofread_project(tmp_path)
    replies = [[{"id": "1", "type": "gender", "note": "x", "fix": "Привіт"}],  # markers lost: asked again
               [{"id": "1", "type": "gender", "note": "x", "fix": "Привіт"}]]
    provider = FakeProvider(lambda system, user: json.dumps(replies.pop(0) if replies else [], ensure_ascii=False))
    report = Checker(cfg, provider_factory=lambda: provider).run(scenes=["s1"])
    assert (report["fixed"], report["rejected"], report["failed"]) == (0, 1, 0)
    assert provider.calls == 2 and provider.resets >= 2


@pytest.mark.parametrize(("conversation", "second"), [(False, "SCENE: s1"), (True, "Next lines")])
def test_check_repeats_scene_header_without_a_conversation(tmp_path: Path, conversation: bool, second: str) -> None:
    cfg = _proofread_project(tmp_path)
    cfg.proofread.max_records = 1
    prompts: list[str] = []

    def answer(system: str, user: str) -> str:
        prompts.append(user)
        return "[]"

    provider = FakeProvider(answer)
    provider.conversation = conversation  # type: ignore[attr-defined]
    Checker(cfg, provider_factory=lambda: provider).run(scenes=["s1"])
    assert prompts[0].startswith("SCENE: s1") and prompts[1].startswith(second)


def test_check_stops_on_quota_and_failed_run_exits_nonzero(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _proofread_project(tmp_path)

    def out_of_quota(system: str, user: str) -> str:
        raise QuotaExhausted("stop")

    report = Checker(cfg, provider_factory=lambda: FakeProvider(out_of_quota)).run()
    assert report["stopped"] == "stop"
    monkeypatch.setattr("gameloc.cli.run", lambda args: report)
    assert main(["status"]) == 1
    monkeypatch.setattr("gameloc.cli.run", lambda args: {"failed": 0, "stopped": None})
    assert main(["status"]) == 0


def test_fix_is_repeatable_and_reports_what_it_cannot_apply(tmp_path: Path) -> None:
    cfg = _proofread_project(tmp_path)
    path = tmp_path / "fixes.json"
    fixes = [["a", "Привіт", "Привіт, Привіт"], ["a", ", Привіт", ""], ["b", "немає", "x"],
             ["c", "{name}", "ім'я"], ["zzz", "a", "b"]]
    path.write_text(json.dumps(fixes, ensure_ascii=False), encoding="utf-8")
    assert apply_fixes(cfg, path, dry_run=True) == {"would_change": 0, "failed": 2, "unknown_ids": 1}
    assert Store(cfg.work_dir).entries["a"]["status"] == "translated"
    path.write_text(json.dumps(fixes[:1], ensure_ascii=False), encoding="utf-8")
    assert apply_fixes(cfg, path) == {"changed": 1, "failed": 0, "unknown_ids": 0}
    assert apply_fixes(cfg, path) == {"changed": 0, "failed": 0, "unknown_ids": 0}  # the new text contains the old one
    assert Store(cfg.work_dir).entries["a"]["status"] == "manual"
    path.write_text('[["a", "", "x"]]', encoding="utf-8")
    with pytest.raises(ValueError, match="empty old"):
        apply_fixes(cfg, path)


def test_fix_applies_a_new_text_contained_in_the_old_one(tmp_path: Path) -> None:
    cfg = _proofread_project(tmp_path)
    path = tmp_path / "fixes.json"
    path.write_text(json.dumps([["a", "Привіт", "Прив"]], ensure_ascii=False), encoding="utf-8")
    assert apply_fixes(cfg, path) == {"changed": 1, "failed": 0, "unknown_ids": 0}
    assert Store(cfg.work_dir).entries["a"]["text"] == "Прив<b></b>"
    assert apply_fixes(cfg, path) == {"changed": 0, "failed": 0, "unknown_ids": 0}  # repeatable


def test_edit_is_one_pass_with_its_own_log(tmp_path: Path) -> None:
    cfg = _proofread_project(tmp_path)

    def answer(system: str, user: str) -> str:
        assert "editor" in system
        return json.dumps([{"id": "1", "type": "style", "note": "x", "fix": "Вітаю{0}Шіон{1}!"}], ensure_ascii=False)

    report = Checker(cfg, provider_factory=lambda: FakeProvider(answer), mode="edit").run(scenes=["s1"])
    assert report["fixed"] == 1 and report["changes"].endswith("edit_changes.csv")
    assert Store(cfg.work_dir).entries["a"]["status"] == "edited"
    assert (cfg.work_dir / "edit.jsonl").exists() and not (cfg.work_dir / "check.jsonl").exists()


def test_proofread_without_action_is_the_one_pass_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from gameloc import cli

    cfg = config_from_dict(_project(tmp_path), tmp_path)
    modes: list[str] = []

    class FakeChecker:
        def __init__(self, cfg: Config, **kwargs: object) -> None:
            modes.append(str(kwargs.get("mode", "check")))

        def run(self, **kwargs: object) -> dict[str, object]:
            return {}

    monkeypatch.setattr(cli, "load_config", lambda path: cfg)
    monkeypatch.setattr(cli, "Checker", FakeChecker)
    monkeypatch.setattr(cli, "proofread_auto", lambda cfg: modes.append("three-pass"))
    for argv in (["proofread"], ["edit"], ["proofread", "--three-pass"]):
        cli.run(cli.build_parser().parse_args(argv))
    assert modes == ["check", "edit", "three-pass"]


def test_translate_requires_characters_and_terms() -> None:
    from gameloc.cli import require_glossary
    from gameloc.glossary import Term

    with pytest.raises(ValueError, match="no characters and no terms"):
        require_glossary(Glossary([]))
    with pytest.raises(ValueError, match="no terms"):
        require_glossary(Glossary([Term(source="Kuon", target="Куон", character=True)]))
    require_glossary(Glossary([Term(source="Kuon", target="Куон", character=True),
                               Term(source="Yamato", target="Ямато")]))


def test_init_template_translates_in_codex_sessions(tmp_path: Path) -> None:
    from gameloc.cli import TEMPLATE
    from gameloc.config import load_config

    path = tmp_path / "gameloc.toml"
    path.write_text(TEMPLATE, encoding="utf-8")
    cfg = load_config(path)
    options = cfg.provider_options()
    assert (options["model"], options["conversation"], cfg.translate.session_chars) == ("gpt-6-luna", True, 16000)
    assert cfg.glossary.characters and cfg.glossary.terms


def test_short_scenes_share_a_session_and_its_header(tmp_path: Path) -> None:
    (tmp_path / "strings.json").write_text(json.dumps({"strings": [
        {"id": "a", "en": "Hello <b>Shion</b>!", "who": "Shion", "scene": "s1"},
        {"id": "b", "en": "Bye, Shion.", "who": "Shion", "scene": "s2"},
    ]}), encoding="utf-8")
    (tmp_path / "chars.json").write_text(json.dumps([{"en": "Shion", "uk": "Шіон", "gender": "female"}]),
                                         encoding="utf-8")
    cfg = config_from_dict({"game": "Test", "target_lang": "uk", "glossary": {"characters": "chars.json"},
                            "source": {"path": "strings.json", "records": "strings", "scene": "scene",
                                       "speaker": "who", "langs": {"en": "en"}},
                            "translate": {"merge_scenes": False}}, tmp_path)
    prompts: list[str] = []

    def answer(system: str, user: str) -> str:
        prompts.append(user)
        items = [json.loads(line) for line in user.splitlines() if line.startswith('{"id"')]
        return json.dumps([{"id": i["id"], "text": "Привіт" + "".join(i.get("markers", []))} for i in items],
                          ensure_ascii=False)

    provider = FakeProvider(answer)
    provider.conversation = True  # type: ignore[attr-defined]
    provider._session_id = "session"  # type: ignore[attr-defined]
    report = Translator(cfg, provider_factory=lambda: provider).run()
    assert (report.translated, len(prompts), provider.resets) == (2, 2, 1)  # one session for both scenes
    assert prompts[0].startswith("SCENE: s1") and "CHARACTERS:" in prompts[0]
    assert prompts[1].startswith("SCENE: s2 (new dialogue") and "CHARACTERS:" not in prompts[1]


def test_addressee_from_the_script_reaches_the_prompt_and_characters(tmp_path: Path) -> None:
    (tmp_path / "strings.json").write_text(json.dumps({"strings": [
        {"id": "a", "en": "You came back!", "who": "Shion", "to": ["Rai", "Mira"], "scene": "s1"},
        {"id": "b", "en": "You came back!", "who": "Shion", "scene": "s1"},
    ]}), encoding="utf-8")
    (tmp_path / "chars.json").write_text(json.dumps([{"en": "Shion", "uk": "Шіон", "gender": "female"},
                                                     {"en": "Rai", "uk": "Рай", "gender": "male"},
                                                     {"en": "Mira", "uk": "Міра", "gender": "female"}]),
                                         encoding="utf-8")
    cfg = config_from_dict({"game": "Test", "target_lang": "uk", "glossary": {"characters": "chars.json"},
                            "source": {"path": "strings.json", "records": "strings", "scene": "scene",
                                       "speaker": "who", "addressee": "to", "langs": {"en": "en"}}}, tmp_path)
    translator = Translator(cfg)
    records = translator.project.records
    assert records[0].addressee == "Rai, Mira" and records[0].content_key != records[1].content_key
    prompt = translator.build_prompt(records)[0]
    assert '"to":"Рай [male], Міра [female]"' in prompt and "- Rai → Рай" in prompt
    from gameloc.cli import _status
    assert {k: _status(cfg)[k] for k in ("dialogue_lines", "with_speaker", "with_addressee")} == {
        "dialogue_lines": 2, "with_speaker": 2, "with_addressee": 1}


def test_address_table_changes_over_the_game(tmp_path: Path) -> None:
    (tmp_path / "strings.json").write_text(json.dumps({"strings": [
        {"id": "a", "en": "Rai, wait.", "who": "Shion", "to": "Rai", "scene": "ch1_01"},
        {"id": "b", "en": "Rai, wait.", "who": "Shion", "to": "Rai", "scene": "ch2_01"},
    ]}), encoding="utf-8")
    (tmp_path / "chars.json").write_text(json.dumps([{"en": "Shion", "uk": "Шіон", "gender": "female"},
                                                     {"en": "Rai", "uk": "Рай", "gender": "male"}]), encoding="utf-8")
    (tmp_path / "address.json").write_text(json.dumps([
        {"speaker": "Shion", "to": "Rai", "form": "ви", "note": "-san, desu/masu"},
        {"speaker": "Shion", "to": "Rai", "form": "ти", "from": "ch2"},
        {"speaker": "Shion", "to": "Nobody", "form": "ти"},  # unknown character: ignored with a warning
    ]), encoding="utf-8")
    cfg = config_from_dict({"game": "Test", "target_lang": "uk",
                            "glossary": {"characters": "chars.json", "address": "address.json"},
                            "source": {"path": "strings.json", "records": "strings", "scene": "scene",
                                       "speaker": "who", "addressee": "to", "langs": {"en": "en"}}}, tmp_path)
    translator = Translator(cfg)
    a, b = translator.project.records
    assert "- Шіон → Рай: ви (-san, desu/masu)" in translator.build_prompt([a])[0]
    second = translator.build_prompt([b])[0]
    assert "- Шіон → Рай: ти" in second and ": ви" not in second
    both = translator.build_prompt([a, b])[0]
    assert "ви (-san, desu/masu) [in ch1_01]" in both and "ти [in ch2_01]" in both
