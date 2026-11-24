"""Standard Mobile-App Exporters for Piano Score Studio:
1. MusicXML 3.1 (.musicxml) — Grand Staff (Treble RH + Bass LH) + Chords + Jianpu/Pitch-Name Lyrics + Fingering.
2. Standard MIDI Format 1 (.mid) — Multi-track Right Hand & Left Hand Piano with Tempo/Key/Chord meta events.
3. Vector A4 Sheet Music (.pdf & high-DPI .png) — Dual-staff Grand Staff engraving with switchable Jianpu,
   Note Names, Fingering, and Chord Symbols.
4. Realistic Acoustic Grand Piano Synthesizer (.wav) — Inharmonic piano string & hammer-felt model with pedal sustain.
5. Pure-Python ISO/IEC 18004 QR Code SVG Generator — Scannable QR code for instant mobile phone connection.
"""
from __future__ import annotations

import math
import struct
from pathlib import Path
from xml.sax.saxutils import escape
import numpy as np
from scipy.io import wavfile
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.patches import Ellipse, FancyBboxPatch

font_path = '/usr/share/fonts/wqy-microhei-fonts/wqy-microhei.ttc'
if Path(font_path).exists():
    font_manager.fontManager.addfont(font_path)
    plt.rcParams['font.family'] = 'WenQuanYi Micro Hei'
plt.rcParams['axes.unicode_minus'] = False

# Pitch class to (step, alter) in sharp vs flat keys
PC_TO_STEP_SHARP = [
    ('C', 0), ('C', 1), ('D', 0), ('D', 1), ('E', 0), ('F', 0),
    ('F', 1), ('G', 0), ('G', 1), ('A', 0), ('A', 1), ('B', 0),
]
PC_TO_STEP_FLAT = [
    ('C', 0), ('D', -1), ('D', 0), ('E', -1), ('E', 0), ('F', 0),
    ('G', -1), ('G', 0), ('A', -1), ('A', 0), ('B', -1), ('B', 0),
]
STEP_TO_DIATONIC_IDX = {'C': 0, 'D': 1, 'E': 2, 'F': 3, 'G': 4, 'A': 5, 'B': 6}


def _duration_beats_to_xml_type(dur_beats: float) -> tuple[int, str, bool]:
    """Convert duration in quarter-note beats (with divisions=4 per quarter note) to (xml_dur, type_str, is_dotted)."""
    divs = int(round(dur_beats * 4))
    mapping = {
        1: (1, '16th', False),
        2: (2, 'eighth', False),
        3: (3, 'eighth', True),
        4: (4, 'quarter', False),
        6: (6, 'quarter', True),
        8: (8, 'half', False),
        12: (12, 'half', True),
        16: (16, 'whole', False),
    }
    return mapping.get(divs, (max(1, divs), 'quarter', False))


