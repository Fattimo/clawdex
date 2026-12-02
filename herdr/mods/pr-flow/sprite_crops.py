"""Resolve pasture assignments to native-size opaque crops; never assign sprites."""
import hashlib
import json
from pathlib import Path
import sys

from PIL import Image


def inside(root, value):
    path = (root / value).resolve()
    path.relative_to(root)
    return path


def pixel_rects(image):
    """Native color quads preserve nearest-neighbor pixels without texture filtering."""
    rects, previous = [], {}
    pixels = image.load()
    for y in range(image.height):
        current = {}
        x = 0
        while x < image.width:
            color = pixels[x, y]
            end = x + 1
            while end < image.width and pixels[end, y] == color:
                end += 1
            if color[3]:
                key = (x, end - x, color)
                rect = previous.get(key)
                if rect is None:
                    rect = [x, y, end - x, 1, "#" + "".join(f"{channel:02x}" for channel in color)]
                    rects.append(rect)
                else:
                    rect[3] += 1
                current[key] = rect
            x = end
        previous = current
    return rects


def load_crops(root, assignments):
    source = inside(root, assignments["folder"])
    cache = metrics = None
    try:
        config = json.loads((root / "mods/task-pasture/settings.json").read_text())
        if inside(root, config["sprites"]) == source:
            cache = inside(root, config["pixel_cache"])
            metrics = json.loads(inside(root, config["metrics"]).read_text())
    except (OSError, ValueError, KeyError, TypeError):
        pass
    result = {}
    for task_id, filename in assignments.get("tasks", {}).items():
        if not isinstance(filename, str) or "/" in filename or "\\" in filename or not filename.lower().endswith(".png"):
            continue
        try:
            original = inside(root, str(source / filename))
            metric = metrics.get(filename) if isinstance(metrics, dict) else None
            cropped_path = inside(root, str(cache / filename)) if cache and metric else None
            if cropped_path:
                try:
                    with Image.open(cropped_path) as cached:
                        width, height = cached.size
                    if (width, height) != (metric["width"], metric["height"]):
                        cropped_path = None
                except (OSError, KeyError, TypeError):
                    cropped_path = None
            if cropped_path is None:
                stat = original.stat()
                token = hashlib.sha256(f"{original}:{stat.st_mtime_ns}:{stat.st_size}".encode()).hexdigest()[:24]
                cropped_path = root / "mods/pr-flow/.sprite-cache" / (token + ".png")
                with Image.open(original) as image:
                    if max(image.size) > 1024:
                        continue
                    image = image.convert("RGBA")
                    box = image.getchannel("A").getbbox()
                    if box is None:
                        continue
                    cropped = image.crop(box)
                    width, height = cropped.size
                    if not cropped_path.is_file():
                        cropped_path.parent.mkdir(parents=True, exist_ok=True)
                        temporary = cropped_path.with_suffix(".tmp.png")
                        cropped.save(temporary)
                        temporary.replace(cropped_path)
            if 0 < width <= 1024 and 0 < height <= 1024:
                with Image.open(cropped_path) as cropped:
                    rects = pixel_rects(cropped.convert("RGBA"))
                result[task_id] = {"path": str(cropped_path.relative_to(root)), "width": width, "height": height, "rects": rects}
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return result


if __name__ == "__main__":
    try:
        print(json.dumps(load_crops(Path(sys.argv[1]).resolve(), json.loads(sys.argv[2]))))
    except (OSError, ValueError, KeyError, TypeError):
        print("{}")
