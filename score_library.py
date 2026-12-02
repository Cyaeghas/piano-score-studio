"""Online Ready-Made Piano Score Catalogs & Full-Song Lossless Multi-Format Score Importer (v3.1).

Supported Online Public Score Sources:
1. POP909 Chinese Pop Studio Piano Arrangements (909 songs, 3-track MELODY + BRIDGE + PIANO MIDI + human chords/key).
2. Classical Solo Piano Masterpieces (337 conservatory two-hand MIDIs from piano-midi.de CC-BY-SA + music21 .mxl).
3. World Folk / Traditional ABC Score Search (TheSession open JSON API + curated folk classics).

Supported Lossless Score File Formats (Full Song, Dual Difficulty + Auto 1=C Transposition + Ergonomic DP Fingering):
- `.mid` / `.midi` (Standard MIDI Format 0 & 1, multi-track RH/LH or single-track split, tick-accurate notation)
- `.mxl` (Compressed MusicXML ZIP archive, standard MuseScore export format)
- `.musicxml` / `.xml` (Uncompressed MusicXML 3.x/4.x)
- `.abc` (ABC Music Notation)
"""
from __future__ import annotations

import copy
import io
import json
import math
import re
import struct
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
import numpy as np

import transcriber as tr

HERE = Path(__file__).resolve().parent
CATALOG_PATH = HERE / 'score_catalog.json'

POP909_CDN_BASES = [
    'https://cdn.jsdelivr.net/gh/music-x-lab/POP909-Dataset@master/POP909',
    'https://raw.githubusercontent.com/music-x-lab/POP909-Dataset/master/POP909',
]
CLASSICAL_CDN_BASES = [
    'https://cdn.jsdelivr.net/gh/cheriell/ClassicalPianoMIDI-dataset@main',
    'https://raw.githubusercontent.com/cheriell/ClassicalPianoMIDI-dataset/main',
]

COMPOSER_CN_MAP = {
    'Albeniz': '阿尔贝尼斯 Albéniz',
    'Bach': '巴赫 J.S. Bach',
    'Balakirev': '巴拉基列夫 Balakirev',
    'Beethoven': '贝多芬 Beethoven',
    'Borodin': '鲍罗丁 Borodin',
    'Brahms': '勃拉姆斯 Brahms',
    'Burgmueller': '布格缪勒 Burgmüller',
    'Chopin': '肖邦 Chopin',
    'Christmas': '经典圣诞钢琴曲',
    'Clementi': '克莱门蒂 Clementi',
    'Debussy': '德彪西 Debussy',
    'Godowsky': '戈多夫斯基 Godowsky',
    'Granados': '格拉纳多斯 Granados',
    'Grieg': '格里格 Grieg',
    'Haydn': '海顿 Haydn',
    'Liszt': '李斯特 Liszt',
    'Mendelssohn': '门德尔松 Mendelssohn',
    'Moszkowski': '莫什科夫斯基 Moszkowski',
    'Mozart': '莫扎特 Mozart',
    'Mussorgsky': '穆索尔斯基 Mussorgsky',
    'Rachmaninoff': '拉赫玛尼诺夫 Rachmaninoff',
    'Ravel': '拉威尔 Ravel',
    'Schubert': '舒伯特 Schubert',
    'Schumann': '舒曼 Schumann',
    'Sinding': '辛丁 Sinding',
    'Tchaikovsky': '柴可夫斯基 Tchaikovsky',
}

CLASSICAL_FAMOUS_TITLES: dict[str, tuple[str, int]] = {
    'Beethoven/elise.mid': ('致爱丽丝 Für Elise WoO 59', 100),
    'Beethoven/mond_1.mid': ('月光奏鸣曲 第一乐章 Moonlight Sonata Op.27 No.2', 99),
    'Beethoven/pathetique_2.mid': ('悲怆奏鸣曲 第二乐章 (如歌的柔板) Op.13', 98),
    'Beethoven/mond_3.mid': ('月光奏鸣曲 第三乐章 (激动的急板) Op.27 No.2', 94),
    'Bach/bach_846.mid': ('平均律 C大调第一前奏曲与赋格 BWV 846', 99),
    'Mozart/mz_331_3.mid': ('土耳其进行曲 Turkish March K.331', 99),
    'Mozart/mz_545_1.mid': ('C大调第一钢琴奏鸣曲 K.545 第一乐章', 97),
    'Debussy/deb_clai.mid': ('月光 Clair de Lune (贝加莫组曲)', 99),
    'Chopin/chpn_op66.mid': ('升c小调幻想即兴曲 Fantaisie-Impromptu Op.66', 98),
    'Chopin/chpn-p15.mid': ('雨滴前奏曲 Raindrop Prelude Op.28 No.15', 97),
    'Chopin/chpn_op27_2.mid': ('降D大调夜曲 Nocturne Op.27 No.2', 96),
    'Chopin/chp_op18.mid': ('降E大调华丽大圆舞曲 Grande Valse Brillante Op.18', 95),
    'Chopin/chpn_op10_e12.mid': ('革命练习曲 Revolutionary Étude Op.10 No.12', 95),
    'Chopin/chpn_op10_e05.mid': ('黑键练习曲 Black Keys Étude Op.10 No.5', 93),
    'Chopin/chpn_op53.mid': ('降A大调英雄波兰舞曲 Heroic Polonaise Op.53', 94),
    'Chopin/chpn-p4.mid': ('e小调前奏曲 Prelude Op.28 No.4', 92),
    'Chopin/chpn-p7.mid': ('A大调前奏曲 Prelude Op.28 No.7', 91),
    'Liszt/liz_liebestraum.mid': ('爱之梦第三首 Liebestraum No.3', 98),
    'Liszt/liz_et3.mid': ('钟 La Campanella (帕格尼尼大练习曲)', 97),
    'Liszt/liz_rhap02.mid': ('匈牙利狂想曲第二号 Hungarian Rhapsody No.2', 92),
    'Schumann/scn15_7.mid': ('梦幻曲 Träumerei (童年情景 Op.15 No.7)', 98),
    'Schumann/scn68_10.mid': ('快乐的农夫 Happy Farmer Op.68 No.10', 95),
    'Tchaikovsky/ty_juni.mid': ('四季·六月 船歌 Barcarolle Op.37a', 96),
    'Tchaikovsky/ty_oktober.mid': ('四季·十月 秋之歌 Autumn Song Op.37a', 94),
    'Tchaikovsky/ty_november.mid': ('四季·十一月 在马车上 Troika Op.37a', 93),
    'Grieg/grieg_spring.mid': ('致春天 To Spring (抒情小品 Op.43 No.6)', 93),
    'Grieg/grieg_butterfly.mid': ('蝴蝶 Butterfly Op.43 No.1', 91),
    'Mendelssohn/mendel_op62_5.mid': ('威尼斯船歌 无词歌 Op.62 No.5', 92),
    'Mendelssohn/mendel_op19_1.mid': ('甜美的回忆 无词歌 Op.19 No.1', 91),
    'Rachmaninoff/rac_op3_2.mid': ('升c小调前奏曲 Prelude Op.3 No.2', 92),
    'Rachmaninoff/rac_op23_5.mid': ('g小调前奏曲 Prelude Op.23 No.5', 91),
    'Burgmueller/burg_quelle.mid': ('清澈的溪水 La Source Op.100', 92),
    'Burgmueller/burg_perlen.mid': ('珍珠 Perlen Op.100', 89),
    'Clementi/clementi_opus36_1_1.mid': ('C大调第一小奏鸣曲 Op.36 No.1 第一乐章', 93),
    'Brahms/brahms_opus117_1.mid': ('降E大调间奏曲 Intermezzo Op.117 No.1', 90),
    'Ravel/rav_eau.mid': ('水之嬉戏 Jeux d\'eau', 90),
    'Schubert/schuim-3.mid': ('降G大调即兴曲 Impromptu Op.90 No.3', 94),
    'Schubert/schumm-3.mid': ('f小调音乐瞬间 Moment Musical Op.94 No.3', 93),
}

CURATED_FOLK_ABC: list[dict] = [
    {
        'id': 'abc_greensleeves',
        'title': '绿袖子 Greensleeves',
        'artist': '英国传统民谣 (16世纪)',
        'abc': (
            "X:1\nT:绿袖子 Greensleeves\nM:4/4\nL:1/4\nQ:1/4=84\nK:Amin\n"
            "\"Am\" A c d | \"C\" e3/2 f/ e d | \"G\" B G3/2 A/ B | \"Em\" c A A3/2 ^G/ |\n"
            "\"Am\" A B ^G E | \"C\" e3/2 f/ e d | \"G\" B G3/2 A/ B | \"E7\" c B ^G ^F | \"Am\" E2 A2 |\n"
            "\"C\" g2 g3/2 f/ | \"G\" e d B3/2 A/ | \"Am\" c2 A3/2 ^G/ | \"E7\" A B ^G E |\n"
            "\"C\" g2 g3/2 f/ | \"G\" e d B3/2 G/ | \"E7\" c B ^G ^F | \"Am\" A4 |]"
        ),
    },
    {
        'id': 'abc_scarborough',
        'title': '斯卡布罗集市 Scarborough Fair',
        'artist': '凯尔特传统民谣',
        'abc': (
            "X:2\nT:斯卡布罗集市 Scarborough Fair\nM:4/4\nL:1/4\nQ:1/4=88\nK:Dmin\n"
            "\"Dm\" D2 D A | \"C\" A2 E3/2 F/ | \"Dm\" E D3 | z2 A c |\n"
            "\"F\" d2 c A | \"G\" B G A2 | \"Dm\" A4 | z2 d2 |\n"
            "\"Dm\" d2 d c | \"C\" A2 A G | \"Bb\" F D3 | z2 D A |\n"
            "\"C\" G2 F E | \"Am\" D C D2 | \"Dm\" D4 | z4 |]"
        ),
    },
    {
        'id': 'abc_auld_lang_syne',
        'title': '友谊地久天长 Auld Lang Syne',
        'artist': '苏格兰传统民歌',
        'abc': (
            "X:3\nT:友谊地久天长 Auld Lang Syne\nM:4/4\nL:1/4\nQ:1/4=86\nK:F\n"
            "\"F\" C F3/2 F/ F A | \"C7\" G3/2 F/ G A | \"F\" F3/2 F/ A c | \"Bb\" d3 d |\n"
            "\"F\" c3/2 A/ A F | \"C7\" G3/2 F/ G A | \"Bb\" F3/2 D/ D C | \"F\" F3 d |\n"
            "\"F\" c3/2 A/ A F | \"C7\" G3/2 F/ G d | \"F\" c3/2 A/ A c | \"Bb\" d3 f |\n"
            "\"F\" c3/2 A/ A F | \"C7\" G3/2 F/ G A | \"Bb\" F3/2 D/ D C | \"F\" F4 |]"
        ),
    },
    {
        'id': 'abc_canon_in_d',
        'title': 'D大调卡农 Canon in D (主题)',
        'artist': '帕赫贝尔 Pachelbel',
        'abc': (
            "X:4\nT:D大调卡农 Canon in D\nM:4/4\nL:1/8\nQ:1/4=72\nK:D\n"
            "\"D\" f4 \"A\" e4 | \"Bm\" d4 \"F#m\" c4 | \"G\" B4 \"D\" A4 | \"G\" B4 \"A\" c4 |\n"
            "\"D\" d2 f2 \"A\" a2 g2 | \"Bm\" f2 d2 \"F#m\" f2 e2 | \"G\" d2 B2 \"D\" d2 a2 | \"G\" g2 b2 \"A\" a2 g2 |\n"
            "\"D\" f2 d2 \"A\" e2 c'2 | \"Bm\" d'2 f'2 \"F#m\" a'2 a2 | \"G\" b2 g2 \"D\" a2 f2 | \"G\" d2 d'2 \"A\" d'3 c' | \"D\" d'8 |]"
        ),
    },
]

