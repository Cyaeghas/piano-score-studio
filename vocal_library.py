"""Vocal Practice Score Library & GPT Jianpu/Solfège HTML Parser (vocal_library.py).

Provides:
1. Built-in royalty-free public-domain vocal practice sheets (《茉莉花》, 《欢乐颂》)
   so open-source builds and clean releases work out of the box.
2. Parser for interactive Jianpu + Solfège + Jyutping vocal practice HTML sheets
   (containing `const D = [...], clips = [...];`) and `.vocalscore.json` bundles.
3. Optional companion classroom-review HTML parser (extracting per-line coaching cues,
   breath marks, and teacher audio review segments).
4. Dynamic local folder discovery (`<MUSIC_DIR>/声乐练习` or `PIANOSCORE_VOCAL_DIR`)
   without hardcoding personal paths or commercial song data.
"""
from __future__ import annotations

import hashlib
import html as html_lib
import json
import os
import re
from pathlib import Path
from typing import Any


HERE = Path(__file__).resolve().parent


def _extract_js_json_array(text: str, anchor_pattern: str) -> Any | None:
    """Locate a JS variable assignment matching `anchor_pattern` and decode the JSON array/object."""
    m = re.search(anchor_pattern, text)
    if not m:
        return None
    start = text.find('[', m.end() - 1)
    if start < 0:
        return None
    decoder = json.JSONDecoder()
    try:
        obj, _ = decoder.raw_decode(text, start)
        return obj
    except json.JSONDecodeError:
        return None


def _strip_tags(raw: str) -> str:
    return html_lib.unescape(re.sub(r'<[^>]+>', '', raw or '')).strip()


def _normalize_match_title(s: str) -> str:
    s = re.sub(r'\[[^\]]*\]|\([^)]*\)|（[^）]*）', '', s or '')
    s = re.sub(r'^\d+[\s._-]+', '', s)
    s = s.split('·')[0].split(' - ')[0]
    s = re.sub(r'[\s《》「」『』·\-—_]+', '', s)
    return s.lower().strip()


