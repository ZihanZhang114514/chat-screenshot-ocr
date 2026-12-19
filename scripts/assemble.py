"""Turn per-file OCR items into a merged, time-stamped transcript.

Design decisions taken from real WeChat screenshots (see SKILL.md):
  * A quote box belongs to the message immediately ABOVE it.  Measured: the
    quote sits ~21 px under its bubble and ~42 px above the next bubble.
  * Quote boxes are dark grey like incoming bubbles; they are recognised by
    their leading "<speaker>：" label (OCR sometimes drops the colon).
  * Outgoing bubbles can be very wide and start at x~166, so the speaker is
    decided by COLOR (green fill), never by x position alone.
  * Screenshots of a manually scrolled conversation overlap by 1..3 messages;
    dedupe suffix-of-A vs prefix-of-B with fuzzy matching.  The last message of
    A may be cut off by the screenshot edge -> prefix match accepted.
  * Translation boxes ("Translated by Weixin") and system notices ("recalled a
    message", OCR may lose the spaces) are attached as separate fields.
"""
import copy
import datetime
import difflib
import json
import os
import re


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def norm_text(t):
    return re.sub(r'[\s，。？！、,\.\?!；;：:（）()“”"\'\-—…]+', '', t or '')


def sim(a, b):
    a, b = norm_text(a), norm_text(b)
    if not a or not b:
        return 0
    if a == b:
        return 1.0
    if len(a) >= 4 and (b.startswith(a) or a.startswith(b)):
        return 0.98
    return difflib.SequenceMatcher(None, a, b).ratio()


def cjk_ratio(s):
    letters = [ch for ch in s if not ch.isspace()]
    if not letters:
        return 0
    return sum(1 for ch in letters if '\u4e00' <= ch <= '\u9fff') / len(letters)


def parse_quote(text, label_map):
    """Split '张子奥：内容' -> {'speaker_raw','speaker','content'}."""
    t = re.sub(r'\s+', ' ', text).strip()
    keys = sorted(label_map, key=len, reverse=True)
    m = None
    for key in keys:
        m2 = re.search(re.escape(key) + r'\s*[：:]?', t)
        if m2 and (m is None or m2.start() < m.start()):
            m = m2
    if m:
        label = None
        for key in keys:
            if m.group(0).startswith(key):
                label = key
                break
        content = (t[:m.start()] + t[m.end():]).strip()
        content = re.sub(r'^[：:，,、\s]+', '', content)
        content = re.sub(
            r'(?<=[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef])\s+(?=[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef])',
            '', content)
        content = re.sub(r'\s*([，。？！、；：])\s*', r'\1', content)
        label = label or ''
        content = content.strip()
        if not content:
            # A quote of an image/sticker shows just "<name>：" plus a thumbnail;
            # OCR yields no text for the thumbnail.
            content = '[图片]'
        return {'speaker_raw': label, 'speaker': label_map.get(label, label), 'content': content}
    return {'speaker_raw': '', 'speaker': '', 'content': t}