POP909_FEATURED_IDS = {
    '063', '074', '194', '224', '220', '609', '067', '844',
    '019', '149', '197', '437', '215', '099', '026', '124', '242', '368',
}

_CATALOG_CACHE: dict | None = None


def load_catalog() -> dict:
    global _CATALOG_CACHE
    if _CATALOG_CACHE is not None:
        return _CATALOG_CACHE

    raw_data = {'pop909': [], 'classical_paths': []}
    if CATALOG_PATH.is_file():
        try:
            raw_data = json.loads(CATALOG_PATH.read_text(encoding='utf-8'))
        except Exception:
            pass

    pop_items: list[dict] = []
    for row in raw_data.get('pop909', []):
        if len(row) >= 3:
            sid, name, artist = str(row[0]).zfill(3), str(row[1]), str(row[2])
            beats = int(row[3]) if len(row) > 3 else 4
            pop_items.append({
                'source': 'pop909',
                'id': f'pop909_{sid}',
                'popId': sid,
                'title': name,
                'artist': artist,
                'beats': beats,
                'badge': 'POP909 三轨精编+和弦',
                'format': 'MID',
                'downloadUrl': f'{POP909_CDN_BASES[0]}/{sid}/{sid}.mid',
                'featured': 1 if sid in POP909_FEATURED_IDS else 0,
            })

    cls_items: list[dict] = []
    for rel_path in raw_data.get('classical_paths', []):
        parts = str(rel_path).split('/')
        comp_key = parts[1] if len(parts) >= 3 else 'Classical'
        fname = parts[-1]
        short_key = f'{comp_key}/{fname}'
        comp_cn = COMPOSER_CN_MAP.get(comp_key, comp_key)
        if short_key in CLASSICAL_FAMOUS_TITLES:
            nice_title, prio = CLASSICAL_FAMOUS_TITLES[short_key]
        else:
            stem = Path(fname).stem.replace('_', ' ')
            nice_title, prio = f'{stem} ({comp_key})', 10
        cls_items.append({
            'source': 'classical',
            'id': 'cls_' + re.sub(r'[^a-z0-9]+', '_', short_key.lower()).strip('_'),
            'relPath': rel_path,
            'title': nice_title,
            'artist': comp_cn,
            'badge': '古典双轨原谱',
            'format': 'MID',
            'downloadUrl': f'{CLASSICAL_CDN_BASES[0]}/{rel_path}',
            'priority': prio,
        })
    cls_items.sort(key=lambda x: (-x['priority'], x['artist'], x['title']))

    abc_items: list[dict] = []
    for f_item in CURATED_FOLK_ABC:
        abc_items.append({
            'source': 'abc',
            'id': f_item['id'],
            'title': f_item['title'],
            'artist': f_item['artist'],
            'badge': 'ABC 民谣曲谱',
            'format': 'ABC',
            'abc': f_item['abc'],
        })

    _CATALOG_CACHE = {
        'pop909': pop_items,
        'classical': cls_items,
        'abc_curated': abc_items,
    }
    return _CATALOG_CACHE


def search_online_scores(query: str = '', category: str = 'all', limit: int = 36) -> list[dict]:
    """Search across POP909 (909 Chinese pop scores), Classical Solo Piano (337 pieces), and live ABC tunes."""
    cat = load_catalog()
    q = (query or '').strip().lower()
    tokens = [t for t in re.split(r'[\s·\-_/]+', q) if t]

    def _match_score(item: dict) -> int:
        hay = f"{item['title']} {item['artist']} {item.get('relPath', '')}".lower()
        if not tokens:
            return 1
        sc = 0
        for tk in tokens:
            if tk not in hay:
                return 0
            if item['title'].lower() == tk or item['artist'].lower() == tk:
                sc += 50
            elif item['title'].lower().startswith(tk):
                sc += 25
            else:
                sc += 10
        return sc

    results: list[dict] = []

    if category in ('all', 'pop909'):
        pop_hits = []
        for it in cat['pop909']:
            ms = _match_score(it)
            if ms > 0:
                pop_hits.append((ms + it['featured'] * 20, it))
        pop_hits.sort(key=lambda x: (-x[0], x[1]['popId']))
        cap = limit if category == 'pop909' else (16 if not q else 22)
        results.extend(x[1] for x in pop_hits[:cap])

    if category in ('all', 'classical'):
        cls_hits = []
        for it in cat['classical']:
            ms = _match_score(it)
            if ms > 0:
                cls_hits.append((ms + it['priority'], it))
        cls_hits.sort(key=lambda x: -x[0])
        cap = limit if category == 'classical' else (14 if not q else 18)
        results.extend(x[1] for x in cls_hits[:cap])

    if category in ('all', 'abc'):
        for it in cat['abc_curated']:
            if _match_score(it) > 0:
                results.append(it)
        if q and re.search(r'[a-zA-Z]{2,}', q):
            live_abc = _search_thesession_abc(q, limit=8 if category == 'abc' else 5)
            results.extend(live_abc)

    return results[:limit]


def _search_thesession_abc(query: str, limit: int = 6) -> list[dict]:
    """Query open TheSession JSON API (https://thesession.org/tunes/search?q=...&format=json) for folk ABC tunes."""
    url = 'https://thesession.org/tunes/search?' + urllib.parse.urlencode({'q': query, 'format': 'json', 'perpage': str(limit)})
    req = urllib.request.Request(url, headers={'User-Agent': 'PianoScoreStudio/3.1'})
    out: list[dict] = []
    try:
        with urllib.request.urlopen(req, timeout=6) as r:
            data = json.loads(r.read().decode('utf-8'))
        for t in data.get('tunes', [])[:limit]:
            tid = t.get('id')
            name = t.get('name') or 'Folk Tune'
            ttype = (t.get('type') or 'folk').capitalize()
            if not tid:
                continue
            out.append({
                'source': 'thesession',
                'id': f'sess_{tid}',
                'sessionId': int(tid),
                'title': name,
                'artist': f'World Folk · {ttype}',
                'badge': 'TheSession ABC 谱',
                'format': 'ABC',
                'downloadUrl': f'https://thesession.org/tunes/{tid}?format=abc',
            })
    except Exception:
        pass
    return out


def _fetch_bytes_with_fallback(urls: list[str], timeout: float = 12.0, max_bytes: int = 12 * 1024 * 1024) -> bytes:
    last_err: Exception | None = None
    for u in urls:
        try:
            req = urllib.request.Request(u, headers={'User-Agent': 'PianoScoreStudio/3.1'})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read(max_bytes)
        except Exception as exc:
            last_err = exc
    raise RuntimeError(f'Failed to download score asset: {last_err}')


# ==============================================================================
# Shared Measure Grid Quantizer & Harmonic Helpers (Exact 4.0-Beat Conservation)
# ==============================================================================
VALID_SLOT_LENS_16 = {1, 2, 3, 4, 6, 8, 12, 16}  # 0.25, 0.5, 0.75, 1.0, 1.5, 2.0, 3.0, 4.0 beats

NOTE_NAME_TO_PC = {
    'C': 0, 'C#': 1, 'Db': 1, 'D': 2, 'D#': 3, 'Eb': 3, 'E': 4, 'Fb': 4, 'E#': 5,
    'F': 5, 'F#': 6, 'Gb': 6, 'G': 7, 'G#': 8, 'Ab': 8, 'A': 9, 'A#': 10, 'Bb': 10, 'B': 11, 'Cb': 11,
}


def _clamp_hand_pitches(pitches: list[int], is_rh: bool) -> list[int]:
    if not pitches:
        return []
    uniq = sorted(set(int(p) for p in pitches))
    if is_rh:
        lead = uniq[-1]
        while lead > 86:
            uniq = [p - 12 for p in uniq]
            lead = uniq[-1]
        while lead < 57:
            uniq = [p + 12 for p in uniq]
            lead = uniq[-1]
        within = [p for p in uniq if lead - p <= 12 and p >= 55]
        if len(within) > 3:
            within = [within[0], within[-2], within[-1]]
        return sorted(set(within)) or [lead]
    else:
        bass = uniq[0]
        while bass < 34:
            uniq = [p + 12 for p in uniq]
            bass = uniq[0]
        while bass > 57:
            uniq = [p - 12 for p in uniq]
            bass = uniq[0]
        within = [p for p in uniq if p - bass <= 12 and p <= 64]
        if len(within) > 3:
            within = [within[0], within[1], within[-1]]
        return sorted(set(within)) or [bass]


def _assign_lh_fingering_label(pitches: list[int]) -> tuple[int, str]:
    if not pitches:
        return 5, '5'
    ps = sorted(pitches)
    if len(ps) == 1:
        p = ps[0]
        f = 5 if p <= 46 else (3 if p <= 52 else (2 if p <= 56 else 1))
        return f, str(f)
    if len(ps) == 2:
        span = ps[1] - ps[0]
        low_f = 5 if span >= 5 else 4
        return low_f, f'{low_f}/1'
    mid_f = 3 if (ps[1] - ps[0]) <= 5 else 2
    return 5, f'5/{mid_f}/1'


def _slots_to_measure_events(
    slots: list[dict | None],
    rel_major_tonic: int,
    use_flats: bool,
    is_rh: bool,
) -> list[dict]:
    """Convert a 16-slot (16th-note) measure grid into valid musical note/rest events summing to 4.0 beats."""
    events: list[dict] = []
    s_cur = 0
    while s_cur < 16:
        cell = slots[s_cur]
        p_tup = tuple(cell['pitches']) if cell and cell.get('pitches') else ()
        onset_id = cell.get('onset_id', -1) if cell else -1
        is_inst = bool(cell.get('is_interlude', False)) if cell else False
        vel = int(cell.get('velocity', 76 if is_rh else 62)) if cell else 64

        if s_cur == 0 and all(
            ((tuple(c['pitches']) if c and c.get('pitches') else ()) == p_tup)
            and ((c.get('onset_id', -1) if c else -1) == onset_id)
            for c in slots
        ):
            max_len = 16
        elif s_cur < 8:
            max_len = 8 - s_cur
        else:
            max_len = 16 - s_cur

        if s_cur % 2 == 1:
            max_len = min(max_len, 2 if (s_cur % 4 == 1) else 1)

        run_len = 1
        while run_len < max_len:
            nxt = slots[s_cur + run_len]
            nxt_p = tuple(nxt['pitches']) if nxt and nxt.get('pitches') else ()
            nxt_id = nxt.get('onset_id', -1) if nxt else -1
            if nxt_p == p_tup and nxt_id == onset_id:
                run_len += 1
            else:
                break
        while run_len not in VALID_SLOT_LENS_16 and run_len > 1:
            run_len -= 1

        beat_pos = round(s_cur * 0.25, 4)
        dur_beats = round(run_len * 0.25, 4)
        if not p_tup:
            events.append({
                'is_rest': True,
                'beat_start': beat_pos,
                'duration_beats': dur_beats,
                'pitches': [],
            })
        else:
            p_list = _clamp_hand_pitches(list(p_tup), is_rh=is_rh)
            lead_p = max(p_list)
            nn, jp, _, _ = tr.midi_to_note_name_and_jianpu(lead_p, rel_major_tonic, use_flats)
            if is_rh:
                f_num, f_lbl = 3, '3'
            else:
                f_num, f_lbl = _assign_lh_fingering_label(p_list)
            ev_obj = {
                'is_rest': False,
                'beat_start': beat_pos,
                'duration_beats': dur_beats,
                'pitches': p_list,
                'lead_pitch': int(lead_p),
                'note_name': nn,
                'jianpu': jp,
                'fingering': f_num,
                'fingering_label': f_lbl,
                'velocity': int(np.clip(vel, 40, 108)),
            }
            if is_rh:
                ev_obj['is_interlude'] = is_inst
                ev_obj['lyric'] = str(cell.get('lyric', '') or '') if cell else ''
            events.append(ev_obj)
        s_cur += run_len
    return events


