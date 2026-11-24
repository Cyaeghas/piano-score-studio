"""Pop-to-Piano Full-Song Audio Transcription & Symphonic Pop Solo Piano Arrangement Engine (v3.0).

Pipeline:
1. FFmpeg Stereo Audio Decoding -> 22050 Hz stereo (Mid/Side) + mono PCM across the FULL song (0:00 -> Outro).
2. Band-Limited Dual-Stage Harmonic-Percussive Source Separation (HPSS) + Dual-Stream Pitch Salience:
   - Vocal Stream: Center-channel Mid-Side spectral masking + vocal formant weighting (420..3500 Hz) for crystal-clear
     lead singing melody during active vocal phrases.
   - Instrumental Stream: Full-stereo harmonic comb salience across [E3..C6] capturing iconic piano/guitar/string/synth
     Intros (前奏), Interludes (间奏), Phrase-End Fills (句尾加花), and Outros (尾奏).
3. Rich Pop Harmony + Slash-Bass Inversion Estimation:
   - Decodes Major, Minor, maj7, m7, Dominant 7, and sus4 chords plus stepwise Slash-Bass Inversions (e.g. G/B, C/E,
     Am7/G, D/F#) from independent Bass-Register Root Chroma (C2..F3).
4. Automatic Song Structure & Dynamic Segmentation:
   - Segments full songs into [前奏 Intro (mp)], [主歌 Verse (mp)], [导歌 Pre-Chorus (mf)], [副歌 Chorus (f)],
     [间奏 Interlude (mf)], and [尾奏 Outro (mp)], driving 5 distinct 1-octave-ergonomic Left-Hand accompaniment
     textures (from lyrical half-arpeggios to rolling 16th-note Chorus arpeggios and upbeat Pop-Rock grooves) and
     2-to-3-note Right-Hand harmonic voicings.
5. 16th-Note Rhythmic Precision + Timestamp-Synchronized Full-Song LRC Alignment + Biomechanical Viterbi DP Fingering.
"""
from __future__ import annotations

import os
for _k in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'MKL_NUM_THREADS'):
    os.environ.setdefault(_k, '4')

import copy
import json
import math
import re
import subprocess
from pathlib import Path
import numpy as np
from scipy.ndimage import median_filter, uniform_filter1d

SR = 22050
N_FFT = 4096
HOP = 512
DT = HOP / SR  # ~0.02322 s

PITCH_CLASSES = ['C', 'C#', 'D', 'Eb', 'E', 'F', 'F#', 'G', 'Ab', 'A', 'Bb', 'B']
PITCH_CLASSES_SHARP = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B']
PITCH_CLASSES_FLAT = ['C', 'Db', 'D', 'Eb', 'E', 'F', 'Gb', 'G', 'Ab', 'A', 'Bb', 'B']

MAJOR_FIFTHS = {0: 0, 7: 1, 2: 2, 9: 3, 4: 4, 11: 5, 6: 6, 1: -5, 8: -4, 3: -3, 10: -2, 5: -1}
USE_FLATS_TONICS = {1, 3, 5, 8, 10}

KK_MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88], dtype=np.float64)
KK_MINOR = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17], dtype=np.float64)


