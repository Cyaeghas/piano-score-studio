"""Unit tests for Pop-to-Piano Transcription, Multi-Difficulty Arrangement, and Mobile Exporters."""
from __future__ import annotations

import copy
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
import numpy as np

import transcriber as tr
import exporters as ex


class TestPianoScoreStudio(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        # Synthesize a 12-second polyphonic pop test signal (120 BPM, C Major: C -> Am -> F -> G + drum clicks)
        sr = tr.SR
        dur_s = 12.0
        t = np.arange(int(dur_s * sr), dtype=np.float64) / sr
        y = np.zeros_like(t)
        beat_s = 0.5  # 120 BPM
        melody_seq = [64, 67, 69, 67, 65, 64, 62, 60] * 3
        bass_seq = [48, 48, 45, 45, 41, 41, 43, 43] * 3

        for i, (mp_mel, mp_bas) in enumerate(zip(melody_seq, bass_seq)):
            t0 = i * beat_s
            t1 = t0 + beat_s
            mask = (t >= t0) & (t < t1)
            tl = t[mask] - t0
            f_mel = 440.0 * (2.0 ** ((mp_mel - 69.0) / 12.0))
            f_bas = 440.0 * (2.0 ** ((mp_bas - 69.0) / 12.0))
            env = np.exp(-tl / 0.35)
            for h in range(1, 5):
                y[mask] += (0.45 / h) * env * np.sin(2.0 * np.pi * h * f_mel * tl)
                y[mask] += (0.28 / h) * env * np.sin(2.0 * np.pi * h * f_bas * tl)
            # Add synthetic drum transient click on every beat
            click_mask = (t >= t0) & (t < t0 + 0.015)
            rng = np.random.default_rng(42 + i)
            y[click_mask] += 0.35 * rng.standard_normal(np.sum(click_mask))

        stft_dict = tr.compute_stft_hpss(y)
        beat_info = tr.estimate_tempo_and_beats(stft_dict)
        sal, chroma = tr.compute_midi_salience_matrix(stft_dict)
        cls.score = tr.extract_viterbi_melody_and_arrange(stft_dict, beat_info, sal, chroma, max_measures=4)
        cls.score['title'] = 'Unit Test Pop Song'

    def test_measure_duration_conservation_and_register_separation(self) -> None:
        for diff in ('easy', 'original'):
            measures = self.score['arrangements'][diff]
            self.assertGreaterEqual(len(measures), 2)
            for m in measures:
                rh_beats = sum(ev['duration_beats'] for ev in m['right_hand'])
                lh_beats = sum(ev['duration_beats'] for ev in m['left_hand'])
                self.assertAlmostEqual(rh_beats, 4.0, places=6)
                self.assertAlmostEqual(lh_beats, 4.0, places=6)

                for ev in m['right_hand']:
                    if not ev['is_rest']:
                        self.assertGreaterEqual(min(ev['pitches']), 57)
                        self.assertLessEqual(max(ev['pitches']) - min(ev['pitches']), 12)
                        self.assertIn(ev['fingering'], (1, 2, 3, 4, 5))
                for ev in m['left_hand']:
                    if not ev['is_rest']:
                        self.assertLessEqual(max(ev['pitches']), 64)
                        self.assertIn(ev['fingering'], (1, 2, 3, 4, 5))

    def test_biomechanical_fingering_and_lyrics(self) -> None:
        measures = copy.deepcopy(self.score['arrangements']['original'])
        tr.assign_lyrics_to_measures(measures, '茉莉花')
        voiced = [
            (m_i * 4.0 + ev['beat_start'], ev)
            for m_i, m in enumerate(measures)
            for ev in m['right_hand']
            if not ev['is_rest']
        ]
        self.assertGreater(len(voiced), 4)
        # Verify lyrics were assigned
        has_lyric = any(bool(ev.get('lyric')) for _, ev in voiced)
        self.assertTrue(has_lyric)
        # Verify no legato same-finger hops on different pitches, and multi-finger labels on chords
        for idx in range(1, len(voiced)):
            t0, e0 = voiced[idx - 1]
            t1, e1 = voiced[idx]
            if (t1 - t0) - e0['duration_beats'] < 0.5 and e0['lead_pitch'] != e1['lead_pitch']:
                self.assertNotEqual(e0['fingering'], e1['fingering'])
            if len(e1['pitches']) >= 2:
                self.assertIn('/', e1['fingering_label'])

    def test_c_major_transposition(self) -> None:
        c_score = tr.transpose_score_to_c_major(self.score)
        self.assertEqual(c_score['key']['fifths'], 0)
        self.assertEqual(c_score['key']['tonic_name'], 'C')

    def test_musicxml_validity(self) -> None:
        xml_str = ex.export_musicxml(self.score, difficulty='original')
        root = ET.fromstring(xml_str)
        self.assertEqual(root.tag, 'score-partwise')
        staves = root.find('.//staves')
        self.assertIsNotNone(staves)
        self.assertEqual(staves.text, '2')
        harmonies = root.findall('.//harmony')
        self.assertGreater(len(harmonies), 0)
        lyrics = root.findall('.//lyric')
        self.assertGreater(len(lyrics), 0)

    def test_midi_format1_binary_structure(self) -> None:
        mid_bytes = ex.export_midi(self.score, difficulty='easy')
        self.assertTrue(mid_bytes.startswith(b'MThd'))
        self.assertEqual(mid_bytes.count(b'MTrk'), 3)

    def test_qrcode_svg_generation(self) -> None:
        svg = ex.generate_qr_svg('http://192.168.1.100:5080')
        self.assertTrue(svg.startswith('<svg'))
        self.assertIn('<rect', svg)

    def test_foldable_ui_and_lan_discovery(self) -> None:
        import app as studio_app
        ips = studio_app.get_all_lan_ips()
        self.assertGreaterEqual(len(ips), 1)
        for ip in ips:
            self.assertFalse(ip.startswith('198.18.'))

        client = studio_app.app.test_client()
        resp = client.get('/api/ping')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.headers.get('Access-Control-Allow-Origin'), '*')
        self.assertEqual(resp.headers.get('Access-Control-Allow-Private-Network'), 'true')
        payload = resp.get_json()
        self.assertEqual(payload['service'], 'PianoScoreStudio')
        self.assertGreaterEqual(payload['songs_count'], 1)

        html = studio_app.MOBILE_APP_HTML_TEMPLATE
        self.assertIn('id="view_book"', html)
        self.assertIn('id="splitDivider"', html)
        self.assertIn('startLanDeviceDiscovery()', html)
        self.assertIn('id="lanSyncHost" value=""', html)
        self.assertIn('好一朵美丽的茉莉花', html)
        self.assertIn('id="onlineModal"', html)
        self.assertIn('runOnlineSongAndLyricsSearch()', html)
        self.assertIn('id="sectionNavBar"', html)
        self.assertIn('id="tog_pedal"', html)
        self.assertIn('id="localAudioScannerPanel"', html)

        # Verify built-in royalty-free public-domain demo scores work out of the box (including clean CI runners)
        self.assertIn('molihua', studio_app.BUILTIN_DEMO_BUNDLES)
        self.assertIn('ode_to_joy', studio_app.BUILTIN_DEMO_BUNDLES)
        for sid, bundle in studio_app.BUILTIN_DEMO_BUNDLES.items():
            for diff in ('easy', 'original'):
                for m in bundle['raw']['arrangements'][diff]:
                    self.assertAlmostEqual(sum(e['duration_beats'] for e in m['right_hand']), 4.0, places=6)
                    self.assertAlmostEqual(sum(e['duration_beats'] for e in m['left_hand']), 4.0, places=6)

        for p in studio_app.PRESET_SONGS:
            self.assertEqual(p['start_s'], 0.0)
            self.assertGreaterEqual(p['max_measures'], 120)

        resp_local = client.get('/api/local_audio_files')
        self.assertEqual(resp_local.status_code, 200)
        self.assertIsInstance(resp_local.get_json().get('files'), list)

        sample_lrc = '[00:22.40]晨光洒在琴键上\n[00:58.53]好一朵美丽的茉莉花芬芳美丽满枝桠\n[02:18.10]好一朵美丽的茉莉花芬芳美丽满枝桠'
        entries = tr.parse_lrc_entries(sample_lrc)
        self.assertEqual(len(entries), 3)
        self.assertAlmostEqual(tr.detect_chorus_start_from_lrc(entries, 259.0), 58.53, places=2)

    def test_online_score_hub_and_lossless_importers(self) -> None:
        import io
        import zipfile
        import app as studio_app
        import score_library as sl

        # 1. Verify catalog search (POP909 909 Chinese pop + 337 Classical + Curated ABC)
        pop_hits = sl.search_online_scores('周杰伦', category='pop909')
        self.assertGreaterEqual(len(pop_hits), 15)
        cls_hits = sl.search_online_scores('致爱丽丝', category='classical')
        self.assertGreaterEqual(len(cls_hits), 1)
        abc_hits = sl.search_online_scores('绿袖子', category='abc')
        self.assertGreaterEqual(len(abc_hits), 1)

        # 2. Verify lossless MIDI round-trip importer (two-hand + exact 4.0-beat bars)
        mid_bytes = ex.export_midi(self.score, difficulty='original')
        sc_mid = sl.parse_midi_bytes_to_score(mid_bytes, fallback_title='Roundtrip MIDI')
        self.assertGreaterEqual(sc_mid['n_measures'], 4)
        for m in sc_mid['arrangements']['original']:
            self.assertAlmostEqual(sum(e['duration_beats'] for e in m['right_hand']), 4.0, places=6)
            self.assertAlmostEqual(sum(e['duration_beats'] for e in m['left_hand']), 4.0, places=6)

        # 3. Verify compressed .mxl (ZIP) MusicXML lossless importer
        xml_str = ex.export_musicxml(self.score, difficulty='original')
        mxl_buf = io.BytesIO()
        with zipfile.ZipFile(mxl_buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr('META-INF/container.xml', (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<container><rootfiles><rootfile full-path="score.musicxml"/></rootfiles></container>'
            ))
            zf.writestr('score.musicxml', xml_str)
        sc_mxl = sl.import_score_bytes_auto(mxl_buf.getvalue(), filename='demo.mxl')
        self.assertEqual(sc_mxl['n_measures'], self.score['n_measures'])
        for m in sc_mxl['arrangements']['original']:
            self.assertAlmostEqual(sum(e['duration_beats'] for e in m['right_hand']), 4.0, places=6)

        # 4. Verify ABC notation importer
        sc_abc = sl.parse_abc_to_score(sl.CURATED_FOLK_ABC[0]['abc'])
        self.assertGreaterEqual(sc_abc['n_measures'], 12)
        self.assertEqual(sc_abc['key']['key_name'], 'A Minor')

        # 5. Verify Flask API routes for Score Hub & File Import
        client = studio_app.app.test_client()
        r_hub = client.get('/api/score_hub/search?q=肖邦&category=classical')
        self.assertEqual(r_hub.status_code, 200)
        self.assertGreaterEqual(len(r_hub.get_json().get('items', [])), 10)

        r_imp = client.post(
            '/api/import_score_file',
            data={'file': (io.BytesIO(mxl_buf.getvalue()), 'test_upload.mxl')},
            content_type='multipart/form-data',
        )
        self.assertEqual(r_imp.status_code, 200)
        self.assertIn('score', r_imp.get_json())

    def test_vocal_studio_library_and_html_importer(self) -> None:
        import json
        import app as studio_app
        import vocal_library as vl

        # 1. Verify built-in royalty-free vocal sheets work cleanly in any environment
        builtin = vl.get_builtin_public_domain_vocal_sheets()
        self.assertIn('vocal_demo_molihua', builtin)
        self.assertIn('vocal_demo_ode_to_joy', builtin)
        for sh in builtin.values():
            self.assertGreaterEqual(len(sh['rows']), 4)
            self.assertTrue(sh['is_builtin'])

        # 2. Verify GPT Jianpu/Solfège/Jyutping HTML parser & companion classroom enrichment
        sample_html = """<!doctype html><html lang="zh-CN"><head><title>测试曲 · 简谱与唱名</title></head><body>
        <header><div class="tag">声乐练习 / 09 粤语 · 测试歌手</div><h1>测试曲 <em>1 = G</em></h1>
        <p>注意句尾气息托举。</p></header>
        <audio id="rec" src="../demo_test.flac"></audio>
        <script>
        const D = [
          {"sec":"主歌一","l":"春风拂面","base":55,"ts":[1.0,1.4,1.8,2.2,2.8],"nt":[[55,0],[57,0],[59,1],[62,0]],"jy":["ceon1","fung1","fat1","min6"],"idx":[0,1,2,3],"j":0}
        ], clips = ["data:audio/mpeg;base64,SUQz"];
        </script></body></html>"""
        parsed = vl.parse_vocal_html_text(sample_html, filename='09 测试曲 · 简谱与唱名.html')
        self.assertEqual(parsed['title'], '测试曲')
        self.assertEqual(parsed['artist'], '测试歌手')
        self.assertEqual(parsed['lang'], '粤语')
        self.assertEqual(parsed['key_label'], '1 = G')
        self.assertEqual(parsed['audio_filename'], 'demo_test.flac')
        self.assertTrue(parsed['has_jyutping'])
        self.assertTrue(parsed['has_class_clips'])
        self.assertEqual(len(parsed['rows']), 1)

        companion_html = """<!doctype html><html><body><h1>测试曲课堂</h1><script>
        const rows=[[[["春","1","1",false],["风","2","1",false],["拂","3","1",false],["面","5","2",true]],10,"柔和起音，句尾留气。",true]],reviews=[["呼吸要点","唱满再换气。",12.5,28.0]],srcs=["data:audio/mpeg;base64,AAA","data:audio/mpeg;base64,BBB"];
        </script></body></html>"""
        comp = vl.parse_classroom_companion_html(companion_html)
        self.assertIsNotNone(comp)
        self.assertTrue(vl.enrich_sheet_with_classroom(parsed, comp))
        self.assertEqual(parsed['rows'][0]['cue'], '柔和起音，句尾留气。')
        self.assertTrue(parsed['rows'][0]['breath_after'])
        self.assertEqual(len(parsed['reviews']), 1)
        self.assertEqual(parsed['reviews'][0]['audio'], 'data:audio/mpeg;base64,BBB')

        # 3. Verify clean_release vocal isolation (public-domain only)
        clean_vocals = studio_app.get_all_vocal_sheets(clean_release=True)
        self.assertEqual(set(clean_vocals.keys()), {'vocal_demo_molihua', 'vocal_demo_ode_to_joy'})

        # 4. Verify Flask Vocal Studio API endpoints & UI markers
        client = studio_app.app.test_client()
        r_list = client.get('/api/vocal_songs')
        self.assertEqual(r_list.status_code, 200)
        sheets_meta = r_list.get_json().get('sheets', [])
        self.assertGreaterEqual(len(sheets_meta), 2)

        r_one = client.get('/api/vocal_sheet/vocal_demo_molihua')
        self.assertEqual(r_one.status_code, 200)
        self.assertEqual(r_one.get_json()['title'], '茉莉花')

        r_all = client.get('/api/vocal_all')
        self.assertEqual(r_all.status_code, 200)
        self.assertIn('vocal_demo_molihua', r_all.get_json())

        r_imp_v = client.post(
            '/api/import_vocal_html',
            data=json.dumps({'filename': '09_unit_test.html', 'content': sample_html}),
            content_type='application/json',
        )
        self.assertEqual(r_imp_v.status_code, 200)
        imp_id = r_imp_v.get_json()['sheet']['id']
        # Clean up test artifact file from output/vocal_custom
        cust_f = studio_app.VOCAL_CUSTOM_DIR / f'{imp_id}.vocalscore.json'
        if cust_f.exists():
            cust_f.unlink()
        studio_app.VOCAL_STORE.pop(imp_id, None)

        html = studio_app.MOBILE_APP_HTML_TEMPLATE
        self.assertIn('id="tabStudioVocal"', html)
        self.assertIn('id="vocalStudioView"', html)
        self.assertIn('id="vocalTunerPanel"', html)
        self.assertIn('parseVocalHtmlClientSide', html)


if __name__ == '__main__':
    unittest.main()
