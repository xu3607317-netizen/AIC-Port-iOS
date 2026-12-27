#!/usr/bin/env python3
"""Patch a custom app icon into the built unsigned IPA.

Usage:
    python3 scripts/patch-app-icon.py [artifacts/AliceInCradle_v0.30i_iOS_Unsigned.ipa]

The artwork is embedded below as ICON_BLOB_B64:
    base64( zlib( b"<grid_w><grid_h>" + palette(32 * 3 bytes) + indices(grid_w * grid_h bytes) ) )
i.e. a tiny 27x27 pixel-art grid. We NEAREST-upscale it to every PNG size iOS
asks for, drop the loose PNGs into Payload/<App>.app, remove any compiled
Assets.car (it could still hold the old placeholder icon), and rewrite
Info.plist so CFBundleIcons / CFBundleIcons~ipad point at those PNGs.

Only cheap zip operations are used: `zip -d` removes Assets.car and
`zip -r` updates the changed entries; the ~800 MB of untouched game data is
copied without recompression.
"""
import base64
import os
import plistlib
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ICON_BLOB_B64 = (
    "eNp1kktrFEEQx+ex8+rtnu6a2aR7pqdnPoG5iTdvfg4PHsSzIIJnkVw9CL5yEHJSUHKKgqeIgggmIiIKLuIjEAx4kBizbmJ1b8JuDv4PPUX9+l9V3dNa74/Ho9Fob+/Pzq+f+7vfxzsfx9sPD34sHWzf2fo6HH768ndz6ffw1u67m5/frr7Z+LD++v3Wy8Vvzy9url1ef/Fk4/G1Zyt3Vx49fbV8afX2g+V7929cPb945fq5sxdOnTyzcOK0l0kpA88jQnDOcfGcCGYdCkMvJIfCfJhl/AgJEgR+ENjFx+9AOokBgiz0HbFWDDJCxIRai2cNQTbphSFxNredTySQEc9VF1LwIAyFrKcSoZUvpI+D8rabUWPdxCfcD0lt9KxU3jSC4GheKExXFGVhVU4+pkVj6PO61YrSAmifujylfaVaW1U2RgGFkiYptR5I0qRUrcH5OoOxUolVCgV1ATVtV3Ot0zQBsIk+TJFpTVNAmiRx7JDthBsdQl8BrFQxw16UlcDA7qSsbfGopUV5jgMyBiwHDPoULOkYKIibuhcz1o9kkzMsw1ihEUGpWIQoiuO4hyguAKDUusFehcp7iJxkk0X22Koz3PwHqXku62NocIRKwEfk0IyOowGZIbGrNzefE4JBVU1RPEFVVUZelGMk7ANqjKnwNhxA5cyLDuMaL0AD/helm0pWcq74B2bPcto="
)
DEFAULT_IPA = os.path.join(ROOT, "artifacts", "AliceInCradle_v0.30i_iOS_Unsigned.ipa")

# logical name (no scale suffix) -> {scale filename: pixel size}
ICON_FILES = {
    "AppIcon20x20": {
        "AppIcon20x20@2x.png": 40,
        "AppIcon20x20@3x.png": 60,
        "AppIcon20x20~ipad.png": 20,
    },
    "AppIcon29x29": {
        "AppIcon29x29@2x.png": 58,
        "AppIcon29x29@3x.png": 87,
        "AppIcon29x29~ipad.png": 29,
        "AppIcon29x29@2x~ipad.png": 58,
    },
    "AppIcon40x40": {
        "AppIcon40x40@2x.png": 80,
        "AppIcon40x40@3x.png": 120,
        "AppIcon40x40~ipad.png": 40,
        "AppIcon40x40@2x~ipad.png": 80,
    },
    "AppIcon60x60": {
        "AppIcon60x60@2x.png": 120,
        "AppIcon60x60@3x.png": 180,
    },
    "AppIcon76x76": {
        "AppIcon76x76~ipad.png": 76,
        "AppIcon76x76@2x~ipad.png": 152,
    },
    "AppIcon83.5x83.5": {
        "AppIcon83.5x83.5@2x~ipad.png": 167,
    },
}