def parse_vocal_html_text(html_text: str, filename: str = '') -> dict[str, Any]:
    """Parse an interactive Jianpu + Solfège vocal practice HTML file into a structured vocal sheet dict."""
    rows_raw = _extract_js_json_array(html_text, r'\b(?:const|let|var)\s+D\s*=\s*\[')
    if not isinstance(rows_raw, list) or not rows_raw:
        raise ValueError('未在 HTML 中找到有效的声乐简谱数据 (const D = [...])')

    clips_raw = _extract_js_json_array(html_text, r'(?:,|;|\b(?:const|let|var))\s*clips\s*=\s*\[')
    clips: list[str] = [str(c) if c else '' for c in clips_raw] if isinstance(clips_raw, list) else []

    # Metadata extraction from HTML header
    h1_m = re.search(r'<h1[^>]*>(.*?)</h1>', html_text, re.S | re.I)
    key_label = ''
    title = ''
    if h1_m:
        h1_inner = h1_m.group(1)
        em_m = re.search(r'<em[^>]*>(.*?)</em>', h1_inner, re.S | re.I)
        if em_m:
            key_label = _strip_tags(em_m.group(1))
            title = _strip_tags(re.sub(r'<em[^>]*>.*?</em>', '', h1_inner, flags=re.S | re.I))
        else:
            title = _strip_tags(h1_inner)

    if not title:
        t_m = re.search(r'<title[^>]*>(.*?)</title>', html_text, re.S | re.I)
        if t_m:
            title = _strip_tags(t_m.group(1)).split('·')[0].strip()
    if not title:
        stem = Path(filename).stem if filename else '未命名声乐谱'
        title = re.sub(r'^\d+\s*', '', stem).split('·')[0].strip() or stem

    tag_m = re.search(r'<div[^>]*class=["\'][^"\']*\btag\b[^"\']*["\'][^>]*>(.*?)</div>', html_text, re.S | re.I)
    tag_text = _strip_tags(tag_m.group(1)) if tag_m else ''

    order_num = 99
    ord_m = re.search(r'(?:/|^\s*)(\d{1,2})\b', tag_text) or re.match(r'^(\d{1,2})\b', Path(filename).name)
    if ord_m:
        order_num = int(ord_m.group(1))

    artist = ''
    if '·' in tag_text:
        artist = tag_text.split('·')[-1].strip()

    note_m = re.search(r'<header[^>]*>.*?<p[^>]*>(.*?)</p>.*?</header>', html_text, re.S | re.I)
    notes = _strip_tags(note_m.group(1)) if note_m else ''

    audio_m = re.search(r'<audio[^>]*\bid=["\']rec["\'][^>]*\bsrc=["\']([^"\']+)["\']', html_text, re.I)
    if not audio_m:
        audio_m = re.search(r'<audio[^>]*\bsrc=["\']([^"\']+)["\'][^>]*\bid=["\']rec["\']', html_text, re.I)
    audio_filename = ''
    if audio_m:
        raw_src = html_lib.unescape(audio_m.group(1)).strip()
        audio_filename = Path(raw_src).name

    # Sanitize and normalize rows
    rows: list[dict[str, Any]] = []
    has_jy = False
    has_old = False
    has_clips = False
    for r in rows_raw:
        if not isinstance(r, dict) or not r.get('l') or not r.get('nt'):
            continue
        l_str = str(r['l'])
        nt = [[int(p[0]), int(p[1]) if len(p) > 1 else 0] for p in r['nt'] if isinstance(p, (list, tuple)) and p]
        if not nt:
            continue
        ts_raw = r.get('ts') or []
        if len(ts_raw) >= len(nt) + 1:
            ts = [round(float(x), 3) for x in ts_raw[:len(nt) + 1]]
        else:
            # Generate smooth fallback timestamps if missing
            t0 = float(ts_raw[0]) if ts_raw else (rows[-1]['ts'][-1] + 0.5 if rows else 0.0)
            ts = [round(t0 + k * 0.45, 3) for k in range(len(nt) + 1)]
        idx_raw = r.get('idx')
        if isinstance(idx_raw, list) and len(idx_raw) == len(nt):
            idx_list = [max(0, min(len(l_str) - 1, int(x))) for x in idx_raw]
        else:
            idx_list = [min(len(l_str) - 1, k) for k in range(len(nt))]
        jy = [str(x) for x in (r.get('jy') or [])]
        if any(jy):
            has_jy = True
        old_raw = r.get('old')
        old = [int(x) for x in old_raw] if isinstance(old_raw, list) and old_raw else []
        if old:
            has_old = True
        diff_raw = r.get('diff')
        diff = [int(x) for x in diff_raw] if isinstance(diff_raw, list) else []
        j_idx = int(r.get('j', -1)) if r.get('j') is not None else -1
        if j_idx >= 0 and j_idx < len(clips) and clips[j_idx]:
            has_clips = True
        row_obj: dict[str, Any] = {
            'l': l_str,
            'sec': str(r.get('sec') or '主歌'),
            'base': int(r.get('base', 60)),
            'ts': ts,
            'nt': nt,
            'idx': idx_list,
            'j': j_idx,
        }
        if jy:
            row_obj['jy'] = jy
        if old:
            row_obj['old'] = old
            row_obj['diff'] = diff
        if r.get('cue'):
            row_obj['cue'] = str(r['cue'])
        if r.get('breath_after'):
            row_obj['breath_after'] = True
        rows.append(row_obj)

    if not rows:
        raise ValueError('声乐 HTML 谱面不含任何有效乐句')

    lang = '粤语' if (has_jy or '粤语' in tag_text) else '普通话'
    if not key_label:
        # Derive tonic label from first row's base MIDI pitch
        pc_names = ['C', 'D♭', 'D', 'E♭', 'E', 'F', 'G♭', 'G', 'A♭', 'A', 'B♭', 'B']
        key_label = f'1 = {pc_names[rows[0]["base"] % 12]}'

    digest = hashlib.md5(f'{filename}|{title}|{artist}|{len(rows)}'.encode('utf-8')).hexdigest()[:8]
    sid = f'vocal_{order_num:02d}_{digest}' if order_num < 99 else f'vocal_{digest}'

    return {
        'id': sid,
        'order': order_num,
        'title': title,
        'artist': artist,
        'lang': lang,
        'key_label': key_label,
        'notes': notes,
        'audio_filename': audio_filename,
        'audio_song_id': '',
        'is_builtin': False,
        'has_jyutping': has_jy,
        'has_compare': has_old,
        'has_class_clips': has_clips,
        'rows': rows,
        'clips': clips if has_clips else [],
        'reviews': [],
    }


