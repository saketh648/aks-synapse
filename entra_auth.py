"""Deprecated: custom OIDC flow, do not use.

The app registration redirect URI ends in /oauth2callback, which
Streamlit reserves for native st.login(); a custom flow reading the
code in the app page loops forever. app.py now uses native st.login()
with the same Entra app registration. Kept only as a marker so old
deployments fail loudly if they still import it.
"""

raise ImportError(
    "entra_auth is deprecated; use native st.login() in app.py"
)
