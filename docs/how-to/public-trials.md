# Host public trials

The optional `serve` command exposes the Simjecture workspace at `/` and
`/workspace` as a tenant-scoped hosted service. Conversations, study preparation,
live monitoring, and evidence browsing use the shared interface, while the host
assigns the model and manages installed scientific tools. Visitors cannot change
providers, install global tools, or configure SSH. Signed-in visitors can upload
scientific files, and a configured lab executor can run agent-authored Python,
custom solver inputs, and installed application builds.

The hosted **Benchmarks** page shows the official leaderboard, cost/time charts,
and downloadable results (custom model trials, grading, and imports are enabled
in self-hosted workspaces). Visitors can delete their own conversations at any
time—deletion immediately hides the conversation, cancels active jobs, and erases
saved artifacts once writers stop (basic usage counters remain so deletion does
not reset quotas). The local `simjecture web` command stays a localhost operator
tool and is never proxied to visitors.

## Deployment

```bash
pip install 'simjecture[public]'
simjecture serve --root /srv/simjecture-public/data --port 8788
```

Run under a dedicated unprivileged account. Keep installed application code
read-only to that account, make the state directory mode 0700, and put an HTTPS
reverse proxy or named Cloudflare Tunnel in front of the loopback listener.
`--development-http` relaxes secure cookies for local browser testing only.
For general scientific execution, use the private Unix socket profile below;
the server refuses the TCP profile when that executor is enabled.

Set `settings.json` in the state directory:

```json
{
  "public_origin": "https://simjecture.example.org",
  "max_active_jobs": 2,
  "max_queue": 20,
  "wall_seconds": 600,
  "experiments_per_job": 6,
  "guest_interactive": 5,
  "guest_research": 1,
  "member_interactive": 20,
  "member_research": 2,
  "owner_github_ids": [],
  "tools_registry": "/opt/simjecture-public/tools/registry.json",
  "guest_ephemeral": true,
  "guest_leave_grace_seconds": 30,
  "guest_lease_seconds": 180,
  "minimum_free_bytes": 1073741824
}
```

An optional `invitation` restricts session creation to invited testers; otherwise
visitors receive opaque cookie sessions without registration. Guest quotas are
keyed to client IP, and signed-in members share account quotas across browsers
on a rolling 24-hour window (canceling a queued task refunds its reservation;
signing in does not clear prior guest usage). When running behind a local
Cloudflare connector, Cloudflare's client-IP header supplies connection identity
(keep the loopback port restricted to the trusted connector), and `CF-IPCountry`
selects the initial interface language (`zh-CN` for `CN`/`HK`/`MO`/`TW`, `en`
elsewhere) until a visitor chooses a language explicitly.

Admission and queuing run through a singleton SQLite-backed dispatcher; detached
job processes survive web-server restarts with PID identity verification, and
interrupted workers are reported cleanly with their saved evidence intact.