def parse_classroom_companion_html(html_text: str) -> dict[str, Any] | None:
    """Parse an optional companion classroom coaching HTML containing `rows`, `reviews`, and `srcs`."""
    rows_raw = _extract_js_json_array(html_text, r'\b(?:const|let|var)\s+rows\s*=\s*\[')
    reviews_raw = _extract_js_json_array(html_text, r'(?:,|;|\b(?:const|let|var))\s*reviews\s*=\s*\[')
    if not isinstance(rows_raw, list) or not isinstance(reviews_raw, list):
        return None
    srcs_raw = _extract_js_json_array(html_text, r'(?:,|;|\b(?:const|let|var))\s*srcs\s*=\s*\[')
    srcs: list[str] = [str(s) for s in srcs_raw] if isinstance(srcs_raw, list) else []

    h1_m = re.search(r'<h1[^>]*>(.*?)</h1>', html_text, re.S | re.I)
    title_raw = _strip_tags(h1_m.group(1)) if h1_m else ''
    if not title_raw:
        t_m = re.search(r'<title[^>]*>(.*?)</title>', html_text, re.S | re.I)
        title_raw = _strip_tags(t_m.group(1)) if t_m else ''

    cues: list[dict[str, Any]] = []
    for item in rows_raw:
        if not isinstance(item, list) or len(item) < 3 or not isinstance(item[0], list):
            continue
        lyric_chars = ''.join(str(cell[0]) for cell in item[0] if isinstance(cell, list) and cell)
        cues.append({
            'lyric': lyric_chars,
            'cue': str(item[2] or '').strip(),
            'breath_after': bool(item[3]) if len(item) > 3 else False,
        })

    n_rows = len(cues)
    reviews: list[dict[str, Any]] = []
    for i, rev in enumerate(reviews_raw):
        if not isinstance(rev, list) or len(rev) < 3:
            continue
        clip_idx = n_rows + i
        audio_b64 = srcs[clip_idx] if clip_idx < len(srcs) else ''
        reviews.append({
            'title': str(rev[0]),
            'body': str(rev[1]),
            'start_s': float(rev[2]),
            'end_s': float(rev[3]) if len(rev) > 3 else float(rev[2]) + 25.0,
            'audio': audio_b64,
        })

    return {
        'title': title_raw,
        'cues': cues,
        'reviews': reviews,
    }


def enrich_sheet_with_classroom(sheet: dict[str, Any], companion: dict[str, Any]) -> bool:
    """Attach per-line cues, breath markers, and teacher coaching review clips to a matching vocal sheet."""
    cues = companion.get('cues') or []
    rows = sheet.get('rows') or []
    if not cues or not rows:
        return False

    # Verify lyric match on first 3 rows (strip punctuation/spaces)
    matches = 0
    check_n = min(3, len(cues), len(rows))
    for i in range(check_n):
        a = re.sub(r'\s+', '', cues[i]['lyric'])
        b = re.sub(r'\s+', '', rows[i]['l'])
        if a and b and (a == b or a[:3] == b[:3]):
            matches += 1
    if matches < max(1, check_n - 1):
        return False

    for i, c in enumerate(cues):
        if i >= len(rows):
            break
        if c.get('cue'):
            rows[i]['cue'] = c['cue']
        if c.get('breath_after'):
            rows[i]['breath_after'] = True

    reviews = companion.get('reviews') or []
    if reviews:
        sheet['reviews'] = reviews
    return True


