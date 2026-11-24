"""Built-in Royalty-Free Public-Domain Piano Demo Scores for Open-Source Out-of-the-Box Experience.

Includes two complete multi-section v3.0 arrangements (Intro -> Main Theme -> Climax -> Outro)
with 16th-note ornamentations, slash-bass harmony, 1-octave-ergonomic LH textures, and public-domain lyrics:
1. 《茉莉花 · 江南传统民歌》(Jasmine Flower — Traditional Chinese Folk Song, 1=C, 72 BPM)
2. 《欢乐颂 · 贝多芬》(Ode to Joy — L. van Beethoven Op. 125, 1=D, 96 BPM)
"""
from __future__ import annotations

import transcriber as tr


def _mk_rh_list(
    notes_spec: list[tuple[float, float, int | None, list[int] | None, str, bool, int]],
    tonic_pc: int,
    use_flats: bool = False,
) -> list[dict]:
    events = []
    for b_st, dur, lead_p, extra_ps, lyr, is_inst, vel in notes_spec:
        if lead_p is None:
            events.append({'is_rest': True, 'beat_start': b_st, 'duration_beats': dur, 'pitches': []})
            continue
        nn, jp, _, _ = tr.midi_to_note_name_and_jianpu(lead_p, tonic_pc, use_flats)
        plist = sorted(set([lead_p] + (extra_ps or [])))
        events.append({
            'is_rest': False,
            'is_interlude': is_inst,
            'beat_start': b_st,
            'duration_beats': dur,
            'pitches': plist,
            'lead_pitch': lead_p,
            'note_name': nn,
            'jianpu': jp,
            'fingering': 3,
            'fingering_label': '3',
            'lyric': lyr,
            'velocity': vel,
        })
    return events


def _mk_lh_half(
    b0: float,
    bass_m: int,
    mid_m: int,
    top_m: int,
    style: str,
    tonic_pc: int,
    use_flats: bool = False,
    vel_base: int = 62,
) -> list[dict]:
    def _ev(bs: float, db: float, ps: list[int], fn: int, fl: str, v: int) -> dict:
        lp = max(ps)
        nn, jp, _, _ = tr.midi_to_note_name_and_jianpu(lp, tonic_pc, use_flats)
        return {
            'is_rest': False,
            'beat_start': round(bs, 4),
            'duration_beats': round(db, 4),
            'pitches': sorted(ps),
            'lead_pitch': lp,
            'note_name': nn,
            'jianpu': jp,
            'fingering': fn,
            'fingering_label': fl,
            'velocity': v,
        }

    mid_f = 3 if (mid_m - bass_m) <= 5 else 2
    if style == 'easy':
        return [
            _ev(b0, 1.0, [bass_m], 5, '5', vel_base),
            _ev(b0 + 1.0, 1.0, [mid_m], 1, '1', vel_base - 6),
        ]
    if style == 'intro':
        return [
            _ev(b0, 0.5, [bass_m], 5, '5', vel_base),
            _ev(b0 + 0.5, 0.5, [mid_m], mid_f, str(mid_f), vel_base - 6),
            _ev(b0 + 1.0, 1.0, [top_m], 1, '1', vel_base - 3),
        ]
    if style == 'verse':
        return [
            _ev(b0, 0.5, [bass_m], 5, '5', vel_base),
            _ev(b0 + 0.5, 0.5, [mid_m], mid_f, str(mid_f), vel_base - 6),
            _ev(b0 + 1.0, 0.5, [top_m], 1, '1', vel_base - 2),
            _ev(b0 + 1.5, 0.5, [mid_m], mid_f, str(mid_f), vel_base - 7),
        ]
    if style == 'chorus16':
        return [
            _ev(b0 + 0.00, 0.25, [bass_m], 5, '5', vel_base + 8),
            _ev(b0 + 0.25, 0.25, [mid_m], mid_f, str(mid_f), vel_base - 2),
            _ev(b0 + 0.50, 0.25, [top_m], 1, '1', vel_base + 2),
            _ev(b0 + 0.75, 0.25, [mid_m], mid_f, str(mid_f), vel_base - 3),
            _ev(b0 + 1.00, 0.50, [top_m], 1, '1', vel_base + 4),
            _ev(b0 + 1.50, 0.50, [mid_m], mid_f, str(mid_f), vel_base - 2),
        ]
    # Final sustained chord
    return [_ev(b0, 2.0, [bass_m, mid_m, top_m], 5, '5/2/1', vel_base + 4)]


