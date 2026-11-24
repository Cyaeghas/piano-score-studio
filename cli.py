#!/usr/bin/env python3
"""Command-Line Pop-to-Piano Full-Song Transcriber & Score Packager (cli.py).

Usage examples:
  # Convert a full song into an Android-App-ready .pianoscore.json + multi-page PDF + MIDI + MusicXML bundle:
  python cli.py "~/Music/my_song.flac" --out output/my_song

  # Re-package songs and rebuild the Android APK & Offline Mobile App:
  python cli.py --rebuild-apk
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

import transcriber as tr
import exporters as ex

HERE = Path(__file__).resolve().parent


def convert_single_song(
    audio_path: Path,
    out_dir: Path,
    title: str | None = None,
    start_s: float = 0.0,
    measures: int = 0,
    custom_lyrics: list[str] | None = None,
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    slug = audio_path.stem.split(' ')[0].replace('/', '_')
    song_title = title or audio_path.stem
    max_m = 180 if measures <= 0 else measures
    dur_s = 420.0 if measures <= 0 else max(35.0, measures * 4.2)

    print(f'[1/3] 正在智能扒谱与整首钢琴独奏双难度编配 (含左右手人体工学DP指法 + 同步歌词): {song_title} ...')
    raw_score = tr.transcribe_song_to_piano_score(
        audio_path,
        title=song_title,
        start_s=start_s,
        duration_s=dur_s,
        max_measures=max_m,
        custom_lyrics=custom_lyrics,
    )
    c_score = tr.transpose_score_to_c_major(raw_score)

    # Save Android APK direct-importable .pianoscore.json bundle (contains both orig_key and c_major)
    bundle_path = out_dir / f'{slug}.pianoscore.json'
    bundle_obj = {
        'format': 'pianoscore-studio-v3',
        'id': slug,
        'title': song_title,
        'raw': raw_score,
        'c_major': c_score,
    }
    bundle_path.write_text(json.dumps(bundle_obj, ensure_ascii=False, indent=2), encoding='utf-8')
    (out_dir / 'score_data.json').write_text(json.dumps(raw_score, ensure_ascii=False, indent=2), encoding='utf-8')

    print(f'[2/3] 正在排版出版级多页矢量 A4 PDF / PNG 琴谱与 MIDI / MusicXML ...')
    for km, sc in [('orig_key', raw_score), ('c_major', c_score)]:
        for diff in ('easy', 'original'):
            prefix = f'{slug}_{diff}_{km}'
            ex.export_pdf_and_png_sheet(sc, diff, out_dir / f'{prefix}.pdf', out_dir / f'{prefix}.png')
            ex.export_musicxml(sc, diff, out_dir / f'{prefix}.musicxml')
            ex.export_midi(sc, diff, out_dir / f'{prefix}.mid')

    print(f'[3/3] 正在合成音乐厅三角钢琴示范音频 (.wav) ...')
    ex.synthesize_piano_wav(raw_score, 'original', out_dir / f'{slug}_original_orig_key.wav')
    print(f'✓ 完成！可直接导入手机 APP 的谱面文件: {bundle_path}')
    return bundle_path


def main() -> None:
    parser = argparse.ArgumentParser(description='琴谱工坊 CLI - 整首音乐转钢琴谱 & 安卓 APK 谱面打包工具')
    parser.add_argument('audio', nargs='?', help='输入音频文件路径 (.mp3/.flac/.wav/.m4a/.ogg)')
    parser.add_argument('--title', default=None, help='乐谱标题')
    parser.add_argument('--start', type=float, default=0.0, help='起始截取秒数 (默认 0.0 从前奏开始)')
    parser.add_argument('--measures', type=int, default=0, help='生成小节数 (默认 0 = 整首全曲自动识别)')
    parser.add_argument('--lyrics', default=None, help='可选：歌词文本或 .lrc/.txt 歌词文件路径（自动对齐到音符）')
    parser.add_argument('--out', default=None, help='输出文件夹路径')
    parser.add_argument('--rebuild-apk', action='store_true', help='重新构建离线网页包与安卓 APK 安装包')
    args = parser.parse_args()

    if args.audio:
        ap = Path(args.audio).expanduser().resolve()
        if not ap.exists():
            print(f'错误: 找不到音频文件 {ap}', file=sys.stderr)
            sys.exit(1)
        custom_phrases = None
        if args.lyrics:
            lp = Path(args.lyrics).expanduser()
            raw_l = lp.read_text(encoding='utf-8') if lp.exists() else str(args.lyrics)
            if re.search(r'\[\d{1,2}:\d{2}', raw_l):
                custom_phrases = [ln.strip() for ln in raw_l.splitlines() if ln.strip()]
            else:
                custom_phrases = [ln.strip() for ln in re.split(r'[\r\n。！？；;]+', raw_l) if ln.strip()]
        out_d = Path(args.out).expanduser().resolve() if args.out else (HERE / 'output' / ap.stem.split(' ')[0])
        convert_single_song(ap, out_d, title=args.title, start_s=args.start, measures=args.measures, custom_lyrics=custom_phrases)

    if args.rebuild_apk or not args.audio:
        subprocess.run([sys.executable, str(HERE / 'build_apk.py')], check=True)


if __name__ == '__main__':
    main()
