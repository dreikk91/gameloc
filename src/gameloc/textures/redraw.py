"""Redraw the text of game textures in the translation, in the original's style (``gameloc textures``).

Optional: needs ``pip install gameloc[textures]`` (Pillow, NumPy, SciPy). gameloc reads and writes PNG; turning them
into the engine's format is the project's ``[textures] pack`` hook. The spec (``[textures] spec``) is a JSON list:

Banner, the whole texture is text on transparency (titles, names, captions)::

  {"file": "visual/portrait/vt_0000a", "en": "line\\nline", "uk": "рядок\\nрядок", "font": "GARA.TTF",
   "case": "asis|upper|smallcaps", "anchor": null, "anchors": null, "flat": false, "max_width": null,
   "weight": null, "min_sx": null, "keep_below": null, "canvas_width": null}

  ``uk`` may be replaced by ``"id"``: the stored translation of that record. ``keep_below``: rows from there down
  are decoration and stay; ``canvas_width``: the banner fills only the left part; ``weight``: stroke growth when the
  measured one is wrong (short words); ``flat``: one fill colour instead of the measured gradient.

Atlas, labels in regular grids of cells (menus, UI)::

  {"file": "system/menu_002", "groups": [{"at": [x, y], "step": [dx, dy], "size": [w, h], "font": "...",
    "rows": [[["Save", "Зберегти"], null], ...], "ref": [row, col] | "plate": {...}, "case", "anchor",
    "min_sx", "weight", "sc_ratio", "scale", "edge", "descent"}]}

  ``ref``: the label the whole group's style is measured on. ``plate``: text on a picture or with a halo instead:
  ``{"fill": "x|y|blur|copy|clear|ink|none|lang", "box": [x0, y0, x1, y1], "grad": [top, bottom],
  "stroke": [colour, px], "cap": px, "glow": [colour, blur px, strength], "anchor": "left"}``. The box is refilled
  first; ``"lang"`` takes the background from other language versions of the texture (``"others": ["_lang/ja",
  ...]`` folders under the source, same file name) where they have no text, else smoothly from around; it needs
  ``"text_colour": {"min_lum", "max_lum", "max_sat"}`` (or a list of them, any matching) to tell text pixels.
"""
from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from scipy import ndimage

from ..config import Config
from ..store import Store
from ..util import read_json
from . import style as trbanner

SYSTEM_FONTS = [Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts", Path("/usr/share/fonts"),
                Path("/Library/Fonts"), Path.home() / "Library/Fonts"]


