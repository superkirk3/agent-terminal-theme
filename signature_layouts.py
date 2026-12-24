"""Flagship layouts: aura, hero and arcade.

Rows are built from spans (text, colour, bold, italic) and painted in one pass,
so gradients can run under text without nested escape sequences.
"""
from statusline_core import PALETTE, RESET, clip, width

INK = (13, 15, 22)
NIGHT = (17, 19, 28)
WHITE = (248, 250, 255)
STATE_ICONS = {
    'IDLE': '\uf186', 'THINKING': '\uf0eb', 'WORKING': '\uf0e7', 'USING TOOL': '\uf0ad',
    'SPEAKING': '\uf075', 'REVIEWING': '\uf06e', 'WAITING': '\uf0f3', 'STARTING': '\uf135',
    'AUTH': '\uf084', 'ERROR': '\uf071'}
FOLDER, CHIP, BRANCH, CLOCK = '\uf07c', '\uf2db', '\ue0a0', '\uf017'
STEP = 2  # cells sharing one background colour, to keep rows small

# Five-pixel capitals; two pixels per terminal row plus one row of shadow.
FONT = {
    'A': '.##. #..# #### #..# #..#', 'B': '###. #..# ###. #..# ###.', 'C': '.### #... #... #... .###',
    'D': '###. #..# #..# #..# ###.', 'E': '#### #... ###. #... ####', 'F': '#### #... ###. #... #...',
    'G': '.### #... #.## #..# .###', 'H': '#..# #..# #### #..# #..#', 'I': '### .#. .#. .#. ###',
    'J': '..## ...# ...# #..# .##.', 'K': '#..# #.#. ##.. #.#. #..#', 'L': '#... #... #... #... ####',
    'M': '#...# ##.## #.#.# #...# #...#', 'N': '#..# ##.# ##.# #.## #..#', 'O': '.##. #..# #..# #..# .##.',
    'P': '###. #..# ###. #... #...', 'Q': '.##. #..# #..# #.## .###', 'R': '###. #..# ###. #.#. #..#',
    'S': '.### #... .##. ...# ###.', 'T': '##### ..#.. ..#.. ..#.. ..#..', 'U': '#..# #..# #..# #..# .##.',
    'V': '#...# #...# #...# .#.#. ..#..', 'W': '#...# #...# #.#.# ##.## #...#', 'X': '#..# #..# .##. #..# #..#',
    'Y': '#...# .#.#. ..#.. ..#.. ..#..', 'Z': '#### ...# .##. #... ####'}


def _to_lab(color):
    r, g, b = ((v/255/12.92) if v <= 10 else ((v/255+.055)/1.055)**2.4 for v in color)
    l, m, s = ((.4122*r+.5363*g+.0515*b)**(1/3), (.2119*r+.6807*g+.1074*b)**(1/3),
               (.0883*r+.2817*g+.6300*b)**(1/3))
    return (.2105*l+.7936*m-.0041*s, 1.9780*l-2.4286*m+.4506*s, .0259*l+.7828*m-.8087*s)


def _from_lab(lab):
    L, a, b = lab
    l, m, s = (L+.3963*a+.2158*b)**3, (L-.1056*a-.0639*b)**3, (L-.0895*a-1.2915*b)**3
    out = []
    for v in (4.0767*l-3.3077*m+.2310*s, -1.2685*l+2.6098*m-.3413*s, -.0042*l-.7034*m+1.7076*s):
        v = min(1, max(0, v))
        out.append(round(255*(12.92*v if v <= .0031308 else 1.055*v**(1/2.4)-.055)))
    return tuple(out)


def blend(a, b, t):
    """Perceptual mix: gradients stay vivid instead of dipping through grey."""
    t = min(1, max(0, t))
    x, y = _to_lab(a), _to_lab(b)
    return _from_lab([p+(q-p)*t for p, q in zip(x, y)])


def span(text, color=None, bold=False, italic=False):
    return (text, color or PALETTE['text'], bold, italic)


def spans_width(spans):
    return sum(width(s[0]) for s in spans)


def fit_groups(groups, room, gap):
    """Join as many span groups as fit, in priority order."""
    out = []
    for group in groups:
        if not group:
            continue
        extra = ([gap] if out else [])+list(group)
        if spans_width(out)+spans_width(extra) > room:
            break
        out += extra
    return out


def shorten(text, room, tail=False):
    if width(text) <= room:
        return text
    if room < 2:
        return ''
    if not tail:
        return clip(text, room).replace(RESET, '')
    while text and width(text) > room-1:
        text = text[1:]
    return '…'+text