def parse_vocal_json_text(json_text: str, filename: str = '') -> dict[str, Any]:
    """Parse a `.vocalscore.json` bundle into a normalized vocal sheet dict."""
    obj = json.loads(json_text)
    if not isinstance(obj, dict) or not isinstance(obj.get('rows'), list) or not obj['rows']:
        raise ValueError('无效的 .vocalscore.json 声乐谱格式')
    sid = str(obj.get('id') or '').strip()
    if not sid:
        digest = hashlib.md5(f'{filename}|{obj.get("title", "")}'.encode('utf-8')).hexdigest()[:8]
        sid = f'vocal_imp_{digest}'
    return {
        'id': sid,
        'order': int(obj.get('order', 90)),
        'title': str(obj.get('title') or Path(filename).stem or '导入声乐谱'),
        'artist': str(obj.get('artist') or ''),
        'lang': str(obj.get('lang') or '普通话'),
        'key_label': str(obj.get('key_label') or '1 = C'),
        'notes': str(obj.get('notes') or ''),
        'audio_filename': str(obj.get('audio_filename') or ''),
        'audio_song_id': str(obj.get('audio_song_id') or ''),
        'is_builtin': False,
        'has_jyutping': bool(obj.get('has_jyutping') or any(r.get('jy') for r in obj['rows'])),
        'has_compare': bool(obj.get('has_compare') or any(r.get('old') for r in obj['rows'])),
        'has_class_clips': bool(obj.get('clips')),
        'rows': obj['rows'],
        'clips': list(obj.get('clips') or []),
        'reviews': list(obj.get('reviews') or []),
    }


def _make_demo_row(
    sec: str,
    lyric: str,
    pitches: list[int],
    durs: list[float],
    start_s: float,
    base: int = 60,
    cue: str = '',
    breath_after: bool = False,
) -> tuple[dict[str, Any], float]:
    ts = [round(start_s, 3)]
    cur = start_s
    for d in durs:
        cur += d
        ts.append(round(cur, 3))
    row: dict[str, Any] = {
        'sec': sec,
        'l': lyric,
        'base': base,
        'ts': ts,
        'nt': [[p, 0] for p in pitches],
        'idx': list(range(len(pitches))),
        'j': -1,
    }
    if cue:
        row['cue'] = cue
    if breath_after:
        row['breath_after'] = True
    return row, cur + 0.35


