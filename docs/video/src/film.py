"""A README film from real app screenshots: every frame a pure function of t (camera moves over the screenshots,
captions, accent marks), rendered with Pillow and encoded with ffmpeg. One spec (a Python dict in <film>.py) drives
the picture and writes timeline.json for the video-director checks, so the two cannot drift.

    python3 film.py <film spec .py> <out dir> [--draft]      (--draft: 960x540, every 3rd frame)
"""
import importlib.util
import json
import math
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

W, H, FPS = 1920, 1080, 30
FONTS = Path(__file__).resolve().parents[3] / 'app' / 'lynx_recorder' / 'assets' / 'fonts'
BG = (14, 12, 20)  # a violet-tinted black, not #000
INK, INK2 = (246, 244, 250), (190, 186, 200)
ACCENT = (198, 170, 255)  # the apps' violet: the one accent, for "this is where to look"


def font(name, px):
    return ImageFont.truetype(str(FONTS / name), px)


def ease_io(x):  # moves between states
    x = min(max(x, 0.0), 1.0)
    return 4 * x ** 3 if x < 0.5 else 1 - (-2 * x + 2) ** 3 / 2


def ease_out(x):  # arrivals
    x = min(max(x, 0.0), 1.0)
    return 1 - (1 - x) ** 4


def lerp(a, b, u):
    return a + (b - a) * u


class Source:
    """A still (one PNG) or a frame sequence (a folder of PNGs at FPS, optionally cropped)."""
    cache = {}

    def __init__(self, path, crop=None):
        self.path, self.crop = Path(path), crop

    def frame(self, t_rel):
        if self.path.is_dir():
            files = sorted(self.path.glob('*.png'))
            f = files[min(int(t_rel * FPS), len(files) - 1)]
        else:
            f = self.path
        key = (str(f), self.crop)
        if key not in Source.cache:
            im = Image.open(f).convert('RGB')
            if self.crop:
                im = im.crop(self.crop)
            if len(Source.cache) > 8:
                Source.cache.pop(next(iter(Source.cache)))
            Source.cache[key] = im
        return Source.cache[key]


def camera(keys, t_rel, img):
    """(cx, cy, zoom) at t_rel from keys [(t, cx, cy, zoom)] in source pixels; zoom 1 = the whole image fits the
    frame's height. Between keys: ease in-out (a move between states)."""
    if not keys:
        return img.width / 2, img.height / 2, 1.0
    if t_rel <= keys[0][0]:
        return keys[0][1:]
    for a, b in zip(keys, keys[1:]):
        if t_rel <= b[0]:
            u = ease_io((t_rel - a[0]) / max(b[0] - a[0], 1e-6))
            return tuple(lerp(p, q, u) for p, q in zip(a[1:], b[1:]))
    return keys[-1][1:]


def place(img, cx, cy, zoom, w, h, cover=False):
    """The frame: the source scaled by `zoom` (relative to fitting its height, or covering the frame), centred on
    (cx, cy), the rest BG."""
    base = max(w / img.width, h / img.height) if cover else h / img.height
    s = base * zoom
    # source rectangle that maps onto the frame
    a = 1 / s
    c = cx - (w / 2) * a
    f = cy - (h / 2) * a
    out = img.transform((w, h), Image.AFFINE, (a, 0, c, 0, a, f), resample=Image.BICUBIC, fillcolor=BG)
    return out, (s, c, f)


def to_frame(box, m):
    """A source-pixel box [x, y, w, h] in frame pixels, through placement m = (s, c, f)."""
    s, c, f = m
    x, y, w, h = box
    return ((x - c) * s, (y - f) * s, w * s, h * s)


def draw_mark(d, rect, prog, scale):
    """The accent outline drawing on around a region (prog 0..1: the perimeter traced so far)."""
    x, y, w, h = rect
    pad = 10 * scale
    x, y, w, h = x - pad, y - pad, w + 2 * pad, h + 2 * pad
    per = 2 * (w + h)
    run = per * ease_out(prog)
    pts = [(x, y), (x + w, y), (x + w, y + h), (x, y + h), (x, y)]
    lw = max(2, int(4 * scale))
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        seg = math.hypot(x1 - x0, y1 - y0)
        if run <= 0:
            break
        u = min(1.0, run / seg)
        d.line([(x0, y0), (x0 + (x1 - x0) * u, y0 + (y1 - y0) * u)], fill=ACCENT, width=lw)
        run -= seg


