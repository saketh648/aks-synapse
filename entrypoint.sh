#!/bin/sh
# Generate Streamlit native-auth config from environment at startup.
# secrets.toml is never committed; values come from deployment env /
# Kubernetes secret / Key Vault.
set -eu

APP="${1:-app.py}"
case "$APP" in
  /*) ;;
  *) APP="$PWD/$APP" ;;
esac

# Match the image's own convention (Dockerfile used python -m streamlit);
# python3/streamlit binary may not be on PATH in every base image.
PYTHON="$(command -v python3 || command -v python)"

# Streamlit reads .streamlit/secrets.toml from the working directory.
# If the app folder is not writable (non-root user / read-only rootfs,
# common on AKS), fall back to a temp working directory instead of
# crash-looping on mkdir.
if mkdir -p .streamlit 2>/dev/null && [ -w .streamlit ]; then
  SECRETS_DIR="$PWD/.streamlit"
else
  WORK_DIR="$(mktemp -d)"
  SECRETS_DIR="$WORK_DIR/.streamlit"
  mkdir -p "$SECRETS_DIR"
  cd "$WORK_DIR"
fi
export SECRETS_FILE="$SECRETS_DIR/secrets.toml"

"$PYTHON" - <<'PYEOF'
import json
import os

def req(name):
    value = os.environ.get(name, "")
    if not value:
        raise SystemExit(f"Missing required environment variable: {name}")
    return value

tenant = req("OIDC_TENANT_ID")
lines = [
    "[auth]",
    f"redirect_uri = {json.dumps(req('OIDC_REDIRECT_URI'))}",
    f"cookie_secret = {json.dumps(req('COOKIE_SECRET'))}",
    f"client_id = {json.dumps(req('OIDC_CLIENT_ID'))}",
    f"client_secret = {json.dumps(req('OIDC_CLIENT_SECRET'))}",
    "server_metadata_url = "
    + json.dumps(
        f"https://login.microsoftonline.com/{tenant}/v2.0/"
        ".well-known/openid-configuration"
    ),
    'client_kwargs = { "prompt" = "select_account" }',
    "",
]
path = os.environ["SECRETS_FILE"]
with open(path, "w", encoding="utf-8") as f:
    f.write("\n".join(lines))
os.chmod(path, 0o600)
PYEOF

exec "$PYTHON" -m streamlit run "$APP" \
  --server.port=8501 --server.address=0.0.0.0
