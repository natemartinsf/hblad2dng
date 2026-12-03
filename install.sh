#!/bin/bash
# hblad2dng installer: builds the LJ92 encoder, sets up a private Python
# environment, and puts an `hblad2dng` command in ~/.local/bin.
set -euo pipefail
cd "$(dirname "$0")"
HERE="$(pwd)"

echo "== Checking tools"
if [[ "$(uname)" == "Darwin" ]]; then
  if ! xcode-select -p >/dev/null 2>&1; then
    echo "Xcode Command Line Tools are needed. Run:  xcode-select --install"; exit 1
  fi
  CC=clang; LIB=liblj92enc.dylib; LDFLAGS=-dynamiclib
else
  CC=${CC:-gcc}; LIB=liblj92enc.so; LDFLAGS="-shared -fPIC"
fi
if ! command -v exiftool >/dev/null 2>&1; then
  if command -v brew >/dev/null 2>&1; then
    echo "Installing exiftool with Homebrew"; brew install exiftool
  else
    echo "exiftool is needed (https://exiftool.org or 'brew install exiftool')"; exit 1
  fi
fi
PY=$(command -v python3 || true)
[[ -z "$PY" ]] && { echo "python3 not found"; exit 1; }
echo "Using $PY ($("$PY" --version))"

echo "== Building encoder"
$CC -O2 -Wall $LDFLAGS -o "$LIB" lj92enc.c

echo "== Creating Python environment (.venv)"
"$PY" -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q rawpy numpy scipy

echo "== Installing command"
cat > hblad2dng <<WRAP
#!/bin/bash
exec "$HERE/.venv/bin/python" -I "$HERE/hblad2dng.py" "\$@"
WRAP
chmod +x hblad2dng
mkdir -p "$HOME/.local/bin"
ln -sf "$HERE/hblad2dng" "$HOME/.local/bin/hblad2dng"

echo "== Self-test"
.venv/bin/python -I - <<'PYTEST'
import ctypes, numpy as np, sys, os
sys.path.insert(0, os.getcwd())
import importlib.util
spec = importlib.util.spec_from_file_location("h", "hblad2dng.py")
h = importlib.util.module_from_spec(spec); spec.loader.exec_module(h)
t = (np.random.default_rng(1).integers(0, 65536, (256, 256))).astype(np.uint16)
assert len(h.lj92_tile(t)) > 0
print("encoder OK")
PYTEST

echo
echo "Installed. Usage:  hblad2dng [-o OUTDIR] FILE_OR_FOLDER ..."
case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *)
  echo "Note: add ~/.local/bin to your PATH, e.g.  echo 'export PATH=\"\$HOME/.local/bin:\$PATH\"' >> ~/.zshrc";;
esac
