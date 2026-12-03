#!/usr/bin/env python3
"""hblad2dng: convert Hasselblad 3FR / FFF raw files to DNG.

Raw Bayer data is decoded with LibRaw (rawpy) and re-encoded losslessly as
LJ92 (lossless JPEG) 256x256 tiles, the layout Adobe DNG Converter uses.
The camera's 8-bit preview goes in IFD0; the raw image in a SubIFD.
EXIF/XMP/IPTC are copied with exiftool and the file date matches the source.

Every DNG is decoded back and compared to the source raw data; a file that
does not match exactly is deleted and reported as failed.

Usage: hblad2dng [-o OUTDIR] [--overwrite] [--c1-gfx] FILE_OR_FOLDER [...]
  Folders are searched recursively for .3fr / .fff files. Without -o, each
  DNG is written next to its source. See README.md for the options.
"""
import argparse, ctypes, json, os, struct, subprocess, sys
import numpy as np
import rawpy

VERSION = "0.5"
TILE = 256

# ---------------------------------------------------------------- LJ92 encoder
def _load_lib():
    here = os.path.dirname(os.path.realpath(__file__))
    for name in ("liblj92enc.dylib", "liblj92enc.so"):
        for d in (here, os.path.join(here, "lj")):
            if os.path.exists(os.path.join(d, name)):
                return ctypes.CDLL(os.path.join(d, name))
    sys.exit("liblj92enc library not found next to hblad2dng.py; run install.sh")

_lib = _load_lib()
_lib.lj92_encode_tile.restype = ctypes.c_int
_lib.lj92_encode_tile.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                  ctypes.c_void_p, ctypes.c_int]

def lj92_tile(t):
    t = np.ascontiguousarray(t, dtype=np.uint16)
    h, w = t.shape
    cap = w * h * 4 + 1024
    buf = ctypes.create_string_buffer(cap)
    n = _lib.lj92_encode_tile(t.ctypes.data, w, h, w, buf, cap)
    if n < 0:
        raise RuntimeError("LJ92 encode failed (%d)" % n)
    return buf.raw[:n]

# ---------------------------------------------------------------- TIFF writer
BYTE, ASCII, SHORT, LONG, RATIONAL, UNDEF, SRATIONAL, FLOAT = 1, 2, 3, 4, 5, 7, 10, 11
_SIZE = {BYTE: 1, ASCII: 1, SHORT: 2, LONG: 4, RATIONAL: 8, UNDEF: 1, SRATIONAL: 8, FLOAT: 4}

def _pack(typ, vals):
    if typ == ASCII:
        return vals.encode("ascii", "replace") + b"\0"
    if typ in (BYTE, UNDEF):
        return bytes(vals)
    if typ == SHORT:
        return struct.pack("<%dH" % len(vals), *vals)
    if typ == LONG:
        return struct.pack("<%dI" % len(vals), *vals)
    if typ == FLOAT:
        return struct.pack("<%df" % len(vals), *vals)
    den = 1000000
    flat = []
    for v in vals:
        flat += [int(round(v * den)), den]
    return struct.pack(("<%di" if typ == SRATIONAL else "<%dI") % len(flat), *flat)

def _count(typ, vals):
    return len(vals) + 1 if typ == ASCII else len(vals)

class IFD:
    def __init__(self):
        self.tags = {}
    def set(self, tag, typ, vals):
        if isinstance(vals, (int, float)):
            vals = [vals]
        self.tags[tag] = (typ, vals)
    def size(self):
        n, extra = len(self.tags), 0
        for typ, vals in self.tags.values():
            b = _count(typ, vals) * _SIZE[typ]
            if b > 4:
                extra += b + (b & 1)
        return 2 + 12 * n + 4 + extra
    def emit(self, start):
        tags = sorted(self.tags.items())
        data_off = start + 2 + 12 * len(tags) + 4
        head, data = bytearray(struct.pack("<H", len(tags))), bytearray()
        for tag, (typ, vals) in tags:
            payload, cnt = _pack(typ, vals), _count(typ, vals)
            if len(payload) <= 4:
                head += struct.pack("<HHI", tag, typ, cnt) + payload.ljust(4, b"\0")
            else:
                head += struct.pack("<HHII", tag, typ, cnt, data_off + len(data))
                data += payload
                if len(data) & 1:
                    data += b"\0"
        head += struct.pack("<I", 0)
        return bytes(head + data)