def get_builtin_public_domain_vocal_sheets() -> dict[str, dict[str, Any]]:
    """Return clean royalty-free public-domain vocal sheets for out-of-the-box practice."""
    # 1. 茉莉花 (Traditional Chinese Folk Song, Public Domain, 1 = C)
    m_rows = []
    t = 0.2
    molihua_spec = [
        ('第一段', '好一朵美丽的茉莉花', [64, 64, 67, 69, 72, 72, 69, 67, 67], [0.5, 0.25, 0.25, 0.25, 0.25, 0.25, 0.25, 0.5, 0.8],
         '轻声柔气起音，上行到「美」字高音 do 时保持口腔打开，不要挤喉咙。', True),
        ('第一段', '好一朵美丽的茉莉花', [64, 64, 67, 69, 72, 72, 69, 67, 67], [0.5, 0.25, 0.25, 0.25, 0.25, 0.25, 0.25, 0.5, 0.8],
         '第二遍比第一遍稍强一点点，尾音「花」平稳收气再换气。', True),
        ('第二段', '芬芳美丽满枝桠', [67, 67, 67, 64, 67, 69, 69], [0.5, 0.5, 0.5, 0.5, 0.5, 0.5, 1.0],
         '同音连续的三个 sol 保持共鸣位置一致，「满枝桠」顺势上扬。', True),
        ('第二段', '又香又白人人夸', [67, 64, 62, 64, 67, 64, 62], [0.5, 0.5, 0.5, 0.5, 0.5, 0.5, 1.0],
         '下行级进时气息托住，「夸」字落回 re 保持明亮度，不要掉垮。', True),
        ('尾段', '让我来将你摘下', [64, 62, 60, 62, 64, 67, 64], [0.5, 0.5, 0.5, 0.5, 0.5, 0.5, 1.0],
         '字头吐字清晰连贯，注意「来将你」三字音准衔接。', True),
        ('尾段', '送给别人家茉莉花呀茉莉花', [62, 60, 57, 60, 62, 64, 62, 60, 57, 60, 62, 60],
         [0.5, 0.5, 0.5, 0.5, 0.8, 0.4, 0.4, 0.4, 0.4, 0.4, 0.5, 1.1],
         '低音 la 保持贴在上方位置唱，最后一句「茉莉花」渐弱收尾。', False),
    ]
    for sec, lyr, ps, ds, cue, br in molihua_spec:
        r, t = _make_demo_row(sec, lyr, ps, ds, t, base=60, cue=cue, breath_after=br)
        m_rows.append(r)

    molihua = {
        'id': 'vocal_demo_molihua',
        'order': 91,
        'title': '茉莉花',
        'artist': '江苏民歌 · 公版示范',
        'lang': '普通话',
        'key_label': '1 = C',
        'notes': '五声音阶练声经典曲目，适合练习柔和起音、长音气息托举与口腔共鸣。可开启顶部「🎙️ 实时音准仪」跟唱检验。',
        'audio_filename': '',
        'audio_song_id': 'molihua',
        'is_builtin': True,
        'has_jyutping': False,
        'has_compare': False,
        'has_class_clips': False,
        'rows': m_rows,
        'clips': [],
        'reviews': [],
    }

    # 2. 欢乐颂 (Beethoven Symphony No. 9, Public Domain, 1 = C)
    o_rows = []
    t = 0.2
    ode_spec = [
        ('主题一', '欢乐女神圣洁美丽', [64, 64, 65, 67, 67, 65, 64, 62], [0.5, 0.5, 0.5, 0.5, 0.5, 0.5, 0.5, 0.5],
         '稳定四拍律动，嘴角微扬保持明亮共鸣，每个字音饱满。', False),
        ('主题一', '灿烂光芒照大地', [60, 60, 62, 64, 64, 62, 62], [0.5, 0.5, 0.5, 0.5, 0.75, 0.25, 1.0],
         '注意「照大地」的附点节奏（3· 2 2），句尾长音唱满再换气。', True),
        ('主题二', '我们心中充满热情', [64, 64, 65, 67, 67, 65, 64, 62], [0.5, 0.5, 0.5, 0.5, 0.5, 0.5, 0.5, 0.5],
         '第二乐句气息更有推动力，元音饱满不散音。', False),
        ('主题二', '来到你的圣殿里', [60, 60, 62, 64, 62, 60, 60], [0.5, 0.5, 0.5, 0.5, 0.75, 0.25, 1.0],
         '收束回到主音 do，音高站稳不要偏低。', True),
    ]
    for sec, lyr, ps, ds, cue, br in ode_spec:
        r, t = _make_demo_row(sec, lyr, ps, ds, t, base=60, cue=cue, breath_after=br)
        o_rows.append(r)

    ode = {
        'id': 'vocal_demo_ode_to_joy',
        'order': 92,
        'title': '欢乐颂',
        'artist': '贝多芬 · 公版示范',
        'lang': '普通话',
        'key_label': '1 = C',
        'notes': '级进音阶经典练习曲，适合用「听谱」+「实时音准仪」训练 1-2-3-4-5 音准稳定性与平稳换气。',
        'audio_filename': '',
        'audio_song_id': 'ode_to_joy',
        'is_builtin': True,
        'has_jyutping': False,
        'has_compare': False,
        'has_class_clips': False,
        'rows': o_rows,
        'clips': [],
        'reviews': [],
    }

    return {
        molihua['id']: molihua,
        ode['id']: ode,
    }


def _match_audio_song_id(sheet: dict[str, Any], preset_songs: list[dict[str, Any]] | None) -> str:
    if not preset_songs:
        return sheet.get('audio_song_id', '')
    target_fn = (sheet.get('audio_filename') or '').strip()
    target_norm = _normalize_match_title(sheet.get('title') or '')
    for p in preset_songs:
        p_path = Path(str(p.get('path', '')))
        if target_fn and p_path.name == target_fn:
            return str(p['id'])
    for p in preset_songs:
        p_norm = _normalize_match_title(str(p.get('title') or ''))
        if target_norm and p_norm and (target_norm == p_norm or target_norm in p_norm or p_norm in target_norm):
            return str(p['id'])
    return sheet.get('audio_song_id', '')


