#!/usr/bin/env python
"""End-to-end: long chat screenshots -> merged Markdown + JSON transcript.

Stages (can be run separately with --stages):
    detect    geometry only: bubbles, quote boxes, time pills, image regions
    ocr       RapidOCR over every crop (cached in <work-dir>/raw.json)
    assemble  quote/translation/system handling, overlap dedupe, timestamps,
              Markdown + JSON output (+ validation report)

Typical:
    python chat_pipeline.py --img-dir "D:\\chat_shots" --out-dir "D:\\chat_shots" ^
        --contact 张子奥 --alias "AAA电控张师傅=我"

Install RapidOCR first (see install_rapidocr.ps1) or pass --libs <dir>.
"""
import argparse
import glob
import json
import os
import re
import sys
import time

import numpy as np
from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import layout
import ocr_lines
import assemble

Image.MAX_IMAGE_PIXELS = None  # screenshots can be 1080 x 20000+ px


def parse_args():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--img-dir", required=True)
    ap.add_argument("--out-dir", default=None, help="default: same as --img-dir")
    ap.add_argument("--work-dir", default=None, help="default: <out-dir>/.chat_ocr_work")
    ap.add_argument("--contact", required=True, help="name of the other person (incoming / left bubbles)")
    ap.add_argument("--me", default="我", help="canonical name of the phone owner (default: 我)")
    ap.add_argument("--alias", action="append", default=[],
                    help="extra quote-label mapping, e.g. the owner's WeChat nickname: 'AAA电控张师傅=我'")
    ap.add_argument("--date", default=None, help="base date YYYY-MM-DD (default: from first filename, else today)")
    ap.add_argument("--libs", default=None, help="directory containing rapidocr_onnxruntime (pip --target)")
    ap.add_argument("--stages", default="detect,ocr,assemble")
    ap.add_argument("--force", action="store_true", help="recompute OCR cache")
    ap.add_argument("--debug", action="store_true", help="write overlay PNGs to work-dir")
    ap.add_argument("--pattern", default="*.jpg,*.jpeg,*.png")
    return ap.parse_args()


def list_images(img_dir, pattern):
    pats = [p.strip() for p in pattern.split(",") if p.strip()]
    files = []
    for p in pats:
        files += glob.glob(os.path.join(img_dir, p))
    # filename timestamp order; screenshot names are ISO-like so lexical sort works
    return sorted(os.path.basename(f) for f in files)


def run_detect(files, img_dir, work_dir, theme, debug):
    out = {}
    for name in files:
        im = Image.open(os.path.join(img_dir, name)).convert("RGB")
        arr = np.asarray(im)
        bubbles = layout.detect_bubbles(arr, theme)
        times = layout.detect_times(arr, theme)
        images = layout.find_image_regions(arr, bubbles, times, theme)
        out[name] = {"bubbles": bubbles, "times": times, "images": images}
        print("detect", name, len(bubbles), "bubbles,", len(times), "times,", len(images), "images", flush=True)
        if debug:
            dbg = im.copy()
            d = ImageDraw.Draw(dbg)
            for (x0, x1, y0, y1) in bubbles:
                d.rectangle([x0 - 6, y0 - 6, x1 + 6, y1 + 6], outline=(255, 0, 0), width=3)
            for (x0, x1, y0, y1) in times:
                d.rectangle([x0 - 4, y0 - 4, x1 + 4, y1 + 4], outline=(0, 255, 255), width=3)
            for it in images:
                x0, x1, y0, y1 = it["rect"]
                d.rectangle([x0, y0, x1, y1], outline=(0, 255, 0), width=3)
            dbg.save(os.path.join(work_dir, "debug_" + os.path.splitext(name)[0] + ".png"))
    json.dump(out, open(os.path.join(work_dir, "layout.json"), "w", encoding="utf-8"), ensure_ascii=False)
    return out


CACHE_VERSION = 2  # bump when layout/image-detection logic changes


def _file_sig(path):
    st = os.stat(path)
    return {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "v": CACHE_VERSION}