IPHONE_ICONS = ["AppIcon20x20", "AppIcon29x29", "AppIcon40x40", "AppIcon60x60"]
IPAD_ICONS = ["AppIcon20x20", "AppIcon29x29", "AppIcon40x40", "AppIcon76x76", "AppIcon83.5x83.5"]


def load_grid():
    blob = zlib.decompress(base64.b64decode(ICON_BLOB_B64))
    gw, gh = blob[0], blob[1]
    palette = blob[2:2 + 32 * 3]
    indices = blob[2 + 32 * 3:]
    if len(indices) != gw * gh:
        raise ValueError("bad ICON_BLOB_B64: index count mismatch")
    return gw, gh, palette, indices


def _chunk(tag, data):
    return (struct.pack(">I", len(data)) + tag + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))


def render_png(grid, size):
    """NEAREST-upscale the pixel grid to size x size, return palette PNG bytes."""
    gw, gh, palette, indices = grid
    cols = [x * gw // size for x in range(size)]
    rows = [y * gh // size for y in range(size)]
    raw = bytearray()
    for gy in rows:
        base = gy * gw
        raw += b"\x00" + bytes(indices[base + gx] for gx in cols)
    png = b"\x89PNG\r\n\x1a\n"
    png += _chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 3, 0, 0, 0))
    png += _chunk(b"PLTE", palette)
    png += _chunk(b"IDAT", zlib.compress(bytes(raw), 9))
    png += _chunk(b"IEND", b"")
    return png


def main():
    ipa = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_IPA
    if not os.path.isfile(ipa):
        print(f"::error::IPA not found: {ipa}")
        return 1

    grid = load_grid()
    with zipfile.ZipFile(ipa) as z:
        apps = sorted({n.split("/")[1] for n in z.namelist()
                       if n.startswith("Payload/") and len(n.split("/")) > 2
                       and n.split("/")[1].endswith(".app")})
        if not apps:
            print("::error::No Payload/*.app folder found inside IPA")
            return 1
        app = apps[0]
        app_prefix = f"Payload/{app}/"
        plist_bytes = z.read(app_prefix + "Info.plist")
        has_car = (app_prefix + "Assets.car") in z.namelist()

    work = tempfile.mkdtemp(prefix="appicon_")
    try:
        out_app = os.path.join(work, "Payload", app)
        os.makedirs(out_app, exist_ok=True)
        count = 0
        for files in ICON_FILES.values():
            for name, px in files.items():
                with open(os.path.join(out_app, name), "wb") as f:
                    f.write(render_png(grid, px))
                count += 1

        info = plistlib.loads(plist_bytes)
        info.pop("CFBundleIconName", None)
        info.pop("CFBundleIcons", None)
        info.pop("CFBundleIcons~ipad", None)
        info["CFBundleIcons"] = {
            "CFBundlePrimaryIcon": {"CFBundleIconFiles": list(IPHONE_ICONS)}
        }
        info["CFBundleIcons~ipad"] = {
            "CFBundlePrimaryIcon": {"CFBundleIconFiles": list(IPAD_ICONS)}
        }
        with open(os.path.join(out_app, "Info.plist"), "wb") as f:
            plistlib.dump(info, f, fmt=plistlib.FMT_BINARY)

        if has_car:
            r = subprocess.run(["zip", "-q", "-d", ipa, app_prefix + "Assets.car"])
            if r.returncode != 0:
                print("::error::zip -d Assets.car failed")
                return 1
            print("[+] Removed Assets.car (placeholder icon catalog)")

        r = subprocess.run(["zip", "-q", "-r", ipa, f"Payload/{app}"], cwd=work)
        if r.returncode != 0:
            print("::error::zip -r failed")
            return 1
        print(f"[+] Patched app icon ({count} PNGs) + Info.plist into {ipa}")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