class Painter:
    def __init__(self, enabled):
        self.enabled = enabled

    def row(self, left, right=(), total=0, background=None):
        """Lay out one row; the right side is dropped when it cannot fit."""
        right = list(right)
        if right and spans_width(left)+spans_width(right)+1 > total:
            right = []
        used = spans_width(left)+spans_width(right)
        cells = list(left)
        if right or background:
            cells.append(span(' '*max(0, total-used)))
        cells += right
        if not self.enabled:
            return clip(''.join(s[0] for s in cells), total)
        out, previous, x = [], None, 0
        for text, color, bold, italic in cells:
            for char in text:
                cell = width(char)
                if x+cell > total:
                    return ''.join(out)+RESET
                bg = background(x) if background else None
                style = (color, bg, bold, italic)
                if char == ' ' and previous:
                    style = (previous[0], bg, *previous[2:])  # blanks only show their background
                if previous and bg and style[0] == previous[0] and style[2:] == previous[2:] and bg != previous[1]:
                    out.append('\x1b[48;2;%d;%d;%dm' % bg)
                    previous = style
                elif style != previous:
                    code = '\x1b[0'+(';1' if bold else '')+(';3' if italic else '')
                    code += ';38;2;%d;%d;%d' % color
                    if bg:
                        code += ';48;2;%d;%d;%d' % bg
                    out.append(code+'m')
                    previous = style
                out.append(char)
                x += cell
        return ''.join(out)+RESET