def run_ocr(files, img_dir, work_dir, layout_data, theme, force):
    raw_path = os.path.join(work_dir, "raw.json")
    meta_path = os.path.join(work_dir, "cache_meta.json")
    raw = {}
    cache_meta = {}
    if os.path.exists(raw_path) and not force:
        raw = json.load(open(raw_path, encoding="utf-8"))
    if os.path.exists(meta_path):
        try:
            cache_meta = json.load(open(meta_path, encoding="utf-8"))
        except Exception:
            cache_meta = {}
    for name in files:
        sig = _file_sig(os.path.join(img_dir, name))
        if name in raw and not force and cache_meta.get(name) == sig:
            print("ocr   ", name, "cached", flush=True)
            continue
        t0 = time.time()
        im = Image.open(os.path.join(img_dir, name)).convert("RGB")
        W, H = im.size
        arr = np.asarray(im)
        items = []
        ld = layout_data[name]
        for rect in ld["bubbles"]:
            x0, x1, y0, y1 = rect
            if y0 > H - 235:
                continue  # bottom input bar
            box = (max(0, x0 - 8), max(0, y0 - 8), min(W, x1 + 9), min(H, y1 + 9))
            lines, rawlines = ocr_lines.ocr_lines(im, box)
            text = "\n".join(l for l in lines if l.strip())
            if not text.strip():
                continue
            green = layout.is_green(arr, rect, theme) > 0.2
            items.append({"kind": "bubble", "rect": rect, "text": text, "lines": lines,
                          "raw": rawlines, "green": green})
        for rect in ld["times"]:
            x0, x1, y0, y1 = rect
            box = (max(0, x0 - 4), max(0, y0 - 4), min(W, x1 + 5), min(H, y1 + 5))
            res = ocr_lines.plain_ocr(im, box)
            t = "".join(r[2].strip() for r in res)
            if t:
                items.append({"kind": "time", "rect": rect, "text": t})
        # Image regions are detected AFTER OCR so that an empty spurious "bubble"
        # inside a screenshot (dark UI panel) does not cover the image and hide it.
        bubble_rects = [it["rect"] for it in items if it["kind"] == "bubble"]
        time_rects = [it["rect"] for it in items if it["kind"] == "time"]
        for it in layout.find_image_regions(arr, bubble_rects, time_rects, theme):
            x0, x1, y0, y1 = it["rect"]
            w, h = x1 - x0 + 1, y1 - y0 + 1
            dur = ""
            cw, ch = min(170, w), min(75, h)
            res = ocr_lines.plain_ocr(im, (x1 - cw, y1 - ch, x1 + 1, y1 + 1))
            m = re.search(r"(\d{1,2}[:：]\d{2})", " ".join(r[2] for r in res))
            if m:
                dur = m.group(1).replace("：", ":")
            items.append({"kind": "image", "rect": it["rect"], "speaker": it["speaker"], "duration": dur})
        items.sort(key=lambda d: (d["rect"][2], d["rect"][0]))
        raw[name] = items
        cache_meta[name] = sig
        json.dump(raw, open(raw_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        json.dump(cache_meta, open(meta_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print("ocr   ", name, len(items), "items in %.1fs" % (time.time() - t0), flush=True)
    return raw


def main():
    args = parse_args()
    if args.libs:
        sys.path.insert(0, os.path.abspath(args.libs))
    out_dir = args.out_dir or args.img_dir
    work_dir = args.work_dir or os.path.join(out_dir, ".chat_ocr_work")
    os.makedirs(work_dir, exist_ok=True)
    stages = [s.strip() for s in args.stages.split(",") if s.strip()]
    files = list_images(args.img_dir, args.pattern)
    if not files:
        raise SystemExit("no images found in " + args.img_dir)

    aliases = {}
    for item in args.alias:
        if "=" not in item:
            raise SystemExit("bad --alias (expected raw=canonical): " + item)
        k, v = item.split("=", 1)
        aliases[k.strip()] = v.strip()
    labels = {args.contact: args.contact, args.me: args.me}
    labels.update(aliases)
    # Labels that can actually appear in a quote box: contact name + explicit
    # aliases (usually the phone owner's WeChat nickname).  Never the generic
    # canonical name "我": ordinary messages starting with 我 would otherwise
    # be mistaken for quote boxes.
    quote_keys = tuple(sorted({args.contact, *aliases.keys()}, key=len, reverse=True))
    cfg = {
        "contact": args.contact,
        "me": args.me,
        "aliases": aliases,
        "labels": labels,
        "quote_keys": quote_keys,
    }
    theme = dict(layout.THEME)

    layout_path = os.path.join(work_dir, "layout.json")
    layout_data = None
    if "detect" in stages:
        layout_data = run_detect(files, args.img_dir, work_dir, theme, args.debug)
    elif "ocr" in stages:
        layout_data = json.load(open(layout_path, encoding="utf-8"))

    raw = None
    if "ocr" in stages:
        raw = run_ocr(files, args.img_dir, work_dir, layout_data, theme, args.force)
    if "assemble" in stages:
        if raw is None:
            raw = json.load(open(os.path.join(work_dir, "raw.json"), encoding="utf-8"))
        files_events = {name: assemble.build_events(raw[name], cfg) for name in files}
        # drop zero-length or unresolved items early
        seq, merge_notes = assemble.merge_events(files_events, files)
        base_date = None
        if args.date:
            y, m, d = [int(x) for x in args.date.split("-")]
            import datetime
            base_date = datetime.date(y, m, d)
        if base_date is None:
            base_date = assemble.date_from_filename(files[0])
        if base_date is None:
            import datetime
            base_date = datetime.date.today()
        messages = assemble.assign_times(seq, base_date)
        meta = {
            "title": "与%s的聊天记录" % args.contact,
            "chat_type": "private",
            "contact": args.contact,
            "me": args.me,
            "date": base_date.isoformat(),
            "source_images": files,
            "image_count": len(files),
            "message_count": len(messages),
            "time_range": [messages[0]["time"], messages[-1]["time"]] if messages else [],
            "ocr_engine": "RapidOCR (PP-OCRv4 ONNX, ch)",
            "quote_aliases": aliases,
            "merge_overlaps": [{"file": n, "overlap_messages": k, "scores": s} for n, k, s in merge_notes],
            "notes": [
                "图片消息以 [图片] / [视频 时长] 占位，未包含图片内部文字",
                "各长截图之间存在重叠，重复消息已去重",
                "时间取自聊天记录中的时间分隔条",
                "OCR 文本可能存在个别识别误差，引号、标点等已尽量规范化",
            ],
        }
        mpath, jpath = assemble.write_outputs(messages, meta, out_dir, args.contact, base_date.isoformat())
        rep = assemble.validate(messages)
        json.dump(rep, open(os.path.join(work_dir, "validation.json"), "w", encoding="utf-8"),
                  ensure_ascii=False, indent=1)
        print("assemble:", len(messages), "messages ->", mpath, "and", jpath)
        print("validate:", json.dumps(rep, ensure_ascii=False))
        print("overlaps:", merge_notes)


if __name__ == "__main__":
    main()
