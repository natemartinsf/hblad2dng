# hblad2dng

Convert Hasselblad **3FR** and **FFF** raw files to lossless **DNG** with
colour that matches Hasselblad Phocus, for use in Capture One, Lightroom,
DxO PhotoLab and anything else that reads DNG.

Built for and tested with the **Hasselblad CFV-50c** (the original 2014 V-system
back, Sony 50 MP CMOS), which Capture One and DxO do not support natively. The
converter should handle other Hasselblad 3FR/FFF files that LibRaw can decode;
the bundled colour profiles are specific to the CFV-50c sensor.

## What it does

- **Lossless.** Raw sensor data is decoded with LibRaw and re-encoded as
  lossless JPEG (256x256 tiles, the layout Adobe DNG Converter uses). Every
  DNG is decoded again and compared pixel-for-pixel with the source; a file
  that does not match exactly is deleted and reported as failed. Sources are
  never modified.
- **Factory calibration applied.** Each back stores per-unit red/blue channel
  gains in a `GAIN` block in the 3FR maker notes. Phocus applies them on
  import; hblad2dng reads them from every 3FR and folds them into the as-shot
  white balance (FFF files already contain the scaled data and an
  `AnalogBalance` tag, which is passed through). Nothing to configure.
- **Phocus-matched colour.** A DNG camera profile fitted to Phocus renders
  (forward matrix + 3D look table + tone curve) is embedded in every DNG.
  Median ΔE2000 ≈ 1 against Phocus across the test set.
- **Hot-pixel repair.** Known defects of *your* back (from a map you build
  once, see below) are repaired when they stand out in a frame, plus strictly
  detected transient hot pixels at ISO 1600+. Each repaired photosite gets the
  median of its 8 same-colour neighbours; nothing else is touched, and the
  count is recorded in the DNG.
- **Metadata.** Capture date, ISO, shutter speed, orientation, IPTC/XMP are
  copied; the DNG gets the source file's date. The real camera model is also
  written to the keywords and `XMP-dc:Source`.

## Install (macOS)

    git clone https://github.com/natemartinsf/hblad2dng.git
    cd hblad2dng
    ./install.sh

Needs the Xcode Command Line Tools (`xcode-select --install`), `python3`, and
`exiftool` (installed through Homebrew if missing). The installer builds the
small C encoder, creates a private Python environment (`.venv`, with `rawpy`
and `numpy`), runs a self-test, and links `hblad2dng` into `~/.local/bin`.

Self-test any time: `.venv/bin/python tests/test_roundtrip.py`

## Use

    hblad2dng ~/Photography/Hasselblad              # DNGs next to the sources
    hblad2dng -o ~/Desktop/dng file1.3FR file2.fff
    hblad2dng --overwrite folder                    # redo existing DNGs
    hblad2dng --c1-gfx folder                       # Capture One high-ISO route, see below

Folders are searched recursively; existing DNGs are skipped unless
`--overwrite`. `--no-profile` writes only Hasselblad's colour matrix.

### Hot-pixel map (once per back)

    hblad2dng --build-defect-map ~/Photography      # scans up to 60 files per back

Photosites that read hot in 3 or more frames are saved as that back's defect
map in `~/.config/hblad2dng/defects-<back id>.npy` (the back id is the first
half of the EXIF ImageUniqueID). Use at least 10, ideally 40+ files across
different ISOs. On the CFV-50c we tested, ~1,800 photosites (0.004%) were
permanent hot pixels; no stuck-dark pixels. `--no-hotpixel` disables repair.

How it tells hot pixels from detail: a defective photosite stands far above
all 8 same-colour neighbours *and* the 4 adjacent other-colour photosites show
no matching bump. Real detail always spills into neighbours through lens blur.

### Line (row) noise filter (optional)

    hblad2dng --rowfix folder

At ISO 3200 and above this removes short horizontal streaks of read noise,
per colour channel, before the DNG is written. Each row is compared with the
same-colour rows around it; the difference is smoothed along the row, using
only pixels whose difference looks like noise, so real horizontal edges are
left alone. Lower ISOs are never touched (at ISO 200 scene detail would be
mistaken for streaks). Off by default: on the files we tested the banding is
invisible at 1:1, and Capture One's Enhanced Denoise with `--c1-gfx` showed
no lines either way. Measured in Capture One exports (horizontal / vertical
banding in dark flat areas, 1.0 = none): John ISO 6400 0.98 → 0.94,
Vertical-Tasting ISO 6400 1.26 → 0.94. Use it if a pushed high-ISO shot shows
lines. Needs `scipy`.

