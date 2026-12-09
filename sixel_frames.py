"""Scale indexed frames to terminal cells and encode them without Pillow."""
from functools import lru_cache
from itertools import groupby
from pathlib import Path
import struct
import zlib

_SIXEL_CHARS = tuple(chr(i + 63) for i in range(64))


@lru_cache(maxsize=160)
def load_frame(path):
    raw = Path(path).with_suffix('.sxp').read_bytes()
    magic, width, height, count = struct.unpack_from('>4sHHH', raw)
    if magic != b'SXP1' or not 0 < count < 255:
        raise ValueError('Invalid indexed frame')
    end = 10+count*3
    palette = [tuple(raw[i:i+3]) for i in range(10,end,3)]
    pixels = zlib.decompress(raw[end:])
    if len(pixels) != width*height:
        raise ValueError('Invalid frame dimensions')
    return width, height, palette, pixels


def runs(values):
    chars = _SIXEL_CHARS
    out = []
    append = out.append
    for value, group in groupby(values):
        count = sum(1 for _ in group)
        char = chars[value]
        append(f'!{count}{char}' if count > 3 else char * count)
    return ''.join(out)


@lru_cache(maxsize=256)
def render_frame(path, width, height, matte=None):
    """Fit the complete source in a cell-sized canvas with consistent padding."""
    sw, sh, palette, source = load_frame(path)
    width, height = max(1,min(width,512)), max(1,min(height,512))
    scale = min(width/sw,height/sh)*.94
    dw, dh = max(1,round(sw*scale)), max(1,round(sh*scale))
    ox, oy = (width-dw)//2, (height-dh)//2
    palette = list(palette)
    background = 255
    if matte is not None:
        background = len(palette)
        palette.append(tuple(matte))
    pixels = bytearray([background])*(width*height)
    xs = [min(sw-1,(2*x+1)*sw//(2*dw)) for x in range(dw)]
    for y in range(dh):
        start = min(sh-1,(2*y+1)*sh//(2*dh))*sw
        src_row = source[start:start+sw]
        if background == 255:
            row = bytes(src_row[x] for x in xs)
        else:
            row = bytes(background if src_row[x] == 255 else src_row[x] for x in xs)
        offset = (oy+y)*width+ox
        pixels[offset:offset+dw] = row
    out = [f'\x1bP0;1;0q"1;1;{width};{height}']
    append = out.append
    for i,color in enumerate(palette):
        append(f'#{i};2;{round(color[0]*100/255)};{round(color[1]*100/255)};{round(color[2]*100/255)}')
    zeros = [0] * width
    for y in range(0,height,6):
        bands = {}
        for dy in range(min(6,height-y)):
            bit = 1 << dy
            row_slice = pixels[(y+dy)*width:(y+dy+1)*width]
            for x, color in enumerate(row_slice):
                if color == 255:
                    continue
                band = bands.get(color)
                if band is None:
                    band = zeros.copy()
                    bands[color] = band
                band[x] |= bit
        for index,(color,values) in enumerate(bands.items()):
            end = width
            while end and not values[end - 1]:
                end -= 1
            append(('$' if index else '')+f'#{color}'+runs(values[:end]))
        if y+6<height:
            append('-')
    return ''.join(out).encode()+b'\x1b\\'
