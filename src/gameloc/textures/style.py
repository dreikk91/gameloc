"""Style of text drawn into a texture, measured from the original and reproduced with another text.

analyze(img, ...) measures the original: line boxes, fill gradient (per row of the cap height), glow colour /
strength / radius, drop-shadow offset and letter spacing (by rendering the source text with our font).
render(...) draws the translation with that style; redraw() does both. Written for Tactics Ogre: Reborn,
used for Ys VIII and Shin Megami Tensei V: Vengeance.

case modes: "asis" | "upper" | "smallcaps" (initials at cap height, the rest upper case at `sc_ratio`).
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

SS = 4  # supersampling of the text mask


def _run1d(a: np.ndarray, k: int, axis: int, op) -> np.ndarray:
    """op (np.maximum/np.minimum) over a centred window of k along axis, edges replicated like PIL"""
    r = k // 2
    pad = ((r, r), (0, 0)) if axis == 0 else ((0, 0), (r, r))
    m = np.pad(a, pad, mode="edge")
    n = a.shape[axis]
    lo = (slice(None),) * axis
    s = 1  # m[i] = op(window of s starting at i); grow by doubling, then top up to k
    while s < k:
        d = min(s, k - s)
        m = op(m[lo + (slice(None, -d),)], m[lo + (slice(d, None),)])
        s += d
    return m[lo + (slice(None, n),)]


def rank_filter(img: Image.Image, k: int, op) -> Image.Image:
    """= img.filter(ImageFilter.MaxFilter(k) / MinFilter(k)), bit-identical, separable: O(log k) per pixel
    instead of PIL's O(k^2) (the supersampled text masks made that the main cost of a build).
    Only the ink bbox (+ radius) is filtered when the background is 0, which a max filter keeps at 0."""
    a = np.asarray(img)
    r = k // 2
    if op is np.maximum and a.ndim == 2 and a.size and a[0, 0] == 0:
        bb = img.getbbox()
        if bb is None:
            return img.copy()
        x0, y0, x1, y1 = max(0, bb[0] - r), max(0, bb[1] - r), min(a.shape[1], bb[2] + r), min(a.shape[0], bb[3] + r)
        # filter a window wide enough that edge replication inside it equals the full-image result
        cx0, cy0, cx1, cy1 = max(0, x0 - r), max(0, y0 - r), min(a.shape[1], x1 + r), min(a.shape[0], y1 + r)
        sub = a[cy0:cy1, cx0:cx1]
        f = _run1d(_run1d(sub, k, 1, op), k, 0, op)
        out = np.zeros_like(a)
        out[y0:y1, x0:x1] = f[y0 - cy0:y1 - cy0, x0 - cx0:x1 - cx0]
        return Image.fromarray(out)
    return Image.fromarray(np.ascontiguousarray(_run1d(_run1d(a, k, 1, op), k, 0, op)))


@dataclass
class Line:
    x0: int
    x1: int
    top: int       # top of the capitals
    baseline: int

    @property
    def cap(self) -> int:
        return max(1, self.baseline - self.top)


@dataclass
class Style:
    lines: list[Line]
    grad: np.ndarray            # (16, 3) fill colour from cap top (0) to baseline (1)
    glow: tuple
    glow_alpha: float
    glow_radius: float
    shadow: tuple = (0.0, 0.0)  # glow offset relative to the fill, px
    anchor: str = "center"
    track: float = 0.0          # extra advance per character, in units of the cap height
    sc_ratio: float = 0.78
    extra: dict = field(default_factory=dict)


def _bands(rows: np.ndarray, min_gap: int) -> list[tuple[int, int]]:
    on = rows > 0
    out, start, gap = [], None, 0
    for y, v in enumerate(on):
        if v:
            if start is None:
                start = y
            gap = 0
            end = y
        elif start is not None:
            gap += 1
            if gap >= min_gap:
                out.append((start, end + 1))
                start = None
    if start is not None:
        out.append((start, end + 1))
    return out


def analyze(img: Image.Image, *, n_lines: int | None = None) -> Style:
    a = np.asarray(img.convert("RGBA")).astype(np.float32)
    alpha = a[..., 3] / 255
    amax = float(alpha.max())
    if amax <= 0:
        raise ValueError("empty texture")
    alpha = alpha / amax  # some banners are drawn half-transparent: work relative to the peak
    rgb = a[..., :3]
    luma = rgb @ np.array([0.299, 0.587, 0.114])
    ink = alpha > 0.85
    if ink.sum() < 20:
        raise ValueError("empty texture")
    glow_zone = (alpha > 0.12) & (alpha < 0.6)
    glow_luma = float(np.median(luma[glow_zone])) if glow_zone.sum() > 30 else None
    fill = ink & (np.abs(luma - glow_luma) > 35) if glow_luma is not None else ink
    if fill.sum() < 0.3 * ink.sum():
        fill = ink
    # --- lines
    rows = fill.sum(1)
    bands = _bands(rows, max(2, img.height // 64))
    hmax = max(b - a_ for a_, b in bands)
    bands = [b for b in bands if b[1] - b[0] >= 0.3 * hmax]  # drop accents/dots/stray pixels
    if n_lines and len(bands) > n_lines:  # glued descenders etc.: keep the n tallest
        bands = sorted(sorted(bands, key=lambda b: b[0] - b[1])[:n_lines])
    while n_lines and len(bands) < n_lines:  # lines touch (descenders into the next line): split the tallest
        k = max(range(len(bands)), key=lambda i: bands[i][1] - bands[i][0])
        b0, b1 = bands[k]
        parts = n_lines - len(bands) + 1
        cuts, h = [], (b1 - b0) / parts
        for p in range(1, parts):
            lo, hi = int(b0 + h * (p - 0.35)), int(b0 + h * (p + 0.35))
            cuts.append(lo + int(np.argmin(rows[lo:hi])))
        edges = [b0] + cuts + [b1]
        bands = bands[:k] + [(edges[i], edges[i + 1]) for i in range(len(edges) - 1)] + bands[k + 1:]
    lines = []
    for y0, y1 in bands:
        sub = fill[y0:y1]
        r = sub.sum(1)
        strong = np.where(r > 0.25 * r.max())[0]
        base = y0 + int(strong.max()) + 1
        # top of capitals/ascenders: first row with a few percent of the peak ink
        # (the x-height rows dominate lower-case text, so "strong" rows would give the x-height)
        top = y0 + int(np.where(r > 0.06 * r.max())[0].min())
        xs = np.where(sub.any(0))[0]
        lines.append(Line(int(xs.min()), int(xs.max()) + 1, top, base))
    # --- fill gradient over the cap height of the first line
    L = lines[0]
    grad = np.zeros((16, 3), np.float32)
    med = np.median(rgb[fill], axis=0)
    core = np.asarray(fm_ := Image.fromarray((fill * 255).astype(np.uint8)).filter(ImageFilter.MinFilter(3))) > 0
    ok = np.zeros(16, bool)
    for i in range(16):
        y = int(L.top + (i + 0.5) / 16 * L.cap)
        m = core[y] if core[y].sum() >= 3 else fill[y]
        if m.sum() >= 3:
            grad[i] = np.median(rgb[y][m], axis=0)
            ok[i] = True
    if not ok.any():
        grad[:] = med
    else:  # rows without enough ink (antialiased edges, gaps): nearest measured row
        idx = np.where(ok)[0]
        for i in range(16):
            if not ok[i]:
                grad[i] = grad[idx[np.abs(idx - i).argmin()]]
    # --- edge (rim) colour of the strokes, vs their core
    fimg = Image.fromarray((fill * 255).astype(np.uint8))
    core2 = np.asarray(fimg.filter(ImageFilter.MinFilter(5))) > 0
    rim = fill & ~(np.asarray(fimg.filter(ImageFilter.MinFilter(3))) > 0)
    edge = None
    if core2.sum() > 50 and rim.sum() > 50:
        ce, cc = np.median(rgb[rim], axis=0), np.median(rgb[core2], axis=0)
        gz = np.median(rgb[glow_zone], axis=0) if glow_zone.sum() > 30 else cc
        seg = gz - cc  # a rim on the core->glow segment is only antialiasing into the glow
        t = float(np.clip(np.dot(ce - cc, seg) / max(1e-6, np.dot(seg, seg)), 0, 1))
        if np.abs(ce - (cc + t * seg)).max() > 40:
            edge = ce
    # --- glow (colour from the half-transparent ring, shape fitted to the original)
    glow = tuple(int(v) for v in np.median(rgb[glow_zone], axis=0)) if glow_zone.sum() > 30 else (0, 0, 0)
    ring = (alpha > 0.05) & ~fill
    glow_alpha = float(np.percentile(alpha[ring], 90)) if ring.sum() > 30 else 0.0
    comps, sh = [], (0.0, 0.0)
    if glow_alpha > 0.05:
        comps, sh = _fit_glow(fill, alpha, glow_alpha)
    cx = (min(l.x0 for l in lines) + max(l.x1 for l in lines)) / 2
    W = img.width
    anchor = "center" if abs(cx - W / 2) < 0.06 * W else ("left" if cx < W / 2 else "right")
    if anchor == "center" and len(lines) > 1 and abs(lines[0].x0 - lines[1].x0) < 3:
        anchor = "left"
    st = Style(lines, grad, glow, glow_alpha, comps[0][0] if comps else 1.0, sh, anchor)
    st.extra["amax"] = amax
    st.extra["glows"] = comps
    st.extra["fill_area"] = float(fill.sum())
    st.extra["edge"] = edge
    return st


RADII = (0.7, 1, 1.5, 2, 3, 4, 6, 8, 11, 15, 20, 27)


def _fit_glow(fill: np.ndarray, alpha: np.ndarray, gmax: float) -> tuple:
    """glow = clip(g1 * blur(fill, r1) + g2 * blur(fill, r2), shifted by (dx, dy), 0, gmax).
    Least squares outside the fill. -> ([(r, g), ...], (dx, dy))"""
    ys, xs = np.nonzero(fill)
    pad = 56
    y0, y1 = max(0, ys.min() - pad), min(fill.shape[0], ys.max() + pad + 1)
    x0, x1 = max(0, xs.min() - pad), min(fill.shape[1], xs.max() + pad + 1)
    f = fill[y0:y1, x0:x1].astype(np.float32)
    a = alpha[y0:y1, x0:x1]
    k = 1
    while f.size / (k * k) > 120_000:
        k += 1
    fi = Image.fromarray((f * 255).astype(np.uint8))
    if k > 1:
        fi = fi.resize((max(1, fi.width // k), max(1, fi.height // k)), Image.BOX)
        a = np.asarray(Image.fromarray((a * 255).astype(np.uint8)).resize(fi.size, Image.BOX)).astype(np.float32) / 255
    f = np.asarray(fi).astype(np.float32) / 255
    out = (f < 0.05).astype(np.float32)
    B = {r: np.asarray(fi.filter(ImageFilter.GaussianBlur(r / k))).astype(np.float32) / 255 for r in RADII}
    ao = a * out
    best = (1e18, 0, 0)  # shift: best single-blur match
    for dy in range(-8 // k, 8 // k + 1):
        for dx in range(-8 // k, 8 // k + 1):
            for r in (2, 6):
                b = np.roll(np.roll(B[r], dy, 0), dx, 1) * out
                den = float((b * b).sum())
                if den <= 0:
                    continue
                g = max(0.0, float((b * ao).sum()) / den)
                e = float(((np.minimum(b * g, gmax) - ao) ** 2).sum())
                if e < best[0]:
                    best = (e, dx, dy)
    _, dx, dy = best
    Bs = [np.roll(np.roll(B[r], dy, 0), dx, 1).ravel() * out.ravel() for r in RADII]
    A = np.stack(Bs, 1).astype(np.float64)
    y = ao.ravel().astype(np.float64)
    G, c = A.T @ A, A.T @ y
    x = np.zeros(len(RADII))
    for _ in range(3000):  # non-negative least squares, coordinate descent on the normal equations
        for q in range(len(x)):
            if G[q, q] > 0:
                x[q] = max(0.0, x[q] + (c[q] - G[q] @ x) / G[q, q])
    comps = [(float(r), float(g)) for r, g in zip(RADII, x) if g > 1e-3]
    return comps, (float(dx * k), float(dy * k))


# ---------------------------------------------------------------- text layout

def _runs(text: str, case: str, sc_ratio: float) -> list[tuple[str, float]]:
    """split into (chars, scale) runs; scale 1 = cap height"""
    if case == "upper":
        return [(text.upper(), 1.0)]
    if case != "smallcaps":
        return [(text, 1.0)]
    out: list[tuple[str, float]] = []
    prev = " "
    for ch in text:
        big = ch.isupper() or (not ch.isalpha()) or (prev in " -—(\"«'" and ch.isalpha() and False)
        sc = 1.0 if big else sc_ratio
        c = ch.upper()
        if out and out[-1][1] == sc:
            out[-1] = (out[-1][0] + c, sc)
        else:
            out.append((c, sc))
        prev = ch
    return out


class Fonts:
    def __init__(self, path: str):
        self.path = path
        self.cache: dict[int, ImageFont.FreeTypeFont] = {}
        f = self.get(200)
        l, t, r, b = f.getbbox("Н", anchor="ls")
        self.cap_per_px = (b - t) / 200  # cap height per font px

    def get(self, px: int) -> ImageFont.FreeTypeFont:
        px = max(4, int(px))
        if px not in self.cache:
            self.cache[px] = ImageFont.truetype(self.path, px)
        return self.cache[px]

    def size_for_cap(self, cap: float) -> int:
        return max(4, round(cap / self.cap_per_px))


def layout(text: str, fonts: Fonts, cap: float, case: str, sc_ratio: float, track: float):
    """-> list of (x, chars, font) and total width; track is in cap units"""
    items, x = [], 0.0
    for chars, sc in _runs(text, case, sc_ratio):
        f = fonts.get(fonts.size_for_cap(cap * sc))
        for i, ch in enumerate(chars):
            items.append((x, ch, f))
            # advance with the font's own kerning between neighbours of the same run
            nxt = chars[i + 1] if i + 1 < len(chars) else ""
            adv = f.getlength(ch + nxt) - f.getlength(nxt) if nxt else f.getlength(ch)
            x += adv + track * cap
    width = x - track * cap if items else 0
    return items, width


def calibrate_caps(en_lines: list[str], style: Style, fonts: Fonts, case: str) -> None:
    """the measured line top is the top of the tallest glyph (ascenders, accents...): convert it to the
    cap height of OUR font by measuring the English line with it. A line with only x-height letters
    ("armies.") cannot tell its cap height: it takes the one of the other lines."""
    import re
    f = fonts.get(200)
    caph = fonts.cap_per_px * 200
    short = []
    for t, L in zip(en_lines, style.lines):
        shown = "".join(c for c, _ in _runs(t, case, 1.0))
        if not shown.strip():
            continue
        if not re.search(r"[A-ZЀ-Яbdfhkl0-9!?]", shown):
            short.append(L)
            continue
        ink = -f.getbbox(shown, anchor="ls")[1]
        if ink > 0:
            L.top = int(round(L.baseline - L.cap * caph / ink))
    tall = [L.cap for L in style.lines if L not in short]
    if tall:
        for L in short:
            L.top = L.baseline - int(round(float(np.median(tall))))


def measure_track(en_lines: list[str], style: Style, fonts: Fonts, case: str) -> tuple[float, float]:
    """(letter spacing in cap units, horizontal scale) that make the English text as wide as the original"""
    ratios, tracks = [], []
    for t, L in zip(en_lines, style.lines):
        n = len(t)
        if n < 4:
            continue
        _, w0 = layout(t, fonts, L.cap, case, style.sc_ratio, 0.0)
        ratios.append((L.x1 - L.x0) / max(1.0, w0))
        tracks.append(((L.x1 - L.x0) - w0) / max(1, n - 1) / L.cap)
    if not ratios:
        return 0.0, 1.0
    r = float(np.median(ratios))
    if r < 1.0:  # our font is wider: squeeze (a little negative tracking is fine for caps)
        return 0.0, max(0.85, r)
    return float(np.clip(np.median(tracks), 0.0, 0.6 if case != "asis" else 0.12)), 1.0


def measure_sc_ratio(img: Image.Image, style: Style) -> float:
    """small-caps: height of the short letters relative to the initials (mode of column heights)"""
    a = np.asarray(img.convert("RGBA"))[..., 3] > 200
    L = style.lines[0]
    sub = a[L.top - 2:L.baseline + 1, L.x0:L.x1]
    tops = []
    for col in sub.T:
        idx = np.where(col)[0]
        if len(idx):
            tops.append(L.baseline - (L.top - 2 + idx.min()))
    if not tops:
        return 0.78
    tops = np.array(tops) / L.cap
    short = tops[(tops > 0.5) & (tops < 0.92)]
    return float(np.median(short)) if len(short) > 10 else 0.78


# ---------------------------------------------------------------- rendering

def _geometry(size, n, style, margin):
    W, H = size
    src = style.lines
    if n == len(src):
        return [(L.baseline, L.cap, L.x0, L.x1) for L in src]
    cap = min(L.cap for L in src)  # re-flow around the original vertical centre
    pitch = (src[1].baseline - src[0].baseline) if len(src) > 1 else cap * 1.45
    if n > len(src):
        scale = min(1.0, (H - 2 * margin) / (pitch * (n - 1) + cap * 1.3))
        cap, pitch = cap * scale, pitch * scale
    mid = (src[0].top + src[-1].baseline) / 2
    first = mid - (pitch * (n - 1) + cap) / 2 + cap
    x0, x1 = min(L.x0 for L in src), max(L.x1 for L in src)
    return [(first + i * pitch, cap, x0, x1) for i in range(n)]


def text_mask(size: tuple, lines: list[str], style: Style, fonts: Fonts, *, case: str = "asis",
              max_width: int | None = None, margin: int = 4, weight: int = 0, fit: bool = True):
    """-> (float mask HxW, spans [(top, base, cap)])"""
    W, H = size
    limit = max_width or (W - 2 * margin)
    mask = Image.new("L", (W * SS, H * SS), 0)
    spans = []
    anchors = style.extra.get("anchors") or []  # per line, e.g. a left-aligned epithet over a centred name
    for i, (text, (base, cap, gx0, gx1)) in enumerate(zip(lines, _geometry(size, len(lines), style, margin))):
        anchor = anchors[i] if i < len(anchors) else style.anchor
        track = style.track
        items, w = layout(text, fonts, cap, case, style.sc_ratio, track)
        sx = style.extra.get("sx", 1.0)
        if fit and w * sx > limit:  # tighten tracking, then squeeze horizontally (to 85%), then shrink
            if track > 0:
                track = max(0.0, track - (w * sx - limit) / sx / max(1, len(text) - 1) / cap)
                items, w = layout(text, fonts, cap, case, style.sc_ratio, track)
            if w * sx > limit:
                sx = max(min(sx, style.extra.get("min_sx", 0.85)), limit / w)  # condensed banners go lower
            if w * sx > limit:
                cap *= limit / (w * sx)
                items, w = layout(text, fonts, cap, case, style.sc_ratio, track)
        w_eff = w * sx
        if anchor == "left":
            x = gx0
        elif anchor == "right":
            x = gx1 - w_eff
        else:
            x = (gx0 + gx1) / 2 - w_eff / 2
        if fit:
            x = min(max(x, margin), W - margin - w_eff)
        pad = int(cap * 1.2) + 2
        tmp = Image.new("L", (int((w + 2 * pad) * SS), int(3 * pad * SS)), 0)
        td = ImageDraw.Draw(tmp)
        for ix, ch, f in items:
            td.text(((ix + pad) * SS, 2 * pad * SS), ch, font=fonts.get(f.size * SS), fill=255, anchor="ls")
        if sx < 1.0:
            tmp = tmp.resize((max(1, int(tmp.width * sx)), tmp.height), Image.LANCZOS)
        mask.paste(255, (int(round((x - pad * sx) * SS)), int(round((base - 2 * pad) * SS))), tmp)
        spans.append((base - cap, base, cap))
    if weight > 0:
        mask = rank_filter(mask, 2 * weight + 1, np.maximum)
    elif weight < 0:
        mask = rank_filter(mask, -2 * weight + 1, np.minimum)
    mask = mask.resize((W, H), Image.BOX)
    return np.asarray(mask).astype(np.float32) / 255, spans


def _shift(a: np.ndarray, dx: int, dy: int) -> np.ndarray:
    out = np.zeros_like(a)
    H, W = a.shape
    ys, yd = (slice(0, H - dy), slice(dy, H)) if dy >= 0 else (slice(-dy, H), slice(0, H + dy))
    xs, xd = (slice(0, W - dx), slice(dx, W)) if dx >= 0 else (slice(-dx, W), slice(0, W + dx))
    out[yd, xd] = a[ys, xs]
    return out


def composite(m: np.ndarray, spans, style: Style) -> Image.Image:
    H, W = m.shape
    fill_rows = np.zeros((H, 3), np.float32)
    for y in range(H):  # gradient: every row follows the nearest line
        top, base, cap = min(spans, key=lambda sp: abs(y + 0.5 - (sp[0] + sp[1]) / 2))
        t = np.clip((y + 0.5 - top) / cap, 0, 0.999)
        fill_rows[y] = style.grad[int(t * len(style.grad))]
    ga = np.zeros_like(m)
    comps = style.extra.get("glows") or []
    if style.glow_alpha > 0.01 and comps:
        mi = Image.fromarray((m * 255).astype(np.uint8))
        acc = np.zeros_like(m)
        for r, g in comps:
            acc += np.asarray(mi.filter(ImageFilter.GaussianBlur(r))).astype(np.float32) / 255 * g
        dx, dy = style.shadow
        if dx or dy:  # shift without wrapping around the edges
            acc = _shift(acc, int(round(dx)), int(round(dy)))
        ga = np.clip(acc, 0, style.glow_alpha)
    a_un = m + ga * (1 - m)
    fill_px = np.broadcast_to(fill_rows[:, None, :], (H, W, 3))
    edge = style.extra.get("edge")
    if edge is not None:  # rim of the strokes in the edge colour, fading into the core over ~1.5 px
        mi = Image.fromarray((m * 255).astype(np.uint8))
        core = np.asarray(mi.filter(ImageFilter.MinFilter(3)).filter(ImageFilter.GaussianBlur(0.8))).astype(np.float32) / 255
        t = np.clip(1 - core, 0, 1)[..., None]
        fill_px = fill_px * (1 - t) + np.array(edge, np.float32)[None, None] * t
    col = fill_px * m[..., None] + np.array(style.glow, np.float32)[None, None] * (ga * (1 - m))[..., None]
    rgb = np.where(a_un[..., None] > 1e-4, col / np.maximum(a_un[..., None], 1e-6), 0)
    out = np.dstack([rgb, a_un * style.extra.get("amax", 1.0) * 255])
    return Image.fromarray(np.clip(out, 0, 255).astype(np.uint8), "RGBA")


def render(size, lines, style, fonts, *, case="asis", max_width=None, margin=4, weight=0):
    m, spans = text_mask(size, lines, style, fonts, case=case, max_width=max_width, margin=margin, weight=weight)
    return composite(m, spans, style)


def measure_weight(orig: Image.Image, en_lines, style, fonts, case) -> int:
    """stroke growth (in supersampled px) that makes our English as heavy as the original:
    compares the total opacity of the fill + glow"""
    if len(en_lines) != len(style.lines):
        return 0
    thr = 0.8 * style.extra.get("amax", 1.0) * 255
    target = float((np.asarray(orig)[..., 3] > thr).sum())
    best = (1e18, 0)
    for w in range(-4, 7):
        m, spans = text_mask(orig.size, en_lines, style, fonts, case=case, weight=w, fit=False)
        got = float((np.asarray(composite(m, spans, style))[..., 3] > thr).sum())
        e = abs(got - target)
        if e < best[0]:
            best = (e, w)
        elif got > target:
            break
    return best[1]


def redraw(orig: Image.Image, en: str, uk: str, font_path: str, *, case: str = "asis",
           max_width: int | None = None, sc_ratio: float | None = None,
           anchor: str | None = None, weight: int | None = None, flat: bool = False,
           anchors: list[str] | None = None, min_sx: float | None = None) -> tuple[Image.Image, Style]:
    en_lines = en.split("\n")
    st = analyze(orig, n_lines=len(en_lines))
    if anchor:
        st.anchor = anchor
    if anchors:
        st.extra["anchors"] = anchors
    if min_sx:
        st.extra["min_sx"] = min_sx
    if flat:  # one fill colour instead of the measured vertical gradient
        st.grad[:] = np.median(st.grad, axis=0)
    fonts = Fonts(font_path)
    if case == "smallcaps":
        st.sc_ratio = sc_ratio or measure_sc_ratio(orig, st)
    calibrate_caps(en_lines, st, fonts, case)
    st.track, st.extra["sx"] = measure_track(en_lines, st, fonts, case)
    st.extra["weight"] = measure_weight(orig, en_lines, st, fonts, case) if weight is None else weight
    return render(orig.size, uk.split("\n"), st, fonts, case=case, max_width=max_width,
                  weight=st.extra["weight"]), st
