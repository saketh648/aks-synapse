#!/bin/sh
# Generate Streamlit native-auth config from environment at startup.
# secrets.toml is never committed; values come from deployment env /
# Kubernetes secret / Key Vault.
set -eu
mkdir -p .streamlit
python3 - <<'PYEOF'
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
    # Entra shows an account picker on logout unless prompt is set;
    # select_account is Streamlit's default for login.
    'client_kwargs = { "prompt" = "select_account" }',
    "",
]
with open(".streamlit/secrets.toml", "w", encoding="utf-8") as f:
    f.write("\n".join(lines))
PYEOF
exec streamlit run "${1:-app.py}" --server.port=8501 --server.address=0.0.0.0
