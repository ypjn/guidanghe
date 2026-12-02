"""用选定的原图生成各系统图标。

原图放在 打包/assets/归档盒-原图.png。脚本去掉四周白边，
再写出 Mac .icns、Windows .ico（含任务栏用的 24px）、
Linux hicolor，以及右下角托盘用的盒子剪影。

在仓库根目录执行：
  "$ARCHIVEBOX_BUILD_PYTHON" 打包/make_icon.py
需要本机的 iconutil，以及构建环境里的 Pillow、numpy。
"""

from __future__ import annotations

import base64
import io
import os
import struct
import subprocess
import sys
import tempfile

import numpy as np
from PIL import Image

SOURCE_NAME = "归档盒-原图.png"
TRAY_DARK = (24, 24, 27, 255)
TRAY_WHITE = (255, 255, 255, 255)


def _knock_out_margin(image: Image.Image) -> Image.Image:
    """原图四周是纯白，圆角外面也是白。白边改成透明，盒子和浅灰底保留。"""
    image = image.convert("RGBA")
    pixels = np.array(image)
    rgb = pixels[:, :, :3].astype(np.int16)
    whiteness = rgb.min(axis=2)
    alpha = pixels[:, :, 3].astype(np.int16)
    alpha = np.where(whiteness >= 248, 0, alpha)
    band = (whiteness >= 232) & (whiteness < 248)
    feather = ((248 - whiteness) * 255 // 16).astype(np.int16)
    alpha = np.where(band, feather, alpha)
    pixels[:, :, 3] = np.clip(alpha, 0, 255).astype(np.uint8)
    return Image.fromarray(pixels, "RGBA")


def _scaled(master: Image.Image, side: int) -> Image.Image:
    return master.resize((side, side), Image.Resampling.LANCZOS)


def _png_bytes(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _save(image: Image.Image, path: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    image.save(path, format="PNG")


def _write_ico(path: str, images: list[tuple[int, bytes]]) -> None:
    count = len(images)
    header = struct.pack("<HHH", 0, 1, count)
    offset = 6 + 16 * count
    entries = b""
    blobs = b""
    for side, blob in images:
        width = 0 if side >= 256 else side
        height = 0 if side >= 256 else side
        entries += struct.pack("<BBBBHHII", width, height, 0, 0, 1, 32, len(blob), offset)
        offset += len(blob)
        blobs += blob
    with open(path, "wb") as handle:
        handle.write(header + entries + blobs)


def _tray_mask(master: Image.Image) -> Image.Image:
    """托盘不要整张缩小图。只留比浅灰底更暗的盒身和掀开的盖子。"""
    sample = master.resize((256, 256), Image.Resampling.LANCZOS)
    pixels = np.array(sample)
    luminance = pixels[:, :, :3].mean(axis=2)
    visible = pixels[:, :, 3] > 16
    # 浅灰底大约 216，投影大约 195。只留下盒身和盖子，把投影去掉。
    foreground = visible & (luminance < 176)
    mask = np.zeros(luminance.shape, dtype=np.uint8)
    mask[foreground] = 255
    # 补上盖子边缘的小缺口，再收掉一圈毛边。
    mask = _dilate(mask)
    mask = _erode(mask)
    mask = _erode(mask)
    mask = _dilate(mask)
    return Image.fromarray(mask, "L")


def _dilate(mask: np.ndarray) -> np.ndarray:
    padded = np.pad(mask, 1, mode="constant")
    height, width = mask.shape
    out = np.zeros_like(mask)
    for dy in range(3):
        for dx in range(3):
            out = np.maximum(out, padded[dy:dy + height, dx:dx + width])
    return out


def _erode(mask: np.ndarray) -> np.ndarray:
    padded = np.pad(mask, 1, mode="constant")
    height, width = mask.shape
    out = np.full_like(mask, 255)
    for dy in range(3):
        for dx in range(3):
            out = np.minimum(out, padded[dy:dy + height, dx:dx + width])
    return out


def _tray(mask: Image.Image, side: int, color: tuple[int, int, int, int]) -> Image.Image:
    small = mask.resize((side, side), Image.Resampling.LANCZOS)
    alpha = np.array(small)
    image = np.zeros((side, side, 4), dtype=np.uint8)
    image[:, :, 0] = color[0]
    image[:, :, 1] = color[1]
    image[:, :, 2] = color[2]
    image[:, :, 3] = alpha
    return Image.fromarray(image, "RGBA")


def _svg_app(png: bytes) -> str:
    encoded = base64.b64encode(png).decode("ascii")
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">\n'
        f'  <image width="512" height="512" href="data:image/png;base64,{encoded}"/>\n'
        "</svg>\n"
    )


def _svg_symbolic(mask: Image.Image) -> str:
    small = mask.resize((16, 16), Image.Resampling.BOX)
    alpha = np.array(small)
    rects = []
    for y in range(16):
        for x in range(16):
            if alpha[y, x] > 96:
                rects.append(f'<rect x="{x}" y="{y}" width="1" height="1"/>')
    body = "\n  ".join(rects)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="#000000">\n'
        f"  {body}\n"
        "</svg>\n"
    )


def _write_text(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


def _preview(path: str, master: Image.Image, trays: dict[str, Image.Image]) -> None:
    sheet = Image.new("RGBA", (560, 220), (231, 229, 228, 255))
    big = _scaled(master, 180)
    sheet.paste(big, (20, 16), big)
    samples = (
        (220, 24, _scaled(master, 48), None),
        (290, 32, _scaled(master, 32), None),
        (350, 40, _scaled(master, 24), None),
        (410, 48, _scaled(master, 16), None),
        (460, 24, trays["white-32"], (41, 37, 36, 255)),
        (510, 24, trays["dark-32"], (250, 250, 249, 255)),
    )
    for x, y, image, plate in samples:
        if plate is not None:
            pad = Image.new("RGBA", (40, 40), plate)
            sheet.paste(pad, (x - 4, y - 4))
        sheet.paste(image, (x, y), image)
    sheet.convert("RGB").save(path, format="PNG")


def main() -> int:
    root = os.path.dirname(os.path.abspath(__file__))
    repo = os.path.dirname(root)
    assets = os.path.join(root, "assets")
    runtime = os.path.join(repo, "归档盒源码", "icons")
    source = os.path.join(assets, SOURCE_NAME)
    if not os.path.isfile(source):
        print(f"缺少原图：{source}", file=sys.stderr)
        return 1

    master = _knock_out_margin(Image.open(source))
    app_sizes = (16, 20, 24, 32, 40, 48, 64, 128, 256, 512, 1024)
    app_images = {side: _scaled(master, side) for side in app_sizes}
    mask = _tray_mask(master)
    trays = {
        "white-16": _tray(mask, 16, TRAY_WHITE),
        "white-32": _tray(mask, 32, TRAY_WHITE),
        "dark-16": _tray(mask, 16, TRAY_DARK),
        "dark-32": _tray(mask, 32, TRAY_DARK),
    }

    os.makedirs(runtime, exist_ok=True)
    _save(app_images[1024], os.path.join(assets, "归档盒-1024.png"))
    for side, image in app_images.items():
        if side == 1024:
            continue
        _save(image, os.path.join(runtime, f"app-{side}.png"))
        _save(image, os.path.join(assets, "icons", f"app-{side}.png"))
    for name, image in trays.items():
        _save(image, os.path.join(runtime, f"tray-{name}.png"))
        _save(image, os.path.join(assets, "icons", f"tray-{name}.png"))

    ico_sides = (16, 20, 24, 32, 40, 48, 64, 128, 256)
    _write_ico(
        os.path.join(assets, "归档盒.ico"),
        [(side, _png_bytes(app_images[side])) for side in ico_sides])

    linux_root = os.path.join(assets, "linux", "hicolor")
    for side in (16, 24, 32, 48, 64, 128, 256, 512):
        _save(
            app_images[side],
            os.path.join(linux_root, f"{side}x{side}", "apps", "archivebox.png"))
    _write_text(
        os.path.join(linux_root, "scalable", "apps", "archivebox.svg"),
        _svg_app(_png_bytes(app_images[512])))
    _write_text(
        os.path.join(linux_root, "symbolic", "apps", "archivebox-symbolic.svg"),
        _svg_symbolic(mask))

    iconset_names = {
        "icon_16x16.png": 16,
        "icon_16x16@2x.png": 32,
        "icon_32x32.png": 32,
        "icon_32x32@2x.png": 64,
        "icon_128x128.png": 128,
        "icon_128x128@2x.png": 256,
        "icon_256x256.png": 256,
        "icon_256x256@2x.png": 512,
        "icon_512x512.png": 512,
        "icon_512x512@2x.png": 1024,
    }
    icns = os.path.join(assets, "归档盒.icns")
    with tempfile.TemporaryDirectory(prefix="archivebox-icon-") as tmp:
        iconset = os.path.join(tmp, "ArchiveBox.iconset")
        os.makedirs(iconset)
        for name, side in iconset_names.items():
            _save(app_images[side], os.path.join(iconset, name))
        subprocess.check_call(["iconutil", "-c", "icns", iconset, "-o", icns])

    preview = os.path.join(assets, "icon-preview.png")
    _preview(preview, master, trays)
    print(icns)
    print(os.path.join(assets, "归档盒.ico"))
    print(preview)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