# ==============================================================================
# 1. MusicXML 3.1 Exporter (.musicxml) for MuseScore / Piascore / 虫虫钢琴 / Flat
# ==============================================================================
def export_musicxml(
    score_data: dict,
    difficulty: str = 'original',
    out_path: str | Path | None = None,
    include_jianpu: bool = True,
    include_note_names: bool = True,
    include_fingering: bool = True,
) -> str:
    """Generate a standards-compliant dual-staff Grand Staff MusicXML 3.1 document."""
    measures = score_data['arrangements'][difficulty]
    bpm = int(round(score_data['bpm']))
    key = score_data['key']
    fifths = int(key['fifths'])
    mode = key['mode']
    use_flats = bool(key['use_flats'])
    pc_table = PC_TO_STEP_FLAT if use_flats else PC_TO_STEP_SHARP
    title = f"{score_data.get('title', 'Piano Score')} ({'初学简单版' if difficulty == 'easy' else '进阶原版'})"

    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 3.1 Partwise//EN" "http://www.musicxml.org/dtds/partwise.dtd">',
        '<score-partwise version="3.1">',
        '  <work>',
        f'    <work-title>{escape(title)}</work-title>',
        '  </work>',
        '  <part-list>',
        '    <score-part id="P1">',
        '      <part-name>Piano</part-name>',
        '      <score-instrument id="P1-I1"><instrument-name>Acoustic Grand Piano</instrument-name></score-instrument>',
        '      <midi-instrument id="P1-I1"><midi-channel>1</midi-channel><midi-program>1</midi-program></midi-instrument>',
        '    </score-part>',
        '  </part-list>',
        '  <part id="P1">',
    ]

    for m_idx, m in enumerate(measures):
        m_num = m['measure_number']
        lines.append(f'    <measure number="{m_num}">')
        if m_idx == 0:
            lines += [
                '      <attributes>',
                '        <divisions>4</divisions>',
                f'        <key><fifths>{fifths}</fifths><mode>{mode}</mode></key>',
                '        <time><beats>4</beats><beat-type>4</beat-type></time>',
                '        <staves>2</staves>',
                '        <clef number="1"><sign>G</sign><line>2</line></clef>',
                '        <clef number="2"><sign>F</sign><line>4</line></clef>',
                '      </attributes>',
                f'      <direction placement="above"><direction-type><metronome><beat-unit>quarter</beat-unit><per-minute>{bpm}</per-minute></metronome></direction-type><staff>1</staff><sound tempo="{bpm}"/></direction>',
            ]

        if m.get('section_marker'):
            lines.append(
                f'      <direction placement="above"><direction-type><rehearsal>{escape(str(m["section_marker"]))}</rehearsal></direction-type><staff>1</staff></direction>'
            )
            dyn = str(m.get('dynamic', '')).strip()
            if dyn in ('p', 'mp', 'mf', 'f', 'ff'):
                lines.append(
                    f'      <direction placement="below"><direction-type><dynamics><{dyn}/></dynamics></direction-type><staff>1</staff></direction>'
                )

        # Map chord symbols by beat position
        chords_by_beat = {round(ch['beat'], 2): ch for ch in m['chords']}

        # Staff 1: Right Hand
        for ev in m['right_hand']:
            b_pos = round(ev['beat_start'], 2)
            if b_pos in chords_by_beat:
                ch = chords_by_beat[b_pos]
                r_step, r_alt = pc_table[ch['root_pc']]
                q_map = {
                    'maj': 'major', 'min': 'minor', 'maj7': 'major-seventh',
                    'm7': 'minor-seventh', '7': 'dominant', 'sus4': 'suspended-fourth',
                }
                kind_str = q_map.get(ch.get('quality', 'maj'), 'major')
                base_sym = ch['symbol'].split('/')[0]
                kind_txt = base_sym[len(r_step) + (1 if r_alt != 0 else 0):]
                bass_pc = ch.get('bass_pc', ch['root_pc'])
                lines += [
                    '      <harmony print-frame="no">',
                    f'        <root><root-step>{r_step}</root-step>{f"<root-alter>{r_alt}</root-alter>" if r_alt != 0 else ""}</root>',
                    f'        <kind text="{escape(kind_txt)}">{kind_str}</kind>',
                ]
                if bass_pc != ch['root_pc']:
                    b_step, b_alt = pc_table[bass_pc % 12]
                    lines.append(
                        f'        <bass><bass-step>{b_step}</bass-step>{f"<bass-alter>{b_alt}</bass-alter>" if b_alt != 0 else ""}</bass>'
                    )
                lines += [
                    '        <staff>1</staff>',
                    '      </harmony>',
                ]

            xml_dur, xml_type, is_dotted = _duration_beats_to_xml_type(ev['duration_beats'])
            if ev['is_rest']:
                lines += [
                    '      <note>',
                    '        <rest/>',
                    f'        <duration>{xml_dur}</duration>',
                    '        <voice>1</voice>',
                    f'        <type>{xml_type}</type>',
                    '        <staff>1</staff>',
                    '      </note>',
                ]
            else:
                pitches = ev['pitches']
                for p_i, midi_p in enumerate(pitches):
                    is_chord_tone = p_i > 0
                    is_top_lead = (midi_p == ev['lead_pitch'])
                    step, alter = pc_table[midi_p % 12]
                    octave = (midi_p // 12) - 1
                    lines.append('      <note>')
                    if is_chord_tone:
                        lines.append('        <chord/>')
                    lines += [
                        '        <pitch>',
                        f'          <step>{step}</step>',
                        f'          <alter>{alter}</alter>' if alter != 0 else '',
                        f'          <octave>{octave}</octave>',
                        '        </pitch>',
                        f'        <duration>{xml_dur}</duration>',
                        '        <voice>1</voice>',
                        f'        <type>{xml_type}</type>',
                        '        <dot/>' if is_dotted else '',
                        '        <staff>1</staff>',
                    ]
                    if is_top_lead and include_fingering and ('fingering_label' in ev or 'fingering' in ev):
                        flbl = escape(str(ev.get('fingering_label', ev.get('fingering', ''))))
                        lines += [
                            '        <notations>',
                            f'          <technical><fingering>{flbl}</fingering></technical>',
                            '        </notations>',
                        ]
                    if is_top_lead and ev.get('lyric'):
                        lines += [
                            '        <lyric number="1">',
                            '          <syllabic>single</syllabic>',
                            f'          <text>{escape(str(ev["lyric"]))}</text>',
                            '        </lyric>',
                        ]
                    if is_top_lead and include_jianpu:
                        lines += [
                            '        <lyric number="2">',
                            '          <syllabic>single</syllabic>',
                            f'          <text>{escape(ev["jianpu"])}</text>',
                            '        </lyric>',
                        ]
                    if is_top_lead and include_note_names:
                        lines += [
                            '        <lyric number="3">',
                            '          <syllabic>single</syllabic>',
                            f'          <text>{escape(ev["note_name"])}</text>',
                            '        </lyric>',
                        ]
                    lines.append('      </note>')

        # Backup 4 beats (16 divisions) for Staff 2: Left Hand
        lines += [
            '      <backup><duration>16</duration></backup>',
        ]

        for ev in m['left_hand']:
            xml_dur, xml_type, is_dotted = _duration_beats_to_xml_type(ev['duration_beats'])
            if ev['is_rest']:
                lines += [
                    '      <note>',
                    '        <rest/>',
                    f'        <duration>{xml_dur}</duration>',
                    '        <voice>5</voice>',
                    f'        <type>{xml_type}</type>',
                    '        <staff>2</staff>',
                    '      </note>',
                ]
            else:
                for p_i, midi_p in enumerate(ev['pitches']):
                    step, alter = pc_table[midi_p % 12]
                    octave = (midi_p // 12) - 1
                    lines.append('      <note>')
                    if p_i > 0:
                        lines.append('        <chord/>')
                    lines += [
                        '        <pitch>',
                        f'          <step>{step}</step>',
                        f'          <alter>{alter}</alter>' if alter != 0 else '',
                        f'          <octave>{octave}</octave>',
                        '        </pitch>',
                        f'        <duration>{xml_dur}</duration>',
                        '        <voice>5</voice>',
                        f'        <type>{xml_type}</type>',
                        '        <dot/>' if is_dotted else '',
                        '        <staff>2</staff>',
                        '      </note>',
                    ]

        lines.append('    </measure>')

    lines += [
        '  </part>',
        '</score-partwise>',
    ]
    xml_text = '\n'.join(line for line in lines if line != '')
    if out_path is not None:
        Path(out_path).write_text(xml_text, encoding='utf-8')
    return xml_text


# ==============================================================================
# 2. Pure-Python Standard MIDI Format 1 Exporter (.mid) for Synthesia / 泡泡钢琴
# ==============================================================================
def _encode_vlq(val: int) -> bytes:
    """Encode non-negative integer as MIDI Variable-Length Quantity."""
    val = max(0, int(val))
    buf = [val & 0x7F]
    val >>= 7
    while val > 0:
        buf.append((val & 0x7F) | 0x80)
        val >>= 7
    return bytes(reversed(buf))


def _build_midi_track(events: list[tuple[int, bytes]]) -> bytes:
    """Build an MTrk chunk from a list of (abs_tick, raw_event_bytes)."""
    events_sorted = sorted(events, key=lambda x: (x[0], 0 if (x[1][0] & 0xF0) == 0x80 else 1))
    body = bytearray()
    prev_tick = 0
    for tick, data in events_sorted:
        delta = max(0, tick - prev_tick)
        body.extend(_encode_vlq(delta))
        body.extend(data)
        prev_tick = tick
    # End of Track Meta Event
    body.extend(b'\x00\xFF\x2F\x00')
    return b'MTrk' + struct.pack('>I', len(body)) + bytes(body)


def export_midi(score_data: dict, difficulty: str = 'original', out_path: str | Path | None = None) -> bytes:
    """Export Standard MIDI File (Format 1, 2 Piano Tracks: RH Channel 0, LH Channel 1, 480 TPQN)."""
    tpqn = 480
    bpm = float(score_data['bpm'])
    mpqn = int(round(60_000_000.0 / bpm))
    measures = score_data['arrangements'][difficulty]

    # Track 0: Tempo, Time Signature (4/4), Title, and Chord markers
    t0_events: list[tuple[int, bytes]] = []
    title_bytes = score_data.get('title', 'Piano Score').encode('utf-8')[:64]
    t0_events.append((0, b'\xFF\x03' + _encode_vlq(len(title_bytes)) + title_bytes))
    t0_events.append((0, b'\xFF\x58\x04\x04\x02\x18\x08'))  # 4/4 time
    t0_events.append((0, b'\xFF\x51\x03' + mpqn.to_bytes(3, 'big')))

    for m_idx, m in enumerate(measures):
        bar_tick = m_idx * 4 * tpqn
        for ch in m['chords']:
            c_tick = bar_tick + int(round(ch['beat'] * tpqn))
            c_bytes = ch['symbol'].encode('utf-8')
            t0_events.append((c_tick, b'\xFF\x01' + _encode_vlq(len(c_bytes)) + c_bytes))

    # Track 1 (RH, Ch 0) & Track 2 (LH, Ch 1)
    rh_events: list[tuple[int, bytes]] = [
        (0, b'\xFF\x03\x0A' + b'Right Hand'),
        (0, b'\xC0\x00'),  # Acoustic Grand Piano
    ]
    lh_events: list[tuple[int, bytes]] = [
        (0, b'\xFF\x03\x09' + b'Left Hand'),
        (0, b'\xC1\x00'),  # Acoustic Grand Piano
        (0, b'\xB1\x40\x7F'),  # Sustain pedal on
    ]

    for m_idx, m in enumerate(measures):
        bar_tick = m_idx * 4 * tpqn
        # Refresh sustain pedal at each half-bar chord change on Left Hand
        for half_beat in (0.0, 2.0):
            p_tick = bar_tick + int(round(half_beat * tpqn))
            if p_tick > 0:
                lh_events.append((p_tick - 4, b'\xB1\x40\x00'))
                lh_events.append((p_tick, b'\xB1\x40\x7F'))

        for ev in m['right_hand']:
            if ev['is_rest']:
                continue
            t_on = bar_tick + int(round(ev['beat_start'] * tpqn))
            t_off = t_on + max(20, int(round(ev['duration_beats'] * tpqn)) - 10)
            vel = int(np.clip(ev.get('velocity', 80), 1, 127))
            for p in ev['pitches']:
                p_clamped = int(np.clip(p, 21, 108))
                rh_events.append((t_on, bytes([0x90, p_clamped, vel])))
                rh_events.append((t_off, bytes([0x80, p_clamped, 0])))

        for ev in m['left_hand']:
            if ev['is_rest']:
                continue
            t_on = bar_tick + int(round(ev['beat_start'] * tpqn))
            t_off = t_on + max(20, int(round(ev['duration_beats'] * tpqn)) - 12)
            vel = int(np.clip(ev.get('velocity', 64), 1, 127))
            for p in ev['pitches']:
                p_clamped = int(np.clip(p, 21, 108))
                lh_events.append((t_on, bytes([0x91, p_clamped, vel])))
                lh_events.append((t_off, bytes([0x81, p_clamped, 0])))

    header = b'MThd' + struct.pack('>IHHH', 6, 1, 3, tpqn)
    midi_bytes = header + _build_midi_track(t0_events) + _build_midi_track(rh_events) + _build_midi_track(lh_events)
    if out_path is not None:
        Path(out_path).write_bytes(midi_bytes)
    return midi_bytes


# ==============================================================================
# 3. Vector A4 Dual-Staff Piano Score Engraver (.pdf & .png)
# ==============================================================================
def _midi_to_staff_y(midi_pitch: int, clef: str, use_flats: bool = False) -> tuple[float, str]:
    """Map a MIDI pitch to vertical staff position y (in half-space steps relative to bottom line = 0)
    and accidental symbol ('', '#', 'b').
    Treble bottom line E4 (MIDI 64, diatonic 30) -> y = 0.0 (each diatonic step = 0.5 staff space).
    Bass bottom line G2 (MIDI 43, diatonic 18)   -> y = 0.0.
    """
    pc_table = PC_TO_STEP_FLAT if use_flats else PC_TO_STEP_SHARP
    step, alter = pc_table[midi_pitch % 12]
    octave = (midi_pitch // 12) - 1
    diatonic_abs = octave * 7 + STEP_TO_DIATONIC_IDX[step]
    ref_diatonic = (4 * 7 + STEP_TO_DIATONIC_IDX['E']) if clef == 'treble' else (2 * 7 + STEP_TO_DIATONIC_IDX['G'])
    y_spaces = 0.5 * (diatonic_abs - ref_diatonic)
    acc = '#' if alter > 0 else ('b' if alter < 0 else '')
    return y_spaces, acc


from matplotlib.font_manager import FontProperties
from matplotlib.patches import PathPatch, Polygon
from matplotlib.textpath import TextPath
from matplotlib.transforms import Affine2D

MUSIC_FONT_PATH = '/usr/share/fonts/texlive-gnu-freefont/FreeSerif.otf'
MUSIC_FP = FontProperties(fname=MUSIC_FONT_PATH) if Path(MUSIC_FONT_PATH).exists() else FontProperties(family='serif')
SERIF_BOLD_FP = (
    FontProperties(fname='/usr/share/fonts/texlive-gnu-freefont/FreeSerifBold.otf')
    if Path('/usr/share/fonts/texlive-gnu-freefont/FreeSerifBold.otf').exists()
    else FontProperties(family='serif', weight='bold')
)


def _draw_music_glyph(
    ax: plt.Axes,
    char: str,
    x: float,
    y: float,
    scale_x: float = 1.0,
    scale_y: float = 1.0,
    color: str = '#0f172a',
    zorder: int = 4,
    center_x: bool = False,
    center_y: bool = False,
    fp: FontProperties | None = None,
) -> None:
    """Render an authentic vector musical glyph as a pure Bézier PathPatch (font-embedding independent)."""
    tp = TextPath((0.0, 0.0), char, size=10.0, prop=fp or MUSIC_FP)
    if len(tp.vertices) == 0:
        return
    bbox = tp.get_extents()
    dx = -0.5 * (bbox.x0 + bbox.x1) if center_x else -bbox.x0
    dy = -0.5 * (bbox.y0 + bbox.y1) if center_y else 0.0
    trans = Affine2D().translate(dx, dy).scale(scale_x * 0.1, scale_y * 0.1).translate(x, y)
    patch = PathPatch(trans.transform_path(tp), facecolor=color, edgecolor='none', lw=0.0, zorder=zorder)
    ax.add_patch(patch)


TREBLE_SHARP_Y = [4.0, 2.5, 4.5, 3.0, 1.5, 3.5, 2.0]
BASS_SHARP_Y   = [3.0, 1.5, 3.5, 2.0, 0.5, 2.5, 1.0]
TREBLE_FLAT_Y  = [2.0, 3.5, 1.5, 3.0, 1.0, 2.5, 0.5]
BASS_FLAT_Y    = [1.0, 2.5, 0.5, 2.0, 0.0, 1.5, -0.5]


def export_pdf_and_png_sheet(
    score_data: dict,
    difficulty: str = 'original',
    pdf_path: str | Path | None = None,
    png_path: str | Path | None = None,
    show_jianpu: bool = True,
    show_note_names: bool = True,
    show_fingering: bool = True,
) -> None:
    """Engrave a publication-grade A4 dual-staff Piano Sheet Music page (PDF + PNG) with:
    - Vector Grand Staff Curly Brace, Treble/Bass Clefs, Key Signature, and Time Signature;
    - Automatic Beat/Half-Bar Beam Grouping (connected 8th/16th note primary & secondary beams);
    - Standard Chinese Jianpu Ribbon with connected rhythm underlines (_ / =), sustain dashes (-), and rests (0).
    """
    measures = score_data['arrangements'][difficulty]
    key = score_data['key']
    fifths = int(key['fifths'])
    use_flats = bool(key['use_flats'])
    bpm = int(round(score_data['bpm']))
    diff_label = '初学简单版 · Easy Piano' if difficulty == 'easy' else '进阶原版 · Original Arrangement'
    title = score_data.get('title', 'Piano Score')

    n_measures = len(measures)
    bars_per_row = 4 if n_measures >= 12 else 3
    n_rows_total = int(math.ceil(n_measures / float(bars_per_row)))
    rows_per_page = 4
    n_pages = max(1, int(math.ceil(n_rows_total / float(rows_per_page))))

    pdf_writer = PdfPages(pdf_path) if pdf_path is not None else None
    try:
        for page_idx in range(n_pages):
            r_start = page_idx * rows_per_page
            r_end = min(n_rows_total, (page_idx + 1) * rows_per_page)
            page_rows = r_end - r_start

            y_max = 104.0
            fig, ax = plt.subplots(figsize=(8.27, 11.69), facecolor='#fffdf9')
            ax.set_facecolor('#fffdf9')
            ax.set_xlim(0.0, 100.0)
            ax.set_ylim(0.0, y_max)
            ax.axis('off')

            # Decorative outer publication border
            ax.plot([2.2, 97.8, 97.8, 2.2, 2.2], [1.8, 1.8, y_max - 1.8, y_max - 1.8, 1.8], color='#d6d3cd', lw=0.6)

            if page_idx == 0:
                ax.text(50.0, y_max - 3.0, title, ha='center', va='top', fontsize=17.5, fontweight='bold', color='#0f172a')
                ax.text(50.0, y_max - 5.9, "指法标记: 1=大拇指 · 2=食指 · 3=中指 · 4=无名指 · 5=小指  (右手上方琥珀字 / 左手下方深蓝字 / 多音如 1/2/5)",
                        ha='center', va='top', fontsize=7.4, color='#b45309', fontweight='bold')
                ax.text(6.0, y_max - 8.1, f"1 = {key['tonic_name']} ({key['key_name']})   ·   Tempo = {bpm} BPM   ·   共 {n_measures} 小节 (整首全曲)",
                        ha='left', va='top', fontsize=8.8, fontweight='bold', color='#1e293b')
                ax.text(94.5, y_max - 8.1, f"Piano Solo ({diff_label})",
                        ha='right', va='top', fontsize=8.5, color='#475569')
                ax.plot([5.5, 94.5], [y_max - 9.8, y_max - 9.8], color='#cbd5e1', lw=0.6)
                top_y = y_max - 13.0
            else:
                ax.text(6.0, y_max - 3.4, f"{title}  ({diff_label})", ha='left', va='top', fontsize=9.5, fontweight='bold', color='#334155')
                ax.text(94.5, y_max - 3.4, f"Page {page_idx + 1} / {n_pages}", ha='right', va='top', fontsize=9.0, color='#64748b')
                ax.plot([5.5, 94.5], [y_max - 5.4, y_max - 5.4], color='#cbd5e1', lw=0.5)
                top_y = y_max - 9.0

            row_spacing = min(21.6, (top_y - 4.5) / max(rows_per_page, 1))
            gap = 0.68

            for local_r in range(page_rows):
                r_idx = r_start + local_r
                y_treble_base = top_y - local_r * row_spacing - 3.5
                y_bass_base = y_treble_base - (10.6 if (show_jianpu or show_note_names) else 7.4)
                y_treble_top = y_treble_base + 4.0 * gap

                x_left = 5.8
                x_right = 95.2

                for l_i in range(5):
                    yt = y_treble_base + l_i * gap
                    yb = y_bass_base + l_i * gap
                    ax.plot([x_left, x_right], [yt, yt], color='#334155', lw=0.68, zorder=1)
                    ax.plot([x_left, x_right], [yb, yb], color='#334155', lw=0.68, zorder=1)

                ax.plot([x_left, x_left], [y_bass_base, y_treble_top], color='#0f172a', lw=1.4, zorder=2)
                brace_h = y_treble_top - y_bass_base
                _draw_music_glyph(
                    ax, '\U0001D114', x_left - 1.35, y_bass_base,
                    scale_x=1.45, scale_y=brace_h * 1.04, color='#0f172a', zorder=3
                )
                _draw_music_glyph(
                    ax, '\U0001D11E', x_left + 0.55, y_treble_base - 1.15 * gap,
                    scale_x=2.35, scale_y=5.45 * gap, color='#0f172a', zorder=4
                )
                _draw_music_glyph(
                    ax, '\U0001D122', x_left + 0.65, y_bass_base + 0.65 * gap,
                    scale_x=2.25, scale_y=3.35 * gap, color='#0f172a', zorder=4
                )

                x_cursor = x_left + 3.25
                if fifths > 0:
                    for k_i in range(min(fifths, 7)):
                        _draw_music_glyph(ax, '\u266F', x_cursor, y_treble_base + TREBLE_SHARP_Y[k_i] * gap,
                                          scale_x=1.2, scale_y=1.9 * gap, color='#0f172a', center_y=True)
                        _draw_music_glyph(ax, '\u266F', x_cursor, y_bass_base + BASS_SHARP_Y[k_i] * gap,
                                          scale_x=1.2, scale_y=1.9 * gap, color='#0f172a', center_y=True)
                        x_cursor += 0.72
                elif fifths < 0:
                    for k_i in range(min(-fifths, 7)):
                        _draw_music_glyph(ax, '\u266D', x_cursor, y_treble_base + TREBLE_FLAT_Y[k_i] * gap,
                                          scale_x=1.2, scale_y=1.9 * gap, color='#0f172a', center_y=True)
                        _draw_music_glyph(ax, '\u266D', x_cursor, y_bass_base + BASS_FLAT_Y[k_i] * gap,
                                          scale_x=1.2, scale_y=1.9 * gap, color='#0f172a', center_y=True)
                        x_cursor += 0.72

                if r_idx == 0:
                    x_time = x_cursor + 0.65
                    for y_st in (y_treble_base, y_bass_base):
                        _draw_music_glyph(ax, '4', x_time, y_st + 2.95 * gap, scale_x=1.85, scale_y=2.2 * gap,
                                          color='#0f172a', center_x=True, center_y=True, fp=SERIF_BOLD_FP)
                        _draw_music_glyph(ax, '4', x_time, y_st + 1.05 * gap, scale_x=1.85, scale_y=2.2 * gap,
                                          color='#0f172a', center_x=True, center_y=True, fp=SERIF_BOLD_FP)
                    x_cursor = x_time + 1.45
                else:
                    x_cursor += 0.45

                row_measures = measures[r_idx * bars_per_row: (r_idx + 1) * bars_per_row]
                bar_w = (x_right - x_cursor) / max(len(row_measures), 1)
                y_jianpu_row = y_treble_base - 2.85 * gap

                for b_i, m in enumerate(row_measures):
                    bx0 = x_cursor + b_i * bar_w
                    bx1 = bx0 + bar_w
                    is_last_bar = (r_idx == n_rows_total - 1) and (b_i == len(row_measures) - 1)

                    if b_i == 0:
                        ax.text(x_left + 0.05, y_treble_top + 0.75 * gap, str(m['measure_number']),
                                fontsize=7.5, fontweight='bold', color='#475569', fontstyle='italic', ha='left', va='bottom')

                    # Section Marker Badge & Dynamic Marking
                    sec_mk = str(m.get('section_marker', '')).strip()
                    if sec_mk:
                        sec_cn = sec_mk.split(' ')[0]
                        ax.text(
                            bx0 + 0.2, y_treble_top + 3.65 * gap, sec_cn,
                            fontsize=7.2, fontweight='bold', color='#9a3412', ha='left', va='bottom',
                            bbox=dict(boxstyle='round,pad=0.16', facecolor='#ffedd5', edgecolor='#fdba74', lw=0.6)
                        )
                        dyn = str(m.get('dynamic', '')).strip()
                        if dyn:
                            ax.text(bx0 + 0.4, y_bass_base + 5.1 * gap, dyn,
                                    fontsize=8.2, fontweight='bold', fontstyle='italic', color='#7c2d12', ha='left', va='bottom')

                    if b_i == 0 and m.get('pedal', True):
                        ax.text(bx0 + 0.5, y_bass_base - 2.15 * gap, 'Ped.',
                                fontsize=6.4, fontstyle='italic', color='#64748b', ha='left', va='top')

                    if is_last_bar:
                        ax.plot([bx1 - 0.45, bx1 - 0.45], [y_bass_base, y_treble_top], color='#0f172a', lw=0.8, zorder=2)
                        ax.plot([bx1, bx1], [y_bass_base, y_treble_top], color='#0f172a', lw=2.2, zorder=2)
                    else:
                        ax.plot([bx1, bx1], [y_bass_base, y_treble_top], color='#1e293b', lw=0.85, zorder=2)
                    if show_jianpu:
                        ax.plot([bx1, bx1], [y_jianpu_row - 0.85 * gap, y_jianpu_row + 0.55 * gap], color='#94a3b8', lw=0.65)

                    for ch in m['chords']:
                        cx = bx0 + 1.55 + (ch['beat'] / 4.0) * (bar_w - 2.75)
                        ax.text(
                            cx, y_treble_top + 1.85 * gap, ch['symbol'],
                            fontsize=8.2, fontweight='bold', color='#0369a1', ha='center', va='bottom',
                            bbox=dict(boxstyle='round,pad=0.13', facecolor='#f0f9ff', edgecolor='#bae6fd', lw=0.5)
                        )

                    def beat_to_x(b_val: float) -> float:
                        return bx0 + 1.55 + (b_val / 4.0) * (bar_w - 2.85)

                    if show_jianpu:
                        for ev in m['right_hand']:
                            nx = beat_to_x(ev['beat_start'])
                            dur = ev['duration_beats']
                            if ev['is_rest']:
                                ax.text(nx, y_jianpu_row, '0', fontsize=8.2, fontweight='bold', color='#64748b', ha='center', va='center')
                            else:
                                jp_raw = str(ev['jianpu'])
                                hi_dots = jp_raw.count("'")
                                lo_dots = jp_raw.count(',')
                                jp_clean = jp_raw.replace("'", '').replace(',', '')
                                jp_col = '#475569' if ev.get('is_interlude') else '#0f766e'
                                ax.text(nx, y_jianpu_row, jp_clean, fontsize=8.3, fontweight='bold', color=jp_col, ha='center', va='center')
                                if dur in (0.75, 1.5, 3.0):
                                    ax.text(nx + 0.62, y_jianpu_row + 0.05, '·', fontsize=9.2, fontweight='bold', color=jp_col, ha='left', va='center')
                                if hi_dots > 0:
                                    ax.scatter([nx], [y_jianpu_row + 1.04 * gap], s=4.0, color=jp_col, zorder=5)
                                if dur >= 2.0:
                                    n_dashes = int(round(dur)) - 1
                                    for d_i in range(1, n_dashes + 1):
                                        dx_pos = beat_to_x(ev['beat_start'] + d_i * 1.0)
                                        ax.text(dx_pos, y_jianpu_row, '-', fontsize=8.3, fontweight='bold', color=jp_col, ha='center', va='center')

                                n_under = 2 if dur <= 0.25 else (1 if dur <= 0.75 else 0)
                                if lo_dots > 0:
                                    y_lo_dot = y_jianpu_row - (0.94 + 0.25 * n_under) * gap
                                    ax.scatter([nx], [y_lo_dot], s=4.0, color=jp_col, zorder=5)

                            lyric_ch = str(ev.get('lyric', '')).strip()
                            if lyric_ch and not ev['is_rest']:
                                ax.text(nx, y_jianpu_row - 1.48 * gap, lyric_ch,
                                        fontsize=7.0, fontweight='bold', color='#1e293b', ha='center', va='top')

                            if show_note_names and not ev['is_rest']:
                                y_nn_off = 3.25 * gap if lyric_ch else 1.85 * gap
                                ax.text(nx, y_jianpu_row - y_nn_off, ev['note_name'],
                                        fontsize=5.0, color='#64748b', ha='center', va='top')

                        for beat_idx in range(4):
                            b_start = float(beat_idx)
                            b_end = b_start + 1.0
                            sub_evs = [
                                e for e in m['right_hand']
                                if (e['beat_start'] >= b_start - 1e-4) and (e['beat_start'] < b_end - 1e-4) and (e['duration_beats'] <= 0.75)
                            ]
                            if not sub_evs:
                                continue
                            xs_1 = [beat_to_x(e['beat_start']) for e in sub_evs]
                            y_u1 = y_jianpu_row - 0.68 * gap
                            if len(xs_1) == 1:
                                ax.plot([xs_1[0] - 0.52, xs_1[0] + 0.52], [y_u1, y_u1], color='#0f766e', lw=0.85)
                            else:
                                ax.plot([xs_1[0] - 0.42, xs_1[-1] + 0.42], [y_u1, y_u1], color='#0f766e', lw=0.85)
                            xs_2 = [beat_to_x(e['beat_start']) for e in sub_evs if e['duration_beats'] <= 0.25]
                            if xs_2:
                                y_u2 = y_jianpu_row - 0.94 * gap
                                if len(xs_2) == 1:
                                    ax.plot([xs_2[0] - 0.45, xs_2[0] + 0.45], [y_u2, y_u2], color='#0f766e', lw=0.85)
                                else:
                                    ax.plot([xs_2[0] - 0.42, xs_2[-1] + 0.42], [y_u2, y_u2], color='#0f766e', lw=0.85)

                    for hand_key, clef_name, y_base, stem_dir, note_col in [
                        ('right_hand', 'treble', y_treble_base, 1, '#0f172a'),
                        ('left_hand', 'bass', y_bass_base, -1, '#0f172a'),
                    ]:
                        rendered_notes = []
                        for ev in m[hand_key]:
                            nx = beat_to_x(ev['beat_start'])
                            dur = ev['duration_beats']
                            if ev['is_rest']:
                                if dur >= 4.0:
                                    ax.add_patch(Polygon([[nx - 0.55, y_base + 3.0 * gap], [nx + 0.55, y_base + 3.0 * gap],
                                                          [nx + 0.55, y_base + 2.55 * gap], [nx - 0.55, y_base + 2.55 * gap]],
                                                         facecolor='#0f172a', zorder=3))
                                elif dur >= 2.0:
                                    ax.add_patch(Polygon([[nx - 0.55, y_base + 2.0 * gap], [nx + 0.55, y_base + 2.0 * gap],
                                                          [nx + 0.55, y_base + 2.45 * gap], [nx - 0.55, y_base + 2.45 * gap]],
                                                         facecolor='#0f172a', zorder=3))
                                elif dur >= 1.0:
                                    _draw_music_glyph(ax, '\U0001D13D', nx, y_base + 1.0 * gap,
                                                      scale_x=1.6, scale_y=2.6 * gap, color='#0f172a', center_x=True)
                                elif dur >= 0.5:
                                    _draw_music_glyph(ax, '\U0001D13E', nx, y_base + 1.3 * gap,
                                                      scale_x=1.6, scale_y=2.3 * gap, color='#0f172a', center_x=True)
                                else:
                                    _draw_music_glyph(ax, '\U0001D13F', nx, y_base + 1.0 * gap,
                                                      scale_x=1.6, scale_y=2.5 * gap, color='#0f172a', center_x=True)
                                continue

                            y_vals = []
                            for midi_p in ev['pitches']:
                                y_sp, acc = _midi_to_staff_y(midi_p, clef_name, use_flats)
                                ny = y_base + y_sp * gap
                                y_vals.append(ny)

                                if y_sp <= -1.0:
                                    for l_sp in range(-1, int(math.floor(y_sp)) - 1, -1):
                                        ly = y_base + l_sp * gap
                                        ax.plot([nx - 0.78, nx + 0.78], [ly, ly], color='#334155', lw=0.70)
                                elif y_sp >= 5.0:
                                    for l_sp in range(5, int(math.ceil(y_sp)) + 1):
                                        ly = y_base + l_sp * gap
                                        ax.plot([nx - 0.78, nx + 0.78], [ly, ly], color='#334155', lw=0.70)

                                is_open = dur >= 2.0
                                nh = Ellipse(
                                    (nx, ny), width=0.92, height=0.66 * gap, angle=20.0,
                                    facecolor='#fffdf9' if is_open else note_col,
                                    edgecolor=note_col, lw=1.0, zorder=4
                                )
                                ax.add_patch(nh)
                                if acc == '#':
                                    _draw_music_glyph(ax, '\u266F', nx - 1.12, ny, scale_x=1.0, scale_y=1.6 * gap,
                                                      color='#0f172a', center_y=True)
                                elif acc == 'b':
                                    _draw_music_glyph(ax, '\u266D', nx - 1.08, ny, scale_x=1.0, scale_y=1.6 * gap,
                                                      color='#0f172a', center_y=True)
                                if dur in (0.75, 1.5, 3.0):
                                    ax.scatter([nx + 0.74], [ny + 0.16 * gap], s=4.5, color=note_col, zorder=5)

                            rendered_notes.append({
                                'ev': ev,
                                'nx': nx,
                                'dur': dur,
                                'beat_start': ev['beat_start'],
                                'y_min': min(y_vals),
                                'y_max': max(y_vals),
                            })

                        group_span = 2.0 if hand_key == 'left_hand' else 1.0
                        n_buckets = int(round(4.0 / group_span))
                        beamed_ids = set()

                        for b_k in range(n_buckets):
                            g_t0 = b_k * group_span
                            g_t1 = g_t0 + group_span
                            cand = [
                                (idx, rn) for idx, rn in enumerate(rendered_notes)
                                if (rn['beat_start'] >= g_t0 - 1e-4) and (rn['beat_start'] < g_t1 - 1e-4)
                            ]
                            run = []
                            runs = []
                            for idx, rn in cand:
                                if rn['dur'] <= 0.75:
                                    run.append((idx, rn))
                                else:
                                    if len(run) >= 2:
                                        runs.append(run)
                                    run = []
                            if len(run) >= 2:
                                runs.append(run)

                            for r_grp in runs:
                                for idx, _ in r_grp:
                                    beamed_ids.add(idx)
                                r_notes = [rn for _, rn in r_grp]
                                avg_y_max = float(np.mean([rn['y_max'] for rn in r_notes]))
                                max_y_max = float(np.max([rn['y_max'] for rn in r_notes]))
                                g_stem_dir = (-1 if (avg_y_max >= (y_base + 1.95 * gap) or max_y_max >= (y_base + 2.5 * gap)) else 1) if hand_key == 'right_hand' else -1
                                sx_list = [rn['nx'] + (0.41 if g_stem_dir > 0 else -0.41) for rn in r_notes]
                                x0_b, x1_b = sx_list[0], sx_list[-1]
                                dx_b = max(x1_b - x0_b, 1e-4)

                                if g_stem_dir > 0:
                                    y0_ideal = r_notes[0]['y_max'] + 2.55 * gap
                                    y1_ideal = r_notes[-1]['y_max'] + 2.55 * gap
                                    slope = float(np.clip((y1_ideal - y0_ideal) / dx_b, -0.14, 0.14))
                                    base_y0 = y0_ideal
                                    for sx_i, rn_i in zip(sx_list, r_notes):
                                        req = (rn_i['y_max'] + 2.15 * gap) - slope * (sx_i - x0_b)
                                        if req > base_y0:
                                            base_y0 = req
                                else:
                                    y0_ideal = r_notes[0]['y_min'] - 2.55 * gap
                                    y1_ideal = r_notes[-1]['y_min'] - 2.55 * gap
                                    slope = float(np.clip((y1_ideal - y0_ideal) / dx_b, -0.14, 0.14))
                                    base_y0 = y0_ideal
                                    for sx_i, rn_i in zip(sx_list, r_notes):
                                        req = (rn_i['y_min'] - 2.15 * gap) - slope * (sx_i - x0_b)
                                        if req < base_y0:
                                            base_y0 = req

                                beam_ys = []
                                for sx_i, rn_i in zip(sx_list, r_notes):
                                    by_i = base_y0 + slope * (sx_i - x0_b)
                                    beam_ys.append(by_i)
                                    sy_start = rn_i['y_min'] if g_stem_dir > 0 else rn_i['y_max']
                                    ax.plot([sx_i, sx_i], [sy_start, by_i], color=note_col, lw=0.88, zorder=3)

                                    if show_fingering and ('fingering_label' in rn_i['ev'] or 'fingering' in rn_i['ev']):
                                        flbl = str(rn_i['ev'].get('fingering_label', rn_i['ev'].get('fingering', '')))
                                        if hand_key == 'right_hand':
                                            fy_pos = (by_i + 0.25 * gap) if g_stem_dir > 0 else (rn_i['y_max'] + 0.55 * gap)
                                            fy_pos = min(fy_pos, y_treble_top + 1.05 * gap)
                                            ax.text(rn_i['nx'], fy_pos, flbl,
                                                    fontsize=6.2, fontweight='bold', color='#b45309', ha='center', va='bottom')
                                        else:
                                            fy_pos = min(by_i - 0.35 * gap, y_bass_base - 0.45 * gap)
                                            ax.text(rn_i['nx'], fy_pos, flbl,
                                                    fontsize=6.0, fontweight='bold', color='#1d4ed8', ha='center', va='top')

                                b_thick = -0.35 * gap * g_stem_dir
                                poly_1 = Polygon([
                                    [x0_b, beam_ys[0]],
                                    [x1_b, beam_ys[-1]],
                                    [x1_b, beam_ys[-1] + b_thick],
                                    [x0_b, beam_ys[0] + b_thick],
                                ], facecolor=note_col, edgecolor=note_col, lw=0.3, zorder=4)
                                ax.add_patch(poly_1)

                                sec_offset = -0.60 * gap * g_stem_dir
                                for i_n in range(len(r_notes)):
                                    if r_notes[i_n]['dur'] <= 0.25:
                                        if i_n + 1 < len(r_notes) and r_notes[i_n + 1]['dur'] <= 0.25:
                                            xa, xb = sx_list[i_n], sx_list[i_n + 1]
                                        elif i_n > 0 and r_notes[i_n - 1]['dur'] <= 0.25:
                                            continue
                                        else:
                                            stub_dir = -0.75 if i_n > 0 else 0.75
                                            xa, xb = sx_list[i_n], sx_list[i_n] + stub_dir
                                        ya = base_y0 + slope * (xa - x0_b) + sec_offset
                                        yb = base_y0 + slope * (xb - x0_b) + sec_offset
                                        poly_2 = Polygon([
                                            [xa, ya], [xb, yb], [xb, yb + b_thick * 0.85], [xa, ya + b_thick * 0.85]
                                        ], facecolor=note_col, edgecolor=note_col, lw=0.2, zorder=4)
                                        ax.add_patch(poly_2)

                        for idx, rn in enumerate(rendered_notes):
                            if idx in beamed_ids:
                                continue
                            dur = rn['dur']
                            nx = rn['nx']
                            n_stem_dir = (-1 if rn['y_max'] >= (y_base + 1.95 * gap) else 1) if hand_key == 'right_hand' else -1
                            if dur < 4.0:
                                if n_stem_dir > 0:
                                    sx = nx + 0.41
                                    sy0, sy1 = rn['y_min'], rn['y_max'] + 2.55 * gap
                                else:
                                    sx = nx - 0.41
                                    sy0, sy1 = rn['y_max'], rn['y_min'] - 2.55 * gap
                                ax.plot([sx, sx], [sy0, sy1], color=note_col, lw=0.88, zorder=3)
                                if dur <= 0.75:
                                    fx = np.linspace(sx, sx + 0.70, 12)
                                    fy = sy1 - n_stem_dir * gap * (0.35 * ((fx - sx) / 0.70) + 0.85 * ((fx - sx) / 0.70) ** 2)
                                    ax.plot(fx, fy, color=note_col, lw=1.20, zorder=3)
                                    if dur <= 0.25:
                                        ax.plot(fx, fy - 0.55 * n_stem_dir * gap, color=note_col, lw=1.20, zorder=3)
                                if show_fingering and ('fingering_label' in rn['ev'] or 'fingering' in rn['ev']):
                                    flbl = str(rn['ev'].get('fingering_label', rn['ev'].get('fingering', '')))
                                    if hand_key == 'right_hand':
                                        fy_pos = (sy1 + 0.25 * gap) if n_stem_dir > 0 else (rn['y_max'] + 0.55 * gap)
                                        fy_pos = min(fy_pos, y_treble_top + 1.05 * gap)
                                        ax.text(nx, fy_pos, flbl,
                                                fontsize=6.2, fontweight='bold', color='#b45309', ha='center', va='bottom')
                                    else:
                                        fy_pos = min(sy1 - 0.30 * gap, y_bass_base - 0.45 * gap)
                                        ax.text(nx, fy_pos, flbl,
                                                fontsize=6.0, fontweight='bold', color='#1d4ed8', ha='center', va='top')
                            else:
                                if show_fingering and ('fingering_label' in rn['ev'] or 'fingering' in rn['ev']):
                                    flbl = str(rn['ev'].get('fingering_label', rn['ev'].get('fingering', '')))
                                    if hand_key == 'right_hand':
                                        fy_pos = min(rn['y_max'] + 0.55 * gap, y_treble_top + 1.05 * gap)
                                        ax.text(nx, fy_pos, flbl,
                                                fontsize=6.2, fontweight='bold', color='#b45309', ha='center', va='bottom')
                                    else:
                                        fy_pos = min(rn['y_min'] - 0.55 * gap, y_bass_base - 0.45 * gap)
                                        ax.text(nx, fy_pos, flbl,
                                                fontsize=6.0, fontweight='bold', color='#1d4ed8', ha='center', va='top')

            ax.text(50.0, 2.3, f'Engraved by Piano Score Studio v3.0  ·  Page {page_idx + 1} of {n_pages}',
                    ha='center', va='bottom', fontsize=7.6, color='#94a3b8', fontstyle='italic')

            if pdf_writer is not None:
                pdf_writer.savefig(fig, bbox_inches='tight', facecolor=fig.get_facecolor())
            if page_idx == 0 and png_path is not None:
                fig.savefig(png_path, format='png', dpi=200, bbox_inches='tight', facecolor=fig.get_facecolor())
            plt.close(fig)
    finally:
        if pdf_writer is not None:
            pdf_writer.close()


# ==============================================================================
# 4. Realistic Physical-Model Acoustic Grand Piano Synthesizer (.wav)
# ==============================================================================
def synthesize_piano_wav(
    score_data: dict,
    difficulty: str = 'original',
    out_path: str | Path | None = None,
    sr: int = 22050,
) -> np.ndarray:
    """Synthesize a rich acoustic grand piano WAV audio from the arranged piano score."""
    measures = score_data['arrangements'][difficulty]
    beat_dur_s = float(score_data['beat_dur_s'])
    total_dur_s = len(measures) * 4.0 * beat_dur_s + 1.5
    n_samples = int(round(total_dur_s * sr))
    y = np.zeros(n_samples, dtype=np.float64)

    for m_idx, m in enumerate(measures):
        bar_t0 = m_idx * 4.0 * beat_dur_s
        for hand_key, sustain_bonus in [('right_hand', 0.35), ('left_hand', 0.85)]:
            for ev in m[hand_key]:
                if ev['is_rest']:
                    continue
                t_on = bar_t0 + ev['beat_start'] * beat_dur_s
                note_dur = ev['duration_beats'] * beat_dur_s + sustain_bonus
                i0 = max(0, int(round(t_on * sr)))
                i1 = min(n_samples, i0 + int(round((note_dur + 0.45) * sr)))
                if i1 <= i0:
                    continue

                t_local = np.arange(i1 - i0, dtype=np.float64) / sr
                vel_norm = float(ev.get('velocity', 76)) / 100.0
                # Fast hammer attack (4 ms) + two-stage piano soundboard decay
                attack = 1.0 - np.exp(-t_local / 0.004)
                release_mask = np.where(t_local <= note_dur, 1.0, np.exp(-(t_local - note_dur) / 0.12))

                for midi_p in ev['pitches']:
                    f0 = 440.0 * (2.0 ** ((midi_p - 69.0) / 12.0))
                    decay_tau = 1.8 * math.pow(200.0 / max(f0, 55.0), 0.45)
                    env = attack * (0.72 * np.exp(-t_local / decay_tau) + 0.28 * np.exp(-t_local / (2.4 * decay_tau))) * release_mask
                    # Inharmonic piano string stiffness coefficient B
                    B_inharm = 0.00012 * ((f0 / 261.63) ** 1.2)
                    note_sig = np.zeros_like(t_local)
                    for h in range(1, 8):
                        fh = h * f0 * math.sqrt(1.0 + B_inharm * (h ** 2))
                        if fh >= 0.46 * sr:
                            break
                        h_amp = (h ** (-1.35 + 0.25 * vel_norm)) * np.exp(-t_local * (h - 1) * 0.65 / decay_tau)
                        note_sig += h_amp * np.sin(2.0 * math.pi * fh * t_local + 0.2 * h)
                    y[i0:i1] += (0.18 * vel_norm) * env * note_sig

    peak = float(np.max(np.abs(y))) if len(y) > 0 else 1.0
    if peak > 1e-8:
        y = 0.90 * (y / peak)
    if out_path is not None:
        wavfile.write(str(out_path), sr, y.astype(np.float32))
    return y


# ==============================================================================
# 5. Pure-Python ISO/IEC 18004 QR Code SVG Generator (Zero External Dependency!)
# ==============================================================================
def _gf256_mul(a: int, b: int) -> int:
    res = 0
    for _ in range(8):
        if b & 1:
            res ^= a
        hi = a & 0x80
        a = (a << 1) & 0xFF
        if hi:
            a ^= 0x11D
        b >>= 1
    return res


def _rs_encode(data: list[int], n_sym: int) -> list[int]:
    gen = [1]
    p_pow = 1
    for _ in range(n_sym):
        nxt = [0] * (len(gen) + 1)
        for j, g in enumerate(gen):
            nxt[j] ^= g
            nxt[j + 1] ^= _gf256_mul(g, p_pow)
        gen = nxt
        p_pow = _gf256_mul(p_pow, 2)

    msg = list(data) + [0] * n_sym
    for i in range(len(data)):
        coef = msg[i]
        if coef != 0:
            for j in range(1, len(gen)):
                msg[i + j] ^= _gf256_mul(gen[j], coef)
    return msg[len(data):]


def generate_qr_svg(text: str, box_size: int = 7, border: int = 3) -> str:
    """Generate a scannable ISO/IEC 18004 QR Code (Version 3-L, 29x29, up to 53 bytes) as an inline SVG."""
    raw = text.encode('utf-8')[:53]
    # Version 3, ECC Level L: 55 data codewords, 15 EC codewords, total 70 codewords
    total_data_cw = 55
    ec_cw = 15
    size = 29

    bits = [0, 1, 0, 0]  # Byte mode indicator (0100)
    for b in range(7, -1, -1):
        bits.append((len(raw) >> b) & 1)
    for byte_val in raw:
        for b in range(7, -1, -1):
            bits.append((byte_val >> b) & 1)
    for _ in range(min(4, total_data_cw * 8 - len(bits))):
        bits.append(0)
    while len(bits) % 8 != 0:
        bits.append(0)

    data_cws = []
    for i in range(0, len(bits), 8):
        val = 0
        for b in bits[i:i + 8]:
            val = (val << 1) | b
        data_cws.append(val)
    pad_bytes = [0xEC, 0x11]
    while len(data_cws) < total_data_cw:
        data_cws.append(pad_bytes[len(data_cws) % 2])

    full_cws = data_cws + _rs_encode(data_cws, ec_cw)
    stream_bits = []
    for cw in full_cws:
        for b in range(7, -1, -1):
            stream_bits.append((cw >> b) & 1)

    grid = np.zeros((size, size), dtype=int)
    reserved = np.zeros((size, size), dtype=bool)

    def place_finder(r0: int, c0: int) -> None:
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = r0 + dr, c0 + dc
                if 0 <= r < size and 0 <= c < size:
                    reserved[r, c] = True
                    if 0 <= dr <= 6 and 0 <= dc <= 6:
                        if dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4):
                            grid[r, c] = 1

    place_finder(0, 0)
    place_finder(0, size - 7)
    place_finder(size - 7, 0)

    # Alignment pattern for Version 3 at (22, 22)
    ar, ac = 22, 22
    for dr in range(-2, 3):
        for dc in range(-2, 3):
            reserved[ar + dr, ac + dc] = True
            if abs(dr) == 2 or abs(dc) == 2 or (dr == 0 and dc == 0):
                grid[ar + dr, ac + dc] = 1

    # Timing patterns
    for i in range(8, size - 8):
        reserved[6, i] = True
        grid[6, i] = 1 - (i % 2)
        reserved[i, 6] = True
        grid[i, 6] = 1 - (i % 2)

    # Dark module & reserve format info strips
    reserved[size - 8, 8] = True
    grid[size - 8, 8] = 1
    for i in range(9):
        reserved[8, i] = True
        reserved[i, 8] = True
    for i in range(8):
        reserved[8, size - 1 - i] = True
        reserved[size - 1 - i, 8] = True

    # Upward/downward 2-column zig-zag data placement (Mask 0: (r + c) % 2 == 0)
    bit_idx = 0
    col = size - 1
    upward = True
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for r in rows:
            for c_off in (0, 1):
                c = col - c_off
                if not reserved[r, c]:
                    b_val = stream_bits[bit_idx] if bit_idx < len(stream_bits) else 0
                    bit_idx += 1
                    if (r + c) % 2 == 0:
                        b_val ^= 1
                    grid[r, c] = b_val
        col -= 2
        upward = not upward

    # Format info bits for ECC Level L (01) + Mask 0 (000) -> 0x77C4 (111011111000100)
    fmt_bits = [int(ch) for ch in '111011111000100']
    fmt_coords_1 = [(8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
                    (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8)]
    fmt_coords_2 = [(size - 1 - i, 8) for i in range(7)] + [(8, size - 8 + i) for i in range(8)]
    for i, b_val in enumerate(fmt_bits):
        r1, c1 = fmt_coords_1[i]
        r2, c2 = fmt_coords_2[i]
        grid[r1, c1] = b_val
        grid[r2, c2] = b_val

    tot_px = (size + 2 * border) * box_size
    rects = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {tot_px} {tot_px}" width="{tot_px}" height="{tot_px}">',
        f'<rect width="{tot_px}" height="{tot_px}" rx="10" fill="#ffffff"/>',
    ]
    for r in range(size):
        for c in range(size):
            if grid[r, c]:
                x = (c + border) * box_size
                y = (r + border) * box_size
                rects.append(f'<rect x="{x}" y="{y}" width="{box_size}" height="{box_size}" fill="#0f172a"/>')
    rects.append('</svg>')
    return ''.join(rects)
