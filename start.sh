#!/bin/sh
# Starts Piano Atelier and opens it in the web browser. Closing this window stops it.
# The first start downloads Python and three small packages into the hidden .runtime folder.
# Deleting this folder removes everything again.
cd "$(dirname "$0")" || exit 1
RUNTIME="$PWD/.runtime"
UV="$RUNTIME/uv/uv"
export UV_PYTHON_INSTALL_DIR="$RUNTIME/python" UV_CACHE_DIR="$RUNTIME/cache"
export UV_PROJECT_ENVIRONMENT="$RUNTIME/venv" UV_PYTHON_PREFERENCE=only-managed PYTHONUTF8=1

fail() {
    echo
    echo "Piano Atelier could not start. $1"
    echo "Press Enter to close this window."
    read -r _
    exit 1
}

if [ ! -x "$UV" ]; then
    echo "First start: downloading Python. This needs the internet and takes a minute or two."
    curl -LsSf https://astral.sh/uv/0.12.17/install.sh | env UV_UNMANAGED_INSTALL="$RUNTIME/uv" sh \
        || fail "Check the internet connection and try again."
fi
"$UV" run --frozen --python 3.12 python -m PianoStudio.server --open \
    || fail "The messages above say why."
