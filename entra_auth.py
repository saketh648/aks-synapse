"""Entra ID OIDC login for a Streamlit app on AKS.

Authorization-code flow, stateless signed state/nonce (Streamlit callback
arrives in a new session, so session_state cannot carry the flow).

Environment variables (client secret via Kubernetes secret / Key Vault CSI,
never in git or values files):

    OIDC_TENANT_ID=<tenant-id>
    OIDC_CLIENT_ID=<app-registration-client-id>
    KEY_VAULT_URL=https://<vault>.vault.azure.net/
    OIDC_CLIENT_SECRET_NAME=<akv-secret-name>
    OIDC_CLIENT_SECRET=<secret>  (fallback if AKV env absent)
    OIDC_REDIRECT_URI=https://<app-host>/
    APP_URL=https://<app-host>
    ALLOWED_GROUP_IDS=<group-object-id>,<group-object-id>

App registration requirements:
    - Web redirect URI exactly matching OIDC_REDIRECT_URI (app root, /
      with trailing slash). Do NOT use /oauth2callback: current Streamlit
      reserves that path for its native st.login handler and redirects
      to / dropping ?code=, so this custom flow never sees the code.
    - ID tokens enabled, groups claim configured (Token configuration)
    - Post-logout redirect URI = APP_URL for logout return

Usage at top of the Streamlit app, before any data access:

    from entra_auth import require_login
    user = require_login()   # stops the script until signed in + in group
    st.write(f"Welcome, {user['name']}")

Synapse access stays on the pod UMI; this module only gates the UI.
"""

import base64
import hashlib
import hmac
import os
import time
from urllib.parse import urlencode

import jwt
import requests
import streamlit as st
from jwt import PyJWKClient

TENANT_ID = os.environ["OIDC_TENANT_ID"]
CLIENT_ID = os.environ["OIDC_CLIENT_ID"]
def _load_client_secret() -> str:
    """Read client secret from AKV via pod UMI; env fallback for local/test."""
    vault_url = os.environ.get("KEY_VAULT_URL", "").strip()
    secret_name = os.environ.get("OIDC_CLIENT_SECRET_NAME", "").strip()
    if vault_url and secret_name:
        from azure.identity import DefaultAzureCredential
        from azure.keyvault.secrets import SecretClient

        client = SecretClient(
            vault_url=vault_url,
            credential=DefaultAzureCredential(
                exclude_interactive_browser_credential=True
            ),
        )
        return client.get_secret(secret_name).value
    return os.environ["OIDC_CLIENT_SECRET"]


CLIENT_SECRET = _load_client_secret()
REDIRECT_URI = os.environ["OIDC_REDIRECT_URI"]
APP_URL = os.environ["APP_URL"].rstrip("/")
ALLOWED_GROUP_IDS = {
    g.strip() for g in os.environ.get("ALLOWED_GROUP_IDS", "").split(",")
    if g.strip()
}

AUTHORITY = f"https://login.microsoftonline.com/{TENANT_ID}"
AUTHORIZE_URL = f"{AUTHORITY}/oauth2/v2.0/authorize"
TOKEN_URL = f"{AUTHORITY}/oauth2/v2.0/token"
LOGOUT_URL = f"{AUTHORITY}/oauth2/v2.0/logout"
JWKS_URL = f"{AUTHORITY}/discovery/v2.0/keys"
ISSUER = f"{AUTHORITY}/v2.0"


def _sign(value: str) -> str:
    sig = hmac.new(
        CLIENT_SECRET.encode(), value.encode(), hashlib.sha256
    ).digest()
    return base64.urlsafe_b64encode(sig).decode().rstrip("=")


def _make_state() -> str:
    payload = str(int(time.time()))
    return f"{payload}.{_sign(payload)}"


def _valid_state(state: str, max_age_seconds: int = 600) -> bool:
    try:
        payload, sig = state.rsplit(".", 1)
        if not hmac.compare_digest(sig, _sign(payload)):
            return False
        return abs(time.time() - int(payload)) <= max_age_seconds
    except Exception:
        return False


def _login_url() -> str:
    params = {
        "client_id": CLIENT_ID,
        "response_type": "code",
        "redirect_uri": REDIRECT_URI,
        "response_mode": "query",
        "scope": "openid profile email",
        "state": _make_state(),
        "nonce": _make_state(),
    }
    return f"{AUTHORIZE_URL}?{urlencode(params)}"


def _exchange_code(code: str) -> dict:
    resp = requests.post(
        TOKEN_URL,
        data={
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT_URI,
            "scope": "openid profile email",
        },
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json()


def _verify_id_token(id_token: str) -> dict:
    signing_key = PyJWKClient(JWKS_URL).get_signing_key_from_jwt(id_token)
    return jwt.decode(
        id_token,
        signing_key.key,
        algorithms=["RS256"],
        audience=CLIENT_ID,
        issuer=ISSUER,
    )


def require_login() -> dict:
    """Return signed-in user claims, or render login/access-denied and stop."""
    if REDIRECT_URI.rstrip("/").endswith("/oauth2callback"):
        st.error(
            "OIDC_REDIRECT_URI must be the app root (https://<host>/), "
            "not /oauth2callback — Streamlit reserves that path for "
            "native st.login and drops the auth code."
        )
        st.stop()
    if "user" in st.session_state:
        return st.session_state["user"]

    params = st.query_params
    code = params.get("code")
    state = params.get("state", "")

    if code:
        if not _valid_state(state):
            st.error("Login state expired or invalid. Please sign in again.")
            st.link_button("Sign in with Microsoft", _login_url())
            st.stop()
        try:
            tokens = _exchange_code(code)
            claims = _verify_id_token(tokens["id_token"])
        except Exception as e:
            st.error(f"Sign-in failed: {e}")
            st.link_button("Try again", _login_url())
            st.stop()

        # Enterprise-application assignment already gates sign-in itself
        # (non-members get AADSTS50105). Enforce ALLOWED_GROUP_IDS only
        # when the ID token actually carries a groups claim: if Token
        # configuration has no groups claim, or the user is in >200
        # groups (overage), the claim is absent and enforcing it would
        # wrongly deny approved users.
        groups = set(claims.get("groups") or [])
        if (
            ALLOWED_GROUP_IDS
            and "groups" in claims
            and not (groups & ALLOWED_GROUP_IDS)
        ):
            st.error(
                "Access denied. Your account is not in an approved group "
                "for this application."
            )
            st.stop()

        st.session_state["user"] = {
            "name": claims.get("name")
            or claims.get("preferred_username", ""),
            "username": claims.get("preferred_username", ""),
            "oid": claims.get("oid", ""),
            "groups": sorted(groups),
        }
        st.query_params.clear()
        st.rerun()

    st.title("Sign in required")
    st.write("Sign in with your employee account to continue.")
    st.link_button("Sign in with Microsoft", _login_url())
    st.stop()


def logout_button() -> None:
    if st.sidebar.button("Sign out"):
        st.session_state.pop("user", None)
        # Entra only honours post_logout_redirect_uri when it exactly
        # matches a registered redirect URI. REDIRECT_URI (app root with
        # trailing slash) is registered; APP_URL without the slash is
        # not, so logout would strand the user on Entra's signed-out page.
        logout = (
            f"{LOGOUT_URL}?"
            f"{urlencode({'post_logout_redirect_uri': REDIRECT_URI})}"
        )
        st.markdown(
            f'<meta http-equiv="refresh" content="0; url={logout}">',
            unsafe_allow_html=True,
        )
        st.stop()