def _build_easy_lh_from_chord(ch1: dict, ch2: dict, rel_major_tonic: int, use_flats: bool) -> list[dict]:
    evs: list[dict] = []
    for half_i, ch in enumerate((ch1, ch2)):
        b0 = half_i * 2.0
        b_pc = int(ch.get('bass_pc', ch['root_pc']))
        bass_m = 36 + b_pc
        if bass_m < 38:
            bass_m += 12
        fifth_m = bass_m + 7
        for off, mp, fn, vel in ((0.0, bass_m, 5, 62), (1.0, fifth_m, 1, 56)):
            nn, jp, _, _ = tr.midi_to_note_name_and_jianpu(mp, rel_major_tonic, use_flats)
            evs.append({
                'is_rest': False,
                'beat_start': round(b0 + off, 4),
                'duration_beats': 1.0,
                'pitches': [mp],
                'lead_pitch': mp,
                'note_name': nn,
                'jianpu': jp,
                'fingering': fn,
                'fingering_label': str(fn),
                'velocity': vel,
            })
    return evs


def _infer_chord_from_pcs(pc_weights: np.ndarray, bass_pc_hint: int | None, use_flats: bool) -> dict:
    names = tr.PITCH_CLASSES_FLAT if use_flats else tr.PITCH_CLASSES_SHARP
    if float(np.sum(pc_weights)) < 1e-6:
        rpc = bass_pc_hint if bass_pc_hint is not None else 0
        return {'symbol': names[rpc], 'root_pc': rpc, 'bass_pc': rpc, 'quality': 'maj', 'intervals': [0, 4, 7]}

    best_sc = -1e9
    best_chord = None
    templates = [
        ('maj', [0, 4, 7], 0.0),
        ('min', [0, 3, 7], 0.0),
        ('maj7', [0, 4, 7, 11], -0.06),
        ('m7', [0, 3, 7, 10], -0.05),
        ('7', [0, 4, 7, 10], -0.07),
        ('sus4', [0, 5, 7], -0.10),
    ]
    norm_w = pc_weights / (float(np.max(pc_weights)) + 1e-9)
    for root in range(12):
        for q, ivs, bias in templates:
            in_s = sum(float(norm_w[(root + iv) % 12]) for iv in ivs) / len(ivs)
            out_s = sum(float(norm_w[p]) for p in range(12) if ((p - root) % 12) not in ivs) * 0.22
            bass_b = 0.22 if (bass_pc_hint is not None and bass_pc_hint == root) else 0.0
            sc = in_s - out_s + bass_b + bias
            if sc > best_sc:
                best_sc = sc
                b_final = root
                if bass_pc_hint is not None and ((bass_pc_hint - root) % 12) in ivs and bass_pc_hint != root:
                    b_final = bass_pc_hint
                sym = tr._format_chord_symbol(root, q, b_final, names)
                best_chord = {'symbol': sym, 'root_pc': root, 'bass_pc': b_final, 'quality': q, 'intervals': ivs}
    return best_chord or {'symbol': 'C', 'root_pc': 0, 'bass_pc': 0, 'quality': 'maj', 'intervals': [0, 4, 7]}


def _estimate_key_from_notes(
    all_pitches: list[tuple[int, float]],
    fifths_hint: int | None = None,
    is_minor_hint: bool | None = None,
) -> dict:
    if fifths_hint is not None and -7 <= fifths_hint <= 7:
        fifths_to_rel = {0: 0, 1: 7, 2: 2, 3: 9, 4: 4, 5: 11, 6: 6, 7: 1, -1: 5, -2: 10, -3: 3, -4: 8, -5: 1, -6: 6, -7: 11}
        rel_pc = fifths_to_rel.get(fifths_hint, 0)
        is_min = bool(is_minor_hint)
        tonic_pc = (rel_pc + 9) % 12 if is_min else rel_pc
        use_flats = fifths_hint < 0
        names = tr.PITCH_CLASSES_FLAT if use_flats else tr.PITCH_CLASSES_SHARP
        return {
            'tonic_pc': tonic_pc,
            'rel_major_tonic_pc': rel_pc,
            'mode': 'minor' if is_min else 'major',
            'fifths': fifths_hint,
            'use_flats': use_flats,
            'key_name': f"{names[tonic_pc]} {'Minor' if is_min else 'Major'}",
            'tonic_name': names[rel_pc],
        }

    chroma = np.zeros((8, 12), dtype=np.float64)
    for mp, dur in all_pitches:
        chroma[:, int(mp) % 12] += max(0.25, float(dur))
    if float(np.sum(chroma)) < 1e-6:
        chroma[:, 0] = 1.0
    k = tr.estimate_key_and_chords(chroma, np.arange(8) * 0.5, 0.0, 0.5, 1)
    k.pop('half_bar_chords', None)
    return k


def _parse_pop909_chord_label(lbl: str, use_flats: bool) -> dict | None:
    s = (lbl or '').strip()
    if not s or s == 'N':
        return None
    bass_iv = None
    if '/' in s:
        s, bass_part = s.split('/', 1)
        m_deg = re.match(r'^b?(\d+)', bass_part.strip())
        if m_deg:
            deg_str = bass_part.strip()
            deg_map = {'1': 0, '2': 2, 'b3': 3, '3': 4, '4': 5, '5': 7, 'b6': 8, '6': 9, 'b7': 10, '7': 11}
            bass_iv = deg_map.get(deg_str)
    if ':' in s:
        r_str, q_raw = s.split(':', 1)
    else:
        r_str, q_raw = s, 'maj'
    root_pc = NOTE_NAME_TO_PC.get(r_str.strip())
    if root_pc is None:
        return None
    q_low = q_raw.lower()
    if 'maj7' in q_low:
        q, ivs = 'maj7', [0, 4, 7, 11]
    elif 'min7' in q_low or 'm7' in q_low:
        q, ivs = 'm7', [0, 3, 7, 10]
    elif q_low.startswith('min') or q_low == 'm':
        q, ivs = 'min', [0, 3, 7]
    elif 'sus4' in q_low or 'sus2' in q_low:
        q, ivs = 'sus4', [0, 5, 7]
    elif '7' in q_low:
        q, ivs = '7', [0, 4, 7, 10]
    else:
        q, ivs = 'maj', [0, 4, 7]
    bass_pc = (root_pc + bass_iv) % 12 if bass_iv is not None else root_pc
    names = tr.PITCH_CLASSES_FLAT if use_flats else tr.PITCH_CLASSES_SHARP
    sym = tr._format_chord_symbol(root_pc, q, bass_pc, names)
    return {'symbol': sym, 'root_pc': root_pc, 'bass_pc': bass_pc, 'quality': q, 'intervals': ivs}


# ==============================================================================
# Low-Level Standard MIDI Reader (Tick & Track Preserving)
# ==============================================================================
def _read_raw_midi_tracks(mid_bytes: bytes) -> dict:
    if len(mid_bytes) < 14 or mid_bytes[:4] != b'MThd':
        raise ValueError('Invalid MIDI file header')
    hdr_len = struct.unpack('>I', mid_bytes[4:8])[0]
    fmt, n_trks, tpq = struct.unpack('>HHH', mid_bytes[8:14])
    if tpq <= 0 or (tpq & 0x8000):
        tpq = 480
    pos = 8 + hdr_len

    tracks = []
    tempos: list[tuple[int, float]] = []
    time_sigs: list[tuple[int, int, int]] = []
    key_fifths: int | None = None
    key_is_minor: bool | None = None

    for ti in range(n_trks):
        if pos + 8 > len(mid_bytes):
            break
        chunk_id = mid_bytes[pos:pos + 4]
        tlen = struct.unpack('>I', mid_bytes[pos + 4:pos + 8])[0]
        pos += 8
        tend = min(len(mid_bytes), pos + tlen)
        if chunk_id != b'MTrk':
            pos = tend
            continue

        p = pos
        tick = 0
        running_st = 0
        t_name = ''
        active: dict[tuple[int, int], tuple[int, int]] = {}
        notes: list[dict] = []

        while p < tend:
            delta = 0
            while p < tend:
                b = mid_bytes[p]
                p += 1
                delta = (delta << 7) | (b & 0x7F)
                if not (b & 0x80):
                    break
            tick += delta
            if p >= tend:
                break
            st = mid_bytes[p]
            if st < 0x80:
                st = running_st
            else:
                p += 1
                if st < 0xF0:
                    running_st = st

            hi = st & 0xF0
            ch = st & 0x0F
            if hi in (0x80, 0x90):
                if p + 2 > tend:
                    break
                mp, vel = mid_bytes[p], mid_bytes[p + 1]
                p += 2
                if ch == 9:
                    continue  # Skip GM percussion channel 10
                if hi == 0x90 and vel > 0:
                    if (ch, mp) in active:
                        t0, v0 = active.pop((ch, mp))
                        if tick > t0:
                            notes.append({'tick0': t0, 'dur_ticks': tick - t0, 'mp': mp, 'vel': v0})
                    active[(ch, mp)] = (tick, vel)
                elif (ch, mp) in active:
                    t0, v0 = active.pop((ch, mp))
                    if tick > t0:
                        notes.append({'tick0': t0, 'dur_ticks': tick - t0, 'mp': mp, 'vel': v0})
            elif hi in (0xA0, 0xB0, 0xE0):
                p += 2
            elif hi in (0xC0, 0xD0):
                p += 1
            elif st == 0xFF:
                if p >= tend:
                    break
                mtype = mid_bytes[p]
                p += 1
                mlen = 0
                while p < tend:
                    b = mid_bytes[p]
                    p += 1
                    mlen = (mlen << 7) | (b & 0x7F)
                    if not (b & 0x80):
                        break
                mdata = mid_bytes[p:p + mlen]
                p += mlen
                if mtype == 0x03 and not t_name:
                    try:
                        t_name = mdata.decode('utf-8').strip()
                    except UnicodeDecodeError:
                        t_name = mdata.decode('latin1', errors='ignore').strip()
                elif mtype == 0x51 and len(mdata) == 3:
                    mpqn = (mdata[0] << 16) | (mdata[1] << 8) | mdata[2]
                    if mpqn > 0:
                        tempos.append((tick, 60000000.0 / mpqn))
                elif mtype == 0x58 and len(mdata) >= 2:
                    time_sigs.append((tick, int(mdata[0]), 2 ** int(mdata[1])))
                elif mtype == 0x59 and len(mdata) >= 2 and key_fifths is None:
                    sf = struct.unpack('b', mdata[:1])[0]
                    if -7 <= sf <= 7:
                        key_fifths = int(sf)
                        key_is_minor = bool(mdata[1] == 1)
            elif st in (0xF0, 0xF7):
                slen = 0
                while p < tend:
                    b = mid_bytes[p]
                    p += 1
                    slen = (slen << 7) | (b & 0x7F)
                    if not (b & 0x80):
                        break
                p += slen
            else:
                p += 1

        tracks.append({'index': ti, 'name': t_name, 'notes': notes})
        pos = tend

    return {
        'format': fmt,
        'tpq': tpq,
        'tracks': tracks,
        'tempos': tempos,
        'time_sigs': time_sigs,
        'key_fifths': key_fifths,
        'key_is_minor': key_is_minor,
    }