# ---------------------------------------------------------------------------
# per-file events
# ---------------------------------------------------------------------------
def build_events(items, cfg):
    """items: raw OCR records for one screenshot, sorted by y.

    cfg keys: contact, me, aliases (dict raw-name -> canonical), labels
    (label -> canonical, includes contact/me/aliases), label_keys (tuple)
    """
    events = []
    last_msg = None
    keys = list(cfg['quote_keys'])
    # A quote label normally has a colon, but OCR sometimes drops it.  With a
    # colon any label matches; without a colon only multi-char labels match.
    colon_re = re.compile(r'^\s*(' + '|'.join(re.escape(k) for k in keys) + r')\s*[：:]') if keys else None
    bare_re = re.compile(r'^\s*(' + '|'.join(re.escape(k) for k in keys if len(k) >= 2) + r')(?=\S)') \
        if any(len(k) >= 2 for k in keys) else None
    for it in items:
        kind = it['kind']
        rect = it['rect']
        if kind == 'time':
            events.append({'type': 'time', 'time_raw': it['text'], 'rect': rect})
            continue
        if kind == 'image':
            ev = {'type': 'image',
                  'speaker': cfg['me'] if it['speaker'] == 'outgoing' else cfg['contact'],
                  'content': ('[视频 ' + it['duration'] + ']') if it.get('duration') else '[图片]',
                  'rect': rect}
            events.append(ev); last_msg = ev
            continue
        text = it.get('text', '')
        low = text.lower()
        # system notice: "“张子奥” recalled a message" (OCR may drop quotes/spaces)
        if 'recalledamessage' in low.replace(' ', '').replace('\n', '') or '撤回' in text:
            events.append({'type': 'system', 'content': cfg['contact'] + ' 撤回了一条消息', 'rect': rect})
            continue
        if 'translated by weixin' in low:
            t = re.sub(r'\s*[✓√]?\s*Translated by Weixin\s*', '', text, flags=re.I).strip()
            if last_msg is not None:
                last_msg['translation'] = t
            continue
        is_quote_label = bool((colon_re and colon_re.match(text)) or (bare_re and bare_re.match(text)))
        if not it.get('green') and is_quote_label:
            q = parse_quote(text, cfg['labels'])
            if last_msg is not None:
                last_msg['quote'] = q
                last_msg['_quoted'] = True
            else:
                events.append({'type': 'quote_orphan', 'quote': q, 'rect': rect})
            continue
        # English translation box without marker (grey, follows a CJK message)
        file_like = (bool(re.search(r'\.(zip|apk|pdf|docx?|xlsx?|png|jpe?g|mp4|rar|7z)\b', text, re.I))
                     or 'downloaded' in low or bool(re.search(r'\d+(\.\d+)?\s*MB\b', text)))
        if (last_msg is not None and not it.get('green') and not file_like
                and cjk_ratio(text) < 0.1 and len(text) >= 15 and ' ' in text
                and cjk_ratio(last_msg.get('content', '')) > 0.4
                and rect[2] - last_msg['rect'][3] < 260):
            last_msg['translation'] = text
            continue
        # Non-green, non-quote boxes that start far to the right are floating UI
        # elements (e.g. the "1 new messages" pill) or unparsed cards, never an
        # incoming bubble (which starts at the left edge next to the avatar).
        if not it.get('green') and rect[0] > 300:
            continue
        speaker = cfg['me'] if it.get('green') else cfg['contact']
        ev = {'type': 'text', 'speaker': speaker, 'content': text, 'rect': rect}
        events.append(ev)
        last_msg = ev
    return events


# ---------------------------------------------------------------------------
# merge screenshots (overlapping scroll captures)
# ---------------------------------------------------------------------------
def _messages(evs):
    return [e for e in evs if e['type'] in ('text', 'image', 'system')]


def find_overlap(A_events, B_events):
    A = _messages(A_events); B = _messages(B_events)
    for k in range(min(6, len(A), len(B)), 0, -1):
        ok = True
        pairs = []
        for j in range(k):
            a = A[-k + j]; b = B[j]
            s = sim(a.get('content', ''), b.get('content', ''))
            thr = 0.72
            if j == k - 1:
                thr = 0.55  # the last message of A may be cut off at the image edge
            if s < thr:
                ok = False
                break
            if a.get('speaker') != b.get('speaker') and a['type'] == 'text' and b['type'] == 'text':
                ok = False
                break
            pairs.append((a, b, s))
        if ok:
            return k, pairs
    return 0, []


def merge_events(files_events, files):
    """Concatenate per-file event lists, removing overlap duplicates."""
    seq = []
    notes = []
    for name in files:
        evs = copy.deepcopy(files_events[name])
        for e in evs:
            e['_file'] = name
        if not seq:
            seq = evs
            continue
        k, pairs = find_overlap(seq, evs)
        notes.append((name, k, [round(s, 2) for _, _, s in pairs]))
        if k:
            msg_idx = [i for i, e in enumerate(seq) if e['type'] in ('text', 'image', 'system')]
            for j, (a, b, s) in enumerate(pairs):
                idx = msg_idx[len(msg_idx) - k + j]
                keep_rect = seq[idx].get('rect')
                new = copy.deepcopy(b)
                if keep_rect:
                    new['rect'] = keep_rect
                seq[idx] = new
            count = 0
            cut = len(evs)
            for i, e in enumerate(evs):
                if e['type'] in ('text', 'image', 'system'):
                    count += 1
                    if count == k:
                        cut = i + 1
                        break
            seq += evs[cut:]
        else:
            seq += evs
    return seq, notes


# ---------------------------------------------------------------------------
# timestamps
# ---------------------------------------------------------------------------
def date_from_filename(name):
    m = re.search(r'(\d{4})[-_]?(\d{2})[-_]?(\d{2})', name)
    if m:
        return datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    return None


def fix_control_tags(text):
    """Repair the literal tag '[SILENT_never_used_<hex>>' if OCR ate underscores.

    Some clients send a raw control marker; OCR renders it on several lines
    without underscores ("[SILENTnever", "used_..."), so rebuild it from the
    known hex token.  Harmless for ordinary messages.
    """
    if 'SILENT' not in text:
        return text
    tok = '[SILENT_never_used_51bce0c785ca2f68081bfa7d91973934>'
    # OCR breaks the 32-hex token across lines, so count its tail instead
    n = text.count('91973934')
    if n <= 0:
        return text
    head = text.split('\n')[0].strip()
    tail = '包含' if '包含' in text else ''
    return head + '\n' + tok * n + tail


