"""Character avatars (user wish: personified, like the popular virtual characters of these AIs).

Our own original drawings, not anyone's fan art or logo: each member is a small chibi-style character
in its family's colours with a matching hair clip. A member added later gets a character too, built from
its id (stable hair, eyes and clip), so new members just appear with a face.
"""
import hashlib
from xml.sax.saxutils import escape

SKIN, BLUSH, LINE = '#ffe3d3', '#f5a3a0', '#7a4636'

# hair style: long | bob | hood | twin
PRESETS = {
    'claude': {'bg': '#f6dccb', 'hair': '#c2622d', 'shade': '#9e4a1f', 'eye': '#b4651f', 'cloth': '#fff4ec', 'style': 'long', 'clip': 'spark', 'clip_color': '#fff'},
    'gpt': {'bg': '#d9f1e8', 'hair': '#26272b', 'shade': '#121316', 'eye': '#10a37f', 'cloth': '#ffffff', 'style': 'bob', 'clip': 'flower', 'clip_color': '#ffffff'},
    'codex': {'bg': '#dfe4ea', 'hair': '#2c3442', 'shade': '#1b212b', 'eye': '#3ac27f', 'cloth': '#16191f', 'style': 'hood', 'clip': 'prompt', 'clip_color': '#4cc38a'},
    'deepseek': {'bg': '#dde5ff', 'hair': '#4d6bfe', 'shade': '#3350d6', 'eye': '#2f4fe0', 'cloth': '#ffffff', 'style': 'twin', 'clip': 'whale', 'clip_color': '#ffffff'},
}
_HAIRS = [('#c2622d', '#9e4a1f'), ('#26272b', '#121316'), ('#4d6bfe', '#3350d6'), ('#8e5bd6', '#6b3fb0'), ('#e0719a', '#c24f7a'),
          ('#3f9e6e', '#2c7a52'), ('#d4a017', '#a87e0b'), ('#6b4a3a', '#4f3427'), ('#5aa9d6', '#3a85b0')]
_STYLES = ['long', 'bob', 'twin', 'hood']
_CLIPS = ['spark', 'flower', 'star', 'heart']


def character_for(member_id, color=None):
    if member_id in PRESETS:
        return PRESETS[member_id]
    h = hashlib.sha256(member_id.encode('utf-8')).digest()
    hair, shade = _HAIRS[h[0] % len(_HAIRS)]
    return {'bg': _tint(color or hair), 'hair': hair, 'shade': shade, 'eye': shade, 'cloth': '#ffffff',
            'style': _STYLES[h[1] % len(_STYLES)], 'clip': _CLIPS[h[2] % len(_CLIPS)], 'clip_color': '#ffffff'}


def _tint(color, amount=.78):
    color = color.lstrip('#')
    r, g, b = (int(color[i:i + 2], 16) for i in (0, 2, 4))
    return '#%02x%02x%02x' % tuple(round(c + (255 - c) * amount) for c in (r, g, b))


def _clip(kind, color, x, y):
    if kind == 'spark':
        rays = ''.join(f'<rect x="{x - 1.6}" y="{y - 8}" width="3.2" height="16" rx="1.6" fill="{color}" transform="rotate({a} {x} {y})"/>'
                       for a in (0, 45, 90, 135))
        return rays + f'<circle cx="{x}" cy="{y}" r="2.6" fill="#f2a25c"/>'
    if kind == 'flower':
        petals = ''.join(f'<ellipse cx="{x}" cy="{y - 5}" rx="3.2" ry="5" fill="none" stroke="{color}" stroke-width="2" transform="rotate({a} {x} {y})"/>'
                         for a in range(0, 360, 60))
        return petals
    if kind == 'prompt':
        return (f'<rect x="{x - 9}" y="{y - 7}" width="18" height="14" rx="3.5" fill="#0d0d0d"/>'
                f'<path d="M{x - 5} {y - 3} L{x - 1} {y} L{x - 5} {y + 3}" fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round"/>'
                f'<line x1="{x + 1}" y1="{y + 3.5}" x2="{x + 5.5}" y2="{y + 3.5}" stroke="{color}" stroke-width="2" stroke-linecap="round"/>')
    if kind == 'whale':
        return (f'<path d="M{x - 9} {y + 2} C{x - 7} {y - 5} {x + 2} {y - 7} {x + 7} {y - 2} C{x + 9} {y} {x + 10} {y - 2} {x + 11} {y - 5} '
                f'C{x + 12} {y} {x + 10} {y + 3} {x + 7} {y + 4} C{x + 3} {y + 8} {x - 5} {y + 8} {x - 9} {y + 2} Z" fill="{color}"/>'
                f'<circle cx="{x + 3}" cy="{y}" r="1.2" fill="#3350d6"/>')
    if kind == 'star':
        import math
        pts = ' '.join(f'{x + (7 if i % 2 == 0 else 3) * math.sin(i * math.pi / 5):.1f},{y - (7 if i % 2 == 0 else 3) * math.cos(i * math.pi / 5):.1f}'
                       for i in range(10))
        return f'<polygon points="{pts}" fill="{color}" stroke="#f2c14e" stroke-width="1.2"/>'
    return (f'<path d="M{x} {y + 6} C{x - 9} {y} {x - 7} {y - 7} {x} {y - 3} C{x + 7} {y - 7} {x + 9} {y} {x} {y + 6} Z" fill="{color}" '
            f'stroke="#e0719a" stroke-width="1.2"/>')


