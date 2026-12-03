#!/usr/bin/env python3
"""Self-test: lossless round trip through the LJ92 encoder and DNG writer.

Builds synthetic 16-bit Bayer data (smooth gradients, noise, hard edges,
clipped and zero pixels, odd sizes), writes it as a DNG with hblad2dng's
writer, decodes it with LibRaw and checks every pixel matches. No camera
files needed.

Run:  .venv/bin/python tests/test_roundtrip.py
"""
import importlib.util, os, sys, tempfile
import numpy as np
import rawpy

HERE = os.path.dirname(os.path.realpath(__file__))
spec = importlib.util.spec_from_file_location("h", os.path.join(HERE, "..", "hblad2dng.py"))
h = importlib.util.module_from_spec(spec)
spec.loader.exec_module(h)


def synthetic(hh, ww, seed):
    rng = np.random.default_rng(seed)
    y, x = np.mgrid[0:hh, 0:ww]
    img = 256 + (x / ww * 30000 + y / hh * 20000)                      # gradients
    img = img + rng.normal(0, 60, img.shape)                           # noise
    img[hh // 3: hh // 3 + 40, :] = 65535                              # clipped band
    img[:, ww // 2: ww // 2 + 3] = 0                                   # hard zero edge
    img[rng.random(img.shape) < 1e-3] = 65535                          # hot pixels
    img[::2, ::2] *= 1.8                                               # Bayer-like channel imbalance
    return np.clip(img, 0, 65535).astype(np.uint16)


def write(img, path):
    hh, ww = img.shape
    ty, tx = -(-hh // h.TILE), -(-ww // h.TILE)
    pad = np.pad(img, ((0, ty * h.TILE - hh), (0, tx * h.TILE - ww)), mode="edge")
    tiles = [h.lj92_tile(pad[r * h.TILE:(r + 1) * h.TILE, c * h.TILE:(c + 1) * h.TILE])
             for r in range(ty) for c in range(tx)]
    ifd0, raw = h.IFD(), h.IFD()
    ifd0.set(254, h.LONG, 1); ifd0.set(256, h.LONG, 8); ifd0.set(257, h.LONG, 8)
    ifd0.set(258, h.SHORT, [8, 8, 8]); ifd0.set(259, h.SHORT, 1); ifd0.set(262, h.SHORT, 2)
    ifd0.set(271, h.ASCII, "Test"); ifd0.set(272, h.ASCII, "Synthetic")
    ifd0.set(277, h.SHORT, 3); ifd0.set(278, h.LONG, 8); ifd0.set(279, h.LONG, 192); ifd0.set(284, h.SHORT, 1)
    ifd0.set(50706, h.BYTE, [1, 4, 0, 0]); ifd0.set(50708, h.ASCII, "Synthetic")
    ifd0.set(50721, h.SRATIONAL, [1, 0, 0, 0, 1, 0, 0, 0, 1]); ifd0.set(50728, h.RATIONAL, [1, 1, 1])
    raw.set(254, h.LONG, 0); raw.set(256, h.LONG, ww); raw.set(257, h.LONG, hh)
    raw.set(258, h.SHORT, 16); raw.set(259, h.SHORT, 7); raw.set(262, h.SHORT, 32803)
    raw.set(277, h.SHORT, 1); raw.set(284, h.SHORT, 1)
    raw.set(322, h.LONG, h.TILE); raw.set(323, h.LONG, h.TILE)
    raw.set(33421, h.SHORT, [2, 2]); raw.set(33422, h.BYTE, [0, 1, 1, 2])
    raw.set(50714, h.LONG, 0); raw.set(50717, h.LONG, 65535)
    h.write_dng(path, ifd0, raw, bytes(192), tiles)


def main():
    ok = True
    with tempfile.TemporaryDirectory() as d:
        for i, (hh, ww) in enumerate([(256, 256), (600, 1000), (1234, 2346)]):
            img = synthetic(hh, ww, i)
            p = os.path.join(d, f"t{i}.dng")
            write(img, p)
            back = rawpy.imread(p).raw_image
            same = back.shape == img.shape and np.array_equal(back, img)
            ok &= same
            print(f"{hh}x{ww}: {'ok' if same else 'MISMATCH'}  ({os.path.getsize(p) / img.size:.2f} bytes/pixel)")
    print("PASS" if ok else "FAIL")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