def measure(crop: Image.Image, en: str, g: dict[str, Any], font: str) -> tuple[Any, Any, int]:
    """trbanner.redraw without the final render: the style of one label, to be reused for its group."""
    case = g.get("case", "asis")
    st = trbanner.analyze(crop, n_lines=1)
    st.anchor = g.get("anchor", "left")
    st.extra["min_sx"] = g.get("min_sx", 0.62)
    fonts = trbanner.Fonts(font)
    if case == "smallcaps":
        st.sc_ratio = g.get("sc_ratio") or trbanner.measure_sc_ratio(crop, st)
    trbanner.calibrate_caps([en], st, fonts, case)
    st.track, st.extra["sx"] = trbanner.measure_track([en], st, fonts, case)
    st.grad = ndimage.median_filter(st.grad, size=(5, 1), mode="nearest")  # rows crossed by thin bars or the rim
    if "edge" in g:
        st.extra["edge"] = g["edge"]
    n = len(st.grad)
    k = max(1, n // 6)  # the outer rows of the caps are mixed with the dark outline: continue the inner colour
    st.grad[:k], st.grad[n - k:] = st.grad[k], st.grad[n - k - 1]
    line = st.lines[0]
    line.top += round(line.cap * (1 - g.get("scale", 1)))
    # Cyrillic has a descender in nearly every word: lift the baseline to fit it in the cell
    up = max(0, line.baseline - (crop.height - 3 - round(g.get("descent", 0.3) * line.cap)))
    line.top, line.baseline = line.top - up, line.baseline - up
    weight = g["weight"] if "weight" in g else trbanner.measure_weight(crop, [en], st, fonts, case)
    return st, fonts, weight


def is_text(rgb: np.ndarray, spec: dict[str, Any] | list[dict[str, Any]]) -> np.ndarray:
    """Pixels whose colour matches any of the ``text_colour`` rules (luminance and saturation, 0-255)."""
    lum, sat = rgb.mean(-1), rgb.max(-1) - rgb.min(-1)
    out = np.zeros(rgb.shape[:-1], bool)
    for rule in spec if isinstance(spec, list) else [spec]:
        m = np.ones_like(out)
        m &= lum >= rule.get("min_lum", 0)
        m &= lum <= rule.get("max_lum", 255)
        m &= sat <= rule.get("max_sat", 255)
        out |= m
    return out


def _blur_known(a: np.ndarray, known: np.ndarray, s: float) -> np.ndarray:
    w = ndimage.gaussian_filter(known.astype(float), s)
    est: np.ndarray = ndimage.gaussian_filter(a * known[..., None], (s, s, 0)) / np.maximum(w, 1e-6)[..., None]
    return est


def fill_from_languages(en: np.ndarray, others: list[np.ndarray], zone: np.ndarray, text) -> np.ndarray:  # type: ignore[no-untyped-def]
    """Replace ``zone``: from another language version where it has no text there, else smoothly from around,
    in rings from the outside in. Other versions with a different picture behind are skipped."""
    others = [v for v in others if np.median(np.abs(v - en)[~zone]) < 4]
    out, known = en.copy(), ~zone
    for v in others:
        free = ~ndimage.binary_dilation(text(v), iterations=8) & zone & ~known
        out[free] = v[free]
        known |= free
    while not known.all():
        ring = ~known & ndimage.binary_dilation(known, iterations=2)
        est = _blur_known(out, known, 4)
        out[ring] = est[ring]
        known |= ring
    return out


def plate(crop: Image.Image, uk: str, p: dict[str, Any], font: str, warn: list[str]) -> Image.Image:
    a = np.asarray(crop).astype(float)
    x0, y0, x1, y1 = p["box"]
    if p["fill"] == "none":  # the caller has cleaned the background
        pass
    elif p["fill"] == "lang":
        rule = p["text_colour"]
        box = a[y0:y1, x0:x1, :3]
        zone = ndimage.binary_dilation(is_text(box, rule), iterations=8)
        others = [o[y0:y1, x0:x1, :3] for o in p["_others"]]
        a[y0:y1, x0:x1, :3] = fill_from_languages(box, others, zone, lambda v: is_text(v, rule))
    elif p["fill"] == "ink":  # gold letters on their own dark halo: blacken the letters, keep the picture
        box = a[y0:y1, x0:x1]
        gold = (box[..., 0] - box[..., 2] > 75) & (box[..., 3] > 60)
        box[ndimage.binary_dilation(gold, iterations=2), :3] = (12, 10, 6)
    elif p["fill"] == "copy":  # a plain stretch of the same texture, `from` px to the right
        a[y0:y1, x0:x1] = a[y0:y1, x0 + p["from"]:x1 + p["from"]].copy()
    elif p["fill"] == "clear":
        a[y0:y1, x0:x1] = 0
    elif p["fill"] == "blur":  # soft mist under opaque letters: refill from the pixels away from the ink
        known = ~ndimage.binary_dilation(a[..., 3] > p["ink"], iterations=14)
        w = ndimage.gaussian_filter(known.astype(float), 24)[..., None]
        est = ndimage.gaussian_filter(a * known[..., None], (24, 24, 0)) / np.maximum(w, 1e-3)
        a[~known] = est[~known]
        a = ndimage.gaussian_filter(a, (7, 7, 0))  # hide the seam
    elif p["fill"] == "x":
        t = np.linspace(0, 1, x1 - x0)[None, :, None]
        a[y0:y1, x0:x1] = a[y0:y1, x0 - 1:x0] * (1 - t) + a[y0:y1, x1:x1 + 1] * t
    else:
        t = np.linspace(0, 1, y1 - y0)[:, None, None]
        a[y0:y1, x0:x1] = a[y0 - 1:y0, x0:x1] * (1 - t) + a[y1:y1 + 1, x0:x1] * t
    base = Image.fromarray(a.clip(0, 255).round().astype(np.uint8))
    S = 8
    size = p["cap"] * S
    f = ImageFont.truetype(font, 1000)
    b = f.getbbox("Н", anchor="ls")
    f = ImageFont.truetype(font, round(size * 1000 / -b[1]))
    colour, px = p["stroke"]
    w = int(f.getlength(uk)) + 4 * S * (px + 2)
    h = int(size * 2)
    ink = Image.new("L", (w, h), 0)
    ImageDraw.Draw(ink).text((w // 2, h // 2 + size // 2), uk, font=f, fill=255, anchor="ms")
    rim = Image.new("L", (w, h), 0)
    ImageDraw.Draw(rim).text((w // 2, h // 2 + size // 2), uk, font=f, fill=255, anchor="ms",
                             stroke_width=int(px * S))
    room = x1 - x0
    tw, th = min(w // S, room), h // S
    if tw * S < 0.62 * w:
        warn.append(f"squeezed to {tw * S / w:.0%}: {uk}")
    ink, rim = (m.resize((tw, th), Image.Resampling.LANCZOS) for m in (ink, rim))
    t = np.clip((np.arange(th) - (th - p["cap"]) / 2) / p["cap"], 0, 1)[:, None]
    top, bottom = (np.array(c, float) for c in p["grad"])
    rgb = np.broadcast_to((top * (1 - t) + bottom * t)[:, None], (th, tw, 3))
    at = (x0 if p.get("anchor") == "left" else (x0 + x1 - tw) // 2, (y0 + y1 - th) // 2)
    if "glow" in p:  # halo outside the rim
        glow, radius, strength = p["glow"]
        m = Image.new("L", crop.size, 0)
        m.paste(rim, at)
        mg = np.clip(np.asarray(m.filter(ImageFilter.GaussianBlur(radius))) * float(strength), 0, 255)
        mg[:y0] = mg[y1:] = 0
        halo = np.dstack([np.broadcast_to(np.array(glow, float), (*mg.shape, 3)), mg]).astype(np.uint8)
        base.alpha_composite(Image.fromarray(halo))
    for m, col in ((rim, np.broadcast_to(np.array(colour, float), (th, tw, 3))), (ink, rgb)):
        layer = Image.new("RGBA", crop.size, (0, 0, 0, 0))
        layer.paste(Image.fromarray(np.dstack([col, np.asarray(m)]).astype(np.uint8)), at)
        base.alpha_composite(layer)
    return base


class Redrawer:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        opts = cfg.textures
        if not opts.spec:
            raise ValueError("[textures] spec is not set")
        self.spec: list[dict[str, Any]] = read_json(cfg.resolve(opts.spec))
        self.source = cfg.resolve(opts.source)
        self.output = cfg.resolve(opts.output.replace("{workdir}", cfg.workdir))
        self.font_dirs = [cfg.resolve(d) for d in opts.fonts] + SYSTEM_FONTS
        self._store: Store | None = None
        self.pack = None
        if opts.pack:
            module, _, attr = opts.pack.partition(":")
            if str(cfg.root) not in sys.path:  # project-local modules such as tools/pack.py
                sys.path.insert(0, str(cfg.root))
            self.pack = getattr(importlib.import_module(module), attr)

    def font(self, name: str) -> str:
        for folder in self.font_dirs:
            if (folder / name).is_file():
                return str(folder / name)
        if Path(name).is_file():
            return name
        raise FileNotFoundError(f"font {name!r} not found in {', '.join(map(str, self.font_dirs))}")

    def text(self, entry: dict[str, Any]) -> str | None:
        if entry.get("uk"):
            return str(entry["uk"])
        if entry.get("id"):
            self._store = self._store or Store(self.cfg.work_dir)
            done = self._store.entries.get(str(entry["id"]), {}).get("text")
            return str(done) if done else None
        return None

    def banner(self, entry: dict[str, Any], orig: Image.Image, uk: str) -> Image.Image:
        keep = entry.get("keep_below")  # rows from here down are decoration (an underline): kept as is
        text = orig.copy()
        if keep:
            text.paste((0, 0, 0, 0), (0, keep, orig.width, orig.height))
        cw = entry.get("canvas_width")  # the banner fills only the left part of the texture: centre within it
        if cw:
            text = text.crop((0, 0, cw, orig.height))
        img, _ = trbanner.redraw(text, entry["en"], uk, self.font(entry.get("font", "GARA.TTF")),
                                 case=entry.get("case", "asis"), anchor=entry.get("anchor"),
                                 flat=entry.get("flat", False), max_width=entry.get("max_width"),
                                 weight=entry.get("weight"), anchors=entry.get("anchors"), min_sx=entry.get("min_sx"))
        if cw:
            full = Image.new("RGBA", orig.size, (0, 0, 0, 0))
            full.paste(img, (0, 0))
            img = full
        if keep:
            img.paste(orig.crop((0, keep, orig.width, orig.height)), (0, keep))
        return img

    def atlas(self, entry: dict[str, Any], src: Image.Image, warn: list[str]) -> tuple[Image.Image, int]:
        img = src.copy()
        done = 0
        for g in entry["groups"]:
            (x, y), (dx, dy), (w, h) = g["at"], g.get("step", [0, 0]), g["size"]
            font = self.font(g["font"])

            def cell(r: int, c: int, x: int = x, y: int = y, dx: int = dx, dy: int = dy,
                     w: int = w, h: int = h) -> tuple[int, int, int, int]:
                return x + c * dx, y + r * dy, x + c * dx + w, y + r * dy + h

            if "ref" in g:
                r, c = g["ref"]
                st, fonts, weight = measure(src.crop(cell(r, c)), g["rows"][r][c][0], g, font)
            p = g.get("plate")
            if p and p["fill"] == "lang":
                p = {**p, "_others": [np.asarray(Image.open(self.source / o / f"{entry['file']}.png").convert("RGBA"))
                                      .astype(float) for o in p["others"]]}
            for r, row in enumerate(g["rows"]):
                for c, label in enumerate(row):
                    if not label or label[0] == label[1]:
                        continue
                    box = cell(r, c)
                    if p:
                        q = p if p["fill"] != "lang" else {**p, "_others": [o[box[1]:box[3], box[0]:box[2]]
                                                                             for o in p["_others"]]}
                        new = plate(src.crop(box), label[1], q, font, warn)
                    else:
                        new = trbanner.render((w, h), [label[1]], st, fonts,  # type: ignore[no-untyped-call]
                                              case=g.get("case", "asis"), weight=weight)
                        edge = np.asarray(new)[..., 3]
                        if max(edge[0].max(), edge[-1].max()) > 200:
                            warn.append(f"clipped by its cell: {label[1]} {box}")
                    img.paste(new, box)
                    done += 1
        return img, done

    def save(self, file: str, orig: Image.Image, img: Image.Image) -> Path:
        """The PNG, a before/after preview on black, and the project's pack hook."""
        out = self.output / f"{file}.png"
        out.parent.mkdir(parents=True, exist_ok=True)
        img.save(out)
        preview = Image.new("RGBA", (orig.width * 2 + 8, orig.height), (0, 0, 0, 255))
        preview.alpha_composite(orig, (0, 0))
        preview.alpha_composite(img, (orig.width + 8, 0))
        prev = self.output / "_preview" / f"{file}.png"
        prev.parent.mkdir(parents=True, exist_ok=True)
        preview.convert("RGB").save(prev)
        if self.pack:
            self.pack(img, file, self.cfg)
        return out

    def run(self, names: list[str] | None = None) -> dict[str, Any]:
        report: dict[str, Any] = {"redrawn": 0, "labels": 0, "skipped": [], "warnings": [], "output": str(self.output)}
        for entry in self.spec:
            file = entry["file"]
            if names and not any(file == n or file.rsplit("/", 1)[-1] == n for n in names):
                continue
            orig = Image.open(self.source / f"{file}.png").convert("RGBA")
            warn: list[str] = []
            if "groups" in entry:
                img, labels = self.atlas(entry, orig, warn)
                report["labels"] += labels
            else:
                uk = self.text(entry)
                if not uk:
                    report["skipped"].append(file)
                    continue
                img = self.banner(entry, orig, uk)
            self.save(file, orig, img)
            report["redrawn"] += 1
            report["warnings"] += [f"{file}: {w}" for w in warn]
        return report