def discover_local_vocal_sheets(
    music_dir: Path,
    preset_songs: list[dict[str, Any]] | None = None,
    custom_dir: Path | None = None,
) -> dict[str, dict[str, Any]]:
    """Dynamically discover local vocal HTML/JSON sheets and optional companion classroom guides."""
    search_dirs: list[Path] = []
    env_vocal = os.environ.get('PIANOSCORE_VOCAL_DIR', '').strip()
    if env_vocal:
        search_dirs.append(Path(env_vocal).expanduser())
    if music_dir and music_dir.is_dir():
        for sub in ('声乐练习', 'vocal', 'Vocal', '声乐'):
            cand = music_dir / sub
            if cand.is_dir() and cand not in search_dirs:
                search_dirs.append(cand)
    if custom_dir and custom_dir.is_dir() and custom_dir not in search_dirs:
        search_dirs.append(custom_dir)

    sheets: dict[str, dict[str, Any]] = {}
    companions: list[dict[str, Any]] = []

    def _scan_html_file(fp: Path) -> None:
        try:
            if fp.stat().st_size > 10 * 1024 * 1024:
                return
            txt = fp.read_text(encoding='utf-8', errors='ignore')
        except Exception:
            return
        if 'const D' in txt and 'clips' in txt:
            try:
                sh = parse_vocal_html_text(txt, filename=fp.name)
                sh['audio_song_id'] = _match_audio_song_id(sh, preset_songs)
                sheets[sh['id']] = sh
            except Exception:
                pass
        elif 'const rows=' in txt and 'reviews=' in txt:
            try:
                comp = parse_classroom_companion_html(txt)
                if comp:
                    companions.append(comp)
            except Exception:
                pass

    for d in search_dirs:
        if not d.is_dir():
            continue
        for fp in sorted(d.iterdir()):
            if not fp.is_file():
                continue
            suf = fp.suffix.lower()
            if suf in ('.html', '.htm'):
                _scan_html_file(fp)
            elif suf == '.json' and fp.name.endswith(('.vocalscore.json', '.json')):
                try:
                    sh = parse_vocal_json_text(fp.read_text(encoding='utf-8'), filename=fp.name)
                    sh['audio_song_id'] = _match_audio_song_id(sh, preset_songs)
                    sheets[sh['id']] = sh
                except Exception:
                    continue

    # Optional companion classroom HTML discovery (env var or sibling Others/* folder if present)
    extra_dirs: list[Path] = []
    env_extra = os.environ.get('PIANOSCORE_VOCAL_EXTRA_DIRS', '').strip()
    if env_extra:
        for part in env_extra.split(os.pathsep):
            if part.strip():
                extra_dirs.append(Path(part.strip()).expanduser())
    sibling_others = HERE.parent / 'Others'
    if sibling_others.is_dir():
        extra_dirs.append(sibling_others)

    for ed in extra_dirs:
        if not ed.is_dir():
            continue
        for fp in sorted(ed.glob('*.html')) + sorted(ed.glob('*/*.html')):
            if not fp.is_file() or fp.stat().st_size > 10 * 1024 * 1024:
                continue
            try:
                head = fp.read_text(encoding='utf-8', errors='ignore')
                if 'const rows=' in head and 'reviews=' in head:
                    comp = parse_classroom_companion_html(head)
                    if comp:
                        companions.append(comp)
            except Exception:
                continue

    # Enrich discovered vocal sheets with any matching companion classroom cues & teacher reviews
    for comp in companions:
        for sh in sheets.values():
            enrich_sheet_with_classroom(sh, comp)

    # Sort cleanly by (order, title)
    ordered = sorted(sheets.values(), key=lambda x: (int(x.get('order', 99)), str(x.get('title', ''))))
    return {sh['id']: sh for sh in ordered}
