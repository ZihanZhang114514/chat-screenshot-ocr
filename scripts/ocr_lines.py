"""OCR a single chat bubble crop with RapidOCR and rebuild its text lines.

Key trick
---------
RapidOCR's detector sometimes splits one visual text line into two overlapping
boxes (the second box starts inside the first box's last character).  The
recogniser then reads a few pixels of the next line's first glyph at the end of
the first box and appends a stray character ("京", "手", "女", ... after a
comma) or duplicates a line.  Plain OCR therefore produces phantom characters
at line breaks.

Fix implemented here:
  1. run det+rec once on the whole bubble crop;
  2. group boxes into visual lines by y-centre;
  3. within a line, trim each box's right edge to the next box's left edge;
  4. re-run recognition only (use_det=False, use_cls=False, use_rec=True) on
     the trimmed boxes;
  5. concatenate boxes of one line, removing duplicate characters at joins.

The whole-bubble box should be the eroded bubble rectangle expanded by ~8 px.
"""
import numpy as np

_ENGINE = None


def get_engine():
    global _ENGINE
    if _ENGINE is None:
        try:
            from rapidocr_onnxruntime import RapidOCR
        except ImportError as exc:  # pragma: no cover
            raise SystemExit(
                "rapidocr-onnxruntime is not importable. Install it first:\n"
                "  pip install --target <libs-dir> -i https://pypi.org/simple rapidocr-onnxruntime\n"
                "then pass --libs <libs-dir> to chat_pipeline.py"
            ) from exc
        _ENGINE = RapidOCR()
    return _ENGINE


def _rec(arr_bgr):
    """Recognition only on a single-line image (BGR)."""
    r, _ = get_engine()(arr_bgr, use_det=False, use_cls=False, use_rec=True)
    if r:
        return r[0][0], float(r[0][1])
    return "", 0.0


def ocr_lines(im, box):
    """OCR one bubble crop.

    Returns (lines, raw_lines):
      lines     - cleaned visual lines (list[str])
      raw_lines - debug strings before overlap cleanup (list[str])
    """
    ocr = get_engine()
    c = im.crop(box)
    arr = np.asarray(c.convert("RGB"))[:, :, ::-1].copy()  # RGB -> BGR
    res, _ = ocr(arr)
    if not res:
        return [], []
    boxes = []
    for r in res:
        pts = r[0]
        xs = [p[0] for p in pts]; ys = [p[1] for p in pts]
        boxes.append({
            "x0": min(xs), "x1": max(xs), "y0": min(ys), "y1": max(ys),
            "cy": (min(ys) + max(ys)) / 2,
            "text": r[1], "score": float(r[2]),
        })
    boxes.sort(key=lambda b: (b["cy"], b["x0"]))
    lines = []
    for b in boxes:
        if lines and abs(b["cy"] - lines[-1]["cy"]) < 20:
            lines[-1]["boxes"].append(b)
        else:
            lines.append({"cy": b["cy"], "boxes": [b]})
    out_lines = []
    raw_lines = []
    for ln in lines:
        bs = sorted(ln["boxes"], key=lambda b: b["x0"])
        for i in range(len(bs) - 1):
            if bs[i + 1]["x0"] < bs[i]["x1"] - 1:
                bs[i]["x1"] = bs[i + 1]["x0"] - 1
        raw = " ".join(b["text"] for b in bs)
        txt = ""
        for b in bs:
            t = b["text"]; sc = b["score"]
            if b["x1"] - b["x0"] > 8 and b["y1"] - b["y0"] > 8:
                sub = c.crop((int(b["x0"]) + 1, int(b["y0"]), int(b["x1"]) + 1, int(b["y1"]) + 1))
                t2, s2 = _rec(np.asarray(sub)[:, :, ::-1].copy())
                if t2 and s2 >= sc * 0.9 and len(t2) >= 0.5 * len(t):
                    t = t2
            if not txt:
                txt = t
            else:
                k = 0
                for kk in range(min(len(txt), len(t), 4), 0, -1):
                    if txt.endswith(t[:kk]):
                        k = kk
                        break
                txt += t[k:]
        out_lines.append(txt.strip())
        raw_lines.append(raw)
    return out_lines, raw_lines


def plain_ocr(im, box):
    """Plain det+rec on a small crop (used for timestamps / video duration).

    Returns a list of (cy, cx, text, score), sorted top-to-bottom.
    """
    c = im.crop(box)
    arr = np.asarray(c.convert("RGB"))[:, :, ::-1].copy()
    res, _ = get_engine()(arr)
    out = []
    if res:
        for r in res:
            pts = r[0]
            out.append((min(p[1] for p in pts), min(p[0] for p in pts), r[1], float(r[2])))
        out.sort()
    return out
