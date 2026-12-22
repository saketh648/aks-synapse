"""Streamlit Synapse reader: Entra login (native st.login) + UMI Synapse.

Two separate identities:
    - Employee signs in through Entra ID OIDC using Streamlit native
      st.login(); the registered redirect URI ends in /oauth2callback,
      which Streamlit's own handler processes. Enterprise application
      assignment (approved group) gates who can sign in at all; when the
      ID token carries a groups claim, ALLOWED_GROUP_IDS is also enforced
      here.
    - Synapse query runs as the pod UMI through DefaultAzureCredential.

Auth config (.streamlit/secrets.toml) is generated at container startup
by entrypoint.sh from environment variables; never commit it.

Environment variables:
    OIDC_TENANT_ID, OIDC_CLIENT_ID, OIDC_CLIENT_SECRET,
    OIDC_REDIRECT_URI=https://<app-host>/oauth2callback,
    COOKIE_SECRET (long random, same across replicas),
    ALLOWED_GROUP_IDS=<group-object-id>,<group-object-id> (optional),
    SYNAPSE_SERVER, SYNAPSE_DATABASE, SYNAPSE_TABLE
"""

import os
import struct

import pyodbc
import streamlit as st
from azure.identity import DefaultAzureCredential

SERVER = os.environ["SYNAPSE_SERVER"]
DATABASE = os.environ["SYNAPSE_DATABASE"]
TABLE = os.environ["SYNAPSE_TABLE"]
SQL_COPT_SS_ACCESS_TOKEN = 1256

st.set_page_config(page_title="Synapse Reader", layout="wide")

if not st.user.is_logged_in:
    st.title("Sign in required")
    st.write("Sign in with your employee account to continue.")
    st.button("Sign in with Microsoft", on_click=st.login)
    st.stop()

allowed = {
    g.strip()
    for g in os.environ.get("ALLOWED_GROUP_IDS", "").split(",")
    if g.strip()
}
groups = st.user.get("groups") or []
if allowed and groups and not (allowed & set(groups)):
    st.error("Access denied: your account is not in an approved group.")
    st.button("Sign out", on_click=st.logout)
    st.stop()

st.sidebar.write(f"Welcome, {st.user.name}")
st.sidebar.button("Sign out", on_click=st.logout)

st.title("Synapse Reader")
st.caption(f"Reads TOP 5 rows from {TABLE}")


def get_conn():
    credential = DefaultAzureCredential(
        exclude_interactive_browser_credential=True
    )
    token = credential.get_token(
        "https://database.windows.net/.default"
    ).token
    token_bytes = token.encode("utf-16-le")
    token_struct = struct.pack(
        f"<I{len(token_bytes)}s", len(token_bytes), token_bytes
    )
    conn_str = (
        "Driver={ODBC Driver 18 for SQL Server};"
        f"Server=tcp:{SERVER},1433;"
        f"Database={DATABASE};"
        "Encrypt=yes;"
        "TrustServerCertificate=no;"
        "Connection Timeout=30;"
    )
    return pyodbc.connect(
        conn_str, attrs_before={SQL_COPT_SS_ACCESS_TOKEN: token_struct}
    )


def read_top_5():
    # TABLE comes from trusted deployment configuration, not user input.
    with get_conn() as conn:
        cursor = conn.cursor()
        cursor.execute(f"SELECT TOP 5 * FROM {TABLE}")
        columns = [column[0] for column in cursor.description]
        rows = cursor.fetchall()
    return [dict(zip(columns, row)) for row in rows]


if st.button("Refresh"):
    st.rerun()

try:
    with st.spinner("Reading TOP 5 rows from Synapse..."):
        data = read_top_5()
    st.success(f"Read {len(data)} rows from {TABLE}")
    if data:
        st.dataframe(data, use_container_width=True)
    else:
        st.warning("Query succeeded, but table returned 0 rows.")
except Exception as e:
    st.error(f"Failed to read {TABLE}: {e}")