The back's own masked (optically black) columns are not used: their row
noise barely correlates with the image's (r ≈ 0.2), which suggests the back
already corrects from them.

**No 3FR/FFF pair is needed.** Either format converts on its own; the
calibration is read from each file.

## Capture One

Two ways to use the DNGs in Capture One (tested with C1 16.x):

**1. Plain DNG (default).** Set *Base Characteristics → Color System: DNG,
Tone Map: DNG Standard*. Capture One applies the embedded Phocus-match
profile in full (matrix, look table and tone curve). Colour matches Phocus to
a median ΔE ≈ 0.6–1 at low ISO.

*Caveat at high ISO:* for cameras it does not know, Capture One's colour noise
reduction is tuned by the ISO tag and, from about ISO 1600 upward, desaturates
dark areas badly (skin at ISO 6400 goes grey). Workarounds: set
*Noise Reduction → Color* to 0 for those shots, or use route 2.

**2. GFX 50S identity + ICC (`--c1-gfx`).** The Fujifilm GFX 50S uses the
same Sony 50 MP sensor, and Capture One supports it. With `--c1-gfx` the DNG
says *FUJIFILM GFX 50S*, so Capture One uses its tuned GFX noise model: at ISO
6400 colour noise reduction works properly (cleaner than Phocus in our tests)
without greying shadows. Capture One then ignores the embedded DNG profile, so
install the bundled ICC profile:

1. Copy `profiles/FujifilmGFX50S-Hasselblad CFV-50c Phocus v2.icc` into
   **`/Library/ColorSync/Profiles`** (the system folder; current Capture One
   versions do not see `~/Library/ColorSync/Profiles`). Restart Capture One.
2. *Base Characteristics → ICC Profile:* **FujifilmGFX50S-Hasselblad CFV-50c
   Phocus v2**, *Curve:* **Linear Response** (the profile contains the Phocus
   tone curve).

Trade-off: Capture One shows the camera as a GFX 50S. The real model is in the
keywords (filterable) and `XMP-dc:Source`. Other apps still get the embedded
DNG profile.

## Things we learned about these files

- **3FR vs FFF.** FFF is what Phocus writes on import: the same raw data,
  recompressed, with Phocus edits embedded and red/blue multiplied by the
  back's factory gains (and ~0.01% hot/dead pixels repaired). Phocus 4 can
  also edit 3FRs directly, and renders them noticeably darker and less
  saturated than the FFF of the same shot; the bundled profile matches the
  FFF rendering.
- **The GAIN block** (maker-note tag 0x0019 in 3FR) begins with `GAIN`, holds
  the sensor dimensions, margins, firmware version, a factory date, and the
  channel gains as 2.14 fixed point at byte offset 82 (R, G, B). The rest
  (~3 MB) is not decoded here.
- **White level changes with ISO.** At ISO 6400 the back records white at
  32767 instead of 65535. This is a scale, not lost dynamic range (we measured
  ~9 stops at ISO 6400 vs ~11.7 at ISO 400, the normal cost of gain).
- **"Hasselblad colour" is a profile.** Phocus uses one profile per model;
  per-unit differences are handled by the factory gains above. The bundled
  profile should therefore suit any CFV-50c, though it was fitted on one
  back.

## Profiles

| File | For | Notes |
|---|---|---|
| `profiles/CFV-50c_PhocusMatch.json` | embedded in every DNG (Lightroom, ACR, C1 "DNG" colour system) | fitted to Phocus 4.2.3 FFF renders, 11 images, ΔE2000 median ≈ 1 |
| `profiles/FujifilmGFX50S-Hasselblad CFV-50c Phocus v2.icc` | Capture One with `--c1-gfx` | fitted end-to-end to Capture One's GFX camera values, 13 images incl. ISO 3200/6400 |

Tools to fit your own profiles (from your raws plus Phocus TIFF exports) will
be added to `tools/`.

## Status / roadmap

- [x] Lossless 3FR/FFF → DNG with verification
- [x] Factory channel calibration
- [x] Phocus-matched DNG profile and Capture One ICC
- [x] Hot-pixel repair (per-back defect map + per-image detection)
- [x] Line-noise filter for ISO ≥ 3200 (`--rowfix`, opt-in)
- [ ] Profile-fitting tools

## Credits

Raw decoding by [LibRaw](https://www.libraw.org/) via
[rawpy](https://github.com/letmaik/rawpy); metadata by
[ExifTool](https://exiftool.org/). Lossless JPEG encoder written for this
project (`lj92enc.c`). Not affiliated with Hasselblad, Capture One, Fujifilm,
Adobe or DxO.

MIT licensed.