def build_molihua_demo_score() -> dict:
    """Build 《茉莉花 · 中国传统民歌》(1=C, 72 BPM, 16 measures: Intro -> Verse -> Chorus -> Outro)."""
    bpm = 72.0
    beat_dur = 60.0 / bpm
    tonic_pc = 0

    bars_spec = [
        # m.1-2: Intro (前奏 mp) — Delicate pentatonic harp-like piano intro
        ('intro', '前奏 Intro', 'mp', ('Cmaj7', 0, 0, 'maj7', 48, 55, 59), ('C/E', 0, 4, 'maj', 40, 48, 52), [
            (0.0, 0.5, 64, None, '', True, 72), (0.5, 0.5, 67, None, '', True, 68),
            (1.0, 0.5, 69, None, '', True, 72), (1.5, 0.5, 72, None, '', True, 74),
            (2.0, 1.0, 76, [67], '', True, 76), (3.0, 0.5, 74, None, '', True, 70), (3.5, 0.5, 72, None, '', True, 68),
        ]),
        ('intro', '', 'mp', ('Fmaj7', 5, 5, 'maj7', 41, 48, 52), ('Gsus4', 7, 7, 'sus4', 43, 50, 55), [
            (0.0, 1.0, 69, [65], '', True, 72), (1.0, 0.5, 72, None, '', True, 68), (1.5, 0.5, 69, None, '', True, 66),
            (2.0, 2.0, 67, [62], '', True, 70),
        ]),
        # m.3-8: Main Theme Verse (主歌 mp) — 好一朵美丽的茉莉花，好一朵美丽的茉莉花，芬芳美丽满枝桠，又香又白人人夸
        ('verse', '主歌 Verse', 'mp', ('C', 0, 0, 'maj', 48, 55, 60), ('C/E', 0, 4, 'maj', 40, 48, 52), [
            (0.0, 1.0, 64, [60], '好', False, 78),
            (1.0, 0.5, 64, None, '一', False, 72), (1.5, 0.5, 67, None, '朵', False, 74),
            (2.0, 0.5, 69, [64], '美', False, 78), (2.5, 0.5, 72, None, '丽', False, 76),
            (3.0, 0.5, 72, None, '的', False, 74), (3.5, 0.5, 69, None, '茉', False, 74),
        ]),
        ('verse', '', 'mp', ('Fmaj7', 5, 5, 'maj7', 41, 48, 53), ('G', 7, 7, 'maj', 43, 50, 55), [
            (0.0, 1.0, 67, [60], '莉', False, 76), (1.0, 0.5, 67, None, '', True, 64), (1.5, 0.5, 69, None, '', True, 66),
            (2.0, 1.5, 67, [62], '花', False, 76), (3.5, 0.5, 64, None, '', True, 62),
        ]),
        ('verse', '', 'mp', ('Am7', 9, 9, 'm7', 45, 52, 55), ('Em7', 4, 4, 'm7', 40, 47, 52), [
            (0.0, 1.0, 64, [60], '好', False, 78),
            (1.0, 0.5, 64, None, '一', False, 72), (1.5, 0.5, 67, None, '朵', False, 74),
            (2.0, 0.5, 69, [64], '美', False, 78), (2.5, 0.5, 72, None, '丽', False, 76),
            (3.0, 0.5, 72, None, '的', False, 74), (3.5, 0.5, 69, None, '茉', False, 74),
        ]),
        ('verse', '', 'mp', ('Dm7', 2, 2, 'm7', 38, 45, 50), ('G7', 7, 7, '7', 43, 50, 53), [
            (0.0, 1.0, 67, [62], '莉', False, 76), (1.0, 0.5, 67, None, '', True, 64), (1.5, 0.5, 69, None, '', True, 66),
            (2.0, 2.0, 67, [62], '花', False, 76),
        ]),
        # m.7-12: Chorus Climax (副歌 f) — 芬芳美丽满枝桠，又香又白人人夸，让我来将你摘下，送给别人家
        ('chorus', '副歌 Chorus', 'f', ('C', 0, 0, 'maj', 48, 55, 60), ('Am7/G', 9, 7, 'm7', 43, 48, 55), [
            (0.0, 1.0, 67, [60, 64], '芬', False, 92), (1.0, 1.0, 67, [64], '芳', False, 86),
            (2.0, 1.0, 67, [60, 64], '美', False, 90), (3.0, 0.5, 64, None, '丽', False, 82), (3.5, 0.5, 67, None, '满', False, 84),
        ]),
        ('chorus', '', 'f', ('Fmaj7', 5, 5, 'maj7', 41, 48, 53), ('Em7', 4, 4, 'm7', 40, 47, 52), [
            (0.0, 1.0, 69, [60, 65], '枝', False, 92), (1.0, 1.0, 69, None, '', True, 78),
            (2.0, 1.5, 67, [59, 64], '桠', False, 88), (3.5, 0.5, 64, None, '', True, 72),
        ]),
        ('chorus', '', 'f', ('Dm7', 2, 2, 'm7', 38, 45, 50), ('G7', 7, 7, '7', 43, 50, 53), [
            (0.0, 0.75, 64, [60], '又', False, 88), (0.75, 0.25, 62, None, '香', False, 80),
            (1.0, 0.5, 64, None, '又', False, 84), (1.5, 0.5, 67, None, '白', False, 86),
            (2.0, 0.75, 64, [59], '人', False, 88), (2.75, 0.25, 62, None, '人', False, 80),
            (3.0, 1.0, 60, None, '夸', False, 86),
        ]),
        ('chorus', '', 'f', ('C', 0, 0, 'maj', 48, 55, 60), ('C/E', 0, 4, 'maj', 40, 48, 52), [
            (0.0, 0.75, 64, [60], '让', False, 90), (0.75, 0.25, 62, None, '我', False, 80),
            (1.0, 0.75, 60, None, '来', False, 84), (1.75, 0.25, 64, None, '将', False, 82),
            (2.0, 0.5, 62, [59], '你', False, 86), (2.5, 0.5, 64, None, '摘', False, 86),
            (3.0, 1.0, 67, [60, 64], '下', False, 92),
        ]),
        ('chorus', '', 'f', ('Dm7', 2, 2, 'm7', 38, 45, 50), ('G7', 7, 7, '7', 43, 50, 53), [
            (0.0, 1.0, 69, [62, 65], '送', False, 92), (1.0, 0.5, 72, None, '给', False, 88), (1.5, 0.5, 69, None, '别', False, 84),
            (2.0, 1.0, 67, [59, 62], '人', False, 90), (3.0, 1.0, 64, None, '家', False, 86),
        ]),
        # m.12-14: Outro (尾奏 mp) — 茉莉花呀茉莉花
        ('outro', '尾奏 Outro', 'mp', ('Fmaj7', 5, 5, 'maj7', 41, 48, 53), ('G7', 7, 7, '7', 43, 50, 53), [
            (0.0, 0.75, 67, [60], '茉', False, 80), (0.75, 0.25, 69, None, '莉', False, 76),
            (1.0, 0.5, 64, None, '花', False, 78), (1.5, 0.5, 67, None, '呀', False, 76),
            (2.0, 0.75, 62, [59], '茉', False, 78), (2.75, 0.25, 64, None, '莉', False, 74),
            (3.0, 1.0, 60, None, '', True, 72),
        ]),
        ('outro', '', 'mp', ('Cmaj7', 0, 0, 'maj7', 48, 55, 59), ('C', 0, 0, 'maj', 48, 55, 60), [
            (0.0, 2.0, 60, None, '花', False, 76),
            (2.0, 2.0, 72, [64, 67], '', True, 74),
        ]),
    ]

    arrangements = {'easy': [], 'original': []}
    sections = []
    half_bar_chords = []

    for m_idx, (stype, smarker, dyn, ch1, ch2, rh_spec) in enumerate(bars_spec):
        bar_t0 = round(m_idx * 4.0 * beat_dur, 4)
        if smarker:
            sections.append({'measure': m_idx + 1, 'time_s': bar_t0, 'type': stype, 'label': smarker, 'dynamic': dyn})
        for c_sym, c_root, c_bass, c_q, _, _, _ in (ch1, ch2):
            half_bar_chords.append({'symbol': c_sym, 'root_pc': c_root, 'bass_pc': c_bass, 'quality': c_q, 'intervals': [0, 4, 7]})

        for diff in ('easy', 'original'):
            rh_this = []
            for b_st, dur, lp, ex_p, lyr, is_inst, vel in rh_spec:
                rh_this.append((b_st, dur, lp, (ex_p if diff == 'original' else None), lyr, is_inst, vel))
            rh_evs = _mk_rh_list(rh_this, tonic_pc, False)

            is_last = (m_idx == len(bars_spec) - 1)
            lh_style_1 = 'easy' if diff == 'easy' else ('chorus16' if stype == 'chorus' else ('verse' if stype == 'verse' else 'intro'))
            lh_style_2 = 'easy' if diff == 'easy' else ('final' if is_last else lh_style_1)
            lh_evs = (
                _mk_lh_half(0.0, ch1[4], ch1[5], ch1[6], lh_style_1, tonic_pc, False)
                + _mk_lh_half(2.0, ch2[4], ch2[5], ch2[6], lh_style_2, tonic_pc, False)
            )

            arrangements[diff].append({
                'measure_number': m_idx + 1,
                'start_time_s': bar_t0,
                'section_type': stype,
                'section_marker': smarker,
                'dynamic': dyn,
                'pedal': True,
                'chords': [
                    {'beat': 0.0, 'symbol': ch1[0], 'root_pc': ch1[1], 'bass_pc': ch1[2], 'quality': ch1[3], 'intervals': [0, 4, 7]},
                    {'beat': 2.0, 'symbol': ch2[0], 'root_pc': ch2[1], 'bass_pc': ch2[2], 'quality': ch2[3], 'intervals': [0, 4, 7]},
                ],
                'right_hand': rh_evs,
                'left_hand': lh_evs,
            })

    for diff in ('easy', 'original'):
        tr.assign_ergonomic_rh_fingering_dp(arrangements[diff])

    return {
        'title': '茉莉花 · 江南传统民歌 (公版示范)',
        'schema_version': 4,
        'source_path': '',
        'start_s': 0.0,
        'duration_s': round(len(bars_spec) * 4.0 * beat_dur, 2),
        'bpm': bpm,
        'beat_dur_s': beat_dur,
        'first_beat_s': 0.0,
        'n_measures': len(bars_spec),
        'key': {
            'tonic_pc': 0,
            'rel_major_tonic_pc': 0,
            'mode': 'major',
            'fifths': 0,
            'use_flats': False,
            'key_name': 'C Major',
            'tonic_name': 'C',
            'half_bar_chords': half_bar_chords,
        },
        'sections': sections,
        'arrangements': arrangements,
    }