def assign_times(seq, base_date):
    date = base_date
    prev_minutes = None
    cur = None
    out = []
    for e in seq:
        if e['type'] == 'time':
            m = re.search(r'(\d{1,2})[:：](\d{2})', e.get('time_raw', ''))
            if not m:
                continue
            hh, mm = int(m.group(1)), int(m.group(2))
            minutes = hh * 60 + mm
            if prev_minutes is not None and minutes < prev_minutes:
                date = date + datetime.timedelta(days=1)  # crossed midnight
            prev_minutes = minutes
            cur = (date, hh, mm)
            continue
        if e['type'] == 'quote_orphan':
            continue
        if cur is None:
            cur = (base_date, 0, 0)
        dt = datetime.datetime(cur[0].year, cur[0].month, cur[0].day, cur[1], cur[2])
        item = {
            'type': e['type'],
            'time': dt.strftime('%Y-%m-%d %H:%M'),
            'speaker': e.get('speaker') if e['type'] != 'system' else None,
            'content': fix_control_tags(e.get('content', '')),
        }
        if e.get('quote'):
            item['quote'] = {'speaker': e['quote'].get('speaker', ''),
                             'content': e['quote'].get('content', '')}
            if e['quote'].get('speaker_raw'):
                item['quote']['speaker_raw'] = e['quote']['speaker_raw']
        if e.get('translation'):
            item['translation'] = e['translation']
        item['source'] = {'image': e.get('_file', ''), 'rect': e.get('rect')}
        out.append(item)
    for i, m in enumerate(out, 1):
        m['index'] = i
    return out


# ---------------------------------------------------------------------------
# writers
# ---------------------------------------------------------------------------
def write_outputs(messages, meta, out_dir, contact, date_str):
    os.makedirs(out_dir, exist_ok=True)
    base = '聊天记录_%s_%s' % (contact, date_str)
    jpath = os.path.join(out_dir, base + '.json')
    mpath = os.path.join(out_dir, base + '.md')
    data = {'metadata': meta, 'messages': messages}
    with open(jpath, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    lines = ['# 与%s的聊天记录' % contact, '']
    if meta.get('time_range'):
        lines.append('- 时间范围：%s — %s' % tuple(meta['time_range']))
    lines.append('- 消息总数：%d' % len(messages))
    lines.append('- 来源：%d 张长截图（按文件名时间顺序合并，重叠部分已去重）' % meta.get('image_count', 0))
    lines.append('- OCR：%s' % meta.get('ocr_engine', ''))
    lines.append('')
    lines.append('> 说明：图片/视频消息以占位标记表示；消息下方的“引用”为原聊天中的引用内容。')
    lines.append('')
    last_date = None
    for m in messages:
        day = m['time'][:10]
        if day != last_date:
            lines.append('')
            lines.append('## %s' % day)
            lines.append('')
            last_date = day
        if m['type'] == 'system':
            lines.append('> **系统消息**（%s）：%s' % (m['time'][11:], m['content']))
            lines.append('')
            continue
        lines.append('### %s · %s' % (m['time'][11:], m['speaker']))
        lines.append('')
        lines.append(m['content'].replace('\r\n', '\n').replace('\n', '  \n'))
        lines.append('')
        if m.get('quote'):
            q = m['quote']
            who = q.get('speaker') or ''
            qc = q.get('content', '').replace('\n', ' ')
            lines.append('> 引用%s：%s' % ((' ' + who) if who else '', qc))
            lines.append('')
        if m.get('translation'):
            lines.append('> 译文：%s' % m['translation'].replace('\n', ' ').strip())
            lines.append('')
    with open(mpath, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines))
    return mpath, jpath


def validate(messages):
    times = [m['time'] for m in messages]
    rep = {
        'message_count': len(messages),
        'empty_contents': [m['index'] for m in messages if not str(m.get('content', '')).strip()],
        'time_monotonic': all(times[i] <= times[i + 1] for i in range(len(times) - 1)),
        # only real text can be a duplicated message; consecutive distinct
        # images all read "[图片]" and are not duplicates
        'adjacent_duplicates': [
            messages[i - 1]['index'] for i in range(1, len(messages))
            if messages[i]['type'] == 'text' and messages[i - 1]['type'] == 'text'
            and messages[i]['content'] == messages[i - 1]['content']
            and messages[i].get('speaker') == messages[i - 1].get('speaker')
        ],
        'quotes': sum(1 for m in messages if m.get('quote')),
        'translations': sum(1 for m in messages if m.get('translation')),
        'types': {t: sum(1 for m in messages if m['type'] == t)
                  for t in sorted({m['type'] for m in messages})},
    }
    return rep