def write_dng(path, ifd0, raw_ifd, preview_bytes, tiles):
    """Layout: header | IFD0 | raw IFD | preview strip | raw tiles."""
    # Placeholders so sizes are final before offsets are known.
    ifd0.set(330, LONG, [0]); ifd0.set(273, LONG, [0])
    raw_ifd.set(324, LONG, [0] * len(tiles))
    raw_ifd.set(325, LONG, [len(t) for t in tiles])
    off_ifd0 = 8
    off_raw = off_ifd0 + ifd0.size()
    off_prev = off_raw + raw_ifd.size()
    off_tiles = off_prev + len(preview_bytes)
    offs, pos = [], off_tiles
    for t in tiles:
        offs.append(pos); pos += len(t)
    ifd0.set(330, LONG, [off_raw])
    ifd0.set(273, LONG, [off_prev])
    raw_ifd.set(324, LONG, offs)
    out = bytearray(b"II*\0" + struct.pack("<I", off_ifd0))
    out += ifd0.emit(off_ifd0)
    assert len(out) == off_raw
    out += raw_ifd.emit(off_raw)
    assert len(out) == off_prev
    out += preview_bytes
    with open(path, "wb") as f:
        f.write(out)
        for t in tiles:
            f.write(t)

# ---------------------------------------------------------------- conversion
def exif_json(path):
    out = subprocess.run(["exiftool", "-j", "-n", "-G1", "-IFD0:all", path],
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out)[0]

def gain_block_balance(src, raw_shape):
    """Per-unit R/G/B channel gains from the 3FR maker-note GAIN block.

    Phocus multiplies the raw data by these on import (and records them as
    AnalogBalance in the FFF); the as-shot white balance assumes them.
    Header layout (little-endian): 'GAIN', ..., u16 width @44, height @46,
    channel gains as u16 2.14 fixed point @82 (R), @84 (G), @86 (B).
    Returns [r, g, b] or None.
    """
    blob = subprocess.run(["exiftool", "-b", "-U", "-MakerNotes:Unknown_0x0019", src],
                          capture_output=True, check=True).stdout
    if len(blob) < 88 or blob[:4] != b"GAIN":
        return None
    w, h = struct.unpack_from("<HH", blob, 44)
    if (h, w) != tuple(raw_shape):
        return None
    gains = [v / 16384.0 for v in struct.unpack_from("<3H", blob, 82)]
    if not all(0.8 < g < 1.25 for g in gains):
        return None
    return gains

def floats(s):
    return [float(x) for x in str(s).split()]

def read_preview(src, meta):
    """(width, height, rgb8 bytes) of the camera's uncompressed IFD0 preview, or None."""
    try:
        w, h = int(meta["IFD0:ImageWidth"]), int(meta["IFD0:ImageHeight"])
        off, n = int(meta["IFD0:StripOffsets"]), int(meta["IFD0:StripByteCounts"])
        if n != w * h * 3 or int(meta.get("IFD0:Compression", 1)) != 1:
            return None
        with open(src, "rb") as f:
            f.seek(off)
            data = f.read(n)
        return (w, h, data) if len(data) == n else None
    except (KeyError, ValueError):
        return None

def load_profile(path):
    """Camera profile JSON (ForwardMatrix1, HueSatMap, ToneCurve) to embed in each DNG."""
    with open(path) as f:
        p = json.load(f)
    assert len(p["ForwardMatrix1"]) == 9
    for dims, data in (("HueSatMapDims", "HueSatMapData1"), ("LookTableDims", "LookTableData")):
        if dims in p:
            h, sdiv, v = p[dims]
            assert len(p[data]) == h * sdiv * v * 3, data
    assert len(p["ToneCurve"]) % 2 == 0
    return p

def add_profile(ifd0, p):
    ifd0.set(50936, ASCII, p["name"][:63])                        # ProfileName
    ifd0.set(50964, SRATIONAL, p["ForwardMatrix1"])               # ForwardMatrix1
    if "HueSatMapDims" in p:
        ifd0.set(50937, LONG, p["HueSatMapDims"])                 # ProfileHueSatMapDims
        ifd0.set(50938, FLOAT, p["HueSatMapData1"])               # ProfileHueSatMapData1
    if "LookTableDims" in p:
        ifd0.set(50981, LONG, p["LookTableDims"])                 # ProfileLookTableDims
        ifd0.set(50982, FLOAT, p["LookTableData"])                # ProfileLookTableData
        ifd0.set(51108, LONG, 0)                                  # ProfileLookTableEncoding: linear
    ifd0.set(50940, FLOAT, p["ToneCurve"])                        # ProfileToneCurve
    ifd0.set(50941, LONG, 3)                                      # ProfileEmbedPolicy: no restrictions
    ifd0.set(50730, SRATIONAL, [p.get("BaselineExposure", 0.0)])  # BaselineExposure
    ifd0.set(51110, LONG, 1)                                      # DefaultBlackRender: none