def svg(member_id, color=None):
    c = character_for(member_id, color)
    hair, shade, style = c['hair'], c['shade'], c['style']
    back = {
        'long': f'<path d="M22 72 C18 30 42 14 64 14 C86 14 110 30 106 72 L112 128 L16 128 Z" fill="{shade}"/>',
        'bob': f'<path d="M26 82 C20 34 42 18 64 18 C86 18 108 34 102 82 C96 88 88 88 84 84 L44 84 C40 88 32 88 26 82 Z" fill="{shade}"/>',
        'twin': (f'<path d="M30 60 C30 30 46 18 64 18 C82 18 98 30 98 60 Z" fill="{shade}"/>'
                 f'<path d="M30 46 C10 52 8 84 18 108 C22 92 26 78 34 66 Z" fill="{hair}"/>'
                 f'<path d="M98 46 C118 52 120 84 110 108 C106 92 102 78 94 66 Z" fill="{hair}"/>'),
        'hood': f'<path d="M18 128 C14 60 30 16 64 16 C98 16 114 60 110 128 Z" fill="{c["cloth"]}"/>',
    }[style]
    body = (f'<path d="M24 128 C26 104 42 95 64 95 C86 95 102 104 104 128 Z" fill="{c["cloth"]}"/>'
            f'<path d="M50 96 L64 108 L78 96" fill="none" stroke="{shade}" stroke-width="2.5" stroke-linejoin="round" opacity=".55"/>')
    if style == 'hood':
        body = f'<path d="M22 128 C24 104 40 94 64 94 C88 94 104 104 106 128 Z" fill="{c["cloth"]}"/>'
    face = (f'<rect x="56" y="80" width="16" height="18" rx="6" fill="{SKIN}"/>'
            f'<ellipse cx="64" cy="64" rx="27" ry="29" fill="{SKIN}"/>')
    bangs = {
        'long': f'<path d="M35 64 C33 36 48 26 64 26 C80 26 95 36 93 64 C88 52 80 45 74 43 C75 50 72 54 67 56 C66 48 60 43 54 43 C51 50 44 57 35 64 Z" fill="{hair}"/>',
        'bob': f'<path d="M34 66 C32 36 48 26 64 26 C80 26 96 36 94 66 C92 56 90 50 86 46 L84 56 C80 50 76 46 72 45 L70 55 C66 48 60 45 55 45 L52 55 C48 50 44 48 42 47 C38 52 36 58 34 66 Z" fill="{hair}"/>',
        'twin': f'<path d="M35 62 C34 36 48 26 64 26 C80 26 94 36 93 62 C86 52 78 46 70 45 C68 50 66 53 62 55 C60 49 55 46 50 46 C45 51 40 56 35 62 Z" fill="{hair}"/>',
        'hood': (f'<path d="M36 64 C34 38 48 30 64 30 C80 30 94 38 92 64 C86 54 78 48 70 47 C68 52 64 55 60 56 C58 50 52 47 47 48 C42 53 39 58 36 64 Z" fill="{hair}"/>'
                 f'<path d="M30 70 C28 38 44 24 64 24 C84 24 100 38 98 70 C96 46 82 32 64 32 C46 32 32 46 30 70 Z" fill="{c["cloth"]}"/>'),
    }[style]
    eyes = ''.join(f'<ellipse cx="{x}" cy="69" rx="5" ry="6.6" fill="{c["eye"]}"/><ellipse cx="{x}" cy="71" rx="3.2" ry="3.6" fill="{shade}" opacity=".55"/>'
                   f'<circle cx="{x + 1.6}" cy="66.3" r="1.9" fill="#fff"/><circle cx="{x - 1.6}" cy="72.4" r=".9" fill="#fff"/>'
                   f'<path d="M{x - 6.5} 61.5 Q{x} 58.5 {x + 6.5} 61.5" fill="none" stroke="{LINE}" stroke-width="1.6" stroke-linecap="round"/>'
                   for x in (53, 75))
    cheeks = f'<ellipse cx="45" cy="79" rx="4.6" ry="2.6" fill="{BLUSH}" opacity=".55"/><ellipse cx="83" cy="79" rx="4.6" ry="2.6" fill="{BLUSH}" opacity=".55"/>'
    mouth = f'<path d="M60 81 Q64 85 68 81" fill="none" stroke="{LINE}" stroke-width="2" stroke-linecap="round"/>'
    clip = _clip(c['clip'], c['clip_color'], 87, 40)
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">'
            f'<defs><clipPath id="r"><circle cx="64" cy="64" r="64"/></clipPath></defs>'
            f'<g clip-path="url(#r)"><rect width="128" height="128" fill="{c["bg"]}"/>'
            # a little closer in, so the face still reads at 26 pixels
            f'<g transform="translate(64 70) scale(1.16) translate(-64 -66)">{back}{body}{face}{bangs}{eyes}{cheeks}{mouth}{clip}</g></g>'
            f'<title>{escape(member_id)}</title></svg>').encode('utf-8')
