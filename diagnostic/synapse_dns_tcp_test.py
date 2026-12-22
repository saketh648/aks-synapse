"""Streamlit diagnostic: Synapse DNS resolution + TCP 1433 reachability.

Run this inside the AKS pod (not on a laptop) to test the real network path
from the application to the Synapse private endpoint.

Set the server hostname through an environment variable so no internal
workspace name is hard-coded in source control:

    SYNAPSE_SERVER=<workspace>.sql.azuresynapse.net

Use the dedicated SQL pool hostname above, or the serverless hostname
<workspace>-ondemand.sql.azuresynapse.net for the Built-in pool.
"""

import os
import socket

import streamlit as st

server = os.getenv("SYNAPSE_SERVER", "<workspace>.sql.azuresynapse.net")
port = int(os.getenv("SYNAPSE_PORT", "1433"))

st.write("Synapse DNS + TCP test")
st.write(f"Server: {server}:{port}")

# 1. DNS: resolved IP should match the approved private endpoint IP
#    (target sub-resource "Sql" for dedicated, "SqlOnDemand" for serverless).
try:
    ip = socket.gethostbyname(server)
    st.success(f"Resolved IP: {ip}")
    st.write(socket.gethostbyname_ex(server))
except Exception as e:
    st.error(f"DNS failed: {e}")

# 2. TCP: DNS resolving does not prove the port is open.
#    Success  -> NSG/network is already open; next check UMI SQL permission.
#    Timeout  -> check NSG and AKS egress NetworkPolicy for TCP 1433
#                from AKS node/pod subnet to the private endpoint subnet.
try:
    with socket.create_connection((server, port), timeout=5):
        st.success(f"TCP {port} successful")
except Exception as e:
    st.error(f"TCP {port} failed: {e}")
