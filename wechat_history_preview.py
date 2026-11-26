"""Crop a single visually bounded picture from a verified WeChat history row."""
from io import BytesIO
from statistics import median_low


def picture_preview(bmp, width, height, body, header_height):
    """Return (PNG bytes, [client x, y, width, height]) only for an isolated panel."""
    from PIL import Image, ImageChops

    left, top, right, bottom = body
    h = header_height
    # Include a gutter on both sides of the image; never examine the avatar
    # column or a different row. Account for small OCR glyph/bubble offsets.
    x0 = max(0, left - round(.85*h))
    y0 = top + 1
    right = min(width, right)
    bottom = min(height-1, bottom - max(2, h//3))
    w, rows = right-x0, bottom-y0
    min_size = max(24, round(2*h))
    if min(w, rows) <= min_size + 4 or w*rows > 1_800_000:
        return None
    stride = 4*width
    offset = 54 + y0*stride + 4*x0
    # frombytes decodes only this row's area. The original, verified capture
    # supplies the source stride; no image from a subsequent frame is used.
    tile = Image.frombytes('RGB', (w, rows), memoryview(bmp)[offset:], 'raw', 'BGRX', stride, 1)
    colors = tile.crop((w-2, 0, w, rows)).getcolors(2*rows)
    count, background = max(colors)
    if count < rows*1.5:
        return None
    bands = ImageChops.difference(tile, Image.new('RGB', tile.size, background)).split()
    difference = ImageChops.lighter(ImageChops.lighter(bands[0], bands[1]), bands[2])
    mask = difference.point(lambda value: 255 if value >= 3 else 0).tobytes()

    # A picture has long, stable sides with densely occupied rows. Ordinary
    # text and isolated icons cannot establish a rectangular picture boundary.
    runs = []
    for y in range(rows):
        line = mask[y*w:(y+1)*w]
        a, b = line.find(b'\xff'), line.rfind(b'\xff') + 1
        if (a < 1 or b >= w-1 or b-a < min_size or abs(a-(left-x0)) > h*1.3
                or line.count(255) < (b-a)*.58):
            continue
        if not runs or y-runs[-1][-1][0] > max(2, round(.25*h)):
            runs.append([])
        runs[-1].append((y, a, b))
    boxes = []
    for run in runs:
        first, last = run[0][0], run[-1][0]
        if last-first+1 < min_size or len(run) < (last-first+1)*.75:
            continue
        a = median_low([r[1] for r in run])
        b = median_low([r[2] for r in run])
        tolerance = max(2, round(h*.22))
        # Rounded corners shift the first/last few rows. A protruding label
        # or adjoining widget shifts the side deeper inside the rectangle.
        interior = [(l,r) for y,l,r in run if first+h*.45 <= y <= last-h*.45]
        stable = sum(abs(l-a) <= tolerance and abs(r-b) <= tolerance for l,r in interior)
        if not interior or stable < len(interior)*.96:
            continue
        # Extend over anti-aliased rounded corners, stopping only when the
        # pixels along both horizontal boundaries return to the list background.
        while first > 0 and 255 in mask[(first-1)*w+a:(first-1)*w+b]:
            first -= 1
        while last < rows-1 and 255 in mask[(last+1)*w+a:(last+1)*w+b]:
            last += 1
        if first < 2 or last >= rows-2 or y0+first-top > h*3.5:
            continue
        if (255 in mask[(first-2)*w+a:(first-2)*w+b] or
                255 in mask[(last+2)*w+a:(last+2)*w+b]):
            continue
        # Require a clean margin to the left and right. Discard a candidate
        # if it is a dense subregion inside a larger card or clipped picture.
        if a < 2 or b+2 > w:
            continue
        side_ink = sum(255 in mask[y*w+a-2:y*w+a] or 255 in mask[y*w+b:y*w+b+2]
                       for y in range(first, last+1))
        if side_ink > max(2, (last-first)*.05):
            continue
        boxes.append((a, first, b, last+1))
    if len(boxes) != 1:
        return None
    a, first, b, end = boxes[0]
    crop = tile.crop((a, first, b, end))
    output = BytesIO()
    crop.save(output, format='PNG', compress_level=3)
    return output.getvalue(), [x0+a, y0+first, b-a, end-first]