Guest sessions renew a lease while open, cleaning up after a 30-second leave
grace period (or 180 seconds without heartbeats) unless another tab or sign-in
keeps the session active. Cleanup stops live workers, deletes guest files and
conversations, and revokes the cookie while keeping basic quota counters.
Signed-in projects persist across tabs. Uploads require sign-in and a session
CSRF token (up to 64 MiB per file, scoped to the visitor's project). Artifacts
download as attachments (with separate safe previews for raster images; HTML and
SVG are never served as active same-origin documents).

## Workspaces, projects and conversation knowledge

Signed-in visitors can create private workspaces and projects (synced across
browsers under the same verified account; upload scientific files inside
individual conversations).

**Knowledge** indexes up to the latest 5,000 completed turns per workspace (up
to 200,000 characters per turn) using local full-text search without external
embeddings or model calls. Hosted agents use scoped `knowledge_search` and
`knowledge_read` tools, checking live account ownership, source toggles, and
deletion status on every read. Retrieved passages, attachments, and project
instructions are passed as reference context. Deleted conversations are purged
from the index, and host-folder or external MCP connections are disabled.

## GitHub sign-in and owner access

Register a GitHub OAuth app with the callback
`https://YOUR_HOST/api/auth/github/callback`. Sign-in uses state bound to the initiating
browser, PKCE, a verified GitHub email and the provider's immutable account ID.
The application rotates its session and CSRF tokens on sign-in. Projects remain
private and become available on other browsers signed into the same account.
GitHub access tokens are used only to verify identity and are not stored.

The running server accepts the OAuth client ID and secret through the private
mode-0600 Unix socket `<state-directory>/.oauth-inlet.sock`. A local operator sends
a newline-terminated JSON object with `client_id` and `client_secret`; only the
server user or root can provision it. The credentials remain in server RAM and
are never written to configuration files. After a server restart, provision them
again to enable new sign-ins; existing verified sessions remain valid.

List owner **numeric GitHub IDs** in `owner_github_ids`. Names, browser fields and
user-supplied launch parameters never grant this tier. Owners have no hosted
interactive/research quota, request/token allowance, simulation-count limit or
campaign wall-time cutoff. A time budget of zero explicitly means unlimited;
a positive owner budget is still honored. Evidence-service leases renew while an
unbounded worker is alive. Shared concurrency, rate limiting, numerical parameter
ranges, per-experiment protection and the provider's actual available credit still
apply. Usage is recorded for owners as well as visitors.

## Inference

Numerical reproductions need no model key. To enable AI investigations, create a
private mode-0600 `provider.json` outside visitor project directories:

```json
{
  "public_enabled": true,
  "model": "step-5",
  "base_url": "https://api.stepfun.com/v1",
  "api_key": "YOUR_STEPFUN_API_KEY",
  "default_reasoning_effort": "medium",
  "reasoning_efforts": ["low", "medium", "high"],
  "auto_fallback": true,
  "models": [
    {
      "id": "step-5",
      "name": "Step 5 (Primary)",
      "base_url": "https://api.stepfun.com/v1",
      "api_key": "YOUR_STEPFUN_API_KEY",
      "reasoning_efforts": ["low", "medium", "high"],
      "default_reasoning_effort": "medium",
      "effort_mode": "reasoning_effort",
      "primary": true
    },
    {
      "id": "deepseek-flash",
      "name": "DeepSeek V4.1 Flash (Backup)",
      "base_url": "https://api.deepseek.com/v1",
      "api_key": "YOUR_DEEPSEEK_API_KEY",
      "reasoning_efforts": ["low", "medium", "high"],
      "default_reasoning_effort": "medium",
      "effort_mode": "deepseek_thinking",
      "backup": true
    }
  ],
  "daily_requests": 50,
  "requests_per_minute": 20,
  "requests_per_job": 24,
  "tokens_per_job": 200000
}
```

A legacy single-model `provider.json` (with only `base_url`, `api_key`, and `model`)
remains fully supported and keeps model and thinking-effort selectors locked. When `models`
and `reasoning_efforts` are configured, visitors can choose among the host-approved models
and thinking-effort levels in the workspace picker without ever seeing provider URLs or
API keys. With `"auto_fallback": true`, if the primary model fails on an exhausted quota or
unrecoverable provider error, the worker automatically switches to the backup model and
records a sanitized `provider_fallback` event.

Choose a provider plan that permits application-backend use, and pin tested
models. Set spending limits on your provider account when using paid inference;
application token limits stop subsequent calls once reported usage reaches the
allowance.

Worker and reviewer calls share the job's allowance. The host retries transient
network or server failures within the deadline (SDK retries are disabled), and
stops cleanly on authentication errors or exhausted quotas unless an explicit
backup model is configured via `models` with `auto_fallback`. Usage counters,
context sizes, finish reasons, and request IDs are logged privately, while API
keys and raw provider error bodies are never exposed through the public API.

Optional `researcher_request_parameters` and `reviewer_request_parameters` in
`provider.json` pass operator-controlled provider options (for example,
`{"thinking":{"type":"disabled"}}` on MiMo for short trials). Identical source
text is deduplicated within a review packet while preserving authoritative
hashes for verdict fingerprints.

## Scientific execution profiles

Without a general executor, hosted workers run only the native examples
registered in `tools_registry`.

With a configured lab executor, `write_file`, `read_file`, and `run_command`
support general Python, numerical solvers, custom inputs, and application builds.
Installed solver sources and guides stay read-only while generated inputs and
outputs live in the visitor's project. Native examples return project-relative
output archive paths so follow-up analysis works without host path access.

You can also register general runtimes such as FreeCAD, Gmsh, Elmer, Frankfurt
FEOS, and the Material EOS builder by setting `runtime_only: true` with verified
executable/source hashes and guide paths, then enabling `qualified: true` after
testing the runtime through the hosted executor (these entries appear when
`executor_qualified` is true). Keep runtime and source paths read-only in the
broker configuration and re-verify updated installations.

The Linux lab broker is a separate operator-owned service. It authenticates the
gateway over a group-restricted Unix socket, reserves a dedicated non-login UID
per command, then drops privileges and enforces Landlock, seccomp and resource
limits before executing code. Enforcement failure stops the command. The tested
profile supports CUDA and compiler jobs on a namespace-restricted Linux host.
It limits CPU affinity, processes, memory, wall time, file size and temporary
storage, including shared-memory objects. All processes using the reserved UID
are stopped before output collection and UID reuse. File collection rejects
symlinks/hardlinks; console collection reads original open descriptors.

This profile provides filesystem/UID/syscall confinement and **does not provide
a network namespace**. Internet tools are available. Use a dedicated compute host
with appropriately protected network services; stronger isolation can use a
separate VM/container fleet. The private operator workspace is not a tenant API.

Example operator configuration (adapt paths, UID reservations and GPU IDs):

```json
{
  "socket": "/run/simjecture-executor/lab.sock",
  "gateway_uid": 998,
  "gateway_gid": 998,
  "uids": [73000, 73001],
  "work_root": "/srv/simjecture-labs",
  "cpus": 4,
  "memory_bytes": 4294967296,
  "gpu_ids": ["0", "1"],
  "path": "/opt/science/bin:/opt/simjecture/venv/bin:/usr/bin:/bin",
  "read_only": ["/usr", "/bin", "/lib", "/lib64", "/etc", "/proc", "/sys", "/opt/science", "/opt/simjecture"]
}
```

Protect this configuration and installed application code from scientific jobs.
The reserved accounts must be named `simjecture-lab-*`; run the broker as root
under a service manager:

```bash
python -I -m conjecture_solver.public.lab_broker --config /etc/simjecture-executor.json
```

Commission through the same launcher and non-root gateway account before adding
`executor_socket`, `executor_qualified: true`, `source_roots` and `guides_root`
to hosted settings. Add only operator-authorized scientific reference folders;
respect the supplied source/data licenses. Keep the provider/OAuth state outside
those roots. Run the gateway with:

```bash
simjecture serve --root /srv/simjecture-public/data \
  --unix-socket /srv/simjecture-public/data/http.sock
```

The connector shares the gateway account and proxies to
`unix:/srv/simjecture-public/data/http.sock`, preventing scientific UIDs from
accessing the socket or spoofing loopback headers. Disable old TCP or
quick-tunnel listeners when switching to the Unix-socket profile.

General commands run through `ResearchService` with frozen inputs, runtime
provenance, and independent claim review (interactive outputs and readiness
checks are labeled separately from accepted claims). In **Research tools**,
visitors can launch a **Starter preset** or open **Custom study · prepare with
agent** to configure custom physics and diagnostics. `run_command` defaults to
`kind="command"` for analysis and setup, while `kind="simulation"` labels solver
runs.

Optional native examples live in `tools_registry` with pinned binary/template
hashes and validated scalar parameters (each entry declares its application,
geometry, model assumptions, and valid parameter range). Example entries include
FLASH (Sod 1D, Orszag–Tang 2D, Sedov RZ), WarpX CUDA Langmuir-wave cases, and
the CHERAB/Raysect/IMAS diagnostics demo. GPU runs serialize through a
service-owned lease, and each run saves its realized inputs, diagnostic source,
executable hash, metrics, plots, and raw output archive.

Results belong to the visitor's session, downloads verify ownership and SHA256
hashes, and browser text is rendered safely without executable HTML.

## Custom domain and Cloudflare Tunnel

Static documentation (for example on GitHub Pages at `example.org/simjecture/`)
cannot run the Python backend; point a dedicated hostname such as
`simjecture.example.org` to the hosted application while keeping the main site
separate.

Quick Tunnels give temporary preview URLs only. For a permanent deployment with
Cloudflare Tunnel:

1. Manage your domain's DNS on Cloudflare (keep any existing website or mail
   records intact when migrating nameservers from your registrar).
2. Run `cloudflared tunnel login`, create a named tunnel, and route your target
   hostname to it.
3. Configure tunnel ingress to the loopback or Unix-socket listener with an
   `http_status:404` fallback, and run `cloudflared` under the same unprivileged
   deployment account (assign distinct loopback metrics ports if running multiple
   connectors).
4. Set `public_origin` in `settings.json` to the canonical HTTPS origin (the app
   redirects matching `www` requests to that origin) and verify HTTPS, admission,
   queue execution, and artifact downloads before retiring any preview tunnel.

See [Cloudflare Tunnel setup](https://developers.cloudflare.com/tunnel/get-started/)
and [Cloudflare Tunnel DNS routing](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/routing-to-tunnel/dns/).
