#!/usr/bin/env python3
"""Replace character animations from GIPHY stickers or local GIF files.

    python3 tools/build_cast.py luffy/tool=EH7WgjHI8cKmk gojo/power=./my.gif

Needs Pillow; the installed theme itself only uses the standard library. Each
frame is written as PNG (Kitty), SXP and SIX (SIXEL) and ANS (text fallback),
and the source is recorded in cast.json.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import io
import json
from pathlib import Path
import re
import struct
import urllib.request
import zlib

from PIL import Image, ImageSequence

ROOT = Path(__file__).resolve().parents[1]
SIZE = 192
MAX_FRAMES = 24  # the avatar is ten cells wide; more frames only cost memory
COLORS = 48
BRAILLE_BITS = (0, 1, 2, 6, 3, 4, 5, 7)


def read_frames(raw, limit):
    """Cropped, squared RGBA frames and their durations in milliseconds."""
    frames, gaps = [], []
    for frame in ImageSequence.Iterator(Image.open(io.BytesIO(raw))):
        gap = int(frame.info.get('duration') or 100)
        image = frame.convert('RGBA')
        if image.getchannel('A').getextrema()[1] < 128:
            continue  # fully transparent transition frame
        if frames and image.tobytes() == frames[-1].tobytes():
            gaps[-1] += gap
            continue
        frames.append(image)
        gaps.append(max(20, gap))
    if not frames:
        raise ValueError('no visible frames')
    if len(frames) > limit:
        starts = [i*len(frames)//limit for i in range(limit)]
        gaps = [sum(gaps[a:b]) for a, b in zip(starts, starts[1:]+[len(frames)])]
        frames = [frames[i] for i in starts]
    boxes = [f.getchannel('A').point(lambda a: 255 if a >= 128 else 0).getbbox() for f in frames]
    boxes = [b for b in boxes if b]
    crop = (min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes))
    result = []
    for frame in frames:
        frame = frame.crop(crop)
        scale = SIZE/max(frame.size)
        frame = frame.resize([max(1, round(v*scale)) for v in frame.size], Image.Resampling.LANCZOS)
        square = Image.new('RGBA', (SIZE, SIZE))
        square.paste(frame, ((SIZE-frame.width)//2, (SIZE-frame.height)//2))
        # Terminals and SIXEL only know drawn or undrawn pixels: no halo.
        square.putalpha(square.getchannel('A').point(lambda a: 255 if a >= 128 else 0))
        result.append(square)
    return result, gaps


def runs(values):
    out, last, count = [], None, 0
    for value in [*values, None]:
        if value == last:
            count += 1
            continue
        if last is not None:
            char = chr(last+63)
            out.append(f'!{count}{char}' if count > 3 else char*count)
        last, count = value, 1
    return ''.join(out)


def sixel(image):
    alpha = image.getchannel('A').load()
    indexed = image.convert('RGB').quantize(COLORS)
    width, height = image.size
    palette, pixels = indexed.getpalette(), indexed.load()
    used = sorted({pixels[x, y] for y in range(height) for x in range(width) if alpha[x, y] >= 128})
    # P2=1 keeps the terminal background wherever nothing is drawn.
    out = [f'\x1bP0;1;0q"1;1;{width};{height}']
    out += [f'#{c};2;'+';'.join(str(round(v*100/255)) for v in palette[c*3:c*3+3]) for c in used]
    for y in range(0, height, 6):
        bands = {}
        for x in range(width):
            for dy in range(min(6, height-y)):
                if alpha[x, y+dy] >= 128:
                    bands.setdefault(pixels[x, y+dy], [0]*width)[x] |= 1 << dy
        for index, (color, values) in enumerate(bands.items()):
            while values and not values[-1]:
                values.pop()
            out.append(('$' if index else '')+f'#{color}'+runs(values))
        if y+6 < height:
            out.append('-')
    return ''.join(out).encode()+b'\x1b\\'


def indexed_frame(image):
    indexed = image.convert('RGB').quantize(COLORS)
    palette = bytes(indexed.getpalette()[:COLORS*3]).ljust(COLORS*3, b'\0')
    pixels = bytes(p if a >= 128 else 255
                   for p, a in zip(indexed.tobytes(), image.getchannel('A').tobytes()))
    return struct.pack('>4sHHH', b'SXP1', *image.size, COLORS)+palette+zlib.compress(pixels, 9)


def distance(a, b):
    return sum((x-y)**2 for x, y in zip(a, b))


def average(colors):
    return tuple(round(sum(c[i] for c in colors)/len(colors)) for i in range(3))


def ansi(image):
    """Two-colour braille cells, ten columns by five rows."""
    pixels, rows = image.load(), []
    for y in range(0, 20, 4):
        row = []
        for x in range(0, 20, 2):
            cell = [pixels[x+dx, y+dy] for dx in range(2) for dy in range(4)]
            colors = [c[:3] for c in cell if c[3] >= 128]
            if not colors:
                row.append('\x1b[0m ')
            elif len(colors) < 8:
                mask = sum(1 << BRAILLE_BITS[i] for i, c in enumerate(cell) if c[3] >= 128)
                row.append('\x1b[49m\x1b[38;2;%d;%d;%dm%s' % (*average(colors), chr(0x2800+mask)))
            else:
                first = min(colors, key=sum)
                second = max(colors, key=lambda c: distance(c, first))
                for _ in range(3):
                    groups = [[], []]
                    for c in colors:
                        groups[distance(c, second) < distance(c, first)].append(c)
                    if not all(groups):
                        break
                    first, second = map(average, groups)
                mask = sum(1 << BRAILLE_BITS[i] for i, c in enumerate(colors)
                           if distance(c, second) < distance(c, first))
                row.append('\x1b[38;2;%d;%d;%dm\x1b[48;2;%d;%d;%dm%s' % (*second, *first, chr(0x2800+mask)))
        rows.append(''.join(row)+'\x1b[0m')
    return '\n'.join(rows)+'\n'


def load(source):
    """(GIF bytes, cast.json entry) for a GIPHY id or a local file."""
    if Path(source).is_file():
        return Path(source).read_bytes(), {'provider': 'local', 'id': Path(source).name}
    if not re.fullmatch(r'[A-Za-z0-9]{8,40}', source):
        raise ValueError(f'not a file or GIPHY id: {source}')
    url = f'https://media.giphy.com/media/{source}/giphy.gif'
    request = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read(), {'provider': 'giphy', 'id': source, 'url': url}


def build(folder, raw, label, limit):
    frames, gaps = read_frames(raw, limit)  # decode fully before touching old frames
    folder.mkdir(parents=True, exist_ok=True)
    for path in folder.iterdir():
        if path.suffix in ('.png', '.sxp', '.six', '.ans'):
            path.unlink()
    for number, frame in enumerate(frames):
        base = folder/f'{number:02d}'
        frame.quantize(255, method=Image.Quantize.FASTOCTREE).save(base.with_suffix('.png'), optimize=True)
        base.with_suffix('.sxp').write_bytes(indexed_frame(frame))
        base.with_suffix('.six').write_bytes(sixel(frame.resize((80, 80), Image.Resampling.LANCZOS)))
        base.with_suffix('.ans').write_text(ansi(frame.resize((20, 20), Image.Resampling.LANCZOS)), encoding='utf-8')
    (folder/'meta.json').write_text(json.dumps({'gaps': gaps, 'source': label}), encoding='utf-8')
    return len(frames)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('items', nargs='+', metavar='CHARACTER/STATE=GIPHY_ID_OR_FILE')
    parser.add_argument('--max-frames', type=int, default=MAX_FRAMES)
    args = parser.parse_args()
    catalog_path = ROOT/'cast.json'
    catalog = json.loads(catalog_path.read_text(encoding='utf-8'))
    jobs = []
    for item in args.items:
        target, _, source = item.partition('=')
        name, _, state = target.partition('/')
        if not source or state not in catalog.get(name, {}).get('states', {}):
            parser.error(f'unknown target: {item}')
        jobs.append((name, state, source))
    with ThreadPoolExecutor(4) as pool:
        loaded = list(pool.map(lambda job: load(job[2]), jobs))
    for (name, state, _), (raw, entry) in zip(jobs, loaded):
        count = build(ROOT/'assets/cast'/name/state, raw, f"{entry['provider']}:{entry['id']}", args.max_frames)
        previous = catalog[name]['states'][state]
        if 'who' in previous:
            entry['who'] = previous['who']
        catalog[name]['states'][state] = entry
        print(f'{name}/{state}: {count} frames')
    catalog_path.write_text(json.dumps(catalog, ensure_ascii=False, indent=1)+'\n', encoding='utf-8')


if __name__ == '__main__':
    main()
