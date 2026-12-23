> Current version: custom entra_auth.py flow with redirect URI at app root `/`, because the AKS container filesystem is read-only with no writable volume, so native st.login() cannot write .streamlit/secrets.toml. Keep /oauth2callback registered too if switching back later.

# AKS Synapse Reader

Streamlit application on AKS: employees sign in with Entra ID (approved
groups only, name displayed, logout supported), and Synapse dedicated SQL
pool queries run as the pod user-assigned managed identity (UMI) through
a private endpoint.

## Run

```bash
pip install -r requirements.txt   # plus ODBC Driver 18 in the image
cp .env.example .env              # fill values; secret via K8s secret/AKV
streamlit run app.py --server.port=8501
# or: docker build -t aks-synapse . && docker run -p 8501:8501 --env-file .env aks-synapse
```

Deployment fragments (env, egress) are in `values.example.yaml`.
Diagnostics are in `diagnostic/`. Notes below cover endpoints, NSG,
Istio egress, UMI permission and Entra login setup.

## Endpoints

| Pool | Private endpoint target sub-resource | Hostname | Port |
| --- | --- | --- | --- |
| Dedicated SQL pool | `Sql` | `<workspace>.sql.azuresynapse.net` | 1433 |
| Serverless (Built-in) | `SqlOnDemand` | `<workspace>-ondemand.sql.azuresynapse.net` | 1433 |
| Workspace / pipelines / Spark | `Dev` | `<workspace>.dev.azuresynapse.net` | 443 |

Private DNS zones, linked to the AKS VNet:

- `privatelink.sql.azuresynapse.net` for `Sql` and `SqlOnDemand`
- `privatelink.dev.azuresynapse.net` for `Dev`

Use the FQDN in connection strings, not the private IP directly.

## Two different VNets

- **AKS app -> Synapse SQL** uses a customer private endpoint in your VNet.
  This is the path the application takes.
- **Synapse -> data sources** uses the Synapse Managed VNet with managed
  private endpoints (for example `synapse-ws-sql--<workspace>`). The AKS app
  cannot use those, and the Managed VNet cannot be peered or given your NSG.

## Diagnose in order

1. **DNS** — hostname resolves to the approved private endpoint IP.
   A `100.x` address can be correct if the PE subnet uses that range.
2. **TCP 1433** — run `synapse_dns_tcp_test.py` inside the AKS pod, and
   record the pod IP. A laptop result proves only the laptop path.
   - Synapse workspace connection policy is Default and cannot be
     changed. With a private endpoint, Default uses Proxy on port 1433;
     the 11000-11999 redirect range applies to public-endpoint Redirect,
     and private-endpoint Redirect (1433-65535) only when explicitly
     selected on a logical server. Do not open redirect ranges for a
     workspace private endpoint on that basis alone; verify any denied
     destination port in flow logs first.
   - TCP timeout/reset from the pod: check that the pod/node source
     prefix is in the NSG rule's source prefixes, plus AKS egress
     NetworkPolicy, firewall and UDR layers.
   - TCP succeeds but ODBC `08001` error 26 handshake fails: check pool
     Online status, PE approval/DNS IP match, container ODBC/TLS, and
     NSG/firewall flow logs for the exact reset.
3. **UMI login** — only after TCP succeeds, run
   `synapse_umi_login_test.py` inside the AKS pod. A token failure means
   the pod is not receiving the UMI correctly. A
   `Login failed for user '<token-identified principal>'` error means the
   network path and identity work, and the UMI lacks a SQL user/role.
4. **Table read** — run `synapse_top5_reader_app.py` with `SYNAPSE_SERVER`,
   `SYNAPSE_DATABASE`, and `SYNAPSE_TABLE` set. It reads `SELECT TOP 5 *`
   from the table and displays the rows. `TOP 5` without `ORDER BY`
   returns any 5 rows. A permission-denied error at this stage means the
   UMI needs `db_datareader` (dedicated pool: `sp_addrolemember`) or a
   table-level `GRANT SELECT`.

## NSG rule (if TCP times out or handshake fails before login)

NSG is Azure VNet infrastructure: change it in the Azure Portal or the
network team's IaC, not in application code. If the AKS platform also has
an egress allowlist / NetworkPolicy in the deployment config, allow the
destination there too; neither layer overrides a deny in the other.

- Outbound on AKS node/pod subnet NSG: source = actual AKS pod/node
  subnet CIDR (confirm the pod IP is inside it; overlay and SNAT can
  change the effective source), destination = private endpoint subnet
  CIDR (or PE IP `/32`), TCP 1433, Allow, priority before any Deny rule.
  Apply the same destination/port in any Azure Firewall network rule and
  Kubernetes NetworkPolicy egress.
- Inbound on the private endpoint subnet NSG: reverse direction, only
  effective if network policies are enabled on the PE subnet
  (VNet -> Subnets -> PE subnet -> Network Policy for Private Endpoints
  -> Network security groups). Add the Allow rule before enabling it.
- Do not edit the AKS-managed `aks-agentpool-...-nsg` in the `MC_...`
  resource group.

## UMI SQL permission

Dedicated SQL pool, run in the target database:

```sql
CREATE USER [<umi-name>] FROM EXTERNAL PROVIDER;
EXEC sp_addrolemember 'db_datareader', '<umi-name>';
-- add db_datawriter the same way only if the app writes
```

Note: dedicated SQL pool does not accept
`ALTER ROLE ... ADD MEMBER` (incorrect syntax near `ADD`); use
`sp_addrolemember` there. Serverless below does accept `ALTER ROLE`.

Serverless SQL pool, first in `master`, then in the target database:

```sql
-- in master
CREATE LOGIN [<umi-name>] FROM EXTERNAL PROVIDER;

-- in target database
CREATE USER [<umi-name>] FROM LOGIN [<umi-name>];
ALTER ROLE db_datareader ADD MEMBER [<umi-name>];
```

The pod must actually receive the UMI, for example through AKS Workload
Identity with the service account annotated with the UMI client ID, and the
app must request tokens for that identity.

## Istio egress allowlist (separate from NSG)

If the deployment values hold an `egressRules.hosts` allowlist with
`networkPolicy.enabled: true`, HTTPS entries on port 443 do not permit
Synapse SQL. Symptom: raw TCP 1433 succeeds (sidecar accepts the socket)
but ODBC fails `08001` error 26 handshake before login, with both
`TrustServerCertificate=no` and `yes` (certificate validation ruled out),
while DNS, pool Online status and UMI token are all correct.

Add the Synapse host with protocol `tcp` (TDS is not HTTP), matching the
resolution setting the chart already uses for private-endpoint hosts:

```yaml
egressRules:
  hosts:
    - name: <workspace>.sql.azuresynapse.net
      port: 1433
      protocol: tcp
      resolution: NONE
      mTLS: false
```

After deploy syncs, wait about a minute for ServiceEntry/NetworkPolicy
propagation, then rerun the diagnostic login before the table query.
Excluding port 1433 from sidecar interception alone is not enough while
NetworkPolicy is enabled; the platform must support TCP egress or allow
NetworkPolicy egress to the private endpoint IP `/32` on port 1433 plus
the exclusion.

## Entra ID login for the Streamlit UI (custom OIDC, read-only rootfs)

`app.py` uses `entra_auth.py` (custom authorization-code flow) because the
pod runs `readOnlyRootFilesystem: true` with no writable volume: native
`st.login()` needs to write `.streamlit/secrets.toml` at startup, and
there is nowhere writable to put it. The custom flow writes no files.

- Entra returns the code to the app root: registered Web redirect URI
  `https://<app-host>/` (trailing slash), and `OIDC_REDIRECT_URI` must
  match it exactly. Do NOT use `/oauth2callback` for this flow:
  Streamlit reserves that path for native `st.login` and drops `?code=`,
  so login loops. (Keep the `/oauth2callback` registration too; it is
  harmless and needed if native login is ever adopted.)
- Only approved group members reach data: Enterprise applications ->
  Users and groups assignment gates sign-in itself (non-members get
  AADSTS50105). When the ID token carries a `groups` claim,
  `ALLOWED_GROUP_IDS` (group object IDs) is also enforced. If the claim
  is absent (not configured, or >200-group overage), assignment gating
  alone applies rather than wrongly denying approved users.
- Employee name in sidebar; sign out redirects through Entra logout
  with `post_logout_redirect_uri` = the registered root redirect URI
  (Entra only honours an exact registered match).
- Synapse query still runs as pod UMI; employee identity never queries
  Synapse directly.
- Login state is per Streamlit session (no cookie): a browser refresh
  shows Sign in again, but Entra SSO usually returns silently.

App registration:
- Application URL `https://<app-host>`
- Web redirect URIs: `https://<app-host>/` and
  `https://<app-host>/oauth2callback`
- Groups claim (optional, for the extra check): prefer **Groups
  assigned to the application**
- Client secret in Kubernetes secret / Key Vault CSI, never git/values
  (rotate after any test paste into values)
- Egress allowlist includes `login.microsoftonline.com:443` https
  (token exchange + JWKS from the pod)

Deployment:
- `requirements.txt`: `streamlit`, `pyodbc`, `azure-identity`,
  `requests`, `PyJWT[crypto]` (no `streamlit[auth]`, no entrypoint)
- Dockerfile CMD: `python -m streamlit run <app-file> ...` directly
- Env: `OIDC_TENANT_ID`, `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET`,
  `OIDC_REDIRECT_URI=https://<app-host>/`, `APP_URL=https://<app-host>`,
  `ALLOWED_GROUP_IDS`, `SYNAPSE_SERVER`, `SYNAPSE_DATABASE`,
  `SYNAPSE_TABLE`. No `COOKIE_SECRET`. See `values.example.yaml`.

## Files

- `app.py` — Entra login gate + name/logout + UMI TOP 5
- `entra_auth.py` — custom OIDC login module (root redirect)
- `Dockerfile` — Python + ODBC Driver 18 + Streamlit on 8501
- `requirements.txt` — streamlit, pyodbc, azure-identity, requests,
  PyJWT[crypto]
- `values.example.yaml` — env + egress fragments
- `diagnostic/` — DNS/TCP, UMI login, diagnostic, TOP5-only apps
- `entrypoint.sh` — native-login variant only; not used by current app