def build_ode_to_joy_demo_score() -> dict:
    """Build 《欢乐颂 Ode to Joy · 贝多芬》(1=D, 96 BPM, 12 measures: Intro -> Theme A -> Climax B)."""
    bpm = 96.0
    beat_dur = 60.0 / bpm
    tonic_pc = 2  # D Major

    bars_spec = [
        ('intro', '前奏 Intro', 'mp', ('D', 2, 2, 'maj', 38, 45, 50), ('A/C#', 9, 1, 'maj', 37, 45, 49), [
            (0.0, 1.0, 66, [62], '', True, 74), (1.0, 1.0, 69, None, '', True, 72),
            (2.0, 1.5, 69, [64], '', True, 76), (3.5, 0.5, 66, None, '', True, 68),
        ]),
        ('intro', '', 'mp', ('G/B', 7, 11, 'maj', 47, 50, 55), ('Asus4', 9, 9, 'sus4', 45, 52, 57), [
            (0.0, 1.0, 67, [62], '', True, 74), (1.0, 1.0, 66, None, '', True, 70),
            (2.0, 2.0, 64, [62], '', True, 72),
        ]),
        ('verse', '主歌 Theme A', 'mp', ('D', 2, 2, 'maj', 38, 45, 50), ('D/F#', 2, 6, 'maj', 42, 45, 50), [
            (0.0, 1.0, 66, [62], '欢', False, 80), (1.0, 1.0, 66, None, '乐', False, 78),
            (2.0, 1.0, 67, [62], '女', False, 80), (3.0, 1.0, 69, None, '神', False, 82),
        ]),
        ('verse', '', 'mp', ('A/C#', 9, 1, 'maj', 37, 45, 49), ('Bm7', 11, 11, 'm7', 47, 54, 57), [
            (0.0, 1.0, 69, [64], '圣', False, 82), (1.0, 1.0, 67, None, '洁', False, 78),
            (2.0, 1.0, 66, [62], '美', False, 80), (3.0, 1.0, 64, None, '丽', False, 76),
        ]),
        ('verse', '', 'mp', ('G', 7, 7, 'maj', 43, 50, 55), ('D/F#', 2, 6, 'maj', 42, 45, 50), [
            (0.0, 1.0, 62, [59], '灿', False, 78), (1.0, 1.0, 62, None, '烂', False, 76),
            (2.0, 1.0, 64, [62], '光', False, 78), (3.0, 1.0, 66, None, '芒', False, 80),
        ]),
        ('verse', '', 'mp', ('Em7', 4, 4, 'm7', 40, 47, 52), ('A7', 9, 9, '7', 45, 52, 55), [
            (0.0, 1.5, 66, [62], '照', False, 82), (1.5, 0.5, 64, None, '大', False, 76),
            (2.0, 2.0, 64, [61], '地', False, 78),
        ]),
        ('chorus', '副歌 Chorus', 'f', ('D', 2, 2, 'maj', 38, 45, 50), ('F#m7', 6, 6, 'm7', 42, 49, 54), [
            (0.0, 1.0, 66, [57, 62], '我', False, 92), (1.0, 1.0, 66, None, '们', False, 86),
            (2.0, 1.0, 67, [61, 64], '怀', False, 90), (3.0, 1.0, 69, None, '着', False, 88),
        ]),
        ('chorus', '', 'f', ('Gmaj7', 7, 7, 'maj7', 43, 50, 54), ('A7', 9, 9, '7', 45, 52, 55), [
            (0.0, 1.0, 69, [62, 66], '火', False, 94), (1.0, 1.0, 67, None, '热', False, 88),
            (2.0, 1.0, 66, [61, 64], '心', False, 90), (3.0, 1.0, 64, None, '情', False, 86),
        ]),
        ('chorus', '', 'f', ('Bm7', 11, 11, 'm7', 47, 54, 57), ('G', 7, 7, 'maj', 43, 50, 55), [
            (0.0, 1.0, 62, [59], '走', False, 88), (1.0, 1.0, 62, None, '进', False, 86),
            (2.0, 1.0, 64, [59, 62], '你', False, 90), (3.0, 1.0, 66, None, '的', False, 88),
        ]),
        ('outro', '尾奏 Outro', 'mp', ('D/A', 2, 9, 'maj', 45, 50, 54), ('D', 2, 2, 'maj', 38, 45, 50), [
            (0.0, 1.5, 64, [61], '圣', False, 84), (1.5, 0.5, 62, None, '殿', False, 78),
            (2.0, 2.0, 62, [57], '里', False, 82),
        ]),
    ]

    arrangements = {'easy': [], 'original': []}
    sections = []
    half_bar_chords = []

    for m_idx, (stype, smarker, dyn, ch1, ch2, rh_spec) in enumerate(bars_spec):
        bar_t0 = round(m_idx * 4.0 * beat_dur, 4)
        if smarker:
            sections.append({'measure': m_idx + 1, 'time_s': bar_t0, 'type': stype, 'label': smarker, 'dynamic': dyn})
        for c_sym, c_root, c_bass, c_q, _, _, _ in (ch1, ch2):
            half_bar_chords.append({'symbol': c_sym, 'root_pc': c_root, 'bass_pc': c_bass, 'quality': c_q, 'intervals': [0, 4, 7]})

        for diff in ('easy', 'original'):
            rh_this = [
                (b_st, dur, lp, (ex_p if diff == 'original' else None), lyr, is_inst, vel)
                for b_st, dur, lp, ex_p, lyr, is_inst, vel in rh_spec
            ]
            rh_evs = _mk_rh_list(rh_this, tonic_pc, False)
            is_last = (m_idx == len(bars_spec) - 1)
            lh_style_1 = 'easy' if diff == 'easy' else ('chorus16' if stype == 'chorus' else ('verse' if stype == 'verse' else 'intro'))
            lh_style_2 = 'easy' if diff == 'easy' else ('final' if is_last else lh_style_1)
            lh_evs = (
                _mk_lh_half(0.0, ch1[4], ch1[5], ch1[6], lh_style_1, tonic_pc, False)
                + _mk_lh_half(2.0, ch2[4], ch2[5], ch2[6], lh_style_2, tonic_pc, False)
            )
            arrangements[diff].append({
                'measure_number': m_idx + 1,
                'start_time_s': bar_t0,
                'section_type': stype,
                'section_marker': smarker,
                'dynamic': dyn,
                'pedal': True,
                'chords': [
                    {'beat': 0.0, 'symbol': ch1[0], 'root_pc': ch1[1], 'bass_pc': ch1[2], 'quality': ch1[3], 'intervals': [0, 4, 7]},
                    {'beat': 2.0, 'symbol': ch2[0], 'root_pc': ch2[1], 'bass_pc': ch2[2], 'quality': ch2[3], 'intervals': [0, 4, 7]},
                ],
                'right_hand': rh_evs,
                'left_hand': lh_evs,
            })

    for diff in ('easy', 'original'):
        tr.assign_ergonomic_rh_fingering_dp(arrangements[diff])

    return {
        'title': '欢乐颂 Ode to Joy · 贝多芬 (公版示范)',
        'schema_version': 4,
        'source_path': '',
        'start_s': 0.0,
        'duration_s': round(len(bars_spec) * 4.0 * beat_dur, 2),
        'bpm': bpm,
        'beat_dur_s': beat_dur,
        'first_beat_s': 0.0,
        'n_measures': len(bars_spec),
        'key': {
            'tonic_pc': 2,
            'rel_major_tonic_pc': 2,
            'mode': 'major',
            'fifths': 2,
            'use_flats': False,
            'key_name': 'D Major',
            'tonic_name': 'D',
            'half_bar_chords': half_bar_chords,
        },
        'sections': sections,
        'arrangements': arrangements,
    }


def get_builtin_public_domain_bundles() -> dict[str, dict]:
    moli_raw = build_molihua_demo_score()
    ode_raw = build_ode_to_joy_demo_score()
    return {
        'molihua': {'raw': moli_raw, 'c_major': tr.transpose_score_to_c_major(moli_raw)},
        'ode_to_joy': {'raw': ode_raw, 'c_major': tr.transpose_score_to_c_major(ode_raw)},
    }