def text_block(img, lines, x, y, scale, alpha=1.0, rise=0.0):
    """Lines [(text, font name, px, colour)] stacked from (x, y); returns the box [x, y, w, h] of the block."""
    d = ImageDraw.Draw(img, 'RGBA')
    yy = y + rise * scale
    x0, y0, x1 = x, None, x
    for text, fname, px, col in lines:
        f = font(fname, int(px * scale))
        bb = d.textbbox((x, yy), text, font=f)
        if y0 is None:
            y0 = bb[1]
        d.text((x, yy), text, font=f, fill=col + (int(255 * alpha),))
        x1 = max(x1, bb[2])
        yy = bb[3] + int(px * 0.32 * scale)
    return [x0, y0, x1 - x0, yy - y0]


def band(img, top, scale, alpha=0.9):
    """The caption band: a tinted dark strip under the screen, so captions never sit on points."""
    ov = Image.new('RGBA', img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    d.rectangle([0, top, img.width, img.height], fill=BG + (int(255 * alpha),))
    img.alpha_composite(ov) if img.mode == 'RGBA' else img.paste(Image.alpha_composite(img.convert('RGBA'), ov).convert('RGB'))


def render_frame(spec, t, w, h):
    scale = w / W
    shot = next((s for s in spec['shots'] if s['from'] <= t < s['to']), spec['shots'][-1])
    tr = t - shot['from']
    src = Source(shot['src'], shot.get('crop'))
    img = src.frame(1e9 if shot.get('src_last') else shot.get('still', tr))
    cx, cy, z = camera(shot.get('cam', []), tr, img)
    frame, m = place(img, cx, cy, z, w, h, cover=shot.get('cover', False))
    if shot.get('dim'):  # a dimming ramp (end cards): (t0, t1, amount)
        t0, t1, amt = shot['dim']
        a = ease_io((tr - t0) / max(t1 - t0, 1e-6)) * amt
        if a > 0:
            frame = Image.blend(frame, Image.new('RGB', frame.size, BG), a)
    d = ImageDraw.Draw(frame, 'RGBA')
    for mk in shot.get('marks', []):  # accent outlines on the part to look at
        if mk['from'] <= tr <= mk.get('to', 1e9):
            draw_mark(d, to_frame(mk['box'], m), (tr - mk['from']) / 0.45, scale)
    for ul in shot.get('underline', []):  # the tab underline sliding to the next tab (the journey's constant)
        if ul['from'] <= tr <= ul['to']:
            u = ease_io((tr - ul['from']) / (ul['to'] - ul['from']))
            x0 = lerp(ul['a'][0], ul['b'][0], u)
            x1 = lerp(ul['a'][1], ul['b'][1], u)
            fx0, fy, fw, _ = to_frame([x0, ul['y'], x1 - x0, 1], m)
            d.rectangle([fx0, fy, fx0 + fw, fy + max(3, 4 * scale)], fill=ACCENT)
    if shot.get('gradient'):  # type over footage: near-solid dark behind the text, fading out to the right
        import numpy as np
        x = np.linspace(0, 1, w)
        a = shot['gradient'] * np.clip(1 - (x - 0.42) / 0.36, 0, 1) ** 1.5
        g = Image.fromarray((np.tile(a, (h, 1)) * 255).astype('uint8'), 'L')
        frame = Image.composite(Image.new('RGB', frame.size, BG), frame, g)
    for c in spec.get('captions', []):
        if c['from'] - 0.35 <= t < c['to'] + 0.2 and shot['from'] <= c['from'] < shot['to']:
            if c.get('band', True):
                band(frame, int(h - 170 * scale), scale)
            a_in = ease_out((t - (c['from'] - 0.35)) / 0.35)
            a_out = 1 - ease_io((t - c['to']) / 0.2) if t > c['to'] else 1.0
            lines = [(c['text'], 'Geist-SemiBold.ttf', c.get('px', 52), INK)]
            if c.get('sub'):
                lines.append((c['sub'], 'GeistMono-Regular.ttf', c.get('sub_px', 30), INK2))
            text_block(frame, lines, int(96 * scale), int(h - (138 if c.get('sub') else 118) * scale), scale,
                       alpha=a_in * a_out, rise=12 * (1 - a_in))
    for tx in spec.get('overlays', []):  # hook and end-card type
        if tx['from'] - 0.4 <= t < tx['to']:
            a = ease_out((t - (tx['from'] - 0.4)) / 0.4) if t < tx['from'] else 1.0
            if tx.get('fade_out') and t > tx['to'] - tx['fade_out']:
                a = 1 - ease_io((t - (tx['to'] - tx['fade_out'])) / tx['fade_out'])
            text_block(frame, [(s_, f_, p_, INK if k == 0 or not tx.get('muted_after') else INK2)
                               for k, (s_, f_, p_) in enumerate(tx['lines'])],
                       int(tx['x'] * scale), int(tx['y'] * scale), scale, alpha=a, rise=10 * (1 - a))
    return frame


def line_boxes(lines, x, y, scale=1.0):
    """The frame-pixel box of each line exactly as text_block lays them out (for the size and contrast checks)."""
    d = ImageDraw.Draw(Image.new('RGB', (W, H)))
    yy, out = y, []
    for text, fname, px, *_ in lines:
        f = font(fname, int(px * scale))
        bb = d.textbbox((x, yy), text, font=f)
        out.append([bb[0], bb[1], bb[2] - bb[0], bb[3] - bb[1]])
        yy = bb[3] + int(px * 0.32 * scale)
    return out


def write_timeline(spec, out):
    """timeline.json for check_timeline.py / qa_video.py, from the same spec."""
    scenes = [{'id': s['id'], 'start': s['from'], 'end': s['to'], 'beats': s.get('beats', {}),
               'reads': s.get('reads', []), 'transitionOut': s.get('transitionOut', {})} for s in spec['shots']]
    texts = []
    for c in spec.get('captions', []):
        lines = [(c['text'], 'Geist-SemiBold.ttf', c.get('px', 52))]
        box = line_boxes(lines, 96, H - (138 if c.get('sub') else 118))[0]
        texts.append({'id': c['id'], 'text': c['text'], 'from': c['from'], 'to': c['to'], 'role': c.get('role'),
                      'px': c.get('px', 52), 'box': box})
    for tx in spec.get('overlays', []):
        boxes = line_boxes(tx['lines'], tx['x'], tx['y'])
        for k, (s_, f_, p_) in enumerate(tx['lines']):
            role = tx.get('roles', [None] * len(tx['lines']))[k]
            texts.append({'id': f"{tx['id']}{k}", 'text': s_, 'from': tx['from'], 'to': tx['to'], 'role': role, 'px': p_,
                          'box': boxes[k]})
    tl = {'meta': {'w': W, 'h': H, 'fps': FPS, 'dur': spec['dur'], 'clock': 'reads', 'register': 'editorial',
                   'loop': False, 'grid': 'none', 'hookWaiver': None, 'vo': {'status': None, 'file': None, 'rateWps': None}},
          'objects': spec.get('objects', []), 'scenes': scenes, 'cuts': [s['from'] for s in spec['shots'][1:]],
          'hero': spec['hero'], 'silences': [], 'texts': texts, 'terms': spec.get('terms', []), 'reads': []}
    (out / 'timeline.json').write_text(json.dumps(tl, indent=1))


def main():
    p = importlib.util.spec_from_file_location('film_spec', sys.argv[1])
    mod = importlib.util.module_from_spec(p)
    p.loader.exec_module(mod)
    spec = mod.SPEC
    out = Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    write_timeline(spec, out)
    draft = '--draft' in sys.argv
    if '--stills' in sys.argv:  # look proof: full-size stills at the listed times
        for t in [float(x) for x in sys.argv[sys.argv.index('--stills') + 1].split(',')]:
            render_frame(spec, t, W, H).save(out / f'still_{t:05.1f}.png')
        return
    w, h = (960, 540) if draft else (W, H)
    step = 3 if draft else 1
    frames = out / ('frames_draft' if draft else 'frames')
    frames.mkdir(exist_ok=True)
    for old in frames.glob('*.png'):  # a longer earlier render would otherwise be encoded too
        old.unlink()
    n = int(round(spec['dur'] * FPS))
    for i in range(0, n, step):
        render_frame(spec, i / FPS, w, h).save(frames / f'{i // step:05d}.png')
        if i % 150 == 0:
            print(f'frame {i} / {n}', file=sys.stderr)
    if '--stills' in sys.argv:
        return
    name = spec['name'] + ('_draft' if draft else '')
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-framerate', str(FPS / step), '-i', str(frames / '%05d.png'),
                    '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-crf', '20', '-preset', 'slow', '-r', str(FPS),
                    '-movflags', '+faststart', str(out / f'{name}.mp4')], check=True)
    print(out / f'{name}.mp4')


if __name__ == '__main__':
    main()
