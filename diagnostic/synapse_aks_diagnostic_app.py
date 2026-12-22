"""Streamlit diagnostic: pod IP, Synapse DNS and TCP 1433 from AKS.

Run this inside the AKS pod, not on a laptop. A laptop result proves only
the laptop network path and identity.

Environment variables:

    SYNAPSE_SERVER=<workspace>.sql.azuresynapse.net
    SYNAPSE_DATABASE=<dedicated-sql-pool-name>
    ALLOWED_SOURCE_PREFIXES=<cidr>,<cidr>   # optional, from NSG rule

The pod IP check is indicative only: overlay networking or SNAT can make
the effective source seen by the NSG differ from the pod IP.
"""

import ipaddress
import os
import socket

import streamlit as st

SERVER = os.environ["SYNAPSE_SERVER"]
PORT = int(os.environ.get("SYNAPSE_PORT", "1433"))
ALLOWED = [
    p.strip()
    for p in os.environ.get("ALLOWED_SOURCE_PREFIXES", "").split(",")
    if p.strip()
]

st.set_page_config(page_title="Synapse AKS Diagnostic", layout="wide")
st.title("Synapse AKS Diagnostic")
st.caption(f"Server: {SERVER}:{PORT}")

if st.button("Refresh"):
    st.rerun()

# 1. Pod IP
try:
    pod_ip = socket.gethostbyname(socket.gethostname())
    st.write("Pod IP:", pod_ip)
except Exception as e:
    pod_ip = None
    st.error(f"Pod IP lookup failed: {e}")

# 2. Is pod IP inside an allowed NSG source prefix?
if pod_ip and ALLOWED:
    matches = [
        prefix
        for prefix in ALLOWED
        if ipaddress.ip_address(pod_ip) in ipaddress.ip_network(prefix)
    ]
    if matches:
        st.success(f"Pod IP matches allowed source prefix: {matches}")
    else:
        st.warning(
            f"Pod IP {pod_ip} is NOT in allowed source prefixes {ALLOWED}. "
            "With overlay networking the NSG may see the node IP instead, "
            "so use the TCP result below as the network proof."
        )

# 3. DNS resolution (must match customer Sql private endpoint IP)
try:
    resolved = socket.gethostbyname(SERVER)
    st.write("Synapse DNS resolved IP:", resolved)
except Exception as e:
    st.error(f"DNS failed: {e}")
    st.stop()

# 4. Raw TCP connection to SQL port
try:
    with socket.create_connection((SERVER, PORT), timeout=10):
        st.success(f"TCP {PORT} from AKS: SUCCESS")
except Exception as e:
    st.error(f"TCP {PORT} from AKS: FAILED - {type(e).__name__}: {e}")

# 5. UMI token + ODBC handshake, with and without certificate validation.
# TrustServerCertificate=yes is a diagnostic only to isolate container
# CA/TLS inspection issues. Do not keep it in the real app.
DATABASE = os.environ.get("SYNAPSE_DATABASE", "")

if not DATABASE:
    st.warning("SYNAPSE_DATABASE not set; skipping token/ODBC test.")
else:
    import base64
    import json
    import struct
    import ssl

    st.write("OpenSSL:", ssl.OPENSSL_VERSION)

    try:
        import pyodbc
        from azure.identity import DefaultAzureCredential

        st.write("ODBC drivers:", pyodbc.drivers())

        credential = DefaultAzureCredential(
            exclude_interactive_browser_credential=True
        )
        token = credential.get_token(
            "https://database.windows.net/.default"
        ).token
        st.success("UMI token received")

        # Show identity claims only, never the token itself.
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload))
        st.write(
            "Token identity:",
            {
                k: claims.get(k)
                for k in ("oid", "appid", "upn", "preferred_username", "aud")
            },
        )

        token_bytes = token.encode("utf-16-le")
        token_struct = struct.pack(
            f"<I{len(token_bytes)}s", len(token_bytes), token_bytes
        )

        for trust in ("no", "yes"):
            conn_str = (
                "Driver={ODBC Driver 18 for SQL Server};"
                f"Server=tcp:{SERVER},{PORT};"
                f"Database={DATABASE};"
                "Encrypt=yes;"
                f"TrustServerCertificate={trust};"
                "Connection Timeout=30;"
            )
            try:
                with pyodbc.connect(
                    conn_str, attrs_before={1256: token_struct}
                ) as conn:
                    row = conn.cursor().execute(
                        "SELECT DB_NAME() AS db_name"
                    ).fetchone()
                st.success(
                    f"ODBC login TrustServerCertificate={trust}: "
                    f"SUCCESS, database={row[0]}"
                )
                break
            except Exception as e:
                st.error(
                    f"ODBC login TrustServerCertificate={trust}: FAILED - {e}"
                )
    except Exception as e:
        st.error(f"Token/ODBC diagnostic failed: {type(e).__name__}: {e}")

# 6. Raw TDS prelogin: does Synapse answer SQL protocol bytes, or is the
# connection reset after TCP opens (egress inspection / gateway issue)?
PRELOGIN = bytes.fromhex(
    "1201002f00000100"
    "000015000601001b000102001c000103001d00040400210001ff"
    "090000000000020000000000000000"
)
try:
    with socket.create_connection((SERVER, PORT), timeout=10) as sock:
        sock.sendall(PRELOGIN)
        sock.settimeout(10)
        response = sock.recv(4096)
    if response:
        st.success(
            f"TDS prelogin response: {len(response)} bytes, "
            f"first bytes {response[:16].hex()}"
        )
    else:
        st.error("TDS prelogin: connection closed with no response")
except Exception as e:
    st.error(f"TDS prelogin FAILED - {type(e).__name__}: {e}")

# 7. Login to master database on same server: isolates dedicated-pool
# routing from workspace gateway / network path.
if DATABASE:
    try:
        import struct as _struct

        import pyodbc as _pyodbc
        from azure.identity import DefaultAzureCredential as _Cred

        _token = _Cred(exclude_interactive_browser_credential=True).get_token(
            "https://database.windows.net/.default"
        ).token
        _tb = _token.encode("utf-16-le")
        _ts = _struct.pack(f"<I{len(_tb)}s", len(_tb), _tb)
        _conn_str = (
            "Driver={ODBC Driver 18 for SQL Server};"
            f"Server=tcp:{SERVER},{PORT};"
            "Database=master;"
            "Encrypt=yes;TrustServerCertificate=yes;"
            "Connection Timeout=30;"
        )
        with _pyodbc.connect(_conn_str, attrs_before={1256: _ts}) as _conn:
            _row = _conn.cursor().execute(
                "SELECT DB_NAME() AS db_name"
            ).fetchone()
        st.success(f"ODBC login to master: SUCCESS, database={_row[0]}")
    except Exception as e:
        st.error(f"ODBC login to master: FAILED - {e}")
