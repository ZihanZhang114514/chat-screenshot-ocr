"""Layout detection for dark-theme WeChat long screenshots.

The screenshots used to build this module are 1080 x ~20000 px phone captures
with a custom wallpaper that contains huge grey text.  Only the geometry of
chat bubbles / quote boxes / time pills / image messages is detected here;
no OCR is performed.

All coordinates are absolute pixels of the original screenshot.

Usage:
    import numpy as np
    from layout import THEME, detect_bubbles, detect_times, find_image_regions
    arr = np.asarray(Image.open(path).convert("RGB"))
    rects = detect_bubbles(arr, THEME)
"""
from collections import namedtuple

import numpy as np

# ---------------------------------------------------------------------------
# Theme / geometry defaults (dark-mode WeChat, 1080 px wide).
# Adjust these if the capture uses a light theme or another scale.
# ---------------------------------------------------------------------------
THEME = {
    # bubble fill grey (incoming bubbles, quote boxes).  Semi-transparent
    # quote boxes over a bright wallpaper can be a bit darker (31..41).
    "gray_lo": 22, "gray_hi": 72, "gray_sat": 8,
    # outgoing green bubble fill, measured from the screenshots
    "green": (62, 181, 117), "green_tol": 32, "green_class_tol": 45,
    # x band that can contain bubbles (avatars live outside of it)
    "x0": 122, "x1": 940,
    # timestamp pills: small grey rounded boxes centred near x=540
    "time_x0": 420, "time_x1": 660, "time_center": 540,
}


# ---------------------------------------------------------------------------
# mask helpers
# ---------------------------------------------------------------------------
def _channels(arr):
    r = arr[:, :, 0].astype(np.int16)
    g = arr[:, :, 1].astype(np.int16)
    b = arr[:, :, 2].astype(np.int16)
    return r, g, b


def build_mask(arr, theme=THEME, k=5):
    """Return the eroded mask of bubble fill pixels.

    Why erosion (box of all-True pixels): the huge wallpaper glyphs are bright
    grey (value ~102) and their anti-aliased outlines pass through the bubble
    grey range (22..72).  Those outlines are only a few px thick and would
    otherwise be detected as thousands of fake bubble edges.  Requiring a
    (2k+1)^2 window to be entirely fill removes them while keeping real
    bubbles (which are >= 44 px tall).
    """
    r, g, b = _channels(arr)
    mx = np.maximum(np.maximum(r, g), b)
    mn = np.minimum(np.minimum(r, g), b)
    gray = (mx - mn) <= theme["gray_sat"]
    m_gray = gray & (r >= theme["gray_lo"]) & (r <= theme["gray_hi"])
    gr, gg, gb = theme["green"]
    tol = theme["green_tol"]
    m_green = (np.abs(r - gr) <= tol) & (np.abs(g - gg) <= tol) & (np.abs(b - gb) <= tol)
    m = m_gray | m_green
    ii = np.zeros((m.shape[0] + 1, m.shape[1] + 1), dtype=np.int32)
    ii[1:, 1:] = m.astype(np.int32).cumsum(0).cumsum(1)
    h, w = m.shape
    s = (ii[2 * k + 1:, 2 * k + 1:] - ii[:-2 * k - 1, 2 * k + 1:]
         - ii[2 * k + 1:, :-2 * k - 1] + ii[:-2 * k - 1, :-2 * k - 1])
    eroded = s == (2 * k + 1) ** 2
    out = np.zeros_like(m)
    out[k:h - k, k:w - k] = eroded
    return out


