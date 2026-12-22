"""Streamlit diagnostic: UMI token + Synapse SQL login from AKS.

Run this inside the AKS pod after DNS and TCP 1433 checks pass
(see synapse_dns_tcp_test.py). It separates the two remaining failures:

- Token failure  -> pod is not receiving the user-assigned managed identity
  correctly (Workload Identity service account, federated credential,
  AZURE_CLIENT_ID).
- Login failure with "token-identified principal" -> identity is correct,
  but the UMI has no SQL user/role in the target database yet.

Environment variables (no internal names hard-coded in source control):

    SYNAPSE_SERVER=<workspace>.sql.azuresynapse.net
    SYNAPSE_DATABASE=<dedicated-sql-pool-name>
    AZURE_CLIENT_ID=<umi-client-id>   # if the platform does not inject it

Packages: azure-identity, pyodbc, streamlit, plus ODBC Driver 18
for SQL Server in the container image.
"""

import os
import struct

import pyodbc
import streamlit as st
from azure.identity import DefaultAzureCredential

server = os.environ["SYNAPSE_SERVER"]
database = os.environ["SYNAPSE_DATABASE"]

st.write("Synapse UMI login test")
st.write(f"Server: {server}, Database: {database}")

# 1. Get an Entra token for Azure SQL / Synapse as the pod identity.
try:
    credential = DefaultAzureCredential(
        exclude_interactive_browser_credential=True
    )
    token = credential.get_token("https://database.windows.net/.default").token
    st.success("UMI token received")
except Exception as e:
    st.error(f"UMI token failed: {e}")
    raise

# 2. Pass the token to the ODBC driver and run a trivial query.
token_bytes = token.encode("utf-16-le")
token_struct = struct.pack(
    f"<I{len(token_bytes)}s", len(token_bytes), token_bytes
)

conn_str = (
    "Driver={ODBC Driver 18 for SQL Server};"
    f"Server=tcp:{server},1433;"
    f"Database={database};"
    "Encrypt=yes;"
    "TrustServerCertificate=no;"
    "Connection Timeout=30;"
)

try:
    with pyodbc.connect(
        conn_str,
        attrs_before={1256: token_struct},  # SQL_COPT_SS_ACCESS_TOKEN
    ) as conn:
        # Dedicated SQL pool rejects "CURRENT_USER AS ..." in this query,
        # so keep the probe query to the simplest supported form.
        row = conn.cursor().execute(
            "SELECT DB_NAME() AS db_name"
        ).fetchone()
        st.success(f"SQL login successful: {row[0]}")
except Exception as e:
    st.error(f"SQL login failed: {e}")