# ==============================================================================
# 1. POP909 3-Track Studio Piano Arrangement Importer
# ==============================================================================
def import_pop909_song(
    pop_id: str,
    title: str | None = None,
    artist: str | None = None,
    synced_lyrics: str | None = None,
    max_measures: int = 180,
) -> dict:
    sid = str(pop_id).replace('pop909_', '').zfill(3)
    cat = load_catalog()
    meta = next((x for x in cat['pop909'] if x['popId'] == sid), None)
    s_title = title or (f"{meta['title']} · {meta['artist']}" if meta else f'POP909 #{sid}')

    mid_bytes = _fetch_bytes_with_fallback([f'{b}/{sid}/{sid}.mid' for b in POP909_CDN_BASES])
    beat_txt = _fetch_bytes_with_fallback([f'{b}/{sid}/beat_midi.txt' for b in POP909_CDN_BASES]).decode('utf-8', errors='ignore')
    chord_txt = _fetch_bytes_with_fallback([f'{b}/{sid}/chord_midi.txt' for b in POP909_CDN_BASES]).decode('utf-8', errors='ignore')
    try:
        key_txt = _fetch_bytes_with_fallback([f'{b}/{sid}/key_audio.txt' for b in POP909_CDN_BASES]).decode('utf-8', errors='ignore')
    except Exception:
        key_txt = ''

    parsed_mid = _read_raw_midi_tracks(mid_bytes)
    tpq = parsed_mid['tpq']
    midi_bpm = parsed_mid['tempos'][0][1] if parsed_mid['tempos'] else 96.0
    sec_per_tick = (60.0 / midi_bpm) / tpq

    # Parse beat_midi.txt to find exact pickup tick offset & true musical BPM
    beat_rows = []
    for ln in beat_txt.splitlines():
        parts = ln.split()
        if len(parts) >= 3:
            beat_rows.append((float(parts[0]), float(parts[1]), float(parts[2])))

    downbeats_s = [r[0] for r in beat_rows if r[2] >= 0.5]
    first_db_s = downbeats_s[0] if downbeats_s else (beat_rows[0][0] if beat_rows else 0.0)
    first_db_tick = int(round(first_db_s / sec_per_tick))

    mel_notes = []
    brg_notes = []
    pno_notes = []
    for trk in parsed_mid['tracks']:
        nm = trk['name'].upper()
        if 'MELODY' in nm:
            mel_notes.extend(trk['notes'])
        elif 'BRIDGE' in nm:
            brg_notes.extend(trk['notes'])
        elif 'PIANO' in nm:
            pno_notes.extend(trk['notes'])
        elif trk['notes']:
            pno_notes.extend(trk['notes'])

    all_ticks = [n['tick0'] for n in (mel_notes + brg_notes + pno_notes)]
    min_tick = min(all_ticks) if all_ticks else 0
    bar_ticks = 4 * tpq
    while first_db_tick > min_tick + tpq // 4:
        first_db_tick -= bar_ticks
    first_bar_time_s = max(0.0, first_db_tick * sec_per_tick)

    # Center MELODY into natural right-hand treble singing register [58..79]
    if mel_notes:
        med_mel = float(np.median([n['mp'] for n in mel_notes]))
        mel_shift = 12 * int(round((68.0 - med_mel) / 12.0))
    else:
        mel_shift = 0
    if brg_notes:
        med_brg = float(np.median([n['mp'] for n in brg_notes]))
        brg_shift = 12 * int(round((69.0 - med_brg) / 12.0))
    else:
        brg_shift = 0

    # Key signature from key_audio.txt (e.g. "Ab:maj", "F#:min")
    key_info = None
    for ln in key_txt.splitlines():
        parts = ln.split()
        if len(parts) >= 3 and ':' in parts[2]:
            r_str, m_str = parts[2].split(':', 1)
            t_pc = NOTE_NAME_TO_PC.get(r_str.strip())
            if t_pc is not None:
                is_min = m_str.strip().lower().startswith('min')
                rel_pc = (t_pc + 3) % 12 if is_min else t_pc
                fifths = tr.MAJOR_FIFTHS[rel_pc]
                use_flats = fifths < 0 or ('b' in r_str)
                names = tr.PITCH_CLASSES_FLAT if use_flats else tr.PITCH_CLASSES_SHARP
                key_info = {
                    'tonic_pc': t_pc,
                    'rel_major_tonic_pc': rel_pc,
                    'mode': 'minor' if is_min else 'major',
                    'fifths': fifths,
                    'use_flats': use_flats,
                    'key_name': f"{names[t_pc]} {'Minor' if is_min else 'Major'}",
                    'tonic_name': names[rel_pc],
                }
                break
    if key_info is None:
        key_info = _estimate_key_from_notes([(n['mp'] + mel_shift, n['dur_ticks'] / tpq) for n in (mel_notes or pno_notes)])

    rel_tonic = int(key_info['rel_major_tonic_pc'])
    use_flats = bool(key_info['use_flats'])

    max_tick = max((n['tick0'] + n['dur_ticks'] for n in (mel_notes + brg_notes + pno_notes)), default=bar_ticks * 8)
    n_measures = int(np.clip(math.ceil((max_tick - first_db_tick) / bar_ticks), 4, max_measures))
    total_slots = n_measures * 16
    slot_ticks = tpq // 4  # 16th note = 0.25 beat

    # Parse chord_midi.txt onto half-bars
    raw_chords = []
    for ln in chord_txt.splitlines():
        parts = ln.split()
        if len(parts) >= 3:
            c_obj = _parse_pop909_chord_label(parts[2], use_flats)
            if c_obj:
                raw_chords.append((float(parts[0]), float(parts[1]), c_obj))

    default_tonic_chord = {
        'symbol': (tr.PITCH_CLASSES_FLAT if use_flats else tr.PITCH_CLASSES_SHARP)[key_info['tonic_pc']] + ('m' if key_info['mode'] == 'minor' else ''),
        'root_pc': key_info['tonic_pc'],
        'bass_pc': key_info['tonic_pc'],
        'quality': 'min' if key_info['mode'] == 'minor' else 'maj',
        'intervals': [0, 3, 7] if key_info['mode'] == 'minor' else [0, 4, 7],
    }

    half_bar_chords: list[dict] = []
    prev_ch = default_tonic_chord
    for hb in range(n_measures * 2):
        hb_t0 = first_bar_time_s + hb * 2.0 * (60.0 / midi_bpm)
        hb_t1 = hb_t0 + 2.0 * (60.0 / midi_bpm)
        best_ov = 0.0
        chosen = None
        for c_t0, c_t1, c_obj in raw_chords:
            ov = min(hb_t1, c_t1) - max(hb_t0, c_t0)
            if ov > best_ov:
                best_ov = ov
                chosen = c_obj
        if chosen is None:
            chosen = copy.deepcopy(prev_ch)
        else:
            prev_ch = chosen
        half_bar_chords.append(copy.deepcopy(chosen))
    key_info['half_bar_chords'] = half_bar_chords

    # Rasterize MELODY, BRIDGE, and PIANO onto 16th-note grids
    mel_grid: list[list[tuple[int, int, int]]] = [[] for _ in range(total_slots)]
    brg_grid: list[list[tuple[int, int, int]]] = [[] for _ in range(total_slots)]
    pno_grid: list[list[tuple[int, int, int]]] = [[] for _ in range(total_slots)]

    def _fill_grid(n_list: list[dict], shift: int, grid: list[list[tuple[int, int, int]]], tag_base: int) -> None:
        for idx_n, n in enumerate(n_list):
            s0 = int(round((n['tick0'] - first_db_tick) / slot_ticks))
            dur_s = max(1, int(round(n['dur_ticks'] / slot_ticks)))
            s1 = min(total_slots, s0 + dur_s)
            s0 = max(0, s0)
            mp = int(n['mp']) + shift
            oid = tag_base + idx_n
            for s in range(s0, s1):
                grid[s].append((mp, oid, int(n['vel'])))

    _fill_grid(mel_notes, mel_shift, mel_grid, 100000)
    _fill_grid(brg_notes, brg_shift, brg_grid, 300000)
    _fill_grid(pno_notes, 0, pno_grid, 600000)

    # Build measures & section labels
    arrangements = {'easy': [], 'original': []}
    sections_summary = []
    prev_sec_type = None

    for m_idx in range(n_measures):
        s_base = m_idx * 16
        has_vox = any(bool(mel_grid[s_base + k]) for k in range(16))
        if not has_vox:
            if m_idx < max(2, int(n_measures * 0.16)):
                stype, slbl, dyn = 'intro', '前奏 Intro', 'mp'
            elif m_idx >= int(n_measures * 0.86):
                stype, slbl, dyn = 'outro', '尾奏 Outro', 'mp'
            else:
                stype, slbl, dyn = 'interlude', '间奏 Interlude', 'mf'
        else:
            avg_vel = float(np.mean([v for k in range(16) for _, _, v in (mel_grid[s_base + k] + pno_grid[s_base + k])] or [72]))
            if avg_vel >= 78 and m_idx >= int(n_measures * 0.22):
                stype, slbl, dyn = 'chorus', '副歌 Chorus', 'f'
            else:
                stype, slbl, dyn = 'verse', '主歌 Verse', 'mp'

        smarker = ''
        if stype != prev_sec_type:
            smarker = slbl
            prev_sec_type = stype
            sections_summary.append({
                'measure': m_idx + 1,
                'time_s': round(m_idx * 4.0 * (60.0 / midi_bpm), 4),
                'type': stype,
                'label': slbl,
                'dynamic': dyn,
            })

        ch1 = half_bar_chords[m_idx * 2]
        ch2 = half_bar_chords[m_idx * 2 + 1]

        rh_orig_slots: list[dict | None] = [None] * 16
        rh_easy_slots: list[dict | None] = [None] * 16
        lh_orig_slots: list[dict | None] = [None] * 16

        for k in range(16):
            g_idx = s_base + k
            m_cells = mel_grid[g_idx]
            b_cells = brg_grid[g_idx]
            p_cells = pno_grid[g_idx]

            rh_floor = 60
            if m_cells:
                top_m = max(m_cells, key=lambda x: x[0])
                lead_p, oid, vel = top_m
                while lead_p < 58:
                    lead_p += 12
                while lead_p > 84:
                    lead_p -= 12
                harm = [p for p, _, _ in (m_cells + p_cells) if lead_p - 10 <= p <= lead_p - 3 and p >= 57]
                p_orig = sorted(set([lead_p] + harm[-2:]))
                rh_orig_slots[k] = {'pitches': p_orig, 'onset_id': oid, 'is_interlude': False, 'velocity': max(72, vel)}
                rh_easy_slots[k] = {'pitches': [lead_p], 'onset_id': oid, 'is_interlude': False, 'velocity': max(72, vel)}
                rh_floor = min(p_orig)
            elif b_cells:
                top_b = max(b_cells, key=lambda x: x[0])
                lead_p, oid, vel = top_b
                while lead_p < 58:
                    lead_p += 12
                while lead_p > 84:
                    lead_p -= 12
                harm = [p for p, _, _ in (b_cells + p_cells) if lead_p - 10 <= p <= lead_p - 3 and p >= 57]
                rh_orig_slots[k] = {'pitches': sorted(set([lead_p] + harm[-1:])), 'onset_id': oid, 'is_interlude': True, 'velocity': vel}
                rh_easy_slots[k] = {'pitches': [lead_p], 'onset_id': oid, 'is_interlude': True, 'velocity': vel}
                rh_floor = lead_p
            else:
                hi_pno = [(p, o, v) for p, o, v in p_cells if p >= 60]
                if hi_pno:
                    top_p = max(hi_pno, key=lambda x: x[0])
                    lead_p, oid, vel = top_p
                    harm = [p for p, _, _ in hi_pno if lead_p - 10 <= p <= lead_p - 3]
                    rh_orig_slots[k] = {'pitches': sorted(set([lead_p] + harm[-1:])), 'onset_id': oid, 'is_interlude': True, 'velocity': vel}
                    rh_easy_slots[k] = {'pitches': [lead_p], 'onset_id': oid, 'is_interlude': True, 'velocity': vel}
                    rh_floor = lead_p

            lo_pno = [(p, o, v) for p, o, v in p_cells if 34 <= p <= min(62, rh_floor - 2)]
            if lo_pno:
                lo_sorted = sorted(lo_pno, key=lambda x: x[0])
                bass_p = lo_sorted[0][0]
                kept = [p for p, _, _ in lo_sorted if p - bass_p <= 12][:3]
                oid_lh = lo_sorted[0][1] * 31 + lo_sorted[-1][1]
                vel_lh = int(np.mean([v for _, _, v in lo_sorted]))
                lh_orig_slots[k] = {'pitches': kept, 'onset_id': oid_lh, 'velocity': min(84, vel_lh)}

        rh_orig_evs = _slots_to_measure_events(rh_orig_slots, rel_tonic, use_flats, is_rh=True)
        rh_easy_evs = _slots_to_measure_events(rh_easy_slots, rel_tonic, use_flats, is_rh=True)
        lh_easy_evs = _build_easy_lh_from_chord(ch1, ch2, rel_tonic, use_flats)
        if any(x is not None for x in lh_orig_slots):
            lh_orig_evs = _slots_to_measure_events(lh_orig_slots, rel_tonic, use_flats, is_rh=False)
        else:
            lh_orig_evs = copy.deepcopy(lh_easy_evs)

        bar_t0 = round(m_idx * 4.0 * (60.0 / midi_bpm), 4)
        ch_pair = [
            {'beat': 0.0, **ch1},
            {'beat': 2.0, **ch2},
        ]
        arrangements['original'].append({
            'measure_number': m_idx + 1,
            'start_time_s': bar_t0,
            'section_type': stype,
            'section_marker': smarker,
            'dynamic': dyn,
            'pedal': True,
            'chords': copy.deepcopy(ch_pair),
            'right_hand': rh_orig_evs,
            'left_hand': lh_orig_evs,
        })
        arrangements['easy'].append({
            'measure_number': m_idx + 1,
            'start_time_s': bar_t0,
            'section_type': stype,
            'section_marker': smarker,
            'dynamic': dyn,
            'pedal': True,
            'chords': copy.deepcopy(ch_pair),
            'right_hand': rh_easy_evs,
            'left_hand': lh_easy_evs,
        })

    # Align synced LRC lyrics if provided (using first_bar_time_s offset so vocal lines hit exact sung bars!)
    custom_lines = [ln.strip() for ln in synced_lyrics.splitlines() if ln.strip()] if synced_lyrics else None
    for diff in ('easy', 'original'):
        if custom_lines or any(k in s_title for k in tr.SONG_LRC_DB):
            tr.assign_lyrics_to_measures(
                arrangements[diff],
                s_title,
                custom_phrases=custom_lines,
                start_s=first_bar_time_s,
                first_beat_s=0.0,
                beat_dur_s=60.0 / midi_bpm,
                allow_16th_split=False,
            )
        else:
            tr.assign_ergonomic_rh_fingering_dp(arrangements[diff])

    return {
        'title': s_title,
        'schema_version': 4,
        'source_path': '',
        'start_s': 0.0,
        'duration_s': round(n_measures * 4.0 * (60.0 / midi_bpm), 2),
        'bpm': round(float(midi_bpm), 1),
        'beat_dur_s': 60.0 / midi_bpm,
        'first_beat_s': 0.0,
        'n_measures': n_measures,
        'key': key_info,
        'sections': sections_summary,
        'arrangements': arrangements,
    }


