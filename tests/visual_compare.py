"""Compare two visual_snapshot.cjs output folders pixel by pixel; writes *-diff.png for any difference.

Usage: python tests/visual_compare.py BEFORE AFTER   → exit 0 when every image is identical.
"""
from pathlib import Path
import sys

from PIL import Image, ImageChops


def main(before, after):
    before, after = Path(before), Path(after)
    changed = 0
    for old in sorted(before.glob('*.png')):
        if old.name.endswith('-diff.png'):
            continue
        new = after / old.name
        if not new.exists():
            print('MISSING', old.name); changed += 1; continue
        a, b = Image.open(old).convert('RGB'), Image.open(new).convert('RGB')
        if a.size != b.size:
            print('SIZE', old.name, a.size, b.size); changed += 1; continue
        diff = ImageChops.difference(a, b)
        box = diff.getbbox()
        if box is None:
            print('same', old.name); continue
        pixels = sum(1 for p in diff.getdata() if p != (0, 0, 0))
        changed += 1
        print('DIFF', old.name, 'pixels', pixels, 'box', box)
        mask = diff.point(lambda v: 255 if v else 0).convert('L')
        overlay = b.copy(); overlay.paste((255, 0, 0), mask=mask)
        overlay.save(after / old.name.replace('.png', '-diff.png'))
    return 0 if changed == 0 else 1


if __name__ == '__main__':
    sys.exit(main(*sys.argv[1:3]))
