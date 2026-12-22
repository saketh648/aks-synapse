"""Streamlit Synapse reader: Entra group login + UMI Synapse access.

Two separate identities:
    - Employee signs in through Entra ID OIDC (entra_auth.require_login);
      only approved group members reach the data.
    - Synapse query runs as the pod UMI through DefaultAzureCredential.

Environment variables: see entra_auth.py for OIDC_*/APP_URL/
ALLOWED_GROUP_IDS, plus:

    SYNAPSE_SERVER=<workspace>.sql.azuresynapse.net
    SYNAPSE_DATABASE=<dedicated-sql-pool-name>
    SYNAPSE_TABLE=<schema>.<table>
"""

import os
import struct

import pyodbc
import streamlit as st
from azure.identity import DefaultAzureCredential

from entra_auth import logout_button, require_login

SERVER = os.environ["SYNAPSE_SERVER"]
DATABASE = os.environ["SYNAPSE_DATABASE"]
TABLE = os.environ["SYNAPSE_TABLE"]
SQL_COPT_SS_ACCESS_TOKEN = 1256

st.set_page_config(page_title="Synapse Reader", layout="wide")

user = require_login()
st.sidebar.write(f"Welcome, {user['name']}")
logout_button()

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