class _UF:
    def __init__(self):
        self.p = []

    def add(self):
        self.p.append(len(self.p))
        return len(self.p) - 1

    def find(self, x):
        p = self.p
        while p[x] != x:
            p[x] = p[p[x]]
            x = p[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[rb] = ra


def _runs_of_true(col, minlen=1):
    """y-runs (start, end) of True values in a 1-D bool array, end-exclusive."""
    d = np.diff(np.concatenate(([0], col.astype(np.int8), [0])))
    starts = np.where(d == 1)[0]
    ends = np.where(d == -1)[0]
    return [(int(s), int(e)) for s, e in zip(starts, ends) if e - s >= minlen]


# ---------------------------------------------------------------------------
# bubbles (and quote boxes)
# ---------------------------------------------------------------------------
def _split_by_inner_gap(raw_mask, rect, min_w=50, gap_min=24, low_frac=0.05):
    """Split a rectangle where a full-height background gap divides it.

    A floating UI pill on the same row (e.g. a "1 new messages" capsule) has
    the same height as a bubble; its vertical bars get clustered together with
    the bubble bars and merge both into one wide rectangle.  Inside a real
    bubble every column is mostly fill or text pixels; in the gap between the
    bubble and the pill the raw fill coverage is ~0.  Split at such inner gaps.
    """
    x0, x1, y0, y1 = rect
    frac = raw_mask[y0:y1 + 1, x0:x1 + 1].mean(axis=0)
    w = len(frac)
    if w <= 2 * min_w:
        return [rect]
    low = frac < low_frac
    d = np.diff(np.concatenate(([0], low.astype(np.int8), [0])))
    starts = np.where(d == 1)[0]
    ends = np.where(d == -1)[0]
    cuts = []
    for s, e in zip(starts, ends):
        if e - s >= gap_min and s > 5 and e < w - 6:
            cuts.append((int(s), int(e)))
    if not cuts:
        return [rect]
    segs = []
    cur = 0
    for s, e in cuts:
        if s - cur >= min_w:
            segs.append([x0 + cur, x0 + s - 1, y0, y1])
        cur = e
    if w - cur >= min_w:
        segs.append([x0 + cur, x1, y0, y1])
    return segs if segs else [rect]


def detect_bubbles(arr, theme=THEME, debug_bars=None):
    """Detect chat bubbles / quote boxes as [x0, x1, y0, y1] rectangles.

    Method: build a mask of fill pixels, take vertical runs per column
    (length >= 24), union runs across adjacent columns with similar length,
    keep tall narrow components ("vertical bars" = left/right bubble edges),
    cluster bars with equal vertical extent and take the extreme x positions.

    Two non-obvious details learned the hard way:
      * Do NOT union a long bar with a short one (e.g. the bubble's top
        padding band): use both overlap AND length-similarity tests.
      * False rectangles appear inside multi-line bubbles (gaps between text
        lines).  Drop any rect >= 55 % covered by a larger rect.
    """
    mask = build_mask(arr, theme)
    raw_mask = build_mask(arr, theme, k=0)
    X0, X1 = theme["x0"], theme["x1"]
    uf = _UF()
    meta = []
    prev = []
    for x in range(X0, X1):
        runs = []
        d = np.diff(np.concatenate(([0], mask[:, x].astype(np.int8), [0])))
        starts = np.where(d == 1)[0]
        ends = np.where(d == -1)[0]
        for s, e in zip(starts, ends):
            if e - s >= 24:
                runs.append((int(s), int(e)))
        cur = []
        for y0, y1 in runs:
            rid = uf.add()
            meta.append((x, y0, y1))
            cur.append((rid, y0, y1))
            for pid, py0, py1 in prev:
                ov = min(y1, py1) - max(y0, py0)
                l1, l2 = y1 - y0, py1 - py0
                if ov >= 0.55 * min(l1, l2) and abs(l1 - l2) <= max(10, 0.25 * max(l1, l2)):
                    uf.union(rid, pid)
        prev = cur
    groups = {}
    for i, (x, y0, y1) in enumerate(meta):
        r = uf.find(i)
        g = groups.get(r)
        if g is None:
            groups[r] = [x, x, y0, y1]
        else:
            g[0] = min(g[0], x); g[1] = max(g[1], x)
            g[2] = min(g[2], y0); g[3] = max(g[3], y1)
    bars = []
    for g in groups.values():
        x0, x1, y0, y1 = g
        w = x1 - x0 + 1
        h = y1 - y0 + 1
        if h >= 26 and w <= 120 and h >= 1.2 * w:
            bars.append((x0, x1, y0, y1))
    if debug_bars is not None:
        debug_bars.extend(bars)
    bars.sort(key=lambda b: (b[2], b[0]))
    n = len(bars)
    used = [False] * n
    rects = []
    for i in range(n):
        if used[i]:
            continue
        b = bars[i]
        members = [b]
        used[i] = True
        for j in range(i + 1, n):
            if used[j]:
                continue
            c = bars[j]
            if c[2] > b[2] + 8:
                break
            if abs(c[2] - b[2]) <= 8 and abs(c[3] - b[3]) <= 8:
                members.append(c)
                used[j] = True
        x0 = min(m[0] for m in members)
        x1 = max(m[1] for m in members)
        y0 = min(m[2] for m in members)
        y1 = max(m[3] for m in members)
        if y1 - y0 + 1 >= 44 and x1 - x0 + 1 >= 50:
            rects.append([int(x0), int(x1), int(y0), int(y1)])
    rects.sort(key=lambda r: (r[2], r[0]))
    dedup = []
    for r in rects:
        if dedup and abs(r[0] - dedup[-1][0]) < 15 and abs(r[1] - dedup[-1][1]) < 15 and abs(r[2] - dedup[-1][2]) < 12:
            continue
        dedup.append(r)

    def area(r):
        return (r[1] - r[0] + 1) * (r[3] - r[2] + 1)

    def inter(a, b):
        w = min(a[1], b[1]) - max(a[0], b[0]) + 1
        h = min(a[3], b[3]) - max(a[2], b[2]) + 1
        return max(0, w) * max(0, h)

    keep = []
    for r in sorted(dedup, key=area, reverse=True):
        if any(inter(r, k) >= 0.55 * area(r) for k in keep):
            continue
        keep.append(r)
    # split rectangles that accidentally merged a same-row UI pill / second box
    split = []
    for r in keep:
        split.extend(_split_by_inner_gap(raw_mask, r))
    split.sort(key=lambda r: (r[2], r[0]))
    return split


# ---------------------------------------------------------------------------
# timestamp pills
# ---------------------------------------------------------------------------
def detect_times(arr, theme=THEME):
    """Detect small centred time pills as [x0, x1, y0, y1].

    Time pills are only ~50 px tall, so the heavy erosion used for bubbles
    leaves only 1-2 px wide bars and the bar pairing above fails.  Detect them
    separately with a light erosion (k=2), a narrow x window around the centre
    and a bbox-size filter.
    """
    mask = build_mask(arr, theme, k=2)
    X0, X1 = theme["time_x0"], theme["time_x1"]
    sub = mask[:, X0:X1]
    uf = _UF()
    meta = []
    prev = []
    for x in range(X1 - X0):
        runs = _runs_of_true(sub[:, x], 5)
        cur = []
        for y0, y1 in runs:
            rid = uf.add(); meta.append((x, y0, y1)); cur.append((rid, y0, y1))
            for pid, py0, py1 in prev:
                if min(y1, py1) - max(y0, py0) > 0:
                    uf.union(rid, pid)
        prev = cur
    groups = {}
    for i, (x, y0, y1) in enumerate(meta):
        r = uf.find(i); g = groups.get(r)
        if g is None:
            groups[r] = [x, x, y0, y1]
        else:
            g[0] = min(g[0], x); g[1] = max(g[1], x)
            g[2] = min(g[2], y0); g[3] = max(g[3], y1)
    out = []
    cxw = theme["time_center"]
    for g in groups.values():
        x0, x1, y0, y1 = g
        w = x1 - x0 + 1; h = y1 - y0 + 1
        cx = (x0 + x1) / 2 + X0
        if 70 <= w <= 130 and 28 <= h <= 80 and abs(cx - cxw) <= 35:
            fill = mask[y0:y1 + 1, x0 + X0:x1 + X0 + 1]
            if fill.mean() > 0.25:
                out.append([int(x0 + X0), int(x1 + X0), int(y0), int(y1)])
    out.sort(key=lambda r: r[2])
    return out


# ---------------------------------------------------------------------------
# image / video messages
# ---------------------------------------------------------------------------
def is_green(arr, rect, theme=THEME):
    """Fraction of outgoing-green fill inside a rect (used for speaker side)."""
    x0, x1, y0, y1 = rect
    a = arr[y0:y1 + 1, x0:x1 + 1].astype(np.int16)
    r, g, b = a[:, :, 0], a[:, :, 1], a[:, :, 2]
    tol = theme["green_class_tol"]
    gr, gg, gb = theme["green"]
    frac = ((np.abs(r - gr) <= tol) & (np.abs(g - gg) <= tol) & (np.abs(b - gb) <= tol)).mean()
    return float(frac)


def find_image_regions(arr, bubbles, times, theme=THEME):
    """Find non-text message regions (photos / videos / stickers).

    Rows not covered by a detected bubble/time pill are scanned for "content"
    pixels (saturated colour or bright pixels).  For each band the dense column
    run is found; the speaker is chosen from the band's horizontal centre
    (right side -> outgoing).  UI bars at the very bottom are ignored.
    Returns a list of dicts: {"rect": [x0, x1, y0, y1], "speaker": ...}.
    """
    H = arr.shape[0]
    sub = arr[:, 130:930].astype(np.int16)
    r, g, b = sub[:, :, 0], sub[:, :, 1], sub[:, :, 2]
    mx = np.maximum(np.maximum(r, g), b)
    mn = np.minimum(np.minimum(r, g), b)
    sat = mx - mn
    content = ((sat > 30) | (mx > 140) | ((mx >= 18) & (mx <= 78) & (sat < 20)))
    covered = np.zeros(H, bool)
    for (x0, x1, y0, y1) in list(bubbles) + list(times):
        covered[max(0, y0 - 14):y1 + 15] = True
    cnt = content.sum(1)
    # Image rows are dense (most columns are content); the gap between two
    # stacked images only contains background wallpaper (~20 content columns).
    row_min = theme.get("image_row_min", 60)
    ys = np.where((cnt > row_min) & (~covered))[0]
    segs = []
    if len(ys):
        s = p = ys[0]
        for y in ys[1:]:
            if y - p > 20:
                if p - s >= 80:
                    segs.append((int(s), int(p)))
                s = y
            p = y
        if p - s >= 80:
            segs.append((int(s), int(p)))
    # A band can be split by a small spurious bubble detected inside an image
    # (e.g. a few grey text pixels read as a tiny bubble).  Merge neighbouring
    # content bands when the rows between them are covered by such a bubble
    # and the gap is small; two genuinely separate images have an uncovered
    # background gap and stay separate.
    merged = []
    for (s, e) in segs:
        if merged:
            ps, pe = merged[-1]
            gap = s - pe - 1
            if 0 < gap <= 120 and covered[pe + 1:s].mean() >= 0.8:
                merged[-1] = (ps, e)
                continue
        merged.append((s, e))
    segs = merged
    out = []
    for (y0, y1) in segs:
        h = y1 - y0 + 1
        band = content[y0:y1 + 1]
        colcnt = band.sum(0)
        good = colcnt > 0.3 * h
        best = (0, -1, -1)
        s = None; gap = 0; e = -1
        for i, v in enumerate(good):
            if v:
                if s is None:
                    s = i
                gap = 0; e = i
            elif s is not None:
                gap += 1
                if gap > 8:
                    if e - s + 1 > best[0]:
                        best = (e - s + 1, s, e)
                    s = None
        if s is not None and e - s + 1 > best[0]:
            best = (e - s + 1, s, e)
        if best[0] <= 0:
            continue
        dx0, dx1 = best[1] + 130, best[2] + 130
        w = dx1 - dx0 + 1
        if w < 80:
            continue
        if y1 > H - 250 and w / max(h, 1) > 3:
            continue  # bottom input bar
        speaker = "outgoing" if (dx0 + dx1) / 2 > 540 else "incoming"
        out.append({"rect": [dx0, dx1, y0, y1], "speaker": speaker})
    return out
