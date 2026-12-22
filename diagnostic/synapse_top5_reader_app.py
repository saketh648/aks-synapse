"""Streamlit app: read TOP 5 rows from a Synapse dedicated SQL pool table.

Authentication uses the pod's user-assigned managed identity through
DefaultAzureCredential (AKS Workload Identity or node managed identity).

Environment variables (no internal names hard-coded in source control):

    SYNAPSE_SERVER=<workspace>.sql.azuresynapse.net
    SYNAPSE_DATABASE=<dedicated-sql-pool-name>
    SYNAPSE_TABLE=<schema>.<table>
    AZURE_CLIENT_ID=<umi-client-id>   # if the platform does not inject it

Packages: azure-identity, pyodbc, streamlit, plus ODBC Driver 18
for SQL Server in the container image.

Note: TOP 5 without ORDER BY returns any 5 rows. Add an ORDER BY on a
date/id column if a deterministic first/latest 5 is required.
"""

import os
import struct

import pyodbc
import streamlit as st
from azure.identity import DefaultAzureCredential

SERVER = os.environ["SYNAPSE_SERVER"]
DATABASE = os.environ["SYNAPSE_DATABASE"]
TABLE = os.environ["SYNAPSE_TABLE"]

SQL_COPT_SS_ACCESS_TOKEN = 1256  # ODBC token attribute

st.set_page_config(page_title="Synapse Test", layout="wide")
st.title("Synapse Connectivity Test")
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
        f"<I{len(token_bytes)}s",
        len(token_bytes),
        token_bytes,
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
        conn_str,
        attrs_before={SQL_COPT_SS_ACCESS_TOKEN: token_struct},
    )


def read_top_5():
    # TABLE comes from trusted deployment configuration, not user input.
    query = f"SELECT TOP 5 * FROM {TABLE}"

    with get_conn() as conn:
        cursor = conn.cursor()
        cursor.execute(query)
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