class Signature:
    """Shared fragments, all coloured by the character's own two-tone gradient."""

    def __init__(self, info):
        self.i = info
        self.a, self.b = info.colors
        self.paint = Painter(info.enabled)
        self.soft = blend(self.a, WHITE, .62)
        self.mute = blend(self.a, (150, 158, 180), .78)
        self.gap = span('   ')

    def gradient(self, text, bold=True, start=0.0, end=1.0):
        n = max(1, len(text)-1)
        return [span(c, blend(self.a, self.b, start+(end-start)*i/n), bold) for i, c in enumerate(text)]

    def level(self, value):
        if value is None:
            return PALETTE['dim']
        return PALETTE['red'] if value >= 90 else PALETTE['amber'] if value >= 80 else None

    def bar(self, value, cells, glyph='━', track=(58, 64, 84)):
        if not self.i.enabled:
            filled = 0 if value is None else round(value*cells/100)
            return [span('#'*filled+'-'*(cells-filled))]
        filled = 0 if value is None else min(cells, max(1 if value > 0 else 0, round(value*cells/100)))
        alarm = self.level(value)
        start, end = (blend(self.a, alarm, .45), alarm) if alarm else (self.a, self.b)
        out = [span(glyph, blend(start, end, i/max(1, filled-1))) for i in range(filled)]
        if filled > 1:
            out[-1] = span(glyph, blend(end, WHITE, .55))  # hot tip
        return out+[span(glyph*(cells-filled), track)]

    def meter(self, item, cells, glyph='━', note=True, **options):
        label, value, extra, _, _ = item
        label = label.ljust(3) if item is self.i.meters[1] else label
        color = self.level(value) or WHITE
        out = [span(label+' ', self.mute, True), *self.bar(value, cells, glyph, **options),
               span(f' {value:.0f}%' if value is not None else ' —', color, True)]
        if note and extra:
            out.append(span(' '+extra, self.mute))
        return out

    def quotas(self, room, cells, glyph='━', **options):
        """Quota meters; shed notes, then bars, before losing a value."""
        items = self.i.meters[1:]
        for size, note in ((cells, True), (max(5, cells-5), True), (5, False)):
            groups = [self.meter(m, size, glyph, note, **options) for m in items]
            if sum(map(spans_width, groups))+3*(len(groups)-1) <= room:
                break
        return fit_groups(groups+[self.extras()], room, self.gap)

    def extras(self):
        return [span(self.i.extras, self.mute)] if self.i.extras else []

    def place(self, room):
        git = self.git()
        path = shorten(self.i.path or '?', max(8, room-spans_width(git)-6), tail=True)
        head, slash, tail = path.rpartition('/')
        out = [span(FOLDER+'  ', self.a), span(head+slash, self.mute), span(tail, WHITE, True)]
        return out+([self.gap]+git if git else [])

    def git(self):
        if not self.i.git:
            return []
        branch, dirty = self.i.git
        out = [span(BRANCH+' ', self.b), span(shorten(branch, 24), self.soft)]
        return out+([span(' •', PALETTE['amber'], True)] if dirty else [])

    def engine(self):
        model, *rest = self.i.core
        out = [span(CHIP+'  ', self.a), span(model, WHITE, True)]
        if rest:
            out.append(span('  '+' · '.join(rest), self.soft))
        return out

    def mode(self):
        alert = self.i.access == 'BYPASS'
        return [span(self.i.access, PALETTE['red'] if alert else self.mute, alert)]

    def speed(self):
        if self.i.speed is None:
            return []
        return [span(f'{self.i.speed:.0f}', WHITE, True), span(' t/s', self.mute)]

    def status(self):
        icon = STATE_ICONS.get(self.i.state, '\uf0e7')
        return [span(icon+'  ', PALETTE[self.i.state_tone]), span(self.i.state, PALETTE[self.i.state_tone], True)]

    def fast(self):
        return [span('\uf0e7 '+self.i.fast, PALETTE['green'], True)] if self.i.fast else []

    def quote(self, room):
        text = self.i.quote if width(self.i.quote)+2 <= room else shorten(self.i.quote, room-2)
        return [span('“'+text+'”', self.soft, False, True)] if room >= 14 else []

    # Layouts -----------------------------------------------------------------

    def aura(self, total):
        """A nameplate lit by the character: colour glows from the portrait side."""
        w = max(44, min(total, 104))
        self.mute = blend(self.a, WHITE, .48)  # small print has to survive the glow
        deep = blend(self.a, NIGHT, .40)
        far = blend(self.a, NIGHT, .93)
        shades = [blend(deep, far, (x/w)**.62) for x in range(0, w+STEP, STEP)]

        def glow(x):
            return shades[x//STEP]
        pad = span('  ')
        room = w-4
        name = [pad, span(self.i.name, WHITE, True), span('  '+self.i.person, self.soft)]
        fast = self.fast()
        if fast:
            name += [self.gap]+fast
        status = self.status()+[pad]
        place = [pad]+self.place(room-spans_width(self.mode())-3)
        engine = [pad]+self.engine()
        ctx = self.i.meters[0]
        note = [span('  '+ctx[2], self.soft)] if ctx[2] else []
        value = [span(f'  {ctx[1]:.0f}%' if ctx[1] is not None else '  —', self.level(ctx[1]) or WHITE, True)]
        cells = max(8, room-spans_width(note)-spans_width(value)-5)
        dark = blend(far, self.soft, .24)
        energy = [pad, span('CTX  ', self.soft, True), *self.bar(ctx[1], cells, track=dark), *value, *note]
        quotas = [pad]+self.quotas(room, 12, track=dark)
        quote = self.quote(room-spans_width(quotas)-1)
        tail = fit_groups([self.speed(), self.mode()], room-spans_width(engine), self.gap)
        rows = ((name, status), (place, []), (engine, tail+[pad]), (energy, []),
                (quotas, quote+[pad] if quote else []))
        return [self.paint.row(left, right, w, glow if self.i.enabled else None)
                for left, right in rows]

    def title(self, text):
        """Pixel lettering with a gradient fill and drop shadow, three rows tall."""
        letters = [FONT[c].split() for c in text.upper() if c in FONT]
        if not letters:
            return None
        lines = ['.'.join(letter[y] for letter in letters)+'.' for y in range(5)]
        columns = len(lines[0])
        shadow = blend(self.a, NIGHT, .84)

        def pixel(x, y):
            if y < 5 and lines[y][x] == '#':
                color = blend(self.a, self.b, x/max(1, columns-1))
                return blend(color, WHITE, max(0, .34-.12*y))
            if x and 0 < y and lines[y-1][x-1] == '#':
                return shadow
            return None
        rows = []
        for y in (0, 2, 4):
            out = []
            for x in range(columns):
                top, bottom = pixel(x, y), pixel(x, y+1)
                if not top and not bottom:
                    out.append(' ')
                elif top and bottom:
                    out.append('\x1b[0;38;2;%d;%d;%d;48;2;%d;%d;%dm▀' % (*top, *bottom))
                else:
                    out.append('\x1b[0;38;2;%d;%d;%dm%s' % (*(top or bottom), '▀' if top else '▄'))
            rows.append(''.join(out)+RESET)
        return rows, columns

    def hero(self, total):
        """The character's name as pixel art, telemetry beside and below it."""
        w = max(44, min(total, 108))
        art = self.title(self.i.title) if self.i.enabled else None
        if not art or w-art[1]-3 < 34:
            return self.aura(total)
        letters, columns = art
        side = w-columns-3
        quote = self.quote(side-spans_width(self.status())-3)
        head = quote or [span(self.i.person, self.soft)]
        place = self.place(side)
        core = fit_groups([self.engine(), self.speed(), self.mode(), self.fast()], side, self.gap)
        rows = [letters[0]+'   '+self.paint.row(head, self.status(), side),
                letters[1]+'   '+self.paint.row(place, (), side),
                letters[2]+'   '+self.paint.row(core, (), side)]
        ctx = self.i.meters[0]
        value = f'{ctx[1]:.0f}%' if ctx[1] is not None else '—'
        note = [span(value, self.level(ctx[1]) or WHITE, True), span('  '+ctx[2] if ctx[2] else '', self.mute)]
        cells = max(8, w-spans_width(note)-6)
        rows.append(self.paint.row([span('CTX ', self.mute, True), *self.bar(ctx[1], cells, '▄'), span('  '), *note], (), w))
        rows.append(self.paint.row(self.quotas(w, 14, '▄'), (), w))
        return rows

    def arcade(self, total):
        """Fighting-game HUD: slanted nameplate and one wide energy bar."""
        w = max(44, min(total, 108))
        if not self.i.enabled:
            return self.aura(total)
        tone = PALETTE[self.i.state_tone]
        icon = STATE_ICONS.get(self.i.state, '\uf0e7')
        plate = f'  {self.i.name}  '
        badge = f' {icon}  {self.i.state} '
        end = '\x1b[0;38;2;%d;%d;%dm\ue0bc' % self.b
        solid = ''.join('\x1b[0;1;38;2;%d;%d;%d;48;2;%d;%d;%dm%s' % (*INK, *blend(self.a, self.b, i/max(1, len(plate)-1)), c)
                        for i, c in enumerate(plate))
        middle = w-width(plate)-width(badge)-3
        second = f'  {self.i.person}  '
        if width(second)+2 > middle:
            second = ''
        shade = blend(self.b, NIGHT, .72)
        if second:
            solid += '\x1b[0;38;2;%d;%d;%d;48;2;%d;%d;%dm\ue0bc' % (*self.b, *shade)
            solid += '\x1b[0;38;2;%d;%d;%d;48;2;%d;%d;%dm%s' % (*self.soft, *shade, second)
            end = '\x1b[0;38;2;%d;%d;%dm\ue0bc' % shade
            middle -= width(second)+1
        rule = ''.join('\x1b[0;38;2;%d;%d;%dm─' % blend(shade, NIGHT, i/max(1, middle)) for i in range(max(0, middle)))
        header = (solid+end+rule+' \x1b[0;38;2;%d;%d;%dm\ue0ba' % tone +
                  '\x1b[0;1;38;2;%d;%d;%d;48;2;%d;%d;%dm%s' % (*INK, *tone, badge)+RESET)
        ctx = self.i.meters[0]
        inside = f' CTX  {ctx[1]:.0f}%  {ctx[2]} ' if ctx[1] is not None else ' CTX  — '
        filled = 0 if ctx[1] is None else round(ctx[1]*w/100)
        alarm = self.level(ctx[1])
        start, stop = (blend(self.a, alarm, .45), alarm) if alarm else (self.a, self.b)
        track = blend(shade, NIGHT, .55)
        text = inside.ljust(w)
        bar = []
        for i, char in enumerate(text[:filled]):
            fill = blend(stop, WHITE, .7) if i == filled-1 else blend(start, stop, i/max(1, filled-1))
            bar.append('\x1b[0;1;38;2;%d;%d;%d;48;2;%d;%d;%dm%s' % (*INK, *fill, char))
        bar.append('\x1b[0;1;38;2;%d;%d;%d;48;2;%d;%d;%dm%s' % (*self.soft, *track, text[filled:w]))
        engine = fit_groups([self.engine(), self.speed(), self.fast()], w-spans_width(self.mode())-2, self.gap)
        quotas = self.quotas(w, 14, '━')
        return [header,
                self.paint.row(self.place(w-1), (), w),
                self.paint.row(engine, self.mode(), w),
                ''.join(bar)+RESET,
                self.paint.row(quotas, self.quote(w-spans_width(quotas)-2), w)]


def render(style, info, total):
    return getattr(Signature(info), style)(total)