def decode_audio_stereo_ffmpeg(
    audio_path: str | Path,
    start_s: float = 0.0,
    duration_s: float | None = 360.0,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Decode any audio file (.flac, .mp3, .wav, .m4a, .ogg) to 22050 Hz (mono, mid, side) float64 waveforms."""
    cmd = ['ffmpeg', '-v', 'error']
    if start_s > 0.0:
        cmd += ['-ss', f'{start_s:.3f}']
    if duration_s is not None and duration_s > 0.0:
        cmd += ['-t', f'{duration_s:.3f}']
    cmd += ['-i', str(audio_path), '-ar', str(SR), '-ac', '2', '-f', 'f32le', 'pipe:1']
    res = subprocess.run(cmd, capture_output=True, check=True)
    raw = np.frombuffer(res.stdout, dtype='<f4').astype(np.float64)
    if len(raw) >= 2:
        lr = raw[:(len(raw) // 2) * 2].reshape(-1, 2)
        mid = 0.5 * (lr[:, 0] + lr[:, 1])
        side = 0.5 * (lr[:, 0] - lr[:, 1])
    else:
        mid = raw
        side = np.zeros_like(mid)
    peak = float(np.max(np.abs(mid))) if len(mid) > 0 else 1.0
    if peak > 1e-8:
        mid = mid / peak
        side = side / peak
    return mid, mid, side


def decode_audio_ffmpeg(
    audio_path: str | Path,
    start_s: float = 0.0,
    duration_s: float | None = 360.0,
) -> np.ndarray:
    """Decode any audio file to 22050 Hz mono float64 waveform."""
    y_mono, _, _ = decode_audio_stereo_ffmpeg(audio_path, start_s=start_s, duration_s=duration_s)
    return y_mono


def compute_stft_hpss(
    y: np.ndarray,
    y_mid: np.ndarray | None = None,
    y_side: np.ndarray | None = None,
) -> dict[str, np.ndarray]:
    """Compute band-limited STFT (<= 4800 Hz), HPSS, Stereo Vocal Harmonic, and Smoothed RMS Energy."""
    if len(y) < N_FFT:
        y = np.pad(y, (0, N_FFT - len(y)))
    window = np.hanning(N_FFT).astype(np.float32)
    starts = np.arange(0, len(y) - N_FFT + 1, HOP)

    freqs_full = np.fft.rfftfreq(N_FFT, 1.0 / SR)
    max_bin = int(np.searchsorted(freqs_full, 4800.0)) + 1
    freqs = freqs_full[:max_bin]

    y32 = y.astype(np.float32, copy=False)
    frames = np.lib.stride_tricks.sliding_window_view(y32, N_FFT)[::HOP]
    if len(frames) > len(starts):
        frames = frames[:len(starts)]

    mag_m = np.abs(np.fft.rfft(frames * window, axis=1)[:, :max_bin]).astype(np.float32)

    if y_side is not None and len(y_side) >= len(y):
        ys32 = y_side.astype(np.float32, copy=False)
        frames_s = np.lib.stride_tricks.sliding_window_view(ys32, N_FFT)[::HOP][:len(frames)]
        mag_s = np.abs(np.fft.rfft(frames_s * window, axis=1)[:, :max_bin]).astype(np.float32)
        mag = np.sqrt(mag_m ** 2 + mag_s ** 2)
        has_stereo = float(np.mean(mag_s ** 2)) > 0.012 * float(np.mean(mag_m ** 2) + 1e-18)
    else:
        mag = mag_m
        mag_s = None
        has_stereo = False

    # Fast 2x-decimated Wiener HPSS masking (8x faster on 4-5 minute full songs with identical smooth masks)
    mag_sub = np.ascontiguousarray(mag[::2, ::2])
    harm_sub = median_filter(mag_sub, size=(9, 1), mode='nearest')
    perc_sub = median_filter(mag_sub, size=(1, 10), mode='nearest')
    h_p = harm_sub ** 2
    p_p = perc_sub ** 2
    mask_h_sub = h_p / np.maximum(h_p + p_p, 1e-18)
    mask_h = np.repeat(np.repeat(mask_h_sub, 2, axis=0), 2, axis=1)[:mag.shape[0], :mag.shape[1]]
    mask_p = 1.0 - mask_h

    mag_harm = (mag * mask_h).astype(np.float64)
    mag_perc = (mag * mask_p).astype(np.float64)
    S_harm = mag_harm ** 2
    S_perc = mag_perc ** 2

    if has_stereo and mag_s is not None:
        center_mask = np.clip((mag_m ** 2) / (mag_m ** 2 + 2.35 * (mag_s ** 2) + 1e-15), 0.0, 1.0) ** 1.65
        xc = (mag_m * center_mask).astype(np.float32)
        xc_sub = np.ascontiguousarray(xc[::2, ::2])
        hc_sub = median_filter(xc_sub, size=(8, 1), mode='nearest')
        pc_sub = median_filter(xc_sub, size=(1, 10), mode='nearest')
        vh_mask_sub = (hc_sub ** 2) / np.maximum(hc_sub ** 2 + pc_sub ** 2, 1e-18)
        vh_mask = np.repeat(np.repeat(vh_mask_sub, 2, axis=0), 2, axis=1)[:xc.shape[0], :xc.shape[1]]
        xv_center = (xc * vh_mask).astype(np.float64)
        mag_vocal = 0.88 * xv_center + 0.12 * mag_harm
        # Stereo accompaniment boost (wide-panned piano, guitar, strings) for clean Intro/Interlude extraction
        side_harm = (np.sqrt(0.45 * (mag_m ** 2) + 1.35 * (mag_s ** 2)) * mask_h).astype(np.float64)
    else:
        mag_vocal = mag_harm
        side_harm = mag_harm

    rms_raw = np.sqrt(np.mean(mag.astype(np.float64) ** 2, axis=1))
    rms_smooth = uniform_filter1d(rms_raw, size=max(3, int(round(1.2 / DT))))
    rms_p95 = max(float(np.percentile(rms_smooth, 95)), 1e-12)
    rms_env = np.clip(rms_smooth / rms_p95, 0.0, 1.25)

    times = (starts[:len(frames)] + N_FFT * 0.5) / SR
    return {
        'S_harm': S_harm,
        'S_perc': S_perc,
        'mag_harm': mag_harm,
        'mag_perc': mag_perc,
        'mag_vocal': mag_vocal,
        'mag_inst': side_harm,
        'rms_env': rms_env,
        'freqs': freqs,
        'times': times,
    }


def estimate_tempo_and_beats(stft_dict: dict[str, np.ndarray]) -> dict[str, float | np.ndarray]:
    """Estimate natural 4/4 Tempo (BPM) & beat phase, keeping ballads in [66..98 BPM] (with 16th-note notation)
    while promoting genuine drum-driven upbeat songs (e.g. 120..145 BPM pop-rock/disco)."""
    mag_h = stft_dict['mag_harm']
    mag_p = stft_dict['mag_perc']
    freqs = stft_dict['freqs']
    times = stft_dict['times']

    f_mask = (freqs >= 60.0) & (freqs <= 4000.0)
    log_h = np.log1p(20.0 * mag_h[:, f_mask])
    log_p = np.log1p(35.0 * mag_p[:, f_mask])

    flux_h = np.maximum(np.diff(log_h, axis=0, prepend=log_h[:1]), 0.0).mean(axis=1)
    flux_p = np.maximum(np.diff(log_p, axis=0, prepend=log_p[:1]), 0.0).mean(axis=1)
    onset_env = 0.50 * flux_h + 0.50 * flux_p
    onset_env = np.maximum(onset_env - median_filter(onset_env, size=15), 0.0)
    if float(np.max(onset_env)) > 1e-9:
        onset_env /= float(np.max(onset_env))

    perc_only = np.maximum(flux_p - median_filter(flux_p, size=15), 0.0)
    if float(np.max(perc_only)) > 1e-9:
        perc_only /= float(np.max(perc_only))

    bpm_candidates = np.linspace(64.0, 156.0, 185)
    n_frames = len(onset_env)
    ac = np.correlate(onset_env, onset_env, mode='full')[n_frames - 1:]
    ac_p = np.correlate(perc_only, perc_only, mode='full')[n_frames - 1:]

    best_bpm = 92.0
    best_score = -1.0
    perc_scores: dict[float, float] = {}

    for bpm in bpm_candidates:
        beat_period_s = 60.0 / bpm
        lag_f = beat_period_s / DT
        score = 0.0
        p_sc = 0.0
        for mult, w_m in [(1, 1.0), (2, 0.68), (4, 0.48)]:
            idx = int(round(mult * lag_f))
            if 1 <= idx < len(ac) - 1:
                score += w_m * float(0.25 * ac[idx - 1] + 0.50 * ac[idx] + 0.25 * ac[idx + 1])
                p_sc += w_m * float(0.25 * ac_p[idx - 1] + 0.50 * ac_p[idx] + 0.25 * ac_p[idx + 1])
        # Gentle pop tempo prior centered at 86 BPM (allows 66..96 ballads AND 115..140 upbeat pop-rock)
        prior = math.exp(-0.5 * ((bpm - 88.0) / 38.0) ** 2)
        score *= (0.84 + 0.16 * prior)
        perc_scores[float(bpm)] = p_sc
        if score > best_score:
            best_score = score
            best_bpm = float(round(bpm))

    # Fold accidental double-time (e.g. 136..154 BPM on a 68..77 BPM piano ballad) back to natural ballad tempo
    # UNLESS strong percussive drum backbeats drive the fast tempo (e.g. upbeat dance/rock)!
    if best_bpm >= 126.0:
        half_b = best_bpm * 0.5
        nearest_half = min(perc_scores.keys(), key=lambda x: abs(x - half_b))
        nearest_fast = min(perc_scores.keys(), key=lambda x: abs(x - best_bpm))
        perc_energy_ratio = float(np.mean(stft_dict['S_perc'])) / max(float(np.mean(stft_dict['S_harm'])), 1e-12)
        if perc_energy_ratio < 0.36 and perc_scores[nearest_half] >= 0.86 * perc_scores[nearest_fast]:
            best_bpm = float(round(half_b))

    beat_dur_s = 60.0 / best_bpm
    measure_dur_s = 4.0 * beat_dur_s
    phase_candidates = np.linspace(0.0, measure_dur_s, 96, endpoint=False)
    best_phase = 0.0
    best_p_score = -1.0
    t_end = float(times[-1]) if len(times) > 0 else 10.0

    for ph in phase_candidates:
        beat_times = np.arange(ph, t_end, beat_dur_s)
        if len(beat_times) == 0:
            continue
        b_idx = np.clip(np.round((beat_times - times[0]) / DT).astype(int), 0, len(onset_env) - 1)
        weights = np.where((np.arange(len(b_idx)) % 4) == 0, 1.45, 1.0)
        sc = float(np.sum(onset_env[b_idx] * weights))
        if sc > best_p_score:
            best_p_score = sc
            best_phase = float(ph)

    while best_phase >= beat_dur_s:
        best_phase -= beat_dur_s

    return {
        'bpm': best_bpm,
        'beat_dur_s': beat_dur_s,
        'first_beat_s': best_phase,
        'onset_env': onset_env,
    }


def compute_midi_salience_matrix(stft_dict: dict[str, np.ndarray]) -> tuple[np.ndarray, np.ndarray]:
    """Compute Dual-Stream Pitch Salience (Vocal Lead + Instrumental Intro/Interlude) + Full & Bass Chroma."""
    S_harm = stft_dict['S_harm']
    mag_vocal = stft_dict.get('mag_vocal', stft_dict['mag_harm'])
    mag_inst = stft_dict.get('mag_inst', stft_dict['mag_harm'])
    freqs = stft_dict['freqs']
    df = float(freqs[1] - freqs[0])
    n_frames, n_bins = S_harm.shape

    midi_pitches = np.arange(36, 89, dtype=int)  # 53 MIDI notes: C2..E6
    n_midi = len(midi_pitches)

    # 1) Full-mix harmonic salience for Chord, Bass Root Chroma & Instrumental Intro/Interlude Lead
    frame_e = S_harm.sum(axis=1, keepdims=True)
    mean_e = max(float(np.mean(frame_e)), 1e-18)
    S_bal = S_harm / np.power(frame_e + 0.25 * mean_e, 0.35)

    S_inst = mag_inst ** 2
    fe_inst = S_inst.sum(axis=1, keepdims=True)
    S_inst_bal = S_inst / np.power(fe_inst + 0.25 * max(float(np.mean(fe_inst)), 1e-18), 0.40)

    harm_sal = np.zeros((n_frames, n_midi), dtype=np.float64)
    inst_sal = np.zeros((n_frames, n_midi), dtype=np.float64)
    h_weights_chord = np.arange(1, 6, dtype=np.float64) ** -0.60

    for m_idx, midi_p in enumerate(midi_pitches):
        f0 = 440.0 * (2.0 ** ((midi_p - 69.0) / 12.0))
        f0_bin = int(round(f0 / df))
        if f0_bin >= n_bins:
            continue
        f0_energy = S_bal[:, max(1, f0_bin - 1):min(n_bins, f0_bin + 2)].max(axis=1)
        f0_inst = S_inst_bal[:, max(1, f0_bin - 1):min(n_bins, f0_bin + 2)].max(axis=1)
        comb = np.zeros(n_frames, dtype=np.float64)
        comb_i = np.zeros(n_frames, dtype=np.float64)
        for h, hw in enumerate(h_weights_chord, 1):
            fh = h * f0
            bh = int(round(fh / df))
            if bh >= n_bins:
                break
            lo_b, hi_b = max(1, bh - 1), min(n_bins, bh + 2)
            comb += hw * S_bal[:, lo_b:hi_b].max(axis=1)
            comb_i += hw * S_inst_bal[:, lo_b:hi_b].max(axis=1)
        s_val = np.sqrt(np.maximum(f0_energy * comb, 0.0))
        si_val = np.sqrt(np.maximum(f0_inst * comb_i, 0.0))
        if m_idx >= 12:
            s_val = np.maximum(s_val - 0.30 * harm_sal[:, m_idx - 12], 0.0)
            si_val = np.maximum(si_val - 0.34 * inst_sal[:, m_idx - 12], 0.0)
        harm_sal[:, m_idx] = s_val
        # Instrumental lead bell-curve preference around C4..A5 (MIDI 60..81) so bass roots don't hijack intro melody
        inst_reg_w = math.exp(-0.5 * ((midi_p - 69.0) / 10.5) ** 2) if midi_p >= 52 else 0.08
        inst_sal[:, m_idx] = si_val * inst_reg_w

    inst_env_raw = np.max(inst_sal[:, (55 - 36):(84 - 36)], axis=1)
    inst_p95 = max(float(np.percentile(inst_env_raw, 95)), 1e-12)
    stft_dict['inst_salience'] = inst_sal / max(float(np.max(inst_sal)), 1e-12)
    stft_dict['inst_env'] = np.clip(inst_env_raw / inst_p95, 0.0, 1.35)

    chroma = np.zeros((n_frames, 12), dtype=np.float64)
    bass_chroma = np.zeros((n_frames, 12), dtype=np.float64)
    for m_idx, midi_p in enumerate(midi_pitches):
        pc = int(midi_p % 12)
        if 40 <= midi_p <= 84:
            chroma[:, pc] += harm_sal[:, m_idx]
        if 36 <= midi_p <= 52:
            f0 = 440.0 * (2.0 ** ((midi_p - 69.0) / 12.0))
            b0 = int(round(f0 / df))
            if b0 < n_bins:
                bass_chroma[:, pc] += S_bal[:, max(1, b0 - 1):min(n_bins, b0 + 2)].max(axis=1)
    chroma /= np.maximum(chroma.sum(axis=1, keepdims=True), 1e-12)
    bass_chroma /= np.maximum(bass_chroma.sum(axis=1, keepdims=True), 1e-12)
    stft_dict['bass_chroma'] = bass_chroma

    # 2) Lead-Vocal Formant-Weighted Salience (rejects bass <115Hz, tracks male baritone B2..female soprano G5)
    f_weight = np.ones_like(freqs)
    f_weight[freqs < 115.0] = 0.0
    low_m = (freqs >= 115.0) & (freqs < 420.0)
    f_weight[low_m] = 0.22 + 0.78 * ((freqs[low_m] - 115.0) / 305.0)
    high_m = freqs > 3600.0
    f_weight[high_m] = np.exp(-((freqs[high_m] - 3600.0) / 1400.0) ** 2)

    Xv_w = mag_vocal * f_weight[None, :]
    vox_band = (freqs >= 380.0) & (freqs <= 3400.0)
    vox_env = np.sqrt(np.mean(Xv_w[:, vox_band] ** 2, axis=1))
    p95 = max(float(np.percentile(vox_env, 95)), 1e-12)
    vox_env = np.clip(vox_env / p95, 0.0, 1.35)
    stft_dict['vocal_env'] = vox_env

    fe_v = np.sqrt(np.mean(Xv_w ** 2, axis=1, keepdims=True))
    med_fe = max(float(np.median(fe_v)), 1e-12)
    Xv_norm = Xv_w / np.power(fe_v + 0.35 * med_fe, 0.55)

    salience = np.zeros((n_frames, n_midi), dtype=np.float64)
    vib_lo = 2.0 ** (-0.36 / 12.0)
    vib_hi = 2.0 ** (0.36 / 12.0)

    for m_idx, midi_p in enumerate(midi_pitches):
        if midi_p < 45 or midi_p > 83:
            salience[:, m_idx] = harm_sal[:, m_idx]
            continue
        f0 = 440.0 * (2.0 ** ((midi_p - 69.0) / 12.0))
        low_h = np.zeros(n_frames, dtype=np.float64)
        formant_h = np.zeros(n_frames, dtype=np.float64)
        sub_h = np.zeros(n_frames, dtype=np.float64)

        for sh in (0.5, 1.5, 2.5):
            f_sh = f0 * sh
            b_sh = int(round(f_sh / df))
            if 120.0 <= f_sh < 4200.0 and b_sh < n_bins:
                sub_h += Xv_norm[:, max(1, b_sh - 1):min(n_bins, b_sh + 2)].max(axis=1)

        for h in range(1, 9):
            fh = f0 * h
            if fh >= 4600.0:
                break
            b0 = max(1, int(math.floor((fh * vib_lo) / df)))
            b1 = min(n_bins, int(math.ceil((fh * vib_hi) / df)) + 1)
            if b0 >= b1:
                break
            pk = Xv_norm[:, b0:b1].max(axis=1)
            w = 0.87 ** (h - 1)
            if fh < 420.0:
                low_h += w * pk
            else:
                formant_h += w * pk

        f_gate = np.clip(formant_h / (0.22 * float(np.mean(formant_h)) + 1e-12), 0.0, 1.35)
        comb = (0.42 * low_h + 0.88 * formant_h) * f_gate
        sal_v = np.maximum(0.0, comb - 0.38 * sub_h) * np.clip(vox_env * 1.45, 0.12, 1.25)
        salience[:, m_idx] = sal_v

    return salience, chroma


def _format_chord_symbol(root_pc: int, quality: str, bass_pc: int | None, pc_names: list[str]) -> str:
    r_name = pc_names[root_pc % 12]
    suffix_map = {
        'maj': '',
        'min': 'm',
        'maj7': 'maj7',
        'm7': 'm7',
        '7': '7',
        'sus4': 'sus4',
    }
    base = f"{r_name}{suffix_map.get(quality, '')}"
    if bass_pc is not None and (bass_pc % 12) != (root_pc % 12):
        # Use sharp spelling on sharp-key secondary dominants (e.g. A7/C#, D/F#, E/G#)
        use_sharp_bass = (root_pc % 12) in (2, 4, 9, 11) and quality in ('maj', '7', 'maj7', 'sus4')
        b_names = PITCH_CLASSES_SHARP if use_sharp_bass else pc_names
        return f"{base}/{b_names[bass_pc % 12]}"
    return base


def estimate_key_and_chords(
    chroma: np.ndarray,
    times: np.ndarray,
    first_beat_s: float,
    beat_dur_s: float,
    n_measures: int,
    bass_chroma: np.ndarray | None = None,
    forced_key: tuple[int, str] | None = None,
) -> dict:
    """Estimate Global Key + Rich Pop Chords (maj, min, maj7, m7, 7, sus4) + Slash-Bass Inversions (e.g. G/B, Am7/G)."""
    # Weight opening exposition (first 75s) slightly stronger so late-song secondary dominants/modulations don't flip I vs V
    if len(times) > 100 and (times[-1] - times[0]) > 100.0:
        early_mask = times <= (times[0] + 95.0)
        avg_chroma = 0.35 * chroma[early_mask].mean(axis=0) + 0.65 * chroma.mean(axis=0)
        avg_bass = (
            0.35 * bass_chroma[early_mask].mean(axis=0) + 0.65 * bass_chroma.mean(axis=0)
            if bass_chroma is not None else np.zeros(12, dtype=np.float64)
        )
    else:
        avg_chroma = chroma.mean(axis=0)
        avg_bass = bass_chroma.mean(axis=0) if bass_chroma is not None else np.zeros(12, dtype=np.float64)

    if forced_key is not None:
        best_tonic, best_mode = int(forced_key[0]), str(forced_key[1])
    else:
        best_corr = -99.0
        best_tonic = 0
        best_mode = 'major'
        maj_intervals = (0, 2, 4, 5, 7, 9, 11)
        min_intervals = (0, 2, 3, 5, 7, 8, 10)
        for tonic in range(12):
            maj_prof = np.roll(KK_MAJOR, tonic)
            min_prof = np.roll(KK_MINOR, tonic)
            maj_pcs = {(tonic + iv) % 12 for iv in maj_intervals}
            min_pcs = {(tonic + iv) % 12 for iv in min_intervals}
            maj_scale_contrast = sum(float(avg_chroma[p]) for p in maj_pcs) - 1.72 * sum(float(avg_chroma[p]) for p in range(12) if p not in maj_pcs)
            min_scale_contrast = sum(float(avg_chroma[p]) for p in min_pcs) - 1.42 * sum(float(avg_chroma[p]) for p in range(12) if p not in min_pcs)
            bass_maj = 0.55 * float(avg_bass[tonic]) - 0.18 * float(avg_bass[(tonic + 7) % 12])
            bass_min = 0.55 * float(avg_bass[tonic]) - 0.18 * float(avg_bass[(tonic + 7) % 12])
            c_maj = 0.65 * float(np.corrcoef(avg_chroma, maj_prof)[0, 1]) + 0.55 * maj_scale_contrast + bass_maj
            c_min = 0.65 * float(np.corrcoef(avg_chroma, min_prof)[0, 1]) + 0.55 * min_scale_contrast + bass_min
            if c_maj > best_corr:
                best_corr = c_maj
                best_tonic = tonic
                best_mode = 'major'
            if c_min > best_corr:
                best_corr = c_min
                best_tonic = tonic
                best_mode = 'minor'

        # Dominant-pedal disambiguation (V with strong bass pedal vs true Tonic I):
        # e.g. A Major (has G#) vs D Major (has G natural): if b7th >> maj7th, best_tonic is V of (best_tonic + 5)%12!
        if best_mode == 'major':
            b7_pc = (best_tonic + 10) % 12
            maj7_pc = (best_tonic + 11) % 12
            subdom_tonic = (best_tonic + 5) % 12
            if float(avg_chroma[b7_pc]) > 1.25 * float(avg_chroma[maj7_pc]) and float(avg_chroma[subdom_tonic]) >= 0.75 * float(avg_chroma[best_tonic]):
                best_tonic = subdom_tonic

    rel_major_tonic = best_tonic if best_mode == 'major' else (best_tonic + 3) % 12
    fifths = MAJOR_FIFTHS.get(rel_major_tonic, 0)
    use_flats = rel_major_tonic in USE_FLATS_TONICS
    pc_names = PITCH_CLASSES_FLAT if use_flats else PITCH_CLASSES_SHARP
    key_name = f'{pc_names[best_tonic]} {"Major" if best_mode == "major" else "Minor"}'

    def _mk_tpl(root: int, ivs: list[int], weights: list[float]) -> np.ndarray:
        v = np.zeros(12, dtype=np.float64)
        for iv, w in zip(ivs, weights):
            v[(root + iv) % 12] = w
        return v / max(float(np.linalg.norm(v)), 1e-12)

    chord_vocab = []
    for root in range(12):
        rel_deg = (root - rel_major_tonic) % 12
        is_dia_maj = rel_deg in (0, 5, 7)
        is_dia_min = rel_deg in (2, 4, 9)

        chord_vocab.append({
            'root_pc': root, 'quality': 'maj', 'intervals': [0, 4, 7],
            'template': _mk_tpl(root, [0, 4, 7], [1.0, 0.86, 0.90]),
            'diatonic_bonus': 0.16 if is_dia_maj else 0.0,
        })
        chord_vocab.append({
            'root_pc': root, 'quality': 'min', 'intervals': [0, 3, 7],
            'template': _mk_tpl(root, [0, 3, 7], [1.0, 0.86, 0.90]),
            'diatonic_bonus': 0.16 if is_dia_min else 0.0,
        })
        # Rich pop 7th & sus4 colors on diatonic degrees
        if rel_deg in (0, 5):  # Imaj7, IVmaj7
            chord_vocab.append({
                'root_pc': root, 'quality': 'maj7', 'intervals': [0, 4, 7, 11],
                'template': _mk_tpl(root, [0, 4, 7, 11], [0.95, 0.82, 0.85, 0.72]),
                'diatonic_bonus': 0.145,
            })
        if rel_deg in (2, 4, 9):  # Dm7, Em7, Am7
            chord_vocab.append({
                'root_pc': root, 'quality': 'm7', 'intervals': [0, 3, 7, 10],
                'template': _mk_tpl(root, [0, 3, 7, 10], [0.95, 0.82, 0.85, 0.74]),
                'diatonic_bonus': 0.15,
            })
        if rel_deg in (7, 4):  # V7 (G7) and V7/vi (E7 — staple of Cantopop/Mandopop!)
            chord_vocab.append({
                'root_pc': root, 'quality': '7', 'intervals': [0, 4, 7, 10],
                'template': _mk_tpl(root, [0, 4, 7, 10], [0.96, 0.84, 0.84, 0.76]),
                'diatonic_bonus': 0.15 if rel_deg == 7 else 0.09,
            })
        if rel_deg in (7, 0, 2):  # Vsus4, Isus4, iisus4
            chord_vocab.append({
                'root_pc': root, 'quality': 'sus4', 'intervals': [0, 5, 7],
                'template': _mk_tpl(root, [0, 5, 7], [0.96, 0.86, 0.88]),
                'diatonic_bonus': 0.11,
            })

    n_slots = 2 * n_measures
    n_chords = len(chord_vocab)
    obs_scores = np.zeros((n_slots, n_chords), dtype=np.float64)
    slot_bass_vecs = np.zeros((n_slots, 12), dtype=np.float64)

    for s_idx in range(n_slots):
        t0 = first_beat_s + s_idx * 2.0 * beat_dur_s
        t1 = t0 + 2.0 * beat_dur_s
        mask = (times >= t0) & (times < t1)
        c_vec = chroma[mask].mean(axis=0) if np.any(mask) else avg_chroma
        b_vec = bass_chroma[mask].mean(axis=0) if (bass_chroma is not None and np.any(mask)) else avg_bass
        slot_bass_vecs[s_idx] = b_vec
        c_norm = c_vec / max(float(np.linalg.norm(c_vec)), 1e-12)
        for c_i, ch in enumerate(chord_vocab):
            r_pc = ch['root_pc']
            # Reward either root or 1st-inversion 3rd in bass so C/E and G/B aren't mislabeled as Em or Bm!
            third_pc = (r_pc + ch['intervals'][1]) % 12
            bass_support = max(float(b_vec[r_pc]), 0.82 * float(b_vec[third_pc])) if bass_chroma is not None else 0.0
            obs_scores[s_idx, c_i] = float(np.dot(c_norm, ch['template'])) + ch['diatonic_bonus'] + 0.22 * bass_support

    dp = np.zeros((n_slots, n_chords), dtype=np.float64)
    back = np.zeros((n_slots, n_chords), dtype=int)
    dp[0] = obs_scores[0]
    trans_mat = np.full((n_chords, n_chords), -0.075, dtype=np.float64)
    np.fill_diagonal(trans_mat, 0.055)

    for s_idx in range(1, n_slots):
        scores = dp[s_idx - 1][:, None] + trans_mat
        back[s_idx] = np.argmax(scores, axis=0)
        dp[s_idx] = obs_scores[s_idx] + np.max(scores, axis=0)

    path = np.zeros(n_slots, dtype=int)
    path[-1] = int(np.argmax(dp[-1]))
    for s_idx in range(n_slots - 2, -1, -1):
        path[s_idx] = back[s_idx + 1, path[s_idx + 1]]

    half_bar_chords = []
    for s_idx, idx in enumerate(path):
        base_ch = chord_vocab[idx]
        r_pc = int(base_ch['root_pc'])
        b_vec = slot_bass_vecs[s_idx]
        bass_pc = r_pc
        if bass_chroma is not None:
            best_b_val = float(b_vec[r_pc])
            # Detect genuine slash-bass inversions (e.g. G/B, C/E, Am7/G, D/F#)
            for iv in base_ch['intervals'][1:]:
                cand_b = (r_pc + iv) % 12
                if float(b_vec[cand_b]) > max(0.18, 1.32 * best_b_val):
                    best_b_val = float(b_vec[cand_b])
                    bass_pc = cand_b
        sym = _format_chord_symbol(r_pc, base_ch['quality'], bass_pc, pc_names)
        half_bar_chords.append({
            'symbol': sym,
            'root_pc': r_pc,
            'bass_pc': int(bass_pc),
            'quality': base_ch['quality'],
            'intervals': list(base_ch['intervals']),
        })

    return {
        'tonic_pc': int(best_tonic),
        'rel_major_tonic_pc': int(rel_major_tonic),
        'mode': best_mode,
        'fifths': int(fifths),
        'use_flats': bool(use_flats),
        'key_name': key_name,
        'tonic_name': pc_names[rel_major_tonic],
        'half_bar_chords': half_bar_chords,
    }


def midi_to_note_name_and_jianpu(
    midi_pitch: int,
    rel_major_tonic_pc: int,
    use_flats: bool = False,
) -> tuple[str, str, int, int]:
    """Convert MIDI pitch to scientific pitch name ('C4') and movable-do Jianpu ('1', '#4', '6,', "1'")."""
    pc = int(midi_pitch % 12)
    octave = int(midi_pitch // 12) - 1
    names = PITCH_CLASSES_FLAT if use_flats else PITCH_CLASSES_SHARP
    note_name = f'{names[pc]}{octave}'

    rel_semi = (midi_pitch - (60 + rel_major_tonic_pc))
    rel_oct = int(math.floor(rel_semi / 12.0))
    deg_semi = int(rel_semi - rel_oct * 12)

    jianpu_map = {
        0: '1', 1: '#1', 2: '2', 3: 'b3', 4: '3', 5: '4',
        6: '#4', 7: '5', 8: '#5', 9: '6', 10: 'b7', 11: '7'
    }
    base_num = jianpu_map[deg_semi]
    if rel_oct > 0:
        jianpu = base_num + ("'" * min(rel_oct, 2))
    elif rel_oct < 0:
        jianpu = base_num + (',' * min(-rel_oct, 2))
    else:
        jianpu = base_num

    return note_name, jianpu, deg_semi, rel_oct


def classify_song_sections(
    n_measures: int,
    first_beat_s: float,
    beat_dur_s: float,
    times: np.ndarray,
    rms_env: np.ndarray | None,
    vocal_windows_s: list[tuple[float, float]] | None = None,
    lrc_entries: list[tuple[float, str]] | None = None,
) -> tuple[list[dict], list[dict]]:
    """Classify each measure into Intro / Verse / Pre-Chorus / Chorus / Interlude / Outro with musical dynamics."""
    bar_dur_s = 4.0 * beat_dur_s
    bar_rms = np.zeros(n_measures, dtype=np.float64)
    bar_has_vox = np.zeros(n_measures, dtype=bool)

    for m_i in range(n_measures):
        t0 = first_beat_s + m_i * bar_dur_s
        t1 = t0 + bar_dur_s
        if rms_env is not None and len(times) > 0:
            mask = (times >= t0) & (times < t1)
            bar_rms[m_i] = float(np.mean(rms_env[mask])) if np.any(mask) else 0.55
        else:
            bar_rms[m_i] = 0.60

        if vocal_windows_s:
            for w0, w1 in vocal_windows_s:
                if min(t1, w1) - max(t0, w0) >= 0.22 * bar_dur_s:
                    bar_has_vox[m_i] = True
                    break
        else:
            bar_has_vox[m_i] = True

    # Identify Chorus windows from repeated LRC hook lines or top-energy vocal regions
    chorus_bars = np.zeros(n_measures, dtype=bool)
    if lrc_entries and len(lrc_entries) >= 8:
        counts: dict[str, int] = {}
        for _, tx in lrc_entries:
            if len(tx) >= 5:
                counts[tx] = counts.get(tx, 0) + 1
        hook_times = [t for t, tx in lrc_entries if counts.get(tx, 0) >= 2]
        if hook_times:
            for ht in hook_times:
                m_hook = int(np.clip(math.floor((ht - first_beat_s + 0.4) / bar_dur_s), 0, n_measures - 1))
                for k in range(m_hook, min(n_measures, m_hook + 4)):
                    if bar_has_vox[k]:
                        chorus_bars[k] = True

    if not np.any(chorus_bars) and n_measures >= 12:
        vox_rms = bar_rms[bar_has_vox] if np.any(bar_has_vox) else bar_rms
        thresh = float(np.percentile(vox_rms, 62))
        start_min = max(2, int(0.22 * n_measures)) if n_measures >= 24 else 0
        for m_i in range(start_min, n_measures):
            if bar_has_vox[m_i] and bar_rms[m_i] >= thresh:
                chorus_bars[m_i] = True
        # Smooth isolated 1-bar chorus flips
        for m_i in range(1, n_measures - 1):
            if chorus_bars[m_i - 1] == chorus_bars[m_i + 1]:
                chorus_bars[m_i] = chorus_bars[m_i - 1]

    vox_indices = np.where(bar_has_vox)[0]
    first_vox_bar = int(vox_indices[0]) if len(vox_indices) > 0 else 0
    last_vox_bar = int(vox_indices[-1]) if len(vox_indices) > 0 else (n_measures - 1)

    raw_types: list[str] = []
    for m_i in range(n_measures):
        if vocal_windows_s and m_i < first_vox_bar:
            raw_types.append('intro')
        elif vocal_windows_s and m_i > last_vox_bar + 1:
            raw_types.append('outro')
        elif vocal_windows_s and not bar_has_vox[m_i]:
            # Check if part of >= 2-bar instrumental break
            prev_nv = (m_i > 0 and not bar_has_vox[m_i - 1])
            next_nv = (m_i + 1 < n_measures and not bar_has_vox[m_i + 1])
            if prev_nv or next_nv:
                raw_types.append('interlude')
            else:
                raw_types.append('chorus' if (m_i > 0 and chorus_bars[m_i - 1]) else 'verse')
        elif chorus_bars[m_i]:
            raw_types.append('chorus')
        else:
            # Check if 1..4 bars right before Chorus with rising energy -> Pre-Chorus
            look_end = min(n_measures, m_i + 4)
            if any(chorus_bars[k] for k in range(m_i + 1, look_end)) and bar_rms[m_i] >= float(np.median(bar_rms)) * 0.92:
                raw_types.append('prechorus')
            else:
                raw_types.append('verse')

    label_map = {
        'intro': ('前奏 Intro', 'mp', 0.86),
        'verse': ('主歌 Verse', 'mp', 0.90),
        'prechorus': ('导歌 Pre-Chorus', 'mf', 1.00),
        'chorus': ('副歌 Chorus', 'f', 1.12),
        'interlude': ('间奏 Interlude', 'mf', 0.95),
        'outro': ('尾奏 Outro', 'mp', 0.82),
    }

    per_measure: list[dict] = []
    sections_summary: list[dict] = []
    type_counts: dict[str, int] = {}
    prev_t = None

    for m_i, stype in enumerate(raw_types):
        base_lbl, dyn, vel_sc = label_map[stype]
        marker = ''
        if stype != prev_t:
            if stype in ('verse', 'chorus', 'interlude') and n_measures >= 24:
                type_counts[stype] = type_counts.get(stype, 0) + 1
                cn_part, en_part = base_lbl.split(' ', 1)
                cnt = type_counts[stype]
                marker = f'{cn_part}{cnt} {en_part} {cnt}' if cnt > 1 or n_measures >= 36 else base_lbl
            else:
                marker = base_lbl
            sections_summary.append({
                'measure': m_i + 1,
                'time_s': round(first_beat_s + m_i * bar_dur_s, 2),
                'type': stype,
                'label': marker,
                'dynamic': dyn,
            })
            prev_t = stype

        per_measure.append({
            'section_type': stype,
            'section_marker': marker,
            'dynamic': dyn,
            'vel_scale': vel_sc,
        })

    return per_measure, sections_summary


def _viterbi_track_pitch(
    sal_slice: np.ndarray,
    rest_scores: np.ndarray,
    diatonic_pcs: set[int],
    midi_min: int,
    center_midi: float = 66.0,
) -> np.ndarray:
    """Smooth Viterbi pitch tracker with harmonic octave-jump suppression."""
    sal = sal_slice.copy()
    n_frames, n_p = sal.shape
    for p_i in range(n_p):
        midi_p = midi_min + p_i
        reg_prior = math.exp(-0.5 * ((midi_p - center_midi) / 11.0) ** 2)
        scale_bonus = 1.15 if (midi_p % 12) in diatonic_pcs else 0.90
        sal[:, p_i] *= (0.72 + 0.28 * reg_prior) * scale_bonus

    sal_max = max(float(np.max(sal)), 1e-12)
    sal /= sal_max

    n_states = n_p + 1
    dp = np.zeros((n_frames, n_states), dtype=np.float64)
    back = np.zeros((n_frames, n_states), dtype=int)

    p_grid = np.arange(n_p)
    pitch_diff = np.abs(p_grid[:, None] - p_grid[None, :])
    trans = np.zeros((n_states, n_states), dtype=np.float64)
    trans[:n_p, :n_p] = (
        -0.042 * pitch_diff
        - 0.22 * (pitch_diff > 5)
        - 0.55 * (pitch_diff > 9)
        - 0.75 * (pitch_diff == 12)
        - 2.10 * (pitch_diff > 12)
    )
    np.fill_diagonal(trans[:n_p, :n_p], 0.11)
    trans[:n_p, n_p] = -0.13
    trans[n_p, :n_p] = -0.13
    trans[n_p, n_p] = 0.06

    dp[0, :n_p] = sal[0]
    dp[0, n_p] = rest_scores[0]
    for t_i in range(1, n_frames):
        cand = dp[t_i - 1][:, None] + trans
        back[t_i] = np.argmax(cand, axis=0)
        obs = np.append(sal[t_i], rest_scores[t_i])
        dp[t_i] = obs + np.max(cand, axis=0)

    state_seq = np.zeros(n_frames, dtype=int)
    state_seq[-1] = int(np.argmax(dp[-1]))
    for t_i in range(n_frames - 2, -1, -1):
        state_seq[t_i] = back[t_i + 1, state_seq[t_i + 1]]
    return state_seq


def extract_viterbi_melody_and_arrange(
    stft_dict: dict[str, np.ndarray],
    beat_info: dict,
    salience: np.ndarray,
    chroma: np.ndarray,
    max_measures: int = 180,
    forced_key: tuple[int, str] | None = None,
    vocal_windows_s: list[tuple[float, float]] | None = None,
    lrc_entries: list[tuple[float, str]] | None = None,
) -> dict:
    """Extract Dual-Stream Melody (Vocal + Intro/Interlude/Outro/Fills) and build Symphonic Pop Piano Arrangements."""
    times = stft_dict['times']
    first_beat_s = float(beat_info['first_beat_s'])
    beat_dur_s = float(beat_info['beat_dur_s'])
    bpm = float(beat_info['bpm'])
    onset_env = beat_info['onset_env']
    bass_chroma = stft_dict.get('bass_chroma')
    vocal_env = stft_dict.get('vocal_env')
    inst_sal_full = stft_dict.get('inst_salience', salience)
    inst_env = stft_dict.get('inst_env')
    rms_env = stft_dict.get('rms_env')

    total_avail_measures = int(max(1, math.floor((times[-1] - first_beat_s) / (4.0 * beat_dur_s))))
    n_measures = total_avail_measures if (max_measures is None or max_measures <= 0) else min(int(max_measures), total_avail_measures)

    key_info = estimate_key_and_chords(
        chroma, times, first_beat_s, beat_dur_s, n_measures,
        bass_chroma=bass_chroma, forced_key=forced_key,
    )
    rel_major_tonic = key_info['rel_major_tonic_pc']
    use_flats = key_info['use_flats']
    half_bar_chords = key_info['half_bar_chords']

    section_meta, sections_summary = classify_song_sections(
        n_measures, first_beat_s, beat_dur_s, times, rms_env,
        vocal_windows_s=vocal_windows_s, lrc_entries=lrc_entries,
    )

    diatonic_pcs = {(rel_major_tonic + off) % 12 for off in (0, 2, 4, 5, 7, 9, 11)}
    n_frames = salience.shape[0]

    def is_in_vocal_window(t_mid: float) -> bool:
        if not vocal_windows_s:
            return True
        for w0, w1 in vocal_windows_s:
            if (w0 - 0.16) <= t_mid <= (w1 + 0.20):
                return True
        return False

    frame_in_vox = np.array([is_in_vocal_window(float(t)) for t in times], dtype=bool)

    # 1) Vocal Lead Viterbi Tracker across [B2 (47) .. G5 (79)]
    mel_midi_min, mel_midi_max = 47, 79
    mel_sal = salience[:, (mel_midi_min - 36):(mel_midi_max - 36 + 1)]
    n_p_vox = mel_sal.shape[1]
    vox_peaks = mel_midi_min + np.argmax(mel_sal, axis=1)
    strong_v = (np.max(mel_sal, axis=1) > 0.28 * float(np.max(mel_sal))) & frame_in_vox
    coarse_center = float(np.median(vox_peaks[strong_v])) if np.any(strong_v) else 62.0
    coarse_center = float(np.clip(coarse_center, 52.0, 70.0))

    vox_rest_scores = np.where(frame_in_vox, 0.045, 0.22) if vocal_windows_s else np.full(n_frames, 0.13)
    vox_seq = _viterbi_track_pitch(mel_sal, vox_rest_scores, diatonic_pcs, mel_midi_min, center_midi=coarse_center)

    # 2) Instrumental Lead Viterbi Tracker across [E3 (52) .. C6 (84)] for Intros / Interludes / Fills / Outros
    inst_midi_min, inst_midi_max = 52, 84
    inst_sal = inst_sal_full[:, (inst_midi_min - 36):(inst_midi_max - 36 + 1)]
    n_p_inst = inst_sal.shape[1]
    inst_rest_scores = np.full(n_frames, 0.13, dtype=np.float64)
    inst_seq = _viterbi_track_pitch(inst_sal, inst_rest_scores, diatonic_pcs, inst_midi_min, center_midi=69.0)

    # Rigid Whole-Song Octave Placement for Vocal Lead -> Right-Hand Treble Staff [58..80]
    voiced_midis = np.array(
        [mel_midi_min + s for f_i, s in enumerate(vox_seq) if s < n_p_vox and frame_in_vox[f_i]],
        dtype=np.float64,
    )
    if len(voiced_midis) == 0:
        voiced_midis = np.array([mel_midi_min + s for s in vox_seq if s < n_p_vox], dtype=np.float64)

    global_oct_shift = 0
    if len(voiced_midis) > 0:
        best_shift = 0
        best_in_range = -1e9
        for cand_shift in (-12, 0, 12, 24):
            shifted = voiced_midis + cand_shift
            in_zone = float(np.mean((shifted >= 60.0) & (shifted <= 78.0)))
            med_dist = abs(float(np.median(shifted)) - 68.0) / 24.0
            sc = in_zone - 0.25 * med_dist
            if sc > best_in_range:
                best_in_range = sc
                best_shift = cand_shift
        global_oct_shift = best_shift

    def place_in_treble_register(p_raw: int, shift: int = global_oct_shift) -> int:
        p = int(p_raw + shift)
        while p < 58:
            p += 12
        while p > 81:
            p -= 12
        return p

    arrangements = {}
    for diff_mode in ('easy', 'original'):
        # 16th-note resolution (0.25 beat) in Original mode for ballads/mid-tempo (BPM <= 104)!
        slots_per_beat = 4 if (diff_mode == 'original' and bpm <= 104.0) else 2
        slots_per_bar = 4 * slots_per_beat
        slot_beats = 1.0 / slots_per_beat
        slot_dur_s = beat_dur_s * slot_beats
        valid_run_lens = {1, 2, 3, 4, 6, 8, 12, 16} if slots_per_beat == 4 else {1, 2, 3, 4, 6, 8}

        measures_out = []
        prev_lh_bass = 43

        for m_idx in range(n_measures):
            bar_t0 = first_beat_s + m_idx * 4.0 * beat_dur_s
            chord_first_half = half_bar_chords[2 * m_idx]
            chord_second_half = half_bar_chords[2 * m_idx + 1]
            s_meta = section_meta[m_idx]
            stype = s_meta['section_type']
            vel_scale = float(s_meta['vel_scale'])
            is_last_measure = (m_idx == n_measures - 1)

            slot_pitches: list[int | None] = []
            slot_is_inst: list[bool] = []
            slot_reartic: list[bool] = []

            for s_i in range(slots_per_bar):
                st0 = bar_t0 + s_i * slot_dur_s
                st1 = st0 + slot_dur_s
                t_mid = 0.5 * (st0 + st1)
                f_mask = (times >= st0) & (times < st1)
                if not np.any(f_mask):
                    fn = int(np.clip(round((st0 - times[0]) / DT), 0, n_frames - 1))
                    v_slice = vox_seq[fn:fn + 1]
                    i_slice = inst_seq[fn:fn + 1]
                    on_val = float(onset_env[fn])
                    v_lvl = float(vocal_env[fn]) if vocal_env is not None else 1.0
                    i_lvl = float(inst_env[fn]) if inst_env is not None else 0.5
                else:
                    v_slice = vox_seq[f_mask]
                    i_slice = inst_seq[f_mask]
                    on_val = float(np.max(onset_env[f_mask]))
                    v_lvl = float(np.mean(vocal_env[f_mask])) if vocal_env is not None else 1.0
                    i_lvl = float(np.mean(inst_env[f_mask])) if inst_env is not None else 0.5

                in_vox = is_in_vocal_window(t_mid)
                is_beat = (s_i % slots_per_beat) == 0
                is_eighth = (slots_per_beat == 4 and (s_i % 2) == 0) or is_beat

                if in_vox:
                    voiced_v = v_slice[v_slice < n_p_vox]
                    min_v = 0.03 if vocal_windows_s else 0.09
                    if len(voiced_v) > 0 and v_lvl >= min_v:
                        vals, counts = np.unique(voiced_v, return_counts=True)
                        dom_v = int(vals[np.argmax(counts)])
                        slot_pitches.append(place_in_treble_register(mel_midi_min + dom_v))
                        slot_is_inst.append(False)
                    else:
                        slot_pitches.append(None)
                        slot_is_inst.append(False)
                else:
                    # Instrumental section (Intro / Interlude / Outro) or inter-phrase instrumental fill!
                    allow_inst = (stype in ('intro', 'interlude', 'outro')) or (diff_mode == 'original' and is_eighth)
                    voiced_i = i_slice[i_slice < n_p_inst]
                    if allow_inst and len(voiced_i) > 0 and i_lvl >= 0.13:
                        # Avoid cluttering odd 16th slots in intro/interlude unless onset is crisp
                        if slots_per_beat == 4 and (s_i % 2 == 1) and on_val < 0.46:
                            prev_p = slot_pitches[-1] if slot_pitches else None
                            slot_pitches.append(prev_p)
                            slot_is_inst.append(True)
                        else:
                            vals, counts = np.unique(voiced_i, return_counts=True)
                            dom_i = int(vals[np.argmax(counts)])
                            slot_pitches.append(place_in_treble_register(inst_midi_min + dom_i, shift=0))
                            slot_is_inst.append(True)
                    else:
                        slot_pitches.append(None)
                        slot_is_inst.append(True)

                if slots_per_beat == 4:
                    thresh = 0.36 if is_beat else (0.46 if is_eighth else 0.58)
                else:
                    thresh = (0.38 if is_beat else 0.52) if diff_mode == 'original' else (0.45 if is_beat else 0.65)
                slot_reartic.append(on_val >= thresh)

            # Smooth 1-slot breath/micro dropouts inside active phrases
            for s_i in range(1, slots_per_bar):
                if slot_pitches[s_i] is None and slot_pitches[s_i - 1] is not None:
                    if (s_i % slots_per_beat) != 0 and slot_is_inst[s_i] == slot_is_inst[s_i - 1]:
                        slot_pitches[s_i] = slot_pitches[s_i - 1]
                        slot_reartic[s_i] = False

            # Suppress isolated 1-slot 16th-note pitch blips without strong onset
            if slots_per_beat == 4:
                for s_i in range(1, slots_per_bar - 1):
                    if (s_i % 2 == 1) and not slot_reartic[s_i]:
                        if slot_pitches[s_i - 1] == slot_pitches[s_i + 1] and slot_pitches[s_i] != slot_pitches[s_i - 1]:
                            slot_pitches[s_i] = slot_pitches[s_i - 1]
                            slot_is_inst[s_i] = slot_is_inst[s_i - 1]

            # Phrase-End Instrumental Fill-in (句尾加花) in Original mode when 2nd half of bar is silent rest
            half_slot = slots_per_bar // 2
            if diff_mode == 'original' and not is_last_measure and all(p is None for p in slot_pitches[half_slot:]):
                if any(p is not None for p in slot_pitches[:half_slot]):
                    ch2 = chord_second_half
                    fill_pcs = [(ch2['root_pc'] + iv) % 12 for iv in ch2['intervals'][:3]]
                    # Build gentle ascending 3-note chordal echo on beats 2.5, 3.0, 3.5 in [62..74]
                    echo_notes = []
                    cur_m = 60 + fill_pcs[0]
                    if cur_m < 62:
                        cur_m += 12
                    echo_notes.append(cur_m)
                    for pc_next in fill_pcs[1:]:
                        cand = cur_m + ((pc_next - cur_m) % 12)
                        if cand <= cur_m:
                            cand += 12
                        if cand <= 76:
                            echo_notes.append(cand)
                            cur_m = cand
                    step_sl = slots_per_beat // 2  # 0.5 beat eighth notes
                    start_sl = half_slot + step_sl  # beat 2.5
                    for e_idx, ep in enumerate(echo_notes):
                        sl0 = start_sl + e_idx * step_sl
                        for k in range(sl0, min(slots_per_bar, sl0 + step_sl)):
                            slot_pitches[k] = int(ep)
                            slot_is_inst[k] = True
                            slot_reartic[k] = (k == sl0)

            rh_events = []
            s_cur = 0
            while s_cur < slots_per_bar:
                p_cur = slot_pitches[s_cur]
                inst_cur = slot_is_inst[s_cur]
                # Respect half-bar boundary (beat 2.0) unless whole-bar rest/sustain starting at 0
                if s_cur == 0 and all(x == p_cur and slot_is_inst[k] == inst_cur and (k == 0 or not slot_reartic[k]) for k, x in enumerate(slot_pitches)):
                    max_len = slots_per_bar
                elif s_cur < half_slot:
                    max_len = half_slot - s_cur
                else:
                    max_len = slots_per_bar - s_cur

                # On odd 16th-note offbeats, cap run_len so rhythms stay readable (0.25 or 0.50 syncopation)
                if slots_per_beat == 4 and (s_cur % 2 == 1):
                    max_len = min(max_len, 2 if (s_cur % 4 == 1) else 1)

                run_len = 1
                while run_len < max_len:
                    s_nxt = s_cur + run_len
                    if (
                        slot_pitches[s_nxt] == p_cur
                        and slot_is_inst[s_nxt] == inst_cur
                        and not (p_cur is not None and slot_reartic[s_nxt])
                    ):
                        run_len += 1
                    else:
                        break
                while run_len not in valid_run_lens and run_len > 1:
                    run_len -= 1

                dur_beats = round(run_len * slot_beats, 4)
                beat_pos = round(s_cur * slot_beats, 4)
                ch_active = chord_first_half if beat_pos < 2.0 else chord_second_half

                if p_cur is None:
                    rh_events.append({
                        'is_rest': True,
                        'beat_start': beat_pos,
                        'duration_beats': dur_beats,
                        'pitches': [],
                    })
                else:
                    note_name, jianpu, _, _ = midi_to_note_name_and_jianpu(p_cur, rel_major_tonic, use_flats)
                    pitches_list = [int(p_cur)]

                    # Section-aware Right-Hand Chord Voicings (strictly <= 12 semitones, min MIDI >= 57)
                    if diff_mode == 'original' and p_cur >= 62:
                        chord_pcs = {(ch_active['root_pc'] + iv) % 12 for iv in ch_active['intervals']}
                        want_3note = (
                            (stype == 'chorus' and beat_pos in (0.0, 2.0) and dur_beats >= 0.5 and p_cur >= 65)
                            or (stype in ('prechorus', 'outro') and beat_pos == 0.0 and dur_beats >= 1.0 and p_cur >= 65)
                            or (is_last_measure and beat_pos == 0.0 and p_cur >= 65)
                        )
                        want_2note = (
                            want_3note
                            or (beat_pos in (0.0, 2.0) and dur_beats >= 0.75)
                            or (stype == 'chorus' and beat_pos in (1.0, 3.0) and dur_beats >= 0.75)
                        )
                        if want_2note:
                            inner_cands = [
                                c for c in range(p_cur - 3, max(56, p_cur - 10), -1)
                                if (c % 12) in chord_pcs
                            ]
                            if want_3note and len(inner_cands) >= 2:
                                top_in = inner_cands[0]
                                bot_in = next((b for b in inner_cands[1:] if top_in - b >= 3 and p_cur - b <= 10), None)
                                if bot_in is not None:
                                    pitches_list.extend([int(top_in), int(bot_in)])
                                else:
                                    pitches_list.append(int(top_in))
                            elif inner_cands:
                                pitches_list.append(int(inner_cands[0]))

                    base_vel = 84 if (beat_pos in (0.0, 2.0)) else (76 if (beat_pos in (1.0, 3.0)) else 70)
                    if inst_cur and stype not in ('intro', 'interlude', 'outro'):
                        base_vel -= 12  # Delicate fill-in cue dynamic
                    vel_final = int(np.clip(round(base_vel * vel_scale), 48, 108))

                    rh_events.append({
                        'is_rest': False,
                        'is_interlude': bool(inst_cur),
                        'beat_start': beat_pos,
                        'duration_beats': dur_beats,
                        'pitches': sorted(set(pitches_list)),
                        'lead_pitch': int(p_cur),
                        'note_name': note_name,
                        'jianpu': jianpu,
                        'fingering': 3,
                        'fingering_label': '3',
                        'lyric': '',
                        'velocity': vel_final,
                    })
                s_cur += run_len

            # Left-Hand Bass Clef Accompaniment: 5 Section-Aware Idiomatic Pop Piano Textures
            # Strictly below Right Hand (bass in [38..50], top <= 62, hand span <= 12 semitones!)
            min_rh_bar = min((min(e['pitches']) for e in rh_events if not e['is_rest'] and e['pitches']), default=64)
            lh_events = []

            for half_i, ch in enumerate((chord_first_half, chord_second_half)):
                b0 = half_i * 2.0
                bass_pc = int(ch.get('bass_pc', ch['root_pc']))
                root_pc = int(ch['root_pc'])

                cand_basses = [36 + bass_pc, 48 + bass_pc]
                max_allowed_bass = min(50, min_rh_bar - 13)
                valid_basses = [r for r in cand_basses if 38 <= r <= max(38, max_allowed_bass)]
                if not valid_basses:
                    r_base = 36 + bass_pc
                    valid_basses = [r_base + 12 if r_base < 38 else r_base]
                bass_midi = min(valid_basses, key=lambda r: abs(r - prev_lh_bass))
                prev_lh_bass = bass_midi

                if bass_pc != root_pc:
                    # Slash-Bass Inversion Voicing (e.g. G/B -> B2 - D3 - G3, span = 8 semitones, includes 3rd!)
                    up_root = bass_midi + ((root_pc - bass_pc) % 12)
                    if up_root <= bass_midi:
                        up_root += 12
                    if up_root - bass_midi > 12:
                        up_root -= 12
                    chord_tones_up = sorted({
                        bass_midi + ((root_pc + iv - bass_pc) % 12)
                        for iv in ch['intervals']
                        if 3 <= ((root_pc + iv - bass_pc) % 12) <= 11
                    })
                    mid_midi = chord_tones_up[0] if chord_tones_up else min(bass_midi + 5, up_root)
                    top_midi = min(bass_midi + 12, max(up_root, chord_tones_up[-1] if chord_tones_up else up_root))
                    mid_finger = 3 if (mid_midi - bass_midi) <= 5 else 2
                else:
                    mid_midi = bass_midi + 7  # Clean open fifth
                    top_midi = bass_midi + 12  # Octave
                    mid_finger = 2
                    # Color 7th on high-bass m7 / maj7 / 7 chords (span = 10 or 11 semitones <= 1 octave!)
                    if ch['quality'] in ('m7', 'maj7', '7') and bass_midi >= 43 and len(ch['intervals']) >= 4:
                        sev_midi = bass_midi + ch['intervals'][3]
                    else:
                        sev_midi = top_midi

                def _lh_note(beat_st: float, dur_b: float, p_list: list[int], f_num: int, f_lbl: str, base_v: int) -> dict:
                    lead_p = max(p_list)
                    nn, jp, _, _ = midi_to_note_name_and_jianpu(lead_p, rel_major_tonic, use_flats)
                    return {
                        'is_rest': False,
                        'beat_start': round(beat_st, 4),
                        'duration_beats': round(dur_b, 4),
                        'pitches': sorted(int(x) for x in p_list),
                        'lead_pitch': int(lead_p),
                        'note_name': nn,
                        'jianpu': jp,
                        'fingering': int(f_num),
                        'fingering_label': f_lbl,
                        'velocity': int(np.clip(round(base_v * vel_scale), 42, 92)),
                    }

                if diff_mode == 'easy':
                    lh_events.append(_lh_note(b0, 1.0, [bass_midi], 5, '5', 62))
                    lh_events.append(_lh_note(b0 + 1.0, 1.0, [mid_midi], 1, '1', 56))
                elif is_last_measure and half_i == 1:
                    # Final resonant rolled chord resolution
                    lh_events.append(_lh_note(b0, 2.0, [bass_midi, mid_midi, top_midi], 5, '5/2/1', 66))
                elif stype in ('intro', 'outro'):
                    # Pattern 1: Lyrical half-bar breathing arpeggio (0.5 + 0.5 + 1.0)
                    lh_events.append(_lh_note(b0, 0.5, [bass_midi], 5, '5', 62))
                    lh_events.append(_lh_note(b0 + 0.5, 0.5, [mid_midi], mid_finger, str(mid_finger), 55))
                    lh_events.append(_lh_note(b0 + 1.0, 1.0, [top_midi], 1, '1', 59))
                elif stype == 'verse':
                    # Pattern 2: Expressive Verse (Half 1 breathes on beat 2; Half 2 flows with 7th/octave color)
                    if half_i == 0:
                        lh_events.append(_lh_note(b0, 0.5, [bass_midi], 5, '5', 64))
                        lh_events.append(_lh_note(b0 + 0.5, 0.5, [mid_midi], mid_finger, str(mid_finger), 56))
                        lh_events.append(_lh_note(b0 + 1.0, 1.0, [top_midi], 1, '1', 60))
                    else:
                        c_top = sev_midi if bass_pc == root_pc else top_midi
                        lh_events.append(_lh_note(b0, 0.5, [bass_midi], 5, '5', 64))
                        lh_events.append(_lh_note(b0 + 0.5, 0.5, [mid_midi], mid_finger, str(mid_finger), 56))
                        lh_events.append(_lh_note(b0 + 1.0, 0.5, [c_top], 1, '1', 61))
                        lh_events.append(_lh_note(b0 + 1.5, 0.5, [mid_midi], mid_finger, str(mid_finger), 55))
                elif stype in ('prechorus', 'interlude'):
                    # Pattern 3: Syncopated Pop Dotted Flow (0.5 + 0.5 + 0.75 + 0.25 pickup)
                    if slots_per_beat == 4:
                        lh_events.append(_lh_note(b0, 0.5, [bass_midi], 5, '5', 68))
                        lh_events.append(_lh_note(b0 + 0.5, 0.5, [mid_midi], mid_finger, str(mid_finger), 60))
                        lh_events.append(_lh_note(b0 + 1.0, 0.75, [top_midi], 1, '1', 64))
                        lh_events.append(_lh_note(b0 + 1.75, 0.25, [mid_midi], mid_finger, str(mid_finger), 58))
                    else:
                        lh_events.append(_lh_note(b0, 0.5, [bass_midi], 5, '5', 68))
                        lh_events.append(_lh_note(b0 + 0.5, 0.5, [mid_midi], mid_finger, str(mid_finger), 60))
                        lh_events.append(_lh_note(b0 + 1.0, 0.5, [top_midi], 1, '1', 64))
                        lh_events.append(_lh_note(b0 + 1.5, 0.5, [mid_midi], mid_finger, str(mid_finger), 58))
                else:
                    # Pattern 4 & 5: Chorus Climax!
                    if slots_per_beat == 4:
                        # Classic Rolling 16th-Note Pop Ballad Chorus Arpeggio (4x 16th + 2x 8th = 2.0 beats)
                        c_top = sev_midi if (bass_pc == root_pc and half_i == 1) else top_midi
                        arp_16 = [
                            (0.00, 0.25, [bass_midi], 5, '5', 72),
                            (0.25, 0.25, [mid_midi], mid_finger, str(mid_finger), 61),
                            (0.50, 0.25, [top_midi], 1, '1', 65),
                            (0.75, 0.25, [mid_midi], mid_finger, str(mid_finger), 60),
                            (1.00, 0.50, [c_top], 1, '1', 67),
                            (1.50, 0.50, [mid_midi], mid_finger, str(mid_finger), 61),
                        ]
                        for off_b, db, pl, fn, fl, bv in arp_16:
                            lh_events.append(_lh_note(b0 + off_b, db, pl, fn, fl, bv))
                    else:
                        # Driving Upbeat Pop-Rock Bass + Backbeat Double-Stop Groove (BPM > 104)
                        lh_events.append(_lh_note(b0, 0.5, [bass_midi], 5, '5', 74))
                        lh_events.append(_lh_note(b0 + 0.5, 0.5, [mid_midi, top_midi], 1, f'{mid_finger}/1', 66))
                        lh_events.append(_lh_note(b0 + 1.0, 0.5, [bass_midi], 5, '5', 70))
                        lh_events.append(_lh_note(b0 + 1.5, 0.5, [mid_midi, top_midi], 1, f'{mid_finger}/1', 65))

            measures_out.append({
                'measure_number': m_idx + 1,
                'start_time_s': round(bar_t0, 4),
                'section_type': stype,
                'section_marker': s_meta['section_marker'],
                'dynamic': s_meta['dynamic'],
                'pedal': True,
                'chords': [
                    {
                        'beat': 0.0,
                        'symbol': chord_first_half['symbol'],
                        'root_pc': chord_first_half['root_pc'],
                        'bass_pc': chord_first_half.get('bass_pc', chord_first_half['root_pc']),
                        'quality': chord_first_half['quality'],
                        'intervals': chord_first_half.get('intervals', [0, 4, 7]),
                    },
                    {
                        'beat': 2.0,
                        'symbol': chord_second_half['symbol'],
                        'root_pc': chord_second_half['root_pc'],
                        'bass_pc': chord_second_half.get('bass_pc', chord_second_half['root_pc']),
                        'quality': chord_second_half['quality'],
                        'intervals': chord_second_half.get('intervals', [0, 4, 7]),
                    },
                ],
                'right_hand': rh_events,
                'left_hand': lh_events,
            })

        assign_ergonomic_rh_fingering_dp(measures_out)
        arrangements[diff_mode] = measures_out

    return {
        'bpm': bpm,
        'beat_dur_s': beat_dur_s,
        'first_beat_s': first_beat_s,
        'n_measures': n_measures,
        'key': key_info,
        'sections': sections_summary,
        'arrangements': arrangements,
    }


RH_FINGER_PAIR_SPANS: dict[tuple[int, int], tuple[int, float, int]] = {
    (1, 2): (1, 2.0, 5),
    (1, 3): (2, 4.0, 7),
    (1, 4): (4, 6.5, 9),
    (1, 5): (6, 9.5, 14),
    (2, 3): (1, 2.0, 3),
    (2, 4): (2, 3.8, 5),
    (2, 5): (4, 6.5, 8),
    (3, 4): (1, 1.5, 2),
    (3, 5): (2, 3.8, 5),
    (4, 5): (1, 1.8, 3),
}

BLACK_KEY_PCS = {1, 3, 6, 8, 10}


def assign_ergonomic_rh_fingering_dp(measures: list[dict]) -> None:
    """Solve for 100% human-friendly Right-Hand piano fingerings (1, 2, or 3-note voicings) via Biomechanical Viterbi DP."""
    voiced_refs = []
    for m_idx, m in enumerate(measures):
        for ev in m['right_hand']:
            if not ev.get('is_rest', False) and ev.get('pitches'):
                abs_beat = m_idx * 4.0 + float(ev['beat_start'])
                voiced_refs.append((abs_beat, ev))

    n_ev = len(voiced_refs)
    if n_ev == 0:
        return

    all_leads = [int(ev['lead_pitch']) for _, ev in voiced_refs]
    p_lo = float(min(all_leads))
    p_span = max(12.0, float(max(all_leads)) - p_lo)

    dp = np.full((n_ev, 5), 1e9, dtype=np.float64)
    back = np.zeros((n_ev, 5), dtype=int)

    def unary_cost(idx: int, f_lead: int) -> float:
        _, ev = voiced_refs[idx]
        p_lead = int(ev['lead_pitch'])
        pitches = ev['pitches']
        is_black = (p_lead % 12) in BLACK_KEY_PCS
        c = 0.0

        if len(pitches) >= 3:
            if f_lead <= 3:
                c += 650.0
            elif f_lead == 4 and (p_lead - min(pitches)) >= 7:
                c += 40.0
        elif len(pitches) == 2:
            span = p_lead - min(pitches)
            if f_lead <= 2:
                c += 500.0
            elif span >= 5 and f_lead < 4:
                c += 18.0

        if is_black:
            if f_lead == 1:
                c += 7.5
            elif f_lead == 5 and len(pitches) == 1:
                c += 4.0

        ideal_f = 1.0 + 4.0 * np.clip((p_lead - p_lo) / p_span, 0.0, 1.0)
        c += 0.55 * abs(f_lead - ideal_f)

        p_prev = int(voiced_refs[idx - 1][1]['lead_pitch']) if idx > 0 else p_lead
        p_next = int(voiced_refs[idx + 1][1]['lead_pitch']) if idx + 1 < n_ev else p_lead
        if p_lead > p_prev and p_lead >= p_next and (p_lead - min(p_prev, p_next)) >= 2:
            if f_lead == 1:
                c += 35.0
            elif f_lead == 2 and (p_lead - min(p_prev, p_next)) >= 4:
                c += 12.0
        if p_lead < p_prev and p_lead <= p_next and (max(p_prev, p_next) - p_lead) >= 2:
            if f_lead == 5:
                c += 45.0
            elif f_lead == 4 and len(pitches) == 1:
                c += 25.0

        return c

    for f_i in range(5):
        dp[0, f_i] = unary_cost(0, f_i + 1)

    for idx in range(1, n_ev):
        t_prev, ev_prev = voiced_refs[idx - 1]
        t_cur, ev_cur = voiced_refs[idx]
        p_prev = int(ev_prev['lead_pitch'])
        p_cur = int(ev_cur['lead_pitch'])
        dp_semi = p_cur - p_prev
        gap_beats = (t_cur - t_prev) - float(ev_prev['duration_beats'])
        has_breath = gap_beats >= 0.95

        for f_cur_idx in range(5):
            f_cur = f_cur_idx + 1
            u_c = unary_cost(idx, f_cur)
            best_prev = 0
            best_val = 1e12

            for f_prev_idx in range(5):
                f_prev = f_prev_idx + 1
                df = f_cur - f_prev
                t_c = 0.0

                if dp_semi == 0:
                    t_c = 0.0 if df == 0 else (3.5 + 1.5 * abs(df))
                elif has_breath:
                    if df == 0:
                        t_c = 4.0
                    elif (dp_semi > 0 and df < 0) or (dp_semi < 0 and df > 0):
                        t_c = 6.5
                    else:
                        t_c = 0.8
                elif dp_semi > 0:
                    if df == 0:
                        t_c = 450.0
                    elif df > 0:
                        min_s, ideal_s, max_s = RH_FINGER_PAIR_SPANS[(f_prev, f_cur)]
                        if dp_semi > max_s:
                            t_c = 180.0 + 35.0 * (dp_semi - max_s)
                        elif dp_semi < min_s:
                            t_c = 7.5 * (min_s - dp_semi)
                        else:
                            t_c = 0.45 * abs(dp_semi - ideal_s)
                    else:
                        if f_cur == 1 and f_prev in (2, 3, 4) and 1 <= dp_semi <= 4 and (p_cur % 12) not in BLACK_KEY_PCS:
                            t_c = 5.2
                        else:
                            t_c = 600.0
                else:
                    dist = -dp_semi
                    if df == 0:
                        t_c = 450.0
                    elif df < 0:
                        min_s, ideal_s, max_s = RH_FINGER_PAIR_SPANS[(f_cur, f_prev)]
                        if dist > max_s:
                            t_c = 180.0 + 35.0 * (dist - max_s)
                        elif dist < min_s:
                            t_c = 7.5 * (min_s - dist)
                        else:
                            t_c = 0.45 * abs(dist - ideal_s)
                    else:
                        if f_prev == 1 and f_cur in (2, 3, 4) and 1 <= dist <= 4:
                            t_c = 5.2
                        else:
                            t_c = 600.0

                cand_val = dp[idx - 1, f_prev_idx] + t_c + u_c
                if cand_val < best_val:
                    best_val = cand_val
                    best_prev = f_prev_idx

            dp[idx, f_cur_idx] = best_val
            back[idx, f_cur_idx] = best_prev

    opt_f = [0] * n_ev
    opt_f[-1] = int(np.argmin(dp[-1])) + 1
    for idx in range(n_ev - 2, -1, -1):
        opt_f[idx] = int(back[idx + 1, opt_f[idx + 1] - 1]) + 1

    for (_, ev), f_lead in zip(voiced_refs, opt_f):
        ev['fingering'] = int(f_lead)
        pitches = sorted(ev['pitches'])
        if len(pitches) >= 3:
            f_top = max(4, int(f_lead))
            ev['fingering'] = f_top
            f_mid = 2 if (pitches[1] - pitches[0]) <= 4 else 3
            if f_mid >= f_top:
                f_mid = f_top - 1
            ev['low_fingering'] = 1
            ev['fingering_label'] = f'1/{f_mid}/{f_top}'
        elif len(pitches) == 2:
            span = int(ev['lead_pitch']) - min(pitches)
            f_low = 1 if (span >= 5 or f_lead <= 3) else 2
            ev['low_fingering'] = int(f_low)
            ev['fingering_label'] = f'{f_low}/{f_lead}'
        else:
            ev['fingering_label'] = str(f_lead)


# ==============================================================================
# Public-Domain Timestamped LRC Lyrics Database (+ Optional Local User Cache)
# ==============================================================================
SONG_LRC_DB: dict[str, list[tuple[float, str]]] = {
    '茉莉花': [
        (6.67, '好一朵美丽的茉莉花'),
        (13.33, '好一朵美丽的茉莉花'),
        (20.00, '芬芳美丽满枝桠'),
        (26.67, '又香又白人人夸'),
        (30.00, '让我来将你摘下'),
        (33.33, '送给别人家'),
        (36.67, '茉莉花呀茉莉花'),
    ],
    '欢乐颂': [
        (5.00, '欢乐女神圣洁美丽'),
        (10.00, '灿烂光芒照大地'),
        (15.00, '我们怀着火热心情'),
        (20.00, '走进你的圣殿里'),
    ],
}


def _load_optional_local_lrc_cache() -> None:
    """Merge gitignored local user LRC cache (`output/.local_lrc_cache.json`) if present on disk."""
    cache_p = Path(__file__).resolve().parent / 'output' / '.local_lrc_cache.json'
    if not cache_p.is_file():
        return
    try:
        raw = json.loads(cache_p.read_text(encoding='utf-8'))
        if isinstance(raw, dict):
            for k, rows in raw.items():
                if isinstance(rows, list):
                    SONG_LRC_DB[str(k)] = [(float(r[0]), str(r[1])) for r in rows if isinstance(r, (list, tuple)) and len(r) >= 2]
    except Exception:
        pass


_load_optional_local_lrc_cache()

# Plain-text fallback summary per song for legacy/short-snippet callers
SONG_LYRICS_DB: dict[str, list[str]] = {
    k: [txt for _, txt in v[:4]] for k, v in SONG_LRC_DB.items()
}

_LRC_TAG_RE = re.compile(r'\[(\d{1,2}):(\d{2}(?:\.\d{1,3})?)\]\s*([^\[\r\n]*)')
_PUNCT_CLEAN_RE = re.compile(r'[，,。！？?、；：""\'\'（）()《》…\s]+')
_META_LINE_RE = re.compile(r'^(作词|作曲|编曲|监制|制作|演唱|混音|母带|录音|吉他|弦乐|和声|OP|SP|词\s*[:：]|曲\s*[:：])', re.I)


def parse_lrc_entries(lines_or_text: str | list[str] | None, song_title: str = '') -> list[tuple[float, str]]:
    """Parse LRC '[mm:ss.xx]text' timestamps from raw text or list of lines, stripping non-lyric metadata."""
    if not lines_or_text:
        return []
    raw_str = '\n'.join(lines_or_text) if isinstance(lines_or_text, list) else str(lines_or_text)
    entries: list[tuple[float, str]] = []
    clean_title = _PUNCT_CLEAN_RE.sub('', song_title.split('·')[0].split('-')[0].strip()) if song_title else ''
    for m in _LRC_TAG_RE.finditer(raw_str):
        mm = int(m.group(1))
        ss = float(m.group(2))
        t_sec = mm * 60.0 + ss
        raw_txt = m.group(3).strip()
        if _META_LINE_RE.search(raw_txt):
            continue
        txt = _PUNCT_CLEAN_RE.sub('', raw_txt)
        if not txt:
            continue
        if t_sec < 10.0 and clean_title and (txt == clean_title or clean_title in txt and len(txt) <= len(clean_title) + 6):
            continue
        entries.append((t_sec, txt))
    entries.sort(key=lambda x: x[0])
    return entries


def detect_chorus_start_from_lrc(entries: list[tuple[float, str]], total_dur_s: float = 240.0) -> float:
    """Detect Chorus 1 start timestamp (in seconds) by locating repeated lyric hooks or ~30-55% song offset."""
    if not entries:
        return 55.0
    counts: dict[str, int] = {}
    for _, txt in entries:
        if len(txt) >= 5:
            counts[txt] = counts.get(txt, 0) + 1
    repeated = [t for t, txt in entries if counts.get(txt, 0) >= 2 and 25.0 <= t <= max(135.0, 0.62 * total_dur_s)]
    if repeated:
        return round(float(repeated[0]), 2)
    mid_cands = [t for t, txt in entries if len(txt) >= 5 and 45.0 <= t <= 95.0]
    if mid_cands:
        return round(float(mid_cands[0]), 2)
    return round(float(entries[0][0]), 2)


def align_full_lrc_to_preview_clip(
    audio_path: str | Path,
    raw_lrc_text: str | None,
    total_song_dur_s: float = 240.0,
) -> list[str] | None:
    """Match a 30-second chorus preview clip against a full-song LRC via vocal-activity envelope correlation,
    or return the full LRC unshifted if audio_path is a full-length song (>= 90s)."""
    if not raw_lrc_text or not raw_lrc_text.strip():
        return None
    entries = parse_lrc_entries(raw_lrc_text)
    if not entries:
        return [s.strip() for s in raw_lrc_text.splitlines() if s.strip()]

    try:
        y_m, y_mid, y_side = decode_audio_stereo_ffmpeg(audio_path, start_s=0.0, duration_s=95.0)
        clip_dur = len(y_m) / float(SR)
        if clip_dur >= 85.0:
            return [f'[{int(t // 60):02d}:{t % 60:05.2f}]{tx}' for t, tx in entries]

        stft = compute_stft_hpss(y_m, y_mid=y_mid, y_side=y_side)
        compute_midi_salience_matrix(stft)
        vox = stft['vocal_env']
        times = stft['times']

        first_chorus = detect_chorus_start_from_lrc(entries, total_dur_s=total_song_dur_s)
        max_off = max(35.0, min(165.0, float(total_song_dur_s) - clip_dur + 2.0))
        best_off = first_chorus
        best_sc = -1e9
        for off in np.arange(12.0, max_off, 0.25):
            lrc_mask = np.zeros_like(times)
            for idx, (lt, tx) in enumerate(entries):
                rel = lt - off
                if -0.6 <= rel <= clip_dur - 0.5:
                    nxt = (entries[idx + 1][0] - off) if (idx + 1 < len(entries)) else (rel + 4.5)
                    end_r = min(nxt - 0.12, rel + 0.42 * len(tx) + 1.0)
                    lrc_mask[(times >= max(0.0, rel)) & (times <= max(0.2, end_r))] = 1.0
            corr = float(np.corrcoef(vox, lrc_mask)[0, 1]) if float(np.std(lrc_mask)) > 1e-6 else -1.0
            prior = 0.28 * math.exp(-0.5 * ((float(off) - first_chorus) / 18.0) ** 2)
            if corr + prior > best_sc:
                best_sc = corr + prior
                best_off = float(off)

        shifted_lines: list[str] = []
        for lt, tx in entries:
            rel = lt - best_off
            if -0.8 <= rel <= clip_dur - 0.4:
                clamped = max(0.0, rel)
                shifted_lines.append(f'[{int(clamped // 60):02d}:{clamped % 60:05.2f}]{tx}')
        return shifted_lines if shifted_lines else None
    except Exception:
        return None


def get_song_lrc_windows(
    title: str,
    start_s: float,
    duration_s: float,
    custom_lyrics: list[str] | str | None = None,
    beat_dur_s: float = 0.65,
) -> tuple[list[tuple[float, str]], list[tuple[float, float]] | None]:
    """Return local-time LRC entries [(rel_t_s, clean_text), ...] and active singing windows [(w0, w1), ...]."""
    lrc_abs = parse_lrc_entries(custom_lyrics, song_title=title)
    if not lrc_abs and not custom_lyrics:
        for k, v in SONG_LRC_DB.items():
            if k in title:
                lrc_abs = v
                break
    if not lrc_abs:
        return [], None

    local_entries: list[tuple[float, str]] = []
    windows: list[tuple[float, float]] = []
    for i, (t_abs, txt) in enumerate(lrc_abs):
        clean = _PUNCT_CLEAN_RE.sub('', txt)
        if not clean:
            continue
        rel_t0 = t_abs - start_s
        if rel_t0 < -0.45 or rel_t0 >= duration_s - 0.35:
            continue
        next_rel = (lrc_abs[i + 1][0] - start_s) if (i + 1 < len(lrc_abs)) else (rel_t0 + 6.0)
        max_span = max(4.2 * beat_dur_s, (0.95 * len(clean) + 2.2) * beat_dur_s)
        rel_t1 = min(next_rel - 0.08, rel_t0 + max_span)
        if rel_t1 <= 0.15:
            continue
        local_entries.append((max(0.0, rel_t0), clean))
        windows.append((max(0.0, rel_t0), max(rel_t0 + 1.5 * beat_dur_s, rel_t1)))

    return local_entries, (windows if windows else None)


def _subdivide_sustained_notes_for_syllables(
    measures: list[dict],
    cand_refs: list[tuple[int, int, float]],
    target_count: int,
    min_split_dur: float = 0.5,
) -> None:
    """Ensure each sung syllable gets its own clear 16th/8th/quarter notehead while conserving exact 4.0-beat bars."""
    # Pass 1: absorb short rests immediately following a voiced note inside the same phrase
    for idx in range(len(cand_refs)):
        if len(cand_refs) >= target_count:
            break
        m_i, e_i, _ = cand_refs[idx]
        rh = measures[m_i]['right_hand']
        if e_i + 1 < len(rh) and rh[e_i + 1].get('is_rest', False) and float(rh[e_i + 1]['duration_beats']) >= min_split_dur:
            rest_ev = rh[e_i + 1]
            rest_dur = float(rest_ev['duration_beats'])
            absorb = min(rest_dur, 0.5)
            rh[e_i]['duration_beats'] = round(float(rh[e_i]['duration_beats']) + absorb, 4)
            if rest_dur <= absorb + 1e-4:
                rh.pop(e_i + 1)
                cand_refs[:] = [
                    (rm, re_idx - 1 if (rm == m_i and re_idx > e_i + 1) else re_idx, rt)
                    for rm, re_idx, rt in cand_refs
                ]
            else:
                rest_ev['beat_start'] = round(float(rest_ev['beat_start']) + absorb, 4)
                rest_ev['duration_beats'] = round(rest_dur - absorb, 4)

    # Pass 2: subdivide sustained notes into clean rhythmic halves (quarter -> 2x eighth, eighth -> 2x 16th)
    min_parent = 2.0 * min_split_dur
    for _ in range(max(0, target_count - len(cand_refs))):
        best_pos = -1
        best_dur = min_parent - 1e-4
        for idx, (m_i, e_i, _) in enumerate(cand_refs):
            ev = measures[m_i]['right_hand'][e_i]
            d_val = float(ev['duration_beats'])
            if d_val >= min_parent - 1e-4 and d_val > best_dur:
                best_dur = d_val
                best_pos = idx
        if best_pos < 0:
            break

        m_i, e_i, t_ev = cand_refs[best_pos]
        rh = measures[m_i]['right_hand']
        orig_ev = rh[e_i]
        orig_dur = float(orig_ev['duration_beats'])
        if abs(orig_dur - 0.75) < 1e-3:
            first_dur = 0.5
        elif abs(orig_dur - 1.5) < 1e-3:
            first_dur = 1.0
        elif abs(orig_dur - 3.0) < 1e-3:
            first_dur = 2.0
        else:
            first_dur = round(orig_dur * 0.5, 4)
        second_dur = round(orig_dur - first_dur, 4)

        orig_ev['duration_beats'] = first_dur
        second_ev = copy.deepcopy(orig_ev)
        second_ev['beat_start'] = round(float(orig_ev['beat_start']) + first_dur, 4)
        second_ev['duration_beats'] = second_dur
        if len(second_ev.get('pitches', [])) > 1:
            second_ev['pitches'] = [int(second_ev['lead_pitch'])]
        rh.insert(e_i + 1, second_ev)

        new_refs: list[tuple[int, int, float]] = []
        for r_idx, (rm, re_idx, rt) in enumerate(cand_refs):
            if r_idx == best_pos:
                new_refs.append((rm, re_idx, rt))
                new_refs.append((rm, re_idx + 1, rt + first_dur))
            elif rm == m_i and re_idx > e_i:
                new_refs.append((rm, re_idx + 1, rt))
            else:
                new_refs.append((rm, re_idx, rt))
        cand_refs[:] = new_refs


def assign_lyrics_to_measures(
    measures: list[dict],
    title: str,
    custom_phrases: list[str] | None = None,
    start_s: float = 0.0,
    first_beat_s: float = 0.0,
    beat_dur_s: float | None = None,
    allow_16th_split: bool = False,
) -> None:
    """Align full-song Chinese lyrics accurately onto sung right-hand melody notes (skipping Intro/Interlude/Fill notes)."""
    for m in measures:
        for ev in m['right_hand']:
            ev['lyric'] = ''

    n_measures = len(measures)
    if n_measures == 0:
        return

    if beat_dur_s is None:
        if n_measures >= 2 and 'start_time_s' in measures[0] and 'start_time_s' in measures[1]:
            beat_dur_s = max(0.25, (float(measures[1]['start_time_s']) - float(measures[0]['start_time_s'])) / 4.0)
            first_beat_s = float(measures[0]['start_time_s'])
        else:
            beat_dur_s = 0.65

    total_score_dur_s = first_beat_s + n_measures * 4.0 * beat_dur_s + 1.0
    lrc_local, _ = get_song_lrc_windows(
        title, start_s=start_s, duration_s=total_score_dur_s,
        custom_lyrics=custom_phrases, beat_dur_s=beat_dur_s,
    )
    min_split = 0.25 if (allow_16th_split and beat_dur_s >= 0.56) else 0.5

    if lrc_local:
        used_keys: set[tuple[int, int]] = set()
        for idx, (rel_t0, clean_txt) in enumerate(lrc_local):
            chars = list(clean_txt)
            if not chars:
                continue
            next_t0 = lrc_local[idx + 1][0] if (idx + 1 < len(lrc_local)) else (total_score_dur_s + 2.0)
            win_lo = rel_t0 - 0.30 * beat_dur_s - 0.14
            win_hi = next_t0 - 0.06

            cand_refs: list[tuple[int, int, float]] = []
            for m_i, m in enumerate(measures):
                for e_i, ev in enumerate(m['right_hand']):
                    if ev.get('is_rest', False) or ev.get('is_interlude', False):
                        continue
                    if (m_i, e_i) in used_keys:
                        continue
                    t_note = first_beat_s + (m_i * 4.0 + float(ev['beat_start'])) * beat_dur_s
                    if win_lo <= t_note < win_hi:
                        cand_refs.append((m_i, e_i, t_note))

            if not cand_refs:
                continue

            if len(cand_refs) < len(chars):
                _subdivide_sustained_notes_for_syllables(measures, cand_refs, len(chars), min_split_dur=min_split)

            if len(chars) <= len(cand_refs):
                for c_i, ch_char in enumerate(chars):
                    m_i, e_i, _ = cand_refs[c_i]
                    measures[m_i]['right_hand'][e_i]['lyric'] = ch_char
                    used_keys.add((m_i, e_i))
            else:
                for idx_e, (m_i, e_i, _) in enumerate(cand_refs):
                    c0 = int(round(idx_e * len(chars) / len(cand_refs)))
                    c1 = int(round((idx_e + 1) * len(chars) / len(cand_refs)))
                    measures[m_i]['right_hand'][e_i]['lyric'] = ''.join(chars[c0:max(c0 + 1, c1)])
                    used_keys.add((m_i, e_i))

        assign_ergonomic_rh_fingering_dp(measures)
        return

    # Plain-text fallback (for short snippet tests or plain-text user input without [mm:ss] tags)
    phrases = custom_phrases
    if not phrases:
        for k, v in SONG_LYRICS_DB.items():
            if k in title:
                phrases = v
                break
    if not phrases:
        return

    bars_per_phrase = max(2, int(round(n_measures / max(1, len(phrases)))))
    for p_idx, phrase_str in enumerate(phrases):
        m_start = p_idx * bars_per_phrase
        if m_start >= n_measures:
            break
        m_end = min(n_measures, m_start + bars_per_phrase)
        clean_all = _PUNCT_CLEAN_RE.sub('', phrase_str)
        chars = list(clean_all)
        if not chars:
            continue
        cand_refs = [
            (m_i, e_i, float(m_i * 4.0 + ev['beat_start']))
            for m_i in range(m_start, m_end)
            for e_i, ev in enumerate(measures[m_i]['right_hand'])
            if not ev.get('is_rest', False) and not ev.get('is_interlude', False)
        ]
        if not cand_refs:
            continue
        if len(cand_refs) < len(chars):
            _subdivide_sustained_notes_for_syllables(measures, cand_refs, len(chars), min_split_dur=min_split)
        if len(chars) <= len(cand_refs):
            for c_i, ch_char in enumerate(chars):
                m_i, e_i, _ = cand_refs[c_i]
                measures[m_i]['right_hand'][e_i]['lyric'] = ch_char
        else:
            for idx_e, (m_i, e_i, _) in enumerate(cand_refs):
                c0 = int(round(idx_e * len(chars) / len(cand_refs)))
                c1 = int(round((idx_e + 1) * len(chars) / len(cand_refs)))
                measures[m_i]['right_hand'][e_i]['lyric'] = ''.join(chars[c0:max(c0 + 1, c1)])

    assign_ergonomic_rh_fingering_dp(measures)


def transpose_score_to_c_major(score_data: dict) -> dict:
    """Return a copy of score_data transposed cleanly to C Major / A Minor (0 sharps/flats) with Slash-Chord support."""
    rel_tonic = int(score_data['key']['rel_major_tonic_pc'])
    shift = -rel_tonic if rel_tonic <= 6 else (12 - rel_tonic)
    if shift == 0:
        return copy.deepcopy(score_data)

    out = copy.deepcopy(score_data)
    is_minor = out['key']['mode'] == 'minor'
    out['key']['rel_major_tonic_pc'] = 0
    out['key']['tonic_pc'] = 9 if is_minor else 0
    out['key']['fifths'] = 0
    out['key']['use_flats'] = False
    out['key']['tonic_name'] = 'C'
    out['key']['key_name'] = 'A Minor (1=C White-Key)' if is_minor else 'C Major (1=C White-Key)'

    for diff_mode, measures in out['arrangements'].items():
        rh_leads = [
            ev['lead_pitch'] + shift
            for m in measures
            for ev in m['right_hand']
            if not ev['is_rest']
        ]
        rh_oct_adj = 0
        if rh_leads:
            med_rh = float(np.median(rh_leads))
            min_rh = float(min(rh_leads))
            if med_rh < 63.0 or min_rh < 57.0:
                rh_oct_adj = 12
            elif med_rh > 73.0:
                rh_oct_adj = -12
        rh_shift = shift + rh_oct_adj

        for m in measures:
            for ch in m['chords']:
                new_root = (ch['root_pc'] + shift) % 12
                old_bass = ch.get('bass_pc', ch['root_pc'])
                new_bass = (old_bass + shift) % 12
                ch['root_pc'] = new_root
                ch['bass_pc'] = new_bass
                ch['symbol'] = _format_chord_symbol(new_root, ch['quality'], new_bass, PITCH_CLASSES_SHARP)

            for ev in m['right_hand']:
                if ev['is_rest']:
                    continue
                ev['pitches'] = [int(p + rh_shift) for p in ev['pitches']]
                ev['lead_pitch'] = int(ev['lead_pitch'] + rh_shift)
                nn, jp, _, _ = midi_to_note_name_and_jianpu(ev['lead_pitch'], 0, False)
                ev['note_name'] = nn
                ev['jianpu'] = jp

            for half_b0 in (0.0, 2.0):
                half_evs = [
                    ev for ev in m['left_hand']
                    if not ev['is_rest'] and half_b0 - 1e-3 <= ev['beat_start'] < half_b0 + 2.0 - 1e-3
                ]
                if not half_evs:
                    continue
                min_p = min(min(ev['pitches']) for ev in half_evs) + shift
                lh_oct_adj = 12 if min_p < 38 else (-12 if min_p > 50 else 0)
                lh_shift = shift + lh_oct_adj
                for ev in half_evs:
                    ev['pitches'] = [int(p + lh_shift) for p in ev['pitches']]
                    ev['lead_pitch'] = int(ev['lead_pitch'] + lh_shift)
                    nn, jp, _, _ = midi_to_note_name_and_jianpu(ev['lead_pitch'], 0, False)
                    ev['note_name'] = nn
                    ev['jianpu'] = jp
        assign_ergonomic_rh_fingering_dp(measures)
    return out


def _estimate_global_song_key(audio_path: Path, start_s: float, duration_s: float | None) -> tuple[int, str] | None:
    """Estimate stable global song key over an early/wide musical window."""
    try:
        ctx_start = max(0.0, min(start_s, 15.0))
        ctx_dur = 75.0 if duration_s is None else max(min(duration_s, 95.0), 65.0)
        y_m, y_mid, y_side = decode_audio_stereo_ffmpeg(audio_path, start_s=ctx_start, duration_s=ctx_dur)
        stft_ctx = compute_stft_hpss(y_m, y_mid=y_mid, y_side=y_side)
        _, chroma_ctx = compute_midi_salience_matrix(stft_ctx)
        k_ctx = estimate_key_and_chords(
            chroma_ctx, stft_ctx['times'], 0.0, 0.5, 4,
            bass_chroma=stft_ctx.get('bass_chroma'),
        )
        return int(k_ctx['tonic_pc']), str(k_ctx['mode'])
    except Exception:
        return None


def transcribe_song_to_piano_score(
    audio_path: str | Path,
    title: str | None = None,
    start_s: float = 0.0,
    duration_s: float | None = 360.0,
    max_measures: int = 180,
    custom_lyrics: list[str] | str | None = None,
) -> dict:
    """End-to-end Full-Song pipeline converting a stereo/mono audio file into a complete dual-difficulty piano score."""
    p = Path(audio_path)
    song_title = title if title is not None else p.stem

    y_mono, y_mid, y_side = decode_audio_stereo_ffmpeg(p, start_s=start_s, duration_s=duration_s)
    actual_dur_s = round(len(y_mono) / SR, 2)
    stft_dict = compute_stft_hpss(y_mono, y_mid=y_mid, y_side=y_side)
    beat_info = estimate_tempo_and_beats(stft_dict)
    salience, chroma = compute_midi_salience_matrix(stft_dict)

    if actual_dur_s < 65.0:
        forced_key = _estimate_global_song_key(p, start_s=start_s, duration_s=actual_dur_s)
    else:
        # Full-song chroma & bass_chroma cover the entire track (detect if final chorus modulates up +1/+2 semitones)
        forced_key = None
        if chroma.shape[1] >= 400:
            n_early = min(chroma.shape[1], int(round(50.0 * SR / HOP_LENGTH)))
            k_early = estimate_key_and_chords(
                chroma[:, :n_early], stft_dict['times'][:n_early], 0.0, 0.5, 4,
                bass_chroma=stft_dict['bass_chroma'][:, :n_early] if stft_dict.get('bass_chroma') is not None else None,
            )
            k_full = estimate_key_and_chords(
                chroma, stft_dict['times'], 0.0, 0.5, 4,
                bass_chroma=stft_dict.get('bass_chroma'),
            )
            diff_semi = (int(k_full['rel_major_tonic_pc']) - int(k_early['rel_major_tonic_pc'])) % 12
            if diff_semi in (1, 2, 3):
                forced_key = (int(k_early['tonic_pc']), str(k_early['mode']))

    lrc_local, vocal_windows = get_song_lrc_windows(
        song_title,
        start_s=start_s,
        duration_s=actual_dur_s,
        custom_lyrics=custom_lyrics,
        beat_dur_s=float(beat_info['beat_dur_s']),
    )

    score = extract_viterbi_melody_and_arrange(
        stft_dict,
        beat_info,
        salience,
        chroma,
        max_measures=max_measures,
        forced_key=forced_key,
        vocal_windows_s=vocal_windows,
        lrc_entries=lrc_local,
    )
    score['title'] = song_title
    score['schema_version'] = 4
    score['source_path'] = p.name
    score['start_s'] = start_s
    score['duration_s'] = actual_dur_s
    for diff_mode in ('easy', 'original'):
        assign_lyrics_to_measures(
            score['arrangements'][diff_mode],
            song_title,
            custom_phrases=custom_lyrics if isinstance(custom_lyrics, list) else (custom_lyrics.splitlines() if isinstance(custom_lyrics, str) else None),
            start_s=start_s,
            first_beat_s=float(score['first_beat_s']),
            beat_dur_s=float(score['beat_dur_s']),
            allow_16th_split=(diff_mode == 'original'),
        )
    return score