# ==============================================================================
# 2. General Lossless Full-Song Two-Hand MIDI Importer (.mid / .midi)
# ==============================================================================
def parse_midi_bytes_to_score(
    mid_bytes: bytes,
    fallback_title: str = 'Imported MIDI Score',
    max_measures: int = 200,
) -> dict:
    parsed = _read_raw_midi_tracks(mid_bytes)
    tpq = parsed['tpq']
    bpm_vals = [b for _, b in parsed['tempos'] if 35.0 <= b <= 220.0]
    bpm = float(np.median(bpm_vals)) if bpm_vals else 96.0
    # Normalize compound/slow beat markings into comfortable reading BPM [60..148]
    if bpm < 52.0:
        bpm *= 2.0
    elif bpm > 168.0:
        bpm *= 0.5
    beat_dur_s = 60.0 / bpm

    note_tracks = [t for t in parsed['tracks'] if t['notes']]
    if not note_tracks:
        raise ValueError('MIDI 文件中未检测到可演奏的音符轨道')

    # Check if POP909 3-track layout (MELODY + PIANO) was uploaded locally
    trk_names_up = {t['name'].upper() for t in note_tracks}
    rh_raw: list[dict] = []
    lh_raw: list[dict] = []

    if 'MELODY' in trk_names_up and 'PIANO' in trk_names_up:
        for t in note_tracks:
            un = t['name'].upper()
            if 'MELODY' in un or 'BRIDGE' in un:
                med = float(np.median([n['mp'] for n in t['notes']]))
                sh = 12 * int(round((68.0 - med) / 12.0))
                for n in t['notes']:
                    rh_raw.append({**n, 'mp': n['mp'] + sh, 'is_interlude': 'BRIDGE' in un})
            else:
                for n in t['notes']:
                    (lh_raw if n['mp'] < 60 else rh_raw).append({**n, 'is_interlude': True})
    else:
        named_rh = [t for t in note_tracks if any(w in t['name'].lower() for w in ('right', 'treble', 'melody', 'rh', 'vocal', 'lead'))]
        named_lh = [t for t in note_tracks if any(w in t['name'].lower() for w in ('left', 'bass', 'lh', 'accomp'))]
        if named_rh and named_lh:
            for t in named_rh:
                rh_raw.extend(t['notes'])
            for t in named_lh:
                lh_raw.extend(t['notes'])
        elif len(note_tracks) >= 2:
            # Sort tracks by median pitch: highest pitch track(s) -> RH, lower -> LH
            by_med = sorted(note_tracks, key=lambda t: float(np.median([n['mp'] for n in t['notes']])), reverse=True)
            rh_raw.extend(by_med[0]['notes'])
            for t in by_med[1:]:
                for n in t['notes']:
                    if n['mp'] >= 64 and float(np.median([x['mp'] for x in t['notes']])) >= 62:
                        rh_raw.append(n)
                    else:
                        lh_raw.append(n)
        else:
            for n in note_tracks[0]['notes']:
                (rh_raw if n['mp'] >= 60 else lh_raw).append(n)

    all_notes = rh_raw + lh_raw
    min_tick = min(n['tick0'] for n in all_notes)
    bar_ticks = 4 * tpq
    base_tick = (min_tick // bar_ticks) * bar_ticks
    max_tick = max(n['tick0'] + n['dur_ticks'] for n in all_notes)
    n_measures = int(np.clip(math.ceil((max_tick - base_tick) / bar_ticks), 4, max_measures))
    total_slots = n_measures * 16
    slot_ticks = max(1, tpq // 4)

    key_info = _estimate_key_from_notes(
        [(n['mp'], n['dur_ticks'] / tpq) for n in all_notes[:800]],
        fifths_hint=parsed['key_fifths'],
        is_minor_hint=parsed['key_is_minor'],
    )
    rel_tonic = int(key_info['rel_major_tonic_pc'])
    use_flats = bool(key_info['use_flats'])

    rh_grid: list[list[tuple[int, int, int, bool]]] = [[] for _ in range(total_slots)]
    lh_grid: list[list[tuple[int, int, int]]] = [[] for _ in range(total_slots)]

    for idx_n, n in enumerate(rh_raw):
        s0 = int(round((n['tick0'] - base_tick) / slot_ticks))
        dur_s = max(1, int(round(n['dur_ticks'] / slot_ticks)))
        s1 = min(total_slots, s0 + dur_s)
        s0 = max(0, s0)
        for s in range(s0, s1):
            rh_grid[s].append((int(n['mp']), 10000 + idx_n, int(n['vel']), bool(n.get('is_interlude', False))))

    for idx_n, n in enumerate(lh_raw):
        s0 = int(round((n['tick0'] - base_tick) / slot_ticks))
        dur_s = max(1, int(round(n['dur_ticks'] / slot_ticks)))
        s1 = min(total_slots, s0 + dur_s)
        s0 = max(0, s0)
        for s in range(s0, s1):
            lh_grid[s].append((int(n['mp']), 50000 + idx_n, int(n['vel'])))

    title = fallback_title
    for t in parsed['tracks']:
        if t['index'] == 0 and t['name'] and len(t['name']) >= 2 and not fallback_title.startswith(('致爱丽丝', '月光', '悲怆', '土耳其', '平均律', '幻想', '雨滴', '爱之梦', '梦幻曲', '四季')):
            title = f"{fallback_title} ({t['name']})" if t['name'].lower() not in fallback_title.lower() else fallback_title
            break

    arrangements = {'easy': [], 'original': []}
    sections_summary = []
    half_bar_chords = []

    for m_idx in range(n_measures):
        s_base = m_idx * 16
        # Infer half-bar chords from active pitches
        bar_chords = []
        for hb in range(2):
            pc_w = np.zeros(12, dtype=np.float64)
            bass_cands = []
            for k in range(hb * 8, (hb + 1) * 8):
                for mp, _, _, _ in rh_grid[s_base + k]:
                    pc_w[mp % 12] += 1.0
                for mp, _, _ in lh_grid[s_base + k]:
                    pc_w[mp % 12] += 1.25
                    bass_cands.append(mp)
            b_hint = (min(bass_cands) % 12) if bass_cands else None
            ch_obj = _infer_chord_from_pcs(pc_w, b_hint, use_flats)
            half_bar_chords.append(ch_obj)
            bar_chords.append({'beat': hb * 2.0, **ch_obj})

        rh_orig_slots: list[dict | None] = [None] * 16
        rh_easy_slots: list[dict | None] = [None] * 16
        lh_orig_slots: list[dict | None] = [None] * 16

        for k in range(16):
            rc = rh_grid[s_base + k]
            if rc:
                rc_sorted = sorted(rc, key=lambda x: x[0])
                lead_p, oid_top, vel_top, is_inst = rc_sorted[-1]
                p_list = _clamp_hand_pitches([x[0] for x in rc_sorted], is_rh=True)
                oid_comb = rc_sorted[0][1] * 17 + oid_top
                rh_orig_slots[k] = {'pitches': p_list, 'onset_id': oid_comb, 'is_interlude': is_inst, 'velocity': vel_top}
                rh_easy_slots[k] = {'pitches': [max(p_list)], 'onset_id': oid_top, 'is_interlude': is_inst, 'velocity': vel_top}

            lc = lh_grid[s_base + k]
            if lc:
                lc_sorted = sorted(lc, key=lambda x: x[0])
                p_lh = _clamp_hand_pitches([x[0] for x in lc_sorted], is_rh=False)
                oid_lh = lc_sorted[0][1] * 17 + lc_sorted[-1][1]
                vel_lh = int(np.mean([x[2] for x in lc_sorted]))
                lh_orig_slots[k] = {'pitches': p_lh, 'onset_id': oid_lh, 'velocity': vel_lh}

        rh_orig_evs = _slots_to_measure_events(rh_orig_slots, rel_tonic, use_flats, is_rh=True)
        rh_easy_evs = _slots_to_measure_events(rh_easy_slots, rel_tonic, use_flats, is_rh=True)
        lh_easy_evs = _build_easy_lh_from_chord(bar_chords[0], bar_chords[1], rel_tonic, use_flats)
        lh_orig_evs = _slots_to_measure_events(lh_orig_slots, rel_tonic, use_flats, is_rh=False) if any(lh_orig_slots) else copy.deepcopy(lh_easy_evs)

        smarker = ''
        stype = 'verse'
        dyn = 'mf'
        if m_idx == 0:
            smarker, stype, dyn = '主题 Theme A', 'intro', 'mp'
        elif m_idx % 16 == 0:
            sec_letter = chr(ord('A') + min(7, m_idx // 16))
            smarker, stype, dyn = f'段落 Section {sec_letter}', ('chorus' if (m_idx // 16) % 2 == 1 else 'verse'), ('f' if (m_idx // 16) % 2 == 1 else 'mf')
        if smarker:
            sections_summary.append({
                'measure': m_idx + 1,
                'time_s': round(m_idx * 4.0 * beat_dur_s, 4),
                'type': stype,
                'label': smarker,
                'dynamic': dyn,
            })

        bar_t0 = round(m_idx * 4.0 * beat_dur_s, 4)
        arrangements['original'].append({
            'measure_number': m_idx + 1,
            'start_time_s': bar_t0,
            'section_type': stype,
            'section_marker': smarker,
            'dynamic': dyn,
            'pedal': True,
            'chords': copy.deepcopy(bar_chords),
            'right_hand': rh_orig_evs,
            'left_hand': lh_orig_evs,
        })
        arrangements['easy'].append({
            'measure_number': m_idx + 1,
            'start_time_s': bar_t0,
            'section_type': stype,
            'section_marker': smarker,
            'dynamic': dyn,
            'pedal': True,
            'chords': copy.deepcopy(bar_chords),
            'right_hand': rh_easy_evs,
            'left_hand': lh_easy_evs,
        })

    key_info['half_bar_chords'] = half_bar_chords
    for diff in ('easy', 'original'):
        tr.assign_ergonomic_rh_fingering_dp(arrangements[diff])

    return {
        'title': title,
        'schema_version': 4,
        'source_path': '',
        'start_s': 0.0,
        'duration_s': round(n_measures * 4.0 * beat_dur_s, 2),
        'bpm': round(bpm, 1),
        'beat_dur_s': beat_dur_s,
        'first_beat_s': 0.0,
        'n_measures': n_measures,
        'key': key_info,
        'sections': sections_summary,
        'arrangements': arrangements,
    }


# ==============================================================================
# 3. Full-Song Uncompressed MusicXML & Compressed .mxl (ZIP) Importer
# ==============================================================================
def extract_xml_from_mxl_bytes(raw_bytes: bytes) -> str:
    if raw_bytes[:4] == b'PK\x03\x04':
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as z:
            target_entry = None
            if 'META-INF/container.xml' in z.namelist():
                c_root = ET.fromstring(z.read('META-INF/container.xml'))
                for rf in c_root.iter():
                    if rf.tag.endswith('rootfile') and rf.attrib.get('full-path'):
                        fp = rf.attrib['full-path']
                        if fp in z.namelist() and fp.lower().endswith(('.xml', '.musicxml')):
                            target_entry = fp
                            break
            if not target_entry:
                xml_cands = [n for n in z.namelist() if n.lower().endswith(('.musicxml', '.xml')) and not n.startswith('META-INF/')]
                if not xml_cands:
                    raise ValueError('.mxl 压缩包内未找到有效的 MusicXML 文件')
                target_entry = xml_cands[0]
            return z.read(target_entry).decode('utf-8', errors='replace')
    return raw_bytes.decode('utf-8', errors='replace')


def parse_musicxml_to_score(
    raw_bytes_or_text: bytes | str,
    fallback_title: str = 'Imported MusicXML Score',
    max_measures: int = 200,
) -> dict:
    xml_text = extract_xml_from_mxl_bytes(raw_bytes_or_text) if isinstance(raw_bytes_or_text, bytes) else raw_bytes_or_text
    # Strip default XML namespace for clean ElementTree queries
    xml_clean = re.sub(r'\sxmlns="[^"]+"', '', xml_text, count=1)
    root = ET.fromstring(xml_clean)

    title = fallback_title
    for tag in ('work/work-title', 'movement-title', 'credit/credit-words'):
        el = root.find(tag)
        if el is not None and el.text and el.text.strip():
            title = el.text.strip()
            break

    fifths_el = root.find('.//key/fifths')
    fifths = int(fifths_el.text.strip()) if (fifths_el is not None and fifths_el.text and fifths_el.text.strip().lstrip('-').isdigit()) else 0
    bpm = 92.0
    for snd in root.findall('.//sound'):
        if snd.attrib.get('tempo'):
            try:
                bpm = float(snd.attrib['tempo'])
                break
            except ValueError:
                pass
    bpm = float(np.clip(bpm, 44.0, 188.0))
    beat_dur_s = 60.0 / bpm

    key_info = _estimate_key_from_notes([], fifths_hint=fifths)
    rel_tonic = int(key_info['rel_major_tonic_pc'])
    use_flats = bool(key_info['use_flats'])

    parts = root.findall('part')
    if not parts:
        raise ValueError('MusicXML 中未找到任何声部 (<part>)')

    rh_part = parts[0]
    lh_part = parts[1] if len(parts) >= 2 else None
    rh_measures_xml = rh_part.findall('measure')[:max_measures]
    lh_measures_xml = lh_part.findall('measure')[:max_measures] if lh_part is not None else []
    n_measures = len(rh_measures_xml)
    if n_measures == 0:
        raise ValueError('MusicXML 中未找到任何小节 (<measure>)')

    step_semi = {'C': 0, 'D': 2, 'E': 4, 'F': 5, 'G': 7, 'A': 9, 'B': 11}
    arrangements = {'easy': [], 'original': []}
    sections_summary = []
    half_bar_chords = []
    divisions_1 = 4
    divisions_2 = 4
    onset_seq = 1

    def _extract_part_measure(m_el: ET.Element, cur_div: int, force_hand: str | None) -> tuple[int, list[dict], list[dict], list[tuple[float, dict]]]:
        nonlocal onset_seq
        div_el = m_el.find('attributes/divisions')
        if div_el is not None and div_el.text and div_el.text.strip().isdigit():
            cur_div = max(1, int(div_el.text.strip()))
        tick_cursor = 0
        last_onset_tick_rh = 0
        last_onset_tick_lh = 0
        last_oid_rh = 0
        last_oid_lh = 0
        rh_notes = []
        lh_notes = []
        harmonies = []

        for child in m_el:
            if child.tag == 'backup':
                d_txt = child.findtext('duration') or '0'
                tick_cursor = max(0, tick_cursor - int(float(d_txt)))
            elif child.tag == 'forward':
                d_txt = child.findtext('duration') or '0'
                tick_cursor += int(float(d_txt))
            elif child.tag == 'harmony':
                r_step = (child.findtext('root/root-step') or '').strip()
                r_alt = int(float(child.findtext('root/root-alter') or '0'))
                kind_txt = (child.findtext('kind') or 'major').strip().lower()
                if r_step in step_semi:
                    rpc = (step_semi[r_step] + r_alt) % 12
                    q = 'm7' if 'minor-seventh' in kind_txt else ('maj7' if 'major-seventh' in kind_txt else ('7' if 'dominant' in kind_txt else ('min' if 'minor' in kind_txt else 'maj')))
                    ivs = [0, 3, 7] if 'min' in q else [0, 4, 7]
                    names = tr.PITCH_CLASSES_FLAT if use_flats else tr.PITCH_CLASSES_SHARP
                    harmonies.append((tick_cursor / cur_div, {
                        'symbol': tr._format_chord_symbol(rpc, q, rpc, names),
                        'root_pc': rpc, 'bass_pc': rpc, 'quality': q, 'intervals': ivs,
                    }))
            elif child.tag == 'note':
                if child.find('grace') is not None:
                    continue
                is_rest = child.find('rest') is not None
                is_chord = child.find('chord') is not None
                dur_ticks = int(float(child.findtext('duration') or str(cur_div)))
                dur_beats = max(0.25, dur_ticks / cur_div)
                staff_txt = (child.findtext('staff') or '').strip()

                mp = 60
                if not is_rest:
                    st_c = (child.findtext('pitch/step') or 'C').strip()
                    oct_c = int(child.findtext('pitch/octave') or '4')
                    alt_c = int(float(child.findtext('pitch/alter') or '0'))
                    mp = (oct_c + 1) * 12 + step_semi.get(st_c, 0) + alt_c

                if force_hand:
                    hand = force_hand
                elif staff_txt == '2':
                    hand = 'lh'
                elif staff_txt == '1':
                    hand = 'rh'
                else:
                    hand = 'lh' if (not is_rest and mp < 58) else 'rh'

                lyr_txt = ''
                for l_el in child.findall('lyric/text'):
                    if l_el.text and l_el.text.strip() and not re.match(r'^[0-9#b\',.\-]+$', l_el.text.strip()):
                        lyr_txt = l_el.text.strip()
                        break

                if is_chord:
                    b0 = (last_onset_tick_rh if hand == 'rh' else last_onset_tick_lh) / cur_div
                    oid = last_oid_rh if hand == 'rh' else last_oid_lh
                    if not is_rest:
                        (rh_notes if hand == 'rh' else lh_notes).append({
                            'beat0': b0, 'dur': dur_beats, 'mp': mp, 'oid': oid, 'lyric': lyr_txt,
                        })
                else:
                    b0 = tick_cursor / cur_div
                    onset_seq += 1
                    oid = onset_seq
                    if hand == 'rh':
                        last_onset_tick_rh, last_oid_rh = tick_cursor, oid
                    else:
                        last_onset_tick_lh, last_oid_lh = tick_cursor, oid
                    if not is_rest:
                        (rh_notes if hand == 'rh' else lh_notes).append({
                            'beat0': b0, 'dur': dur_beats, 'mp': mp, 'oid': oid, 'lyric': lyr_txt,
                        })
                    tick_cursor += dur_ticks

        return cur_div, rh_notes, lh_notes, harmonies

    for m_idx in range(n_measures):
        divisions_1, rh_n1, lh_n1, harms1 = _extract_part_measure(
            rh_measures_xml[m_idx], divisions_1, 'rh' if lh_part is not None else None
        )
        lh_n2 = []
        if lh_part is not None and m_idx < len(lh_measures_xml):
            divisions_2, _, lh_n2, _ = _extract_part_measure(lh_measures_xml[m_idx], divisions_2, 'lh')
        all_lh_n = lh_n1 + lh_n2

        rh_orig_slots: list[dict | None] = [None] * 16
        rh_easy_slots: list[dict | None] = [None] * 16
        lh_orig_slots: list[dict | None] = [None] * 16

        rh_slot_bucket: list[list[dict]] = [[] for _ in range(16)]
        lh_slot_bucket: list[list[dict]] = [[] for _ in range(16)]

        for n in rh_n1:
            s0 = int(round(n['beat0'] * 4.0))
            ds = max(1, int(round(n['dur'] * 4.0)))
            if s0 >= 16:
                continue
            for s in range(max(0, s0), min(16, s0 + ds)):
                rh_slot_bucket[s].append({**n, 'is_head': s == max(0, s0)})

        for n in all_lh_n:
            s0 = int(round(n['beat0'] * 4.0))
            ds = max(1, int(round(n['dur'] * 4.0)))
            if s0 >= 16:
                continue
            for s in range(max(0, s0), min(16, s0 + ds)):
                lh_slot_bucket[s].append(n)

        for k in range(16):
            if rh_slot_bucket[k]:
                bs = sorted(rh_slot_bucket[k], key=lambda x: x['mp'])
                p_list = _clamp_hand_pitches([x['mp'] for x in bs], is_rh=True)
                oid = bs[0]['oid'] * 13 + bs[-1]['oid']
                lyr = next((x['lyric'] for x in bs if x.get('is_head') and x.get('lyric')), '')
                rh_orig_slots[k] = {'pitches': p_list, 'onset_id': oid, 'is_interlude': False, 'velocity': 80, 'lyric': lyr}
                rh_easy_slots[k] = {'pitches': [max(p_list)], 'onset_id': bs[-1]['oid'], 'is_interlude': False, 'velocity': 80, 'lyric': lyr}
            if lh_slot_bucket[k]:
                ls = sorted(lh_slot_bucket[k], key=lambda x: x['mp'])
                p_lh = _clamp_hand_pitches([x['mp'] for x in ls], is_rh=False)
                oid_lh = ls[0]['oid'] * 13 + ls[-1]['oid']
                lh_orig_slots[k] = {'pitches': p_lh, 'onset_id': oid_lh, 'velocity': 64}

        bar_chords = []
        for hb in range(2):
            explicit = next((c for b_pos, c in harms1 if hb * 2.0 - 0.5 <= b_pos < (hb + 1) * 2.0 - 0.1), None)
            if explicit:
                ch_obj = copy.deepcopy(explicit)
            else:
                pc_w = np.zeros(12, dtype=np.float64)
                bass_c = []
                for k in range(hb * 8, (hb + 1) * 8):
                    for x in rh_slot_bucket[k]:
                        pc_w[x['mp'] % 12] += 1.0
                    for x in lh_slot_bucket[k]:
                        pc_w[x['mp'] % 12] += 1.3
                        bass_c.append(x['mp'])
                ch_obj = _infer_chord_from_pcs(pc_w, (min(bass_c) % 12) if bass_c else None, use_flats)
            half_bar_chords.append(ch_obj)
            bar_chords.append({'beat': hb * 2.0, **ch_obj})

        rh_orig_evs = _slots_to_measure_events(rh_orig_slots, rel_tonic, use_flats, is_rh=True)
        rh_easy_evs = _slots_to_measure_events(rh_easy_slots, rel_tonic, use_flats, is_rh=True)
        lh_easy_evs = _build_easy_lh_from_chord(bar_chords[0], bar_chords[1], rel_tonic, use_flats)
        lh_orig_evs = _slots_to_measure_events(lh_orig_slots, rel_tonic, use_flats, is_rh=False) if any(lh_orig_slots) else copy.deepcopy(lh_easy_evs)

        smarker = '主题 Theme A' if m_idx == 0 else (f"段落 Section {chr(ord('A') + min(7, m_idx // 16))}" if m_idx % 16 == 0 else '')
        stype = 'intro' if m_idx == 0 else ('chorus' if (m_idx // 16) % 2 == 1 else 'verse')
        dyn = 'mp' if m_idx == 0 else ('f' if stype == 'chorus' else 'mf')
        if smarker:
            sections_summary.append({
                'measure': m_idx + 1,
                'time_s': round(m_idx * 4.0 * beat_dur_s, 4),
                'type': stype,
                'label': smarker,
                'dynamic': dyn,
            })

        bar_t0 = round(m_idx * 4.0 * beat_dur_s, 4)
        arrangements['original'].append({
            'measure_number': m_idx + 1, 'start_time_s': bar_t0, 'section_type': stype,
            'section_marker': smarker, 'dynamic': dyn, 'pedal': True,
            'chords': copy.deepcopy(bar_chords), 'right_hand': rh_orig_evs, 'left_hand': lh_orig_evs,
        })
        arrangements['easy'].append({
            'measure_number': m_idx + 1, 'start_time_s': bar_t0, 'section_type': stype,
            'section_marker': smarker, 'dynamic': dyn, 'pedal': True,
            'chords': copy.deepcopy(bar_chords), 'right_hand': rh_easy_evs, 'left_hand': lh_easy_evs,
        })

    key_info['half_bar_chords'] = half_bar_chords
    for diff in ('easy', 'original'):
        tr.assign_ergonomic_rh_fingering_dp(arrangements[diff])

    return {
        'title': title,
        'schema_version': 4,
        'source_path': '',
        'start_s': 0.0,
        'duration_s': round(n_measures * 4.0 * beat_dur_s, 2),
        'bpm': round(bpm, 1),
        'beat_dur_s': beat_dur_s,
        'first_beat_s': 0.0,
        'n_measures': n_measures,
        'key': key_info,
        'sections': sections_summary,
        'arrangements': arrangements,
    }


# ==============================================================================
# 4. ABC Music Notation Importer (.abc)
# ==============================================================================
ABC_KEY_MAP: dict[str, tuple[int, int, str, int]] = {
    'C': (0, 0, 'major', 0), 'G': (7, 7, 'major', 1), 'D': (2, 2, 'major', 2), 'A': (9, 9, 'major', 3),
    'E': (4, 4, 'major', 4), 'B': (11, 11, 'major', 5), 'F': (5, 5, 'major', -1), 'BB': (10, 10, 'major', -2),
    'EB': (3, 3, 'major', -3), 'AB': (8, 8, 'major', -4),
    'AM': (9, 0, 'minor', 0), 'AMIN': (9, 0, 'minor', 0), 'ADOR': (9, 7, 'minor', 1),
    'EM': (4, 7, 'minor', 1), 'EMIN': (4, 7, 'minor', 1), 'EDOR': (4, 2, 'minor', 2),
    'BM': (11, 2, 'minor', 2), 'BMIN': (11, 2, 'minor', 2),
    'DM': (2, 5, 'minor', -1), 'DMIN': (2, 5, 'minor', -1), 'DDOR': (2, 0, 'minor', 0),
    'GM': (7, 10, 'minor', -2), 'GMIN': (7, 10, 'minor', -2),
    'CM': (0, 3, 'minor', -3), 'CMIN': (0, 3, 'minor', -3),
}

SHARP_ORDER = ['F', 'C', 'G', 'D', 'A', 'E', 'B']
FLAT_ORDER = ['B', 'E', 'A', 'D', 'G', 'C', 'F']


def parse_abc_to_score(abc_text: str, fallback_title: str = 'Imported ABC Tune', max_measures: int = 160) -> dict:
    title = fallback_title
    composer = ''
    unit_beats = 0.5  # L:1/8 -> 0.5 quarter-note beats
    bpm = 96.0
    key_str = 'C'
    body_lines = []

    for raw_ln in abc_text.splitlines():
        ln = raw_ln.split('%', 1)[0].strip()
        if not ln:
            continue
        if len(ln) >= 2 and ln[1] == ':' and ln[0].isalpha():
            hdr, val = ln[0].upper(), ln[2:].strip()
            if hdr == 'T' and title == fallback_title and val:
                title = val
            elif hdr == 'C' and val:
                composer = val
            elif hdr == 'L' and '/' in val:
                n_s, d_s = val.split('/', 1)
                unit_beats = 4.0 * float(n_s) / float(d_s)
            elif hdr == 'Q':
                m_q = re.search(r'(\d+)\s*$', val)
                if m_q:
                    bpm = float(np.clip(float(m_q.group(1)), 48.0, 176.0))
            elif hdr == 'K' and val:
                key_str = val.split()[0]
        else:
            body_lines.append(ln)

    if composer and composer not in title:
        title = f'{title} · {composer}'

    k_up = key_str.upper()
    t_pc, rel_pc, mode, fifths = ABC_KEY_MAP.get(k_up, ABC_KEY_MAP.get(k_up[:2], (0, 0, 'major', 0)))
    use_flats = fifths < 0
    names = tr.PITCH_CLASSES_FLAT if use_flats else tr.PITCH_CLASSES_SHARP
    key_info = {
        'tonic_pc': t_pc, 'rel_major_tonic_pc': rel_pc, 'mode': mode,
        'fifths': fifths, 'use_flats': use_flats,
        'key_name': f"{names[t_pc]} {'Minor' if mode == 'minor' else 'Major'}",
        'tonic_name': names[rel_pc],
    }

    key_acc: dict[str, int] = {}
    if fifths > 0:
        for s in SHARP_ORDER[:fifths]:
            key_acc[s] = 1
    elif fifths < 0:
        for s in FLAT_ORDER[:-fifths]:
            key_acc[s] = -1

    body = ' '.join(body_lines)
    token_re = re.compile(r'"([^"]+)"|(\^{1,2}|_{1,2}|=)?([A-Ga-gzZ])([,\']*)(\d*(?:/\d*)?)([<>]?)')
    step_base = {'C': 0, 'D': 2, 'E': 4, 'F': 5, 'G': 7, 'A': 9, 'B': 11}

    seq_events: list[dict] = []
    cur_beat = 0.0
    cur_chord: dict | None = None
    chord_timeline: list[tuple[float, dict]] = []
    broken_mult = 1.0
    oid = 1

    for m in token_re.finditer(body):
        ch_quote, acc_s, pitch_ch, oct_mod, dur_mod, brk = m.groups()
        if ch_quote:
            c_parsed = _parse_pop909_chord_label(ch_quote.replace('m', ':min') if (len(ch_quote) >= 2 and ch_quote[1] == 'm' and ':' not in ch_quote) else ch_quote, use_flats)
            if c_parsed:
                cur_chord = c_parsed
                chord_timeline.append((cur_beat, c_parsed))
            continue
        if not pitch_ch:
            continue

        mult = 1.0
        if dur_mod:
            if '/' in dur_mod:
                num_s, den_s = dur_mod.split('/', 1)
                num_v = float(num_s) if num_s else 1.0
                den_v = float(den_s) if den_s else 2.0
                mult = num_v / den_v
            else:
                mult = float(dur_mod)
        dur_b = max(0.25, unit_beats * mult * broken_mult)
        broken_mult = 1.0
        if brk == '>':
            dur_b *= 1.5
            broken_mult = 0.5
        elif brk == '<':
            dur_b *= 0.5
            broken_mult = 1.5

        if pitch_ch in ('z', 'Z'):
            cur_beat += dur_b
            continue

        step_u = pitch_ch.upper()
        oct_v = 5 if pitch_ch.islower() else 4
        oct_v += oct_mod.count("'") - oct_mod.count(',')
        if acc_s == '^':
            alt = 1
        elif acc_s == '^^':
            alt = 2
        elif acc_s == '_':
            alt = -1
        elif acc_s == '__':
            alt = -2
        elif acc_s == '=':
            alt = 0
        else:
            alt = key_acc.get(step_u, 0)
        mp = (oct_v + 1) * 12 + step_base[step_u] + alt
        while mp < 58:
            mp += 12
        while mp > 84:
            mp -= 12

        oid += 1
        seq_events.append({'beat0': cur_beat, 'dur': dur_b, 'mp': mp, 'oid': oid})
        cur_beat += dur_b

    if not seq_events:
        raise ValueError('ABC 乐谱中未解析到有效音符')

    n_measures = int(np.clip(math.ceil(cur_beat / 4.0), 4, max_measures))
    total_slots = n_measures * 16
    rh_slots_all: list[dict | None] = [None] * total_slots
    for ev in seq_events:
        s0 = int(round(ev['beat0'] * 4.0))
        ds = max(1, int(round(ev['dur'] * 4.0)))
        for s in range(max(0, s0), min(total_slots, s0 + ds)):
            rh_slots_all[s] = {'pitches': [ev['mp']], 'onset_id': ev['oid'], 'is_interlude': False, 'velocity': 80}

    beat_dur_s = 60.0 / bpm
    arrangements = {'easy': [], 'original': []}
    sections_summary = []
    half_bar_chords = []

    for m_idx in range(n_measures):
        s_base = m_idx * 16
        bar_rh_slots = rh_slots_all[s_base:s_base + 16]
        bar_chords = []
        for hb in range(2):
            hb_b0 = m_idx * 4.0 + hb * 2.0
            explicit = None
            for cb, cc in chord_timeline:
                if cb <= hb_b0 + 0.5:
                    explicit = cc
            if explicit:
                ch_obj = copy.deepcopy(explicit)
            else:
                pc_w = np.zeros(12, dtype=np.float64)
                for k in range(hb * 8, (hb + 1) * 8):
                    if bar_rh_slots[k]:
                        pc_w[bar_rh_slots[k]['pitches'][0] % 12] += 1.0
                ch_obj = _infer_chord_from_pcs(pc_w, t_pc if hb == 0 and m_idx == 0 else None, use_flats)
            half_bar_chords.append(ch_obj)
            bar_chords.append({'beat': hb * 2.0, **ch_obj})

        rh_evs = _slots_to_measure_events(bar_rh_slots, rel_pc, use_flats, is_rh=True)
        lh_easy_evs = _build_easy_lh_from_chord(bar_chords[0], bar_chords[1], rel_pc, use_flats)

        # Build lyrical eighth-note folk arpeggio for Original mode LH
        lh_orig_evs = []
        for hb_i, ch in enumerate(bar_chords):
            b0 = hb_i * 2.0
            bass_m = 36 + int(ch['bass_pc'])
            if bass_m < 38:
                bass_m += 12
            fifth_m = bass_m + 7
            oct_m = bass_m + 12
            for off, dur_l, mp_l, fn, vl in (
                (0.0, 0.5, bass_m, 5, 64),
                (0.5, 0.5, fifth_m, 2, 56),
                (1.0, 0.5, oct_m, 1, 60),
                (1.5, 0.5, fifth_m, 2, 55),
            ):
                nn, jp, _, _ = tr.midi_to_note_name_and_jianpu(mp_l, rel_pc, use_flats)
                lh_orig_evs.append({
                    'is_rest': False, 'beat_start': round(b0 + off, 4), 'duration_beats': dur_l,
                    'pitches': [mp_l], 'lead_pitch': mp_l, 'note_name': nn, 'jianpu': jp,
                    'fingering': fn, 'fingering_label': str(fn), 'velocity': vl,
                })

        smarker = '主题 Theme A' if m_idx == 0 else ('副歌 Theme B' if m_idx == 8 and n_measures >= 12 else '')
        stype = 'verse' if m_idx < 8 else 'chorus'
        dyn = 'mp' if stype == 'verse' else 'mf'
        if smarker:
            sections_summary.append({'measure': m_idx + 1, 'time_s': round(m_idx * 4.0 * beat_dur_s, 4), 'type': stype, 'label': smarker, 'dynamic': dyn})

        bar_t0 = round(m_idx * 4.0 * beat_dur_s, 4)
        arrangements['original'].append({
            'measure_number': m_idx + 1, 'start_time_s': bar_t0, 'section_type': stype,
            'section_marker': smarker, 'dynamic': dyn, 'pedal': True,
            'chords': copy.deepcopy(bar_chords), 'right_hand': copy.deepcopy(rh_evs), 'left_hand': lh_orig_evs,
        })
        arrangements['easy'].append({
            'measure_number': m_idx + 1, 'start_time_s': bar_t0, 'section_type': stype,
            'section_marker': smarker, 'dynamic': dyn, 'pedal': True,
            'chords': copy.deepcopy(bar_chords), 'right_hand': rh_evs, 'left_hand': lh_easy_evs,
        })

    key_info['half_bar_chords'] = half_bar_chords
    for diff in ('easy', 'original'):
        tr.assign_ergonomic_rh_fingering_dp(arrangements[diff])

    return {
        'title': title,
        'schema_version': 4,
        'source_path': '',
        'start_s': 0.0,
        'duration_s': round(n_measures * 4.0 * beat_dur_s, 2),
        'bpm': round(bpm, 1),
        'beat_dur_s': beat_dur_s,
        'first_beat_s': 0.0,
        'n_measures': n_measures,
        'key': key_info,
        'sections': sections_summary,
        'arrangements': arrangements,
    }


def import_score_bytes_auto(raw_bytes: bytes, filename: str = 'score.mid', title: str | None = None) -> dict:
    """Auto-detect and parse .mid/.midi, .mxl, .musicxml/.xml, .abc, or .pianoscore.json into a v4 score dict."""
    lower = filename.lower()
    stem = title or Path(filename).stem
    if raw_bytes[:4] == b'MThd' or lower.endswith(('.mid', '.midi')):
        return parse_midi_bytes_to_score(raw_bytes, fallback_title=stem)
    if raw_bytes[:4] == b'PK\x03\x04' or lower.endswith(('.mxl', '.musicxml', '.xml')):
        return parse_musicxml_to_score(raw_bytes, fallback_title=stem)
    if lower.endswith('.abc') or re.search(rb'^X:\s*\d+', raw_bytes[:120], re.M):
        return parse_abc_to_score(raw_bytes.decode('utf-8', errors='replace'), fallback_title=stem)
    if lower.endswith('.json'):
        obj = json.loads(raw_bytes.decode('utf-8'))
        if 'raw' in obj and 'arrangements' in obj['raw']:
            return obj['raw']
        if 'arrangements' in obj:
            return obj
    raise ValueError(f'无法识别谱面格式: {filename}（支持 .mid / .mxl / .musicxml / .abc / .pianoscore.json）')


def import_catalog_item(item_spec: dict, synced_lyrics: str | None = None) -> dict:
    """Import an item selected from the Online Score Hub (pop909, classical, abc, or thesession)."""
    src = item_spec.get('source', '')
    if src == 'pop909':
        return import_pop909_song(
            item_spec['popId'],
            title=f"{item_spec['title']} · {item_spec['artist']}",
            artist=item_spec.get('artist'),
            synced_lyrics=synced_lyrics,
        )
    if src == 'classical':
        rel_path = item_spec['relPath']
        mid_bytes = _fetch_bytes_with_fallback([f'{b}/{rel_path}' for b in CLASSICAL_CDN_BASES])
        full_title = f"{item_spec['title']} · {item_spec['artist']}"
        return parse_midi_bytes_to_score(mid_bytes, fallback_title=full_title)
    if src == 'abc':
        cat = load_catalog()
        found = next((x for x in cat['abc_curated'] if x['id'] == item_spec.get('id')), None)
        abc_str = item_spec.get('abc') or (found['abc'] if found else '')
        return parse_abc_to_score(abc_str, fallback_title=f"{item_spec['title']} · {item_spec['artist']}")
    if src == 'thesession':
        sid = int(item_spec['sessionId'])
        url = f'https://thesession.org/tunes/{sid}?format=json'
        req = urllib.request.Request(url, headers={'User-Agent': 'PianoScoreStudio/3.1'})
        with urllib.request.urlopen(req, timeout=8) as r:
            t_data = json.loads(r.read().decode('utf-8'))
        settings = t_data.get('settings') or []
        if not settings:
            raise ValueError('该曲目暂无可用的 ABC 记谱数据')
        s0 = settings[0]
        t_name = t_data.get('name') or item_spec.get('title') or 'Folk Tune'
        t_type = (t_data.get('type') or 'reel').lower()
        meter = '3/4' if t_type in ('waltz', 'mazurka') else '4/4'
        abc_full = f"X:1\nT:{t_name}\nM:{meter}\nL:1/8\nQ:1/4=108\nK:{s0.get('key', 'Dmaj')}\n{s0.get('abc', '')}\n"
        return parse_abc_to_score(abc_full, fallback_title=f"{t_name} · World Folk")
    raise ValueError(f'Unknown score source: {src}')
