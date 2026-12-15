from __future__ import annotations

import json
from pathlib import Path

import pytest

pytest.importorskip("scipy")
from PIL import Image, ImageDraw, ImageFont  # noqa: E402

from gameloc import config_from_dict  # noqa: E402
from gameloc.textures.redraw import SYSTEM_FONTS, Redrawer  # noqa: E402

FONT = next((str(d / n) for d in SYSTEM_FONTS for n in ("arial.ttf", "DejaVuSans.ttf") if (d / n).is_file()), None)


@pytest.mark.skipif(FONT is None, reason="no test font")
def test_atlas_cells_and_a_plate_from_another_language(tmp_path: Path) -> None:
    font = ImageFont.truetype(FONT, 22)
    atlas = Image.new("RGBA", (256, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(atlas)
    for i, word in enumerate(("Save", "Load")):  # a grid of two 128x32 cells, glowing gold text
        draw.text((8 + 128 * i, 22), word, font=font, fill=(240, 200, 90, 255), anchor="ls", stroke_width=2,
                  stroke_fill=(60, 30, 0, 255))
    (tmp_path / "gfx/_lang/ja/ui").mkdir(parents=True)
    (tmp_path / "gfx/ui").mkdir()
    atlas.save(tmp_path / "gfx/ui/menu.png")
    picture = Image.new("RGBA", (200, 60), (40, 90, 160, 255))  # a caption drawn into a picture...
    ImageDraw.Draw(picture).text((100, 40), "Hero", font=font, fill=(255, 255, 255, 255), anchor="ms")
    picture.save(tmp_path / "gfx/ui/card.png")
    Image.new("RGBA", (200, 60), (40, 90, 160, 255)).save(tmp_path / "gfx/_lang/ja/ui/card.png")  # ...absent in ja
    (tmp_path / "textures.json").write_text(json.dumps([
        {"file": "ui/menu", "groups": [{"at": [0, 0], "step": [128, 0], "size": [128, 32], "font": FONT,
                                        "rows": [[["Save", "Зберегти"], ["Load", "Завантажити"]]], "ref": [0, 0]}]},
        {"file": "ui/card", "groups": [{"at": [0, 0], "size": [200, 60], "font": FONT, "rows": [[["Hero", "Герой"]]],
                                        "plate": {"fill": "lang", "others": ["_lang/ja"], "box": [10, 5, 190, 55],
                                                  "text_colour": {"min_lum": 200}, "grad": [[255, 255, 255]] * 2,
                                                  "stroke": [[0, 0, 0], 1], "cap": 18}}]},
    ]), encoding="utf-8")
    cfg = config_from_dict({"source": {"path": "x.json", "langs": {"en": "en"}},
                            "textures": {"spec": "textures.json", "output": "out"}}, tmp_path)
    report = Redrawer(cfg).run()
    assert (report["redrawn"], report["labels"]) == (2, 3), report
    menu = Image.open(tmp_path / "out/ui/menu.png")
    assert menu.size == atlas.size and menu.getchannel("A").getbbox() is not None
    card = Image.open(tmp_path / "out/ui/card.png").convert("RGB")
    assert card.getpixel((5, 5)) == (40, 90, 160)  # outside the box: untouched
    assert (tmp_path / "out/_preview/ui/card.png").exists()
