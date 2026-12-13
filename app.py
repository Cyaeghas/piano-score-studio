"""Mobile-First Interactive Pop-to-Piano Sheet Music & Waterfall App (app.py, v3.0.0).

Supports three deployment modes:
1. Native Installable Android APK (`PianoScore_Studio_v3.0.0.apk`):
   - Includes built-in royalty-free public-domain scores (《茉莉花》, 《欢乐颂》) out of the box, plus optional local library packaging;
   - Built-in Multi-Format Score Importer (.musicxml, .xml, .mid, .midi, .pianoscore.json, and offline .mp3/.flac/.wav)
     with persistent native storage and zero-config LAN auto-discovery sync;
   - Native Android Print-to-PDF (PrintManager) and Native Document Exporter (SAF).
2. Standalone 100% Offline Single-File Mobile App (`PianoScore_Mobile_Offline_App.html`).
3. Live Local/LAN PWA Server (`http://127.0.0.1:5080` / `http://<LAN_IP>:5080`).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import socket
import struct
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from flask import Flask, jsonify, render_template_string, request, send_file, Response
import numpy as np

import demo_scores
import score_library as sl
import transcriber as tr
import exporters as ex
import vocal_library as vl

HERE = Path(__file__).resolve().parent
OUTPUT_DIR = HERE / 'output'
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
VOCAL_CUSTOM_DIR = OUTPUT_DIR / 'vocal_custom'


def _default_music_dir() -> Path:
    env_dir = os.environ.get('PIANOSCORE_MUSIC_DIR', '').strip()
    if env_dir:
        return Path(env_dir).expanduser()
    home = Path.home()
    for cand in (home / '音乐', home / 'Music'):
        if cand.is_dir():
            return cand
    return HERE / 'samples'


MUSIC_DIR = _default_music_dir()
OFFLINE_HTML_PATH = OUTPUT_DIR / 'PianoScore_Mobile_Offline_App.html'
APK_OUTPUT_PATH = OUTPUT_DIR / 'PianoScore_Studio_v2.0.apk'

UDP_DISCOVERY_PORT = 5081
MCAST_GRP = '239.255.80.80'
SERVER_HTTP_PORT = 5080

app = Flask(__name__)


@app.after_request
def _add_lan_cors_headers(resp: Response) -> Response:
    if request.path.startswith('/api/'):
        resp.headers['Access-Control-Allow-Origin'] = '*'
        resp.headers['Access-Control-Allow-Methods'] = 'GET, POST, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        resp.headers['Access-Control-Allow-Private-Network'] = 'true'
    return resp


BUILTIN_DEMO_BUNDLES: dict[str, dict] = demo_scores.get_builtin_public_domain_bundles()
SONG_STORE: dict[str, dict] = dict(BUILTIN_DEMO_BUNDLES)


def _format_audio_stem_title(stem: str) -> str:
    clean = re.sub(r'\[[^\]]*\]', '', stem).strip()
    if ' - ' in clean:
        left, right = clean.split(' - ', 1)
        return f'{left.strip()} · {right.strip()}'
    return clean


def discover_local_presets(music_dir: Path, output_dir: Path) -> list[dict]:
    """Dynamically discover full-length songs in the user's Music directory without hardcoding filenames or paths."""
    if not music_dir.is_dir():
        return []
    exts = {'.flac', '.mp3', '.m4a', '.wav', '.ogg'}
    audio_by_name: dict[str, Path] = {}
    try:
        for fp in sorted(music_dir.iterdir()):
            if fp.is_file() and fp.suffix.lower() in exts and fp.stat().st_size >= 40 * 1024:
                audio_by_name[fp.name] = fp
    except Exception:
        return []

    presets: list[dict] = []
    matched_names: set[str] = set()

    # 1. Reuse existing local output/<song_id>/score_data.json caches if their source audio exists in music_dir
    if output_dir.is_dir():
        for s_dir in sorted(output_dir.iterdir()):
            if not s_dir.is_dir() or s_dir.name.startswith(('online_', 'custom_', 'local_', 'url_', '.')):
                continue
            if s_dir.name in BUILTIN_DEMO_BUNDLES:
                continue
            cj = s_dir / 'score_data.json'
            if not cj.is_file():
                continue
            try:
                meta = json.loads(cj.read_text(encoding='utf-8'))
                src_name = Path(str(meta.get('source_path', ''))).name
                if src_name and src_name in audio_by_name and src_name not in matched_names:
                    matched_names.add(src_name)
                    presets.append({
                        'id': s_dir.name,
                        'title': str(meta.get('title') or _format_audio_stem_title(audio_by_name[src_name].stem)),
                        'path': audio_by_name[src_name],
                        'start_s': 0.0,
                        'duration_s': 360.0,
                        'max_measures': 180,
                    })
            except Exception:
                continue

    # 2. Auto-register any remaining audio files in music_dir
    for fname, fp in audio_by_name.items():
        if fname in matched_names:
            continue
        digest = hashlib.md5(fname.encode('utf-8')).hexdigest()[:8]
        ascii_slug = re.sub(r'[^a-z0-9]+', '', fp.stem.lower())[:12]
        sid = f'lib_{ascii_slug}_{digest}' if ascii_slug else f'lib_{digest}'
        presets.append({
            'id': sid,
            'title': _format_audio_stem_title(fp.stem),
            'path': fp,
            'start_s': 0.0,
            'duration_s': 360.0,
            'max_measures': 180,
        })
    return presets


PRESET_SONGS = discover_local_presets(MUSIC_DIR, OUTPUT_DIR)
BUILTIN_VOCAL_SHEETS: dict[str, dict] = vl.get_builtin_public_domain_vocal_sheets()
VOCAL_STORE: dict[str, dict] = {}
_VOCAL_LOCK = threading.Lock()


def get_all_vocal_sheets(clean_release: bool = False, refresh_local: bool = False) -> dict[str, dict]:
    """Return vocal practice library (public-domain only for clean_release; local discovered + custom + built-in otherwise)."""
    if clean_release:
        return dict(BUILTIN_VOCAL_SHEETS)
    with _VOCAL_LOCK:
        if refresh_local or not VOCAL_STORE:
            discovered = vl.discover_local_vocal_sheets(MUSIC_DIR, PRESET_SONGS, VOCAL_CUSTOM_DIR)
            for sid, sh in discovered.items():
                VOCAL_STORE[sid] = sh
            for sid, sh in BUILTIN_VOCAL_SHEETS.items():
                VOCAL_STORE.setdefault(sid, sh)
        ordered = sorted(VOCAL_STORE.values(), key=lambda x: (int(x.get('order', 99)), str(x.get('title', ''))))
        return {sh['id']: sh for sh in ordered}


_VIRTUAL_IFACE_RE = re.compile(r'^(lo|meta|clash|mihomo|tun|utun|tap|wg|tailscale|docker|br-|veth|podman|virbr|flannel|cni)', re.I)


def get_all_lan_ips() -> list[str]:
    """Enumerate physical Wi-Fi / Ethernet LAN IPv4 addresses, filtering out Clash/TUN/Docker virtual adapters."""
    preferred: list[str] = []
    fallback: list[str] = []
    try:
        out = subprocess.check_output(['ip', '-4', '-o', 'addr', 'show'], text=True, timeout=1.5)
        for line in out.splitlines():
            parts = line.split()
            if len(parts) < 4:
                continue
            iface = parts[1]
            ip_cidr = parts[3]
            ip = ip_cidr.split('/')[0]
            if ip.startswith(('127.', '169.254.', '198.18.', '198.19.')):
                continue
            if _VIRTUAL_IFACE_RE.match(iface):
                continue
            if iface.startswith(('wl', 'wlan', 'en', 'eth')):
                if ip not in preferred:
                    preferred.append(ip)
            elif ip not in fallback:
                fallback.append(ip)
    except Exception:
        pass

    result = preferred + fallback
    if not result:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(('223.5.5.5', 80))
            ip = s.getsockname()[0]
            s.close()
            if not ip.startswith(('127.', '198.18.', '198.19.')):
                result.append(ip)
        except Exception:
            pass
    return result or ['127.0.0.1']


def get_lan_ip() -> str:
    """Primary physical Wi-Fi / LAN IPv4 address."""
    return get_all_lan_ips()[0]


def _build_discovery_payload(http_port: int | None = None) -> dict:
    port = http_port or SERVER_HTTP_PORT
    songs_cnt = len(SONG_STORE) if SONG_STORE else sum(1 for p in PRESET_SONGS if Path(p['path']).exists())
    vocal_cnt = len(get_all_vocal_sheets())
    return {
        'service': 'PianoScoreStudio',
        'version': '3.2',
        'hostname': socket.gethostname(),
        'http_port': int(port),
        'ips': get_all_lan_ips(),
        'songs_count': int(songs_cnt),
        'vocal_count': int(vocal_cnt),
    }


def start_udp_discovery_responder(http_port: int, udp_port: int = UDP_DISCOVERY_PORT) -> None:
    """Background UDP broadcast + multicast responder for zero-config LAN device auto-discovery."""
    def _worker() -> None:
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            except Exception:
                pass
            sock.bind(('0.0.0.0', udp_port))
            for lan_ip in get_all_lan_ips():
                if lan_ip == '127.0.0.1':
                    continue
                try:
                    mreq = struct.pack('4s4s', socket.inet_aton(MCAST_GRP), socket.inet_aton(lan_ip))
                    sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
                except Exception:
                    pass
            while True:
                try:
                    data, addr = sock.recvfrom(2048)
                    msg = data.decode('utf-8', errors='ignore').strip()
                    if 'PIANOSCORE_DISCOVER' in msg:
                        reply = json.dumps(_build_discovery_payload(http_port), ensure_ascii=False).encode('utf-8')
                        sock.sendto(reply, addr)
                except Exception:
                    time.sleep(0.05)
        except Exception as exc:
            print(f'[UDP Discovery] Note: could not bind UDP {udp_port}: {exc}', flush=True)

    t = threading.Thread(target=_worker, name='pianoscore-udp-discovery', daemon=True)
    t.start()


def ensure_song_processed(song_id: str, force: bool = False) -> dict:
    """Transcribe and generate all standard mobile export files for song_id if not cached."""
    if song_id in BUILTIN_DEMO_BUNDLES:
        SONG_STORE[song_id] = BUILTIN_DEMO_BUNDLES[song_id]
        return SONG_STORE[song_id]
    if not force and song_id in SONG_STORE:
        return SONG_STORE[song_id]

    preset = next((p for p in PRESET_SONGS if p['id'] == song_id), None)
    if preset is None or not Path(preset['path']).exists():
        raise KeyError(f'Unknown song_id: {song_id}')

    s_dir = OUTPUT_DIR / song_id
    s_dir.mkdir(parents=True, exist_ok=True)
    cache_json = s_dir / 'score_data.json'

    raw_score = None
    if not force and cache_json.exists():
        try:
            loaded = json.loads(cache_json.read_text(encoding='utf-8'))
            if loaded.get('schema_version', 0) >= 4 and abs(float(loaded.get('start_s', -1)) - preset['start_s']) < 0.05:
                raw_score = loaded
        except Exception:
            raw_score = None

    if raw_score is None:
        force = True
        raw_score = tr.transcribe_song_to_piano_score(
            preset['path'],
            title=preset['title'],
            start_s=preset['start_s'],
            duration_s=preset['duration_s'],
            max_measures=preset['max_measures'],
        )
        cache_json.write_text(json.dumps(raw_score, ensure_ascii=False, indent=2), encoding='utf-8')

    c_score = tr.transpose_score_to_c_major(raw_score)
    bundle_file = s_dir / f'{song_id}.pianoscore.json'
    if force or not bundle_file.exists():
        bundle_file.write_text(json.dumps({
            'format': 'pianoscore-studio-v3',
            'id': song_id,
            'title': raw_score.get('title', song_id),
            'raw': raw_score,
            'c_major': c_score,
        }, ensure_ascii=False, indent=2), encoding='utf-8')

    SONG_STORE[song_id] = {'raw': raw_score, 'c_major': c_score}
    return SONG_STORE[song_id]


_EXPORT_LOCK = threading.Lock()


def _generate_all_export_files(song_id: str, raw_score: dict, c_score: dict, force: bool = False) -> None:
    with _EXPORT_LOCK:
        s_dir = OUTPUT_DIR / song_id
        s_dir.mkdir(parents=True, exist_ok=True)
        for key_mode, sc in [('orig_key', raw_score), ('c_major', c_score)]:
            for diff in ('easy', 'original'):
                prefix = f'{song_id}_{diff}_{key_mode}'
                xml_p = s_dir / f'{prefix}.musicxml'
                mid_p = s_dir / f'{prefix}.mid'
                pdf_p = s_dir / f'{prefix}.pdf'
                png_p = s_dir / f'{prefix}.png'
                wav_p = s_dir / f'{prefix}.wav'
                if force or not xml_p.exists():
                    ex.export_musicxml(sc, diff, xml_p)
                if force or not mid_p.exists():
                    ex.export_midi(sc, diff, mid_p)
                if force or not pdf_p.exists() or not png_p.exists():
                    ex.export_pdf_and_png_sheet(sc, diff, pdf_p, png_p)
                if (force or not wav_p.exists()) and key_mode == 'orig_key' and diff == 'original':
                    ex.synthesize_piano_wav(sc, diff, wav_p)


@app.route('/manifest.json')
def pwa_manifest():
    return jsonify({
        'name': '琴谱工坊 PianoScore',
        'short_name': '琴谱工坊',
        'start_url': '/',
        'display': 'standalone',
        'background_color': '#0b1120',
        'theme_color': '#0284c7',
        'orientation': 'any',
    })


@app.route('/sw.js')
def service_worker():
    sw_code = """
const CACHE_NAME = 'pianoscore-offline-v3';
self.addEventListener('install', e => {
  self.skipWaiting();
  e.waitUntil(caches.open(CACHE_NAME).then(c => c.addAll(['/', '/manifest.json'])));
});
self.addEventListener('activate', e => {
  e.waitUntil(self.clients.claim());
});
self.addEventListener('fetch', e => {
  e.respondWith(
    caches.match(e.request).then(cached => {
      const fetchPromise = fetch(e.request).then(netRes => {
        if (netRes && netRes.status === 200 && e.request.method === 'GET') {
          const clone = netRes.clone();
          caches.open(CACHE_NAME).then(c => c.put(e.request, clone));
        }
        return netRes;
      }).catch(() => cached);
      return cached || fetchPromise;
    })
  );
});
"""
    return Response(sw_code, mimetype='application/javascript')


@app.route('/api/ping', methods=['GET', 'OPTIONS'])
def api_ping():
    """Zero-config LAN discovery probe endpoint."""
    if request.method == 'OPTIONS':
        return Response('', status=204)
    port = int(request.host.split(':')[-1]) if ':' in request.host else SERVER_HTTP_PORT
    return jsonify(_build_discovery_payload(port))


@app.route('/api/songs')
def api_songs():
    items = []
    for sid, bundle in BUILTIN_DEMO_BUNDLES.items():
        items.append({'id': sid, 'title': bundle['raw'].get('title', sid)})
    for p in PRESET_SONGS:
        if Path(p['path']).exists() and not any(x['id'] == p['id'] for x in items):
            items.append({'id': p['id'], 'title': p['title']})
    for sid, bundle in SONG_STORE.items():
        if not any(x['id'] == sid for x in items):
            items.append({'id': sid, 'title': bundle['raw'].get('title', sid)})
    return jsonify({'songs': items})


@app.route('/api/all_bundles')
def api_all_bundles():
    """Endpoint allowing the Android APK to one-click sync all scores from the PC over Wi-Fi."""
    resp = Response(json.dumps(SONG_STORE, ensure_ascii=False), mimetype='application/json')
    resp.headers['Access-Control-Allow-Origin'] = '*'
    return resp


@app.route('/api/vocal_songs')
def api_vocal_songs():
    """Lightweight catalog of available vocal practice sheets."""
    sheets = get_all_vocal_sheets()
    items = []
    for sid, sh in sheets.items():
        items.append({
            'id': sid,
            'order': sh.get('order', 99),
            'title': sh.get('title', sid),
            'artist': sh.get('artist', ''),
            'lang': sh.get('lang', '普通话'),
            'key_label': sh.get('key_label', '1 = C'),
            'audio_song_id': sh.get('audio_song_id', ''),
            'audio_filename': sh.get('audio_filename', ''),
            'is_builtin': bool(sh.get('is_builtin')),
            'has_jyutping': bool(sh.get('has_jyutping')),
            'has_compare': bool(sh.get('has_compare')),
            'has_class_clips': bool(sh.get('has_class_clips')),
            'rows_count': len(sh.get('rows') or []),
            'reviews_count': len(sh.get('reviews') or []),
        })
    return jsonify({'sheets': items})


@app.route('/api/vocal_sheet/<vocal_id>')
def api_vocal_sheet(vocal_id: str):
    """Return a single full vocal practice sheet (including rows, clips, and classroom reviews)."""
    sheets = get_all_vocal_sheets()
    sh = sheets.get(vocal_id)
    if not sh:
        return jsonify({'error': 'Vocal sheet not found'}), 404
    return jsonify(sh)


@app.route('/api/vocal_all')
def api_vocal_all():
    """Endpoint allowing the Android APK to one-click sync all vocal practice sheets from PC over Wi-Fi."""
    sheets = get_all_vocal_sheets()
    resp = Response(json.dumps(sheets, ensure_ascii=False, separators=(',', ':')), mimetype='application/json')
    resp.headers['Access-Control-Allow-Origin'] = '*'
    return resp


@app.route('/api/import_vocal_html', methods=['POST'])
def api_import_vocal_html():
    """Import a GPT-generated vocal practice `.html` or `.vocalscore.json` into the vocal studio."""
    raw_text = ''
    filename = 'imported_vocal.html'
    if 'file' in request.files and request.files['file'].filename:
        f = request.files['file']
        filename = f.filename
        raw_text = f.read().decode('utf-8', errors='ignore')
    else:
        payload = request.get_json(silent=True) or {}
        raw_text = str(payload.get('content') or payload.get('html') or '')
        filename = str(payload.get('filename') or filename)
    if not raw_text.strip():
        return jsonify({'error': '未收到有效的声乐谱文件内容'}), 400
    try:
        if filename.lower().endswith('.json') or raw_text.lstrip().startswith('{'):
            sh = vl.parse_vocal_json_text(raw_text, filename=filename)
        else:
            sh = vl.parse_vocal_html_text(raw_text, filename=filename)
        sh['audio_song_id'] = vl._match_audio_song_id(sh, PRESET_SONGS)
        VOCAL_CUSTOM_DIR.mkdir(parents=True, exist_ok=True)
        out_p = VOCAL_CUSTOM_DIR / f'{sh["id"]}.vocalscore.json'
        out_p.write_text(json.dumps(sh, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
        with _VOCAL_LOCK:
            VOCAL_STORE[sh['id']] = sh
        return jsonify({'ok': True, 'sheet': sh})
    except Exception as exc:
        return jsonify({'error': f'声乐谱解析失败: {exc}'}), 400


@app.route('/api/score/<song_id>')
def api_get_score(song_id: str):
    bundle = ensure_song_processed(song_id)
    key_mode = request.args.get('key_mode', 'orig_key')
    sc = bundle['c_major'] if key_mode == 'c_major' else bundle['raw']
    return jsonify(sc)


def _fetch_lrclib_search(query: str, limit: int = 8) -> list[dict]:
    """Query official open LRCLIB REST API (https://lrclib.net/api/search) for time-synced LRC lyrics."""
    q = (query or '').strip()
    if not q:
        return []
    url = 'https://lrclib.net/api/search?' + urllib.parse.urlencode({'q': q})
    req = urllib.request.Request(url, headers={'User-Agent': 'PianoScoreStudio/2.4'})
    try:
        with urllib.request.urlopen(req, timeout=7) as r:
            raw_list = json.loads(r.read().decode('utf-8'))
    except Exception:
        return []

    if not isinstance(raw_list, list):
        return []
    synced_items = []
    plain_items = []
    for item in raw_list:
        synced = (item.get('syncedLyrics') or '').strip()
        plain = (item.get('plainLyrics') or '').strip()
        if not synced and not plain:
            continue
        dur = float(item.get('duration') or 240.0)
        entries = tr.parse_lrc_entries(synced) if synced else []
        chorus_s = tr.detect_chorus_start_from_lrc(entries, total_dur_s=dur) if entries else 25.0
        verse_s = round(float(entries[0][0]), 1) if entries else 15.0
        rec = {
            'id': item.get('id'),
            'title': item.get('trackName') or '',
            'artist': item.get('artistName') or '',
            'album': item.get('albumName') or '',
            'duration': round(dur, 1),
            'hasSynced': bool(synced),
            'syncedLyrics': synced,
            'plainLyrics': plain,
            'chorusStartS': round(chorus_s, 1),
            'verseStartS': verse_s,
        }
        if synced:
            synced_items.append(rec)
        else:
            plain_items.append(rec)
    return (synced_items + plain_items)[:limit]


def _fetch_itunes_songs(query: str, limit: int = 8) -> list[dict]:
    """Query official public Apple iTunes Search API (HK + CN catalogs) for songs & 30s chorus previews."""
    q = (query or '').strip()
    if not q:
        return []
    seen_ids: set[int] = set()
    out: list[dict] = []
    for country in ('HK', 'CN'):
        params = urllib.parse.urlencode({
            'term': q,
            'media': 'music',
            'entity': 'song',
            'country': country,
            'limit': str(limit),
        })
        req = urllib.request.Request(
            f'https://itunes.apple.com/search?{params}',
            headers={'User-Agent': 'PianoScoreStudio/2.4'},
        )
        try:
            with urllib.request.urlopen(req, timeout=7) as r:
                data = json.loads(r.read().decode('utf-8'))
            for it in data.get('results', []):
                tid = int(it.get('trackId') or 0)
                prev_url = (it.get('previewUrl') or '').strip()
                if not tid or not prev_url or tid in seen_ids:
                    continue
                seen_ids.add(tid)
                out.append({
                    'trackId': tid,
                    'title': it.get('trackName') or '',
                    'artist': it.get('artistName') or '',
                    'album': it.get('collectionName') or '',
                    'cover': it.get('artworkUrl100') or '',
                    'durationS': round(float(it.get('trackTimeMillis') or 240000) / 1000.0, 1),
                    'previewUrl': prev_url,
                })
                if len(out) >= limit:
                    return out
        except Exception:
            continue
    return out[:limit]


@app.route('/api/online_search')
def api_online_search():
    q = (request.args.get('q') or '').strip()
    if not q:
        return jsonify({'songs': [], 'lyrics': []})
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_songs = pool.submit(_fetch_itunes_songs, q, 8)
        f_lyrics = pool.submit(_fetch_lrclib_search, q, 8)
        songs = f_songs.result()
        lyrics = f_lyrics.result()
    return jsonify({'songs': songs, 'lyrics': lyrics})


@app.route('/api/lyrics_search')
def api_lyrics_search():
    q = (request.args.get('q') or '').strip()
    return jsonify({'lyrics': _fetch_lrclib_search(q, 6)})


@app.route('/api/transcribe_online_preview', methods=['POST'])
def api_transcribe_online_preview():
    data = request.get_json(force=True, silent=True) or {}
    preview_url = (data.get('preview_url') or '').strip()
    title = (data.get('title') or 'Online Song').strip()
    synced_lyrics = (data.get('synced_lyrics') or '').strip()
    song_dur = float(data.get('song_duration') or 240.0)

    parsed_u = urllib.parse.urlparse(preview_url)
    host = (parsed_u.hostname or '').lower()
    if parsed_u.scheme != 'https' or not (host.endswith('.apple.com') or host.endswith('.mzstatic.com')):
        return jsonify({'error': 'Invalid preview audio host'}), 400

    song_id = f'online_{int(time.time())}'
    s_dir = OUTPUT_DIR / song_id
    s_dir.mkdir(parents=True, exist_ok=True)
    saved_audio = s_dir / 'preview.m4a'

    req = urllib.request.Request(preview_url, headers={'User-Agent': 'PianoScoreStudio/2.4'})
    with urllib.request.urlopen(req, timeout=15) as r:
        audio_bytes = r.read(4 * 1024 * 1024)
    saved_audio.write_bytes(audio_bytes)

    if not synced_lyrics:
        hits = _fetch_lrclib_search(title.replace('·', ' '), limit=3)
        if hits:
            synced_lyrics = hits[0].get('syncedLyrics') or hits[0].get('plainLyrics') or ''
            song_dur = float(hits[0].get('duration') or song_dur)

    aligned_lrc = tr.align_full_lrc_to_preview_clip(saved_audio, synced_lyrics, total_song_dur_s=song_dur)
    raw_score = tr.transcribe_song_to_piano_score(
        saved_audio,
        title=title,
        start_s=0.0,
        duration_s=31.0,
        max_measures=16,
        custom_lyrics=aligned_lrc,
    )
    (s_dir / 'score_data.json').write_text(json.dumps(raw_score, ensure_ascii=False, indent=2), encoding='utf-8')
    c_score = tr.transpose_score_to_c_major(raw_score)
    (s_dir / f'{song_id}.pianoscore.json').write_text(json.dumps({
        'format': 'pianoscore-studio-v2',
        'id': song_id,
        'title': title,
        'raw': raw_score,
        'c_major': c_score,
    }, ensure_ascii=False, indent=2), encoding='utf-8')
    SONG_STORE[song_id] = {'raw': raw_score, 'c_major': c_score}
    threading.Thread(
        target=_generate_all_export_files,
        args=(song_id, raw_score, c_score, True),
        daemon=True,
    ).start()
    return jsonify({'song_id': song_id, 'title': title, 'score': raw_score, 'c_major': c_score})


def _allowed_local_audio_dirs() -> list[Path]:
    home = Path.home()
    cands = [MUSIC_DIR, home / '音乐', home / '下载', home / 'Music', home / 'Downloads']
    out: list[Path] = []
    seen: set[str] = set()
    for d in cands:
        try:
            rd = d.resolve()
            if rd.is_dir() and str(rd) not in seen:
                seen.add(str(rd))
                out.append(rd)
        except Exception:
            continue
    return out


@app.route('/api/audio/<song_id>')
def api_stream_original_audio(song_id: str):
    """Stream the full-length source audio (.flac/.mp3/.m4a/.wav) for synchronized accompaniment playback."""
    preset = next((p for p in PRESET_SONGS if p['id'] == song_id), None)
    src_path: Path | None = None
    if preset and Path(preset['path']).exists():
        src_path = Path(preset['path']).resolve()
    elif song_id in SONG_STORE:
        sp = str(SONG_STORE[song_id]['raw'].get('source_path', '') or '').strip()
        if sp:
            allowed_roots = _allowed_local_audio_dirs() + [OUTPUT_DIR.resolve()]
            cand_p = Path(sp)
            if cand_p.is_absolute() and cand_p.exists():
                rp = cand_p.resolve()
                if any(rp.is_relative_to(r) for r in allowed_roots):
                    src_path = rp
            else:
                bname = cand_p.name
                for r in ([OUTPUT_DIR / song_id] + _allowed_local_audio_dirs()):
                    c2 = (r / bname)
                    if c2.is_file():
                        src_path = c2.resolve()
                        break
    if src_path is None or not src_path.is_file():
        return jsonify({'error': 'Original audio not found'}), 404
    mime_map = {'.flac': 'audio/flac', '.mp3': 'audio/mpeg', '.m4a': 'audio/mp4', '.wav': 'audio/wav', '.ogg': 'audio/ogg'}
    return send_file(str(src_path), mimetype=mime_map.get(src_path.suffix.lower(), 'application/octet-stream'), conditional=True)


@app.route('/api/local_audio_files')
def api_local_audio_files():
    """List full-length audio files (.flac/.mp3/.m4a/.wav/.ogg) in the user's Music and Downloads folders."""
    exts = {'.flac', '.mp3', '.m4a', '.wav', '.ogg'}
    preset_by_path = {str(Path(p['path']).resolve()): p['id'] for p in PRESET_SONGS if Path(p['path']).exists()}
    files_out: list[dict] = []
    for root_d in _allowed_local_audio_dirs():
        folder_tag = root_d.name
        try:
            entries = sorted(root_d.iterdir(), key=lambda x: x.stat().st_mtime if x.exists() else 0, reverse=True)
        except Exception:
            continue
        for fp in entries:
            if not fp.is_file() or fp.suffix.lower() not in exts:
                continue
            sz = fp.stat().st_size
            if sz < 40 * 1024:
                continue
            rfp = str(fp.resolve())
            files_out.append({
                'path': rfp,
                'name': fp.name,
                'title': fp.stem,
                'folder': folder_tag,
                'format': fp.suffix.upper().lstrip('.'),
                'sizeMB': round(sz / (1024 * 1024), 1),
                'presetSongId': preset_by_path.get(rfp, ''),
            })
            if len(files_out) >= 40:
                break
    return jsonify({'files': files_out})


@app.route('/api/transcribe_local_file', methods=['POST'])
def api_transcribe_local_file():
    """One-click full-song transcription of any audio file in ~/音乐 or ~/下载 (e.g. lossless .flac from 24bit.net)."""
    data = request.get_json(force=True, silent=True) or {}
    raw_path = (data.get('path') or '').strip()
    if not raw_path:
        return jsonify({'error': 'Missing file path'}), 400
    cand = Path(raw_path).resolve()
    if not cand.is_file() or not any(cand.is_relative_to(r) for r in _allowed_local_audio_dirs()):
        return jsonify({'error': 'File outside allowed Music/Downloads directories'}), 403

    preset = next((p for p in PRESET_SONGS if Path(p['path']).exists() and Path(p['path']).resolve() == cand), None)
    if preset is not None:
        bundle = ensure_song_processed(preset['id'])
        return jsonify({'song_id': preset['id'], 'title': preset['title'], 'score': bundle['raw'], 'c_major': bundle['c_major']})

    title = cand.stem
    custom_phrases = None
    if not any(k in title for k in tr.SONG_LRC_DB):
        clean_q = re.sub(r'\[[^\]]*\]|\([^\)]*\)|^\d+[\.\-\s]+', ' ', title).replace('-', ' ').replace('_', ' ').strip()
        hits = _fetch_lrclib_search(clean_q, limit=3)
        if hits and hits[0].get('syncedLyrics'):
            custom_phrases = hits[0]['syncedLyrics'].splitlines()

    song_id = f'local_{int(time.time())}'
    s_dir = OUTPUT_DIR / song_id
    s_dir.mkdir(parents=True, exist_ok=True)
    raw_score = tr.transcribe_song_to_piano_score(
        cand, title=title, start_s=0.0, duration_s=420.0, max_measures=180, custom_lyrics=custom_phrases,
    )
    (s_dir / 'score_data.json').write_text(json.dumps(raw_score, ensure_ascii=False, indent=2), encoding='utf-8')
    c_score = tr.transpose_score_to_c_major(raw_score)
    (s_dir / f'{song_id}.pianoscore.json').write_text(json.dumps({
        'format': 'pianoscore-studio-v3', 'id': song_id, 'title': title, 'raw': raw_score, 'c_major': c_score,
    }, ensure_ascii=False, indent=2), encoding='utf-8')
    SONG_STORE[song_id] = {'raw': raw_score, 'c_major': c_score}
    threading.Thread(target=_generate_all_export_files, args=(song_id, raw_score, c_score, True), daemon=True).start()
    return jsonify({'song_id': song_id, 'title': title, 'score': raw_score, 'c_major': c_score})


@app.route('/api/transcribe_audio_url', methods=['POST'])
def api_transcribe_audio_url():
    """Download a direct full-length public audio URL (.mp3/.flac/.m4a/.wav/.ogg) and transcribe the entire song."""
    import ipaddress
    data = request.get_json(force=True, silent=True) or {}
    audio_url = (data.get('audio_url') or '').strip()
    title = (data.get('title') or '').strip()
    parsed = urllib.parse.urlparse(audio_url)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        return jsonify({'error': '请输入有效的 http/https 音频直链'}), 400
    try:
        resolved_ip = ipaddress.ip_address(socket.gethostbyname(parsed.hostname))
        if resolved_ip.is_private or resolved_ip.is_loopback or resolved_ip.is_link_local:
            return jsonify({'error': '不允许访问内网地址'}), 403
    except Exception:
        return jsonify({'error': '无法解析音频域名'}), 400

    song_id = f'url_{int(time.time())}'
    s_dir = OUTPUT_DIR / song_id
    s_dir.mkdir(parents=True, exist_ok=True)
    ext = Path(parsed.path).suffix.lower()
    if ext not in ('.mp3', '.flac', '.m4a', '.wav', '.ogg'):
        ext = '.mp3'
    saved_audio = s_dir / f'full_track{ext}'
    req = urllib.request.Request(audio_url, headers={'User-Agent': 'PianoScoreStudio/3.0'})
    with urllib.request.urlopen(req, timeout=25) as r:
        audio_bytes = r.read(65 * 1024 * 1024)
    saved_audio.write_bytes(audio_bytes)

    if not title:
        title = urllib.parse.unquote(Path(parsed.path).stem) or f'在线全曲 {song_id}'
    custom_phrases = None
    hits = _fetch_lrclib_search(title.replace('-', ' ').replace('_', ' '), limit=3)
    if hits and hits[0].get('syncedLyrics'):
        custom_phrases = hits[0]['syncedLyrics'].splitlines()

    raw_score = tr.transcribe_song_to_piano_score(
        saved_audio, title=title, start_s=0.0, duration_s=420.0, max_measures=180, custom_lyrics=custom_phrases,
    )
    (s_dir / 'score_data.json').write_text(json.dumps(raw_score, ensure_ascii=False, indent=2), encoding='utf-8')
    c_score = tr.transpose_score_to_c_major(raw_score)
    (s_dir / f'{song_id}.pianoscore.json').write_text(json.dumps({
        'format': 'pianoscore-studio-v3', 'id': song_id, 'title': title, 'raw': raw_score, 'c_major': c_score,
    }, ensure_ascii=False, indent=2), encoding='utf-8')
    SONG_STORE[song_id] = {'raw': raw_score, 'c_major': c_score}
    threading.Thread(target=_generate_all_export_files, args=(song_id, raw_score, c_score, True), daemon=True).start()
    return jsonify({'song_id': song_id, 'title': title, 'score': raw_score, 'c_major': c_score})


@app.route('/api/upload', methods=['POST'])
def api_upload_audio():
    if 'file' not in request.files:
        return jsonify({'error': 'No audio file uploaded'}), 400
    f = request.files['file']
    if not f.filename:
        return jsonify({'error': 'Empty filename'}), 400

    start_s = max(0.0, float(request.form.get('start_s', 0.0)))
    req_measures = int(request.form.get('max_measures', 0) or 0)
    max_measures = 180 if req_measures <= 0 else int(np.clip(req_measures, 4, 220))
    dur_limit = 420.0 if req_measures <= 0 else max(35.0, max_measures * 4.2)
    song_id = f'custom_{int(time.time())}'
    s_dir = OUTPUT_DIR / song_id
    s_dir.mkdir(parents=True, exist_ok=True)

    ext = Path(f.filename).suffix or '.mp3'
    saved_audio = s_dir / f'input{ext}'
    f.save(str(saved_audio))

    title = Path(f.filename).stem
    lyrics_raw = (request.form.get('lyrics', '') or '').strip()
    custom_phrases = None
    if lyrics_raw:
        if re.search(r'\[\d{1,2}:\d{2}', lyrics_raw):
            # Preserve exact [mm:ss.xx] LRC timestamps for millisecond-accurate syllable alignment!
            custom_phrases = [ln.strip() for ln in lyrics_raw.splitlines() if ln.strip()]
        else:
            custom_phrases = [ln.strip() for ln in re.split(r'[\r\n。！？；;]+', lyrics_raw) if ln.strip()]
    elif not any(k in title for k in tr.SONG_LRC_DB):
        # Automatically query open LRCLIB database by cleaned filename when user uploads any new song!
        clean_q = re.sub(r'\[[^\]]*\]|\([^\)]*\)|^\d+[\.\-\s]+', ' ', title).replace('-', ' ').replace('_', ' ').strip()
        hits = _fetch_lrclib_search(clean_q, limit=3)
        if hits and hits[0].get('syncedLyrics'):
            custom_phrases = hits[0]['syncedLyrics'].splitlines()

    raw_score = tr.transcribe_song_to_piano_score(
        saved_audio,
        title=title,
        start_s=start_s,
        duration_s=dur_limit,
        max_measures=max_measures,
        custom_lyrics=custom_phrases,
    )
    (s_dir / 'score_data.json').write_text(json.dumps(raw_score, ensure_ascii=False, indent=2), encoding='utf-8')
    c_score = tr.transpose_score_to_c_major(raw_score)
    (s_dir / f'{song_id}.pianoscore.json').write_text(json.dumps({
        'format': 'pianoscore-studio-v2',
        'id': song_id,
        'title': title,
        'raw': raw_score,
        'c_major': c_score,
    }, ensure_ascii=False, indent=2), encoding='utf-8')
    SONG_STORE[song_id] = {'raw': raw_score, 'c_major': c_score}
    threading.Thread(
        target=_generate_all_export_files,
        args=(song_id, raw_score, c_score, True),
        daemon=True,
    ).start()
    return jsonify({'song_id': song_id, 'title': title, 'score': raw_score, 'c_major': c_score})


def _persist_imported_score_bundle(song_id: str, raw_score: dict) -> tuple[dict, dict]:
    s_dir = OUTPUT_DIR / song_id
    s_dir.mkdir(parents=True, exist_ok=True)
    c_score = tr.transpose_score_to_c_major(raw_score)
    (s_dir / 'score_data.json').write_text(json.dumps(raw_score, ensure_ascii=False, indent=2), encoding='utf-8')
    (s_dir / f'{song_id}.pianoscore.json').write_text(json.dumps({
        'format': 'pianoscore-studio-v3',
        'id': song_id,
        'title': raw_score.get('title', song_id),
        'raw': raw_score,
        'c_major': c_score,
    }, ensure_ascii=False, indent=2), encoding='utf-8')
    SONG_STORE[song_id] = {'raw': raw_score, 'c_major': c_score}
    return raw_score, c_score


@app.route('/api/score_hub/search')
def api_score_hub_search():
    q = (request.args.get('q') or '').strip()
    cat = (request.args.get('category') or 'all').strip().lower()
    items = sl.search_online_scores(q, category=cat, limit=40)
    return jsonify({'items': items})


@app.route('/api/score_hub/import', methods=['POST'])
def api_score_hub_import():
    data = request.get_json(force=True, silent=True) or {}
    item = data.get('item') or {}
    if not isinstance(item, dict) or not item.get('source'):
        return jsonify({'error': 'Invalid score item payload'}), 400

    synced_lrc = (data.get('synced_lyrics') or '').strip() or None
    if item.get('source') == 'pop909' and not synced_lrc:
        q_lrc = f"{item.get('title', '')} {item.get('artist', '')}".strip()
        hits = _fetch_lrclib_search(q_lrc, limit=3)
        if hits:
            synced_lrc = hits[0].get('syncedLyrics') or hits[0].get('plainLyrics') or None

    try:
        raw_score = sl.import_catalog_item(item, synced_lyrics=synced_lrc)
    except Exception as exc:
        return jsonify({'error': f'在线谱面拉取失败: {exc}'}), 502

    base_id = re.sub(r'[^a-zA-Z0-9_]+', '_', str(item.get('id') or f'hub_{int(time.time())}')).strip('_')
    song_id = f'hub_{base_id}'
    raw_score, c_score = _persist_imported_score_bundle(song_id, raw_score)
    return jsonify({'song_id': song_id, 'title': raw_score['title'], 'score': raw_score, 'c_major': c_score})


@app.route('/api/import_score_file', methods=['POST'])
def api_import_score_file():
    if 'file' not in request.files:
        return jsonify({'error': 'No score file uploaded'}), 400
    f = request.files['file']
    fname = f.filename or 'score.mid'
    raw_bytes = f.read(15 * 1024 * 1024)
    try:
        raw_score = sl.import_score_bytes_auto(raw_bytes, filename=fname)
    except Exception as exc:
        return jsonify({'error': str(exc)}), 400

    song_id = f'score_{int(time.time())}'
    raw_score, c_score = _persist_imported_score_bundle(song_id, raw_score)
    return jsonify({'song_id': song_id, 'title': raw_score['title'], 'score': raw_score, 'c_major': c_score})


@app.route('/api/import_score_url', methods=['POST'])
def api_import_score_url():
    import ipaddress
    data = request.get_json(force=True, silent=True) or {}
    score_url = (data.get('score_url') or '').strip()
    title = (data.get('title') or '').strip() or None
    parsed = urllib.parse.urlparse(score_url)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        return jsonify({'error': '请输入有效的 http/https 谱面文件直链'}), 400
    try:
        resolved_ip = ipaddress.ip_address(socket.gethostbyname(parsed.hostname))
        if resolved_ip.is_private or resolved_ip.is_loopback or resolved_ip.is_link_local:
            return jsonify({'error': '不允许访问内网地址'}), 403
    except Exception:
        return jsonify({'error': '无法解析域名'}), 400

    req = urllib.request.Request(score_url, headers={'User-Agent': 'PianoScoreStudio/3.1'})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            raw_bytes = r.read(15 * 1024 * 1024)
    except Exception as exc:
        return jsonify({'error': f'下载谱面失败: {exc}'}), 502

    fname = urllib.parse.unquote(Path(parsed.path).name) or 'remote_score.mid'
    try:
        raw_score = sl.import_score_bytes_auto(raw_bytes, filename=fname, title=title)
    except Exception as exc:
        return jsonify({'error': str(exc)}), 400

    song_id = f'urlscore_{int(time.time())}'
    raw_score, c_score = _persist_imported_score_bundle(song_id, raw_score)
    return jsonify({'song_id': song_id, 'title': raw_score['title'], 'score': raw_score, 'c_major': c_score})


@app.route('/export/<song_id>/<difficulty>/<key_mode>/<fmt>')
def export_file(song_id: str, difficulty: str, key_mode: str, fmt: str):
    bundle = ensure_song_processed(song_id)
    diff = 'easy' if difficulty == 'easy' else 'original'
    km = 'c_major' if key_mode == 'c_major' else 'orig_key'
    s_dir = OUTPUT_DIR / song_id
    s_dir.mkdir(parents=True, exist_ok=True)
    if fmt == 'pianoscore':
        file_path = s_dir / f'{song_id}.pianoscore.json'
        if not file_path.exists():
            file_path.write_text(json.dumps({
                'format': 'pianoscore-studio-v3',
                'id': song_id,
                'title': bundle['raw'].get('title', song_id),
                'raw': bundle['raw'],
                'c_major': bundle['c_major'],
            }, ensure_ascii=False, indent=2), encoding='utf-8')
        return send_file(str(file_path), mimetype='application/json', as_attachment=True)
    ext_map = {
        'musicxml': ('musicxml', 'application/vnd.recordare.musicxml+xml'),
        'mid': ('mid', 'audio/midi'),
        'pdf': ('pdf', 'application/pdf'),
        'png': ('png', 'image/png'),
        'wav': ('wav', 'audio/wav'),
    }
    if fmt not in ext_map:
        return 'Unsupported format', 400
    ext, mime = ext_map[fmt]
    file_path = OUTPUT_DIR / song_id / f'{song_id}_{diff}_{km}.{ext}'
    with _EXPORT_LOCK:
        if not file_path.exists():
            sc = bundle['c_major'] if km == 'c_major' else bundle['raw']
            if fmt == 'musicxml':
                ex.export_musicxml(sc, diff, file_path)
            elif fmt == 'mid':
                ex.export_midi(sc, diff, file_path)
            elif fmt in ('pdf', 'png'):
                pdf_p = OUTPUT_DIR / song_id / f'{song_id}_{diff}_{km}.pdf'
                png_p = OUTPUT_DIR / song_id / f'{song_id}_{diff}_{km}.png'
                ex.export_pdf_and_png_sheet(sc, diff, pdf_p, png_p)
            elif fmt == 'wav':
                ex.synthesize_piano_wav(sc, diff, file_path)
    return send_file(str(file_path), mimetype=mime, as_attachment=(fmt in ('musicxml', 'mid', 'pdf')))


@app.route('/download_apk')
def download_apk():
    if not APK_OUTPUT_PATH.exists():
        return 'APK is currently building, please try again in a few seconds.', 404
    return send_file(
        str(APK_OUTPUT_PATH),
        mimetype='application/vnd.android.package-archive',
        as_attachment=True,
        download_name='PianoScore_Studio_v2.0.apk',
    )


@app.route('/offline_app')
def download_offline_app():
    if not OFFLINE_HTML_PATH.exists():
        build_standalone_offline_html()
    return send_file(
        str(OFFLINE_HTML_PATH),
        mimetype='text/html',
        as_attachment=True,
        download_name='PianoScore_琴谱工坊_离线手机APP.html',
    )


@app.route('/api/qrcode')
def api_qrcode():
    port = request.host.split(':')[-1] if ':' in request.host else '5080'
    lan_url = f'http://{get_lan_ip()}:{port}'
    svg = ex.generate_qr_svg(lan_url, box_size=6, border=3)
    return jsonify({'lan_url': lan_url, 'qr_svg': svg})


MOBILE_APP_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no, viewport-fit=cover">
<meta name="theme-color" content="#0d1017">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<title>琴谱工坊 PianoScore</title>
<style>
  :root {
    --bg: #0d1017; --surface: #161b27; --surface-2: #1d2433; --surface-3: #2a3246;
    --line: rgba(255,255,255,.07); --line-2: rgba(255,255,255,.12);
    --text: #eef1f7; --text-2: #c3cad8; --muted: #808aa0;
    --gold: #e8b35a; --gold-2: #f5d08e; --gold-ink: #2a1d07;
    --rh: #4fd1c5; --lh: #f6a35f;
    --paper: #fbf8f1;
    --font: -apple-system, BlinkMacSystemFont, "PingFang SC", "HarmonyOS Sans SC", "MiSans", "Noto Sans SC", "Microsoft YaHei", "WenQuanYi Micro Hei", sans-serif;
    --serif: "Noto Serif SC", "Source Han Serif SC", "Songti SC", "STSong", serif;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; -webkit-tap-highlight-color: transparent; }
  html, body { height: 100%; }
  body {
    font-family: var(--font); color: var(--text); background: var(--bg);
    background-image:
      radial-gradient(1100px 480px at 88% -12%, rgba(232,179,90,.09), transparent 60%),
      radial-gradient(900px 480px at -12% 112%, rgba(79,209,197,.06), transparent 60%);
    display: flex; flex-direction: column; height: 100dvh; overflow: hidden;
    -webkit-font-smoothing: antialiased;
  }
  button, select, input, textarea { font-family: inherit; color: inherit; }
  button { cursor: pointer; border: none; background: none; }
  ::-webkit-scrollbar { width: 8px; height: 8px; }
  ::-webkit-scrollbar-thumb { background: rgba(255,255,255,.12); border-radius: 8px; }

  /* ---------- App bar ---------- */
  .appbar {
    display: flex; align-items: center; gap: 12px;
    padding: 10px 16px; padding-top: max(10px, env(safe-area-inset-top));
    background: rgba(13,16,23,.82); backdrop-filter: blur(14px); -webkit-backdrop-filter: blur(14px);
    border-bottom: 1px solid var(--line); z-index: 30;
  }
  .brand { display: flex; align-items: center; gap: 10px; flex-shrink: 0; }
  .logo {
    width: 34px; height: 34px; border-radius: 10px; display: grid; place-items: center;
    background: linear-gradient(145deg, #f7d898, #c98a2e); color: var(--gold-ink);
    font-family: var(--serif); font-weight: 900; font-size: 19px;
    box-shadow: 0 4px 14px rgba(232,179,90,.35), inset 0 1px 0 rgba(255,255,255,.5);
  }
  .brand-text b { display: block; font-size: 15px; letter-spacing: .5px; }
  .brand-text small { display: block; font-size: 10px; color: var(--muted); letter-spacing: 1.6px; text-transform: uppercase; }
  .song-picker { position: relative; flex: 1; min-width: 0; max-width: 460px; }
  .song-picker select {
    width: 100%; appearance: none; -webkit-appearance: none;
    background: var(--surface); border: 1px solid var(--line-2); border-radius: 12px;
    padding: 9px 36px 9px 36px; font-size: 14px; font-weight: 600; color: var(--text);
    outline: none; text-overflow: ellipsis; cursor: pointer; transition: border-color .15s;
  }
  .song-picker select:focus, .song-picker select:hover { border-color: rgba(232,179,90,.55); }
  .song-picker select option { background: #161b27; color: var(--text); }
  .song-picker::before { content: "♪"; position: absolute; left: 13px; top: 50%; transform: translateY(-52%); color: var(--gold); font-size: 15px; pointer-events: none; }
  .song-picker::after { content: ""; position: absolute; right: 15px; top: 50%; width: 7px; height: 7px; border-right: 2px solid var(--muted); border-bottom: 2px solid var(--muted); transform: translateY(-70%) rotate(45deg); pointer-events: none; }
  .appbar-actions { display: flex; gap: 8px; margin-left: auto; flex-shrink: 0; }
  .icon-btn {
    display: inline-flex; align-items: center; gap: 7px; height: 38px; padding: 0 13px;
    border-radius: 11px; background: var(--surface); border: 1px solid var(--line-2);
    font-size: 13px; font-weight: 600; color: var(--text-2); transition: .15s; white-space: nowrap;
  }
  .icon-btn:hover { border-color: rgba(232,179,90,.5); color: var(--text); }
  .icon-btn .ico { font-size: 15px; line-height: 1; }
  .icon-btn.primary { background: linear-gradient(145deg, #f5d08e, #d99a3c); color: var(--gold-ink); border-color: transparent; box-shadow: 0 4px 14px rgba(232,179,90,.25); }
  .only-mobile { display: none !important; }

  /* ---------- Toolbar (desktop) / Settings bottom sheet (mobile) ---------- */
  .toolbar {
    display: flex; align-items: center; gap: 16px; padding: 8px 16px;
    border-bottom: 1px solid var(--line); background: rgba(17,21,31,.72);
    overflow-x: auto; scrollbar-width: none; z-index: 20;
  }
  .toolbar::-webkit-scrollbar { display: none; }
  .tgroup { display: flex; align-items: center; gap: 8px; flex-shrink: 0; }
  .tlabel { font-size: 11px; color: var(--muted); letter-spacing: 1px; }
  .sheet-handle, .sheet-title { display: none; }
  .pill-group { display: inline-flex; background: var(--surface); border: 1px solid var(--line); border-radius: 11px; padding: 3px; gap: 2px; }
  .pill { padding: 6px 11px; border-radius: 8px; font-size: 12.5px; font-weight: 600; color: var(--muted); cursor: pointer; user-select: none; white-space: nowrap; transition: background .15s, color .15s; }
  .pill:hover { color: var(--text-2); }
  .pill.on { background: var(--surface-3); color: var(--text); box-shadow: inset 0 1px 0 rgba(255,255,255,.06), 0 2px 8px rgba(0,0,0,.25); }
  .pill-group.gold .pill.on { background: linear-gradient(145deg, #f5d08e, #d99a3c); color: var(--gold-ink); }
  .chips { display: inline-flex; gap: 6px; }
  .chips .pill { border: 1px solid var(--line-2); padding: 5px 11px 5px 9px; border-radius: 999px; }
  .chips .pill::before { content: ""; display: inline-block; width: 7px; height: 7px; border-radius: 50%; margin-right: 6px; vertical-align: 1px; background: var(--surface-3); }
  .chips .pill.on { background: rgba(79,209,197,.10); border-color: rgba(79,209,197,.45); color: var(--text); box-shadow: none; }
  .chips .pill.on::before { background: var(--rh); box-shadow: 0 0 8px var(--rh); }
  .meta-badge { margin-left: auto; flex-shrink: 0; font-size: 12px; color: var(--text-2); background: var(--surface); border: 1px solid var(--line); padding: 6px 12px; border-radius: 999px; white-space: nowrap; font-variant-numeric: tabular-nums; }
  .sheet-backdrop { display: none; }

  /* ---------- Main viewport & Foldable Dual-Pane Split ---------- */
  .viewport { flex: 1; display: flex; flex-direction: column; overflow: hidden; min-height: 0; --split-pct: 56%; }
  .sheet-pane { flex: 0 0 var(--split-pct); overflow-y: auto; padding: 16px 14px 26px; min-height: 110px; min-width: 0; background: linear-gradient(180deg, #131722, #0e1118); }
  .viewport.mode-sheet .sheet-pane { flex: 1 1 auto !important; }
  .viewport.mode-waterfall .waterfall-pane { flex: 1 1 auto !important; }
  #svgScoreContainer {
    max-width: 1020px; margin: 0 auto; background: var(--paper); border-radius: 6px; overflow: hidden;
    box-shadow: inset 0 1px 0 rgba(255,255,255,.6), 0 18px 50px rgba(0,0,0,.45), 0 2px 6px rgba(0,0,0,.3);
  }
  #svgScoreContainer svg { display: block; }
  .split-divider {
    flex: 0 0 12px; display: flex; align-items: center; justify-content: center;
    background: #10141f; border-top: 1px solid var(--line-2); border-bottom: 1px solid var(--line);
    cursor: row-resize; touch-action: none; user-select: none; z-index: 12; position: relative;
  }
  .split-divider::after {
    content: ""; width: 44px; height: 4px; border-radius: 999px;
    background: rgba(232,179,90,.42); transition: background .15s, transform .15s;
  }
  .split-divider:hover::after, .split-divider.dragging::after { background: var(--gold); transform: scaleX(1.18); }
  .waterfall-pane { flex: 1 1 0; display: flex; flex-direction: column; min-height: 110px; min-width: 0; position: relative; background: #080a10; }

  /* Side-by-side Book Mode (vivo X Fold3 内屏展开 左谱右琴 / 竖折痕避让) */
  .viewport.mode-book { flex-direction: row; --split-pct: 50%; }
  .viewport.mode-book .sheet-pane {
    flex: 0 0 calc(var(--split-pct) - 7px);
    padding: 12px 10px 22px;
  }
  .viewport.mode-book .split-divider {
    flex: 0 0 14px; cursor: col-resize;
    border-top: none; border-bottom: none;
    border-left: 1px solid var(--line-2); border-right: 1px solid var(--line-2);
    background: linear-gradient(90deg, #0b0e15, #151b29, #0b0e15);
  }
  .viewport.mode-book .split-divider::after { width: 4px; height: 48px; }

  /* Full-song section jump ribbon */
  .section-nav {
    max-width: 1020px; margin: 0 auto 10px; display: flex; align-items: center; gap: 6px;
    overflow-x: auto; scrollbar-width: none; padding: 6px 10px; border-radius: 10px;
    background: rgba(20,25,38,.88); border: 1px solid var(--line-2);
    position: sticky; top: -8px; z-index: 15; backdrop-filter: blur(10px);
  }
  .section-nav::-webkit-scrollbar { display: none; }
  .sec-pill {
    padding: 4px 10px; border-radius: 999px; font-size: 11.5px; font-weight: 700;
    color: var(--text-2); background: rgba(255,255,255,.04); border: 1px solid var(--line);
    white-space: nowrap; cursor: pointer; transition: .15s; flex-shrink: 0;
  }
  .sec-pill:hover { border-color: rgba(232,179,90,.45); color: var(--text); }
  .sec-pill.active {
    background: linear-gradient(145deg, rgba(245,208,142,.22), rgba(217,154,60,.12));
    border-color: rgba(232,179,90,.65); color: var(--gold-2);
  }
  .tag.full { background: rgba(232,179,90,.16); color: var(--gold-2); border-color: rgba(232,179,90,.42); }
  .tag.clip { background: rgba(148,163,184,.12); color: var(--text-2); border-color: rgba(148,163,184,.28); }

  /* Fold posture badge & LAN discovery cards */
  .posture-pill {
    display: inline-flex; align-items: center; gap: 5px; height: 28px; padding: 0 10px;
    border-radius: 999px; font-size: 11.5px; font-weight: 700; color: var(--gold-2);
    background: rgba(232,179,90,.10); border: 1px solid rgba(232,179,90,.30); white-space: nowrap; flex-shrink: 0;
  }
  .lan-list { display: flex; flex-direction: column; gap: 8px; margin-top: 10px; }
  .lan-card {
    display: flex; align-items: center; justify-content: space-between; gap: 10px;
    padding: 11px 13px; border-radius: 12px;
    background: linear-gradient(145deg, rgba(79,209,197,.10), rgba(79,209,197,.03));
    border: 1px solid rgba(79,209,197,.35);
  }
  .lan-card b { display: block; font-size: 13.5px; color: var(--text); }
  .lan-card small { display: block; font-size: 11.5px; color: var(--muted); margin-top: 2px; font-variant-numeric: tabular-nums; }
  .lan-empty { padding: 12px; border-radius: 10px; background: rgba(0,0,0,.2); border: 1px dashed var(--line-2); font-size: 12px; color: var(--muted); text-align: center; line-height: 1.5; }
  .pulse-dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%; background: var(--rh); box-shadow: 0 0 0 0 rgba(79,209,197,.7); animation: radar 1.4s infinite; }
  @keyframes radar { 0% { box-shadow: 0 0 0 0 rgba(79,209,197,.7); } 70% { box-shadow: 0 0 0 8px rgba(79,209,197,0); } 100% { box-shadow: 0 0 0 0 rgba(79,209,197,0); } }
  details.manual-lan { margin-top: 10px; font-size: 12px; color: var(--muted); }
  details.manual-lan summary { cursor: pointer; user-select: none; padding: 4px 0; color: var(--text-2); }
  .hot-chips { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 9px; }
  .hot-chip {
    font-size: 11.5px; color: var(--text-2); padding: 4px 10px; border-radius: 999px;
    background: rgba(255,255,255,.04); border: 1px solid var(--line-2); cursor: pointer; transition: .15s;
  }
  .hot-chip:hover { color: var(--gold-2); border-color: rgba(232,179,90,.45); background: rgba(232,179,90,.08); }
  .online-list { display: flex; flex-direction: column; gap: 8px; margin-top: 10px; max-height: 260px; overflow-y: auto; }
  .online-card {
    display: flex; align-items: center; gap: 11px; padding: 10px 12px; border-radius: 12px;
    background: rgba(255,255,255,.03); border: 1px solid var(--line-2);
  }
  .oc-cover { width: 46px; height: 46px; border-radius: 9px; object-fit: cover; background: var(--surface-3); flex-shrink: 0; }
  .oc-meta { flex: 1; min-width: 0; }
  .oc-meta b { display: block; font-size: 13.5px; color: var(--text); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .oc-meta small { display: block; font-size: 11.5px; color: var(--muted); margin-top: 2px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .oc-actions { display: flex; gap: 6px; flex-wrap: wrap; flex-shrink: 0; justify-content: flex-end; }
  .oc-actions .btn { height: 31px; padding: 0 9px; font-size: 11.5px; border-radius: 8px; }
  .lrc-card {
    display: flex; flex-direction: column; gap: 7px; padding: 11px 12px; border-radius: 12px;
    background: rgba(255,255,255,.025); border: 1px solid var(--line-2);
  }
  .lrc-snippet {
    font-size: 11.5px; color: var(--text-2); background: rgba(0,0,0,.22); border-radius: 8px;
    padding: 7px 9px; line-height: 1.55; white-space: pre-wrap; max-height: 76px; overflow-y: auto; font-family: ui-monospace, monospace;
  }
  .auto-lrc-bar { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; }
  .coach { display: flex; align-items: center; gap: 10px; padding: 7px 14px; background: linear-gradient(180deg, rgba(22,27,39,.96), rgba(15,19,28,.96)); border-bottom: 1px solid var(--line); font-size: 12.5px; z-index: 2; }
  .coach-lyric { flex: 1; min-width: 0; color: var(--gold-2); font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .coach-finger { flex-shrink: 0; color: var(--text-2); font-weight: 600; white-space: nowrap; padding: 3px 10px; border-radius: 999px; background: rgba(255,255,255,.04); border: 1px solid var(--line); }
  .wf-stage { position: relative; flex: 1; min-height: 0; }
  #wfCanvas { position: absolute; inset: 0; width: 100%; height: 100%; display: block; touch-action: none; }

  /* ---------- Dock ---------- */
  .dock {
    display: flex; flex-direction: column; gap: 8px; padding: 10px 16px;
    padding-bottom: max(10px, env(safe-area-inset-bottom));
    background: rgba(13,16,23,.92); backdrop-filter: blur(14px); -webkit-backdrop-filter: blur(14px);
    border-top: 1px solid var(--line); z-index: 30;
  }
  .dock-progress { display: flex; align-items: center; gap: 12px; }
  #timeLabel { font-size: 12px; color: var(--muted); font-variant-numeric: tabular-nums; min-width: 92px; }
  input[type=range] {
    flex: 1; -webkit-appearance: none; appearance: none; height: 5px; border-radius: 999px; outline: none; cursor: pointer;
    background: linear-gradient(90deg, var(--gold) var(--pct, 0%), var(--surface-3) var(--pct, 0%));
  }
  input[type=range]::-webkit-slider-thumb { -webkit-appearance: none; width: 16px; height: 16px; border-radius: 50%; background: #fff; box-shadow: 0 0 0 4px rgba(232,179,90,.25), 0 2px 6px rgba(0,0,0,.4); }
  input[type=range]::-moz-range-thumb { width: 16px; height: 16px; border-radius: 50%; background: #fff; border: none; }
  .dock-row { display: flex; align-items: center; gap: 10px; }
  .transport { display: flex; align-items: center; gap: 8px; }
  .dock-spacer { flex: 1; }
  .ctrl {
    height: 40px; min-width: 40px; padding: 0 12px; border-radius: 12px; background: var(--surface); border: 1px solid var(--line-2);
    display: inline-flex; align-items: center; justify-content: center; gap: 6px;
    font-size: 13px; font-weight: 600; color: var(--text-2); transition: .15s; white-space: nowrap;
  }
  .ctrl:hover { color: var(--text); border-color: rgba(255,255,255,.22); }
  .ctrl.on { background: rgba(232,179,90,.12); border-color: rgba(232,179,90,.55); color: var(--gold-2); }
  .ctrl .ico { font-size: 15px; line-height: 1; }
  .play-btn {
    height: 46px; padding: 0 22px 0 18px; border-radius: 999px; display: inline-flex; align-items: center; gap: 9px;
    font-size: 15px; font-weight: 800; color: var(--gold-ink);
    background: linear-gradient(145deg, #f7d898, #d9963a);
    box-shadow: 0 6px 20px rgba(232,179,90,.35), inset 0 1px 0 rgba(255,255,255,.5);
    transition: transform .1s;
  }
  .play-btn:active { transform: scale(.95); }
  .play-btn #playIco { font-size: 15px; width: 16px; text-align: center; }
  .hands .pill { padding: 8px 12px; }
  .speed-select {
    height: 40px; appearance: none; -webkit-appearance: none; background-color: var(--surface);
    border: 1px solid var(--line-2); border-radius: 12px; padding: 0 28px 0 12px;
    font-size: 13px; font-weight: 700; color: var(--text-2); outline: none; cursor: pointer;
    background-image: linear-gradient(45deg, transparent 50%, var(--muted) 50%), linear-gradient(135deg, var(--muted) 50%, transparent 50%);
    background-position: calc(100% - 15px) 52%, calc(100% - 10px) 52%; background-size: 5px 5px; background-repeat: no-repeat;
  }
  .speed-select option { background: #161b27; }

  /* ---------- Modals ---------- */
  .modal-backdrop { position: fixed; inset: 0; background: rgba(5,7,12,.66); backdrop-filter: blur(6px); -webkit-backdrop-filter: blur(6px); display: none; align-items: center; justify-content: center; z-index: 100; padding: 16px; }
  .modal-backdrop.open { display: flex; animation: fade .18s ease; }
  .modal-card { background: linear-gradient(180deg, #1a2030, #141925); border: 1px solid var(--line-2); border-radius: 20px; max-width: 600px; width: 100%; max-height: 90dvh; overflow-y: auto; box-shadow: 0 30px 80px rgba(0,0,0,.6); animation: pop .22s cubic-bezier(.2,.9,.3,1.15); }
  .modal-head { position: sticky; top: 0; display: flex; align-items: center; gap: 12px; padding: 18px 20px 12px; background: linear-gradient(180deg, #1a2030 72%, rgba(26,32,48,0)); z-index: 2; }
  .mh-ico { width: 40px; height: 40px; border-radius: 12px; display: grid; place-items: center; font-size: 18px; background: rgba(232,179,90,.12); border: 1px solid rgba(232,179,90,.3); flex-shrink: 0; }
  .modal-head h3 { font-size: 16.5px; font-weight: 700; }
  .modal-head p { font-size: 12px; color: var(--muted); margin-top: 2px; }
  .close-x { margin-left: auto; width: 34px; height: 34px; border-radius: 10px; background: var(--surface-2); border: 1px solid var(--line); color: var(--muted); font-size: 15px; flex-shrink: 0; }
  .close-x:hover { color: var(--text); }
  .modal-body { padding: 4px 20px 22px; display: flex; flex-direction: column; gap: 12px; }
  .panel { background: rgba(255,255,255,.025); border: 1px solid var(--line); border-radius: 14px; padding: 14px; }
  .panel.hl { background: linear-gradient(145deg, rgba(232,179,90,.10), rgba(232,179,90,.03)); border-color: rgba(232,179,90,.3); }
  .panel-title { display: flex; align-items: center; gap: 8px; font-size: 13.5px; font-weight: 700; color: var(--text); }
  .tag { font-size: 10.5px; font-weight: 700; padding: 2px 8px; border-radius: 999px; background: rgba(79,209,197,.12); color: var(--rh); border: 1px solid rgba(79,209,197,.3); }
  .panel-desc { font-size: 12.3px; color: var(--muted); line-height: 1.65; margin-top: 6px; }
  .panel-desc code, .modal-body code { font-size: 11.5px; color: var(--text-2); background: rgba(255,255,255,.06); padding: 1px 5px; border-radius: 5px; }
  .dropzone { display: flex; align-items: center; gap: 12px; margin-top: 10px; padding: 14px; border-radius: 12px; border: 1.5px dashed rgba(255,255,255,.18); background: rgba(0,0,0,.18); cursor: pointer; transition: .15s; position: relative; }
  .dropzone:hover { border-color: var(--gold); background: rgba(232,179,90,.05); }
  .dz-ico { width: 42px; height: 42px; border-radius: 11px; display: grid; place-items: center; background: var(--surface-2); font-size: 19px; flex-shrink: 0; }
  .dropzone b { display: block; font-size: 13.5px; word-break: break-all; }
  .dropzone small { display: block; font-size: 11.5px; color: var(--muted); margin-top: 2px; }
  .dropzone input[type=file] { position: absolute; width: 1px; height: 1px; opacity: 0; pointer-events: none; }
  .field { display: flex; flex-direction: column; gap: 6px; font-size: 12px; color: var(--text-2); font-weight: 600; flex: 1; min-width: 0; }
  .input { width: 100%; background: rgba(0,0,0,.25); border: 1px solid var(--line-2); border-radius: 10px; padding: 10px 12px; font-size: 13.5px; color: var(--text); outline: none; transition: .15s; }
  .input:focus { border-color: var(--gold); box-shadow: 0 0 0 3px rgba(232,179,90,.15); }
  textarea.input { resize: vertical; line-height: 1.5; min-height: 76px; }
  .row { display: flex; gap: 10px; align-items: stretch; }
  .btn { display: inline-flex; align-items: center; justify-content: center; gap: 6px; height: 40px; padding: 0 14px; border-radius: 10px; background: var(--surface-2); border: 1px solid var(--line-2); font-size: 13px; font-weight: 700; color: var(--text); transition: .15s; text-decoration: none; white-space: nowrap; cursor: pointer; }
  .btn:hover { border-color: rgba(255,255,255,.24); }
  .btn.gold, .btn.active { background: linear-gradient(145deg, #f5d08e, #d99a3c); color: var(--gold-ink); border-color: transparent; }
  .btn.teal { background: rgba(79,209,197,.14); border-color: rgba(79,209,197,.4); color: #c4f4ef; }
  .btn.block { width: 100%; height: 48px; font-size: 14.5px; border-radius: 12px; }
  .btn:disabled { opacity: .6; cursor: progress; }
  .export-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
  .export-item { display: flex; gap: 11px; align-items: flex-start; padding: 13px; border-radius: 12px; background: rgba(255,255,255,.025); border: 1px solid var(--line); text-decoration: none; color: var(--text); cursor: pointer; transition: .15s; }
  .export-item:hover { border-color: rgba(232,179,90,.45); background: rgba(232,179,90,.05); transform: translateY(-1px); }
  .ei-ico { width: 34px; height: 34px; border-radius: 9px; display: grid; place-items: center; background: var(--surface-2); font-size: 16px; flex-shrink: 0; }
  .export-item strong { display: block; font-size: 13px; }
  .export-item span { display: block; font-size: 11.5px; color: var(--muted); line-height: 1.45; margin-top: 3px; }
  .qr-row { display: flex; align-items: center; gap: 14px; }
  #qrSvgBox { background: #fff; padding: 6px; border-radius: 10px; flex-shrink: 0; line-height: 0; }
  #qrSvgBox svg { width: 108px; height: 108px; }
  .lib-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
  .lib-list { display: flex; flex-direction: column; gap: 6px; max-height: 250px; overflow-y: auto; margin-top: 10px; }
  .lib-row { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 10px 12px; border-radius: 10px; background: rgba(255,255,255,.025); border: 1px solid var(--line); font-size: 13px; transition: .15s; }
  .lib-row:hover { border-color: rgba(232,179,90,.35); background: rgba(232,179,90,.04); }
  .lib-row > span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
  .lib-row .btn { height: 30px; padding: 0 10px; font-size: 12px; }
  .steps { display: flex; gap: 6px; flex-wrap: wrap; }
  .steps span { font-size: 11.5px; color: var(--text-2); padding: 4px 10px; border-radius: 999px; background: rgba(255,255,255,.04); border: 1px solid var(--line); }

  @keyframes fade { from { opacity: 0; } to { opacity: 1; } }
  @keyframes pop { from { opacity: 0; transform: translateY(12px) scale(.98); } to { opacity: 1; transform: none; } }
  @keyframes up { from { transform: translateY(100%); } to { transform: none; } }

  /* ---------- Foldable Unfolded Inner Screen (vivo X Fold3 8.03" ~733x826 / 826x733) ---------- */
  @media (min-width: 620px) and (max-width: 1060px) {
    .appbar { gap: 7px; padding: 8px 12px; padding-top: max(8px, env(safe-area-inset-top)); }
    .brand-text small { display: none; }
    .song-picker { min-width: 170px; max-width: 320px; }
    .song-picker select { padding: 8px 30px 8px 30px; font-size: 13.5px; }
    .song-picker::before { left: 10px; }
    .song-picker::after { right: 11px; }
    .posture-pill { padding: 0 8px; font-size: 11px; height: 26px; }
    .appbar-actions { gap: 6px; }
    .icon-btn { height: 35px; padding: 0 9px; gap: 5px; font-size: 12px; }
    .toolbar { flex-wrap: wrap; gap: 8px 12px; padding: 7px 12px; }
    .pill { padding: 5px 9px; font-size: 12px; }
    .chips .pill { padding: 4px 9px 4px 8px; }
    .meta-badge { font-size: 11.5px; padding: 5px 10px; }
    .sheet-pane { padding: 12px 10px 20px; }
    .dock { padding: 8px 12px; padding-bottom: max(8px, env(safe-area-inset-bottom)); gap: 6px; }
  }
  @media (min-width: 620px) and (max-width: 920px) {
    .brand-text { display: none; }
  }

  /* Dual-screen / Viewport Segments CSS API support for Foldables */
  @media (vertical-viewport-segments: 2) {
    .viewport.mode-split .sheet-pane { flex: 0 0 calc(env(viewport-segment-height 0 0, 50%) - 6px); }
  }

  /* ---------- Compact Outer Cover Screen / Narrow Phone (<= 619px, e.g. vivo X Fold3 外屏) ---------- */
  @media (max-width: 619px) {
    .appbar { gap: 7px; padding: 8px 10px; padding-top: max(8px, env(safe-area-inset-top)); }
    .brand-text { display: none; }
    .posture-pill { display: none; }
    .logo { width: 34px; height: 34px; font-size: 17px; }
    .song-picker select { padding: 9px 28px 9px 28px; font-size: 13.5px; }
    .song-picker::before { left: 10px; }
    .appbar-actions { gap: 4px; }
    .icon-btn { width: 34px; height: 34px; padding: 0; justify-content: center; }
    .icon-btn .lbl { display: none; }
    .only-mobile { display: inline-flex !important; }

    .toolbar {
      position: fixed; left: 0; right: 0; bottom: 0; flex-direction: column; align-items: stretch; gap: 14px;
      padding: 10px 16px calc(20px + env(safe-area-inset-bottom));
      background: #161b28; border: 1px solid var(--line-2); border-bottom: none; border-radius: 22px 22px 0 0;
      box-shadow: 0 -20px 60px rgba(0,0,0,.6); transform: translateY(105%); transition: transform .28s cubic-bezier(.2,.9,.3,1);
      z-index: 120; max-height: 82dvh; overflow-x: hidden; overflow-y: auto;
    }
    .toolbar.open { transform: none; }
    .sheet-handle { display: block; width: 40px; height: 5px; border-radius: 999px; background: rgba(255,255,255,.18); margin: 0 auto; }
    .sheet-title { display: flex; align-items: center; justify-content: space-between; font-size: 15px; font-weight: 700; }
    .tgroup { flex-direction: column; align-items: stretch; gap: 7px; }
    .tlabel { font-size: 11.5px; }
    .pill-group { display: flex; }
    .pill-group .pill { flex: 1; text-align: center; padding: 10px 6px; }
    .chips { flex-wrap: wrap; }
    .chips .pill { padding: 8px 13px 8px 11px; }
    .meta-badge { margin-left: 0; text-align: center; white-space: normal; }
    .sheet-backdrop { display: block; position: fixed; inset: 0; background: rgba(5,7,12,.55); opacity: 0; pointer-events: none; transition: opacity .2s; z-index: 110; }
    .sheet-backdrop.open { opacity: 1; pointer-events: auto; }

    .sheet-pane { padding: 10px 8px 18px; }
    .coach { padding: 6px 10px; font-size: 11.5px; gap: 8px; }
    .coach-finger { padding: 2px 8px; }

    .dock { padding: 8px 10px; padding-bottom: max(8px, env(safe-area-inset-bottom)); gap: 6px; }
    #timeLabel { min-width: 76px; font-size: 11px; }
    .dock-row { gap: 5px; }
    .transport { gap: 5px; }
    .ctrl { height: 38px; min-width: 38px; padding: 0 9px; }
    .ctrl .lbl { display: none; }
    #loopBtn.on .lbl { display: inline; font-size: 11.5px; }
    #loopBtn.on { padding: 0 8px; }
    .play-btn { width: 46px; height: 46px; padding: 0; justify-content: center; }
    .play-btn .lbl { display: none; }
    .hands { padding: 2px; }
    .hands .pill { padding: 8px 7px; font-size: 12px; }
    .hands .pill .em { display: none; }
    .speed-select { height: 38px; padding: 0 19px 0 8px; font-size: 12.5px; background-position: calc(100% - 11px) 52%, calc(100% - 6px) 52%; }

    .modal-backdrop { align-items: flex-end; padding: 0; }
    .modal-card { max-width: none; border-radius: 22px 22px 0 0; border-bottom: none; max-height: 90dvh; animation: up .26s cubic-bezier(.2,.9,.3,1); }
    .modal-body { padding-bottom: calc(22px + env(safe-area-inset-bottom)); }
    .export-grid { grid-template-columns: 1fr; }
    .row.wrap-m { flex-direction: column; }
  }
  /* ---------- Studio Mode Switcher & Vocal Practice Studio (🎤 声乐练唱) ---------- */
  .studio-switch {
    display: inline-flex; align-items: center; gap: 2px; padding: 3px;
    background: var(--surface); border: 1px solid var(--line-2); border-radius: 11px; flex-shrink: 0;
  }
  .studio-tab {
    height: 31px; padding: 0 11px; border-radius: 8px; font-size: 12.5px; font-weight: 700;
    color: var(--muted); display: inline-flex; align-items: center; gap: 5px;
    transition: .16s; white-space: nowrap;
  }
  .studio-tab:hover { color: var(--text); }
  .studio-tab.on {
    background: linear-gradient(145deg, #f5d08e, #d99a3c); color: var(--gold-ink);
    box-shadow: 0 2px 10px rgba(232,179,90,.28);
  }
  .studio-tab.vocal.on {
    background: linear-gradient(145deg, #f5b999, #cf6239); color: #fffaf5;
    box-shadow: 0 2px 10px rgba(207,98,57,.32);
  }
  .vocal-only { display: none !important; }
  body.mode-vocal .piano-only { display: none !important; }
  body.mode-vocal .vocal-only { display: inline-flex !important; }
  body.mode-vocal #vocalSongPicker { display: block !important; }
  body.mode-vocal #settingsSheet,
  body.mode-vocal #mainViewport,
  body.mode-vocal footer.dock { display: none !important; }
  body.mode-vocal #vocalStudioView { display: flex !important; }

  .vocal-studio {
    flex: 1; display: flex; flex-direction: column; min-height: 0; overflow: hidden;
    background: linear-gradient(180deg, #131722, #0e1118);
  }
  .vocal-bar {
    display: flex; align-items: center; gap: 8px; flex-wrap: nowrap;
    padding: 8px 14px; background: rgba(17,21,31,.82); border-bottom: 1px solid var(--line);
    overflow-x: auto; scrollbar-width: none; flex-shrink: 0;
  }
  .vocal-bar::-webkit-scrollbar { display: none; }
  .vctrl {
    height: 34px; padding: 0 11px; border-radius: 10px;
    background: var(--surface); border: 1px solid var(--line-2);
    font-size: 12.5px; font-weight: 700; color: var(--text-2);
    display: inline-flex; align-items: center; gap: 5px; white-space: nowrap; flex-shrink: 0;
    transition: .15s;
  }
  .vctrl:hover { border-color: rgba(232,179,90,.55); color: var(--text); }
  .vctrl.on { background: rgba(207,98,57,.22); border-color: rgba(235,126,84,.65); color: #ffd4c2; }
  .vctrl.tuner-on { background: rgba(79,209,197,.18); border-color: rgba(79,209,197,.62); color: #a7f3ec; }
  .vctrl.danger { color: #fca5a5; border-color: rgba(248,113,113,.35); }
  .vselect {
    height: 34px; padding: 0 24px 0 10px; border-radius: 10px;
    background-color: var(--surface); border: 1px solid var(--line-2);
    font-size: 12.5px; font-weight: 700; color: var(--text-2); outline: none; flex-shrink: 0;
    appearance: none; -webkit-appearance: none; cursor: pointer;
    background-image: linear-gradient(45deg, transparent 50%, var(--muted) 50%), linear-gradient(135deg, var(--muted) 50%, transparent 50%);
    background-position: calc(100% - 13px) 52%, calc(100% - 8px) 52%;
    background-size: 5px 5px; background-repeat: no-repeat;
  }
  .vselect option { background: #161b27; color: var(--text); }
  .vocal-status-pill {
    margin-left: auto; flex-shrink: 0; max-width: 340px;
    padding: 5px 12px; border-radius: 999px; font-size: 12px; font-weight: 600;
    color: var(--gold-2); background: rgba(232,179,90,.10); border: 1px solid rgba(232,179,90,.28);
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }

  /* Real-time Vocal Pitch Monitor / Tuner Drawer */
  .vocal-tuner {
    display: none; padding: 10px 16px; gap: 14px; align-items: center; flex-wrap: wrap;
    background: linear-gradient(135deg, rgba(20,28,42,.96), rgba(13,18,28,.98));
    border-bottom: 1px solid rgba(79,209,197,.28); flex-shrink: 0;
  }
  .vocal-tuner.open { display: flex; }
  .vt-readout {
    display: flex; align-items: center; gap: 12px; min-width: 220px; flex-shrink: 0;
  }
  .vt-deg {
    min-width: 66px; height: 56px; border-radius: 14px; padding: 4px 10px;
    background: rgba(255,255,255,.04); border: 1px solid var(--line-2);
    display: flex; flex-direction: column; align-items: center; justify-content: center;
  }
  .vt-deg b { font-size: 22px; line-height: 1.05; color: var(--rh); font-variant-numeric: tabular-nums; }
  .vt-deg span { font-size: 11px; color: var(--text-2); font-weight: 700; margin-top: 2px; }
  .vt-meta b { display: block; font-size: 14px; color: var(--text); }
  .vt-meta small { display: block; font-size: 11.5px; color: var(--muted); margin-top: 2px; font-variant-numeric: tabular-nums; }
  .vt-meter-wrap { flex: 1; min-width: 210px; max-width: 340px; }
  .vt-meter-head { display: flex; justify-content: space-between; font-size: 11px; color: var(--muted); margin-bottom: 5px; }
  .vt-meter-track {
    position: relative; height: 12px; border-radius: 999px;
    background: linear-gradient(90deg, rgba(207,98,57,.38), rgba(232,179,90,.28) 32%, rgba(79,209,197,.42) 50%, rgba(232,179,90,.28) 68%, rgba(207,98,57,.38));
    border: 1px solid var(--line-2); overflow: hidden;
  }
  .vt-meter-center { position: absolute; left: 50%; top: 0; bottom: 0; width: 2px; background: rgba(255,255,255,.55); transform: translateX(-50%); }
  .vt-meter-needle {
    position: absolute; left: 50%; top: -1px; bottom: -1px; width: 10px; border-radius: 999px;
    background: #fff; box-shadow: 0 0 10px rgba(79,209,197,.8); transform: translateX(-50%);
    transition: left .06s linear;
  }
  .vt-canvas-wrap {
    flex: 1.3; min-width: 220px; height: 58px; border-radius: 10px;
    background: rgba(5,8,14,.72); border: 1px solid var(--line-2); overflow: hidden; position: relative;
  }
  #vocalPitchCanvas { width: 100%; height: 100%; display: block; }
  .vt-target-tag {
    position: absolute; right: 7px; top: 4px; font-size: 10.5px; font-weight: 700;
    color: var(--gold-2); background: rgba(13,16,23,.75); padding: 1px 7px; border-radius: 999px;
    border: 1px solid rgba(232,179,90,.35); pointer-events: none;
  }

  /* Scrollable Warm Paper Vocal Sheet */
  .vocal-scroll { flex: 1; overflow-y: auto; padding: 16px 14px 44px; min-height: 0; }
  .vocal-paper {
    max-width: 1040px; margin: 0 auto; background: #fbf8f1; color: #201c18;
    border-radius: 14px; padding: 20px 22px 26px;
    box-shadow: 0 18px 50px rgba(0,0,0,.42), inset 0 1px 0 rgba(255,255,255,.8);
  }
  .vocal-hero {
    display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; flex-wrap: wrap;
    padding-bottom: 14px; border-bottom: 1.5px solid #e6ddd0;
  }
  .vocal-tag-line { font-size: 12px; font-weight: 700; color: #8c6e4b; letter-spacing: .8px; margin-bottom: 4px; }
  .vocal-hero h1 { font-family: var(--serif); font-size: 27px; font-weight: 800; color: #1b1713; letter-spacing: .5px; display: flex; align-items: baseline; gap: 10px; flex-wrap: wrap; }
  .vocal-key-badge {
    font-family: var(--font); font-size: 13.5px; font-weight: 800; font-style: normal;
    color: #9b3d1e; background: #f8e6dc; border: 1px solid #ecc6b3;
    padding: 3px 10px; border-radius: 999px;
  }
  .vocal-note-text { font-size: 13.5px; color: #5b5248; line-height: 1.6; margin-top: 7px; max-width: 680px; }
  .vocal-hero-meta { display: flex; flex-direction: column; align-items: flex-end; gap: 6px; }
  .vocal-audio-chip {
    display: inline-flex; align-items: center; gap: 6px; font-size: 12px; font-weight: 700;
    padding: 5px 11px; border-radius: 999px; background: #efe9dd; color: #5c5145; border: 1px solid #dfd5c5;
  }
  .vocal-audio-chip.ready { background: #e3f5f1; color: #116258; border-color: #b7e3da; }
  .vocal-legend { display: flex; flex-wrap: wrap; gap: 10px; font-size: 11.5px; color: #7a7064; margin-top: 6px; }
  .vocal-legend span b { color: #b94a24; }

  .vocal-sec-nav {
    display: flex; align-items: center; gap: 6px; overflow-x: auto; scrollbar-width: none;
    padding: 10px 0 8px; margin-top: 4px; position: sticky; top: -16px; z-index: 12;
    background: linear-gradient(180deg, #fbf8f1 82%, rgba(251,248,241,0));
  }
  .vocal-sec-nav::-webkit-scrollbar { display: none; }
  .vsec-pill {
    padding: 5px 11px; border-radius: 999px; font-size: 12px; font-weight: 700;
    color: #6b5e50; background: #f2ece0; border: 1px solid #e1d7c6;
    white-space: nowrap; flex-shrink: 0; transition: .15s;
  }
  .vsec-pill:hover { background: #eadfce; color: #1b1713; border-color: #c9b598; }
  .vsec-pill.review-pill { background: #fae8df; color: #9f3e1e; border-color: #e9c2ae; }

  .vocal-section { margin-top: 16px; }
  .vocal-sec-head {
    display: flex; align-items: center; gap: 10px; margin: 0 0 8px;
    font-size: 13.5px; font-weight: 800; color: #7a5228; letter-spacing: .5px;
  }
  .vocal-sec-head::after { content: ""; flex: 1; height: 1px; background: #e6ddd0; }
  .vocal-sec-head .vsec-key {
    font-size: 11px; font-weight: 700; color: #a13f1f; background: #f9e6dc;
    padding: 2px 8px; border-radius: 999px; border: 1px solid #ecc6b3;
  }

  .vrow {
    display: grid; grid-template-columns: 74px minmax(0, 1fr) auto; gap: 10px; align-items: center;
    padding: 10px 12px; margin-bottom: 8px; border-radius: 12px;
    background: #fffdf8; border: 1px solid #e9e0d2;
    transition: border-color .16s, box-shadow .16s, background .16s;
  }
  .vrow.vplaying {
    background: #fff9ef; border-color: #d97748;
    box-shadow: 0 4px 18px rgba(217,119,72,.16);
  }
  .vwhen { display: flex; flex-direction: column; gap: 2px; color: #877b6d; font-variant-numeric: tabular-nums; }
  .vwhen strong { font-size: 14px; color: #3a3128; font-weight: 800; }
  .vwhen time { font-size: 11px; color: #8c8072; }
  .vrow-tag {
    display: inline-block; width: fit-content; margin-top: 2px;
    font-size: 10px; font-weight: 700; padding: 1px 6px; border-radius: 999px;
    background: #f1e9dc; color: #7b6245;
  }
  .vrow-tag.breath { background: #e1f4f0; color: #0f685d; }
  .vrow-tag.mod { background: #fbe4d8; color: #a33e1c; }

  .vstrip {
    display: flex; flex-wrap: wrap; gap: 4px 3px; align-items: stretch;
  }
  .vcell {
    min-width: 40px; padding: 5px 5px 6px; border-radius: 9px;
    border: 1px solid transparent; background: transparent;
    display: flex; flex-direction: column; align-items: center; justify-content: flex-start; gap: 1px;
    color: #201c18; transition: background .12s, border-color .12s, transform .1s;
    position: relative;
  }
  .vcell.has-jy { min-width: 50px; }
  .vcell:hover { background: #f6efe2; border-color: #e4d6c0; }
  .vcell:active { transform: scale(.95); }
  .vcell.vactive {
    background: #f9e3d5 !important; border-color: #d46238 !important;
    box-shadow: 0 2px 10px rgba(212,98,56,.22);
  }
  .vcell.vchanged .vhan { color: #b8421b; }
  .vcell.vchanged .vnums { color: #b8421b; }
  .vcell.vapprox::after {
    content: "~"; position: absolute; right: 3px; top: 1px;
    font-size: 10px; font-weight: 700; color: #b79c7e;
  }
  .vnums {
    display: inline-flex; align-items: center; justify-content: center; gap: 3px;
    min-height: 28px; font-size: 15.5px; font-weight: 800; color: #2b241d;
    font-variant-numeric: tabular-nums; line-height: 1;
  }
  .vnum { position: relative; display: inline-flex; align-items: center; justify-content: center; padding: 6px 1px; }
  .vnum.up::before {
    content: attr(data-dots); position: absolute; top: -3px; left: 50%; transform: translateX(-50%);
    font-size: 9px; line-height: 1; letter-spacing: -1px; color: currentColor;
  }
  .vnum.dn::after {
    content: attr(data-dots); position: absolute; bottom: -3px; left: 50%; transform: translateX(-50%);
    font-size: 9px; line-height: 1; letter-spacing: -1px; color: currentColor;
  }
  .vsol { font-size: 10.5px; font-weight: 600; color: #8c7b67; line-height: 1.15; letter-spacing: .1px; }
  .vhan { font-family: var(--serif); font-size: 19px; font-weight: 700; color: #1a1612; line-height: 1.25; margin-top: 1px; }
  .vjy { font-size: 10.5px; font-weight: 600; color: #2d6f67; line-height: 1.2; margin-top: 1px; font-family: ui-monospace, SFMono-Regular, monospace; }
  .vold {
    font-size: 11px; color: #b5a694; min-height: 18px; display: inline-flex; align-items: center; gap: 2px;
    margin-top: 1px; border-top: 1px dashed #ebe2d3; padding-top: 2px; width: 100%; justify-content: center;
  }
  .vcell.vchanged .vold { color: #c4542b; font-weight: 700; }
  .vold .vnum { padding: 4px 1px; font-size: 11.5px; }
  .vold .vnum.up::before { top: -3px; font-size: 7px; }
  .vold .vnum.dn::after { bottom: -3px; font-size: 7px; }

  .vactions { display: flex; flex-direction: column; gap: 5px; flex-shrink: 0; }
  .vbtn {
    height: 29px; min-width: 62px; padding: 0 10px; border-radius: 8px;
    font-size: 12px; font-weight: 700; display: inline-flex; align-items: center; justify-content: center; gap: 4px;
    background: #f3ece0; color: #473d33; border: 1px solid #dfd3c0; transition: .14s; white-space: nowrap;
  }
  .vbtn:hover { background: #eadfce; border-color: #cbb89b; color: #1a1612; }
  .vbtn.primary { background: #fbe8dd; color: #9c3b1b; border-color: #e8beaa; }
  .vbtn.primary:hover { background: #f7d9c8; }
  .vbtn.class-btn { background: #e3f4f0; color: #0e655b; border-color: #b4dfd6; }
  .vbtn.class-btn:hover { background: #d0ede6; }
  .vbtn.active { background: #c8542a !important; color: #fff !important; border-color: #c8542a !important; }

  .vcue-bar {
    grid-column: 1 / -1; margin-top: 2px; padding: 6px 10px; border-radius: 8px;
    background: #f7f1e5; border-left: 3px solid #d49043;
    font-size: 12px; color: #5b4d3f; line-height: 1.5;
    display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap;
  }
  .vcue-breath {
    font-size: 11px; font-weight: 700; color: #0e685e; background: #e1f4f0;
    padding: 1px 8px; border-radius: 999px; white-space: nowrap;
  }

  /* Teacher Classroom Reviews Drawer */
  .vocal-reviews { margin-top: 24px; padding-top: 16px; border-top: 1.5px solid #e6ddd0; }
  .vrev-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 10px; margin-top: 10px; }
  .vrev-card {
    padding: 13px 14px; border-radius: 12px; background: #fffdf8; border: 1px solid #e6dbc8;
    display: flex; flex-direction: column; justify-content: space-between; gap: 10px;
  }
  .vrev-card h3 { font-size: 14.5px; color: #241d16; font-weight: 800; }
  .vrev-card p { font-size: 12.5px; color: #63584c; line-height: 1.6; margin-top: 4px; }
  .vrev-foot { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
  .vrev-time { font-size: 11.5px; color: #8c7f70; font-variant-numeric: tabular-nums; }

  @media (max-width: 720px) {
    .vocal-paper { padding: 14px 12px 20px; border-radius: 10px; }
    .vocal-hero h1 { font-size: 22px; }
    .vocal-hero-meta { align-items: flex-start; }
    .vrow { grid-template-columns: 1fr; gap: 8px; padding: 10px; }
    .vwhen { flex-direction: row; align-items: center; gap: 8px; }
    .vactions { flex-direction: row; flex-wrap: wrap; }
    .vbtn { flex: 1; min-width: 70px; height: 32px; }
    .vcell { min-width: 38px; padding: 4px 3px 5px; }
    .vcell.has-jy { min-width: 46px; }
    .vhan { font-size: 18px; }
  }
  @media (max-width: 619px) {
    .studio-tab { padding: 0 8px; font-size: 12px; height: 29px; }
    .studio-tab .st-txt { display: none; }
    .vocal-scroll { padding: 10px 8px 26px; }
    .vocal-bar { padding: 7px 10px; gap: 6px; }
    .vocal-status-pill { display: none; }
    .vt-canvas-wrap { min-width: 100%; height: 50px; }
    .vstrip { gap: 3px 2px; }
    .vcell { min-width: 34px; padding: 4px 2px 5px; }
    .vcell.has-jy { min-width: 44px; }
    .vhan { font-size: 17px; }
    .vnums { font-size: 14.5px; min-height: 25px; }
  }

  @media print {
    .appbar, .toolbar, .split-divider, .waterfall-pane, .dock, .modal-backdrop, .sheet-backdrop,
    .vocal-bar, .vocal-tuner, .vocal-sec-nav, .vactions, .vocal-audio-chip { display: none !important; }
    body, .viewport, .sheet-pane, .vocal-studio, .vocal-scroll { height: auto !important; flex: none !important; overflow: visible !important; background: #fff !important; }
    #svgScoreContainer, .vocal-paper { box-shadow: none; border-radius: 0; max-width: none; padding: 0 !important; }
    .vrow { break-inside: avoid; page-break-inside: avoid; border-color: #ddd; }
  }
</style>
</head>
<body>

<header class="appbar">
  <div class="brand">
    <div class="logo">琴</div>
    <div class="brand-text"><b>琴谱工坊</b><small>Piano &amp; Vocal Studio</small></div>
  </div>
  <div class="studio-switch" role="tablist" aria-label="练习模式切换">
    <button class="studio-tab on" id="tabStudioPiano" onclick="switchStudioMode('piano')" title="钢琴双轨谱与瀑布流跟弹">🎹<span class="st-txt"> 钢琴</span></button>
    <button class="studio-tab vocal" id="tabStudioVocal" onclick="switchStudioMode('vocal')" title="声乐简谱 · 唱名 · 粤拼 · 实时音准仪">🎤<span class="st-txt"> 声乐</span></button>
  </div>
  <div class="song-picker piano-only" id="pianoSongPicker"><select id="songSelect" onchange="loadSelectedSong()"></select></div>
  <div class="song-picker vocal-only" id="vocalSongPicker" style="display:none;"><select id="vocalSongSelect" onchange="loadSelectedVocalSong()"></select></div>
  <span class="posture-pill piano-only" id="foldPostureBadge" title="折叠屏形态自适应">📖 大屏自适应</span>
  <div class="appbar-actions">
    <button class="icon-btn piano-only" onclick="openScoreHubModal()" title="在线现成琴谱库（POP909华语精编 · 古典双轨 · ABC民谣）"><span class="ico">🎼</span><span class="lbl">在线搜谱</span></button>
    <button class="icon-btn piano-only" onclick="openOnlineModal()" title="在线选歌下载 · 同步歌词下载"><span class="ico">🌐</span><span class="lbl">选歌 · 歌词</span></button>
    <button class="icon-btn vocal-only" onclick="document.getElementById('vocalHtmlImportInput').click()" title="导入声乐谱 (.html / .vocalscore.json)"><span class="ico">📄</span><span class="lbl">导入声乐谱</span></button>
    <button class="icon-btn" onclick="openImportModal()" title="曲库 · 局域网同步 · 导入"><span class="ico">📚</span><span class="lbl">曲库 · 同步</span></button>
    <button class="icon-btn piano-only" onclick="openModal('uploadModal')" title="音频转谱"><span class="ico">🎙️</span><span class="lbl">音频转谱</span></button>
    <button class="icon-btn primary" onclick="openExportModal()" title="安装 APP · 导出"><span class="ico">⤓</span><span class="lbl">APP · 导出</span></button>
    <button class="icon-btn only-mobile piano-only" onclick="openSettings()" title="谱面设置"><span class="ico">⚙️</span></button>
  </div>
</header>

<div class="sheet-backdrop" id="settingsBackdrop" onclick="closeSettings()"></div>
<nav class="toolbar" id="settingsSheet">
  <div class="sheet-handle"></div>
  <div class="sheet-title"><span>谱面与折叠屏设置</span><button class="close-x" onclick="closeSettings()">✕</button></div>
  <div class="tgroup">
    <span class="tlabel">难度</span>
    <div class="pill-group gold">
      <div class="pill" id="diff_easy" onclick="setDifficulty('easy')">初学简单版</div>
      <div class="pill on" id="diff_original" onclick="setDifficulty('original')">进阶原版</div>
    </div>
  </div>
  <div class="tgroup">
    <span class="tlabel">调性</span>
    <div class="pill-group">
      <div class="pill on" id="key_orig_key" onclick="setKeyMode('orig_key')">原调</div>
      <div class="pill" id="key_c_major" onclick="setKeyMode('c_major')">1=C 全白键</div>
    </div>
  </div>
  <div class="tgroup">
    <span class="tlabel">布局</span>
    <div class="pill-group">
      <div class="pill on" id="view_split" onclick="setViewMode('split')" title="上下分屏（适合谱架/悬停模式）">⬒ 上谱下琴</div>
      <div class="pill" id="view_book" onclick="setViewMode('book')" title="左右双页对开（适合折叠屏展开避开竖折痕）">◫ 左谱右琴</div>
      <div class="pill" id="view_sheet" onclick="setViewMode('sheet')">只看谱</div>
      <div class="pill" id="view_waterfall" onclick="setViewMode('waterfall')">只看瀑布流</div>
    </div>
  </div>
  <div class="tgroup">
    <span class="tlabel">每行</span>
    <div class="pill-group">
      <div class="pill on" id="bars_0" onclick="setBarsPerRow(0)">自动</div>
      <div class="pill" id="bars_2" onclick="setBarsPerRow(2)">2小节(大字)</div>
      <div class="pill" id="bars_3" onclick="setBarsPerRow(3)">3小节</div>
      <div class="pill" id="bars_4" onclick="setBarsPerRow(4)">4小节</div>
    </div>
  </div>
  <div class="tgroup">
    <span class="tlabel">显示</span>
    <div class="chips">
      <div class="pill on" id="tog_jianpu" onclick="toggleOpt('jianpu')">简谱</div>
      <div class="pill on" id="tog_lyrics" onclick="toggleOpt('lyrics')">歌词</div>
      <div class="pill on" id="tog_finger" onclick="toggleOpt('finger')">指法</div>
      <div class="pill on" id="tog_chords" onclick="toggleOpt('chords')">和弦</div>
      <div class="pill on" id="tog_names" onclick="toggleOpt('names')">音名</div>
      <div class="pill on" id="tog_pedal" onclick="toggleOpt('pedal')" title="延音踏板共鸣与音乐厅混响">踏板</div>
    </div>
  </div>
  <div id="scoreMetaBadge" class="meta-badge">加载中…</div>
</nav>

<main class="viewport mode-split" id="mainViewport">
  <section class="sheet-pane" id="sheetPane">
    <div id="sectionNavBar" class="section-nav" style="display:none;"></div>
    <div id="svgScoreContainer"></div>
  </section>
  <div class="split-divider" id="splitDivider" title="拖动调节谱面与键盘比例 · 双击居中对齐折痕"></div>
  <section class="waterfall-pane" id="waterfallPane">
    <div class="coach" id="liveCoachBar">
      <div class="coach-lyric" id="liveLyricText">🎤 点击播放，或轻点谱面任意小节开始跟弹</div>
      <div class="coach-finger" id="liveFingerText">🖐 1拇 · 2食 · 3中 · 4无名 · 5小</div>
    </div>
    <div class="wf-stage"><canvas id="wfCanvas"></canvas></div>
  </section>
</main>

<audio id="origTrackAudio" preload="none" style="display:none;"></audio>
<footer class="dock">
  <div class="dock-progress">
    <span id="timeLabel">00:00 / 00:00</span>
    <input type="range" id="seekSlider" min="0" max="100" value="0" step="0.1" oninput="onSliderSeek(this.value)">
  </div>
  <div class="dock-row">
    <div class="transport">
      <button class="ctrl" onclick="seekTo(0)" title="回到开头"><span class="ico">⏮</span></button>
      <button class="play-btn" id="playBtn" onclick="togglePlay()"><span id="playIco">▶</span><span class="lbl" id="playLbl">播放跟弹</span></button>
      <button class="ctrl" id="metroBtn" onclick="toggleMetronome()" title="节拍器"><span class="ico">⏱</span><span class="lbl" id="metroLbl">节拍器</span></button>
      <button class="ctrl" id="loopBtn" onclick="cycleAbLoop()" title="分段循环（全曲 / 当前段落 / 4小节）"><span class="ico">↻</span><span class="lbl" id="loopLbl">全曲</span></button>
    </div>
    <div class="dock-spacer"></div>
    <select id="audioMixSelect" class="speed-select" onchange="setAudioMixMode(this.value)" title="音源切换（纯三角钢琴 / 钢琴+原曲混音 / 纯原曲）" style="display:none;">
      <option value="piano" selected>🎹 纯钢琴</option>
      <option value="mix">🎶 琴+原曲</option>
      <option value="orig">🎧 仅原曲</option>
    </select>
    <div class="pill-group hands">
      <div class="pill on" id="hand_both" onclick="setHandMode('both')"><span class="em">🙌 </span>双手</div>
      <div class="pill" id="hand_rh" onclick="setHandMode('rh')"><span class="em">🤚 </span>右手</div>
      <div class="pill" id="hand_lh" onclick="setHandMode('lh')"><span class="em">✋ </span>左手</div>
    </div>
    <select id="speedSelect" class="speed-select" onchange="setSpeed(this.value)" title="练习速度">
      <option value="0.5">0.5×</option>
      <option value="0.75">0.75×</option>
      <option value="1.0" selected>1.0×</option>
      <option value="1.25">1.25×</option>
    </select>
  </div>
</footer>

<!-- Dedicated Vocal Training Studio (🎤 声乐练唱) -->
<main id="vocalStudioView" class="vocal-studio" style="display:none;">
  <audio id="vocalOrigAudio" preload="none" style="display:none;"></audio>
  <audio id="vocalClipAudio" preload="none" style="display:none;"></audio>
  <input type="file" id="vocalFlacPickInput" accept="audio/*,.flac,.mp3,.wav,.m4a,.ogg" style="display:none;" onchange="onVocalOrigFilePicked(this)">
  <input type="file" id="vocalHtmlImportInput" accept=".html,.htm,.json,.vocalscore.json" style="display:none;" onchange="onVocalHtmlFileImported(this)">

  <div class="vocal-bar">
    <select id="vocalSpeedSelect" class="vselect" onchange="onVocalSpeedOrOctaveChange()" title="练唱速度">
      <option value="0.65">0.65× 慢练</option>
      <option value="0.75">0.75× 跟唱</option>
      <option value="0.85">0.85× 稍慢</option>
      <option value="1" selected>1.0× 原速</option>
    </select>
    <select id="vocalOctaveSelect" class="vselect" onchange="onVocalSpeedOrOctaveChange()" title="听谱基准音区">
      <option value="0" selected>原音区 (人声)</option>
      <option value="12">高八度 (钢琴对照)</option>
    </select>
    <button class="vctrl" id="vocalLoopBtn" onclick="toggleVocalLoop()" title="单句循环跟唱">↻ 循环关</button>
    <button class="vctrl danger" onclick="stopVocalPlayback()" title="停止当前播放">■ 停止</button>
    <button class="vctrl" id="vocalTunerToggleBtn" onclick="toggleVocalTuner()" title="开启麦克风实时音高与音准监测">🎙️ 音准仪</button>
    <button class="vctrl" id="vocalPickAudioBtn" onclick="document.getElementById('vocalFlacPickInput').click()" title="载入本地原唱音频 (FLAC/MP3)">🔊 选原曲</button>
    <button class="vctrl" id="vocalJumpPianoBtn" onclick="jumpFromVocalToPiano()" style="display:none;" title="切回同一首歌的钢琴伴奏谱">🎹 弹这首</button>
    <button class="vctrl" onclick="printVocalSheet()" title="打印或导出声乐简谱 PDF">🖨️ 打印PDF</button>
    <span class="vocal-status-pill" id="vocalStatusPill">点击任意汉字听单音，或点句尾「听谱 / 原唱」开始练唱</span>
  </div>

  <!-- Collapsible Live Microphone Pitch Monitor -->
  <section id="vocalTunerPanel" class="vocal-tuner" aria-label="实时麦克风音准仪">
    <div class="vt-readout">
      <div class="vt-deg">
        <b id="vtJianpuText">--</b>
        <span id="vtSolfegeText">待发声</span>
      </div>
      <div class="vt-meta">
        <b id="vtNoteNameText">麦克风待命</b>
        <small id="vtFreqText">按首调对照当前歌曲 · 支持 USB 麦/耳返</small>
      </div>
    </div>
    <div class="vt-meter-wrap">
      <div class="vt-meter-head">
        <span>偏低 -50¢</span>
        <strong id="vtVerdictText" style="color:var(--rh);">等待发声…</strong>
        <span>+50¢ 偏高</span>
      </div>
      <div class="vt-meter-track">
        <div class="vt-meter-center"></div>
        <div class="vt-meter-needle" id="vtNeedle" style="left:50%;"></div>
      </div>
    </div>
    <div class="vt-canvas-wrap">
      <canvas id="vocalPitchCanvas"></canvas>
      <span class="vt-target-tag" id="vtTargetTag">点谱中任意字可锁定目标音</span>
    </div>
  </section>

  <div class="vocal-scroll" id="vocalSheetScroll">
    <div class="vocal-paper" id="vocalPaperRoot">
      <div class="vocal-hero" id="vocalHeroCard"></div>
      <div class="vocal-sec-nav" id="vocalSecNav"></div>
      <div id="vocalRowsRoot"></div>
      <div id="vocalReviewsRoot" class="vocal-reviews" style="display:none;"></div>
    </div>
  </div>
</main>

<!-- Online Ready-Made Piano Score Hub (POP909 + Classical Dual-Track + ABC Folk) -->
<div class="modal-backdrop" id="scoreHubModal" onclick="if(event.target===this)closeModal('scoreHubModal')">
  <div class="modal-card" style="max-width:670px;">
    <div class="modal-head">
      <div class="mh-ico">🎼</div>
      <div><h3>在线现成琴谱库 · 一键导入跟弹</h3><p>POP909 华语流行三轨精编 (909首) · 古典钢琴双轨原谱 (337首) · 世界民谣 ABC 谱库</p></div>
      <button class="close-x" onclick="closeModal('scoreHubModal')">✕</button>
    </div>
    <div class="modal-body">
      <div class="panel hl">
        <div class="row">
          <input type="text" id="scoreHubSearchInput" class="input" placeholder="搜歌名、歌手、作曲家或曲名，如：周杰伦 / 十年 / 致爱丽丝 / 肖邦 / Greensleeves" oninput="onScoreHubQueryInput()" onkeydown="if(event.key==='Enter')runScoreHubSearch()">
          <button class="btn gold" id="scoreHubSearchBtn" onclick="runScoreHubSearch()">🔍 搜谱</button>
        </div>
        <div class="pill-group" style="margin-top:10px; display:inline-flex; flex-wrap:wrap;">
          <div class="pill on" id="hubcat_all" onclick="setScoreHubCategory('all')">🔥 全部精选</div>
          <div class="pill" id="hubcat_pop909" onclick="setScoreHubCategory('pop909')">🎤 华语流行精编 (909首)</div>
          <div class="pill" id="hubcat_classical" onclick="setScoreHubCategory('classical')">🎻 古典钢琴名曲 (337首)</div>
          <div class="pill" id="hubcat_abc" onclick="setScoreHubCategory('abc')">🍀 世界民谣/ABC谱</div>
        </div>
        <div class="hot-chips">
          <span class="hot-chip" onclick="quickScoreHubSearch('周杰伦', 'pop909')">🎤 周杰伦 (23首)</span>
          <span class="hot-chip" onclick="quickScoreHubSearch('陈奕迅', 'pop909')">🎤 陈奕迅 · 十年/爱情转移</span>
          <span class="hot-chip" onclick="quickScoreHubSearch('林俊杰', 'pop909')">🎤 林俊杰 (16首)</span>
          <span class="hot-chip" onclick="quickScoreHubSearch('邓丽君', 'pop909')">🎤 邓丽君 (15首)</span>
          <span class="hot-chip" onclick="quickScoreHubSearch('王菲', 'pop909')">🎤 王菲 · 我愿意/匆匆那年</span>
          <span class="hot-chip" onclick="quickScoreHubSearch('致爱丽丝', 'classical')">🎻 致爱丽丝</span>
          <span class="hot-chip" onclick="quickScoreHubSearch('肖邦', 'classical')">🎻 肖邦夜曲/圆舞曲</span>
          <span class="hot-chip" onclick="quickScoreHubSearch('月光', 'classical')">🎻 贝多芬/德彪西·月光</span>
          <span class="hot-chip" onclick="quickScoreHubSearch('莫扎特', 'classical')">🎻 土耳其进行曲</span>
          <span class="hot-chip" onclick="quickScoreHubSearch('卡农', 'abc')">🍀 D大调卡农/绿袖子</span>
        </div>
      </div>

      <div class="panel">
        <div class="lib-head">
          <div class="panel-title">🎶 搜谱结果 <span class="tag full" id="scoreHubCountTag">双难度 + 自动指法 + 1=C转调</span></div>
        </div>
        <div class="panel-desc">华语流行谱由专业乐手按录音室原曲人工编配（含前奏/间奏轨、真实左手钢琴伴奏轨与斜杠和弦，导入时<b>自动联网配齐整首 LRC 同步歌词</b>）；古典与 ABC 谱保留整首完整双轨织体。</div>
        <div id="scoreHubResultsContainer" class="online-list" style="max-height:330px;"></div>
      </div>

      <div class="panel">
        <div class="panel-title">🔗 粘贴任意网页谱面文件直链导入 <span class="tag">支持 .mid / .mxl / .musicxml / .abc</span></div>
        <div class="panel-desc">在其他公开网站（如 GitHub、MuseScore 开源集、Mutopia、ABC 谱站等）复制现成谱面文件链接后粘贴到此处，即可一键解析整首全曲：</div>
        <div class="row" style="margin-top:9px;">
          <input type="text" id="directScoreUrlInput" class="input" placeholder="粘贴 .mid / .midi / .mxl / .musicxml / .xml / .abc 公开直链 URL…">
          <button class="btn teal" id="directScoreUrlBtn" onclick="importDirectScoreUrl()">📥 导入谱面</button>
        </div>
      </div>
    </div>
  </div>
</div>

<!-- Library & score import -->
<div class="modal-backdrop" id="importModal" onclick="if(event.target===this)closeModal('importModal')">
  <div class="modal-card">
    <div class="modal-head">
      <div class="mh-ico">📚</div>
      <div><h3>曲库与整首谱面无损导入</h3><p>支持 .mid / .mxl (MuseScore压缩谱) / .musicxml / .abc / .pianoscore.json</p></div>
      <button class="close-x" onclick="closeModal('importModal')">✕</button>
    </div>
    <div class="modal-body">
      <div class="panel hl">
        <div class="lib-head">
          <div class="panel-title">从本地文件无损导入整首谱面 <span class="tag full">离线全曲可用</span></div>
          <button class="btn gold" style="height:30px; font-size:12px;" onclick="closeModal('importModal');openScoreHubModal()">🎼 去在线谱库搜现成谱</button>
        </div>
        <div class="panel-desc">支持你在任何琴谱网站下载的整首 <code>.mxl</code>（MuseScore 压缩包）、<code>.musicxml</code> / <code>.xml</code>、双轨 <code>.mid</code> / <code>.midi</code>、<code>.abc</code> 简谱/字母谱及 <code>.pianoscore.json</code>，完整保留整首双轨伴奏并自动生成 1=C 白键版与人体工学指法。</div>
        <label class="dropzone">
          <div class="dz-ico">📄</div>
          <div><b>点击选择现成谱面文件（整首无损解析）</b><small>MXL · MusicXML · MIDI · ABC · PianoScore JSON</small></div>
          <input type="file" id="scoreFileInput" accept=".mxl,.musicxml,.xml,.mid,.midi,.abc,.json" onchange="handleScoreFileImport(this)">
        </label>
      </div>
      <div class="panel">
        <div class="lib-head">
          <div class="panel-title">📡 局域网设备发现 <span class="tag" id="lanScanStatusTag">免输入 IP</span></div>
          <button class="btn teal" id="lanScanBtn" style="height:32px; font-size:12px;" onclick="startLanDeviceDiscovery()">🔍 搜索电脑</button>
        </div>
        <div class="panel-desc">手机与电脑连接同一 Wi-Fi 或手机热点时，自动搜索局域网内运行琴谱工坊的电脑，点击即可同步全部新曲谱。</div>
        <div id="lanDevicesContainer" class="lan-list">
          <div class="lan-empty">点击右上角「搜索电脑」或打开此窗口将自动扫描同一局域网设备…</div>
        </div>
        <details class="manual-lan">
          <summary>跨网段 / 未搜到设备？手动指定地址</summary>
          <div class="row" style="margin-top:8px;">
            <input type="text" id="lanSyncHost" value="" placeholder="例如 http://192.168.1.10:5080" class="input">
            <button class="btn" onclick="syncFromPcLan()">连接同步</button>
          </div>
        </details>
      </div>
      <div class="panel">
        <div class="panel-title">为当前曲目设置歌词</div>
        <div class="row" style="margin-top:10px;">
          <input type="text" id="customLyricInput" placeholder="粘贴歌词，按字自动对齐到右手旋律" class="input">
          <button class="btn gold" onclick="applyCustomLyricsToCurrentSong()">应用</button>
        </div>
      </div>
      <div class="panel">
        <div class="lib-head">
          <div class="panel-title">我的曲库 · <span id="libCountLabel">0</span> 首</div>
          <button class="btn" style="height:32px; font-size:12px;" onclick="exportCurrentScoreBundle()">备份当前曲目</button>
        </div>
        <div id="libraryListContainer" class="lib-list"></div>
      </div>
    </div>
  </div>
</div>

<!-- Install & export -->
<div class="modal-backdrop" id="exportModal" onclick="if(event.target===this)closeModal('exportModal')">
  <div class="modal-card">
    <div class="modal-head">
      <div class="mh-ico">⤓</div>
      <div><h3>安装 APP 与导出琴谱</h3><p>离线练琴 · 多格式导出</p></div>
      <button class="close-x" onclick="closeModal('exportModal')">✕</button>
    </div>
    <div class="modal-body">
      <div class="panel hl" id="apkDownloadBanner">
        <div class="panel-title">安卓 APP · 外出离线练琴</div>
        <div class="panel-desc">安装后无需网络和电脑即可看谱、跟弹、离线音频转谱，并可随时导入新谱面。</div>
        <div class="row wrap-m" style="margin-top:12px; flex-wrap:wrap;">
          <a class="btn gold" id="dl_apk_btn" href="/download_apk" download="PianoScore_Studio_v2.0.apk">🤖 下载 Android APK</a>
          <a class="btn" id="dl_offline_app" href="/offline_app" download="PianoScore_琴谱工坊_离线手机APP.html" onclick="return downloadSelfIfOffline(event)">🌐 离线单文件 HTML</a>
          <button class="btn" onclick="triggerNativeOrWebPrint()">🖨 打印 / 存为 PDF</button>
        </div>
      </div>
      <div class="panel" id="qrSection">
        <div class="qr-row">
          <div id="qrSvgBox"></div>
          <div>
            <div class="panel-title">手机扫码安装</div>
            <div class="panel-desc">同一 Wi-Fi 下扫码，或在手机浏览器访问 <code id="lanUrlText"></code></div>
          </div>
        </div>
      </div>
      <div class="export-grid">
        <div class="export-item" onclick="downloadCurrentMidi()">
          <div class="ei-ico">🎹</div><div><strong>MIDI 双轨</strong><span>左右手分轨，可导入任意钢琴软件</span></div>
        </div>
        <div class="export-item" onclick="downloadCurrentMusicXML()">
          <div class="ei-ico">🎼</div><div><strong>MusicXML</strong><span>双行谱、调号、指法与和弦</span></div>
        </div>
        <div class="export-item" onclick="exportCurrentScoreBundle()">
          <div class="ei-ico">📦</div><div><strong>谱面包</strong><span>.pianoscore.json，双难度 + 原调/C调，便于备份分享</span></div>
        </div>
        <a class="export-item" id="dl_pdf" href="#" target="_blank" onclick="return handlePdfExport(event)">
          <div class="ei-ico">📄</div><div><strong>出版级 PDF</strong><span>A4 五线谱 + 简谱 + 歌词对照</span></div>
        </a>
      </div>
    </div>
  </div>
</div>

<!-- Online song & synced LRC lyrics search / download -->
<div class="modal-backdrop" id="onlineModal" onclick="if(event.target===this){stopOnlinePreviewAudio();closeModal('onlineModal');}">
  <div class="modal-card" style="max-width:650px;">
    <div class="modal-head">
      <div class="mh-ico">🌐</div>
      <div><h3>选歌下载 · 整首曲库 · 同步歌词</h3><p>本机整首无损直读 · 24bit.net 无损下载 · LRCLIB 全曲时间轴歌词 · 在线副歌试听</p></div>
      <button class="close-x" onclick="stopOnlinePreviewAudio();closeModal('onlineModal')">✕</button>
    </div>
    <div class="modal-body">
      <div class="panel hl">
        <div class="row">
          <input type="text" id="onlineSearchInput" class="input" placeholder="输入歌名或歌手，如：陈奕迅 富士山下 / 周杰伦 晴天" onkeydown="if(event.key==='Enter')runOnlineSongAndLyricsSearch()">
          <button class="btn gold" id="onlineSearchBtn" onclick="runOnlineSongAndLyricsSearch()">🔍 搜索</button>
        </div>
        <div class="hot-chips">
          <span class="hot-chip" onclick="quickOnlineSearch('陈奕迅 富士山下')">🔥 陈奕迅 · 富士山下</span>
          <span class="hot-chip" onclick="quickOnlineSearch('周杰伦 晴天')">🔥 周杰伦 · 晴天</span>
          <span class="hot-chip" onclick="quickOnlineSearch('Beyond 海阔天空')">🔥 Beyond · 海阔天空</span>
          <span class="hot-chip" onclick="quickOnlineSearch('张学友 吻别')">🔥 张学友 · 吻别</span>
          <span class="hot-chip" onclick="quickOnlineSearch('林俊杰 修炼爱情')">🔥 林俊杰 · 修炼爱情</span>
          <span class="hot-chip" onclick="quickOnlineSearch('邓紫棋 泡沫')">🔥 邓紫棋 · 泡沫</span>
        </div>
      </div>

      <div class="panel" id="localAudioScannerPanel" style="display:none;">
        <div class="lib-head">
          <div class="panel-title">📂 本机「音乐 / 下载」整首歌曲库 <span class="tag full" id="localAudioCountTag">整首无损直读</span></div>
          <button class="btn teal" style="height:30px; font-size:12px;" onclick="loadLocalFullAudioFiles()">🔄 刷新目录</button>
        </div>
        <div class="panel-desc">自动扫描电脑 <code>~/音乐</code> 与 <code>~/下载</code> 目录下的整首 <code>.flac / .mp3 / .m4a / .wav</code>（从 <code>24bit.net</code> 下载保存后点「刷新目录」即可直接在此<b>一键整首全曲转谱</b>！）。</div>
        <div id="localAudioFilesContainer" class="online-list" style="max-height:220px;"></div>
      </div>

      <div class="panel">
        <div class="lib-head">
          <div class="panel-title">🎧 整首无损获取：24bit.net 浏览器下载 / 音频直链导入 <span class="tag full">整首全曲</span></div>
          <button class="btn teal" style="height:32px; font-size:12px;" onclick="open24BitNetWithKeyword()">🔗 复制歌名并打开 24bit.net</button>
        </div>
        <div class="panel-desc">说明：主流商业曲库（Apple/QQ/网易等）免登录公开接口受版权 DRM 限制仅开放 30 秒试听。若需<b>整首无损母带</b>，可点右上角去 <code>24bit.net</code> 下载整首 <code>.flac</code>（电脑端会自动出现在上方「下载」目录，手机端可在「🎙️ 音频转谱」选择），或在下方直接粘贴任意公开整首音频直链：</div>
        <div class="row" style="margin-top:9px;">
          <input type="text" id="directAudioUrlInput" class="input" placeholder="粘贴整首 .mp3 / .flac / .m4a 公开音频直链 URL…">
          <button class="btn gold" id="directUrlBtn" onclick="transcribeDirectAudioUrl()">🎼 整首转谱</button>
        </div>
      </div>

      <div class="panel">
        <div class="lib-head">
          <div class="panel-title">🎵 在线曲库检索 <span class="tag clip" id="onlineSongsCountTag">商业曲库 · 30秒高潮试听</span></div>
        </div>
        <div class="panel-desc">商业公开接口提供 256kbps 立体声副歌高潮片段试听、<code>.m4a</code> 下载及<b>一键生成副歌双难度钢琴谱</b>。</div>
        <div id="onlineSongsContainer" class="online-list">
          <div class="lan-empty">输入歌名或点上方热门标签即可同时搜索歌曲试听与整首时间轴歌词…</div>
        </div>
      </div>

      <div class="panel">
        <div class="lib-head">
          <div class="panel-title">📝 整首同步 LRC 歌词搜索与下载 <span class="tag full" id="onlineLyricsCountTag">LRCLIB 全曲时间轴</span></div>
        </div>
        <div class="panel-desc">提供<b>整首完整歌曲</b>（前奏→主歌→副歌→尾奏）的 <code>[mm:ss.xx]</code> 毫秒级 LRC 歌词，支持下载 <code>.lrc</code>、填入整首音频转谱或套用到当前曲谱。</div>
        <div id="onlineLyricsContainer" class="online-list" style="max-height:290px;">
          <div class="lan-empty">搜索后将在此列出整首带时间轴的 LRC 歌词版本…</div>
        </div>
      </div>
    </div>
  </div>
</div>

<!-- Audio to score -->
<div class="modal-backdrop" id="uploadModal" onclick="if(event.target===this)closeModal('uploadModal')">
  <div class="modal-card">
    <div class="modal-head">
      <div class="mh-ico">🎙️</div>
      <div><h3>整首音频转钢琴谱</h3><p>默认整首全曲转谱（前奏+主歌+副歌+间奏+尾奏）· 自动联网配全曲 LRC</p></div>
      <button class="close-x" onclick="closeModal('uploadModal')">✕</button>
    </div>
    <div class="modal-body">
      <label class="dropzone" style="margin-top:0;">
        <div class="dz-ico">🎵</div>
        <div><b id="audioFileLabel">选择一首完整歌曲（如从 24bit.net 下载的 .flac）</b><small>MP3 · FLAC · WAV · M4A · 默认从 0:00 整首全曲转谱并自动匹配 LRC 歌词</small></div>
        <input type="file" id="audioFileInput" accept=".mp3,.flac,.wav,.m4a,.ogg,audio/*" onchange="onAudioFilePicked(this)">
      </label>
      <div class="row">
        <label class="field">起始时间（秒，0 = 从前奏开始）<input type="number" id="upStartS" value="0" min="0" max="360" step="0.5" class="input"></label>
        <label class="field">小节数（0 = 整首全曲自动识别）<input type="number" id="upMeasures" value="0" min="0" max="220" class="input"></label>
      </div>
      <div class="field">
        <div class="auto-lrc-bar">
          <span>整首歌词（支持 <code>[mm:ss.xx]</code> 时间轴 LRC，逐字精准对齐）</span>
          <button type="button" class="btn teal" style="height:26px; padding:0 9px; font-size:11.5px;" onclick="autoMatchLrcForUploadInput(true)">🔍 联网匹配整首 LRC</button>
        </div>
        <div id="lrcAutoMatchHint" style="font-size:11.5px; color:var(--rh); display:none;"></div>
        <textarea id="upLyricsText" rows="4" class="input" placeholder="留空也会自动按文件名联网匹配整首 LRC 时间轴歌词；也可手动粘贴"></textarea>
      </div>
      <div class="steps">
        <span>① 前奏/间奏+人声双流提取</span><span>② 七和弦与转位低音</span><span>③ 十六分音符与句尾加花</span><span>④ 5种段落伴奏织体</span><span>⑤ 全曲 LRC 对齐</span>
      </div>
      <button class="btn gold block" id="uploadSubmitBtn" onclick="submitAudioUpload()">开始生成整首钢琴谱</button>
    </div>
  </div>
</div>

<script>
const EMBEDDED_LIBRARY = __EMBEDDED_LIBRARY_JSON__;
const EMBEDDED_VOCAL_LIBRARY = __EMBEDDED_VOCAL_LIBRARY_JSON__;
const SCORE_CATALOG_RAW = __SCORE_CATALOG_JSON__;
const USER_LIB_STORAGE_KEY = 'pianoscore_user_custom_library_v2';
const USER_VOCAL_STORAGE_KEY = 'pianoscore_user_vocal_library_v1';
const KNOWN_LAN_HOSTS_KEY = 'pianoscore_known_lan_hosts_v1';

let activeStudioMode = 'piano'; // 'piano' | 'vocal'
let localStore = Object.assign({}, EMBEDDED_LIBRARY);
let userCustomStore = {}; // Songs imported by user (.musicxml / .mid / .pianoscore.json / .mp3)
let origAudioBlobUrls = {}; // Blob URLs for user-picked local audio files so they can play alongside piano!
let audioMixMode = 'piano'; // 'piano' | 'mix' | 'orig'
let currentSongId = Object.keys(EMBEDDED_LIBRARY)[0] || 'molihua';
let currentDifficulty = 'original';
let currentKeyMode = 'orig_key';
let currentViewMode = 'split';
let preferredUnfoldedView = 'split';
let splitPct = { split: 56, book: 50 };
let userCustomSplit = false;
let userBarsPerRow = 0; // 0 = auto (<560 -> 2, 560..860 -> 3, >860 -> 4)
let lastAutoCollapsedFromBook = false;
let lastHighlightedBar = -1;
let discoveredLanDevices = new Map();
let lanScanning = false;
let handMode = 'both';
let playSpeed = 1.0;
let metronomeOn = false;
let abLoopMode = 0; // 0 = full song, 1 = loop current section, 2 = loop 4 bars
let loopRangeS = null;
let opts = { jianpu: true, lyrics: true, names: true, finger: true, chords: true, pedal: true };
const FINGER_NAMES = {'1':'1指(大拇指)', '2':'2指(食指)', '3':'3指(中指)', '4':'4指(无名指)', '5':'5指(小指)'};

let scoreData = null;
let flatNotes = [];
let totalDurationS = 20.0;
let currentTimeS = 0.0;
let isPlaying = false;
let lastFrameTs = 0;
let audioCtx = null;
let triggeredSet = new Set();
let lastMetroBeat = -1;

const PC_SHARP = ['C','C#','D','D#','E','F','F#','G','G#','A','A#','B'];
const PC_FLAT  = ['C','Db','D','Eb','E','F','Gb','G','Ab','A','Bb','B'];
const STEP_IDX = {'C':0, 'D':1, 'E':2, 'F':3, 'G':4, 'A':5, 'B':6};
const STEP_SEMI = {'C':0, 'D':2, 'E':4, 'F':5, 'G':7, 'A':9, 'B':11};
const PC_TO_STEP_S = [['C',0],['C',1],['D',0],['D',1],['E',0],['F',0],['F',1],['G',0],['G',1],['A',0],['A',1],['B',0]];
const PC_TO_STEP_F = [['C',0],['D',-1],['D',0],['E',-1],['E',0],['F',0],['G',-1],['G',0],['A',-1],['A',0],['B',-1],['B',0]];
const TREBLE_SHARP_Y = [4.0, 2.5, 4.5, 3.0, 1.5, 3.5, 2.0];
const BASS_SHARP_Y   = [3.0, 1.5, 3.5, 2.0, 0.5, 2.5, 1.0];
const TREBLE_FLAT_Y  = [2.0, 3.5, 1.5, 3.0, 1.0, 2.5, 0.5];
const BASS_FLAT_Y    = [1.0, 2.5, 0.5, 2.0, 0.0, 1.5, -0.5];

function mergeValidatedCustomLibrary(parsed) {
  if (!parsed || typeof parsed !== 'object') return;
  let dirty = false;
  Object.keys(parsed).forEach(id => {
    const item = parsed[id];
    if (!item || !item.raw) return;
    if (EMBEDDED_LIBRARY[id]) {
      const embVer = EMBEDDED_LIBRARY[id].raw?.schema_version || 3;
      const itemVer = item.raw?.schema_version || 0;
      if (itemVer < embVer || !item.user_modified) {
        dirty = true;
        return;
      }
    }
    userCustomStore[id] = item;
    localStore[id] = item;
  });
  if (dirty) savePersistedUserLibrary();
}

// Restore user-imported scores from localStorage & Android Native Storage
function loadPersistedUserLibrary() {
  try {
    const rawStr = localStorage.getItem(USER_LIB_STORAGE_KEY);
    if (rawStr) mergeValidatedCustomLibrary(JSON.parse(rawStr));
  } catch (e) {}
  if (window.PianoScoreNative && typeof window.PianoScoreNative.loadUserLibrary === 'function') {
    try {
      const nativeStr = window.PianoScoreNative.loadUserLibrary();
      if (nativeStr) mergeValidatedCustomLibrary(JSON.parse(nativeStr));
    } catch (e) {}
  }
}

function savePersistedUserLibrary() {
  const jsonStr = JSON.stringify(userCustomStore);
  try { localStorage.setItem(USER_LIB_STORAGE_KEY, jsonStr); } catch (e) {}
  if (window.PianoScoreNative && typeof window.PianoScoreNative.saveUserLibrary === 'function') {
    try { window.PianoScoreNative.saveUserLibrary(jsonStr); } catch (e) {}
  }
}

window.AndroidShell = {
  restoreUserLibrary: function(jsonStr) {
    try {
      mergeValidatedCustomLibrary(JSON.parse(jsonStr));
      refreshSongSelector();
    } catch (e) {}
  },
  onFoldConfigChanged: function() {
    requestAnimationFrame(() => {
      evaluateFoldablePosture();
      renderSvgSheet();
      resizeCanvas();
      drawWaterfall();
    });
  },
  onLanDeviceFound: function(devPayload) {
    try {
      const dev = (typeof devPayload === 'string') ? JSON.parse(devPayload) : devPayload;
      if (dev && dev.url) registerDiscoveredLanDevice(dev);
    } catch (e) {}
  },
  onLanScanComplete: function() {
    lanScanning = false;
    updateLanScanHeaderUI();
    renderLanDevices();
  },
  onLanBundlesReady: function(ok, errMsg) {
    if (typeof window._pendingNativeSyncResolver === 'function') {
      const fn = window._pendingNativeSyncResolver;
      window._pendingNativeSyncResolver = null;
      fn({ ok: Boolean(ok), errMsg: errMsg || '' });
    }
  },
  onLanVocalReady: function(ok, errMsg) {
    if (typeof window._pendingNativeVocalSyncResolver === 'function') {
      const fn = window._pendingNativeVocalSyncResolver;
      window._pendingNativeVocalSyncResolver = null;
      fn({ ok: Boolean(ok), errMsg: errMsg || '' });
    }
  },
  pause: function() {
    if (isPlaying) togglePlay();
    if (typeof stopVocalPlayback === 'function') stopVocalPlayback();
    if (typeof stopVocalTuner === 'function') stopVocalTuner();
  },
  resume: function() {},
  onBack: function() {
    const sheet = document.getElementById('settingsSheet');
    if (sheet && sheet.classList.contains('open')) {
      closeSettings();
      return true;
    }
    const openModals = document.querySelectorAll('.modal-backdrop.open');
    if (openModals.length > 0) {
      openModals.forEach(m => m.classList.remove('open'));
      return true;
    }
    const tp = document.getElementById('vocalTunerPanel');
    if (activeStudioMode === 'vocal' && tp && tp.classList.contains('open')) {
      if (typeof toggleVocalTuner === 'function') toggleVocalTuner(false);
      return true;
    }
    return false;
  }
};

function refreshSongSelector(selectId) {
  const sel = document.getElementById('songSelect');
  const prevVal = selectId || sel.value || currentSongId;
  sel.innerHTML = '';
  const ids = Object.keys(localStore);
  ids.forEach(id => {
    const opt = document.createElement('option');
    opt.value = id;
    const isCustom = Boolean(userCustomStore[id]);
    opt.textContent = (isCustom ? '⭐ ' : '') + (localStore[id].raw?.title || id);
    sel.appendChild(opt);
  });
  if (ids.includes(prevVal)) {
    currentSongId = prevVal;
    sel.value = prevVal;
  } else if (ids.length > 0) {
    currentSongId = ids[0];
    sel.value = ids[0];
  }
  renderLibraryManagerList();
}

async function initApp() {
  loadPersistedUserLibrary();
  if (window.PianoScoreNative) {
    const apkBtn = document.getElementById('dl_apk_btn');
    if (apkBtn) apkBtn.style.display = 'none';
  }
  if ('serviceWorker' in navigator && window.location.protocol.startsWith('http') && !window.PianoScoreNative) {
    navigator.serviceWorker.register('/sw.js').catch(() => {});
  }

  if (window.location.protocol.startsWith('http') && window.location.hostname !== 'appassets.androidplatform.net') {
    probeHostPingUrl(window.location.origin, '当前连接设备').catch(() => {});
    try {
      const res = await fetch('/api/songs');
      const data = await res.json();
      if (data.songs) {
        for (const s of data.songs) {
          if (!localStore[s.id]) {
            const rRaw = await fetch(`/api/score/${s.id}?key_mode=orig_key`);
            const rCm  = await fetch(`/api/score/${s.id}?key_mode=c_major`);
            localStore[s.id] = { raw: await rRaw.json(), c_major: await rCm.json() };
          }
        }
      }
    } catch (e) {}
  }

  initSplitDividerDrag();
  evaluateFoldablePosture();
  refreshSongSelector(currentSongId);
  await fetchScore();
  await initVocalStudio();

  const wfCanvas = document.getElementById('wfCanvas');
  wfCanvas.addEventListener('pointerdown', onCanvasTapPiano);
  const handleViewportChange = () => {
    evaluateFoldablePosture();
    renderSvgSheet();
    resizeCanvas();
    drawWaterfall();
  };
  window.addEventListener('resize', handleViewportChange);
  if (navigator.devicePosture && typeof navigator.devicePosture.addEventListener === 'function') {
    navigator.devicePosture.addEventListener('change', handleViewportChange);
  }
  if (window.ResizeObserver) {
    new ResizeObserver(() => { resizeCanvas(); drawWaterfall(); }).observe(wfCanvas.parentElement);
  }
  resizeCanvas();
  updateProgressUI();
  drawWaterfall();
  requestAnimationFrame(animLoop);
}

async function loadSelectedSong() {
  currentSongId = document.getElementById('songSelect').value;
  stopPlay();
  await fetchScore();
}

async function fetchScore() {
  if (localStore[currentSongId]) {
    if (currentKeyMode === 'c_major' && !localStore[currentSongId].c_major) {
      localStore[currentSongId].c_major = transposeScoreClientSide(localStore[currentSongId].raw);
    }
    scoreData = currentKeyMode === 'c_major' ? localStore[currentSongId].c_major : localStore[currentSongId].raw;
  } else if (window.location.protocol.startsWith('http')) {
    const res = await fetch(`/api/score/${currentSongId}?key_mode=${currentKeyMode}`);
    scoreData = await res.json();
  }
  setupOrigAudioForSong(currentSongId);
  buildFlatTimeline();
  renderSectionNav();
  renderSvgSheet();
  drawWaterfall();
  updateMetaBadge();
  updateExportLinks();
}

function setupOrigAudioForSong(songId) {
  const audioEl = document.getElementById('origTrackAudio');
  const selEl = document.getElementById('audioMixSelect');
  if (!audioEl || !selEl) return;
  audioEl.pause();
  let srcUrl = '';
  if (origAudioBlobUrls[songId]) {
    srcUrl = origAudioBlobUrls[songId];
  } else if (window.location.protocol.startsWith('http') && !window.PianoScoreNative && currentKeyMode === 'orig_key') {
    srcUrl = `/api/audio/${encodeURIComponent(songId)}`;
  }
  if (srcUrl) {
    if (audioEl.getAttribute('data-song') !== `${songId}_${currentKeyMode}`) {
      audioEl.src = srcUrl;
      audioEl.setAttribute('data-song', `${songId}_${currentKeyMode}`);
    }
    selEl.style.display = '';
    audioEl.onerror = () => {
      selEl.style.display = 'none';
      if (audioMixMode !== 'piano') setAudioMixMode('piano');
    };
  } else {
    selEl.style.display = 'none';
    if (audioMixMode !== 'piano') setAudioMixMode('piano');
  }
}

function setAudioMixMode(mode) {
  audioMixMode = mode;
  const selEl = document.getElementById('audioMixSelect');
  if (selEl) selEl.value = mode;
  const audioEl = document.getElementById('origTrackAudio');
  if (!audioEl) return;
  audioEl.volume = mode === 'mix' ? 0.38 : 0.85;
  if (mode === 'piano') {
    audioEl.pause();
  } else if (isPlaying && scoreData) {
    audioEl.playbackRate = playSpeed;
    audioEl.currentTime = Math.max(0, (scoreData.start_s || 0) + (scoreData.first_beat_s || 0) + currentTimeS);
    audioEl.play().catch(() => {});
  }
}

function renderSectionNav() {
  const bar = document.getElementById('sectionNavBar');
  if (!bar || !scoreData) return;
  const secs = scoreData.sections || [];
  if (secs.length <= 1) {
    bar.style.display = 'none';
    return;
  }
  bar.style.display = 'flex';
  const icoMap = { intro: '🎬', verse: '🎤', prechorus: '✨', chorus: '🔥', interlude: '🎹', outro: '🌙' };
  bar.innerHTML = '';
  secs.forEach((s, idx) => {
    const pill = document.createElement('span');
    pill.className = 'sec-pill';
    pill.id = `sec_pill_${idx}`;
    const cn = (s.label || '').split(' ')[0];
    pill.textContent = `${icoMap[s.type] || '♪'} ${cn} (m.${s.measure})`;
    pill.onclick = () => {
      abLoopMode = 0;
      loopRangeS = null;
      document.getElementById('loopLbl').textContent = '全曲';
      document.getElementById('loopBtn').classList.remove('on');
      seekToMeasure(Math.max(0, s.measure - 1));
    };
    bar.appendChild(pill);
  });
}

function updateMetaBadge() {
  if (!scoreData) return;
  const k = scoreData.key;
  const diffStr = currentDifficulty === 'easy' ? '初学简单版' : '进阶原版';
  const durMin = Math.floor(totalDurationS / 60), durSec = String(Math.round(totalDurationS % 60)).padStart(2, '0');
  document.getElementById('scoreMetaBadge').textContent =
    `1 = ${k.tonic_name} (${k.key_name}) · ♩ = ${Math.round(scoreData.bpm)} BPM · ${scoreData.n_measures} 小节 (${durMin}:${durSec}) · ${diffStr}`;
}

function buildFlatTimeline() {
  flatNotes = [];
  if (!scoreData) return;
  const measures = scoreData.arrangements[currentDifficulty];
  const beatDur = scoreData.beat_dur_s;
  totalDurationS = measures.length * 4.0 * beatDur;

  measures.forEach((m, mIdx) => {
    const barT0 = mIdx * 4.0 * beatDur;
    ['right_hand', 'left_hand'].forEach(hk => {
      m[hk].forEach((ev, evIdx) => {
        if (ev.is_rest) return;
        const t0 = barT0 + ev.beat_start * beatDur;
        const durS = ev.duration_beats * beatDur;
        // Damper sustain pedal holds resonance up to the next half-bar chord boundary!
        const halfEndBeat = ev.beat_start < 2.0 ? 2.0 : 4.0;
        const pedalEndS = barT0 + halfEndBeat * beatDur;
        flatNotes.push({
          id: `${mIdx}_${hk}_${evIdx}`,
          measureIdx: mIdx,
          hand: hk === 'right_hand' ? 'rh' : 'lh',
          t0: t0,
          t1: t0 + durS,
          pedalEndS: Math.max(t0 + durS, pedalEndS),
          pitches: ev.pitches,
          leadPitch: ev.lead_pitch,
          noteName: ev.note_name || '',
          jianpu: (ev.jianpu || '').replace(/'/g, '̇').replace(/,/g, '̣'),
          fingering: ev.fingering_label || String(ev.fingering || ''),
          lyric: ev.lyric || '',
          isInterlude: Boolean(ev.is_interlude),
          velocity: ev.velocity || 76
        });
      });
    });
  });
}

function midiToStaffY(midiPitch, clef, useFlats) {
  const table = useFlats ? PC_TO_STEP_F : PC_TO_STEP_S;
  const [step, alter] = table[midiPitch % 12];
  const oct = Math.floor(midiPitch / 12) - 1;
  const diatonic = oct * 7 + STEP_IDX[step];
  const ref = clef === 'treble' ? (4 * 7 + STEP_IDX['E']) : (2 * 7 + STEP_IDX['G']);
  const ySpaces = 0.5 * (diatonic - ref);
  let acc = '';
  if (alter > 0 && !useFlats) acc = '♯';
  else if (alter < 0 && useFlats) acc = '♭';
  return [ySpaces, acc];
}

// ============================================================================
// Publication-Grade SVG Grand Staff + Sloped Beams + Underlined Jianpu Renderer
// ============================================================================
function renderSvgSheet() {
  if (!scoreData) return;
  const measures = scoreData.arrangements[currentDifficulty];
  const key = scoreData.key;
  const fifths = key.fifths || 0;
  const useFlats = key.use_flats;
  const paneEl = document.getElementById('sheetPane');
  const paneW = (paneEl && paneEl.clientWidth > 80) ? paneEl.clientWidth : window.innerWidth;
  const barsPerRow = userBarsPerRow > 0 ? userBarsPerRow : (paneW < 560 ? 2 : (paneW < 860 ? 3 : 4));
  const nRows = Math.ceil(measures.length / barsPerRow);
  const gap = 9.5;
  const rowH = 248;
  const svgW = barsPerRow === 2 ? 620 : (barsPerRow === 3 ? 800 : 980);
  const svgH = 96 + nRows * rowH;
  const diffTitle = currentDifficulty === 'easy' ? '初学简单版 · Easy Piano' : '进阶原版 · Original Arrangement';

  let svg = `<svg viewBox="0 0 ${svgW} ${svgH}" width="100%" xmlns="http://www.w3.org/2000/svg" style="height:auto; font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC',sans-serif; user-select:none; background:#fffdf9;">`;
  svg += `<text x="${svgW/2}" y="31" text-anchor="middle" font-size="21" font-weight="900" font-family="'Noto Serif SC','Source Han Serif SC','Songti SC',serif" fill="#1a1712" letter-spacing="1">${scoreData.title}</text>`;
  svg += `<text x="${svgW/2}" y="47" text-anchor="middle" font-size="10.5" font-weight="bold" fill="#b45309">指法标记: 1=大拇指 · 2=食指 · 3=中指 · 4=无名指 · 5=小指  (右手上方琥珀字 / 左手下方深蓝字 / 多音如 1/2/5)</text>`;
  svg += `<text x="28" y="64" text-anchor="start" font-size="11.5" font-weight="bold" fill="#1e293b">1 = ${key.tonic_name} (${key.key_name})  ·  ♩ = ${Math.round(scoreData.bpm)} BPM  ·  共 ${measures.length} 小节 (整首全曲)</text>`;
  svg += `<text x="${svgW-28}" y="64" text-anchor="end" font-size="11" fill="#475569">Piano Solo (${diffTitle})</text>`;
  svg += `<line x1="24" y1="72" x2="${svgW-24}" y2="72" stroke="#cbd5e1" stroke-width="1"/>`;

  for (let r = 0; r < nRows; r++) {
    const yTrebleBottom = 144 + r * rowH;
    const yTrebleTop = yTrebleBottom - 4 * gap;
    const yBassBottom = yTrebleBottom + (opts.jianpu || opts.lyrics || opts.names ? 114 : 80);
    const yJianpu = yTrebleBottom + 25;
    const xLeft = 34, xRight = svgW - 22;

    for (let l = 0; l < 5; l++) {
      const yt = yTrebleBottom - l * gap;
      const yb = yBassBottom - l * gap;
      svg += `<line x1="${xLeft}" y1="${yt}" x2="${xRight}" y2="${yt}" stroke="#334155" stroke-width="1"/>`;
      svg += `<line x1="${xLeft}" y1="${yb}" x2="${xRight}" y2="${yb}" stroke="#334155" stroke-width="1"/>`;
    }

    svg += `<line x1="${xLeft}" y1="${yTrebleTop}" x2="${xLeft}" y2="${yBassBottom}" stroke="#0f172a" stroke-width="2.2"/>`;
    const yMid = 0.5 * (yTrebleTop + yBassBottom);
    svg += `<path d="M ${xLeft-2} ${yTrebleTop} C ${xLeft-13} ${yTrebleTop+14}, ${xLeft-3} ${yMid-14}, ${xLeft-14} ${yMid} C ${xLeft-3} ${yMid+14}, ${xLeft-13} ${yBassBottom-14}, ${xLeft-2} ${yBassBottom}" fill="none" stroke="#0f172a" stroke-width="2.2"/>`;

    svg += `<text x="${xLeft+4}" y="${yTrebleBottom - 0.75*gap}" font-size="${4.3*gap}" font-family="serif" fill="#0f172a">𝄞</text>`;
    svg += `<text x="${xLeft+5}" y="${yBassBottom - 1.15*gap}" font-size="${3.3*gap}" font-family="serif" fill="#0f172a">𝄢</text>`;

    let xCursor = xLeft + 34;
    if (fifths > 0) {
      for (let k = 0; k < Math.min(fifths, 7); k++) {
        svg += `<text x="${xCursor}" y="${yTrebleBottom - TREBLE_SHARP_Y[k]*gap + 4}" font-size="13" font-weight="bold" fill="#0f172a">♯</text>`;
        svg += `<text x="${xCursor}" y="${yBassBottom - BASS_SHARP_Y[k]*gap + 4}" font-size="13" font-weight="bold" fill="#0f172a">♯</text>`;
        xCursor += 7.5;
      }
    } else if (fifths < 0) {
      for (let k = 0; k < Math.min(-fifths, 7); k++) {
        svg += `<text x="${xCursor}" y="${yTrebleBottom - TREBLE_FLAT_Y[k]*gap + 4}" font-size="13" font-weight="bold" fill="#0f172a">♭</text>`;
        svg += `<text x="${xCursor}" y="${yBassBottom - BASS_FLAT_Y[k]*gap + 4}" font-size="13" font-weight="bold" fill="#0f172a">♭</text>`;
        xCursor += 7.5;
      }
    }

    if (r === 0) {
      const xTime = xCursor + 8;
      [yTrebleBottom, yBassBottom].forEach(ySt => {
        svg += `<text x="${xTime}" y="${ySt - 2.15*gap}" font-size="${2.1*gap}" font-family="Georgia,serif" font-weight="bold" text-anchor="middle" fill="#0f172a">4</text>`;
        svg += `<text x="${xTime}" y="${ySt - 0.15*gap}" font-size="${2.1*gap}" font-family="Georgia,serif" font-weight="bold" text-anchor="middle" fill="#0f172a">4</text>`;
      });
      xCursor = xTime + 15;
    } else {
      xCursor += 6;
    }

    const rowMeasures = measures.slice(r * barsPerRow, (r + 1) * barsPerRow);
    const barW = (xRight - xCursor) / rowMeasures.length;

    rowMeasures.forEach((m, bIdx) => {
      const mGlobalIdx = r * barsPerRow + bIdx;
      const bx0 = xCursor + bIdx * barW;
      const bx1 = bx0 + barW;
      const isLastBar = (r === nRows - 1) && (bIdx === rowMeasures.length - 1);

      svg += `<rect id="bar_box_${mGlobalIdx}" x="${bx0}" y="${yTrebleTop - 22}" width="${barW}" height="${yBassBottom - yTrebleTop + 34}" fill="transparent" style="cursor:pointer;" onclick="seekToMeasure(${mGlobalIdx})"/>`;

      if (bIdx === 0) {
        svg += `<text x="${xLeft}" y="${yTrebleTop - 6}" font-size="10.5" font-weight="bold" font-style="italic" fill="#475569">${m.measure_number}</text>`;
      }

      if (m.section_marker) {
        const secCn = String(m.section_marker).split(' ')[0];
        const sw = Math.max(36, secCn.length * 10.5 + 12);
        svg += `<rect x="${bx0 + 2}" y="${yTrebleTop - 44}" width="${sw}" height="15" rx="4" fill="#ffedd5" stroke="#fdba74" stroke-width="0.9"/>`;
        svg += `<text x="${bx0 + 2 + sw/2}" y="${yTrebleTop - 33}" font-size="10" font-weight="800" fill="#9a3412" text-anchor="middle">${secCn}</text>`;
        if (m.dynamic) {
          svg += `<text x="${bx0 + 6}" y="${yBassBottom - 4.35*gap}" font-size="11.5" font-family="Georgia,serif" font-weight="bold" font-style="italic" fill="#7c2d12">${m.dynamic}</text>`;
        }
      }

      if (opts.pedal && bIdx === 0) {
        svg += `<text x="${bx0 + 6}" y="${yBassBottom + 22}" font-size="10" font-family="Georgia,serif" font-style="italic" fill="#64748b">Ped.</text>`;
      }

      if (isLastBar) {
        svg += `<line x1="${bx1-4.5}" y1="${yTrebleTop}" x2="${bx1-4.5}" y2="${yBassBottom}" stroke="#0f172a" stroke-width="1.1"/>`;
        svg += `<line x1="${bx1-1}" y1="${yTrebleTop}" x2="${bx1-1}" y2="${yBassBottom}" stroke="#0f172a" stroke-width="3.0"/>`;
      } else {
        svg += `<line x1="${bx1}" y1="${yTrebleTop}" x2="${bx1}" y2="${yBassBottom}" stroke="#1e293b" stroke-width="1.2"/>`;
      }
      if (opts.jianpu) {
        svg += `<line x1="${bx1}" y1="${yJianpu - 11}" x2="${bx1}" y2="${yJianpu + 7}" stroke="#94a3b8" stroke-width="1"/>`;
      }

      const beatToX = (bVal) => bx0 + 18 + (bVal / 4.0) * (barW - 30);

      if (opts.chords && m.chords) {
        m.chords.forEach(ch => {
          const cx = beatToX(ch.beat);
          const cy = yTrebleTop - 16;
          const bw = Math.max(22, ch.symbol.length * 7.6 + 10);
          svg += `<rect x="${cx - bw/2}" y="${cy - 12}" width="${bw}" height="15" rx="4" fill="#f0f9ff" stroke="#bae6fd" stroke-width="0.9"/>`;
          svg += `<text x="${cx}" y="${cy - 1}" font-size="10.5" font-weight="bold" fill="#0369a1" text-anchor="middle">${ch.symbol}</text>`;
        });
      }

      if (opts.jianpu) {
        m.right_hand.forEach(ev => {
          const nx = beatToX(ev.beat_start);
          const dur = ev.duration_beats;
          if (ev.is_rest) {
            svg += `<text x="${nx}" y="${yJianpu}" font-size="11" font-weight="bold" fill="#64748b" text-anchor="middle">0</text>`;
          } else {
            const jpRaw = ev.jianpu || '1';
            const hi = (jpRaw.match(/'/g) || []).length;
            const lo = (jpRaw.match(/,/g) || []).length;
            const jpClean = jpRaw.replace(/'/g, '').replace(/,/g, '');
            const jpCol = ev.is_interlude ? '#475569' : '#0f766e';
            svg += `<text x="${nx}" y="${yJianpu}" font-size="11.2" font-weight="bold" fill="${jpCol}" text-anchor="middle">${jpClean}</text>`;
            if (dur === 0.75 || dur === 1.5 || dur === 3.0) {
              svg += `<text x="${nx+6.5}" y="${yJianpu}" font-size="12" font-weight="bold" fill="${jpCol}">·</text>`;
            }
            if (hi > 0) {
              svg += `<circle cx="${nx}" cy="${yJianpu - 12.5}" r="1.6" fill="${jpCol}"/>`;
            }
            if (dur >= 2.0) {
              const nDashes = Math.round(dur) - 1;
              for (let d = 1; d <= nDashes; d++) {
                const dx = beatToX(ev.beat_start + d * 1.0);
                svg += `<text x="${dx}" y="${yJianpu}" font-size="11.2" font-weight="bold" fill="${jpCol}" text-anchor="middle">-</text>`;
              }
            }
            const nUnder = dur <= 0.25 ? 2 : (dur <= 0.75 ? 1 : 0);
            if (lo > 0) {
              svg += `<circle cx="${nx}" cy="${yJianpu + 5 + nUnder*2.8}" r="1.6" fill="${jpCol}"/>`;
            }
          }
          const lyr = (opts.lyrics && !ev.is_rest && ev.lyric) ? String(ev.lyric).trim() : '';
          if (lyr) {
            svg += `<text x="${nx}" y="${yJianpu + 16}" font-size="10.2" font-weight="bold" fill="#1e293b" text-anchor="middle">${lyr}</text>`;
          }
          if (opts.names && !ev.is_rest && ev.note_name) {
            const yNn = yJianpu + (lyr ? 27 : 16.5);
            svg += `<text x="${nx}" y="${yNn}" font-size="8.0" fill="#64748b" text-anchor="middle">${ev.note_name}</text>`;
          }
        });
        for (let b = 0; b < 4; b++) {
          const sub = m.right_hand.filter(e => e.beat_start >= b - 1e-3 && e.beat_start < b + 1 - 1e-3 && e.duration_beats <= 0.75);
          if (sub.length === 1) {
            const x0 = beatToX(sub[0].beat_start);
            svg += `<line x1="${x0-5}" y1="${yJianpu+3.2}" x2="${x0+5}" y2="${yJianpu+3.2}" stroke="#0f766e" stroke-width="1.2"/>`;
          } else if (sub.length > 1) {
            const x0 = beatToX(sub[0].beat_start), x1 = beatToX(sub[sub.length-1].beat_start);
            svg += `<line x1="${x0-4}" y1="${yJianpu+3.2}" x2="${x1+4}" y2="${yJianpu+3.2}" stroke="#0f766e" stroke-width="1.2"/>`;
          }
          const sub16 = sub.filter(e => e.duration_beats <= 0.25);
          if (sub16.length === 1) {
            const x0 = beatToX(sub16[0].beat_start);
            svg += `<line x1="${x0-4.5}" y1="${yJianpu+5.8}" x2="${x0+4.5}" y2="${yJianpu+5.8}" stroke="#0f766e" stroke-width="1.15"/>`;
          } else if (sub16.length > 1) {
            const x0 = beatToX(sub16[0].beat_start), x1 = beatToX(sub16[sub16.length-1].beat_start);
            svg += `<line x1="${x0-4}" y1="${yJianpu+5.8}" x2="${x1+4}" y2="${yJianpu+5.8}" stroke="#0f766e" stroke-width="1.15"/>`;
          }
        }
      }

      [['right_hand', 'treble', yTrebleBottom, '#0f172a'], ['left_hand', 'bass', yBassBottom, '#0f172a']].forEach(([hk, clef, yBase, col]) => {
        const rendered = [];
        m[hk].forEach((ev, evIdx) => {
          const nx = beatToX(ev.beat_start);
          const dur = ev.duration_beats;
          if (ev.is_rest) {
            const ry = yBase - 2 * gap;
            if (dur >= 2.0) {
              svg += `<rect x="${nx-5.5}" y="${ry - (dur>=4?gap:0)}" width="11" height="${0.45*gap}" fill="#0f172a"/>`;
            } else if (dur >= 1.0) {
              svg += `<text x="${nx}" y="${yBase - 1.3*gap}" font-size="${2.3*gap}" font-family="serif" text-anchor="middle" fill="#0f172a">𝄽</text>`;
            } else {
              svg += `<text x="${nx}" y="${yBase - 1.3*gap}" font-size="${2.1*gap}" font-family="serif" text-anchor="middle" fill="#0f172a">𝄾</text>`;
            }
            return;
          }

          let yVals = [];
          ev.pitches.forEach(mp => {
            const [ySp, acc] = midiToStaffY(mp, clef, useFlats);
            const ny = yBase - ySp * gap;
            yVals.push(ny);

            if (ySp <= -1.0) {
              for (let ls = -1; ls >= Math.floor(ySp); ls--) {
                const ly = yBase - ls * gap;
                svg += `<line x1="${nx-8}" y1="${ly}" x2="${nx+8}" y2="${ly}" stroke="#334155" stroke-width="1"/>`;
              }
            } else if (ySp >= 5.0) {
              for (let ls = 5; ls <= Math.ceil(ySp); ls++) {
                const ly = yBase - ls * gap;
                svg += `<line x1="${nx-8}" y1="${ly}" x2="${nx+8}" y2="${ly}" stroke="#334155" stroke-width="1"/>`;
              }
            }
            const isOpen = dur >= 2.0;
            svg += `<ellipse cx="${nx}" cy="${ny}" rx="4.9" ry="3.4" transform="rotate(-20 ${nx} ${ny})" fill="${isOpen ? '#fffdf9' : col}" stroke="${col}" stroke-width="1.35"/>`;
            if (acc) {
              svg += `<text x="${nx-7.5}" y="${ny+4}" font-size="11.5" font-weight="bold" fill="#0f172a" text-anchor="end">${acc}</text>`;
            }
            if (dur === 0.75 || dur === 1.5 || dur === 3.0) {
              svg += `<circle cx="${nx+7.5}" cy="${ny-1.5}" r="1.7" fill="${col}"/>`;
            }
          });

          rendered.push({
            ev, nx, dur, beatStart: ev.beat_start,
            yTop: Math.min(...yVals),
            yBot: Math.max(...yVals),
          });
        });

        const grpSpan = hk === 'left_hand' ? 2.0 : 1.0;
        const nBuckets = Math.round(4.0 / grpSpan);
        const beamedSet = new Set();

        for (let bk = 0; bk < nBuckets; bk++) {
          const g0 = bk * grpSpan, g1 = g0 + grpSpan;
          const cand = rendered.map((rn, idx) => [idx, rn]).filter(([idx, rn]) => rn.beatStart >= g0 - 1e-3 && rn.beatStart < g1 - 1e-3);
          let run = [], runs = [];
          cand.forEach(([idx, rn]) => {
            if (rn.dur <= 0.75) run.push([idx, rn]);
            else { if (run.length >= 2) runs.push(run); run = []; }
          });
          if (run.length >= 2) runs.push(run);

          runs.forEach(rGrp => {
            rGrp.forEach(([idx, _]) => beamedSet.add(idx));
            const rNotes = rGrp.map(([_, rn]) => rn);
            const avgYTop = rNotes.reduce((a, b) => a + b.yTop, 0) / rNotes.length;
            const minYTop = Math.min(...rNotes.map(rn => rn.yTop));
            const stemUp = (hk === 'right_hand') ? (avgYTop > (yBase - 1.95 * gap) && minYTop > (yBase - 2.5 * gap)) : false;
            const sxList = rNotes.map(rn => rn.nx + (stemUp ? 4.4 : -4.4));
            const x0b = sxList[0], x1b = sxList[sxList.length - 1];
            const dxb = Math.max(x1b - x0b, 1e-3);

            let baseY0, slope;
            if (stemUp) {
              const y0i = rNotes[0].yTop - 2.5 * gap;
              const y1i = rNotes[rNotes.length - 1].yTop - 2.5 * gap;
              slope = Math.max(-0.14, Math.min(0.14, (y1i - y0i) / dxb));
              baseY0 = y0i;
              rNotes.forEach((rn, i) => {
                const req = (rn.yTop - 2.1 * gap) - slope * (sxList[i] - x0b);
                if (req < baseY0) baseY0 = req;
              });
            } else {
              const y0i = rNotes[0].yBot + 2.5 * gap;
              const y1i = rNotes[rNotes.length - 1].yBot + 2.5 * gap;
              slope = Math.max(-0.14, Math.min(0.14, (y1i - y0i) / dxb));
              baseY0 = y0i;
              rNotes.forEach((rn, i) => {
                const req = (rn.yBot + 2.1 * gap) - slope * (sxList[i] - x0b);
                if (req > baseY0) baseY0 = req;
              });
            }

            const beamYs = [];
            rNotes.forEach((rn, i) => {
              const by = baseY0 + slope * (sxList[i] - x0b);
              beamYs.push(by);
              const sy0 = stemUp ? rn.yBot : rn.yTop;
              svg += `<line x1="${sxList[i]}" y1="${sy0}" x2="${sxList[i]}" y2="${by}" stroke="${col}" stroke-width="1.25"/>`;
              const flbl = rn.ev.fingering_label || rn.ev.fingering;
              if (opts.finger && flbl) {
                if (hk === 'right_hand') {
                  const fy = Math.max(yTrebleTop - 5, stemUp ? (by - 4) : (rn.yTop - 5));
                  svg += `<text x="${rn.nx}" y="${fy}" font-size="9.5" font-weight="bold" fill="#b45309" text-anchor="middle">${flbl}</text>`;
                } else {
                  const fy = Math.max(by + 10, yBassBottom + 10);
                  svg += `<text x="${rn.nx}" y="${fy}" font-size="9" font-weight="bold" fill="#1d4ed8" text-anchor="middle">${flbl}</text>`;
                }
              }
            });

            const bThick = stemUp ? 3.4 : -3.4;
            svg += `<polygon points="${x0b},${beamYs[0]} ${x1b},${beamYs[beamYs.length-1]} ${x1b},${beamYs[beamYs.length-1]+bThick} ${x0b},${beamYs[0]+bThick}" fill="${col}"/>`;

            // Secondary 16th-note beam (and partial stub on dotted-8th + 16th!)
            const secOff = stemUp ? 5.6 : -5.6;
            for (let iN = 0; iN < rNotes.length; iN++) {
              if (rNotes[iN].dur <= 0.25) {
                let xa, xb;
                if (iN + 1 < rNotes.length && rNotes[iN + 1].dur <= 0.25) {
                  xa = sxList[iN]; xb = sxList[iN + 1];
                } else if (iN > 0 && rNotes[iN - 1].dur <= 0.25) {
                  continue;
                } else {
                  const stub = iN > 0 ? -7.5 : 7.5;
                  xa = sxList[iN]; xb = sxList[iN] + stub;
                }
                const ya = baseY0 + slope * (xa - x0b) + secOff;
                const yb = baseY0 + slope * (xb - x0b) + secOff;
                const bt2 = bThick * 0.85;
                svg += `<polygon points="${xa},${ya} ${xb},${yb} ${xb},${yb+bt2} ${xa},${ya+bt2}" fill="${col}"/>`;
              }
            }
          });
        }

        rendered.forEach((rn, idx) => {
          if (beamedSet.has(idx)) return;
          const stemUp = (hk === 'right_hand') ? (rn.yTop > (yBase - 1.95 * gap)) : false;
          const flbl = rn.ev.fingering_label || rn.ev.fingering;
          if (rn.dur < 4.0) {
            const sx = rn.nx + (stemUp ? 4.4 : -4.4);
            const sy0 = stemUp ? rn.yBot : rn.yTop;
            const sy1 = stemUp ? (rn.yTop - 2.5 * gap) : (rn.yBot + 2.5 * gap);
            svg += `<line x1="${sx}" y1="${sy0}" x2="${sx}" y2="${sy1}" stroke="${col}" stroke-width="1.25"/>`;
            if (rn.dur <= 0.75) {
              const fyEnd = stemUp ? (sy1 + 10) : (sy1 - 10);
              svg += `<path d="M ${sx} ${sy1} Q ${sx+8} ${(sy1+fyEnd)/2} ${sx+6} ${fyEnd}" fill="none" stroke="${col}" stroke-width="1.5"/>`;
              if (rn.dur <= 0.25) {
                const sy2 = stemUp ? (sy1 + 5.2) : (sy1 - 5.2);
                const fyEnd2 = stemUp ? (sy2 + 10) : (sy2 - 10);
                svg += `<path d="M ${sx} ${sy2} Q ${sx+8} ${(sy2+fyEnd2)/2} ${sx+6} ${fyEnd2}" fill="none" stroke="${col}" stroke-width="1.5"/>`;
              }
            }
            if (opts.finger && flbl) {
              if (hk === 'right_hand') {
                const fy = Math.max(yTrebleTop - 5, stemUp ? (sy1 - 4) : (rn.yTop - 5));
                svg += `<text x="${rn.nx}" y="${fy}" font-size="9.5" font-weight="bold" fill="#b45309" text-anchor="middle">${flbl}</text>`;
              } else {
                const fy = Math.max(sy1 + 10, yBassBottom + 10);
                svg += `<text x="${rn.nx}" y="${fy}" font-size="9" font-weight="bold" fill="#1d4ed8" text-anchor="middle">${flbl}</text>`;
              }
            }
          } else if (opts.finger && flbl) {
            if (hk === 'right_hand') {
              svg += `<text x="${rn.nx}" y="${Math.max(yTrebleTop - 5, rn.yTop - 5)}" font-size="9.5" font-weight="bold" fill="#b45309" text-anchor="middle">${flbl}</text>`;
            } else {
              svg += `<text x="${rn.nx}" y="${Math.max(rn.yBot + 11, yBassBottom + 10)}" font-size="9" font-weight="bold" fill="#1d4ed8" text-anchor="middle">${flbl}</text>`;
            }
          }
        });
      });
    });
  }
  svg += `</svg>`;
  document.getElementById('svgScoreContainer').innerHTML = svg;
  highlightActiveSheetElements(false);
}

// ============================================================================
// Concert Grand Piano Synthesizer (Unison Strings + Hammer + Pedal + Hall Reverb)
// ============================================================================
let pianoBus = null;

function ensurePianoBus() {
  if (!audioCtx) audioCtx = new (window.AudioContext || window.webkitAudioContext)();
  if (audioCtx.state === 'suspended') audioCtx.resume();
  if (pianoBus) return pianoBus;

  const comp = audioCtx.createDynamicsCompressor();
  comp.threshold.value = -14;
  comp.knee.value = 18;
  comp.ratio.value = 3.5;
  comp.attack.value = 0.004;
  comp.release.value = 0.18;
  comp.connect(audioCtx.destination);

  const dryGain = audioCtx.createGain();
  dryGain.gain.value = 0.84;
  dryGain.connect(comp);

  const wetGain = audioCtx.createGain();
  wetGain.gain.value = 0.20;
  wetGain.connect(comp);

  const convolver = audioCtx.createConvolver();
  const sr = audioCtx.sampleRate;
  const irLen = Math.floor(sr * 1.55);
  const irBuf = audioCtx.createBuffer(2, irLen, sr);
  for (let ch = 0; ch < 2; ch++) {
    const d = irBuf.getChannelData(ch);
    let seed = ch === 0 ? 1234567 : 7654321;
    for (let i = 0; i < irLen; i++) {
      seed = (seed * 1664525 + 1013904223) >>> 0;
      const white = (seed / 2147483648.0) - 1.0;
      const t = i / sr;
      d[i] = white * Math.exp(-t / 0.42) * (i < sr * 0.018 ? (i / (sr * 0.018)) : 1.0);
    }
  }
  convolver.buffer = irBuf;
  convolver.connect(wetGain);

  pianoBus = { dryGain, wetGain, convolver };
  return pianoBus;
}

function playPianoNoteWebAudio(midiPitch, durS, velocity, hand, pedalDurS = 0) {
  if (audioMixMode === 'orig') return;
  if (handMode === 'rh' && hand !== 'rh') return;
  if (handMode === 'lh' && hand !== 'lh') return;
  const bus = ensurePianoBus();
  bus.wetGain.gain.value = opts.pedal ? 0.22 : 0.06;

  const now = audioCtx.currentTime;
  const f0 = 440.0 * Math.pow(2.0, (midiPitch - 69.0) / 12.0);
  const velNorm = Math.max(0.25, Math.min(1.15, velocity / 96.0));
  const holdS = opts.pedal ? Math.max(durS, pedalDurS, 0.55) : Math.max(durS * 1.08, 0.28);
  const naturalDecayS = Math.min(3.6, Math.max(holdS + 0.22, 1.9 * Math.pow(220.0 / Math.max(55.0, f0), 0.38)));
  const stopTime = now + Math.min(naturalDecayS, holdS + 0.32);

  const noteFilter = audioCtx.createBiquadFilter();
  noteFilter.type = 'lowpass';
  const brightHz = Math.min(11000, f0 * (3.2 + 5.8 * velNorm) + 650);
  noteFilter.frequency.setValueAtTime(brightHz, now);
  noteFilter.frequency.exponentialRampToValueAtTime(Math.max(f0 * 1.6, 380), stopTime);

  const masterGain = audioCtx.createGain();
  const baseAmp = velNorm * (hand === 'rh' ? 0.22 : 0.15) * (audioMixMode === 'mix' ? 0.78 : 1.0);
  masterGain.gain.setValueAtTime(0.0008, now);
  masterGain.gain.linearRampToValueAtTime(baseAmp, now + 0.0045);
  masterGain.gain.exponentialRampToValueAtTime(Math.max(0.002, baseAmp * 0.36), now + Math.min(holdS, 0.45));
  masterGain.gain.exponentialRampToValueAtTime(0.0005, stopTime);

  noteFilter.connect(masterGain);
  if (audioCtx.createStereoPanner) {
    const pan = audioCtx.createStereoPanner();
    pan.pan.value = Math.max(-0.35, Math.min(0.35, (midiPitch - 60) / 48.0));
    masterGain.connect(pan);
    pan.connect(bus.dryGain);
    pan.connect(bus.convolver);
  } else {
    masterGain.connect(bus.dryGain);
    masterGain.connect(bus.convolver);
  }

  // Unison detuned piano strings + rich overtones
  const partials = [
    [1.0, 0.0, 0.72, 'triangle'],
    [1.0, midiPitch >= 48 ? 1.6 : 0.7, 0.42, 'sine'],
    [2.0006, 0.0, 0.34 * velNorm, 'sine'],
    [3.0020, 0.0, 0.16 * velNorm, 'sine'],
    [4.0045, 0.0, 0.07 * velNorm, 'sine'],
  ];
  partials.forEach(([mult, cents, amp, type]) => {
    const fh = f0 * mult;
    if (fh >= 10500 || amp < 0.01) return;
    const osc = audioCtx.createOscillator();
    const g = audioCtx.createGain();
    osc.type = type;
    osc.frequency.setValueAtTime(fh, now);
    if (cents) osc.detune.setValueAtTime(cents, now);
    g.gain.setValueAtTime(amp, now);
    osc.connect(g);
    g.connect(noteFilter);
    osc.start(now);
    osc.stop(stopTime + 0.02);
  });

  // Subtle felt hammer transient click (16 ms)
  if (f0 < 2400) {
    const hOsc = audioCtx.createOscillator();
    const hG = audioCtx.createGain();
    hOsc.type = 'triangle';
    hOsc.frequency.setValueAtTime(Math.min(3400, f0 * 6.5 + 420), now);
    hG.gain.setValueAtTime(0.08 * velNorm, now);
    hG.gain.exponentialRampToValueAtTime(0.0005, now + 0.018);
    hOsc.connect(hG);
    hG.connect(noteFilter);
    hOsc.start(now);
    hOsc.stop(now + 0.022);
  }
}

function playMetronomeClick(isDownbeat) {
  if (!metronomeOn) return;
  if (!audioCtx) audioCtx = new (window.AudioContext || window.webkitAudioContext)();
  const now = audioCtx.currentTime;
  const osc = audioCtx.createOscillator();
  const g = audioCtx.createGain();
  osc.type = 'triangle';
  osc.frequency.setValueAtTime(isDownbeat ? 1150 : 780, now);
  g.gain.setValueAtTime(isDownbeat ? 0.18 : 0.10, now);
  g.gain.exponentialRampToValueAtTime(0.001, now + 0.045);
  osc.connect(g);
  g.connect(audioCtx.destination);
  osc.start(now);
  osc.stop(now + 0.05);
}

function toggleMetronome() {
  metronomeOn = !metronomeOn;
  document.getElementById('metroLbl').textContent = metronomeOn ? '节拍器 · 开' : '节拍器';
  document.getElementById('metroBtn').classList.toggle('on', metronomeOn);
}

function cycleAbLoop() {
  if (!scoreData) return;
  abLoopMode = (abLoopMode + 1) % 3;
  const beatDur = scoreData.beat_dur_s;
  const barDur = 4.0 * beatDur;
  if (abLoopMode === 0) {
    loopRangeS = null;
    document.getElementById('loopLbl').textContent = '全曲';
    document.getElementById('loopBtn').classList.remove('on');
  } else if (abLoopMode === 1) {
    // Loop current musical section (Intro / Verse / Chorus / Interlude / Outro)
    const secs = scoreData.sections || [];
    const curBar1 = Math.floor(currentTimeS / barDur) + 1;
    let sIdx = 0;
    for (let i = 0; i < secs.length; i++) {
      if (secs[i].measure <= curBar1) sIdx = i;
    }
    if (secs.length > 0) {
      const mStart = Math.max(0, secs[sIdx].measure - 1);
      const mEnd = (sIdx + 1 < secs.length) ? (secs[sIdx + 1].measure - 1) : scoreData.n_measures;
      loopRangeS = [mStart * barDur, mEnd * barDur];
      const cn = (secs[sIdx].label || '段落').split(' ')[0];
      document.getElementById('loopLbl').textContent = `循环·${cn}`;
    } else {
      const m0 = Math.floor(currentTimeS / barDur);
      loopRangeS = [m0 * barDur, Math.min(totalDurationS, (m0 + 8) * barDur)];
      document.getElementById('loopLbl').textContent = '循环8小节';
    }
    document.getElementById('loopBtn').classList.add('on');
  } else {
    // Loop current 4 measures for focused hand-coordination practice
    const m0 = Math.floor(Math.floor(currentTimeS / barDur) / 4) * 4;
    const m1 = Math.min(scoreData.n_measures, m0 + 4);
    loopRangeS = [m0 * barDur, m1 * barDur];
    document.getElementById('loopLbl').textContent = `${m0 + 1}–${m1}小节`;
    document.getElementById('loopBtn').classList.add('on');
  }
}

function openSettings() {
  document.getElementById('settingsSheet').classList.add('open');
  document.getElementById('settingsBackdrop').classList.add('open');
}
function closeSettings() {
  document.getElementById('settingsSheet').classList.remove('open');
  document.getElementById('settingsBackdrop').classList.remove('open');
}

function setPlayButtonState(playing) {
  document.getElementById('playIco').textContent = playing ? '❚❚' : '▶';
  document.getElementById('playLbl').textContent = playing ? '暂停' : '播放跟弹';
}

function onCanvasTapPiano(e) {
  const c = document.getElementById('wfCanvas');
  const rect = c.getBoundingClientRect();
  const sx = c.width / Math.max(1, rect.width), sy = c.height / Math.max(1, rect.height);
  const x = (e.clientX - rect.left) * sx, y = (e.clientY - rect.top) * sy;
  const dpr = window.devicePixelRatio || 1;
  const kbH = Math.min(c.height * 0.27, 110 * dpr);
  const kbTop = c.height - kbH;
  if (y < kbTop) return;
  const { keys } = buildKeyLayout(c.width);
  let hitMp = null;
  if (y < kbTop + kbH * 0.62) {
    for (let mp = WF_MIDI_MIN; mp <= WF_MIDI_MAX; mp++) {
      const k = keys[mp];
      if (k.black && x >= k.x && x <= k.x + k.w) { hitMp = mp; break; }
    }
  }
  if (hitMp === null) {
    for (let mp = WF_MIDI_MIN; mp <= WF_MIDI_MAX; mp++) {
      const k = keys[mp];
      if (!k.black && x >= k.x && x < k.x + k.w) { hitMp = mp; break; }
    }
  }
  if (hitMp !== null) playPianoNoteWebAudio(hitMp, 0.7, 95, handMode === 'both' ? (hitMp >= 60 ? 'rh' : 'lh') : handMode, 1.2);
}

function syncOrigAudioPlayback() {
  const audioEl = document.getElementById('origTrackAudio');
  if (!audioEl || !scoreData) return;
  if (!isPlaying || audioMixMode === 'piano' || !audioEl.src) {
    audioEl.pause();
    return;
  }
  audioEl.playbackRate = playSpeed;
  audioEl.volume = audioMixMode === 'mix' ? 0.38 : 0.85;
  const targetT = Math.max(0, (scoreData.start_s || 0) + (scoreData.first_beat_s || 0) + currentTimeS);
  if (Math.abs((audioEl.currentTime || 0) - targetT) > 0.18) {
    try { audioEl.currentTime = targetT; } catch (_) {}
  }
  if (audioEl.paused) audioEl.play().catch(() => {});
}

function togglePlay() {
  if (!audioCtx) audioCtx = new (window.AudioContext || window.webkitAudioContext)();
  if (audioCtx.state === 'suspended') audioCtx.resume();
  isPlaying = !isPlaying;
  lastFrameTs = performance.now();
  setPlayButtonState(isPlaying);
  syncOrigAudioPlayback();
}

function stopPlay() {
  isPlaying = false;
  currentTimeS = 0.0;
  triggeredSet.clear();
  lastMetroBeat = -1;
  setPlayButtonState(false);
  syncOrigAudioPlayback();
}

function seekTo(timeS) {
  currentTimeS = Math.max(0.0, Math.min(totalDurationS, timeS));
  triggeredSet.clear();
  flatNotes.forEach(n => { if (n.t0 < currentTimeS - 0.02) triggeredSet.add(n.id); });
  lastMetroBeat = -1;
  syncOrigAudioPlayback();
  updateProgressUI();
  highlightActiveSheetElements();
  drawWaterfall();
}

function seekToMeasure(mIdx) {
  if (!scoreData) return;
  seekTo(mIdx * 4.0 * scoreData.beat_dur_s);
  if (!isPlaying) togglePlay();
}

function onSliderSeek(pct) {
  seekTo((parseFloat(pct) / 100.0) * totalDurationS);
}

function updateProgressUI() {
  const fmt = s => `${String(Math.floor(s/60)).padStart(2,'0')}:${String(Math.floor(s%60)).padStart(2,'0')}`;
  document.getElementById('timeLabel').textContent = `${fmt(currentTimeS)} / ${fmt(totalDurationS)}`;
  const pctVal = totalDurationS > 0 ? (currentTimeS / totalDurationS) * 100 : 0;
  const slider = document.getElementById('seekSlider');
  slider.value = pctVal;
  slider.style.setProperty('--pct', `${pctVal}%`);
}

function highlightActiveSheetElements(allowScroll = true) {
  if (!scoreData) return;
  const beatDur = scoreData.beat_dur_s;
  const activeBar = Math.floor(currentTimeS / (4.0 * beatDur));
  if (activeBar !== lastHighlightedBar) {
    const prevBox = document.getElementById(`bar_box_${lastHighlightedBar}`);
    if (prevBox) {
      prevBox.setAttribute('fill', 'transparent');
      prevBox.setAttribute('stroke', 'none');
    }
    const curBox = document.getElementById(`bar_box_${activeBar}`);
    if (curBox) {
      curBox.setAttribute('fill', 'rgba(232, 179, 90, 0.14)');
      curBox.setAttribute('stroke', 'rgba(201, 138, 46, 0.58)');
      curBox.setAttribute('rx', '6');
    }
    const secs = scoreData.sections || [];
    let activeSecIdx = -1;
    for (let i = 0; i < secs.length; i++) {
      if (secs[i].measure <= activeBar + 1) activeSecIdx = i;
    }
    secs.forEach((_, idx) => {
      const pEl = document.getElementById(`sec_pill_${idx}`);
      if (pEl) pEl.classList.toggle('active', idx === activeSecIdx);
    });
  } else {
    const curBox = document.getElementById(`bar_box_${activeBar}`);
    if (curBox && curBox.getAttribute('fill') === 'transparent') {
      curBox.setAttribute('fill', 'rgba(232, 179, 90, 0.14)');
      curBox.setAttribute('stroke', 'rgba(201, 138, 46, 0.58)');
      curBox.setAttribute('rx', '6');
    }
  }
  if (allowScroll && isPlaying && activeBar !== lastHighlightedBar) {
    lastHighlightedBar = activeBar;
    const activeBox = document.getElementById(`bar_box_${activeBar}`);
    const pane = document.getElementById('sheetPane');
    if (activeBox && pane && pane.style.display !== 'none') {
      const bRect = activeBox.getBoundingClientRect();
      const pRect = pane.getBoundingClientRect();
      if (bRect.top < pRect.top + 48 || bRect.bottom > pRect.bottom - 18) {
        const targetTop = pane.scrollTop + (bRect.top - pRect.top) - Math.max(54, pRect.height * 0.22);
        pane.scrollTo({ top: Math.max(0, targetTop), behavior: 'smooth' });
      }
    }
  } else if (!isPlaying) {
    lastHighlightedBar = activeBar;
  }
}

function resizeCanvas() {
  const c = document.getElementById('wfCanvas');
  const rect = c.parentElement.getBoundingClientRect();
  const dpr = window.devicePixelRatio || 1;
  c.width = Math.max(320, Math.round(rect.width * dpr));
  c.height = Math.max(150, Math.round(rect.height * dpr));
}

// Realistic 88-key style layout: white keys share equal width, black keys are narrow and sit on boundaries.
const WF_MIDI_MIN = 36, WF_MIDI_MAX = 84;
const WF_BLACK_PCS = new Set([1, 3, 6, 8, 10]);
function buildKeyLayout(W) {
  let nWhite = 0;
  for (let mp = WF_MIDI_MIN; mp <= WF_MIDI_MAX; mp++) if (!WF_BLACK_PCS.has(mp % 12)) nWhite++;
  const ww = W / nWhite;
  const bw = ww * 0.6;
  const keys = {};
  let wi = 0;
  for (let mp = WF_MIDI_MIN; mp <= WF_MIDI_MAX; mp++) {
    if (WF_BLACK_PCS.has(mp % 12)) keys[mp] = { x: wi * ww - bw / 2, w: bw, black: true };
    else { keys[mp] = { x: wi * ww, w: ww, black: false }; wi++; }
  }
  return { keys, ww, bw };
}

function wfRoundRect(ctx, x, y, w, h, r) {
  r = Math.max(0, Math.min(r, w / 2, h / 2));
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.arcTo(x + w, y, x + w, y + h, r);
  ctx.arcTo(x + w, y + h, x, y + h, r);
  ctx.arcTo(x, y + h, x, y, r);
  ctx.arcTo(x, y, x + w, y, r);
  ctx.closePath();
}

const WF_COLORS = {
  rh: { top: '#7ee8de', bot: '#2fb3a7', hitTop: '#c6fff9', hitBot: '#4fd1c5', glow: 'rgba(79,209,197,0.85)', key: '#4fd1c5', keyDeep: '#249488' },
  lh: { top: '#ffc58f', bot: '#e5883f', hitTop: '#ffe3c4', hitBot: '#f6a35f', glow: 'rgba(246,163,95,0.85)', key: '#f6a35f', keyDeep: '#c66f2a' }
};

function drawWaterfall() {
  const c = document.getElementById('wfCanvas');
  const ctx = c.getContext('2d');
  const W = c.width, H = c.height;
  const dpr = window.devicePixelRatio || 1;
  ctx.clearRect(0, 0, W, H);
  if (!scoreData) return;

  const { keys, ww, bw } = buildKeyLayout(W);
  const kbH = Math.min(H * 0.27, 110 * dpr);
  const fallH = H - kbH;
  const lookaheadS = 3.2;

  // Background: deep stage gradient + octave lanes
  const bg = ctx.createLinearGradient(0, 0, 0, fallH);
  bg.addColorStop(0, '#07090e');
  bg.addColorStop(1, '#10141f');
  ctx.fillStyle = bg;
  ctx.fillRect(0, 0, W, fallH);
  for (let mp = WF_MIDI_MIN; mp <= WF_MIDI_MAX; mp++) {
    const k = keys[mp];
    if (k.black) {
      ctx.fillStyle = 'rgba(255,255,255,0.018)';
      ctx.fillRect(k.x, 0, k.w, fallH);
    } else {
      const isC = (mp % 12) === 0;
      ctx.fillStyle = isC ? 'rgba(232,179,90,0.16)' : 'rgba(255,255,255,0.035)';
      ctx.fillRect(Math.round(k.x), 0, isC ? Math.max(1, dpr) : Math.max(1, dpr * 0.5), fallH);
    }
  }
  // Beat grid lines (horizontal) for timing reference
  const beatDur = scoreData.beat_dur_s;
  const firstBeat = Math.ceil(currentTimeS / beatDur);
  for (let b = firstBeat; b * beatDur <= currentTimeS + lookaheadS; b++) {
    const y = fallH * (1.0 - (b * beatDur - currentTimeS) / lookaheadS);
    const isBar = (b % 4) === 0;
    ctx.fillStyle = isBar ? 'rgba(255,255,255,0.08)' : 'rgba(255,255,255,0.03)';
    ctx.fillRect(0, Math.round(y), W, isBar ? Math.max(1, dpr) : Math.max(1, dpr * 0.5));
    if (isBar && y > 14 * dpr) {
      ctx.fillStyle = 'rgba(255,255,255,0.22)';
      ctx.font = `600 ${Math.round(10 * dpr)}px sans-serif`;
      ctx.textAlign = 'left';
      ctx.fillText(String(Math.floor(b / 4) + 1), 6 * dpr, y - 4 * dpr);
    }
  }

  const activeMidis = new Map();
  let activeRhFinger = '', activeLhFinger = '', activeLyricChar = '';
  const activeMeasureIdx = Math.floor(currentTimeS / (4.0 * beatDur));

  // Draw white-key notes first, then black-key notes on top
  const visible = flatNotes.filter(n => {
    if (handMode === 'rh' && n.hand !== 'rh') return false;
    if (handMode === 'lh' && n.hand !== 'lh') return false;
    return !(n.t1 < currentTimeS || n.t0 > currentTimeS + lookaheadS);
  });
  [false, true].forEach(drawBlack => {
    visible.forEach(n => {
      const isHit = currentTimeS >= n.t0 && currentTimeS <= n.t1;
      if (isHit && !drawBlack) {
        if (n.hand === 'rh') { activeRhFinger = n.fingering || ''; if (n.lyric) activeLyricChar = n.lyric; }
        else activeLhFinger = n.fingering || '';
      }
      const yBottom = fallH * (1.0 - Math.max(0.0, (n.t0 - currentTimeS) / lookaheadS));
      const yTop = fallH * (1.0 - Math.min(1.0, (n.t1 - currentTimeS) / lookaheadS));
      const barH = Math.max(10 * dpr, yBottom - yTop - 2 * dpr);
      const col = WF_COLORS[n.hand];

      n.pitches.forEach(mp => {
        const k = keys[mp];
        if (!k || k.black !== drawBlack) return;
        let keyFinger = n.fingering || '';
        if (keyFinger.includes('/')) {
          const parts = keyFinger.split('/');
          keyFinger = (mp === n.leadPitch) ? parts[parts.length - 1] : parts[0];
        }
        if (isHit) activeMidis.set(mp, { hand: n.hand, finger: keyFinger });

        const pad = k.black ? 1 * dpr : 2.2 * dpr;
        const x = k.x + pad, w = k.w - pad * 2;
        const grad = ctx.createLinearGradient(0, yTop, 0, yTop + barH);
        grad.addColorStop(0, isHit ? col.hitTop : col.top);
        grad.addColorStop(1, isHit ? col.hitBot : col.bot);
        ctx.save();
        if (isHit) { ctx.shadowColor = col.glow; ctx.shadowBlur = 18 * dpr; }
        ctx.globalAlpha = k.black ? 0.92 : 1.0;
        ctx.fillStyle = grad;
        wfRoundRect(ctx, x, yTop, w, barH, Math.min(6 * dpr, w / 2.4));
        ctx.fill();
        ctx.restore();
        // Inner highlight line
        ctx.fillStyle = 'rgba(255,255,255,0.35)';
        wfRoundRect(ctx, x + w * 0.18, yTop + 2 * dpr, w * 0.64, Math.max(1, 1.5 * dpr), dpr);
        ctx.fill();

        // Labels: lyric / jianpu at the head, finger badge at the bottom
        if (barH >= 18 * dpr && w >= 9 * dpr) {
          const fs = Math.max(8 * dpr, Math.min(13 * dpr, w * 0.62));
          let lbl = '';
          if (mp === n.leadPitch) lbl = (opts.lyrics && n.lyric) ? n.lyric : (opts.jianpu ? n.jianpu : (opts.names ? n.noteName : ''));
          if (opts.finger && keyFinger && barH >= 30 * dpr) {
            const r = Math.min(w * 0.42, 8 * dpr);
            const cx = x + w / 2, cy = yBottom - r - 4 * dpr;
            ctx.fillStyle = 'rgba(10,12,18,0.78)';
            ctx.beginPath(); ctx.arc(cx, cy, r, 0, Math.PI * 2); ctx.fill();
            ctx.fillStyle = '#fff';
            ctx.font = `800 ${Math.round(r * 1.25)}px sans-serif`;
            ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
            ctx.fillText(keyFinger, cx, cy + 0.5 * dpr);
            ctx.textBaseline = 'alphabetic';
            if (lbl && barH >= 48 * dpr) {
              ctx.fillStyle = 'rgba(8,10,16,0.85)';
              ctx.font = `700 ${Math.round(fs)}px sans-serif`;
              ctx.fillText(lbl, cx, cy - r - 4 * dpr);
            }
          } else if (lbl) {
            ctx.fillStyle = 'rgba(8,10,16,0.85)';
            ctx.font = `700 ${Math.round(fs)}px sans-serif`;
            ctx.textAlign = 'center';
            ctx.fillText(lbl, x + w / 2, yBottom - 5 * dpr);
          }
        }
      });
    });
  });

  // Coach banner (lyrics + current fingers)
  const lyrEl = document.getElementById('liveLyricText');
  const fngEl = document.getElementById('liveFingerText');
  if (lyrEl) {
    const pIdx = Math.floor(Math.max(0, activeMeasureIdx) / 4);
    const measures = scoreData.arrangements[currentDifficulty];
    const phraseChars = [];
    for (let mi = pIdx * 4; mi < Math.min(measures.length, (pIdx + 1) * 4); mi++) {
      measures[mi].right_hand.forEach(ev => { if (ev.lyric) phraseChars.push(ev.lyric); });
    }
    const phraseStr = phraseChars.join('');
    if (phraseStr) lyrEl.textContent = activeLyricChar ? `🎤「${activeLyricChar}」 ${phraseStr}` : `🎤 ${phraseStr}`;
    else lyrEl.textContent = `🎼 第 ${Math.max(1, activeMeasureIdx + 1)} 小节`;
  }
  if (fngEl) {
    const fmtF = (fStr) => {
      if (!fStr) return '—';
      if (fStr.includes('/')) return fStr.split('/').map(k => (FINGER_NAMES[k] || (k + '指')).replace(/[()（）]/g, ' ').trim().split(' ')[0]).join('+');
      return (FINGER_NAMES[fStr] || (fStr + '指')).split('(')[0];
    };
    fngEl.textContent = `🖐 右 ${fmtF(activeRhFinger)} · 左 ${fmtF(activeLhFinger)}`;
  }

  // Hit line glow
  const hl = ctx.createLinearGradient(0, fallH - 14 * dpr, 0, fallH);
  hl.addColorStop(0, 'rgba(232,179,90,0)');
  hl.addColorStop(1, 'rgba(232,179,90,0.22)');
  ctx.fillStyle = hl;
  ctx.fillRect(0, fallH - 14 * dpr, W, 14 * dpr);
  ctx.fillStyle = 'rgba(232,179,90,0.75)';
  ctx.fillRect(0, fallH - Math.max(1, 1.5 * dpr), W, Math.max(1, 1.5 * dpr));

  // Keyboard: white keys
  const kbTop = fallH;
  for (let mp = WF_MIDI_MIN; mp <= WF_MIDI_MAX; mp++) {
    const k = keys[mp];
    if (k.black) continue;
    const hit = activeMidis.get(mp);
    const g = ctx.createLinearGradient(0, kbTop, 0, H);
    if (hit) {
      const col = WF_COLORS[hit.hand];
      g.addColorStop(0, col.keyDeep); g.addColorStop(0.25, col.key); g.addColorStop(1, col.hitTop);
    } else {
      g.addColorStop(0, '#cfd3db'); g.addColorStop(0.08, '#f4f5f7'); g.addColorStop(1, '#ffffff');
    }
    ctx.fillStyle = g;
    wfRoundRect(ctx, k.x + 0.6 * dpr, kbTop, k.w - 1.2 * dpr, kbH - 1 * dpr, 4 * dpr);
    ctx.fill();
    ctx.fillStyle = 'rgba(0,0,0,0.10)';
    ctx.fillRect(k.x + 0.6 * dpr, H - 5 * dpr, k.w - 1.2 * dpr, 4 * dpr);
    if (hit && opts.finger && hit.finger) {
      const r = Math.min(ww * 0.38, 10 * dpr);
      const cx = k.x + k.w / 2, cy = H - r - 9 * dpr;
      ctx.fillStyle = 'rgba(10,12,18,0.85)';
      ctx.beginPath(); ctx.arc(cx, cy, r, 0, Math.PI * 2); ctx.fill();
      ctx.fillStyle = '#fff';
      ctx.font = `800 ${Math.round(r * 1.2)}px sans-serif`;
      ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
      ctx.fillText(hit.finger, cx, cy + 0.5 * dpr);
      ctx.textBaseline = 'alphabetic';
    } else if ((mp % 12) === 0) {
      ctx.fillStyle = '#8a92a3';
      ctx.font = `700 ${Math.round(Math.max(8 * dpr, Math.min(11 * dpr, ww * 0.42)))}px sans-serif`;
      ctx.textAlign = 'center';
      ctx.fillText(`C${Math.floor(mp / 12) - 1}`, k.x + k.w / 2, H - 9 * dpr);
    }
  }
  // Keyboard: black keys
  const bkH = kbH * 0.62;
  for (let mp = WF_MIDI_MIN; mp <= WF_MIDI_MAX; mp++) {
    const k = keys[mp];
    if (!k.black) continue;
    const hit = activeMidis.get(mp);
    const g = ctx.createLinearGradient(0, kbTop, 0, kbTop + bkH);
    if (hit) {
      const col = WF_COLORS[hit.hand];
      g.addColorStop(0, col.keyDeep); g.addColorStop(1, col.key);
    } else {
      g.addColorStop(0, '#05060a'); g.addColorStop(0.85, '#2a2f3a'); g.addColorStop(1, '#151820');
    }
    ctx.save();
    ctx.shadowColor = 'rgba(0,0,0,0.5)'; ctx.shadowBlur = 4 * dpr; ctx.shadowOffsetY = 2 * dpr;
    ctx.fillStyle = g;
    wfRoundRect(ctx, k.x, kbTop - 1 * dpr, k.w, bkH, 3 * dpr);
    ctx.fill();
    ctx.restore();
    if (!hit) {
      ctx.fillStyle = 'rgba(255,255,255,0.10)';
      ctx.fillRect(k.x + k.w * 0.2, kbTop + bkH - 7 * dpr, k.w * 0.6, Math.max(1, 1.5 * dpr));
    } else if (opts.finger && hit.finger) {
      ctx.fillStyle = '#fff';
      ctx.font = `800 ${Math.round(Math.max(8 * dpr, Math.min(11 * dpr, bw * 0.75)))}px sans-serif`;
      ctx.textAlign = 'center';
      ctx.fillText(hit.finger, k.x + k.w / 2, kbTop + bkH - 7 * dpr);
    }
  }
  // Top shadow on keyboard
  const ks = ctx.createLinearGradient(0, kbTop, 0, kbTop + 8 * dpr);
  ks.addColorStop(0, 'rgba(0,0,0,0.35)'); ks.addColorStop(1, 'rgba(0,0,0,0)');
  ctx.fillStyle = ks;
  ctx.fillRect(0, kbTop, W, 8 * dpr);
}

function animLoop(ts) {
  if (isPlaying && scoreData) {
    const dt = ((ts - lastFrameTs) / 1000.0) * playSpeed;
    lastFrameTs = ts;
    currentTimeS += dt;

    const beatDur = scoreData.beat_dur_s;
    const curBeatIdx = Math.floor(currentTimeS / beatDur);
    if (curBeatIdx !== lastMetroBeat && curBeatIdx >= 0) {
      lastMetroBeat = curBeatIdx;
      playMetronomeClick((curBeatIdx % 4) === 0);
    }

    flatNotes.forEach(n => {
      if (!triggeredSet.has(n.id) && currentTimeS >= n.t0 && currentTimeS < n.t1) {
        triggeredSet.add(n.id);
        const durPlay = (n.t1 - n.t0) / playSpeed;
        const pedPlay = ((n.pedalEndS || n.t1) - n.t0) / playSpeed;
        n.pitches.forEach(mp => playPianoNoteWebAudio(mp, durPlay, n.velocity, n.hand, pedPlay));
      }
    });

    let loopStartS = 0.0, loopEndS = totalDurationS;
    if (abLoopMode > 0 && loopRangeS) {
      loopStartS = loopRangeS[0];
      loopEndS = loopRangeS[1];
    }
    if (currentTimeS >= loopEndS) {
      currentTimeS = loopStartS;
      triggeredSet.clear();
      flatNotes.forEach(n => { if (n.t0 < currentTimeS - 0.02) triggeredSet.add(n.id); });
      lastMetroBeat = -1;
      syncOrigAudioPlayback();
    }
    updateProgressUI();
    highlightActiveSheetElements();
    drawWaterfall();
  }
  requestAnimationFrame(animLoop);
}

function setDifficulty(d) {
  currentDifficulty = d;
  document.getElementById('diff_easy').classList.toggle('on', d === 'easy');
  document.getElementById('diff_original').classList.toggle('on', d === 'original');
  buildFlatTimeline();
  renderSvgSheet();
  drawWaterfall();
  updateMetaBadge();
  updateExportLinks();
}

async function setKeyMode(km) {
  currentKeyMode = km;
  document.getElementById('key_orig_key').classList.toggle('on', km === 'orig_key');
  document.getElementById('key_c_major').classList.toggle('on', km === 'c_major');
  await fetchScore();
}

function setViewMode(vm, isAutoCollapse = false) {
  currentViewMode = vm;
  if (!isAutoCollapse && window.innerWidth >= 620) {
    preferredUnfoldedView = vm;
    lastAutoCollapsedFromBook = false;
  }
  ['split', 'book', 'sheet', 'waterfall'].forEach(k => {
    const el = document.getElementById(`view_${k}`);
    if (el) el.classList.toggle('on', k === vm);
  });
  const vp = document.getElementById('mainViewport');
  if (vp) {
    vp.className = `viewport mode-${vm}`;
    if (vm === 'split' || vm === 'book') {
      vp.style.setProperty('--split-pct', `${splitPct[vm] || 50}%`);
    }
  }
  const divider = document.getElementById('splitDivider');
  if (divider) divider.style.display = (vm === 'split' || vm === 'book') ? 'flex' : 'none';
  document.getElementById('sheetPane').style.display = (vm === 'waterfall') ? 'none' : 'block';
  document.getElementById('waterfallPane').style.display = (vm === 'sheet') ? 'none' : 'flex';
  evaluateFoldablePosture(true);
  renderSvgSheet();
  resizeCanvas();
  drawWaterfall();
}

function setBarsPerRow(n) {
  userBarsPerRow = n;
  [0, 2, 3, 4].forEach(v => {
    const el = document.getElementById(`bars_${v}`);
    if (el) el.classList.toggle('on', v === n);
  });
  renderSvgSheet();
}

function evaluateFoldablePosture(skipModeSwitch = false) {
  const w = window.innerWidth || 800;
  const h = window.innerHeight || 600;
  const ratio = w / Math.max(1, h);
  const isFoldedPosture = Boolean(
    (navigator.devicePosture && navigator.devicePosture.type === 'folded') ||
    (window.matchMedia && window.matchMedia('(vertical-viewport-segments: 2)').matches)
  );
  const isUnfoldedSquareish = (w >= 620 && w <= 1080 && ratio >= 0.68 && ratio <= 1.48);

  const viewBookBtn = document.getElementById('view_book');
  if (viewBookBtn) viewBookBtn.style.display = (w < 620) ? 'none' : '';

  if (!skipModeSwitch) {
    if (w < 620 && currentViewMode === 'book') {
      lastAutoCollapsedFromBook = true;
      setViewMode('split', true);
      return;
    } else if (w >= 620 && lastAutoCollapsedFromBook && preferredUnfoldedView === 'book') {
      lastAutoCollapsedFromBook = false;
      setViewMode('book', true);
      return;
    }
  }

  if (isFoldedPosture && !userCustomSplit && currentViewMode === 'split') {
    splitPct.split = 50;
    const vp = document.getElementById('mainViewport');
    if (vp) vp.style.setProperty('--split-pct', '50%');
  }

  const badge = document.getElementById('foldPostureBadge');
  if (badge) {
    if (w < 620) {
      badge.textContent = '📱 外屏便携';
    } else if (isFoldedPosture) {
      badge.textContent = '💻 悬停谱架 · 50:50';
    } else if (isUnfoldedSquareish) {
      badge.textContent = currentViewMode === 'book' ? '📖 折叠内屏 · 双页对开' : '📖 折叠内屏 · 大屏谱架';
    } else {
      badge.textContent = currentViewMode === 'book' ? '◫ 双栏对照' : '🖥️ 宽屏谱架';
    }
  }
}

function initSplitDividerDrag() {
  const divider = document.getElementById('splitDivider');
  const vp = document.getElementById('mainViewport');
  if (!divider || !vp) return;
  let dragging = false;
  let lastTapTs = 0;

  const snapToCenter = () => {
    if (currentViewMode !== 'split' && currentViewMode !== 'book') return;
    splitPct[currentViewMode] = 50;
    userCustomSplit = true;
    vp.style.setProperty('--split-pct', '50%');
    renderSvgSheet();
    resizeCanvas();
    drawWaterfall();
  };

  divider.addEventListener('dblclick', snapToCenter);
  divider.addEventListener('pointerdown', (e) => {
    const now = performance.now();
    if (now - lastTapTs < 300) {
      snapToCenter();
      lastTapTs = 0;
      return;
    }
    lastTapTs = now;
    if (currentViewMode !== 'split' && currentViewMode !== 'book') return;
    dragging = true;
    userCustomSplit = true;
    divider.classList.add('dragging');
    try { divider.setPointerCapture(e.pointerId); } catch (_) {}
  });

  divider.addEventListener('pointermove', (e) => {
    if (!dragging) return;
    const rect = vp.getBoundingClientRect();
    let pct = currentViewMode === 'book'
      ? ((e.clientX - rect.left) / Math.max(1, rect.width)) * 100
      : ((e.clientY - rect.top) / Math.max(1, rect.height)) * 100;
    pct = Math.max(26, Math.min(74, Math.round(pct * 2) / 2));
    splitPct[currentViewMode] = pct;
    vp.style.setProperty('--split-pct', `${pct}%`);
    resizeCanvas();
    drawWaterfall();
  });

  const endDrag = (e) => {
    if (!dragging) return;
    dragging = false;
    divider.classList.remove('dragging');
    try { divider.releasePointerCapture(e.pointerId); } catch (_) {}
    renderSvgSheet();
    resizeCanvas();
    drawWaterfall();
  };
  divider.addEventListener('pointerup', endDrag);
  divider.addEventListener('pointercancel', endDrag);
}

function toggleOpt(k) {
  opts[k] = !opts[k];
  document.getElementById(`tog_${k}`).classList.toggle('on', opts[k]);
  renderSvgSheet();
  drawWaterfall();
}

function setHandMode(hm) {
  handMode = hm;
  ['both', 'rh', 'lh'].forEach(k => document.getElementById(`hand_${k}`).classList.toggle('on', k === hm));
  drawWaterfall();
}

function setSpeed(val) { playSpeed = parseFloat(val); }

// ============================================================================
// Multi-Format Score Importer (.musicxml, .xml, .mid, .midi, .pianoscore.json)
// ============================================================================
function openImportModal() {
  renderLibraryManagerList();
  renderLanDevices();
  openModal('importModal');
  startLanDeviceDiscovery();
}

function renderLibraryManagerList() {
  const box = document.getElementById('libraryListContainer');
  const ids = Object.keys(localStore);
  document.getElementById('libCountLabel').textContent = String(ids.length);
  box.innerHTML = '';
  ids.forEach(id => {
    const item = localStore[id];
    const isCustom = Boolean(userCustomStore[id]);
    const row = document.createElement('div');
    row.className = 'lib-row';
    const titleSpan = document.createElement('span');
    titleSpan.style.cursor = 'pointer';
    titleSpan.style.color = (id === currentSongId) ? '#f5d08e' : '#eef1f7';
    if (id === currentSongId) row.style.borderColor = 'rgba(232,179,90,.5)';
    titleSpan.style.fontWeight = (id === currentSongId) ? '700' : '500';
    titleSpan.textContent = `${isCustom ? '⭐ ' : '♪ '}${item.raw?.title || id} (${item.raw?.key?.key_name || 'C'}, ${Math.round(item.raw?.bpm || 90)} BPM)`;
    titleSpan.onclick = () => {
      currentSongId = id;
      document.getElementById('songSelect').value = id;
      closeModal('importModal');
      fetchScore();
    };
    row.appendChild(titleSpan);

    const btnWrap = document.createElement('div');
    btnWrap.style.display = 'flex';
    btnWrap.style.gap = '6px';
    if (isCustom) {
      const delBtn = document.createElement('button');
      delBtn.className = 'btn';
      delBtn.style.padding = '3px 7px';
      delBtn.style.color = '#f43f5e';
      delBtn.textContent = '删除';
      delBtn.onclick = () => {
        delete userCustomStore[id];
        delete localStore[id];
        savePersistedUserLibrary();
        refreshSongSelector();
        fetchScore();
      };
      btnWrap.appendChild(delBtn);
    }
    row.appendChild(btnWrap);
    box.appendChild(row);
  });
}

function registerImportedBundle(songId, rawScore, cMajorScore) {
  const bundle = {
    raw: rawScore,
    c_major: cMajorScore || transposeScoreClientSide(rawScore)
  };
  userCustomStore[songId] = bundle;
  localStore[songId] = bundle;
  savePersistedUserLibrary();
  refreshSongSelector(songId);
  closeModal('importModal');
  fetchScore();
}

async function handleScoreFileImport(inputEl) {
  if (!inputEl.files || inputEl.files.length === 0) return;
  const file = inputEl.files[0];
  const name = file.name;
  const lower = name.toLowerCase();

  try {
    if (lower.endsWith('.json')) {
      const text = await file.text();
      const obj = JSON.parse(text);
      const sid = obj.id || ('import_' + Date.now());
      if (obj.raw && obj.raw.arrangements) {
        registerImportedBundle(sid, obj.raw, obj.c_major);
      } else if (obj.arrangements) {
        registerImportedBundle(sid, obj, null);
      } else {
        alert('JSON 文件格式无法识别，请选择 .pianoscore.json 或 score_data.json');
      }
      return;
    }

    // Prefer lossless Python server parser when connected to backend
    if (window.location.protocol.startsWith('http') && !window.PianoScoreNative) {
      try {
        const fd = new FormData();
        fd.append('file', file);
        const res = await fetch('/api/import_score_file', { method: 'POST', body: fd });
        if (res.ok) {
          const data = await res.json();
          if (data && data.score) {
            registerImportedBundle(data.song_id || ('score_' + Date.now()), data.score, data.c_major);
            return;
          }
        }
      } catch (_) {}
    }

    const baseTitle = name.replace(/\\.[^.]+$/, '');
    if (lower.endsWith('.mxl')) {
      const buf = await file.arrayBuffer();
      const xmlText = await unpackMxlZipBufferJS(buf);
      const raw = parseMusicXMLToScore(xmlText, baseTitle);
      registerImportedBundle('mxl_' + Date.now(), raw, null);
    } else if (lower.endsWith('.musicxml') || lower.endsWith('.xml')) {
      const text = await file.text();
      const raw = parseMusicXMLToScore(text, baseTitle);
      registerImportedBundle('xml_' + Date.now(), raw, null);
    } else if (lower.endsWith('.mid') || lower.endsWith('.midi')) {
      const buf = await file.arrayBuffer();
      const raw = parseMidiToScore(buf, baseTitle, null);
      registerImportedBundle('mid_' + Date.now(), raw, null);
    } else if (lower.endsWith('.abc')) {
      const text = await file.text();
      const raw = parseAbcToScoreJS(text, baseTitle);
      registerImportedBundle('abc_' + Date.now(), raw, null);
    } else {
      alert('请选择 .mxl, .musicxml, .xml, .mid, .midi, .abc 或 .json 格式的谱面文件');
    }
  } catch (err) {
    alert('导入谱面出错: ' + (err.message || err));
  } finally {
    inputEl.value = '';
  }
}

function helperToNnJp(mp, relTonic, useFlats = false) {
  const jpMap = {0:'1',1:'#1',2:'2',3:'b3',4:'3',5:'4',6:'#4',7:'5',8:'#5',9:'6',10:'b7',11:'7'};
  const pc = ((mp % 12) + 12) % 12;
  const oct = Math.floor(mp / 12) - 1;
  const rel = mp - (60 + relTonic);
  const rOct = Math.floor(rel / 12);
  const deg = ((rel - rOct * 12) % 12 + 12) % 12;
  let jp = jpMap[deg];
  if (rOct > 0) jp += "'".repeat(Math.min(2, rOct));
  else if (rOct < 0) jp += ",".repeat(Math.min(2, -rOct));
  const names = useFlats ? PC_FLAT : PC_SHARP;
  return [`${names[pc]}${oct}`, jp];
}

async function unpackMxlZipBufferJS(arrayBuf) {
  const u8 = new Uint8Array(arrayBuf);
  if (u8.length < 4 || u8[0] !== 0x50 || u8[1] !== 0x4B) {
    return new TextDecoder('utf-8').decode(u8);
  }
  const dv = new DataView(arrayBuf);
  let pos = 0;
  const entries = [];
  while (pos + 30 <= u8.length && dv.getUint32(pos, true) === 0x04034b50) {
    const method = dv.getUint16(pos + 8, true);
    const compSize = dv.getUint32(pos + 18, true);
    const nameLen = dv.getUint16(pos + 26, true);
    const extraLen = dv.getUint16(pos + 28, true);
    const nameBytes = u8.subarray(pos + 30, pos + 30 + nameLen);
    const entryName = new TextDecoder('utf-8').decode(nameBytes);
    const dataStart = pos + 30 + nameLen + extraLen;
    const compData = u8.subarray(dataStart, dataStart + compSize);
    entries.push({ name: entryName, method, compData });
    pos = dataStart + compSize;
  }
  const xmlEntry = entries.find(e => !e.name.startsWith('META-INF/') && /\\.(musicxml|xml)$/i.test(e.name));
  if (!xmlEntry) throw new Error('.mxl 压缩包中未找到有效的 MusicXML 内容');
  if (xmlEntry.method === 0) {
    return new TextDecoder('utf-8').decode(xmlEntry.compData);
  }
  if (xmlEntry.method === 8 && typeof DecompressionStream !== 'undefined') {
    const ds = new DecompressionStream('deflate-raw');
    const writer = ds.writable.getWriter();
    writer.write(xmlEntry.compData);
    writer.close();
    const outBuf = await new Response(ds.readable).arrayBuffer();
    return new TextDecoder('utf-8').decode(outBuf);
  }
  throw new Error('当前浏览器不支持离线解压该 .mxl 算法，请连接电脑服务端导入');
}

const VALID_SLOTS_16_JS = new Set([1, 2, 3, 4, 6, 8, 12, 16]);

function clampHandPitchesJS(pitches, isRh) {
  if (!pitches || !pitches.length) return [];
  let uniq = Array.from(new Set(pitches.map(p => Math.round(p)))).sort((a, b) => a - b);
  if (isRh) {
    let lead = uniq[uniq.length - 1];
    while (lead > 86) { uniq = uniq.map(p => p - 12); lead = uniq[uniq.length - 1]; }
    while (lead < 57) { uniq = uniq.map(p => p + 12); lead = uniq[uniq.length - 1]; }
    let within = uniq.filter(p => (lead - p) <= 12 && p >= 55);
    if (within.length > 3) within = [within[0], within[within.length - 2], within[within.length - 1]];
    return within.length ? within : [lead];
  } else {
    let bass = uniq[0];
    while (bass < 34) { uniq = uniq.map(p => p + 12); bass = uniq[0]; }
    while (bass > 57) { uniq = uniq.map(p => p - 12); bass = uniq[0]; }
    let within = uniq.filter(p => (p - bass) <= 12 && p <= 64);
    if (within.length > 3) within = [within[0], within[1], within[within.length - 1]];
    return within.length ? within : [bass];
  }
}

function slotsToMeasureEventsJS(slots, relTonic, useFlats, isRh) {
  const events = [];
  let sCur = 0;
  const keyOf = (c) => (c && c.pitches && c.pitches.length) ? `${c.pitches.join(',')}|${c.oid}` : '';
  while (sCur < 16) {
    const cell = slots[sCur];
    const k0 = keyOf(cell);
    let maxLen = (sCur < 8) ? (8 - sCur) : (16 - sCur);
    if (sCur === 0 && slots.every(c => keyOf(c) === k0)) maxLen = 16;
    if (sCur % 2 === 1) maxLen = Math.min(maxLen, (sCur % 4 === 1) ? 2 : 1);
    let runLen = 1;
    while (runLen < maxLen && keyOf(slots[sCur + runLen]) === k0) runLen++;
    while (!VALID_SLOTS_16_JS.has(runLen) && runLen > 1) runLen--;
    const beatPos = +(sCur * 0.25).toFixed(4);
    const durBeats = +(runLen * 0.25).toFixed(4);
    if (!k0) {
      events.push({ is_rest: true, beat_start: beatPos, duration_beats: durBeats, pitches: [] });
    } else {
      const pList = clampHandPitchesJS(cell.pitches, isRh);
      const leadP = pList[pList.length - 1];
      const [nn, jp] = helperToNnJp(leadP, relTonic, useFlats);
      let fNum = 3, fLbl = '3';
      if (!isRh) {
        if (pList.length === 1) {
          fNum = pList[0] <= 46 ? 5 : (pList[0] <= 53 ? 2 : 1);
          fLbl = String(fNum);
        } else if (pList.length === 2) {
          fNum = 5; fLbl = '5/1';
        } else {
          fNum = 5; fLbl = '5/2/1';
        }
      }
      const evObj = {
        is_rest: false, beat_start: beatPos, duration_beats: durBeats,
        pitches: pList, lead_pitch: leadP, note_name: nn, jianpu: jp,
        fingering: fNum, fingering_label: fLbl, velocity: cell.vel || (isRh ? 80 : 62)
      };
      if (isRh) {
        evObj.is_interlude = Boolean(cell.isInst);
        evObj.lyric = cell.lyric || '';
      }
      events.push(evObj);
    }
    sCur += runLen;
  }
  return events;
}

function buildEasyLhFromChordsJS(ch1, ch2, relTonic, useFlats) {
  const evs = [];
  [ch1, ch2].forEach((ch, hi) => {
    const b0 = hi * 2.0;
    const bpc = (typeof ch.bass_pc === 'number') ? ch.bass_pc : ch.root_pc;
    let bm = 36 + bpc;
    if (bm < 38) bm += 12;
    const fm = bm + 7;
    [[0.0, bm, 5, 62], [1.0, fm, 1, 56]].forEach(([off, mp, fn, vl]) => {
      const [nn, jp] = helperToNnJp(mp, relTonic, useFlats);
      evs.push({
        is_rest: false, beat_start: b0 + off, duration_beats: 1.0,
        pitches: [mp], lead_pitch: mp, note_name: nn, jianpu: jp,
        fingering: fn, fingering_label: String(fn), velocity: vl
      });
    });
  });
  return evs;
}

function inferChordFromPcsJS(pcWeights, bassHint, useFlats) {
  const names = useFlats ? PC_FLAT : PC_SHARP;
  const sumW = pcWeights.reduce((a, b) => a + b, 0);
  if (sumW < 1e-6) {
    const rpc = (bassHint !== null && bassHint !== undefined) ? bassHint : 0;
    return { symbol: names[rpc], root_pc: rpc, bass_pc: rpc, quality: 'maj', intervals: [0, 4, 7] };
  }
  const maxW = Math.max(...pcWeights, 1e-6);
  const templates = [
    ['maj', [0, 4, 7], 0], ['min', [0, 3, 7], 0],
    ['maj7', [0, 4, 7, 11], -0.06], ['m7', [0, 3, 7, 10], -0.05],
    ['7', [0, 4, 7, 10], -0.07], ['sus4', [0, 5, 7], -0.1]
  ];
  let bestSc = -1e9, bestCh = null;
  for (let r = 0; r < 12; r++) {
    templates.forEach(([q, ivs, bias]) => {
      const ivSet = new Set(ivs.map(iv => (r + iv) % 12));
      let inS = 0, outS = 0;
      for (let p = 0; p < 12; p++) {
        if (ivSet.has(p)) inS += pcWeights[p] / maxW;
        else outS += (pcWeights[p] / maxW) * 0.22;
      }
      inS /= ivs.length;
      const bBonus = (bassHint === r) ? 0.22 : 0;
      const sc = inS - outS + bBonus + bias;
      if (sc > bestSc) {
        bestSc = sc;
        const bp = (bassHint !== null && bassHint !== undefined && ivSet.has(bassHint) && bassHint !== r) ? bassHint : r;
        const qSuffix = q === 'maj' ? '' : (q === 'min' ? 'm' : q);
        const sym = names[r] + qSuffix + (bp !== r ? `/${names[bp]}` : '');
        bestCh = { symbol: sym, root_pc: r, bass_pc: bp, quality: q, intervals: ivs };
      }
    });
  }
  return bestCh;
}

function parseMusicXMLToScore(xmlText, fallbackTitle) {
  const parser = new DOMParser();
  const doc = parser.parseFromString(xmlText, 'application/xml');
  const titleNode = doc.querySelector('work-title, movement-title, credit-words');
  const title = (titleNode && titleNode.textContent.trim()) ? titleNode.textContent.trim() : fallbackTitle;
  const fifthsNode = doc.querySelector('key > fifths');
  const fifths = fifthsNode ? parseInt(fifthsNode.textContent.trim(), 10) : 0;
  const modeNode = doc.querySelector('key > mode');
  const isMinor = modeNode ? modeNode.textContent.trim().toLowerCase().startsWith('min') : false;
  const soundNode = doc.querySelector('sound[tempo]');
  const bpm = Math.min(188, Math.max(44, soundNode ? parseFloat(soundNode.getAttribute('tempo')) : 92));
  const beatDurS = 60.0 / bpm;

  const fifthsToTonic = {'0':0, '1':7, '2':2, '3':9, '4':4, '5':11, '6':6, '-1':5, '-2':10, '-3':3, '-4':8, '-5':1, '-6':6};
  const relTonic = fifthsToTonic[String(fifths)] ?? 0;
  const tonicPc = isMinor ? (relTonic + 9) % 12 : relTonic;
  const useFlats = fifths < 0;
  const names = useFlats ? PC_FLAT : PC_SHARP;

  const parts = Array.from(doc.querySelectorAll('score-partwise > part, part'));
  if (!parts.length) throw new Error('MusicXML 未包含有效声部');
  const rhPart = parts[0];
  const lhPart = parts.length >= 2 ? parts[1] : null;
  const rhMNodes = Array.from(rhPart.querySelectorAll(':scope > measure')).slice(0, 200);
  const lhMNodes = lhPart ? Array.from(lhPart.querySelectorAll(':scope > measure')).slice(0, 200) : [];

  let div1 = 4, div2 = 4, oidSeq = 1;
  const origMeasures = [], easyMeasures = [], sections = [];

  function extractMeasurePart(mNode, curDiv, forceHand) {
    const dNode = mNode.querySelector('attributes > divisions');
    if (dNode && parseInt(dNode.textContent.trim(), 10) > 0) curDiv = parseInt(dNode.textContent.trim(), 10);
    let tick = 0, lastRhT = 0, lastLhT = 0, lastRhOid = 0, lastLhOid = 0;
    const rhN = [], lhN = [];
    Array.from(mNode.children).forEach(ch => {
      if (ch.tagName === 'backup') {
        tick = Math.max(0, tick - parseInt(ch.querySelector('duration')?.textContent || '0', 10));
      } else if (ch.tagName === 'forward') {
        tick += parseInt(ch.querySelector('duration')?.textContent || '0', 10);
      } else if (ch.tagName === 'note') {
        if (ch.querySelector('grace')) return;
        const isRest = Boolean(ch.querySelector('rest'));
        const isChord = Boolean(ch.querySelector('chord'));
        const durTicks = parseInt(ch.querySelector('duration')?.textContent || String(curDiv), 10);
        const durBeats = Math.max(0.25, durTicks / curDiv);
        const staffTxt = ch.querySelector('staff')?.textContent.trim() || '';
        let mp = 60;
        if (!isRest) {
          const step = ch.querySelector('pitch > step')?.textContent.trim() || 'C';
          const oct = parseInt(ch.querySelector('pitch > octave')?.textContent || '4', 10);
          const alt = parseFloat(ch.querySelector('pitch > alter')?.textContent || '0');
          mp = (oct + 1) * 12 + (STEP_SEMI[step] ?? 0) + Math.round(alt);
        }
        const hand = forceHand || (staffTxt === '2' ? 'lh' : (staffTxt === '1' ? 'rh' : (!isRest && mp < 58 ? 'lh' : 'rh')));
        const lyrNode = ch.querySelector('lyric > text');
        const lyr = (lyrNode && !/^[0-9#b',.\\-]+$/.test(lyrNode.textContent.trim())) ? lyrNode.textContent.trim() : '';
        if (isChord) {
          const b0 = (hand === 'rh' ? lastRhT : lastLhT) / curDiv;
          const oid = hand === 'rh' ? lastRhOid : lastLhOid;
          if (!isRest) (hand === 'rh' ? rhN : lhN).push({ b0, dur: durBeats, mp, oid, lyr });
        } else {
          const b0 = tick / curDiv;
          const oid = ++oidSeq;
          if (hand === 'rh') { lastRhT = tick; lastRhOid = oid; } else { lastLhT = tick; lastLhOid = oid; }
          if (!isRest) (hand === 'rh' ? rhN : lhN).push({ b0, dur: durBeats, mp, oid, lyr });
          tick += durTicks;
        }
      }
    });
    return [curDiv, rhN, lhN];
  }

  rhMNodes.forEach((mNode, mIdx) => {
    const r1 = extractMeasurePart(mNode, div1, lhPart ? 'rh' : null);
    div1 = r1[0];
    let lhAll = r1[2];
    if (lhPart && mIdx < lhMNodes.length) {
      const r2 = extractMeasurePart(lhMNodes[mIdx], div2, 'lh');
      div2 = r2[0];
      lhAll = lhAll.concat(r2[2]);
    }
    const rhB = Array.from({ length: 16 }, () => []);
    const lhB = Array.from({ length: 16 }, () => []);
    r1[1].forEach(n => {
      const s0 = Math.round(n.b0 * 4), ds = Math.max(1, Math.round(n.dur * 4));
      for (let s = Math.max(0, s0); s < Math.min(16, s0 + ds); s++) rhB[s].push(Object.assign({}, n, { head: s === Math.max(0, s0) }));
    });
    lhAll.forEach(n => {
      const s0 = Math.round(n.b0 * 4), ds = Math.max(1, Math.round(n.dur * 4));
      for (let s = Math.max(0, s0); s < Math.min(16, s0 + ds); s++) lhB[s].push(n);
    });
    const rhOrigS = new Array(16).fill(null), rhEasyS = new Array(16).fill(null), lhOrigS = new Array(16).fill(null);
    for (let k = 0; k < 16; k++) {
      if (rhB[k].length) {
        const sr = rhB[k].sort((a, b) => a.mp - b.mp);
        const pl = clampHandPitchesJS(sr.map(x => x.mp), true);
        const lyr = (sr.find(x => x.head && x.lyr) || {}).lyr || '';
        rhOrigS[k] = { pitches: pl, oid: sr[0].oid * 13 + sr[sr.length - 1].oid, vel: 80, lyric: lyr };
        rhEasyS[k] = { pitches: [pl[pl.length - 1]], oid: sr[sr.length - 1].oid, vel: 80, lyric: lyr };
      }
      if (lhB[k].length) {
        const sl = lhB[k].sort((a, b) => a.mp - b.mp);
        lhOrigS[k] = { pitches: clampHandPitchesJS(sl.map(x => x.mp), false), oid: sl[0].oid * 13 + sl[sl.length - 1].oid, vel: 64 };
      }
    }
    const barChords = [0, 1].map(hb => {
      const pcW = new Array(12).fill(0);
      const bCands = [];
      for (let k = hb * 8; k < (hb + 1) * 8; k++) {
        rhB[k].forEach(x => { pcW[((x.mp % 12) + 12) % 12] += 1.0; });
        lhB[k].forEach(x => { pcW[((x.mp % 12) + 12) % 12] += 1.3; bCands.push(x.mp); });
      }
      const bh = bCands.length ? (((Math.min(...bCands) % 12) + 12) % 12) : null;
      return Object.assign({ beat: hb * 2.0 }, inferChordFromPcsJS(pcW, bh, useFlats));
    });

    const rhOrigEvs = slotsToMeasureEventsJS(rhOrigS, relTonic, useFlats, true);
    const rhEasyEvs = slotsToMeasureEventsJS(rhEasyS, relTonic, useFlats, true);
    const lhEasyEvs = buildEasyLhFromChordsJS(barChords[0], barChords[1], relTonic, useFlats);
    const lhOrigEvs = lhOrigS.some(Boolean) ? slotsToMeasureEventsJS(lhOrigS, relTonic, useFlats, false) : JSON.parse(JSON.stringify(lhEasyEvs));

    const smarker = mIdx === 0 ? '主题 Theme A' : (mIdx % 16 === 0 ? `段落 Section ${String.fromCharCode(65 + Math.min(7, mIdx >> 4))}` : '');
    const stype = mIdx === 0 ? 'intro' : (((mIdx >> 4) % 2 === 1) ? 'chorus' : 'verse');
    const dyn = mIdx === 0 ? 'mp' : (stype === 'chorus' ? 'f' : 'mf');
    const barT0 = +(mIdx * 4.0 * beatDurS).toFixed(4);
    if (smarker) sections.push({ measure: mIdx + 1, time_s: barT0, type: stype, label: smarker, dynamic: dyn });

    origMeasures.push({ measure_number: mIdx + 1, start_time_s: barT0, section_type: stype, section_marker: smarker, dynamic: dyn, pedal: true, chords: barChords, right_hand: rhOrigEvs, left_hand: lhOrigEvs });
    easyMeasures.push({ measure_number: mIdx + 1, start_time_s: barT0, section_type: stype, section_marker: smarker, dynamic: dyn, pedal: true, chords: JSON.parse(JSON.stringify(barChords)), right_hand: rhEasyEvs, left_hand: lhEasyEvs });
  });

  assignErgonomicRhFingeringDpJS(origMeasures);
  assignErgonomicRhFingeringDpJS(easyMeasures);
  return {
    title, schema_version: 4, bpm, beat_dur_s: beatDurS, first_beat_s: 0.0, n_measures: origMeasures.length,
    sections,
    key: {
      tonic_pc: tonicPc, rel_major_tonic_pc: relTonic, mode: isMinor ? 'minor' : 'major',
      fifths, use_flats: useFlats,
      key_name: `${names[tonicPc]} ${isMinor ? 'Minor' : 'Major'}`, tonic_name: names[relTonic]
    },
    arrangements: { easy: easyMeasures, original: origMeasures }
  };
}

function parseMidiToScore(arrayBuf, fallbackTitle, pop909Extra = null) {
  const bytes = new Uint8Array(arrayBuf);
  let pos = 0;
  function rU32() { const v = (bytes[pos]<<24)|(bytes[pos+1]<<16)|(bytes[pos+2]<<8)|bytes[pos+3]; pos+=4; return v>>>0; }
  function rU16() { const v = (bytes[pos]<<8)|bytes[pos+1]; pos+=2; return v; }
  function rVar() {
    let v = 0;
    while (pos < bytes.length) {
      const b = bytes[pos++];
      v = (v << 7) | (b & 0x7F);
      if ((b & 0x80) === 0) break;
    }
    return v;
  }

  rU32(); const hdrLen = rU32(); rU16();
  const nTracks = rU16();
  const tpq = rU16() || 480;
  pos = 8 + hdrLen;

  const tracks = [];
  const tempos = [];
  let keyFifths = null, keyMinor = false;

  for (let t = 0; t < nTracks; t++) {
    if (pos + 8 > bytes.length) break;
    const cid = String.fromCharCode(bytes[pos], bytes[pos+1], bytes[pos+2], bytes[pos+3]);
    pos += 4;
    const trkLen = rU32();
    const trkEnd = Math.min(bytes.length, pos + trkLen);
    if (cid !== 'MTrk') { pos = trkEnd; continue; }

    let tick = 0, runningStatus = 0, tName = '';
    const active = new Map();
    const notes = [];

    while (pos < trkEnd) {
      tick += rVar();
      if (pos >= trkEnd) break;
      let st = bytes[pos];
      if (st < 0x80) { st = runningStatus; } else { pos++; if (st < 0xF0) runningStatus = st; }
      const hi = st & 0xF0, ch = st & 0x0F;
      if (hi === 0x90 || hi === 0x80) {
        const mp = bytes[pos++], vel = bytes[pos++];
        if (ch === 9) continue;
        const k = `${ch}_${mp}`;
        if (hi === 0x90 && vel > 0) {
          if (active.has(k)) {
            const prev = active.get(k);
            if (tick > prev[0]) notes.push({ tick0: prev[0], durTicks: tick - prev[0], mp, vel: prev[1] });
          }
          active.set(k, [tick, vel]);
        } else if (active.has(k)) {
          const prev = active.get(k);
          active.delete(k);
          if (tick > prev[0]) notes.push({ tick0: prev[0], durTicks: tick - prev[0], mp, vel: prev[1] });
        }
      } else if (hi === 0xA0 || hi === 0xB0 || hi === 0xE0) {
        pos += 2;
      } else if (hi === 0xC0 || hi === 0xD0) {
        pos += 1;
      } else if (st === 0xFF) {
        const metaType = bytes[pos++];
        const mLen = rVar();
        if (metaType === 0x03 && !tName) {
          tName = new TextDecoder('utf-8', { fatal: false }).decode(bytes.subarray(pos, pos + mLen)).trim();
        } else if (metaType === 0x51 && mLen === 3) {
          const mpqn = (bytes[pos]<<16)|(bytes[pos+1]<<8)|bytes[pos+2];
          if (mpqn > 0) tempos.push(60000000.0 / mpqn);
        } else if (metaType === 0x59 && mLen >= 2 && keyFifths === null) {
          const sf = bytes[pos] > 127 ? bytes[pos] - 256 : bytes[pos];
          if (sf >= -7 && sf <= 7) { keyFifths = sf; keyMinor = (bytes[pos + 1] === 1); }
        }
        pos += mLen;
      } else if (st === 0xF0 || st === 0xF7) {
        pos += rVar();
      } else {
        pos++;
      }
    }
    tracks.push({ name: tName, notes });
    pos = trkEnd;
  }

  tempos.sort((a, b) => a - b);
  let bpm = tempos.length ? tempos[Math.floor(tempos.length / 2)] : 96.0;
  if (!pop909Extra) {
    if (bpm < 52) bpm *= 2;
    else if (bpm > 168) bpm *= 0.5;
  }
  bpm = Math.round(bpm * 10) / 10;
  const beatDurS = 60.0 / bpm;
  const noteTracks = tracks.filter(t => t.notes.length > 0);
  if (!noteTracks.length) throw new Error('MIDI 文件中未检测到音符轨道');

  const barTicks = 4 * tpq;
  const slotTicks = Math.max(1, Math.floor(tpq / 4));
  let baseTick = 0, firstBarTimeS = 0.0;

  const isPop909 = noteTracks.some(t => t.name.toUpperCase().includes('MELODY')) && noteTracks.some(t => t.name.toUpperCase().includes('PIANO'));
  let rhRaw = [], lhRaw = [];

  if (isPop909) {
    const melT = noteTracks.find(t => t.name.toUpperCase().includes('MELODY'))?.notes || [];
    const brgT = noteTracks.find(t => t.name.toUpperCase().includes('BRIDGE'))?.notes || [];
    const pnoT = noteTracks.find(t => t.name.toUpperCase().includes('PIANO'))?.notes || [];
    const allT = [...melT, ...brgT, ...pnoT];
    const minT = Math.min(...allT.map(n => n.tick0));
    const secPerTick = (60.0 / bpm) / tpq;
    if (pop909Extra && pop909Extra.firstDownbeatS !== undefined) {
      baseTick = Math.round(pop909Extra.firstDownbeatS / secPerTick);
      while (baseTick > minT + tpq / 4) baseTick -= barTicks;
    } else {
      baseTick = Math.floor(minT / barTicks) * barTicks;
    }
    firstBarTimeS = Math.max(0, baseTick * secPerTick);

    const medOf = (arr) => {
      if (!arr.length) return 68;
      const s = arr.map(x => x.mp).sort((a, b) => a - b);
      return s[Math.floor(s.length / 2)];
    };
    const melSh = 12 * Math.round((68.0 - medOf(melT)) / 12.0);
    const brgSh = 12 * Math.round((69.0 - medOf(brgT)) / 12.0);
    melT.forEach(n => rhRaw.push({ tick0: n.tick0, durTicks: n.durTicks, mp: n.mp + melSh, vel: Math.max(72, n.vel), isInst: false, role: 'mel' }));
    brgT.forEach(n => rhRaw.push({ tick0: n.tick0, durTicks: n.durTicks, mp: n.mp + brgSh, vel: n.vel, isInst: true, role: 'brg' }));
    pnoT.forEach(n => {
      if (n.mp < 60) lhRaw.push({ tick0: n.tick0, durTicks: n.durTicks, mp: n.mp, vel: n.vel });
      else rhRaw.push({ tick0: n.tick0, durTicks: n.durTicks, mp: n.mp, vel: n.vel, isInst: true, role: 'pno' });
    });
  } else {
    const rTrks = noteTracks.filter(t => /right|treble|melody|vocal|rh/i.test(t.name));
    const lTrks = noteTracks.filter(t => /left|bass|accomp|lh/i.test(t.name));
    if (rTrks.length && lTrks.length) {
      rTrks.forEach(t => rhRaw.push(...t.notes));
      lTrks.forEach(t => lhRaw.push(...t.notes));
    } else if (noteTracks.length >= 2) {
      const sorted = [...noteTracks].sort((a, b) => {
        const ma = a.notes[Math.floor(a.notes.length / 2)].mp;
        const mb = b.notes[Math.floor(b.notes.length / 2)].mp;
        return mb - ma;
      });
      rhRaw.push(...sorted[0].notes);
      sorted.slice(1).forEach(t => lhRaw.push(...t.notes));
    } else {
      noteTracks[0].notes.forEach(n => { if (n.mp >= 60) rhRaw.push(n); else lhRaw.push(n); });
    }
    const minT = Math.min(...rhRaw.concat(lhRaw).map(n => n.tick0));
    baseTick = Math.floor(minT / barTicks) * barTicks;
  }

  const maxT = Math.max(...rhRaw.concat(lhRaw).map(n => n.tick0 + n.durTicks));
  const nMeasures = Math.min(200, Math.max(4, Math.ceil((maxT - baseTick) / barTicks)));
  const totalSlots = nMeasures * 16;

  // Determine key signature
  const fifthsMap = {'0':0, '1':7, '2':2, '3':9, '4':4, '5':11, '6':6, '-1':5, '-2':10, '-3':3, '-4':8, '-5':1, '-6':6};
  let fifths = keyFifths !== null ? keyFifths : 0;
  let relTonic = fifthsMap[String(fifths)] ?? 0;
  let isMinor = keyMinor;
  if (pop909Extra && pop909Extra.keyRootPc !== undefined) {
    isMinor = Boolean(pop909Extra.keyMinor);
    relTonic = isMinor ? (pop909Extra.keyRootPc + 3) % 12 : pop909Extra.keyRootPc;
    const revFifths = {0:0, 7:1, 2:2, 9:3, 4:4, 11:5, 6:6, 5:-1, 10:-2, 3:-3, 8:-4, 1:-5};
    fifths = revFifths[relTonic] ?? 0;
  } else if (keyFifths === null) {
    const pcHist = new Array(12).fill(0);
    rhRaw.concat(lhRaw).slice(0, 600).forEach(n => { pcHist[((n.mp % 12) + 12) % 12] += n.durTicks; });
    const majIvs = [0, 2, 4, 5, 7, 9, 11];
    let bestK = 0, bestSc = -1e9;
    for (let k = 0; k < 12; k++) {
      const sIn = new Set(majIvs.map(i => (k + i) % 12));
      let sc = 0;
      for (let p = 0; p < 12; p++) sc += sIn.has(p) ? pcHist[p] : -1.2 * pcHist[p];
      if (sc > bestSc) { bestSc = sc; bestK = k; }
    }
    relTonic = bestK;
    const revFifths = {0:0, 7:1, 2:2, 9:3, 4:4, 11:5, 6:6, 5:-1, 10:-2, 3:-3, 8:-4, 1:-5};
    fifths = revFifths[relTonic] ?? 0;
  }
  const tonicPc = isMinor ? (relTonic + 9) % 12 : relTonic;
  const useFlats = fifths < 0;
  const names = useFlats ? PC_FLAT : PC_SHARP;

  const rhGrid = Array.from({ length: totalSlots }, () => []);
  const lhGrid = Array.from({ length: totalSlots }, () => []);
  rhRaw.forEach((n, idx) => {
    const s0 = Math.round((n.tick0 - baseTick) / slotTicks);
    const ds = Math.max(1, Math.round(n.durTicks / slotTicks));
    for (let s = Math.max(0, s0); s < Math.min(totalSlots, s0 + ds); s++) {
      rhGrid[s].push({ mp: n.mp, oid: 10000 + idx, vel: n.vel, isInst: Boolean(n.isInst), role: n.role || 'rh' });
    }
  });
  lhRaw.forEach((n, idx) => {
    const s0 = Math.round((n.tick0 - baseTick) / slotTicks);
    const ds = Math.max(1, Math.round(n.durTicks / slotTicks));
    for (let s = Math.max(0, s0); s < Math.min(totalSlots, s0 + ds); s++) {
      lhGrid[s].push({ mp: n.mp, oid: 60000 + idx, vel: n.vel });
    }
  });

  const origMeasures = [], easyMeasures = [], sections = [];
  let prevSec = '';

  for (let m = 0; m < nMeasures; m++) {
    const sb = m * 16;
    const rhOrigS = new Array(16).fill(null), rhEasyS = new Array(16).fill(null), lhOrigS = new Array(16).fill(null);
    let hasMel = false;

    for (let k = 0; k < 16; k++) {
      const rc = rhGrid[sb + k];
      if (rc.length) {
        const melOnly = rc.filter(x => x.role === 'mel');
        const brgOnly = rc.filter(x => x.role === 'brg');
        const activePool = melOnly.length ? melOnly : (brgOnly.length ? brgOnly : rc);
        if (melOnly.length) hasMel = true;
        const sr = [...activePool].sort((a, b) => a.mp - b.mp);
        const top = sr[sr.length - 1];
        const harm = rc.filter(x => top.mp - x.mp >= 3 && top.mp - x.mp <= 10).map(x => x.mp);
        const pList = clampHandPitchesJS([top.mp, ...harm.slice(-2)], true);
        rhOrigS[k] = { pitches: pList, oid: sr[0].oid * 17 + top.oid, vel: top.vel, isInst: top.isInst };
        rhEasyS[k] = { pitches: [pList[pList.length - 1]], oid: top.oid, vel: top.vel, isInst: top.isInst };
      }
      const lc = lhGrid[sb + k];
      if (lc.length) {
        const sl = [...lc].sort((a, b) => a.mp - b.mp);
        const pLh = clampHandPitchesJS(sl.map(x => x.mp), false);
        lhOrigS[k] = { pitches: pLh, oid: sl[0].oid * 17 + sl[sl.length - 1].oid, vel: sl[0].vel };
      }
    }

    const barChords = [0, 1].map(hb => {
      const pcW = new Array(12).fill(0);
      const bCands = [];
      for (let k = hb * 8; k < (hb + 1) * 8; k++) {
        rhGrid[sb + k].forEach(x => { pcW[((x.mp % 12) + 12) % 12] += 1.0; });
        lhGrid[sb + k].forEach(x => { pcW[((x.mp % 12) + 12) % 12] += 1.3; bCands.push(x.mp); });
      }
      const bh = bCands.length ? (((Math.min(...bCands) % 12) + 12) % 12) : null;
      return Object.assign({ beat: hb * 2.0 }, inferChordFromPcsJS(pcW, bh, useFlats));
    });

    const rhOrigEvs = slotsToMeasureEventsJS(rhOrigS, relTonic, useFlats, true);
    const rhEasyEvs = slotsToMeasureEventsJS(rhEasyS, relTonic, useFlats, true);
    const lhEasyEvs = buildEasyLhFromChordsJS(barChords[0], barChords[1], relTonic, useFlats);
    const lhOrigEvs = lhOrigS.some(Boolean) ? slotsToMeasureEventsJS(lhOrigS, relTonic, useFlats, false) : JSON.parse(JSON.stringify(lhEasyEvs));

    let stype = 'verse', slbl = '主歌 Verse', dyn = 'mp';
    if (isPop909) {
      if (!hasMel) {
        if (m < Math.max(2, nMeasures * 0.16)) { stype = 'intro'; slbl = '前奏 Intro'; dyn = 'mp'; }
        else if (m >= nMeasures * 0.85) { stype = 'outro'; slbl = '尾奏 Outro'; dyn = 'mp'; }
        else { stype = 'interlude'; slbl = '间奏 Interlude'; dyn = 'mf'; }
      } else if (m >= nMeasures * 0.25) {
        stype = 'chorus'; slbl = '副歌 Chorus'; dyn = 'f';
      }
    } else {
      stype = m === 0 ? 'intro' : (((m >> 4) % 2 === 1) ? 'chorus' : 'verse');
      slbl = m === 0 ? '主题 Theme A' : `段落 Section ${String.fromCharCode(65 + Math.min(7, m >> 4))}`;
      dyn = stype === 'chorus' ? 'f' : 'mf';
    }
    let smarker = '';
    if (isPop909 ? (stype !== prevSec) : (m === 0 || m % 16 === 0)) {
      smarker = slbl;
      prevSec = stype;
      sections.push({ measure: m + 1, time_s: +(m * 4.0 * beatDurS).toFixed(4), type: stype, label: slbl, dynamic: dyn });
    }

    const barT0 = +(m * 4.0 * beatDurS).toFixed(4);
    origMeasures.push({ measure_number: m + 1, start_time_s: barT0, section_type: stype, section_marker: smarker, dynamic: dyn, pedal: true, chords: barChords, right_hand: rhOrigEvs, left_hand: lhOrigEvs });
    easyMeasures.push({ measure_number: m + 1, start_time_s: barT0, section_type: stype, section_marker: smarker, dynamic: dyn, pedal: true, chords: JSON.parse(JSON.stringify(barChords)), right_hand: rhEasyEvs, left_hand: lhEasyEvs });
  }

  assignErgonomicRhFingeringDpJS(origMeasures);
  assignErgonomicRhFingeringDpJS(easyMeasures);
  const lrcStr = (pop909Extra && pop909Extra.syncedLyrics) ? pop909Extra.syncedLyrics : '';
  if (lrcStr || Object.keys(SONG_LRC_DB_JS).some(k => fallbackTitle.includes(k))) {
    assignLyricsJS(origMeasures, fallbackTitle, lrcStr, firstBarTimeS, beatDurS);
    assignLyricsJS(easyMeasures, fallbackTitle, lrcStr, firstBarTimeS, beatDurS);
  }

  return {
    title: fallbackTitle, schema_version: 4, bpm, beat_dur_s: beatDurS, first_beat_s: 0.0, n_measures: nMeasures,
    sections,
    key: {
      tonic_pc: tonicPc, rel_major_tonic_pc: relTonic, mode: isMinor ? 'minor' : 'major',
      fifths, use_flats: useFlats,
      key_name: `${names[tonicPc]} ${isMinor ? 'Minor' : 'Major'}`, tonic_name: names[relTonic]
    },
    arrangements: { easy: easyMeasures, original: origMeasures }
  };
}

function parseAbcToScoreJS(abcText, fallbackTitle) {
  let title = fallbackTitle, unitBeats = 0.5, bpm = 96, keyStr = 'C';
  const bodyLines = [];
  abcText.split(/\\r?\\n/).forEach(rawLn => {
    const ln = rawLn.split('%')[0].trim();
    if (!ln) return;
    if (/^[A-Za-z]:/.test(ln)) {
      const h = ln[0].toUpperCase(), v = ln.slice(2).trim();
      if (h === 'T' && title === fallbackTitle && v) title = v;
      else if (h === 'L' && v.includes('/')) { const [n, d] = v.split('/'); unitBeats = 4.0 * parseFloat(n) / parseFloat(d); }
      else if (h === 'Q') { const m = /(\\d+)\\s*$/.exec(v); if (m) bpm = Math.min(176, Math.max(48, parseFloat(m[1]))); }
      else if (h === 'K' && v) keyStr = v.split(/\\s+/)[0];
    } else bodyLines.push(ln);
  });

  const abcKeys = {
    'C':[0,0,false,0], 'G':[7,7,false,1], 'D':[2,2,false,2], 'A':[9,9,false,3], 'E':[4,4,false,4], 'F':[5,5,false,-1], 'BB':[10,10,false,-2],
    'AM':[9,0,true,0], 'AMIN':[9,0,true,0], 'ADOR':[9,7,true,1], 'EM':[4,7,true,1], 'EMIN':[4,7,true,1], 'EDOR':[4,2,true,2],
    'BM':[11,2,true,2], 'BMIN':[11,2,true,2], 'DM':[2,5,true,-1], 'DMIN':[2,5,true,-1]
  };
  const ku = keyStr.toUpperCase();
  const [tonicPc, relTonic, isMinor, fifths] = abcKeys[ku] || abcKeys[ku.slice(0, 2)] || [0, 0, false, 0];
  const useFlats = fifths < 0;
  const names = useFlats ? PC_FLAT : PC_SHARP;
  const keyAcc = {};
  const shOrd = ['F','C','G','D','A','E','B'], flOrd = ['B','E','A','D','G','C','F'];
  if (fifths > 0) shOrd.slice(0, fifths).forEach(s => { keyAcc[s] = 1; });
  else if (fifths < 0) flOrd.slice(0, -fifths).forEach(s => { keyAcc[s] = -1; });

  const body = bodyLines.join(' ');
  const re = /"([^"]+)"|(\\^{1,2}|_{1,2}|=)?([A-Ga-gzZ])([,']*)(\\d*(?:\\/\\d*)?)([<>]?)/g;
  const seq = [];
  let curB = 0, brkMult = 1.0, oid = 1, m;
  while ((m = re.exec(body)) !== null) {
    if (m[1]) continue;
    const [, , acc, pch, octM, durM, brk] = m;
    if (!pch) continue;
    let mult = 1.0;
    if (durM) {
      if (durM.includes('/')) {
        const [ns, ds] = durM.split('/');
        mult = (ns ? parseFloat(ns) : 1.0) / (ds ? parseFloat(ds) : 2.0);
      } else mult = parseFloat(durM);
    }
    let db = Math.max(0.25, unitBeats * mult * brkMult);
    brkMult = 1.0;
    if (brk === '>') { db *= 1.5; brkMult = 0.5; }
    else if (brk === '<') { db *= 0.5; brkMult = 1.5; }
    if (pch === 'z' || pch === 'Z') { curB += db; continue; }
    const su = pch.toUpperCase();
    let oct = (pch === pch.toLowerCase() ? 5 : 4) + (octM.match(/'/g) || []).length - (octM.match(/,/g) || []).length;
    const alt = acc === '^' ? 1 : (acc === '^^' ? 2 : (acc === '_' ? -1 : (acc === '__' ? -2 : (acc === '=' ? 0 : (keyAcc[su] || 0)))));
    let mp = (oct + 1) * 12 + (STEP_SEMI[su] || 0) + alt;
    while (mp < 58) mp += 12;
    while (mp > 84) mp -= 12;
    seq.push({ b0: curB, dur: db, mp, oid: ++oid });
    curB += db;
  }
  if (!seq.length) throw new Error('ABC 谱面未解析到有效音符');

  const nMeasures = Math.min(160, Math.max(4, Math.ceil(curB / 4.0)));
  const allS = new Array(nMeasures * 16).fill(null);
  seq.forEach(ev => {
    const s0 = Math.round(ev.b0 * 4), ds = Math.max(1, Math.round(ev.dur * 4));
    for (let s = Math.max(0, s0); s < Math.min(allS.length, s0 + ds); s++) allS[s] = { pitches: [ev.mp], oid: ev.oid, vel: 80 };
  });

  const beatDurS = 60.0 / bpm;
  const origMeasures = [], easyMeasures = [];
  for (let mi = 0; mi < nMeasures; mi++) {
    const sl = allS.slice(mi * 16, (mi + 1) * 16);
    const barChords = [0, 1].map(hb => {
      const pcW = new Array(12).fill(0);
      for (let k = hb * 8; k < (hb + 1) * 8; k++) if (sl[k]) pcW[sl[k].pitches[0] % 12] += 1;
      return Object.assign({ beat: hb * 2.0 }, inferChordFromPcsJS(pcW, (mi === 0 && hb === 0) ? tonicPc : null, useFlats));
    });
    const rhEvs = slotsToMeasureEventsJS(sl, relTonic, useFlats, true);
    const lhEasy = buildEasyLhFromChordsJS(barChords[0], barChords[1], relTonic, useFlats);
    const lhOrig = [];
    barChords.forEach((ch, hi) => {
      let bm = 36 + ch.bass_pc; if (bm < 38) bm += 12;
      [[0, bm, 5], [0.5, bm + 7, 2], [1.0, bm + 12, 1], [1.5, bm + 7, 2]].forEach(([off, mp, fn]) => {
        const [nn, jp] = helperToNnJp(mp, relTonic, useFlats);
        lhOrig.push({ is_rest: false, beat_start: hi * 2 + off, duration_beats: 0.5, pitches: [mp], lead_pitch: mp, note_name: nn, jianpu: jp, fingering: fn, fingering_label: String(fn), velocity: 60 });
      });
    });
    const barT0 = +(mi * 4.0 * beatDurS).toFixed(4);
    origMeasures.push({ measure_number: mi + 1, start_time_s: barT0, section_type: 'verse', section_marker: mi === 0 ? '主题 Theme A' : '', dynamic: 'mf', pedal: true, chords: barChords, right_hand: JSON.parse(JSON.stringify(rhEvs)), left_hand: lhOrig });
    easyMeasures.push({ measure_number: mi + 1, start_time_s: barT0, section_type: 'verse', section_marker: mi === 0 ? '主题 Theme A' : '', dynamic: 'mf', pedal: true, chords: JSON.parse(JSON.stringify(barChords)), right_hand: rhEvs, left_hand: lhEasy });
  }
  assignErgonomicRhFingeringDpJS(origMeasures);
  assignErgonomicRhFingeringDpJS(easyMeasures);
  return {
    title, schema_version: 4, bpm, beat_dur_s: beatDurS, first_beat_s: 0.0, n_measures: nMeasures,
    sections: [{ measure: 1, time_s: 0, type: 'verse', label: '主题 Theme A', dynamic: 'mf' }],
    key: { tonic_pc: tonicPc, rel_major_tonic_pc: relTonic, mode: isMinor ? 'minor' : 'major', fifths, use_flats: useFlats, key_name: `${names[tonicPc]} ${isMinor ? 'Minor' : 'Major'}`, tonic_name: names[relTonic] },
    arrangements: { easy: easyMeasures, original: origMeasures }
  };
}

// ============================================================================
// Online Ready-Made Piano Score Hub (POP909 + Classical + ABC, Server + Offline APK)
// ============================================================================
let scoreHubCategory = 'all';
let scoreHubDebounce = null;

const CLASSICAL_TITLES_JS = {
  'Beethoven/elise.mid': ['致爱丽丝 Für Elise WoO 59', 100],
  'Beethoven/mond_1.mid': ['月光奏鸣曲 第一乐章 Moonlight Sonata Op.27', 99],
  'Beethoven/pathetique_2.mid': ['悲怆奏鸣曲 第二乐章 (如歌的柔板) Op.13', 98],
  'Bach/bach_846.mid': ['平均律 C大调第一前奏曲 BWV 846', 99],
  'Mozart/mz_331_3.mid': ['土耳其进行曲 Turkish March K.331', 99],
  'Mozart/mz_545_1.mid': ['C大调第一钢琴奏鸣曲 K.545', 97],
  'Debussy/deb_clai.mid': ['月光 Clair de Lune', 99],
  'Chopin/chpn_op66.mid': ['升c小调幻想即兴曲 Op.66', 98],
  'Chopin/chpn-p15.mid': ['雨滴前奏曲 Raindrop Prelude Op.28 No.15', 97],
  'Chopin/chpn_op27_2.mid': ['降D大调夜曲 Nocturne Op.27 No.2', 96],
  'Chopin/chp_op18.mid': ['降E大调华丽大圆舞曲 Op.18', 95],
  'Chopin/chpn_op10_e12.mid': ['革命练习曲 Op.10 No.12', 95],
  'Liszt/liz_liebestraum.mid': ['爱之梦第三首 Liebestraum No.3', 98],
  'Liszt/liz_et3.mid': ['钟 La Campanella', 97],
  'Schumann/scn15_7.mid': ['梦幻曲 Träumerei Op.15 No.7', 98],
  'Tchaikovsky/ty_juni.mid': ['四季·六月 船歌 Barcarolle', 96]
};

const COMPOSER_CN_JS = {
  'Bach':'巴赫 Bach', 'Beethoven':'贝多芬 Beethoven', 'Chopin':'肖邦 Chopin', 'Debussy':'德彪西 Debussy',
  'Liszt':'李斯特 Liszt', 'Mozart':'莫扎特 Mozart', 'Schumann':'舒曼 Schumann', 'Schubert':'舒伯特 Schubert',
  'Tchaikovsky':'柴可夫斯基 Tchaikovsky', 'Grieg':'格里格 Grieg', 'Mendelssohn':'门德尔松 Mendelssohn',
  'Rachmaninoff':'拉赫玛尼诺夫 Rachmaninoff', 'Brahms':'勃拉姆斯 Brahms', 'Haydn':'海顿 Haydn', 'Ravel':'拉威尔 Ravel',
  'Burgmueller':'布格缪勒 Burgmüller', 'Clementi':'克莱门蒂 Clementi'
};

const CURATED_ABC_JS = [
  { source:'abc', id:'abc_canon_in_d', title:'D大调卡农 Canon in D (主题)', artist:'帕赫贝尔 Pachelbel', badge:'ABC 经典曲谱', format:'ABC',
    abc:"X:4\\nT:D大调卡农 Canon in D\\nM:4/4\\nL:1/8\\nQ:1/4=72\\nK:D\\nf4 e4 | d4 c4 | B4 A4 | B4 c4 | d2 f2 a2 g2 | f2 d2 f2 e2 | d2 B2 d2 a2 | g2 b2 a2 g2 | f2 d2 e2 c'2 | d'2 f'2 a'2 a2 | b2 g2 a2 f2 | d2 d'2 d'3 c' | d'8 |]" },
  { source:'abc', id:'abc_greensleeves', title:'绿袖子 Greensleeves', artist:'英国传统民谣', badge:'ABC 民谣曲谱', format:'ABC',
    abc:"X:1\\nT:绿袖子 Greensleeves\\nM:4/4\\nL:1/4\\nQ:1/4=84\\nK:Amin\\nA c d | e3/2 f/ e d | B G3/2 A/ B | c A A3/2 ^G/ | A B ^G E | e3/2 f/ e d | B G3/2 A/ B | c B ^G ^F | E2 A2 | g2 g3/2 f/ | e d B3/2 A/ | c2 A3/2 ^G/ | A B ^G E | g2 g3/2 f/ | e d B3/2 G/ | c B ^G ^F | A4 |]" },
  { source:'abc', id:'abc_scarborough', title:'斯卡布罗集市 Scarborough Fair', artist:'凯尔特传统民谣', badge:'ABC 民谣曲谱', format:'ABC',
    abc:"X:2\\nT:斯卡布罗集市 Scarborough Fair\\nM:4/4\\nL:1/4\\nQ:1/4=88\\nK:Dmin\\nD2 D A | A2 E3/2 F/ | E D3 | z2 A c | d2 c A | B G A2 | A4 | z2 d2 | d2 d c | A2 A G | F D3 | z2 D A | G2 F E | D C D2 | D4 | z4 |]" },
  { source:'abc', id:'abc_auld_lang_syne', title:'友谊地久天长 Auld Lang Syne', artist:'苏格兰传统民歌', badge:'ABC 民谣曲谱', format:'ABC',
    abc:"X:3\\nT:友谊地久天长 Auld Lang Syne\\nM:4/4\\nL:1/4\\nQ:1/4=86\\nK:F\\nC F3/2 F/ F A | G3/2 F/ G A | F3/2 F/ A c | d3 d | c3/2 A/ A F | G3/2 F/ G A | F3/2 D/ D C | F3 d | c3/2 A/ A F | G3/2 F/ G d | c3/2 A/ A c | d3 f | c3/2 A/ A F | G3/2 F/ G A | F3/2 D/ D C | F4 |]" }
];

function openScoreHubModal() {
  openModal('scoreHubModal');
  runScoreHubSearch();
}

function setScoreHubCategory(cat) {
  scoreHubCategory = cat;
  ['all', 'pop909', 'classical', 'abc'].forEach(c => {
    const el = document.getElementById('hubcat_' + c);
    if (el) el.classList.toggle('on', c === cat);
  });
  runScoreHubSearch();
}

function quickScoreHubSearch(kw, cat) {
  const inp = document.getElementById('scoreHubSearchInput');
  if (inp) inp.value = kw;
  setScoreHubCategory(cat || 'all');
}

function onScoreHubQueryInput() {
  if (scoreHubDebounce) clearTimeout(scoreHubDebounce);
  scoreHubDebounce = setTimeout(runScoreHubSearch, 220);
}

function searchLocalScoreCatalogJS(query, category, limit = 36) {
  const q = (query || '').trim().toLowerCase();
  const tokens = q.split(/[\\s·\\-_/]+/).filter(Boolean);
  const featuredPop = new Set(['063','074','194','224','220','609','067','844','019','149','197','437','215','099','026','124','242','368']);
  const matchSc = (hay, title, artist) => {
    if (!tokens.length) return 1;
    let s = 0;
    for (const tk of tokens) {
      if (!hay.includes(tk)) return 0;
      s += (title.toLowerCase() === tk || artist.toLowerCase() === tk) ? 50 : 12;
    }
    return s;
  };
  const out = [];
  if (category === 'all' || category === 'pop909') {
    const hits = [];
    (SCORE_CATALOG_RAW.pop909 || []).forEach(r => {
      const sid = String(r[0]).padStart(3, '0'), title = String(r[1]), artist = String(r[2]);
      const ms = matchSc(`${title} ${artist}`.toLowerCase(), title, artist);
      if (ms > 0) hits.push([ms + (featuredPop.has(sid) ? 20 : 0), {
        source: 'pop909', id: 'pop909_' + sid, popId: sid, title, artist,
        badge: 'POP909 三轨精编+和弦', format: 'MID',
        downloadUrl: `https://cdn.jsdelivr.net/gh/music-x-lab/POP909-Dataset@master/POP909/${sid}/${sid}.mid`
      }]);
    });
    hits.sort((a, b) => b[0] - a[0]);
    out.push(...hits.slice(0, category === 'pop909' ? limit : 16).map(x => x[1]));
  }
  if (category === 'all' || category === 'classical') {
    const hits = [];
    (SCORE_CATALOG_RAW.classical_paths || []).forEach(rp => {
      const parts = String(rp).split('/');
      const comp = parts[1] || 'Classical', fn = parts[parts.length - 1];
      const sk = `${comp}/${fn}`;
      const [niceT, prio] = CLASSICAL_TITLES_JS[sk] || [`${fn.replace(/\\.mid$/i, '').replace(/_/g, ' ')} (${comp})`, 10];
      const artist = COMPOSER_CN_JS[comp] || comp;
      const ms = matchSc(`${niceT} ${artist} ${rp}`.toLowerCase(), niceT, artist);
      if (ms > 0) hits.push([ms + prio, {
        source: 'classical', id: 'cls_' + sk.replace(/[^a-z0-9]+/gi, '_').toLowerCase(),
        relPath: rp, title: niceT, artist, badge: '古典双轨原谱', format: 'MID',
        downloadUrl: `https://cdn.jsdelivr.net/gh/cheriell/ClassicalPianoMIDI-dataset@main/${rp}`
      }]);
    });
    hits.sort((a, b) => b[0] - a[0]);
    out.push(...hits.slice(0, category === 'classical' ? limit : 14).map(x => x[1]));
  }
  if (category === 'all' || category === 'abc') {
    CURATED_ABC_JS.forEach(it => {
      if (matchSc(`${it.title} ${it.artist}`.toLowerCase(), it.title, it.artist) > 0) out.push(it);
    });
  }
  return out.slice(0, limit);
}

async function runScoreHubSearch() {
  const q = (document.getElementById('scoreHubSearchInput')?.value || '').trim();
  const box = document.getElementById('scoreHubResultsContainer');
  const tag = document.getElementById('scoreHubCountTag');
  if (!box) return;

  let items = searchLocalScoreCatalogJS(q, scoreHubCategory, 36);
  renderScoreHubResults(items);

  if (window.location.protocol.startsWith('http') && !window.PianoScoreNative) {
    try {
      const r = await fetch(`/api/score_hub/search?q=${encodeURIComponent(q)}&category=${encodeURIComponent(scoreHubCategory)}`);
      if (r.ok) {
        const d = await r.json();
        if (Array.isArray(d.items)) {
          items = d.items;
          renderScoreHubResults(items);
        }
      }
    } catch (_) {}
  } else if (q && /[a-zA-Z]{2,}/.test(q) && (scoreHubCategory === 'all' || scoreHubCategory === 'abc')) {
    try {
      const r = await fetch(`https://thesession.org/tunes/search?q=${encodeURIComponent(q)}&format=json&perpage=6`);
      if (r.ok) {
        const d = await r.json();
        (d.tunes || []).forEach(t => {
          items.push({
            source: 'thesession', id: 'sess_' + t.id, sessionId: t.id,
            title: t.name, artist: `World Folk · ${t.type || 'tune'}`,
            badge: 'TheSession ABC 谱', format: 'ABC',
            downloadUrl: `https://thesession.org/tunes/${t.id}?format=abc`
          });
        });
        renderScoreHubResults(items);
      }
    } catch (_) {}
  }
  if (tag) tag.textContent = `找到 ${items.length} 首现成谱`;
}

function renderScoreHubResults(items) {
  const box = document.getElementById('scoreHubResultsContainer');
  if (!box) return;
  box.innerHTML = '';
  if (!items.length) {
    box.innerHTML = '<div class="lan-empty">未搜到匹配的现成谱面，可换个关键词（如歌手名「周杰伦」「肖邦」）或在下方粘贴谱面直链导入。</div>';
    return;
  }
  items.forEach(it => {
    const card = document.createElement('div');
    card.className = 'online-card';
    const meta = document.createElement('div');
    meta.className = 'oc-meta';
    const b = document.createElement('b');
    b.textContent = `${it.title} · ${it.artist}`;
    const sm = document.createElement('small');
    sm.textContent = `🎼 ${it.badge} · 整首双行谱 (${it.format})`;
    meta.appendChild(b);
    meta.appendChild(sm);
    card.appendChild(meta);

    const acts = document.createElement('div');
    acts.className = 'oc-actions';
    if (it.downloadUrl) {
      const dlA = document.createElement('a');
      dlA.className = 'btn';
      dlA.href = it.downloadUrl;
      dlA.target = '_blank';
      dlA.rel = 'noopener';
      dlA.textContent = `⬇ 原谱.${it.format.toLowerCase()}`;
      acts.appendChild(dlA);
    }
    const impBtn = document.createElement('button');
    impBtn.className = 'btn gold';
    impBtn.textContent = '🎹 一键导入跟弹';
    impBtn.onclick = () => importScoreHubItem(it, impBtn);
    acts.appendChild(impBtn);
    card.appendChild(acts);
    box.appendChild(card);
  });
}

async function fetchWithMirrorFallbackJS(urls) {
  let lastErr = null;
  for (const u of urls) {
    try {
      const r = await fetch(u, { mode: 'cors' });
      if (r.ok) return r;
    } catch (e) { lastErr = e; }
  }
  throw lastErr || new Error('网络下载谱面失败');
}

async function importScoreHubItem(item, btnEl) {
  const origTxt = btnEl.textContent;
  btnEl.disabled = true;
  btnEl.textContent = '⏳ 正在拉取全谱…';
  try {
    if (window.location.protocol.startsWith('http') && !window.PianoScoreNative) {
      const res = await fetch('/api/score_hub/import', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ item })
      });
      const data = await res.json();
      if (!res.ok || !data.score) throw new Error(data.error || '导入失败');
      registerImportedBundle(data.song_id, data.score, data.c_major);
      closeModal('scoreHubModal');
      return;
    }

    // Direct Client-Side CORS Import for Standalone Offline HTML & Android APK!
    const fullTitle = `${item.title} · ${item.artist}`;
    let rawScore = null;
    if (item.source === 'pop909') {
      const sid = item.popId;
      const bases = [
        `https://cdn.jsdelivr.net/gh/music-x-lab/POP909-Dataset@master/POP909/${sid}`,
        `https://raw.githubusercontent.com/music-x-lab/POP909-Dataset/master/POP909/${sid}`
      ];
      const [midRes, beatRes, keyRes, lrcHits] = await Promise.all([
        fetchWithMirrorFallbackJS(bases.map(b => `${b}/${sid}.mid`)),
        fetchWithMirrorFallbackJS(bases.map(b => `${b}/beat_midi.txt`)).catch(() => null),
        fetchWithMirrorFallbackJS(bases.map(b => `${b}/key_audio.txt`)).catch(() => null),
        fetchLrclibClientDirect(`${item.title} ${item.artist}`, 3).catch(() => [])
      ]);
      const midBuf = await midRes.arrayBuffer();
      const extra = {};
      if (beatRes) {
        const bTxt = await beatRes.text();
        const dbLine = bTxt.split(/\\r?\\n/).find(l => parseFloat(l.trim().split(/\\s+/)[2] || '0') >= 0.5);
        if (dbLine) extra.firstDownbeatS = parseFloat(dbLine.trim().split(/\\s+/)[0]);
      }
      if (keyRes) {
        const kTxt = await keyRes.text();
        const kp = (kTxt.trim().split(/\\s+/)[2] || '').split(':');
        const noteMap = {'C':0,'C#':1,'Db':1,'D':2,'D#':3,'Eb':3,'E':4,'F':5,'F#':6,'Gb':6,'G':7,'G#':8,'Ab':8,'A':9,'A#':10,'Bb':10,'B':11};
        if (noteMap[kp[0]] !== undefined) {
          extra.keyRootPc = noteMap[kp[0]];
          extra.keyMinor = (kp[1] || '').toLowerCase().startsWith('min');
        }
      }
      if (lrcHits && lrcHits[0]) extra.syncedLyrics = lrcHits[0].syncedLyrics || lrcHits[0].plainLyrics || '';
      rawScore = parseMidiToScore(midBuf, fullTitle, extra);
    } else if (item.source === 'classical') {
      const rp = item.relPath;
      const res = await fetchWithMirrorFallbackJS([
        `https://cdn.jsdelivr.net/gh/cheriell/ClassicalPianoMIDI-dataset@main/${rp}`,
        `https://raw.githubusercontent.com/cheriell/ClassicalPianoMIDI-dataset/main/${rp}`
      ]);
      rawScore = parseMidiToScore(await res.arrayBuffer(), fullTitle, null);
    } else if (item.source === 'abc') {
      rawScore = parseAbcToScoreJS(item.abc, fullTitle);
    } else if (item.source === 'thesession') {
      const r = await fetch(`https://thesession.org/tunes/${item.sessionId}?format=json`);
      const d = await r.json();
      const s0 = (d.settings || [])[0];
      if (!s0) throw new Error('未找到 ABC 内容');
      const abcFull = `X:1\\nT:${d.name}\\nM:4/4\\nL:1/8\\nQ:1/4=108\\nK:${s0.key || 'Dmaj'}\\n${s0.abc}\\n`;
      rawScore = parseAbcToScoreJS(abcFull, fullTitle);
    }
    if (!rawScore) throw new Error('未知谱库来源');
    registerImportedBundle('hub_' + item.id, rawScore, null);
    closeModal('scoreHubModal');
  } catch (e) {
    alert('导入在线谱面失败: ' + (e.message || e));
  } finally {
    btnEl.disabled = false;
    btnEl.textContent = origTxt;
  }
}

async function importDirectScoreUrl() {
  const inp = document.getElementById('directScoreUrlInput');
  const url = (inp?.value || '').trim();
  if (!url) { alert('请先粘贴 .mid / .mxl / .musicxml / .abc 公开谱面直链 URL'); return; }
  const btn = document.getElementById('directScoreUrlBtn');
  const orig = btn.textContent;
  btn.disabled = true;
  btn.textContent = '⏳ 正在解析…';
  try {
    if (window.location.protocol.startsWith('http') && !window.PianoScoreNative) {
      const res = await fetch('/api/import_score_url', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ score_url: url })
      });
      const data = await res.json();
      if (!res.ok || !data.score) throw new Error(data.error || '拉取失败');
      registerImportedBundle(data.song_id, data.score, data.c_major);
      closeModal('scoreHubModal');
      return;
    }
    const r = await fetch(url, { mode: 'cors' });
    if (!r.ok) throw new Error('HTTP ' + r.status);
    const buf = await r.arrayBuffer();
    const u8 = new Uint8Array(buf);
    const fname = decodeURIComponent(url.split('?')[0].split('/').pop() || 'remote_score');
    const stem = fname.replace(/\\.[^.]+$/, '');
    let raw = null;
    if (u8[0] === 0x4D && u8[1] === 0x54) raw = parseMidiToScore(buf, stem, null);
    else if (u8[0] === 0x50 && u8[1] === 0x4B) raw = parseMusicXMLToScore(await unpackMxlZipBufferJS(buf), stem);
    else if (/\\.abc$/i.test(fname)) raw = parseAbcToScoreJS(new TextDecoder('utf-8').decode(u8), stem);
    else raw = parseMusicXMLToScore(new TextDecoder('utf-8').decode(u8), stem);
    registerImportedBundle('urlscore_' + Date.now(), raw, null);
    closeModal('scoreHubModal');
  } catch (e) {
    alert('直链谱面导入失败: ' + (e.message || e));
  } finally {
    btn.disabled = false;
    btn.textContent = orig;
  }
}

// ============================================================================
// Zero-Config LAN Device Auto-Discovery (UDP Broadcast/Multicast + Parallel HTTP Ping)
// ============================================================================
function loadKnownLanHosts() {
  try {
    const arr = JSON.parse(localStorage.getItem(KNOWN_LAN_HOSTS_KEY) || '[]');
    return Array.isArray(arr) ? arr.filter(x => typeof x === 'string' && x.startsWith('http')) : [];
  } catch (e) { return []; }
}

function saveKnownLanHost(baseUrl) {
  if (!baseUrl || baseUrl.includes('127.0.0.1') || baseUrl.includes('localhost')) return;
  try {
    const prev = loadKnownLanHosts().filter(u => u !== baseUrl);
    prev.unshift(baseUrl);
    localStorage.setItem(KNOWN_LAN_HOSTS_KEY, JSON.stringify(prev.slice(0, 12)));
  } catch (e) {}
}

function registerDiscoveredLanDevice(dev) {
  if (!dev || !dev.url) return;
  const cleanUrl = String(dev.url).replace(/\\/+$/, '');
  const port = dev.http_port || 5080;
  const primaryLanIp = (Array.isArray(dev.ips) && dev.ips.length > 0) ? dev.ips[0] : null;
  const isLoopback = cleanUrl.includes('127.0.0.1') || cleanUrl.includes('localhost');
  const displayUrl = (isLoopback && primaryLanIp) ? `http://${primaryLanIp}:${port}` : cleanUrl;
  const key = displayUrl;

  discoveredLanDevices.set(key, {
    url: cleanUrl,
    displayUrl: displayUrl,
    hostname: dev.hostname || '电脑琴谱工坊',
    http_port: port,
    songs_count: (typeof dev.songs_count === 'number') ? dev.songs_count : 0,
    via: dev.via || '局域网自动发现'
  });
  saveKnownLanHost(displayUrl);
  updateLanScanHeaderUI();
  renderLanDevices();
}

function updateLanScanHeaderUI() {
  const btn = document.getElementById('lanScanBtn');
  const tag = document.getElementById('lanScanStatusTag');
  if (btn) {
    btn.disabled = lanScanning;
    btn.innerHTML = lanScanning ? '<span class="pulse-dot"></span> 正在搜索…' : '🔍 搜索电脑';
  }
  if (tag) {
    if (lanScanning) tag.textContent = '局域网扫描中…';
    else if (discoveredLanDevices.size > 0) tag.textContent = `已发现 ${discoveredLanDevices.size} 台设备`;
    else tag.textContent = '免输入 IP';
  }
}

function renderLanDevices() {
  const box = document.getElementById('lanDevicesContainer');
  if (!box) return;
  box.innerHTML = '';
  if (discoveredLanDevices.size === 0) {
    const empty = document.createElement('div');
    empty.className = 'lan-empty';
    empty.innerHTML = lanScanning
      ? '<span class="pulse-dot" style="margin-right:6px; vertical-align:middle;"></span>正在同一 Wi-Fi / 热点下自动搜索运行「琴谱工坊」的电脑…'
      : '暂未在同一局域网发现电脑端服务。请确认电脑已启动 <code>python app.py</code> 且与手机连接同一 Wi-Fi 或手机热点，再点右上角「搜索电脑」。';
    box.appendChild(empty);
    return;
  }

  discoveredLanDevices.forEach((dev) => {
    const card = document.createElement('div');
    card.className = 'lan-card';
    const info = document.createElement('div');
    info.style.minWidth = '0';
    const titleB = document.createElement('b');
    titleB.textContent = `🖥️ ${dev.hostname}` + (dev.songs_count > 0 ? ` · 共 ${dev.songs_count} 首曲谱` : '');
    const subSmall = document.createElement('small');
    subSmall.textContent = `${dev.displayUrl} · ${dev.via}`;
    info.appendChild(titleB);
    info.appendChild(subSmall);

    const syncBtn = document.createElement('button');
    syncBtn.className = 'btn gold';
    syncBtn.style.height = '34px';
    syncBtn.style.fontSize = '12.5px';
    syncBtn.textContent = '一键同步';
    syncBtn.onclick = () => syncFromHostUrl(dev.url, syncBtn);

    card.appendChild(info);
    card.appendChild(syncBtn);
    box.appendChild(card);
  });
}

async function probeHostPingUrl(baseUrl, viaLabel, timeoutMs = 650) {
  const clean = String(baseUrl || '').trim().replace(/\\/+$/, '');
  if (!clean.startsWith('http')) return false;
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const res = await fetch(`${clean}/api/ping`, { mode: 'cors', cache: 'no-store', signal: ctrl.signal });
    if (!res.ok) return false;
    const data = await res.json();
    if (data && data.service === 'PianoScoreStudio') {
      registerDiscoveredLanDevice({
        url: clean,
        hostname: data.hostname || '电脑曲库',
        http_port: data.http_port || 5080,
        ips: data.ips || [],
        songs_count: data.songs_count || 0,
        via: viaLabel || '局域网自动发现'
      });
      return true;
    }
  } catch (_) {
  } finally {
    clearTimeout(timer);
  }
  return false;
}

function isPrivateIpv4(ip) {
  const m = /^(\\d{1,3})\\.(\\d{1,3})\\.(\\d{1,3})\\.(\\d{1,3})$/.exec(ip || '');
  if (!m) return false;
  const a = +m[1], b = +m[2];
  if (a === 10) return true;
  if (a === 192 && b === 168) return true;
  if (a === 172 && b >= 16 && b <= 31) return true;
  return false;
}

async function extractWebRtcSubnets() {
  const prefixes = new Set();
  const RTCPeer = window.RTCPeerConnection || window.webkitRTCPeerConnection;
  if (!RTCPeer) return [];
  try {
    const pc = new RTCPeer({ iceServers: [] });
    pc.createDataChannel('lan');
    pc.onicecandidate = (ev) => {
      const cand = ev?.candidate?.candidate || '';
      const matches = cand.match(/(\\d{1,3}(?:\\.\\d{1,3}){3})/g) || [];
      matches.forEach(ip => {
        if (isPrivateIpv4(ip)) {
          prefixes.add(ip.split('.').slice(0, 3).join('.'));
        }
      });
    };
    const offer = await pc.createOffer();
    await pc.setLocalDescription(offer);
    await new Promise(r => setTimeout(r, 320));
    pc.close();
  } catch (_) {}
  return Array.from(prefixes);
}

async function startLanDeviceDiscovery() {
  if (lanScanning) return;
  lanScanning = true;
  updateLanScanHeaderUI();
  renderLanDevices();

  // 1) Inside Android APK: invoke Native UDP Broadcast/Multicast + Cached Host + 48-thread Subnet Scanner
  if (window.PianoScoreNative && typeof window.PianoScoreNative.discoverLanDevices === 'function') {
    try {
      window.PianoScoreNative.discoverLanDevices(5080, JSON.stringify(loadKnownLanHosts()));
      return;
    } catch (e) {}
  }

  // 2) Web Browser: immediately probe current HTTP origin & previously cached LAN hosts
  const quickTasks = [];
  if (window.location.protocol.startsWith('http') && window.location.hostname !== 'appassets.androidplatform.net') {
    quickTasks.push(probeHostPingUrl(window.location.origin, '当前连接电脑', 900));
  }
  loadKnownLanHosts().forEach(h => quickTasks.push(probeHostPingUrl(h, '历史连接设备', 700)));
  await Promise.allSettled(quickTasks);

  // 3) Pure Web Browser Fallback: discover /24 subnet prefixes from URL / cached hosts / WebRTC
  const subnetSet = new Set();
  if (isPrivateIpv4(window.location.hostname)) {
    subnetSet.add(window.location.hostname.split('.').slice(0, 3).join('.'));
  }
  loadKnownLanHosts().forEach(u => {
    try {
      const hn = new URL(u).hostname;
      if (isPrivateIpv4(hn)) subnetSet.add(hn.split('.').slice(0, 3).join('.'));
    } catch (_) {}
  });
  (await extractWebRtcSubnets()).forEach(p => subnetSet.add(p));

  const subnets = Array.from(subnetSet).slice(0, 2);
  for (const prefix of subnets) {
    const batchSize = 32;
    for (let start = 1; start <= 254; start += batchSize) {
      const batch = [];
      for (let i = start; i < Math.min(255, start + batchSize); i++) {
        batch.push(probeHostPingUrl(`http://${prefix}.${i}:5080`, '局域网扫描发现', 480));
      }
      await Promise.allSettled(batch);
      if (discoveredLanDevices.size > 0 && !document.getElementById('importModal')?.classList.contains('open')) break;
    }
  }

  lanScanning = false;
  updateLanScanHeaderUI();
  renderLanDevices();
}

async function syncFromHostUrl(rawHost, btnEl) {
  let host = String(rawHost || '').trim().replace(/\\/+$/, '');
  if (!host) {
    alert('请先选择局域网设备或输入电脑端地址');
    return;
  }
  if (!/^https?:\\/\\//i.test(host)) host = 'http://' + host;
  if (!/:\\d+$/.test(new URL(host).host)) host += ':5080';

  const origText = btnEl ? btnEl.textContent : '';
  if (btnEl) { btnEl.disabled = true; btnEl.textContent = '⏳ 同步中…'; }
  try {
    let bundles = null;
    if (window.PianoScoreNative && typeof window.PianoScoreNative.syncLanBundles === 'function') {
      const waitRes = await new Promise((resolve) => {
        window._pendingNativeSyncResolver = resolve;
        window.PianoScoreNative.syncLanBundles(host);
      });
      if (!waitRes.ok) throw new Error(waitRes.errMsg || 'Native LAN sync failed');
      const rawJson = window.PianoScoreNative.consumeSyncedBundles();
      bundles = JSON.parse(rawJson);
    } else {
      const res = await fetch(`${host}/api/all_bundles`, { mode: 'cors', cache: 'no-store' });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      bundles = await res.json();
    }
    let count = 0;
    Object.keys(bundles).forEach(id => {
      const b = bundles[id];
      if (!EMBEDDED_LIBRARY[id] || (b.raw?.schema_version || 0) >= 3) {
        b.user_modified = true;
        userCustomStore[id] = b;
      }
      localStore[id] = b;
      count++;
    });
    saveKnownLanHost(host);
    savePersistedUserLibrary();
    refreshSongSelector();
    await fetchScore();

    // Also sync Vocal Practice Sheets (声乐练唱谱) from the same PC host!
    let vocalCount = 0;
    try {
      let vocalMap = null;
      if (window.PianoScoreNative && typeof window.PianoScoreNative.syncLanVocalLibrary === 'function') {
        const vRes = await new Promise((resolve) => {
          window._pendingNativeVocalSyncResolver = resolve;
          window.PianoScoreNative.syncLanVocalLibrary(host);
        });
        if (vRes.ok) {
          const rawV = window.PianoScoreNative.consumeSyncedVocalLibrary();
          if (rawV) vocalMap = JSON.parse(rawV);
        }
      } else {
        const vr = await fetch(`${host}/api/vocal_all`, { mode: 'cors', cache: 'no-store' });
        if (vr.ok) vocalMap = await vr.json();
      }
      if (vocalMap && typeof vocalMap === 'object') {
        Object.keys(vocalMap).forEach(vid => {
          const sh = vocalMap[vid];
          if (!sh || !Array.isArray(sh.rows)) return;
          vocalStore[vid] = sh;
          if (!EMBEDDED_VOCAL_LIBRARY[vid]) userVocalStore[vid] = sh;
          vocalCount++;
        });
        lastSyncedLanVocalHost = host;
        savePersistedVocalLibrary();
        refreshVocalSongSelector();
        if (activeStudioMode === 'vocal') renderCurrentVocalSheet();
      }
    } catch (_) {}

    const syncSummary = vocalCount > 0 ? `${count}首钢琴谱 + ${vocalCount}首声乐谱` : `${count}首`;
    if (btnEl) {
      btnEl.textContent = `✓ 已同步 (${syncSummary})`;
      setTimeout(() => { btnEl.disabled = false; btnEl.textContent = origText || '一键同步'; }, 2600);
    } else {
      alert(`✓ 成功从电脑同步 ${syncSummary} 并永久保存到本机曲库！`);
    }
  } catch (err) {
    if (btnEl) { btnEl.disabled = false; btnEl.textContent = origText || '一键同步'; }
    alert('连接电脑局域网设备失败，请确认手机与电脑连接同一 Wi-Fi / 热点且电脑端已启动。');
  }
}

async function syncFromPcLan() {
  const host = document.getElementById('lanSyncHost').value.trim();
  await syncFromHostUrl(host, null);
}

function exportCurrentScoreBundle() {
  if (!localStore[currentSongId]) return;
  if (!localStore[currentSongId].c_major) {
    localStore[currentSongId].c_major = transposeScoreClientSide(localStore[currentSongId].raw);
  }
  const obj = {
    format: 'pianoscore-studio-v3',
    id: currentSongId,
    title: localStore[currentSongId].raw?.title || currentSongId,
    raw: localStore[currentSongId].raw,
    c_major: localStore[currentSongId].c_major
  };
  const jsonStr = JSON.stringify(obj, null, 2);
  downloadBlob(jsonStr, `${currentSongId}.pianoscore.json`, 'application/json');
}

function applyCustomLyricsToCurrentSong() {
  const inp = document.getElementById('customLyricInput');
  const rawText = (inp.value || '').trim();
  if (!rawText || !localStore[currentSongId]) return;
  if (!localStore[currentSongId].c_major) {
    localStore[currentSongId].c_major = transposeScoreClientSide(localStore[currentSongId].raw);
  }
  const hasLrc = /\\[\\d{1,2}:\\d{2}/.test(rawText);
  const chars = Array.from(rawText.replace(/[，,。！？、\\s]+/g, ''));
  ['raw', 'c_major'].forEach(km => {
    const sc = localStore[currentSongId][km];
    if (!sc) return;
    ['easy', 'original'].forEach(diff => {
      if (hasLrc) {
        assignLyricsJS(sc.arrangements[diff], sc.title || '', rawText, sc.start_s || 0, sc.beat_dur_s || 0.5);
      } else {
        let cIdx = 0;
        sc.arrangements[diff].forEach(m => {
          m.right_hand.forEach(ev => {
            if (!ev.is_rest && !ev.is_interlude && cIdx < chars.length) {
              ev.lyric = chars[cIdx++];
            } else {
              ev.lyric = '';
            }
          });
        });
      }
    });
  });
  localStore[currentSongId].user_modified = true;
  userCustomStore[currentSongId] = localStore[currentSongId];
  savePersistedUserLibrary();
  inp.value = '';
  closeModal('importModal');
  fetchScore();
}

// ============================================================================
// Offline Client-Side Exporters (.MID, .MusicXML, Self-Contained HTML, Print PDF)
// ============================================================================
function uint8ToBase64(u8) {
  let bin = '';
  for (let i = 0; i < u8.length; i++) bin += String.fromCharCode(u8[i]);
  return btoa(bin);
}

function downloadBlob(bytesOrStr, filename, mime) {
  if (window.PianoScoreNative && typeof window.PianoScoreNative.saveDocument === 'function') {
    if (bytesOrStr instanceof Uint8Array) {
      window.PianoScoreNative.saveDocument(filename, uint8ToBase64(bytesOrStr), true, mime);
    } else {
      window.PianoScoreNative.saveDocument(filename, String(bytesOrStr), false, mime);
    }
    return;
  }
  const blob = new Blob([bytesOrStr], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  setTimeout(() => { document.body.removeChild(a); URL.revokeObjectURL(url); }, 500);
}

function triggerNativeOrWebPrint() {
  closeModal('exportModal');
  if (window.PianoScoreNative && typeof window.PianoScoreNative.printSheet === 'function') {
    window.PianoScoreNative.printSheet(scoreData ? scoreData.title : 'PianoScore');
  } else {
    setTimeout(() => window.print(), 200);
  }
}

function downloadSelfIfOffline(e) {
  if (!window.location.protocol.startsWith('http') || window.PianoScoreNative) {
    e.preventDefault();
    const htmlContent = '<!DOCTYPE html>\\n' + document.documentElement.outerHTML;
    downloadBlob(htmlContent, 'PianoScore_琴谱工坊_离线手机APP.html', 'text/html;charset=utf-8');
    return false;
  }
  return true;
}

function handlePdfExport(e) {
  if (!window.location.protocol.startsWith('http') || window.PianoScoreNative || userCustomStore[currentSongId]) {
    e.preventDefault();
    triggerNativeOrWebPrint();
    return false;
  }
  return true;
}

function downloadCurrentMidi() {
  if (!scoreData) return;
  const measures = scoreData.arrangements[currentDifficulty];
  const bpm = Math.max(40, Math.round(scoreData.bpm));
  const mpqn = Math.round(60000000 / bpm);
  const tpq = 480;

  function varLen(v) {
    const out = [v & 0x7F];
    v >>= 7;
    while (v > 0) { out.push((v & 0x7F) | 0x80); v >>= 7; }
    return out.reverse();
  }
  function u32(v) { return [(v>>>24)&255, (v>>>16)&255, (v>>>8)&255, v&255]; }
  function u16(v) { return [(v>>>8)&255, v&255]; }
  function buildTrack(events) {
    let body = [];
    events.forEach(([dt, bytes]) => { body.push(...varLen(dt), ...bytes); });
    body.push(0x00, 0xFF, 0x2F, 0x00);
    return [0x4D,0x54,0x72,0x6B, ...u32(body.length), ...body];
  }

  const t0 = buildTrack([
    [0, [0xFF, 0x51, 0x03, (mpqn>>>16)&255, (mpqn>>>8)&255, mpqn&255]],
    [0, [0xFF, 0x58, 0x04, 4, 2, 24, 8]]
  ]);

  const tracks = [t0];
  [['right_hand', 0], ['left_hand', 1]].forEach(([hk, ch]) => {
    let absEvs = [[0, [0xC0 | ch, 0]]];
    measures.forEach((m, mIdx) => {
      const barTick = mIdx * 4 * tpq;
      m[hk].forEach(ev => {
        if (ev.is_rest) return;
        const st = barTick + Math.round(ev.beat_start * tpq);
        const dur = Math.max(1, Math.round(ev.duration_beats * tpq) - 10);
        const vel = ev.velocity || 76;
        ev.pitches.forEach(mp => {
          absEvs.push([st, [0x90 | ch, mp, vel]]);
          absEvs.push([st + dur, [0x80 | ch, mp, 0]]);
        });
      });
    });
    absEvs.sort((a, b) => a[0] - b[0] || (a[1][0] & 0xF0) - (b[1][0] & 0xF0));
    let rel = [], prev = 0;
    absEvs.forEach(([t, b]) => { rel.push([t - prev, b]); prev = t; });
    tracks.push(buildTrack(rel));
  });

  const header = [0x4D,0x54,0x68,0x64, ...u32(6), ...u16(1), ...u16(tracks.length), ...u16(tpq)];
  const allBytes = new Uint8Array([...header, ...tracks[0], ...tracks[1], ...tracks[2]]);
  downloadBlob(allBytes, `${currentSongId}_${currentDifficulty}_${currentKeyMode}.mid`, 'audio/midi');
}

function downloadCurrentMusicXML() {
  if (!scoreData) return;
  const measures = scoreData.arrangements[currentDifficulty];
  const fifths = scoreData.key.fifths || 0;
  let xml = `<?xml version="1.0" encoding="UTF-8"?>\\n<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 3.1 Partwise//EN" "http://www.musicxml.org/dtds/partwise.dtd">\\n<score-partwise version="3.1">\\n  <work><work-title>${scoreData.title}</work-title></work>\\n  <part-list><score-part id="P1"><part-name>Piano</part-name></score-part></part-list>\\n  <part id="P1">\\n`;
  measures.forEach((m, idx) => {
    xml += `    <measure number="${m.measure_number}">\\n`;
    if (idx === 0) {
      xml += `      <attributes><divisions>4</divisions><key><fifths>${fifths}</fifths></key><time><beats>4</beats><beat-type>4</beat-type></time><staves>2</staves><clef number="1"><sign>G</sign><line>2</line></clef><clef number="2"><sign>F</sign><line>4</line></clef></attributes>\\n`;
    }
    [['right_hand', 1], ['left_hand', 2]].forEach(([hk, stNum]) => {
      if (stNum === 2) xml += `      <backup><duration>16</duration></backup>\\n`;
      m[hk].forEach(ev => {
        const dur = Math.max(1, Math.round(ev.duration_beats * 4));
        if (ev.is_rest) {
          xml += `      <note><rest/><duration>${dur}</duration><voice>${stNum}</voice><staff>${stNum}</staff></note>\\n`;
        } else {
          ev.pitches.forEach((mp, pIdx) => {
            const [step, alter] = PC_TO_STEP_S[mp % 12];
            const oct = Math.floor(mp / 12) - 1;
            xml += `      <note>${pIdx > 0 ? '<chord/>' : ''}<pitch><step>${step}</step>${alter ? `<alter>${alter}</alter>` : ''}<octave>${oct}</octave></pitch><duration>${dur}</duration><voice>${stNum}</voice><staff>${stNum}</staff></note>\\n`;
          });
        }
      });
    });
    xml += `    </measure>\\n`;
  });
  xml += `  </part>\\n</score-partwise>`;
  downloadBlob(xml, `${currentSongId}_${currentDifficulty}_${currentKeyMode}.musicxml`, 'application/vnd.recordare.musicxml+xml');
}

function updateExportLinks() {
  const base = `/export/${currentSongId}/${currentDifficulty}/${currentKeyMode}`;
  const pdfEl = document.getElementById('dl_pdf');
  if (pdfEl) pdfEl.href = `${base}/pdf`;
}

async function openExportModal() {
  updateExportLinks();
  openModal('exportModal');
  if (window.location.protocol.startsWith('http') && !window.PianoScoreNative) {
    try {
      const res = await fetch('/api/qrcode');
      const data = await res.json();
      document.getElementById('qrSvgBox').innerHTML = data.qr_svg;
      document.getElementById('lanUrlText').textContent = data.lan_url;
    } catch (e) {
      document.getElementById('qrSection').style.display = 'none';
    }
  } else {
    document.getElementById('qrSection').style.display = 'none';
  }
}

function openModal(id) { document.getElementById(id).classList.add('open'); }
function closeModal(id) { document.getElementById(id).classList.remove('open'); }

// ============================================================================
// 100% Client-Side In-Browser Offline Audio-to-Piano Transcriber (WebAudio DSP)
// ============================================================================
function transposeScoreClientSide(raw) {
  const s = JSON.parse(JSON.stringify(raw));
  const semi = ((0 - s.key.rel_major_tonic_pc) % 12 + 12) % 12;
  const shift = semi > 6 ? semi - 12 : semi;
  if (shift === 0) return s;
  s.key.tonic_pc = (s.key.tonic_pc + shift + 12) % 12;
  s.key.rel_major_tonic_pc = 0;
  s.key.fifths = 0;
  s.key.use_flats = false;
  s.key.tonic_name = 'C';
  s.key.key_name = s.key.mode === 'minor' ? 'A Minor (1=C White-Key)' : 'C Major (1=C White-Key)';
  ['easy', 'original'].forEach(d => {
    const rhLeads = [];
    s.arrangements[d].forEach(m => m.right_hand.forEach(ev => { if (!ev.is_rest) rhLeads.push(ev.lead_pitch + shift); }));
    rhLeads.sort((a, b) => a - b);
    const medRh = rhLeads.length ? rhLeads[Math.floor(rhLeads.length / 2)] : 67;
    const minRh = rhLeads.length ? rhLeads[0] : 60;
    const rhOctAdj = (medRh < 63 || minRh < 57) ? 12 : (medRh > 73 ? -12 : 0);
    const rhShift = shift + rhOctAdj;

    const qSuffix = { maj: '', min: 'm', maj7: 'maj7', m7: 'm7', '7': '7', sus4: 'sus4' };
    s.arrangements[d].forEach(m => {
      m.chords.forEach(c => {
        const oldRoot = c.root_pc;
        const oldBass = (c.bass_pc !== undefined) ? c.bass_pc : oldRoot;
        c.root_pc = (oldRoot + shift + 12) % 12;
        c.bass_pc = (oldBass + shift + 12) % 12;
        const baseSym = PC_SHARP[c.root_pc] + (qSuffix[c.quality] ?? (c.quality === 'min' ? 'm' : ''));
        c.symbol = (c.bass_pc !== c.root_pc) ? `${baseSym}/${PC_SHARP[c.bass_pc]}` : baseSym;
      });
      m.right_hand.forEach(ev => {
        if (ev.is_rest) return;
        ev.pitches = ev.pitches.map(p => p + rhShift);
        ev.lead_pitch = Math.max(...ev.pitches);
        const [nn, jp] = helperToNnJp(ev.lead_pitch, 0);
        ev.note_name = nn;
        ev.jianpu = jp;
      });
      [0.0, 2.0].forEach(hb0 => {
        const hevs = m.left_hand.filter(ev => !ev.is_rest && ev.beat_start >= hb0 - 0.01 && ev.beat_start < hb0 + 1.99);
        if (!hevs.length) return;
        const minP = Math.min(...hevs.map(e => Math.min(...e.pitches))) + shift;
        const lhAdj = minP < 38 ? 12 : (minP > 50 ? -12 : 0);
        hevs.forEach(ev => {
          ev.pitches = ev.pitches.map(p => p + shift + lhAdj);
          ev.lead_pitch = Math.max(...ev.pitches);
          const [nn, jp] = helperToNnJp(ev.lead_pitch, 0);
          ev.note_name = nn;
          ev.jianpu = jp;
        });
      });
    });
    assignErgonomicRhFingeringDpJS(s.arrangements[d]);
  });
  return s;
}

// Full Client-Side Biomechanical Viterbi DP Fingering Solver (identical rules to Python transcriber.py)
const RH_PAIR_SPANS_JS = {
  '1_2': [1, 2.0, 5], '1_3': [2, 4.0, 7], '1_4': [4, 6.5, 9], '1_5': [6, 9.5, 14],
  '2_3': [1, 2.0, 3], '2_4': [2, 3.8, 5], '2_5': [4, 6.5, 8],
  '3_4': [1, 1.5, 2], '3_5': [2, 3.8, 5],
  '4_5': [1, 1.8, 3]
};
const BLACK_PCS_JS = new Set([1, 3, 6, 8, 10]);

function assignErgonomicRhFingeringDpJS(measures) {
  const voicedRefs = [];
  measures.forEach((m, mIdx) => {
    m.left_hand.forEach(lhEv => {
      if (!lhEv.is_rest && !lhEv.fingering_label) lhEv.fingering_label = String(lhEv.fingering || 1);
    });
    m.right_hand.forEach(ev => {
      if (!ev.is_rest && ev.pitches && ev.pitches.length > 0) {
        voicedRefs.push([mIdx * 4.0 + ev.beat_start, ev]);
      }
    });
  });
  const nEv = voicedRefs.length;
  if (nEv === 0) return;

  const dp = Array.from({ length: nEv }, () => new Float64Array(5).fill(1e9));
  const back = Array.from({ length: nEv }, () => new Int32Array(5));

  function unaryCost(idx, fLead) {
    const ev = voicedRefs[idx][1];
    const pLead = ev.lead_pitch;
    const pitches = ev.pitches;
    const isBlack = BLACK_PCS_JS.has(pLead % 12);
    let c = 0.0;
    if (pitches.length >= 3) {
      if (fLead <= 3) c += 650.0;
    } else if (pitches.length === 2) {
      const span = pLead - Math.min(...pitches);
      if (fLead <= 2) c += 500.0;
      else if (span >= 5 && fLead < 4) c += 18.0;
    }
    if (isBlack) {
      if (fLead === 1) c += 7.5;
      else if (fLead === 5 && pitches.length === 1) c += 4.0;
    }
    const idealF = 1.0 + 4.0 * Math.max(0.0, Math.min(1.0, (pLead - 60.0) / 13.0));
    c += 0.65 * Math.abs(fLead - idealF);

    const pPrev = idx > 0 ? voicedRefs[idx - 1][1].lead_pitch : pLead;
    const pNext = idx + 1 < nEv ? voicedRefs[idx + 1][1].lead_pitch : pLead;
    if (pLead > pPrev && pLead >= pNext && (pLead - Math.min(pPrev, pNext)) >= 2) {
      if (fLead === 1) c += 35.0;
      else if (fLead === 2 && (pLead - Math.min(pPrev, pNext)) >= 4) c += 12.0;
    }
    if (pLead < pPrev && pLead <= pNext && (Math.max(pPrev, pNext) - pLead) >= 2) {
      if (fLead === 5) c += 45.0;
      else if (fLead === 4 && pitches.length === 1) c += 25.0;
    }
    return c;
  }

  for (let fi = 0; fi < 5; fi++) dp[0][fi] = unaryCost(0, fi + 1);

  for (let idx = 1; idx < nEv; idx++) {
    const [tPrev, evPrev] = voicedRefs[idx - 1];
    const [tCur, evCur] = voicedRefs[idx];
    const dpSemi = evCur.lead_pitch - evPrev.lead_pitch;
    const hasBreath = ((tCur - tPrev) - evPrev.duration_beats) >= 0.95;

    for (let fCurIdx = 0; fCurIdx < 5; fCurIdx++) {
      const fCur = fCurIdx + 1;
      const uC = unaryCost(idx, fCur);
      let bestPrev = 0, bestVal = 1e12;

      for (let fPrevIdx = 0; fPrevIdx < 5; fPrevIdx++) {
        const fPrev = fPrevIdx + 1;
        const df = fCur - fPrev;
        let tC = 0.0;

        if (dpSemi === 0) {
          tC = (df === 0) ? 0.0 : (3.5 + 1.5 * Math.abs(df));
        } else if (hasBreath) {
          tC = (df === 0) ? 4.0 : (((dpSemi > 0 && df < 0) || (dpSemi < 0 && df > 0)) ? 6.5 : 0.8);
        } else if (dpSemi > 0) {
          if (df === 0) tC = 450.0;
          else if (df > 0) {
            const [minS, idealS, maxS] = RH_PAIR_SPANS_JS[`${fPrev}_${fCur}`];
            if (dpSemi > maxS) tC = 180.0 + 35.0 * (dpSemi - maxS);
            else if (dpSemi < minS) tC = 7.5 * (minS - dpSemi);
            else tC = 0.45 * Math.abs(dpSemi - idealS);
          } else {
            if (fCur === 1 && (fPrev >= 2 && fPrev <= 4) && dpSemi >= 1 && dpSemi <= 3 && !BLACK_PCS_JS.has(evCur.lead_pitch % 12)) tC = 5.2;
            else tC = 600.0;
          }
        } else {
          const dist = -dpSemi;
          if (df === 0) tC = 450.0;
          else if (df < 0) {
            const [minS, idealS, maxS] = RH_PAIR_SPANS_JS[`${fCur}_${fPrev}`];
            if (dist > maxS) tC = 180.0 + 35.0 * (dist - maxS);
            else if (dist < minS) tC = 7.5 * (minS - dist);
            else tC = 0.45 * Math.abs(dist - idealS);
          } else {
            if (fPrev === 1 && (fCur === 2 || fCur === 3) && dist >= 1 && dist <= 3) tC = 5.2;
            else tC = 600.0;
          }
        }

        const candVal = dp[idx - 1][fPrevIdx] + tC + uC;
        if (candVal < bestVal) { bestVal = candVal; bestPrev = fPrevIdx; }
      }
      dp[idx][fCurIdx] = bestVal;
      back[idx][fCurIdx] = bestPrev;
    }
  }

  const optF = new Int32Array(nEv);
  let bestLast = 0;
  for (let fi = 1; fi < 5; fi++) if (dp[nEv - 1][fi] < dp[nEv - 1][bestLast]) bestLast = fi;
  optF[nEv - 1] = bestLast + 1;
  for (let idx = nEv - 2; idx >= 0; idx--) {
    optF[idx] = back[idx + 1][optF[idx + 1] - 1] + 1;
  }

  for (let idx = 0; idx < nEv; idx++) {
    const ev = voicedRefs[idx][1];
    const fLead = optF[idx];
    ev.fingering = fLead;
    const sortedP = [...ev.pitches].sort((a, b) => a - b);
    if (sortedP.length >= 3) {
      const fTop = Math.max(4, fLead);
      ev.fingering = fTop;
      let fMid = (sortedP[1] - sortedP[0]) <= 4 ? 2 : 3;
      if (fMid >= fTop) fMid = fTop - 1;
      ev.low_fingering = 1;
      ev.fingering_label = `1/${fMid}/${fTop}`;
    } else if (sortedP.length === 2) {
      const span = ev.lead_pitch - sortedP[0];
      const fLow = (span >= 5 || fLead <= 3) ? 1 : 2;
      ev.low_fingering = fLow;
      ev.fingering_label = `${fLow}/${fLead}`;
    } else {
      ev.fingering_label = String(fLead);
    }
  }
}

const SONG_LRC_DB_JS = {
  '茉莉花': [[6.67,'好一朵美丽的茉莉花'],[13.33,'好一朵美丽的茉莉花'],[20.00,'芬芳美丽满枝桠'],[26.67,'又香又白人人夸'],[30.00,'让我来将你摘下'],[33.33,'送给别人家'],[36.67,'茉莉花呀茉莉花']],
  '欢乐颂': [[5.00,'欢乐女神圣洁美丽'],[10.00,'灿烂光芒照大地'],[15.00,'我们怀着火热心情'],[20.00,'走进你的圣殿里']]
};

function parseLrcEntriesJS(rawText) {
  if (!rawText || !rawText.trim()) return [];
  const entries = [];
  const re = /\\[(\\d{1,2}):(\\d{2}(?:\\.\\d{1,3})?)\\]\\s*([^\\[\\r\\n]*)/g;
  let m;
  while ((m = re.exec(rawText)) !== null) {
    const t = parseInt(m[1], 10) * 60.0 + parseFloat(m[2]);
    const txt = (m[3] || '').replace(/[，,。！？、；：""''（）()《》…\\s]+/g, '');
    if (txt && !/^(作词|作曲|编曲|演唱|词|曲)/.test(txt)) entries.push([t, txt]);
  }
  entries.sort((a, b) => a[0] - b[0]);
  return entries;
}

function subdivideNotesForSyllablesJS(measures, candRefs, targetCount) {
  for (let step = candRefs.length; step < targetCount; step++) {
    let bestIdx = -1, bestDur = 0.75;
    candRefs.forEach(([mi, ei], idx) => {
      const ev = measures[mi].right_hand[ei];
      if (ev.duration_beats >= 1.0 && ev.duration_beats > bestDur) {
        bestDur = ev.duration_beats;
        bestIdx = idx;
      }
    });
    if (bestIdx < 0) break;
    const [mi, ei] = candRefs[bestIdx];
    const rh = measures[mi].right_hand;
    const orig = rh[ei];
    const d0 = orig.duration_beats <= 1.5 ? 0.5 : orig.duration_beats * 0.5;
    const d1 = +(orig.duration_beats - d0).toFixed(4);
    orig.duration_beats = d0;
    const copyEv = JSON.parse(JSON.stringify(orig));
    copyEv.beat_start = +(orig.beat_start + d0).toFixed(4);
    copyEv.duration_beats = d1;
    if (copyEv.pitches && copyEv.pitches.length > 1) copyEv.pitches = [copyEv.lead_pitch];
    rh.splice(ei + 1, 0, copyEv);
    const updated = [];
    candRefs.forEach(([rm, rei], rIdx) => {
      if (rIdx === bestIdx) { updated.push([rm, rei]); updated.push([rm, rei + 1]); }
      else if (rm === mi && rei > ei) updated.push([rm, rei + 1]);
      else updated.push([rm, rei]);
    });
    candRefs.splice(0, candRefs.length, ...updated);
  }
}

function assignLyricsJS(measures, title, customLyricsRaw, startS = 0.0, beatDurS = 0.5) {
  measures.forEach(m => m.right_hand.forEach(ev => { ev.lyric = ''; }));
  const nM = measures.length;
  if (!nM) return;

  let lrcAbs = parseLrcEntriesJS(customLyricsRaw);
  if (lrcAbs.length === 0 && (!customLyricsRaw || !customLyricsRaw.trim())) {
    Object.keys(SONG_LRC_DB_JS).forEach(k => { if (title.includes(k)) lrcAbs = SONG_LRC_DB_JS[k]; });
  }

  const scoreDurS = nM * 4.0 * beatDurS + 1.0;
  if (lrcAbs.length > 0) {
    const local = [];
    lrcAbs.forEach(([tAbs, txt], i) => {
      const rel0 = tAbs - startS;
      if (rel0 < -0.45 || rel0 >= scoreDurS - 0.35) return;
      local.push([Math.max(0, rel0), txt]);
    });
    if (local.length > 0) {
      const used = new Set();
      local.forEach(([rel0, txt], idx) => {
        const chars = Array.from(txt);
        const nextT = (idx + 1 < local.length) ? local[idx + 1][0] : (scoreDurS + 2.0);
        const winLo = rel0 - 0.28 * beatDurS - 0.12;
        const winHi = nextT - 0.06;
        const candRefs = [];
        measures.forEach((m, mi) => {
          m.right_hand.forEach((ev, ei) => {
            const key = `${mi}_${ei}`;
            if (ev.is_rest || ev.is_interlude || used.has(key)) return;
            const tNote = (mi * 4.0 + ev.beat_start) * beatDurS;
            if (tNote >= winLo && tNote < winHi) candRefs.push([mi, ei]);
          });
        });
        if (!candRefs.length) return;
        if (candRefs.length < chars.length) subdivideNotesForSyllablesJS(measures, candRefs, chars.length);
        if (chars.length <= candRefs.length) {
          chars.forEach((ch, ci) => {
            const [mi, ei] = candRefs[ci];
            measures[mi].right_hand[ei].lyric = ch;
            used.add(`${mi}_${ei}`);
          });
        } else {
          candRefs.forEach(([mi, ei], ci) => {
            const c0 = Math.round(ci * chars.length / candRefs.length);
            const c1 = Math.round((ci + 1) * chars.length / candRefs.length);
            measures[mi].right_hand[ei].lyric = chars.slice(c0, Math.max(c0 + 1, c1)).join('');
            used.add(`${mi}_${ei}`);
          });
        }
      });
      assignErgonomicRhFingeringDpJS(measures);
      return;
    }
  }

  // Plain-text fallback
  if (!customLyricsRaw || !customLyricsRaw.trim()) return;
  const phrases = customLyricsRaw.split(/[\\r\\n。！？；;]+/).map(s => s.replace(/[，,。！？、\\s]+/g, '')).filter(Boolean);
  if (!phrases.length) return;
  const barsPerP = Math.max(2, Math.round(nM / phrases.length));
  phrases.forEach((pStr, pIdx) => {
    const m0 = pIdx * barsPerP;
    if (m0 >= nM) return;
    const m1 = Math.min(nM, m0 + barsPerP);
    const chars = Array.from(pStr);
    const candRefs = [];
    for (let mi = m0; mi < m1; mi++) {
      measures[mi].right_hand.forEach((ev, ei) => { if (!ev.is_rest && !ev.is_interlude) candRefs.push([mi, ei]); });
    }
    if (!candRefs.length) return;
    if (candRefs.length < chars.length) subdivideNotesForSyllablesJS(measures, candRefs, chars.length);
    if (chars.length <= candRefs.length) {
      chars.forEach((ch, ci) => { const [mi, ei] = candRefs[ci]; measures[mi].right_hand[ei].lyric = ch; });
    } else {
      candRefs.forEach(([mi, ei], ci) => {
        const c0 = Math.round(ci * chars.length / candRefs.length);
        const c1 = Math.round((ci + 1) * chars.length / candRefs.length);
        measures[mi].right_hand[ei].lyric = chars.slice(c0, Math.max(c0 + 1, c1)).join('');
      });
    }
  });
  assignErgonomicRhFingeringDpJS(measures);
}

async function transcribeAudioOfflineInBrowser(file, startS, nMeasures, customLyricsRaw) {
  const actx = new (window.AudioContext || window.webkitAudioContext)();
  const arrayBuf = await file.arrayBuffer();
  const audioBuf = await actx.decodeAudioData(arrayBuf);
  const sr = audioBuf.sampleRate;
  const ch0 = audioBuf.getChannelData(0);
  const ch1 = audioBuf.numberOfChannels >= 2 ? audioBuf.getChannelData(1) : ch0;
  const iStart = Math.min(ch0.length - 1, Math.max(0, Math.floor(startS * sr)));

  // Build stereo center-emphasized vocal signal + full mix across the FULL song (up to 360s)
  const maxSamples = Math.min(ch0.length - iStart, Math.floor(sr * 360));
  const voxSig = new Float32Array(maxSamples);
  const mixSig = new Float32Array(maxSamples);
  for (let i = 0; i < maxSamples; i++) {
    const l = ch0[iStart + i] || 0, r = ch1[iStart + i] || 0;
    const mid = 0.5 * (l + r), side = 0.5 * (l - r);
    mixSig[i] = mid;
    voxSig[i] = Math.abs(mid) > 0.85 * Math.abs(side) ? mid * (1.0 - 0.55 * Math.min(1.0, Math.abs(side) / (Math.abs(mid) + 1e-6))) : mid * 0.25;
  }

  // 1) BPM Estimation via Onset Energy Envelope Autocorrelation (66..148 BPM)
  const envHop = Math.floor(sr * 0.02);
  const maxEnvFrames = Math.min(3600, Math.floor(maxSamples / envHop));
  const onsetEnv = new Float64Array(maxEnvFrames);
  let prevE = 0;
  for (let i = 0; i < maxEnvFrames; i++) {
    let e = 0;
    const base = i * envHop;
    for (let k = 0; k < envHop; k += 4) { const v = mixSig[base + k] || 0; e += v * v; }
    e = Math.sqrt(e / Math.max(1, envHop / 4));
    onsetEnv[i] = Math.max(0, e - prevE);
    prevE = e;
  }
  let bestBpm = 88, bestAc = -1;
  for (let candBpm = 66; candBpm <= 148; candBpm += 2) {
    const lag = Math.round((60.0 / candBpm) / 0.02);
    let ac = 0;
    for (let i = 0; i + lag < maxEnvFrames; i++) ac += onsetEnv[i] * onsetEnv[i + lag];
    const prior = Math.exp(-0.5 * Math.pow((candBpm - 88) / 38, 2));
    if (ac * prior > bestAc) { bestAc = ac * prior; bestBpm = candBpm; }
  }
  const bpm = bestBpm;
  const beatDurS = 60.0 / bpm;
  const availMeasures = Math.max(4, Math.floor((maxSamples / sr) / (4.0 * beatDurS)));
  nMeasures = (!nMeasures || nMeasures <= 0) ? Math.min(160, availMeasures) : Math.min(200, nMeasures, availMeasures);
  const slotDurS = beatDurS * 0.5;
  const nSlots = nMeasures * 8;

  // 2) Full-Register Vocal Salience [B2 (47)..F#5 (78)] + Formant Weighting + Viterbi Pitch Continuity
  const pMin = 47, pMax = 78, nP = pMax - pMin + 1;
  const chromaAcc = new Float64Array(12);
  const bassAcc = new Float64Array(12);
  const halfBarChroma = Array.from({ length: nMeasures * 2 }, () => new Float64Array(12));
  const slotSal = Array.from({ length: nSlots }, () => new Float64Array(nP));
  const slotActive = new Uint8Array(nSlots);

  function goertzelMag(sig, t0, winLen, freq) {
    if (freq >= 0.46 * sr || freq < 55) return 0;
    const omega = 2.0 * Math.PI * freq / sr;
    const coeff = 2.0 * Math.cos(omega);
    let q1 = 0, q2 = 0;
    for (let i = 0; i < winLen; i += 2) {
      const q0 = coeff * q1 - q2 + sig[t0 + i];
      q2 = q1; q1 = q0;
    }
    return Math.sqrt(Math.max(0, q1 * q1 + q2 * q2 - coeff * q1 * q2));
  }

  for (let s = 0; s < nSlots; s++) {
    const t0 = Math.floor(s * slotDurS * sr);
    const winLen = Math.min(2048, maxSamples - t0);
    if (winLen < 512) continue;
    let rms = 0;
    for (let i = 0; i < winLen; i += 2) rms += voxSig[t0 + i] * voxSig[t0 + i];
    rms = Math.sqrt(rms / (winLen / 2));
    if (rms < 0.008) continue;
    slotActive[s] = 1;
    const hbIdx = Math.floor(s / 4);

    for (let mp = 38; mp <= 51; mp++) {
      const bm = goertzelMag(mixSig, t0, winLen, 440.0 * Math.pow(2.0, (mp - 69.0) / 12.0));
      bassAcc[mp % 12] += bm;
    }

    for (let pi = 0; pi < nP; pi++) {
      const mp = pMin + pi;
      const f0 = 440.0 * Math.pow(2.0, (mp - 69.0) / 12.0);
      let lowH = 0, formH = 0;
      for (let h = 1; h <= 6; h++) {
        const fh = f0 * h;
        if (fh > 4200) break;
        const mVal = goertzelMag(voxSig, t0, winLen, fh) * Math.pow(0.86, h - 1);
        if (fh < 420) lowH += mVal; else formH += mVal;
      }
      const subH = (f0 * 0.5 >= 110 ? goertzelMag(voxSig, t0, winLen, f0 * 0.5) : 0) + 0.6 * goertzelMag(voxSig, t0, winLen, f0 * 1.5);
      const val = Math.max(0, (0.42 * lowH + 0.90 * formH) - 0.35 * subH);
      slotSal[s][pi] = val;
      chromaAcc[mp % 12] += val;
      halfBarChroma[hbIdx][mp % 12] += val;
    }
  }

  // Viterbi across slots + Rigid Whole-Song Octave Shift (zero mid-phrase octave folding!)
  const dp = Array.from({ length: nSlots }, () => new Float64Array(nP));
  const bk = Array.from({ length: nSlots }, () => new Int32Array(nP));
  let maxSVal = 1e-9;
  for (let s = 0; s < nSlots; s++) for (let pi = 0; pi < nP; pi++) if (slotSal[s][pi] > maxSVal) maxSVal = slotSal[s][pi];
  for (let pi = 0; pi < nP; pi++) dp[0][pi] = slotSal[0][pi] / maxSVal;
  for (let s = 1; s < nSlots; s++) {
    for (let c = 0; c < nP; c++) {
      let bestV = -1e9, bestP = c;
      for (let p = 0; p < nP; p++) {
        const d = Math.abs(c - p);
        const pen = d === 0 ? 0.08 : (-0.045 * d - (d > 7 ? 0.35 : 0) - (d === 12 ? 0.65 : 0) - (d > 12 ? 1.5 : 0));
        const v = dp[s - 1][p] + pen;
        if (v > bestV) { bestV = v; bestP = p; }
      }
      dp[s][c] = bestV + (slotSal[s][c] / maxSVal);
      bk[s][c] = bestP;
    }
  }
  const rawTrack = new Int32Array(nSlots);
  let lastBest = 0;
  for (let pi = 1; pi < nP; pi++) if (dp[nSlots - 1][pi] > dp[nSlots - 1][lastBest]) lastBest = pi;
  rawTrack[nSlots - 1] = lastBest;
  for (let s = nSlots - 2; s >= 0; s--) rawTrack[s] = bk[s + 1][rawTrack[s + 1]];

  const voicedRaw = [];
  for (let s = 0; s < nSlots; s++) if (slotActive[s]) voicedRaw.push(pMin + rawTrack[s]);
  voicedRaw.sort((a, b) => a - b);
  const medRaw = voicedRaw.length ? voicedRaw[Math.floor(voicedRaw.length / 2)] : 60;
  const octShift = 12 * Math.round((67.0 - medRaw) / 12.0);

  const slotMidis = [];
  for (let s = 0; s < nSlots; s++) {
    if (!slotActive[s]) { slotMidis.push(null); continue; }
    let mp = pMin + rawTrack[s] + octShift;
    while (mp < 58) mp += 12;
    while (mp > 81) mp -= 12;
    slotMidis.push(mp);
  }
  for (let s = 1; s < nSlots; s++) {
    if (slotMidis[s] === null && slotMidis[s - 1] !== null && (s % 2) === 1) slotMidis[s] = slotMidis[s - 1];
  }

  // 3) Scale-Contrast + Bass-Root Key Detection
  const majIvs = [0, 2, 4, 5, 7, 9, 11];
  let bestTonic = 0, bestKeyScore = -1e9;
  for (let t = 0; t < 12; t++) {
    const inSet = new Set(majIvs.map(iv => (t + iv) % 12));
    let inSum = 0, outSum = 0;
    for (let p = 0; p < 12; p++) { if (inSet.has(p)) inSum += chromaAcc[p]; else outSum += chromaAcc[p]; }
    const sc = (inSum - 1.35 * outSum) + 0.65 * bassAcc[t] - 0.18 * bassAcc[(t + 7) % 12];
    if (sc > bestKeyScore) { bestKeyScore = sc; bestTonic = t; }
  }
  const fifthsMap = {0:0, 7:1, 2:2, 9:3, 4:4, 11:5, 5:-1, 10:-2, 3:-3, 8:-4, 1:-5, 6:6};
  const diatonicChords = [
    { deg: 0, q: 'maj', iv: [0, 4, 7] },
    { deg: 2, q: 'min', iv: [0, 3, 7] },
    { deg: 4, q: 'min', iv: [0, 3, 7] },
    { deg: 5, q: 'maj', iv: [0, 4, 7] },
    { deg: 7, q: 'maj', iv: [0, 4, 7] },
    { deg: 9, q: 'min', iv: [0, 3, 7] }
  ].map(c => {
    const rpc = (bestTonic + c.deg) % 12;
    return { root_pc: rpc, quality: c.q, intervals: c.iv, symbol: PC_SHARP[rpc] + (c.q === 'min' ? 'm' : '') };
  });

  const decodedChords = halfBarChroma.map((cVec, hbI) => {
    let bestC = diatonicChords[hbI % diatonicChords.length], bestS = -1;
    diatonicChords.forEach(dc => {
      const score = cVec[dc.root_pc] * 1.1 + cVec[(dc.root_pc + dc.intervals[1]) % 12] * 0.9 + cVec[(dc.root_pc + 7) % 12] * 0.95;
      if (score > bestS) { bestS = score; bestC = dc; }
    });
    return bestC;
  });

  const titleStr = file.name.replace(/\\.[^.]+$/, '');
  const arrangements = { easy: [], original: [] };
  ['easy', 'original'].forEach(diff => {
    let prevLhRoot = 43;
    for (let m = 0; m < nMeasures; m++) {
      const ch1 = decodedChords[2 * m];
      const ch2 = decodedChords[2 * m + 1];
      const chords = [
        { beat: 0.0, symbol: ch1.symbol, root_pc: ch1.root_pc, quality: ch1.quality },
        { beat: 2.0, symbol: ch2.symbol, root_pc: ch2.root_pc, quality: ch2.quality }
      ];
      const rh = [];
      let s = 0;
      while (s < 8) {
        const mp = slotMidis[m * 8 + s];
        const maxLen = s < 4 ? (4 - s) : (8 - s);
        let len = 1;
        while (len < maxLen && slotMidis[m * 8 + s + len] === mp) len++;
        if (len === 3 && (s % 2) === 1) len = 2;
        const bPos = s * 0.5;
        const durB = len * 0.5;
        const chAct = bPos < 2.0 ? ch1 : ch2;

        if (mp === null) {
          rh.push({ is_rest: true, beat_start: bPos, duration_beats: durB, pitches: [] });
        } else {
          const [nn, jp] = helperToNnJp(mp, bestTonic);
          const pitches = [mp];
          if (diff === 'original' && (bPos === 0.0 || bPos === 2.0) && durB >= 1.0) {
            const cPcs = new Set(chAct.intervals.map(iv => (chAct.root_pc + iv) % 12));
            for (let cb = mp - 3; cb >= Math.max(58, mp - 7); cb--) {
              if (cPcs.has(cb % 12)) { pitches.unshift(cb); break; }
            }
          }
          rh.push({
            is_rest: false, is_interlude: false, beat_start: bPos, duration_beats: durB,
            pitches, lead_pitch: mp, note_name: nn, jianpu: jp, fingering: 3, fingering_label: '3', lyric: ''
          });
        }
        s += len;
      }

      const lh = [];
      [[0.0, ch1], [2.0, ch2]].forEach(([b0, chObj]) => {
        const cands = [36 + chObj.root_pc, 48 + chObj.root_pc].filter(r => r >= 38 && r <= 49);
        const bRoot = cands.length > 0
          ? cands.reduce((a, b) => Math.abs(a - prevLhRoot) <= Math.abs(b - prevLhRoot) ? a : b)
          : (38 + ((chObj.root_pc - 2 + 12) % 12));
        prevLhRoot = bRoot;

        if (diff === 'easy') {
          const [n1, j1] = helperToNnJp(bRoot, bestTonic);
          const [n5, j5] = helperToNnJp(bRoot + 7, bestTonic);
          lh.push({ is_rest:false, beat_start:b0, duration_beats:1.0, pitches:[bRoot], lead_pitch:bRoot, note_name:n1, jianpu:j1, fingering:5, fingering_label:'5' });
          lh.push({ is_rest:false, beat_start:b0+1.0, duration_beats:1.0, pitches:[bRoot+7], lead_pitch:bRoot+7, note_name:n5, jianpu:j5, fingering:1, fingering_label:'1' });
        } else {
          [[bRoot, 5], [bRoot+7, 2], [bRoot+12, 1], [bRoot+7, 2]].forEach(([p, fNum], idx) => {
            const [na, ja] = helperToNnJp(p, bestTonic);
            lh.push({ is_rest:false, beat_start:b0 + idx*0.5, duration_beats:0.5, pitches:[p], lead_pitch:p, note_name:na, jianpu:ja, fingering:fNum, fingering_label:String(fNum) });
          });
        }
      });
      arrangements[diff].push({ measure_number: m + 1, chords, right_hand: rh, left_hand: lh });
    }
    assignErgonomicRhFingeringDpJS(arrangements[diff]);
    assignLyricsJS(arrangements[diff], titleStr, customLyricsRaw, startS, beatDurS);
  });

  const raw = {
    title: titleStr,
    schema_version: 3,
    start_s: startS,
    bpm, beat_dur_s: beatDurS, n_measures: nMeasures,
    key: {
      tonic_pc: bestTonic, rel_major_tonic_pc: bestTonic, mode: 'major',
      fifths: fifthsMap[bestTonic] || 0, use_flats: (fifthsMap[bestTonic] || 0) < 0,
      key_name: `${PC_SHARP[bestTonic]} Major`, tonic_name: PC_SHARP[bestTonic]
    },
    arrangements
  };
  return { raw, c_major: transposeScoreClientSide(raw) };
}

async function submitAudioUpload() {
  const inp = document.getElementById('audioFileInput');
  if (!inp.files || inp.files.length === 0) { alert('请先选择一个音频文件'); return; }
  const btn = document.getElementById('uploadSubmitBtn');
  btn.textContent = '⏳ 正在分析整首音频（前奏/主歌/副歌/间奏）并生成钢琴谱…';
  btn.disabled = true;

  const pickedFile = inp.files[0];
  const startS = Math.max(0, parseFloat(document.getElementById('upStartS').value || '0'));
  const maxM = parseInt(document.getElementById('upMeasures').value || '0', 10);
  const customLyricsRaw = (document.getElementById('upLyricsText')?.value || '').trim();

  try {
    let newId = null;
    if (window.location.protocol.startsWith('http') && !window.PianoScoreNative) {
      try {
        const fd = new FormData();
        fd.append('file', pickedFile);
        fd.append('start_s', String(startS));
        fd.append('max_measures', String(maxM));
        fd.append('lyrics', customLyricsRaw);
        const res = await fetch('/api/upload', { method: 'POST', body: fd });
        const data = await res.json();
        if (data.song_id) {
          newId = data.song_id;
          try { origAudioBlobUrls[newId] = URL.createObjectURL(pickedFile); } catch (_) {}
          registerImportedBundle(newId, data.score, data.c_major);
        }
      } catch (e) {}
    }
    if (!newId) {
      const bundle = await transcribeAudioOfflineInBrowser(pickedFile, startS, maxM, customLyricsRaw);
      newId = `audio_${Date.now()}`;
      try { origAudioBlobUrls[newId] = URL.createObjectURL(pickedFile); } catch (_) {}
      registerImportedBundle(newId, bundle.raw, bundle.c_major);
    }
    closeModal('uploadModal');
  } finally {
    btn.textContent = '开始生成整首钢琴谱';
    btn.disabled = false;
  }
}

// ============================================================================
// Online Song Catalog Search, Local Full-Song Scanner, URL Importer & LRCLIB
// ============================================================================
let onlinePreviewAudio = null;
let onlinePreviewBtnEl = null;
let lastOnlineLyricsResults = [];

function stopOnlinePreviewAudio() {
  if (onlinePreviewAudio) {
    try { onlinePreviewAudio.pause(); } catch (_) {}
    onlinePreviewAudio = null;
  }
  if (onlinePreviewBtnEl) {
    onlinePreviewBtnEl.textContent = onlinePreviewBtnEl.getAttribute('data-orig-lbl') || '▶ 试听';
    onlinePreviewBtnEl = null;
  }
}

function openOnlineModal(prefill) {
  openModal('onlineModal');
  if (window.location.protocol.startsWith('http') && !window.PianoScoreNative) {
    loadLocalFullAudioFiles();
  }
  const inp = document.getElementById('onlineSearchInput');
  if (prefill && inp) {
    inp.value = prefill;
    runOnlineSongAndLyricsSearch();
  }
}

async function loadLocalFullAudioFiles() {
  const panel = document.getElementById('localAudioScannerPanel');
  const box = document.getElementById('localAudioFilesContainer');
  const tag = document.getElementById('localAudioCountTag');
  if (!panel || !box) return;
  try {
    const res = await fetch('/api/local_audio_files');
    if (!res.ok) return;
    const data = await res.json();
    const files = data.files || [];
    panel.style.display = 'block';
    if (tag) tag.textContent = files.length ? `共 ${files.length} 首整曲` : '整首无损直读';
    box.innerHTML = '';
    if (!files.length) {
      box.innerHTML = '<div class="lan-empty">暂未在 ~/音乐 或 ~/下载 发现音频文件，从 24bit.net 下载保存后点「刷新目录」即可显示。</div>';
      return;
    }
    files.forEach(f => {
      const card = document.createElement('div');
      card.className = 'online-card';
      const meta = document.createElement('div');
      meta.className = 'oc-meta';
      const b = document.createElement('b');
      b.textContent = f.title;
      const sm = document.createElement('small');
      sm.textContent = `📁 ${f.folder} · 整首${f.format === 'FLAC' ? '无损 FLAC' : f.format} (${f.sizeMB} MB)`;
      meta.appendChild(b);
      meta.appendChild(sm);
      card.appendChild(meta);

      const acts = document.createElement('div');
      acts.className = 'oc-actions';
      if (f.presetSongId) {
        const playFullB = document.createElement('button');
        playFullB.className = 'btn';
        playFullB.textContent = '▶ 听整首';
        playFullB.setAttribute('data-orig-lbl', '▶ 听整首');
        playFullB.onclick = () => toggleOnlineAudioPreview(`/api/audio/${encodeURIComponent(f.presetSongId)}`, playFullB);
        acts.appendChild(playFullB);
      }
      const trB = document.createElement('button');
      trB.className = 'btn gold';
      trB.textContent = f.presetSongId ? '🎼 打开整首谱' : '🎼 一键整首转谱';
      trB.onclick = () => transcribeLocalServerFile(f, trB);
      acts.appendChild(trB);
      card.appendChild(acts);
      box.appendChild(card);
    });
  } catch (_) {}
}

async function transcribeLocalServerFile(fInfo, btnEl) {
  stopOnlinePreviewAudio();
  if (fInfo.presetSongId && localStore[fInfo.presetSongId]) {
    currentSongId = fInfo.presetSongId;
    document.getElementById('songSelect').value = currentSongId;
    closeModal('onlineModal');
    await fetchScore();
    return;
  }
  const orig = btnEl.textContent;
  btnEl.disabled = true;
  btnEl.textContent = '⏳ 正在整首转谱…';
  try {
    const res = await fetch('/api/transcribe_local_file', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: fInfo.path })
    });
    const data = await res.json();
    if (!res.ok || !data.song_id) throw new Error(data.error || '转谱失败');
    if (fInfo.presetSongId) {
      localStore[data.song_id] = { raw: data.score, c_major: data.c_major };
      currentSongId = data.song_id;
      refreshSongSelector(currentSongId);
      closeModal('onlineModal');
      await fetchScore();
    } else {
      registerImportedBundle(data.song_id, data.score, data.c_major);
      closeModal('onlineModal');
    }
  } catch (e) {
    alert('本机整首转谱失败: ' + (e.message || e));
  } finally {
    btnEl.disabled = false;
    btnEl.textContent = orig;
  }
}

async function transcribeDirectAudioUrl() {
  stopOnlinePreviewAudio();
  const inp = document.getElementById('directAudioUrlInput');
  const url = (inp?.value || '').trim();
  if (!url) { alert('请先粘贴整首 .mp3 / .flac / .m4a 公开音频直链 URL'); return; }
  const btn = document.getElementById('directUrlBtn');
  const orig = btn.textContent;
  btn.disabled = true;
  btn.textContent = '⏳ 下载并整首转谱…';
  try {
    if (window.location.protocol.startsWith('http') && !window.PianoScoreNative) {
      const res = await fetch('/api/transcribe_audio_url', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ audio_url: url, title: (document.getElementById('onlineSearchInput')?.value || '').trim() })
      });
      const data = await res.json();
      if (!res.ok || !data.song_id) throw new Error(data.error || '直链下载失败');
      registerImportedBundle(data.song_id, data.score, data.c_major);
      closeModal('onlineModal');
      return;
    }
    const r = await fetch(url, { mode: 'cors' });
    if (!r.ok) throw new Error('HTTP ' + r.status);
    const blob = await r.blob();
    const fname = (document.getElementById('onlineSearchInput')?.value || '在线整首歌曲').trim() + '.mp3';
    const fileObj = new File([blob], fname, { type: blob.type || 'audio/mpeg' });
    const hits = await fetchLrclibClientDirect(fname.replace(/\\.[^.]+$/, ''), 3);
    const lrcStr = hits[0] ? (hits[0].syncedLyrics || hits[0].plainLyrics || '') : '';
    const bundle = await transcribeAudioOfflineInBrowser(fileObj, 0.0, 0, lrcStr);
    const nid = `url_${Date.now()}`;
    try { origAudioBlobUrls[nid] = URL.createObjectURL(blob); } catch (_) {}
    registerImportedBundle(nid, bundle.raw, bundle.c_major);
    closeModal('onlineModal');
  } catch (e) {
    alert('音频直链转谱失败: ' + (e.message || e));
  } finally {
    btn.disabled = false;
    btn.textContent = orig;
  }
}

function quickOnlineSearch(kw) {
  const inp = document.getElementById('onlineSearchInput');
  if (inp) inp.value = kw;
  runOnlineSongAndLyricsSearch();
}

function open24BitNetWithKeyword() {
  const kw = (document.getElementById('onlineSearchInput')?.value || '').trim();
  if (kw && navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
    navigator.clipboard.writeText(kw).catch(() => {});
  }
  const targetUrl = 'https://www.24bit.net/';
  if (window.PianoScoreNative && typeof window.PianoScoreNative.openExternalUrl === 'function') {
    window.PianoScoreNative.openExternalUrl(targetUrl);
  } else {
    window.open(targetUrl, '_blank', 'noopener');
  }
}

function detectChorusStartJS(syncedText, totalDurS = 240.0) {
  const entries = parseLrcEntriesJS(syncedText);
  if (!entries.length) return 25.0;
  const counts = {};
  entries.forEach(([, tx]) => { if (tx.length >= 5) counts[tx] = (counts[tx] || 0) + 1; });
  for (const [t, tx] of entries) {
    if ((counts[tx] || 0) >= 2 && t >= 25.0 && t <= Math.max(135.0, 0.62 * totalDurS)) {
      return Math.round(t * 10) / 10;
    }
  }
  for (const [t, tx] of entries) {
    if (tx.length >= 5 && t >= 45.0 && t <= 95.0) return Math.round(t * 10) / 10;
  }
  return Math.round(entries[0][0] * 10) / 10;
}

async function fetchLrclibClientDirect(q, limit = 8) {
  try {
    const res = await fetch(`https://lrclib.net/api/search?q=${encodeURIComponent(q)}`, { mode: 'cors' });
    if (!res.ok) return [];
    const arr = await res.json();
    if (!Array.isArray(arr)) return [];
    const synced = [], plain = [];
    arr.forEach(it => {
      const sTxt = (it.syncedLyrics || '').trim();
      const pTxt = (it.plainLyrics || '').trim();
      if (!sTxt && !pTxt) return;
      const dur = Number(it.duration || 240);
      const rec = {
        id: it.id,
        title: it.trackName || '',
        artist: it.artistName || '',
        album: it.albumName || '',
        duration: Math.round(dur * 10) / 10,
        hasSynced: Boolean(sTxt),
        syncedLyrics: sTxt,
        plainLyrics: pTxt,
        chorusStartS: sTxt ? detectChorusStartJS(sTxt, dur) : 25.0
      };
      if (sTxt) synced.push(rec); else plain.push(rec);
    });
    return synced.concat(plain).slice(0, limit);
  } catch (_) {
    return [];
  }
}

async function fetchItunesClientDirect(q, limit = 8) {
  const seen = new Set();
  const out = [];
  for (const country of ['HK', 'CN']) {
    try {
      const url = `https://itunes.apple.com/search?term=${encodeURIComponent(q)}&media=music&entity=song&country=${country}&limit=${limit}`;
      const res = await fetch(url, { mode: 'cors' });
      if (!res.ok) continue;
      const data = await res.json();
      (data.results || []).forEach(it => {
        const tid = it.trackId;
        if (!tid || !it.previewUrl || seen.has(tid)) return;
        seen.add(tid);
        out.push({
          trackId: tid,
          title: it.trackName || '',
          artist: it.artistName || '',
          album: it.collectionName || '',
          cover: it.artworkUrl100 || '',
          durationS: Math.round((it.trackTimeMillis || 240000) / 100) / 10,
          previewUrl: it.previewUrl
        });
      });
      if (out.length >= limit) break;
    } catch (_) {}
  }
  return out.slice(0, limit);
}

async function runOnlineSongAndLyricsSearch() {
  const q = (document.getElementById('onlineSearchInput')?.value || '').trim();
  if (!q) { alert('请先输入歌名或歌手名称'); return; }
  stopOnlinePreviewAudio();
  const btn = document.getElementById('onlineSearchBtn');
  const songsBox = document.getElementById('onlineSongsContainer');
  const lyricsBox = document.getElementById('onlineLyricsContainer');
  if (btn) { btn.disabled = true; btn.textContent = '⏳ 搜索中…'; }
  if (songsBox) songsBox.innerHTML = '<div class="lan-empty"><span class="pulse-dot" style="margin-right:6px;"></span>正在搜索在线曲库…</div>';
  if (lyricsBox) lyricsBox.innerHTML = '<div class="lan-empty"><span class="pulse-dot" style="margin-right:6px;"></span>正在搜索时间轴 LRC 歌词…</div>';

  try {
    let songs = [], lyrics = [];
    if (window.location.protocol.startsWith('http') && !window.PianoScoreNative) {
      try {
        const res = await fetch(`/api/online_search?q=${encodeURIComponent(q)}`);
        if (res.ok) {
          const data = await res.json();
          songs = data.songs || [];
          lyrics = data.lyrics || [];
        }
      } catch (_) {}
    }
    if (!songs.length && !lyrics.length) {
      const [sRes, lRes] = await Promise.all([fetchItunesClientDirect(q, 8), fetchLrclibClientDirect(q, 8)]);
      songs = sRes;
      lyrics = lRes;
    }
    lastOnlineLyricsResults = lyrics;
    renderOnlineSongsResults(songs);
    renderOnlineLyricsResults(lyrics);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '🔍 搜索'; }
  }
}

function toggleOnlineAudioPreview(url, btnEl) {
  if (onlinePreviewAudio && onlinePreviewBtnEl === btnEl) {
    stopOnlinePreviewAudio();
    return;
  }
  stopOnlinePreviewAudio();
  if (isPlaying) togglePlay();
  const audio = new Audio(url);
  onlinePreviewAudio = audio;
  onlinePreviewBtnEl = btnEl;
  btnEl.textContent = '❚❚ 停止';
  audio.onended = () => stopOnlinePreviewAudio();
  audio.onerror = () => { stopOnlinePreviewAudio(); alert('试听音频加载失败，请检查网络连接'); };
  audio.play().catch(() => stopOnlinePreviewAudio());
}

async function downloadOnlinePreviewM4a(song, btnEl) {
  const orig = btnEl.textContent;
  btnEl.disabled = true;
  btnEl.textContent = '⏳ 下载中…';
  try {
    const res = await fetch(song.previewUrl, { mode: 'cors' });
    if (!res.ok) throw new Error('HTTP ' + res.status);
    const u8 = new Uint8Array(await res.arrayBuffer());
    const safeName = `${song.title} - ${song.artist}`.replace(/[\\\\/:*?"<>|]+/g, '_');
    downloadBlob(u8, `${safeName}_副歌片段.m4a`, 'audio/mp4');
  } catch (e) {
    alert('下载试听音频失败: ' + (e.message || e));
  } finally {
    btnEl.disabled = false;
    btnEl.textContent = orig;
  }
}

async function alignFullLrcToPreviewJS(fileBlob, rawLrc, totalSongDurS = 240.0) {
  const entries = parseLrcEntriesJS(rawLrc);
  if (!entries.length) return rawLrc || '';
  try {
    const actx = new (window.AudioContext || window.webkitAudioContext)();
    const buf = await actx.decodeAudioData(await fileBlob.arrayBuffer());
    const clipDur = buf.duration;
    if (clipDur >= 90.0) return rawLrc;
    const ch0 = buf.getChannelData(0);
    const sr = buf.sampleRate;
    const stepS = 0.25;
    const nBins = Math.floor(clipDur / stepS);
    const voxBins = new Float64Array(nBins);
    let maxV = 1e-9;
    for (let b = 0; b < nBins; b++) {
      const i0 = Math.floor(b * stepS * sr), i1 = Math.min(ch0.length, Math.floor((b + 1) * stepS * sr));
      let s = 0;
      for (let i = i0; i < i1; i += 4) s += ch0[i] * ch0[i];
      voxBins[b] = Math.sqrt(s / Math.max(1, (i1 - i0) / 4));
      if (voxBins[b] > maxV) maxV = voxBins[b];
    }
    for (let b = 0; b < nBins; b++) voxBins[b] /= maxV;

    const firstChorus = detectChorusStartJS(rawLrc, totalSongDurS);
    let bestOff = firstChorus, bestScore = -1e9;
    const maxOff = Math.max(35, Math.min(165, totalSongDurS - clipDur + 2));
    for (let off = 12.0; off <= maxOff; off += 0.5) {
      let dot = 0, mSum = 0;
      for (let b = 0; b < nBins; b++) {
        const t = (b + 0.5) * stepS;
        let active = 0;
        for (let k = 0; k < entries.length; k++) {
          const rel = entries[k][0] - off;
          if (rel >= -0.5 && rel <= clipDur - 0.4) {
            const nxt = (k + 1 < entries.length) ? (entries[k + 1][0] - off) : (rel + 4.5);
            const endR = Math.min(nxt - 0.12, rel + 0.42 * entries[k][1].length + 1.0);
            if (t >= Math.max(0, rel) && t <= endR) { active = 1; break; }
          }
        }
        dot += voxBins[b] * (active ? 1.0 : -0.45);
        mSum += active;
      }
      if (mSum < 6) continue;
      const norm = dot / nBins + 0.22 * Math.exp(-0.5 * Math.pow((off - firstChorus) / 18.0, 2));
      if (norm > bestScore) { bestScore = norm; bestOff = off; }
    }
    const lines = [];
    entries.forEach(([lt, tx]) => {
      const rel = lt - bestOff;
      if (rel >= -0.8 && rel <= clipDur - 0.4) {
        const cl = Math.max(0, rel);
        const mm = String(Math.floor(cl / 60)).padStart(2, '0');
        const ss = (cl % 60).toFixed(2).padStart(5, '0');
        lines.push(`[${mm}:${ss}]${tx}`);
      }
    });
    return lines.length ? lines.join('\\n') : rawLrc;
  } catch (_) {
    return rawLrc || '';
  }
}

async function transcribeOnlinePreviewSong(song, btnEl) {
  stopOnlinePreviewAudio();
  const orig = btnEl.textContent;
  btnEl.disabled = true;
  btnEl.textContent = '⏳ 正在配词转谱…';
  const fullTitle = song.artist ? `${song.title} · ${song.artist}` : song.title;

  try {
    let matchedLrc = lastOnlineLyricsResults.find(x => x.hasSynced);
    if (!matchedLrc) {
      const hits = await fetchLrclibClientDirect(`${song.title} ${song.artist}`, 4);
      matchedLrc = hits.find(x => x.hasSynced) || hits[0] || null;
    }
    const syncedStr = matchedLrc ? (matchedLrc.syncedLyrics || matchedLrc.plainLyrics || '') : '';
    const songDur = matchedLrc?.duration || song.durationS || 240.0;

    if (window.location.protocol.startsWith('http') && !window.PianoScoreNative) {
      try {
        const res = await fetch('/api/transcribe_online_preview', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            preview_url: song.previewUrl,
            title: fullTitle,
            synced_lyrics: syncedStr,
            song_duration: songDur
          })
        });
        if (res.ok) {
          const data = await res.json();
          if (data.song_id) {
            registerImportedBundle(data.song_id, data.score, data.c_major);
            closeModal('onlineModal');
            return;
          }
        }
      } catch (_) {}
    }

    // Standalone Android APK / Pure Browser Client-Side Transcription
    const audioRes = await fetch(song.previewUrl, { mode: 'cors' });
    if (!audioRes.ok) throw new Error('无法拉取在线音频流');
    const audioBlob = await audioRes.blob();
    const alignedLrc = syncedStr ? await alignFullLrcToPreviewJS(audioBlob, syncedStr, songDur) : '';
    const fileObj = new File([audioBlob], `${fullTitle}.m4a`, { type: 'audio/mp4' });
    const bundle = await transcribeAudioOfflineInBrowser(fileObj, 0.0, 16, alignedLrc);
    bundle.raw.title = fullTitle;
    bundle.c_major.title = fullTitle;
    registerImportedBundle(`online_${Date.now()}`, bundle.raw, bundle.c_major);
    closeModal('onlineModal');
  } catch (err) {
    alert('在线转谱失败: ' + (err.message || err));
  } finally {
    btnEl.disabled = false;
    btnEl.textContent = orig;
  }
}

function renderOnlineSongsResults(songs) {
  const box = document.getElementById('onlineSongsContainer');
  const tag = document.getElementById('onlineSongsCountTag');
  if (tag) tag.textContent = songs.length ? `找到 ${songs.length} 首 (30s副歌试听)` : '商业曲库 · 30秒高潮试听';
  if (!box) return;
  box.innerHTML = '';
  if (!songs.length) {
    box.innerHTML = '<div class="lan-empty">未找到对应在线试听曲目，可点上方「复制歌名并打开 24bit.net」下载整首无损资源。</div>';
    return;
  }
  songs.forEach(s => {
    const card = document.createElement('div');
    card.className = 'online-card';
    if (s.cover) {
      const img = document.createElement('img');
      img.className = 'oc-cover';
      img.src = s.cover;
      img.alt = '';
      card.appendChild(img);
    }
    const meta = document.createElement('div');
    meta.className = 'oc-meta';
    const b = document.createElement('b');
    b.textContent = s.title;
    const sm = document.createElement('small');
    sm.textContent = `${s.artist}${s.album ? ' · ' + s.album : ''} · [30秒试听片段]`;
    meta.appendChild(b);
    meta.appendChild(sm);
    card.appendChild(meta);

    const acts = document.createElement('div');
    acts.className = 'oc-actions';

    const playB = document.createElement('button');
    playB.className = 'btn';
    playB.textContent = '▶ 试听30s';
    playB.setAttribute('data-orig-lbl', '▶ 试听30s');
    playB.onclick = () => toggleOnlineAudioPreview(s.previewUrl, playB);

    const dlB = document.createElement('button');
    dlB.className = 'btn';
    dlB.textContent = '⬇ 片段';
    dlB.onclick = () => downloadOnlinePreviewM4a(s, dlB);

    const trB = document.createElement('button');
    trB.className = 'btn gold';
    trB.textContent = '🎼 转副歌谱';
    trB.onclick = () => transcribeOnlinePreviewSong(s, trB);

    acts.appendChild(playB);
    acts.appendChild(dlB);
    acts.appendChild(trB);
    card.appendChild(acts);
    box.appendChild(card);
  });
}

function downloadLrcItem(item) {
  const content = item.syncedLyrics || item.plainLyrics || '';
  if (!content) return;
  const safeName = `${item.title} - ${item.artist}`.replace(/[\\\\/:*?"<>|]+/g, '_');
  downloadBlob(content, `${safeName}.lrc`, 'text/plain;charset=utf-8');
}

function useLrcForAudioUpload(item) {
  stopOnlinePreviewAudio();
  const txt = item.syncedLyrics || item.plainLyrics || '';
  const lrcArea = document.getElementById('upLyricsText');
  const startInp = document.getElementById('upStartS');
  const measInp = document.getElementById('upMeasures');
  const hint = document.getElementById('lrcAutoMatchHint');
  if (lrcArea) lrcArea.value = txt;
  const isFullMode = !measInp || parseInt(measInp.value || '0', 10) <= 0;
  if (startInp) {
    startInp.value = isFullMode ? '0' : String(item.chorusStartS || 0);
  }
  if (hint) {
    hint.style.display = 'block';
    hint.textContent = item.hasSynced
      ? `✓ 已载入《${item.title}》整首全曲时间轴 LRC（默认从 0:00 前奏开始整首转谱；副歌位于 ${item.chorusStartS}s）`
      : `✓ 已载入《${item.title}》整首纯文本歌词`;
  }
  closeModal('onlineModal');
  openModal('uploadModal');
}

function applyLrcItemToCurrentSong(item) {
  const txt = item.syncedLyrics || item.plainLyrics || '';
  if (!txt || !localStore[currentSongId]) return;
  const inp = document.getElementById('customLyricInput');
  if (inp) {
    inp.value = txt;
    stopOnlinePreviewAudio();
    closeModal('onlineModal');
    applyCustomLyricsToCurrentSong();
  }
}

function renderOnlineLyricsResults(lyrics) {
  const box = document.getElementById('onlineLyricsContainer');
  const tag = document.getElementById('onlineLyricsCountTag');
  if (tag) tag.textContent = lyrics.length ? `找到 ${lyrics.length} 份歌词` : 'LRCLIB 开源词库';
  if (!box) return;
  box.innerHTML = '';
  if (!lyrics.length) {
    box.innerHTML = '<div class="lan-empty">暂未搜到匹配歌词，可简化关键词（仅搜歌名）再试。</div>';
    return;
  }
  lyrics.forEach(it => {
    const card = document.createElement('div');
    card.className = 'lrc-card';

    const head = document.createElement('div');
    head.className = 'lib-head';
    const titleWrap = document.createElement('div');
    titleWrap.style.minWidth = '0';
    const b = document.createElement('b');
    b.style.fontSize = '13.5px';
    b.textContent = `${it.title} · ${it.artist}`;
    const badge = document.createElement('span');
    badge.className = 'tag';
    badge.style.marginLeft = '6px';
    badge.textContent = it.hasSynced ? `⏱ 时间轴 LRC · 副歌 ${it.chorusStartS}s` : '纯文本';
    titleWrap.appendChild(b);
    titleWrap.appendChild(badge);
    head.appendChild(titleWrap);
    card.appendChild(head);

    const previewLines = (it.syncedLyrics || it.plainLyrics || '').split(/\\r?\\n/).filter(Boolean).slice(0, 4).join('\\n');
    const snip = document.createElement('div');
    snip.className = 'lrc-snippet';
    snip.textContent = previewLines;
    card.appendChild(snip);

    const acts = document.createElement('div');
    acts.className = 'oc-actions';

    const dlBtn = document.createElement('button');
    dlBtn.className = 'btn';
    dlBtn.textContent = '⬇ 下载 .lrc';
    dlBtn.onclick = () => downloadLrcItem(it);

    const fillBtn = document.createElement('button');
    fillBtn.className = 'btn teal';
    fillBtn.textContent = '🎙️ 填入音频转谱';
    fillBtn.onclick = () => useLrcForAudioUpload(it);

    const appBtn = document.createElement('button');
    appBtn.className = 'btn gold';
    appBtn.textContent = '🎼 应用到当前曲谱';
    appBtn.onclick = () => applyLrcItemToCurrentSong(it);

    acts.appendChild(dlBtn);
    acts.appendChild(fillBtn);
    acts.appendChild(appBtn);
    card.appendChild(acts);
    box.appendChild(card);
  });
}

async function onAudioFilePicked(inputEl) {
  const file = inputEl.files && inputEl.files[0];
  document.getElementById('audioFileLabel').textContent = file ? file.name : '选择一首歌曲';
  if (file) {
    const lrcArea = document.getElementById('upLyricsText');
    if (!lrcArea || !lrcArea.value.trim()) {
      await autoMatchLrcForUploadInput(false);
    }
  }
}

async function autoMatchLrcForUploadInput(promptIfNoFile) {
  const inp = document.getElementById('audioFileInput');
  const file = inp?.files && inp.files[0];
  let q = '';
  if (file) {
    q = file.name.replace(/\\.[^.]+$/, '').replace(/\\[[^\\]]*\\]|\\([^\\)]*\\)|^\\d+[.\\-\\s]+/g, ' ').replace(/[_\\-]+/g, ' ').trim();
  } else if (promptIfNoFile) {
    q = (window.prompt('请输入要自动匹配 LRC 歌词的「歌名 歌手」：', '') || '').trim();
  }
  if (!q) return;

  const hint = document.getElementById('lrcAutoMatchHint');
  if (hint) { hint.style.display = 'block'; hint.textContent = `⏳ 正在联网搜索「${q}」的时间轴 LRC 歌词…`; }

  let hits = [];
  if (window.location.protocol.startsWith('http') && !window.PianoScoreNative) {
    try {
      const r = await fetch(`/api/lyrics_search?q=${encodeURIComponent(q)}`);
      if (r.ok) hits = (await r.json()).lyrics || [];
    } catch (_) {}
  }
  if (!hits.length) hits = await fetchLrclibClientDirect(q, 5);

  const best = hits.find(x => x.hasSynced) || hits[0];
  if (best) {
    document.getElementById('upLyricsText').value = best.syncedLyrics || best.plainLyrics || '';
    const measInp = document.getElementById('upMeasures');
    const isFullMode = !measInp || parseInt(measInp.value || '0', 10) <= 0;
    if (!isFullMode && best.hasSynced && best.chorusStartS) {
      document.getElementById('upStartS').value = String(best.chorusStartS);
    } else if (isFullMode) {
      document.getElementById('upStartS').value = '0';
    }
    if (hint) {
      hint.textContent = best.hasSynced
        ? `✓ 已自动匹配《${best.title} - ${best.artist}》整首时间轴 LRC 歌词（将从 0:00 前奏起生成整首全曲谱！）`
        : `✓ 已匹配《${best.title} - ${best.artist}》整首纯文本歌词`;
    }
  } else if (hint) {
    hint.textContent = `未自动找到「${q}」的歌词，可手动粘贴或打开顶栏「🌐 选歌 · 歌词」搜索。`;
  }
}

// =========================================================================
// Vocal Practice Studio Engine (🎤 声乐练唱 · 简谱唱名 · 粤拼 · 课堂复盘 · 音准仪)
// =========================================================================
const VOCAL_NUM_TABLE = ['1', '♯1', '2', '♭3', '3', '4', '♯4', '5', '♭6', '6', '♭7', '7'];
const VOCAL_SOL_TABLE = ['do', '♯do', 're', '♭mi', 'mi', 'fa', '♯fa', 'sol', '♭la', 'la', '♭si', 'si'];
const VOCAL_PC_NAMES  = ['C', 'D♭', 'D', 'E♭', 'E', 'F', 'G♭', 'G', 'A♭', 'A', 'B♭', 'B'];

let vocalStore = Object.assign({}, EMBEDDED_VOCAL_LIBRARY);
let userVocalStore = {};
let vocalCatalogMeta = [];
let currentVocalId = Object.keys(EMBEDDED_VOCAL_LIBRARY)[0] || '';
let vocalOrigBlobUrls = {};
let lastSyncedLanVocalHost = '';

let vocalPlayFlag = 0;
let vocalTimer = null;
let vocalLoopOn = false;
let vocalActiveOscs = [];
let vocalActiveRowIdx = -1;
let vocalActiveMode = '';
let vocalActiveBtnEl = null;
let vocalRecentCharIdx = -1;
let vocalAudioCtx = null;

// Real-time Microphone Pitch Monitor state
let vocalTunerRunning = false;
let vocalTunerStream = null;
let vocalTunerCtx = null;
let vocalTunerAnalyser = null;
let vocalTunerRaf = 0;
let vocalTunerHistory = []; // [{ midi, cents, ts }]
let vocalTunerTargetMidi = null;
let vocalTunerBaseMidi = 60;

function _escapeHtmlVocal(s) {
  return String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function _normMatchKey(s) {
  return String(s || '')
    .replace(/\\[[^\\]]*\\]|\\([^)]*\\)|（[^）]*）/g, '')
    .replace(/^\\d+[\\s._-]+/, '')
    .split('·')[0].split(' - ')[0]
    .replace(/[\\s《》「」『』·\\-—_]+/g, '')
    .toLowerCase().trim();
}

function midiToVocalJianpu(midi, base) {
  const rel = Math.round(midi) - Math.round(base);
  const oct = Math.floor(rel / 12);
  const pc = ((rel % 12) + 12) % 12;
  return {
    num: VOCAL_NUM_TABLE[pc],
    sol: VOCAL_SOL_TABLE[pc],
    oct: oct,
    cls: oct > 0 ? 'up' : (oct < 0 ? 'dn' : ''),
    dots: oct !== 0 ? '•'.repeat(Math.min(Math.abs(oct), 3)) : ''
  };
}

function midiToAbsNoteName(midi) {
  const r = Math.round(midi);
  const pc = ((r % 12) + 12) % 12;
  const oct = Math.floor(r / 12) - 1;
  return VOCAL_PC_NAMES[pc] + oct;
}

function fmtVocalTime(sec) {
  const s = Math.max(0, Number(sec) || 0);
  const m = Math.floor(s / 60);
  const rem = s - m * 60;
  return String(m).padStart(2, '0') + ':' + rem.toFixed(1).padStart(4, '0');
}

function setVocalStatus(msg) {
  const el = document.getElementById('vocalStatusPill');
  if (el) el.textContent = msg;
}

function loadPersistedVocalLibrary() {
  try {
    const rawStr = localStorage.getItem(USER_VOCAL_STORAGE_KEY);
    if (rawStr) {
      const parsed = JSON.parse(rawStr);
      if (parsed && typeof parsed === 'object') {
        Object.keys(parsed).forEach(id => {
          if (parsed[id] && Array.isArray(parsed[id].rows)) {
            userVocalStore[id] = parsed[id];
            vocalStore[id] = parsed[id];
          }
        });
      }
    }
  } catch (_) {}
  if (window.PianoScoreNative && typeof window.PianoScoreNative.loadVocalLibrary === 'function') {
    try {
      const nStr = window.PianoScoreNative.loadVocalLibrary();
      if (nStr) {
        const parsed = JSON.parse(nStr);
        if (parsed && typeof parsed === 'object') {
          Object.keys(parsed).forEach(id => {
            if (parsed[id] && Array.isArray(parsed[id].rows)) {
              userVocalStore[id] = parsed[id];
              vocalStore[id] = parsed[id];
            }
          });
        }
      }
    } catch (_) {}
  }
}

function savePersistedVocalLibrary() {
  const payload = JSON.stringify(userVocalStore);
  if (window.PianoScoreNative && typeof window.PianoScoreNative.saveVocalLibrary === 'function') {
    try { window.PianoScoreNative.saveVocalLibrary(payload); } catch (_) {}
  }
  try {
    localStorage.setItem(USER_VOCAL_STORAGE_KEY, payload);
  } catch (_) {
    // If embedded clips exceed browser localStorage 5MB quota, store lightweight copy without clips in localStorage
    try {
      const lite = {};
      Object.keys(userVocalStore).forEach(id => {
        const s = userVocalStore[id];
        lite[id] = Object.assign({}, s, { clips: [], reviews: (s.reviews || []).map(r => Object.assign({}, r, { audio: '' })) });
      });
      localStorage.setItem(USER_VOCAL_STORAGE_KEY, JSON.stringify(lite));
    } catch (__) {}
  }
}

async function initVocalStudio() {
  loadPersistedVocalLibrary();
  if (window.location.protocol.startsWith('http') && window.location.hostname !== 'appassets.androidplatform.net') {
    try {
      const res = await fetch('/api/vocal_songs');
      if (res.ok) {
        const data = await res.json();
        vocalCatalogMeta = data.sheets || [];
      }
    } catch (_) {}
  }
  refreshVocalSongSelector();
  // Preload active vocal sheet metadata smoothly
  const sel = document.getElementById('vocalSongSelect');
  if (sel && sel.value) {
    currentVocalId = sel.value;
  }
}

function _getAllVocalEntriesSorted() {
  const map = new Map();
  Object.keys(vocalStore).forEach(id => {
    const s = vocalStore[id];
    map.set(id, {
      id: id,
      order: s.order != null ? s.order : 99,
      title: s.title || id,
      artist: s.artist || '',
      lang: s.lang || '普通话',
      key_label: s.key_label || '1 = C',
      audio_song_id: s.audio_song_id || '',
      is_builtin: Boolean(s.is_builtin),
      has_jyutping: Boolean(s.has_jyutping),
      has_class_clips: Boolean(s.has_class_clips || (s.clips && s.clips.length)),
      reviews_count: (s.reviews || []).length
    });
  });
  (vocalCatalogMeta || []).forEach(m => {
    if (!map.has(m.id)) map.set(m.id, m);
  });
  return Array.from(map.values()).sort((a, b) => (a.order - b.order) || String(a.title).localeCompare(String(b.title)));
}

function refreshVocalSongSelector(selectId) {
  const sel = document.getElementById('vocalSongSelect');
  if (!sel) return;
  const entries = _getAllVocalEntriesSorted();
  const prev = selectId || currentVocalId || sel.value;
  sel.innerHTML = '';

  const mandarinLocal = entries.filter(e => !e.is_builtin && e.lang !== '粤语');
  const cantoneseLocal = entries.filter(e => !e.is_builtin && e.lang === '粤语');
  const builtinDemos = entries.filter(e => e.is_builtin);

  const appendGroup = (label, list) => {
    if (!list.length) return;
    const og = document.createElement('optgroup');
    og.label = label;
    list.forEach(e => {
      const opt = document.createElement('option');
      opt.value = e.id;
      const numStr = e.order < 90 ? String(e.order).padStart(2, '0') + ' ' : '';
      const badges = [];
      if (e.has_class_clips || e.reviews_count) badges.push('课堂对照');
      if (e.has_jyutping) badges.push('粤拼');
      const badgeStr = badges.length ? ' · ' + badges.join('/') : '';
      opt.textContent = `${numStr}${e.title}${e.artist ? ' · ' + e.artist : ''} (${e.key_label}${badgeStr})`;
      og.appendChild(opt);
    });
    sel.appendChild(og);
  };

  appendGroup('🎤 声乐练习 · 普通话', mandarinLocal);
  appendGroup('🎤 声乐练习 · 粤语 (附粤拼)', cantoneseLocal);
  appendGroup('🎵 公版声乐示范', builtinDemos);

  const allIds = entries.map(e => e.id);
  if (prev && allIds.includes(prev)) {
    currentVocalId = prev;
    sel.value = prev;
  } else if (allIds.length > 0) {
    currentVocalId = allIds[0];
    sel.value = allIds[0];
  }
}

function findMatchingVocalIdForPianoSong(pianoId) {
  const entries = _getAllVocalEntriesSorted();
  const pTitle = localStore[pianoId]?.raw?.title || pianoId || '';
  const pNorm = _normMatchKey(pTitle);
  const direct = entries.find(e => e.audio_song_id && e.audio_song_id === pianoId);
  if (direct) return direct.id;
  if (pNorm) {
    const byTitle = entries.find(e => {
      const vNorm = _normMatchKey(e.title);
      return vNorm && (vNorm === pNorm || vNorm.includes(pNorm) || pNorm.includes(vNorm));
    });
    if (byTitle) return byTitle.id;
  }
  return currentVocalId || (entries[0] ? entries[0].id : '');
}

function findMatchingPianoIdForVocalSheet(sheet) {
  if (!sheet) return '';
  if (sheet.audio_song_id && localStore[sheet.audio_song_id]) return sheet.audio_song_id;
  const vNorm = _normMatchKey(sheet.title || '');
  if (!vNorm) return '';
  for (const pid of Object.keys(localStore)) {
    const pNorm = _normMatchKey(localStore[pid]?.raw?.title || pid);
    if (pNorm && (pNorm === vNorm || pNorm.includes(vNorm) || vNorm.includes(pNorm))) return pid;
  }
  return '';
}

async function switchStudioMode(mode, explicitSongId) {
  const next = mode === 'vocal' ? 'vocal' : 'piano';
  if (next === activeStudioMode && !explicitSongId) return;

  if (next === 'vocal') {
    if (isPlaying) togglePlay();
    activeStudioMode = 'vocal';
    document.body.classList.add('mode-vocal');
    document.getElementById('tabStudioPiano')?.classList.remove('on');
    document.getElementById('tabStudioVocal')?.classList.add('on');
    const targetVocalId = explicitSongId || findMatchingVocalIdForPianoSong(currentSongId);
    refreshVocalSongSelector(targetVocalId);
    await loadSelectedVocalSong();
  } else {
    stopVocalPlayback();
    if (vocalTunerRunning) stopVocalTuner();
    activeStudioMode = 'piano';
    document.body.classList.remove('mode-vocal');
    document.getElementById('tabStudioPiano')?.classList.add('on');
    document.getElementById('tabStudioVocal')?.classList.remove('on');
    if (explicitSongId && localStore[explicitSongId]) {
      currentSongId = explicitSongId;
      refreshSongSelector(explicitSongId);
      await fetchScore();
    } else {
      requestAnimationFrame(() => {
        evaluateFoldablePosture();
        renderSvgSheet();
        resizeCanvas();
        drawWaterfall();
      });
    }
  }
}

function jumpFromVocalToPiano() {
  const sheet = vocalStore[currentVocalId];
  const pid = findMatchingPianoIdForVocalSheet(sheet);
  if (pid) switchStudioMode('piano', pid);
}

async function loadSelectedVocalSong() {
  stopVocalPlayback();
  const sel = document.getElementById('vocalSongSelect');
  if (sel && sel.value) currentVocalId = sel.value;
  if (!currentVocalId) return;

  if (!vocalStore[currentVocalId] && window.location.protocol.startsWith('http') && window.location.hostname !== 'appassets.androidplatform.net') {
    setVocalStatus('⏳ 正在加载声乐谱…');
    try {
      const res = await fetch(`/api/vocal_sheet/${encodeURIComponent(currentVocalId)}`);
      if (res.ok) {
        vocalStore[currentVocalId] = await res.json();
      }
    } catch (_) {}
  }
  renderCurrentVocalSheet();
}

function _resolveVocalOrigAudioUrl(sheet) {
  if (!sheet) return { url: '', label: '未关联原唱音频' };
  if (vocalOrigBlobUrls[sheet.id]) {
    return { url: vocalOrigBlobUrls[sheet.id].url, label: '本地原曲 · ' + vocalOrigBlobUrls[sheet.id].name };
  }
  const sid = sheet.audio_song_id || findMatchingPianoIdForVocalSheet(sheet);
  if (sid && window.location.protocol.startsWith('http') && window.location.hostname !== 'appassets.androidplatform.net') {
    return { url: `/api/audio/${encodeURIComponent(sid)}`, label: '已直连电脑无损原唱' };
  }
  if (sid) {
    const lanHost = lastSyncedLanVocalHost || (typeof getKnownLanHosts === 'function' ? (getKnownLanHosts()[0] || '') : '');
    if (lanHost) {
      return { url: `${lanHost}/api/audio/${encodeURIComponent(sid)}`, label: '局域网直连原唱' };
    }
  }
  return { url: '', label: sheet.audio_filename ? `离线模式 · 点「选原曲」载入 ${sheet.audio_filename}` : '纯简谱练唱模式（听谱随时可用）' };
}

function renderCurrentVocalSheet() {
  const sheet = vocalStore[currentVocalId];
  const heroEl = document.getElementById('vocalHeroCard');
  const navEl = document.getElementById('vocalSecNav');
  const rowsRoot = document.getElementById('vocalRowsRoot');
  const revRoot = document.getElementById('vocalReviewsRoot');
  const jumpBtn = document.getElementById('vocalJumpPianoBtn');
  if (!sheet || !heroEl || !rowsRoot) {
    if (rowsRoot) rowsRoot.innerHTML = '<div style="padding:32px;text-align:center;color:#7a7064;">暂无声乐谱，请点右上角「📄 导入声乐谱」或通过局域网同步。</div>';
    return;
  }

  vocalTunerBaseMidi = (sheet.rows && sheet.rows[0] && sheet.rows[0].base) ? sheet.rows[0].base : 60;
  const matchedPianoId = findMatchingPianoIdForVocalSheet(sheet);
  if (jumpBtn) jumpBtn.style.display = matchedPianoId ? 'inline-flex' : 'none';

  const audioInfo = _resolveVocalOrigAudioUrl(sheet);
  const origAudio = document.getElementById('vocalOrigAudio');
  if (origAudio) {
    if (audioInfo.url) {
      if (origAudio.getAttribute('data-vsrc') !== audioInfo.url) {
        origAudio.src = audioInfo.url;
        origAudio.setAttribute('data-vsrc', audioInfo.url);
      }
    } else {
      origAudio.removeAttribute('src');
      origAudio.setAttribute('data-vsrc', '');
    }
  }

  const orderTag = sheet.order < 90 ? String(sheet.order).padStart(2, '0') + '　' : '';
  const tagLine = `声乐练习　/　${orderTag}${sheet.lang || '普通话'}${sheet.artist ? '　·　' + sheet.artist : ''}`;
  const legendParts = ['点击单字可听基准音', '<span><b>~</b> 音高待听辨</span>'];
  if (sheet.has_compare) legendParts.push('<span><b>橙色字</b> 与旧课堂谱差异对照</span>');
  if (sheet.has_jyutping) legendParts.push('<span>粤拼声调数字≠旋律音高</span>');
  if (sheet.rows.some(r => r.breath_after)) legendParts.push('<span><b>换气 ∨</b> 句尾唱满再换气</span>');

  heroEl.innerHTML =
    `<div>` +
      `<div class="vocal-tag-line">${_escapeHtmlVocal(tagLine)}</div>` +
      `<h1>${_escapeHtmlVocal(sheet.title)} <em class="vocal-key-badge">${_escapeHtmlVocal(sheet.key_label || '1 = C')}</em></h1>` +
      (sheet.notes ? `<p class="vocal-note-text">${_escapeHtmlVocal(sheet.notes)}</p>` : '') +
      `<div class="vocal-legend">${legendParts.join(' · ')}</div>` +
    `</div>` +
    `<div class="vocal-hero-meta">` +
      `<span class="vocal-audio-chip ${audioInfo.url ? 'ready' : ''}">${audioInfo.url ? '🔊 ' : '🎵 '}${_escapeHtmlVocal(audioInfo.label)}</span>` +
      `<span style="font-size:11.5px;color:#8c7f70;">共 ${sheet.rows.length} 句${sheet.clips && sheet.clips.length ? ` · 含 ${sheet.clips.length} 句课堂原声` : ''}${sheet.reviews && sheet.reviews.length ? ` · ${sheet.reviews.length} 段老师讲解` : ''}</span>` +
    `</div>`;

  // Group rows by section while preserving exact original row indices
  const secList = [];
  let curSec = null;
  sheet.rows.forEach((r, idx) => {
    const secName = r.sec || '主歌';
    if (!curSec || curSec.name !== secName) {
      curSec = { name: secName, id: 'vsec_' + secList.length, base: r.base, items: [] };
      secList.push(curSec);
    }
    curSec.items.push({ row: r, idx: idx });
  });

  // Render sticky section quick-jump pills
  let navHtml = secList.map(s =>
    `<button class="vsec-pill" onclick="scrollToVocalSection('${s.id}')">${_escapeHtmlVocal(s.name)}</button>`
  ).join('');
  if (sheet.reviews && sheet.reviews.length) {
    navHtml += `<button class="vsec-pill review-pill" onclick="scrollToVocalSection('vocalReviewsRoot')">🎓 回听老师讲解 (${sheet.reviews.length})</button>`;
  }
  navEl.innerHTML = navHtml;

  // Render sections & per-line interactive vocal cards
  const firstBase = sheet.rows[0] ? sheet.rows[0].base : 60;
  let bodyHtml = '';
  secList.forEach(sec => {
    const secMod = sec.base !== firstBase;
    const secKeyTag = secMod ? `<span class="vsec-key">转调 1 = ${VOCAL_PC_NAMES[((sec.base % 12) + 12) % 12]}</span>` : '';
    bodyHtml += `<section class="vocal-section" id="${sec.id}"><div class="vocal-sec-head">${_escapeHtmlVocal(sec.name)}${secKeyTag}</div>`;

    sec.items.forEach(({ row, idx }) => {
      const chars = Array.from(row.l || '');
      const nChars = chars.length;
      const noteGroups = Array.from({ length: nChars }, () => []);
      (row.nt || []).forEach((pair, k) => {
        const ci = (row.idx && row.idx[k] != null) ? Math.max(0, Math.min(nChars - 1, row.idx[k])) : Math.min(nChars - 1, k);
        noteGroups[ci].push({ midi: pair[0], approx: pair[1] ? 1 : 0 });
      });

      const hasOld = Array.isArray(row.old) && row.old.length > 0;
      const oldGroups = hasOld ? Array.from({ length: nChars }, () => []) : null;
      if (hasOld) {
        row.old.forEach((mVal, k) => {
          const ci = (row.idx && k < row.idx.length) ? Math.max(0, Math.min(nChars - 1, row.idx[k])) : (nChars - 1);
          oldGroups[ci].push(mVal);
        });
      }
      const diffSet = new Set(Array.isArray(row.diff) ? row.diff : []);
      const hasJy = Array.isArray(row.jy) && row.jy.length > 0;
      const hasClip = (row.j != null && row.j >= 0 && sheet.clips && sheet.clips[row.j]);
      const isModRow = row.base !== firstBase;

      let cellsHtml = '';
      for (let ci = 0; ci < nChars; ci++) {
        const ch = chars[ci];
        const grp = noteGroups[ci];
        const isApprox = grp.some(g => g.approx);
        const isChanged = diffSet.has(ci);
        const numSpans = grp.map(g => {
          const jp = midiToVocalJianpu(g.midi, row.base);
          return `<span class="vnum ${jp.cls}" data-dots="${jp.dots}">${jp.num}</span>`;
        }).join(' ');
        const solText = grp.map(g => midiToVocalJianpu(g.midi, row.base).sol).join('·');
        let extraHtml = '';
        if (hasJy) {
          extraHtml += `<span class="vjy">${_escapeHtmlVocal(row.jy[ci] || '')}</span>`;
        }
        if (hasOld) {
          if (isChanged && oldGroups[ci] && oldGroups[ci].length) {
            const oldSpans = oldGroups[ci].map(om => {
              const jp = midiToVocalJianpu(om, row.base);
              return `<span class="vnum ${jp.cls}" data-dots="${jp.dots}">${jp.num}</span>`;
            }).join(' ');
            extraHtml += `<span class="vold" title="旧课堂谱参考">${oldSpans}</span>`;
          } else {
            extraHtml += `<span class="vold">·</span>`;
          }
        }
        const tip = `${ch} · ${solText}${isApprox ? ' · 音高待听辨' : ''}`;
        cellsHtml +=
          `<button class="vcell${hasJy ? ' has-jy' : ''}${isChanged ? ' vchanged' : ''}${isApprox ? ' vapprox' : ''}" ` +
          `data-ci="${ci}" title="${_escapeHtmlVocal(tip)}" onclick="playVocalLine(${idx}, 'key', ${ci})">` +
            `<span class="vnums">${numSpans || '&nbsp;'}</span>` +
            `<span class="vsol">${solText || '&nbsp;'}</span>` +
            `<span class="vhan">${_escapeHtmlVocal(ch)}</span>` +
            extraHtml +
          `</button>`;
      }

      const rowTags = [];
      if (hasOld) rowTags.push('<span class="vrow-tag">课堂对照</span>');
      if (hasJy) rowTags.push('<span class="vrow-tag">粤拼</span>');
      if (isModRow) rowTags.push(`<span class="vrow-tag mod">1=${VOCAL_PC_NAMES[((row.base % 12) + 12) % 12]}</span>`);
      if (row.breath_after && !row.cue) rowTags.push('<span class="vrow-tag breath">换气 ∨</span>');

      const showOrigBtn = Boolean(audioInfo.url || sheet.audio_filename);
      let actsHtml = `<button class="vbtn primary" data-vact="notes" onclick="playVocalLine(${idx}, 'notes')">▶ 听谱</button>`;
      if (showOrigBtn) {
        actsHtml += `<button class="vbtn" data-vact="song" onclick="playVocalLine(${idx}, 'song')">🎧 原唱</button>`;
      }
      if (hasClip) {
        actsHtml += `<button class="vbtn class-btn" data-vact="class" onclick="playVocalLine(${idx}, 'class')">🎓 课堂</button>`;
      }

      const cueHtml = row.cue
        ? `<div class="vcue-bar"><span>💡 ${_escapeHtmlVocal(row.cue)}</span>${row.breath_after ? '<span class="vcue-breath">唱满再换气 ∨</span>' : ''}</div>`
        : '';

      bodyHtml +=
        `<article class="vrow" id="vrow_${idx}">` +
          `<div class="vwhen"><strong>${String(idx + 1).padStart(2, '0')}</strong><time>${fmtVocalTime(row.ts ? row.ts[0] : 0)}</time>${rowTags.join('')}</div>` +
          `<div class="vstrip">${cellsHtml}</div>` +
          `<div class="vactions">${actsHtml}</div>` +
          cueHtml +
        `</article>`;
    });

    bodyHtml += `</section>`;
  });
  rowsRoot.innerHTML = bodyHtml;

  // Render Teacher Coaching Reviews if present (e.g., 成都 5 段课堂讲解)
  if (sheet.reviews && sheet.reviews.length) {
    revRoot.style.display = 'block';
    revRoot.innerHTML =
      `<div class="vocal-sec-head">🎓 回听老师课堂讲解 · 重点复盘 (${sheet.reviews.length} 段原声)</div>` +
      `<div class="vrev-grid">` +
      sheet.reviews.map((rv, rIdx) =>
        `<div class="vrev-card">` +
          `<div><h3>${String(rIdx + 1).padStart(2, '0')} · ${_escapeHtmlVocal(rv.title)}</h3><p>${_escapeHtmlVocal(rv.body)}</p></div>` +
          `<div class="vrev-foot">` +
            `<span class="vrev-time">原课 ${fmtVocalTime(rv.start_s)} – ${fmtVocalTime(rv.end_s)}</span>` +
            (rv.audio ? `<button class="vbtn class-btn" id="vrev_btn_${rIdx}" onclick="playVocalReviewClip(${rIdx})">▶ 听老师讲解</button>` : '<span class="vrev-time">仅文字笔记</span>') +
          `</div>` +
        `</div>`
      ).join('') +
      `</div>`;
  } else {
    revRoot.style.display = 'none';
    revRoot.innerHTML = '';
  }

  const scroller = document.getElementById('vocalSheetScroll');
  if (scroller) scroller.scrollTop = 0;
  setVocalStatus(`${sheet.title} · 已就绪（点击任意字可听音准，或开「🎙️ 音准仪」跟唱）`);
}

function scrollToVocalSection(elId) {
  const target = document.getElementById(elId);
  if (target) target.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function _markVocalCell(rowIdx, charIdx) {
  if (vocalRecentCharIdx === charIdx && rowIdx === vocalActiveRowIdx) return;
  document.querySelectorAll('#vocalRowsRoot .vcell.vactive').forEach(el => el.classList.remove('vactive'));
  vocalRecentCharIdx = charIdx;
  if (rowIdx >= 0 && charIdx >= 0) {
    const rowEl = document.getElementById('vrow_' + rowIdx);
    const cell = rowEl ? rowEl.querySelector(`.vcell[data-ci="${charIdx}"]`) : null;
    if (cell) cell.classList.add('vactive');
  }
}

function stopVocalPlayback(quiet) {
  vocalPlayFlag++;
  if (vocalTimer) { clearInterval(vocalTimer); vocalTimer = null; }
  const origAudio = document.getElementById('vocalOrigAudio');
  const clipAudio = document.getElementById('vocalClipAudio');
  if (origAudio) { try { origAudio.pause(); } catch (_) {} }
  if (clipAudio) { try { clipAudio.pause(); } catch (_) {} }
  vocalActiveOscs.forEach(o => { try { o.stop(); } catch (_) {} });
  vocalActiveOscs = [];
  document.querySelectorAll('#vocalRowsRoot .vrow.vplaying').forEach(el => el.classList.remove('vplaying'));
  document.querySelectorAll('#vocalRowsRoot .vcell.vactive').forEach(el => el.classList.remove('vactive'));
  document.querySelectorAll('#vocalPaperRoot .vbtn.active').forEach(el => el.classList.remove('active'));
  vocalActiveRowIdx = -1;
  vocalActiveMode = '';
  vocalActiveBtnEl = null;
  vocalRecentCharIdx = -1;
  if (!quiet) setVocalStatus('已停止');
}

function _ensureVocalAudioCtx() {
  if (!vocalAudioCtx) {
    const AC = window.AudioContext || window.webkitAudioContext;
    vocalAudioCtx = new AC();
  }
  return vocalAudioCtx;
}

function playVocalTone(midi, startTime, durS) {
  const ctx = _ensureVocalAudioCtx();
  const octShift = parseInt(document.getElementById('vocalOctaveSelect')?.value || '0', 10) || 0;
  const playMidi = midi + octShift;
  const freq = 440 * Math.pow(2, (playMidi - 69) / 12);
  const d = Math.max(0.14, durS);

  const master = ctx.createGain();
  const lp = ctx.createBiquadFilter();
  lp.type = 'lowpass';
  lp.frequency.setValueAtTime(Math.min(3400, freq * 6), startTime);

  const osc1 = ctx.createOscillator();
  osc1.type = 'triangle';
  osc1.frequency.setValueAtTime(freq, startTime);

  const osc2 = ctx.createOscillator();
  osc2.type = 'sine';
  osc2.frequency.setValueAtTime(freq * 2, startTime);
  const g2 = ctx.createGain();
  g2.gain.setValueAtTime(0.22, startTime);

  master.gain.setValueAtTime(0.0001, startTime);
  master.gain.exponentialRampToValueAtTime(0.24, startTime + 0.015);
  master.gain.exponentialRampToValueAtTime(0.11, startTime + d * 0.65);
  master.gain.exponentialRampToValueAtTime(0.0001, startTime + d);

  osc1.connect(lp);
  osc2.connect(g2).connect(lp);
  lp.connect(master).connect(ctx.destination);

  osc1.start(startTime);
  osc2.start(startTime);
  osc1.stop(startTime + d + 0.03);
  osc2.stop(startTime + d + 0.03);
  vocalActiveOscs.push(osc1, osc2);
}

function _setVocalTunerTarget(midi, base) {
  vocalTunerTargetMidi = midi;
  vocalTunerBaseMidi = base;
  const tag = document.getElementById('vtTargetTag');
  if (tag && midi != null) {
    const jp = midiToVocalJianpu(midi, base);
    tag.textContent = `目标音: ${jp.num} (${jp.sol}) · ${midiToAbsNoteName(midi)}`;
  }
}

async function playVocalLine(rowIdx, mode, charIdx) {
  const sheet = vocalStore[currentVocalId];
  if (!sheet || !sheet.rows || !sheet.rows[rowIdx]) return;
  stopVocalPlayback(true);
  const id = vocalPlayFlag;
  const row = sheet.rows[rowIdx];
  const ts = row.ts || [];
  const rate = parseFloat(document.getElementById('vocalSpeedSelect')?.value || '1') || 1.0;

  vocalActiveRowIdx = rowIdx;
  vocalActiveMode = mode;
  vocalTunerBaseMidi = row.base || 60;

  const rowEl = document.getElementById('vrow_' + rowIdx);
  if (rowEl) {
    rowEl.classList.add('vplaying');
    const actBtn = rowEl.querySelector(`.vbtn[data-vact="${mode}"]`);
    if (actBtn) { actBtn.classList.add('active'); vocalActiveBtnEl = actBtn; }
  }

  const labelMap = { song: '原唱', class: '课堂录音', notes: '听谱', key: '单字听音' };
  setVocalStatus(`${String(rowIdx + 1).padStart(2, '0')} · ${labelMap[mode] || mode} · ${row.l}`);

  const a = ts[0] || 0;
  const b = ts.length > 1 ? ts[ts.length - 1] : (a + 3.0);

  try {
    let getNow, isDone;
    if (mode === 'song' || mode === 'class') {
      const audioEl = document.getElementById(mode === 'song' ? 'vocalOrigAudio' : 'vocalClipAudio');
      if (mode === 'class') {
        const clipSrc = (sheet.clips && row.j >= 0) ? sheet.clips[row.j] : '';
        if (!clipSrc) throw new Error('NO_CLIP');
        audioEl.src = clipSrc;
        audioEl.load();
      } else {
        const info = _resolveVocalOrigAudioUrl(sheet);
        if (!info.url) throw new Error('NO_ORIG_AUDIO');
        if (audioEl.getAttribute('data-vsrc') !== info.url) {
          audioEl.src = info.url;
          audioEl.setAttribute('data-vsrc', info.url);
          audioEl.load();
        }
      }
      if (audioEl.readyState === 0) {
        await new Promise((ok, no) => {
          const onOk = () => { cleanup(); ok(); };
          const onErr = () => { cleanup(); no(new Error('LOAD_ERR')); };
          const cleanup = () => { audioEl.removeEventListener('loadedmetadata', onOk); audioEl.removeEventListener('error', onErr); };
          audioEl.addEventListener('loadedmetadata', onOk);
          audioEl.addEventListener('error', onErr);
        });
      }
      if (vocalPlayFlag !== id) return;
      audioEl.playbackRate = rate;
      audioEl.preservesPitch = true;
      audioEl.currentTime = mode === 'song' ? Math.max(0, a - 0.12) : 0;
      await audioEl.play();
      if (vocalPlayFlag !== id) return;
      getNow = () => mode === 'song'
        ? audioEl.currentTime
        : a + (audioEl.duration > 0 ? (audioEl.currentTime / audioEl.duration) * (b - a) : 0);
      isDone = () => audioEl.ended || (mode === 'song' && audioEl.currentTime >= b + 0.04);
    } else {
      const ctx = _ensureVocalAudioCtx();
      await ctx.resume();
      if (vocalPlayFlag !== id) return;
      const startT = ctx.currentTime + 0.04;
      if (mode === 'key') {
        const ns = row.nt.filter((_, k) => row.idx[k] === charIdx);
        if (!ns.length) { stopVocalPlayback(true); return; }
        ns.forEach(([midi], k) => playVocalTone(midi, startT + k * 0.44, 0.48));
        _setVocalTunerTarget(ns[0][0], row.base);
        _markVocalCell(rowIdx, charIdx);
        getNow = () => a;
        isDone = () => ctx.currentTime >= startT + ns.length * 0.44 + 0.12;
      } else {
        row.nt.forEach(([midi], k) => {
          const dt = Math.max(0.14, ((ts[k + 1] || (ts[k] + 0.4)) - ts[k]) * 0.96);
          playVocalTone(midi, startT + (ts[k] - a) / rate, Math.min(dt, 1.75) / rate);
        });
        if (row.nt[0]) _setVocalTunerTarget(row.nt[0][0], row.base);
        getNow = () => a + (ctx.currentTime - startT) * rate;
        isDone = () => getNow() >= b + 0.03;
      }
    }

    vocalTimer = setInterval(() => {
      if (vocalPlayFlag !== id) return;
      if (isDone()) {
        if (vocalLoopOn && mode !== 'key') {
          playVocalLine(rowIdx, mode, charIdx);
        } else {
          stopVocalPlayback(true);
          setVocalStatus(`${String(rowIdx + 1).padStart(2, '0')} · 本句结束`);
        }
        return;
      }
      if (mode !== 'key') {
        const t = getNow();
        let k = 0;
        while (k + 1 < ts.length - 1 && ts[k + 1] <= t) k++;
        const ci = row.idx[k] != null ? row.idx[k] : 0;
        _markVocalCell(rowIdx, ci);
        if (row.nt[k]) _setVocalTunerTarget(row.nt[k][0], row.base);
      }
    }, 28);
  } catch (err) {
    if (vocalPlayFlag === id) {
      stopVocalPlayback(true);
      if (mode === 'song') {
        setVocalStatus('请先点工具栏「🔊 选原曲」载入本地 FLAC/MP3，或直接使用「▶ 听谱」练习');
      } else {
        setVocalStatus('音频播放未能启动，请点击页面重试');
      }
    }
  }
}

async function playVocalReviewClip(reviewIdx) {
  const sheet = vocalStore[currentVocalId];
  if (!sheet || !sheet.reviews || !sheet.reviews[reviewIdx]) return;
  const rv = sheet.reviews[reviewIdx];
  if (!rv.audio) return;
  stopVocalPlayback(true);
  const id = vocalPlayFlag;
  const btn = document.getElementById('vrev_btn_' + reviewIdx);
  if (btn) btn.classList.add('active');
  setVocalStatus(`🎓 老师讲解 · ${rv.title}`);
  const clipAudio = document.getElementById('vocalClipAudio');
  try {
    clipAudio.src = rv.audio;
    clipAudio.playbackRate = parseFloat(document.getElementById('vocalSpeedSelect')?.value || '1') || 1.0;
    clipAudio.preservesPitch = true;
    await clipAudio.play();
    clipAudio.onended = () => {
      if (vocalPlayFlag === id) {
        stopVocalPlayback(true);
        setVocalStatus(`🎓 老师讲解结束 · ${rv.title}`);
      }
    };
  } catch (_) {
    if (vocalPlayFlag === id) {
      stopVocalPlayback(true);
      setVocalStatus('无法播放讲解录音');
    }
  }
}

function toggleVocalLoop() {
  vocalLoopOn = !vocalLoopOn;
  const btn = document.getElementById('vocalLoopBtn');
  if (btn) {
    btn.classList.toggle('on', vocalLoopOn);
    btn.textContent = vocalLoopOn ? '↻ 循环开' : '↻ 循环关';
  }
  setVocalStatus(vocalLoopOn ? '已开启单句循环，点任意句「听谱 / 原唱 / 课堂」反复练唱' : '已关闭单句循环');
}

function onVocalSpeedOrOctaveChange() {
  if (vocalActiveRowIdx >= 0 && vocalActiveMode && vocalActiveMode !== 'key') {
    playVocalLine(vocalActiveRowIdx, vocalActiveMode, -1);
  }
}

function onVocalOrigFilePicked(inputEl) {
  const f = inputEl && inputEl.files && inputEl.files[0];
  if (!f || !currentVocalId) return;
  stopVocalPlayback(true);
  if (vocalOrigBlobUrls[currentVocalId]) {
    try { URL.revokeObjectURL(vocalOrigBlobUrls[currentVocalId].url); } catch (_) {}
  }
  vocalOrigBlobUrls[currentVocalId] = { url: URL.createObjectURL(f), name: f.name };
  inputEl.value = '';
  renderCurrentVocalSheet();
  setVocalStatus(`✓ 已载入原唱音频：${f.name}，现在可点任意句「🎧 原唱」精确跟唱`);
}

function printVocalSheet() {
  stopVocalPlayback(true);
  const title = vocalStore[currentVocalId]?.title || '声乐练习简谱';
  if (window.PianoScoreNative && typeof window.PianoScoreNative.printSheet === 'function') {
    window.PianoScoreNative.printSheet(title);
  } else {
    window.print();
  }
}

// ---------- Client-side GPT Vocal HTML & JSON Importer (100% offline capable!) ----------
function _extractBalancedJsonArrayJs(src, anchorRegex) {
  const m = anchorRegex.exec(src);
  if (!m) return null;
  const start = src.indexOf('[', m.index + m[0].length - 1);
  if (start < 0) return null;
  let depth = 0, inStr = false, esc = false;
  for (let i = start; i < src.length; i++) {
    const ch = src[i];
    if (inStr) {
      if (esc) { esc = false; continue; }
      if (ch === '\\\\') { esc = true; continue; }
      if (ch === '"') inStr = false;
      continue;
    }
    if (ch === '"') { inStr = true; continue; }
    if (ch === '[') depth++;
    else if (ch === ']') {
      depth--;
      if (depth === 0) {
        try { return JSON.parse(src.slice(start, i + 1)); } catch (_) { return null; }
      }
    }
  }
  return null;
}

function parseVocalHtmlClientSide(htmlText, filename) {
  const rowsRaw = _extractBalancedJsonArrayJs(htmlText, /\\b(?:const|let|var)\\s+D\\s*=\\s*\\[/);
  if (!Array.isArray(rowsRaw) || !rowsRaw.length) {
    throw new Error('未在 HTML 中找到声乐简谱数组 (const D = [...])');
  }
  const clipsRaw = _extractBalancedJsonArrayJs(htmlText, /(?:,|;|\\b(?:const|let|var))\\s*clips\\s*=\\s*\\[/);
  const clips = Array.isArray(clipsRaw) ? clipsRaw.map(c => c ? String(c) : '') : [];

  const stripTags = s => {
    const tmp = document.createElement('div');
    tmp.innerHTML = String(s || '');
    return (tmp.textContent || '').trim();
  };
  let title = '', keyLabel = '', artist = '', notes = '', audioFilename = '', orderNum = 88;
  const h1M = /<h1[^>]*>([\\s\\S]*?)<\\/h1>/i.exec(htmlText);
  if (h1M) {
    const emM = /<em[^>]*>([\\s\\S]*?)<\\/em>/i.exec(h1M[1]);
    if (emM) {
      keyLabel = stripTags(emM[1]);
      title = stripTags(h1M[1].replace(/<em[^>]*>[\\s\\S]*?<\\/em>/gi, ''));
    } else {
      title = stripTags(h1M[1]);
    }
  }
  if (!title) title = (filename || '导入声乐谱').replace(/\\.[^.]+$/, '').replace(/^\\d+\\s*/, '').split('·')[0].trim();
  const tagM = /<div[^>]*class=["'][^"']*\\btag\\b[^"']*["'][^>]*>([\\s\\S]*?)<\\/div>/i.exec(htmlText);
  const tagTxt = tagM ? stripTags(tagM[1]) : '';
  if (tagTxt.includes('·')) artist = tagTxt.split('·').pop().trim();
  const ordM = /(?:\\/|^\\s*)(\\d{1,2})\\b/.exec(tagTxt) || /^(\\d{1,2})\\b/.exec(filename || '');
  if (ordM) orderNum = parseInt(ordM[1], 10);
  const noteM = /<header[^>]*>[\\s\\S]*?<p[^>]*>([\\s\\S]*?)<\\/p>[\\s\\S]*?<\\/header>/i.exec(htmlText);
  if (noteM) notes = stripTags(noteM[1]);
  const audM = /<audio[^>]*id=["']rec["'][^>]*src=["']([^"']+)["']/i.exec(htmlText);
  if (audM) audioFilename = stripTags(audM[1]).split('/').pop();

  const hasJy = rowsRaw.some(r => Array.isArray(r.jy) && r.jy.some(Boolean));
  const hasOld = rowsRaw.some(r => Array.isArray(r.old) && r.old.length > 0);
  const hasClips = clips.some(Boolean);
  const lang = (hasJy || tagTxt.includes('粤语')) ? '粤语' : '普通话';
  if (!keyLabel && rowsRaw[0] && rowsRaw[0].base != null) {
    keyLabel = '1 = ' + VOCAL_PC_NAMES[((rowsRaw[0].base % 12) + 12) % 12];
  }
  const sid = 'vocal_imp_' + Math.abs((title + '|' + rowsRaw.length + '|' + Date.now()).split('').reduce((a, c) => ((a << 5) - a) + c.charCodeAt(0), 0)).toString(16);
  return {
    id: sid, order: orderNum, title: title, artist: artist, lang: lang, key_label: keyLabel || '1 = C',
    notes: notes, audio_filename: audioFilename, audio_song_id: '', is_builtin: false,
    has_jyutping: hasJy, has_compare: hasOld, has_class_clips: hasClips,
    rows: rowsRaw, clips: hasClips ? clips : [], reviews: []
  };
}

async function onVocalHtmlFileImported(inputEl) {
  const f = inputEl && inputEl.files && inputEl.files[0];
  if (!f) return;
  try {
    const rawText = await f.text();
    let sheet = null;
    if (window.location.protocol.startsWith('http') && !window.PianoScoreNative && window.location.hostname !== 'appassets.androidplatform.net') {
      try {
        const res = await fetch('/api/import_vocal_html', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ filename: f.name, content: rawText })
        });
        const j = await res.json();
        if (res.ok && j.sheet) sheet = j.sheet;
      } catch (_) {}
    }
    if (!sheet) {
      if (f.name.toLowerCase().endsWith('.json') || rawText.trim().startsWith('{')) {
        sheet = JSON.parse(rawText);
        if (!sheet || !Array.isArray(sheet.rows)) throw new Error('无效的 .vocalscore.json 文件');
        if (!sheet.id) sheet.id = 'vocal_imp_' + Date.now().toString(16);
      } else {
        sheet = parseVocalHtmlClientSide(rawText, f.name);
      }
    }
    vocalStore[sheet.id] = sheet;
    userVocalStore[sheet.id] = sheet;
    savePersistedVocalLibrary();
    refreshVocalSongSelector(sheet.id);
    currentVocalId = sheet.id;
    renderCurrentVocalSheet();
    setVocalStatus(`✓ 已成功导入声乐谱《${sheet.title}》(${sheet.rows.length} 句) 并永久保存！`);
  } catch (err) {
    alert('导入声乐谱失败：' + (err && err.message ? err.message : err));
  } finally {
    inputEl.value = '';
  }
}

// ---------- Real-Time Vocal Pitch Monitor (YIN CMNDF Autocorrelation) ----------
function _detectPitchYin(buf, sampleRate) {
  let rms = 0;
  for (let i = 0; i < buf.length; i++) rms += buf[i] * buf[i];
  rms = Math.sqrt(rms / buf.length);
  if (rms < 0.012) return null; // Silence / noise gate

  const half = Math.floor(buf.length / 2);
  const minTau = Math.max(16, Math.floor(sampleRate / 1050)); // <= 1050 Hz (C6)
  const maxTau = Math.min(half - 1, Math.floor(sampleRate / 70)); // >= 70 Hz (C#2)
  const diff = new Float32Array(maxTau + 1);
  for (let tau = 1; tau <= maxTau; tau++) {
    let sum = 0;
    for (let j = 0; j < half; j++) {
      const d = buf[j] - buf[j + tau];
      sum += d * d;
    }
    diff[tau] = sum;
  }
  const cmndf = new Float32Array(maxTau + 1);
  cmndf[0] = 1;
  let runningSum = 0;
  for (let tau = 1; tau <= maxTau; tau++) {
    runningSum += diff[tau];
    cmndf[tau] = runningSum > 0 ? (diff[tau] * tau) / runningSum : 1;
  }

  let tauEst = -1;
  const thresh = 0.16;
  for (let tau = minTau; tau < maxTau; tau++) {
    if (cmndf[tau] < thresh) {
      while (tau + 1 < maxTau && cmndf[tau + 1] < cmndf[tau]) tau++;
      tauEst = tau;
      break;
    }
  }
  if (tauEst < 0) {
    let bestVal = 0.28;
    for (let tau = minTau; tau < maxTau; tau++) {
      if (cmndf[tau] < bestVal) { bestVal = cmndf[tau]; tauEst = tau; }
    }
  }
  if (tauEst < 0) return null;

  // Parabolic interpolation around tauEst
  let betterTau = tauEst;
  if (tauEst > 1 && tauEst < maxTau) {
    const s0 = cmndf[tauEst - 1], s1 = cmndf[tauEst], s2 = cmndf[tauEst + 1];
    const denom = 2 * (2 * s1 - s2 - s0);
    if (Math.abs(denom) > 1e-7) betterTau = tauEst + (s2 - s0) / denom;
  }
  const freq = sampleRate / betterTau;
  if (!isFinite(freq) || freq < 68 || freq > 1100) return null;
  return { freq: freq, clarity: Math.max(0, 1 - cmndf[tauEst]) };
}

function toggleVocalTuner(forceState) {
  const panel = document.getElementById('vocalTunerPanel');
  const btn = document.getElementById('vocalTunerToggleBtn');
  if (!panel) return;
  const wantOpen = typeof forceState === 'boolean' ? forceState : !panel.classList.contains('open');
  if (wantOpen) {
    panel.classList.add('open');
    if (btn) { btn.classList.add('tuner-on'); btn.textContent = '🎙️ 音准仪开'; }
    startVocalTuner();
  } else {
    panel.classList.remove('open');
    if (btn) { btn.classList.remove('tuner-on'); btn.textContent = '🎙️ 音准仪'; }
    stopVocalTuner();
  }
}

async function startVocalTuner() {
  if (vocalTunerRunning) return;
  const verdictEl = document.getElementById('vtVerdictText');
  const noteEl = document.getElementById('vtNoteNameText');
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    if (verdictEl) verdictEl.textContent = '当前环境不支持麦克风采集';
    return;
  }
  try {
    if (verdictEl) verdictEl.textContent = '正在申请麦克风权限…';
    vocalTunerStream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false }
    });
    const AC = window.AudioContext || window.webkitAudioContext;
    vocalTunerCtx = new AC();
    const src = vocalTunerCtx.createMediaStreamSource(vocalTunerStream);
    vocalTunerAnalyser = vocalTunerCtx.createAnalyser();
    vocalTunerAnalyser.fftSize = 2048;
    src.connect(vocalTunerAnalyser);
    vocalTunerRunning = true;
    vocalTunerHistory = [];
    if (noteEl) noteEl.textContent = '正在监听人声…';
    if (verdictEl) verdictEl.textContent = '请发声试唱';
    _vocalTunerLoop();
  } catch (err) {
    if (verdictEl) verdictEl.textContent = '麦克风未授权或未接入';
    if (noteEl) noteEl.textContent = '请允许麦克风权限';
  }
}

function stopVocalTuner() {
  vocalTunerRunning = false;
  if (vocalTunerRaf) { cancelAnimationFrame(vocalTunerRaf); vocalTunerRaf = 0; }
  if (vocalTunerStream) {
    vocalTunerStream.getTracks().forEach(t => { try { t.stop(); } catch (_) {} });
    vocalTunerStream = null;
  }
  if (vocalTunerCtx) {
    try { vocalTunerCtx.close(); } catch (_) {}
    vocalTunerCtx = null;
  }
  vocalTunerAnalyser = null;
}

function _vocalTunerLoop() {
  if (!vocalTunerRunning || !vocalTunerAnalyser || !vocalTunerCtx) return;
  const buf = new Float32Array(vocalTunerAnalyser.fftSize);
  vocalTunerAnalyser.getFloatTimeDomainData(buf);
  const res = _detectPitchYin(buf, vocalTunerCtx.sampleRate);
  const now = performance.now();

  const jpEl = document.getElementById('vtJianpuText');
  const solEl = document.getElementById('vtSolfegeText');
  const noteEl = document.getElementById('vtNoteNameText');
  const freqEl = document.getElementById('vtFreqText');
  const verdictEl = document.getElementById('vtVerdictText');
  const needle = document.getElementById('vtNeedle');

  if (res) {
    const midiFloat = 69 + 12 * Math.log2(res.freq / 440);
    const midiNearest = Math.round(midiFloat);
    const cents = Math.round((midiFloat - midiNearest) * 100);
    const jp = midiToVocalJianpu(midiNearest, vocalTunerBaseMidi);
    const octMark = jp.oct > 0 ? '·高' : (jp.oct < 0 ? '·低' : '');

    if (jpEl) jpEl.textContent = jp.num;
    if (solEl) solEl.textContent = jp.sol + octMark;
    if (noteEl) noteEl.textContent = `${midiToAbsNoteName(midiNearest)} (${cents >= 0 ? '+' : ''}${cents}¢)`;
    if (freqEl) freqEl.textContent = `${res.freq.toFixed(1)} Hz · 首调 1=${VOCAL_PC_NAMES[((vocalTunerBaseMidi % 12) + 12) % 12]}`;

    const pct = Math.max(4, Math.min(96, 50 + cents));
    if (needle) needle.style.left = pct + '%';
    if (verdictEl) {
      if (Math.abs(cents) <= 15) {
        verdictEl.textContent = '✓ 音准稳';
        verdictEl.style.color = '#4fd1c5';
      } else if (cents < -15) {
        verdictEl.textContent = `↓ 略偏低 (${cents}¢)`;
        verdictEl.style.color = '#f6a35f';
      } else {
        verdictEl.textContent = `↑ 略偏高 (+${cents}¢)`;
        verdictEl.style.color = '#f59e0b';
      }
    }
    vocalTunerHistory.push({ midi: midiFloat, cents: cents, ts: now });
  } else {
    vocalTunerHistory.push({ midi: null, cents: 0, ts: now });
  }
  if (vocalTunerHistory.length > 150) vocalTunerHistory.shift();
  _drawVocalPitchCanvas();
  vocalTunerRaf = requestAnimationFrame(_vocalTunerLoop);
}

function _drawVocalPitchCanvas() {
  const cv = document.getElementById('vocalPitchCanvas');
  if (!cv) return;
  const rect = cv.getBoundingClientRect();
  if (!rect.width || !rect.height) return;
  const dpr = window.devicePixelRatio || 1;
  const w = Math.round(rect.width * dpr), h = Math.round(rect.height * dpr);
  if (cv.width !== w || cv.height !== h) { cv.width = w; cv.height = h; }
  const g = cv.getContext('2d');
  g.clearRect(0, 0, w, h);

  const valid = vocalTunerHistory.filter(p => p.midi != null);
  const centerMidi = vocalTunerTargetMidi != null
    ? vocalTunerTargetMidi
    : (valid.length ? valid[valid.length - 1].midi : vocalTunerBaseMidi + 4);
  const span = 10; // +/- 5 semitones vertical window
  const midiToY = m => h * (0.5 - (m - centerMidi) / span);

  // Subtle semitone grid lines
  g.strokeStyle = 'rgba(255,255,255,0.06)';
  g.lineWidth = 1;
  for (let dm = -4; dm <= 4; dm++) {
    const y = midiToY(Math.round(centerMidi) + dm);
    g.beginPath(); g.moveTo(0, y); g.lineTo(w, y); g.stroke();
  }

  // Target note golden guide line
  if (vocalTunerTargetMidi != null) {
    const ty = midiToY(vocalTunerTargetMidi);
    g.save();
    g.strokeStyle = 'rgba(232,179,90,0.85)';
    g.lineWidth = Math.max(1.5, dpr);
    g.setLineDash([6 * dpr, 4 * dpr]);
    g.beginPath(); g.moveTo(0, ty); g.lineTo(w, ty); g.stroke();
    g.restore();
  }

  // Live pitch trace curve
  const n = vocalTunerHistory.length;
  if (n > 1) {
    g.lineWidth = Math.max(2.2, 2.2 * dpr);
    g.lineCap = 'round';
    g.lineJoin = 'round';
    let penDown = false;
    g.beginPath();
    for (let i = 0; i < n; i++) {
      const pt = vocalTunerHistory[i];
      if (pt.midi == null) { penDown = false; continue; }
      const x = (i / 149) * w;
      const y = Math.max(4, Math.min(h - 4, midiToY(pt.midi)));
      if (!penDown) { g.moveTo(x, y); penDown = true; }
      else g.lineTo(x, y);
    }
    g.strokeStyle = '#4fd1c5';
    g.stroke();
  }
}

window.addEventListener('keydown', e => {
  if (e.key === 'Escape' && activeStudioMode === 'vocal') stopVocalPlayback();
});

window.addEventListener('DOMContentLoaded', initApp);
</script>
</body>
</html>
"""


def _get_compact_catalog_json() -> str:
    if sl.CATALOG_PATH.is_file():
        return sl.CATALOG_PATH.read_text(encoding='utf-8').strip()
    return '{"pop909":[],"classical_paths":[]}'


@app.route('/')
def index():
    html = (
        MOBILE_APP_HTML_TEMPLATE
        .replace('__EMBEDDED_LIBRARY_JSON__', '{}')
        .replace('__EMBEDDED_VOCAL_LIBRARY_JSON__', '{}')
        .replace('__SCORE_CATALOG_JSON__', _get_compact_catalog_json())
    )
    return render_template_string(html)


def build_standalone_offline_html(
    force_retranscribe: bool = False,
    clean_release: bool = False,
    out_path: Path | None = None,
) -> Path:
    """Package built-in public-domain demo scores (+ optional local library & vocal sheets) into a Standalone Offline Mobile App."""
    embedded = {}
    for sid, bundle in BUILTIN_DEMO_BUNDLES.items():
        embedded[sid] = {'raw': bundle['raw']}

    if not clean_release:
        for p in PRESET_SONGS:
            if Path(p['path']).exists():
                print(f'[Offline App Builder] Processing Full Song: {p["title"]}...', flush=True)
                bundle = ensure_song_processed(p['id'], force=force_retranscribe)
                # Store raw score compactly; C-Major white-key edition is transposed instantaneously in client JS!
                embedded[p['id']] = {'raw': bundle['raw']}

    vocal_embedded = get_all_vocal_sheets(clean_release=clean_release, refresh_local=(not clean_release))
    print(f'[Offline App Builder] Embedding {len(vocal_embedded)} vocal practice sheets (clean_release={clean_release})...', flush=True)

    target_html = out_path or OFFLINE_HTML_PATH
    target_html.parent.mkdir(parents=True, exist_ok=True)
    embedded_json = json.dumps(embedded, ensure_ascii=False, separators=(',', ':'))
    vocal_json = json.dumps(vocal_embedded, ensure_ascii=False, separators=(',', ':'))
    standalone_html = (
        MOBILE_APP_HTML_TEMPLATE
        .replace('__EMBEDDED_LIBRARY_JSON__', embedded_json)
        .replace('__EMBEDDED_VOCAL_LIBRARY_JSON__', vocal_json)
        .replace('__SCORE_CATALOG_JSON__', _get_compact_catalog_json())
    )
    target_html.write_text(standalone_html, encoding='utf-8')
    print(f'[Offline App Builder] Saved standalone offline mobile app -> {target_html} ({target_html.stat().st_size / 1024:.1f} KB)', flush=True)
    return target_html


def main():
    parser = argparse.ArgumentParser(description='Piano Score Studio Mobile Web App & Standalone Offline Builder')
    parser.add_argument('--port', type=int, default=5080)
    parser.add_argument('--build-offline', action='store_true', help='Build standalone offline mobile app HTML and exit')
    parser.add_argument('--force', action='store_true', help='Force re-transcription and re-export of all preset songs')
    args = parser.parse_args()

    build_standalone_offline_html(force_retranscribe=args.force)

    if args.build_offline:
        return

    global SERVER_HTTP_PORT
    SERVER_HTTP_PORT = args.port
    start_udp_discovery_responder(http_port=args.port, udp_port=UDP_DISCOVERY_PORT)

    all_ips = get_all_lan_ips()
    lan_ip = all_ips[0]
    print(f'\n======================================================================')
    print(f'  Piano Score Studio (vivo X Fold3 折叠屏自适应 + 局域网免IP设备自发现)')
    print(f'  Local PC URL         : http://127.0.0.1:{args.port}')
    print(f'  Mobile LAN URL(s)    : ' + ', '.join(f'http://{ip}:{args.port}' for ip in all_ips))
    print(f'  LAN Auto-Discovery   : UDP :{UDP_DISCOVERY_PORT} + Multicast {MCAST_GRP} + HTTP /api/ping')
    print(f'  Android APK          : {APK_OUTPUT_PATH}')
    print(f'  Standalone Offline   : {OFFLINE_HTML_PATH}')
    print(f'======================================================================\n', flush=True)
    app.run(host='0.0.0.0', port=args.port, debug=False)


if __name__ == '__main__':
    main()