PROFILE = None
SUFFIX = ""
C1_GFX = False    # write a Fujifilm GFX 50S identity so Capture One uses its GFX noise model

def convert(src, outdir):
    meta = exif_json(src)
    raw = rawpy.imread(src)
    img = raw.raw_image.copy()
    h, w = img.shape
    s = raw.sizes

    # LibRaw colour indices 0=R 1=G 2=B 3=G2  ->  DNG CFA codes 0=R 1=G 2=B
    cfa = [{0: 0, 1: 1, 2: 2, 3: 1}[int(c)] for c in raw.raw_pattern.flatten()]

    cm = floats(meta["IFD0:ColorMatrix1"]) if "IFD0:ColorMatrix1" in meta else \
         np.array(raw.rgb_xyz_matrix)[:3].flatten().tolist()
    if "IFD0:AsShotNeutral" in meta:
        neutral = floats(meta["IFD0:AsShotNeutral"])
    else:
        wb = np.array(raw.camera_whitebalance[:3])
        neutral = (wb[1] / wb).tolist()

    # Per-unit channel calibration (see gain_block_balance).
    #  FFF: data already scaled by Phocus -> declare it via the DNG AnalogBalance tag.
    #  3FR: data unscaled -> express the as-shot neutral in unscaled raw space.
    analog_balance = None
    if "IFD0:AnalogBalance" in meta:
        analog_balance = floats(meta["IFD0:AnalogBalance"])
    else:
        gains = gain_block_balance(src, img.shape)
        if gains:
            neutral = [n / g for n, g in zip(neutral, gains)]

    model = str(meta.get("IFD0:Model", "Hasselblad CFV-50c"))
    orient = int(meta.get("IFD0:Orientation", 1))

    black, white = int(raw.black_level_per_channel[0]), int(raw.white_level)
    top, left = s.top_margin, s.left_margin
    ty, tx = -(-h // TILE), -(-w // TILE)
    pad = np.pad(img, ((0, ty * TILE - h), (0, tx * TILE - w)), mode="edge")
    tiles = [lj92_tile(pad[r*TILE:(r+1)*TILE, c*TILE:(c+1)*TILE])
             for r in range(ty) for c in range(tx)]

    prev = read_preview(src, meta) or (64, 48, bytes(64 * 48 * 3))
    pw, ph, pbytes = prev

    ifd0 = IFD()
    ifd0.set(254, LONG, 1)                             # NewSubfileType: reduced-res preview
    ifd0.set(256, LONG, pw); ifd0.set(257, LONG, ph)
    ifd0.set(258, SHORT, [8, 8, 8])
    ifd0.set(259, SHORT, 1)
    ifd0.set(262, SHORT, 2)
    make, cam_model, unique = "Hasselblad", model, model
    if C1_GFX:   # same Sony 50 MP sensor; see README "Capture One"
        make, cam_model, unique = "FUJIFILM", "GFX 50S", "Fujifilm GFX 50S"
    ifd0.set(271, ASCII, make)
    ifd0.set(272, ASCII, cam_model)
    ifd0.set(274, SHORT, orient)
    ifd0.set(277, SHORT, 3)
    ifd0.set(278, LONG, ph)
    ifd0.set(279, LONG, len(pbytes))
    ifd0.set(284, SHORT, 1)
    ifd0.set(305, ASCII, "hblad2dng " + VERSION)
    ifd0.set(50706, BYTE, [1, 4, 0, 0])                # DNGVersion
    ifd0.set(50707, BYTE, [1, 1, 0, 0])                # DNGBackwardVersion
    ifd0.set(50708, ASCII, unique)                     # UniqueCameraModel
    ifd0.set(50721, SRATIONAL, cm)                     # ColorMatrix1
    if analog_balance:
        ifd0.set(50727, RATIONAL, analog_balance)      # AnalogBalance
    ifd0.set(50728, RATIONAL, neutral)                 # AsShotNeutral
    ifd0.set(50730, SRATIONAL, [0.0])                  # BaselineExposure
    ifd0.set(50778, SHORT, 21)                         # CalibrationIlluminant1 = D65
    if PROFILE:
        add_profile(ifd0, PROFILE)

    rifd = IFD()
    rifd.set(254, LONG, 0)
    rifd.set(256, LONG, w); rifd.set(257, LONG, h)
    rifd.set(258, SHORT, 16)
    rifd.set(259, SHORT, 7)                            # lossless JPEG
    rifd.set(262, SHORT, 32803)                        # CFA
    rifd.set(277, SHORT, 1)
    rifd.set(284, SHORT, 1)
    rifd.set(322, LONG, TILE); rifd.set(323, LONG, TILE)
    rifd.set(33421, SHORT, [2, 2])                     # CFARepeatPatternDim
    rifd.set(33422, BYTE, cfa)                         # CFAPattern
    rifd.set(50710, BYTE, [0, 1, 2])                   # CFAPlaneColor
    rifd.set(50711, SHORT, 1)                          # CFALayout
    rifd.set(50713, SHORT, [1, 1])                     # BlackLevelRepeatDim
    rifd.set(50714, LONG, black)
    rifd.set(50717, LONG, white)
    # Sensor margins sit outside ActiveArea, so every reader crops them.
    rifd.set(50829, LONG, [top, left, top + s.height, left + s.width])          # ActiveArea
    rifd.set(50719, LONG, [0, 0])                          # DefaultCropOrigin
    rifd.set(50720, LONG, [s.width, s.height])             # DefaultCropSize

    base = os.path.splitext(os.path.basename(src))[0]
    out = os.path.join(outdir, base + SUFFIX + ".dng")
    write_dng(out, ifd0, rifd, pbytes, tiles)

    subprocess.run(["exiftool", "-q", "-q", "-overwrite_original", "-tagsFromFile", src,
                    "-EXIF:DateTimeOriginal", "-EXIF:CreateDate<EXIF:DateTimeOriginal",
                    "-IFD0:ModifyDate", "-EXIF:ISO", "-EXIF:ExposureTime",
                    "-EXIF:ImageUniqueID", "-XMP-dc:all", "-XMP-iptcCore:all",
                    "-XMP-photoshop:all", "-IPTC:all", out], check=True)
    # Record the real camera where Capture One shows it (keywords) and in XMP.
    subprocess.run(["exiftool", "-q", "-q", "-overwrite_original",
                    "-XMP-dc:Subject-=" + model, "-XMP-dc:Subject+=" + model,
                    "-XMP-dc:Source=" + model + " (converted by hblad2dng " + VERSION + ")", out], check=True)
    st = os.stat(src)
    os.utime(out, (st.st_atime, st.st_mtime))
    return out

def verify(src, dng):
    a = rawpy.imread(src).raw_image_visible
    b = rawpy.imread(dng).raw_image_visible
    return a.shape == b.shape and np.array_equal(a, b)

def find_sources(paths):
    for p in paths:
        if os.path.isdir(p):
            for root, dirs, files in os.walk(p):
                dirs[:] = [d for d in dirs if not d.startswith(".")]
                for f in sorted(files):
                    if f.lower().endswith((".3fr", ".fff")) and not f.startswith("._"):
                        yield os.path.join(root, f)
        else:
            yield p

def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("paths", nargs="+", help="3FR/FFF files or folders")
    ap.add_argument("-o", "--outdir", help="output folder (default: next to each source)")
    ap.add_argument("--overwrite", action="store_true", help="replace existing DNGs")
    ap.add_argument("--profile", help="camera profile JSON to embed (default: profiles/CFV-50c_PhocusMatch.json)")
    ap.add_argument("--no-profile", action="store_true", help="embed no camera profile (Hasselblad colour matrix only)")
    ap.add_argument("--c1-gfx", action="store_true",
                    help="label DNGs as Fujifilm GFX 50S so Capture One applies its GFX noise model; use with the bundled ICC")
    ap.add_argument("--suffix", default="", help="text added to output names, e.g. _gfx")
    a = ap.parse_args()
    global PROFILE, SUFFIX, C1_GFX
    SUFFIX, C1_GFX = a.suffix, a.c1_gfx
    if not a.no_profile:
        here = os.path.dirname(os.path.realpath(__file__))
        PROFILE = load_profile(a.profile or os.path.join(here, "profiles", "CFV-50c_PhocusMatch.json"))
    ok = skipped = bad = 0
    for src in find_sources(a.paths):
        outdir = a.outdir or os.path.dirname(os.path.abspath(src))
        os.makedirs(outdir, exist_ok=True)
        target = os.path.join(outdir, os.path.splitext(os.path.basename(src))[0] + a.suffix + ".dng")
        if os.path.exists(target) and not a.overwrite:
            skipped += 1
            print("skip (exists):", target)
            continue
        try:
            out = convert(src, outdir)
            if not verify(src, out):
                os.remove(out)
                raise RuntimeError("verification failed: decoded DNG differs from source")
            ok += 1
            print("ok:", src, "->", out)
        except Exception as e:
            bad += 1
            print("FAILED:", src, "-", e, file=sys.stderr)
    print("done: %d converted, %d skipped, %d failed" % (ok, skipped, bad))
    sys.exit(1 if bad else 0)

if __name__ == "__main__":
    main()
