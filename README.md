# splime

**Run local AI workflows and reuse Python tools across projects.**

splime Personal brings local models, chat, saved Agents and reusable Studio
workflows into a browser on your computer. Connect approved Python Functions,
schedule work, inspect execution and resource usage, and use the same tools from
your own applications through the Python SDK, MCP and a scoped Model API.

splime turns trusted Python functions into versioned, portable **nodes** that can be
reused across projects and executed locally or remotely. You publish a function to a
private library once, then any project can call it by name, run it where the data or the
hardware lives, and read back the result and artifacts — without copying code or
redeploying.

- **Python-first.** Plain Python functions and pipelines, no DSL to learn.
- **Reuse-first.** Publish once, call by name from anywhere.
- **Private-team-first.** Your own libraries and workers, with explicit ownership and scoped access.
- **Local or remote.** The same call runs on your machine during development, or on a private worker that has the data, the GPU, or the credentials.

The SDK also provides versioned private libraries and remote workers. Public Hub
offers exact signed Functions and portable Agent/Workflow recipes, with explicit
local review and approval before execution.

---

## Requirements

- Python **3.13+**
- macOS or Linux for daemon workers and Personal; Windows is unsupported in this release.

## Install

```bash
python3.13 -m pip install "splime==0.7.3"
```

The distribution is named `splime`; the Python import package is `spl`.

## Personal quickstart

After installation, run:

```bash
splime-personal
```

Personal opens your browser and stores its data in `~/splime-personal` by default.
Choose a compatible model and its runtime placement during setup. Model weights
and optional task runtimes are installed only when you explicitly request them.
See the [Personal guide](PERSONAL.md) for Studio, Agents, schedules, custom models,
resource controls and application connections.

## Python SDK quickstart

**1. Start the local daemon** (it stores your objects and runs workers):

```bash
spl-daemon serve            # listens on http://127.0.0.1:8765 by default
```

**2. Publish a function and call it** — a plain `SPLClient()` is fully local and never
contacts a server:

```python
from spl import SPLClient
import sys

def daily_total(date: str) -> float:
    prices = {"2026-06-08": [11.0, 6.5, 24.5]}
    return sum(prices.get(date, []))

client = SPLClient()                       # local-first; no server contact
client.register_env("default", python=sys.executable)
client.publish(daily_total, name="daily_total")

result = client.call("daily_total", kwargs={"date": "2026-06-08"})
print(result.mode)     # "local"
print(result.output)   # 42.0  (.output always yields the plain value;
                       #  for pipelines .value keeps the raw port dict)
```

That is the whole loop: define a function, `publish` it as a versioned node, then `call`
it by name and get back the value (plus logs and any artifacts).

## Values across per-node runtimes

Pipeline edge adapters now carry non-JSON Python values across `native`,
`venv-subprocess`, and per-node `docker` boundaries. Select an explicit format
where more than one representation is possible:

```python
consumer = lift(use_array).bind(value=producer.as_format("npy"))
pipeline = consumer.render("array_pipeline").with_node_runtime("use_array", "venv-subprocess")
```

The producing side saves one canonical, checksummed artifact for each unique
save identity and the consuming side loads it in its own target environment.
A run-level adapter override takes precedence over `.as_format(...)`. Retained
runs record the exact save/load provenance and can resume from verified frozen
artifacts without rerunning the producer.

Plain JSON-compatible values keep the historical inline wire shape: no adapter
bundle, staging file, or artifact directory is created. Custom adapters must be
plain top-level save/load functions with statically recoverable source. Declare
every non-stdlib import as an exact distribution dependency so it is installed
and verified in each isolated target environment.

Artifact transport accepts stable regular files only and checks names, sizes,
SHA-256 digests, adapter identities, and format tags before loading. Current
limits are 256 MiB per input or output, 512 MiB aggregate inputs and outputs,
512 KiB for a custom adapter source bundle, and 1,024 adapter bindings. These
checks harden the transport boundary; they do not make trusted Python functions
safe to run as arbitrary untrusted code.

## Run it where the data lives

The same `call` becomes a remote run when you point it at a library, an owner, or a
target machine. This requires a connected splime server and a private worker; the local
daemon builds the declared dependency environment on the worker before executing.

```python
client = SPLClient(user_token="…", machine_token="…")   # connect the daemon to your server

result = client.call(
    "daily_total",
    kwargs={"date": "2026-06-08"},
    target_machine="gpu-box",        # hand the run to a private worker
)
print(result.mode)    # "server"
```

`SPLClient()` without tokens stays entirely local — connecting to a server is always
optional.

## Libraries

Libraries group versioned objects and control who can see and run them. Creating and
curating libraries uses a server-connected client:

```python
client.library.create("risk", display_name="Risk", visibility="private")
client.publish(risk_score, name="risk_score", library="risk")

# Grant scoped access to a teammate
client.library.grant("risk", "analyst1", scopes=["metadata:read", "objects:read", "execute"])
```

A library can also reference a live object from another library (`add_reference`, follows
`latest`) or take an owned snapshot with provenance (`copy_object`).

## Security & trust

splime runs code that you publish on purpose, on machines you control. It is built around:

- **explicit ownership** of every published object,
- **scoped access** grants per library (read metadata, read objects, execute),
- **private worker topology** — the server coordinates, your own workers execute,
- **dependency environments** built by the daemon before a run,
- **metadata-only central telemetry by default** — local inputs, results,
  error details, streams, and artifact bodies stay on the machine; diagnostic
  adds only redacted/truncated error and stdout/stderr text, while full also
  opts in to redacted inputs, results, and supported text artifacts,
- an **auditable run history**.

Credentialed central-server traffic requires a direct HTTPS endpoint and never
follows redirects. Loopback HTTP remains available for local development; the
only other plaintext path is the exact Docker callback carrying only a scoped
run capability.

Native and `venv-subprocess` runtimes execute trusted code under the
conductor's OS identity—the daemon user for daemon-managed runs. A virtual
environment separates dependencies and a subprocess separates execution, but
neither is an OS sandbox. Docker or a deliberately separate OS identity is
required when code must not read same-UID daemon files. Docker provides the
configured process/filesystem boundary, subject to its mounts and network
options and to trust in the Docker daemon and host.

Scoped callback capabilities limit the authority intentionally passed over the
worker protocol. They do not protect against arbitrary same-UID file reads and
do not turn a native or virtual-environment worker into a sandbox.

Docker object runs use one container per run by default and mount only that
run's writable directory. Warm pooling is explicitly opt-in with
`spl-daemon serve --docker-pool-enabled --docker-pool-size N`; pooled
containers share all runs for that daemon and are suitable only for
single-tenant, mutually trusting workloads. One process also exclusively locks
each daemon home before opening its database or publishing its endpoint.

## How it fits together

| Piece | What it does |
| --- | --- |
| `spl.core` | Serializes Python functions and pipelines to a portable SPL/YAML form. |
| `SPLClient` | The user-facing client: publish, call, manage libraries and runs. |
| `spl-daemon` | A local runtime that stores objects, builds environments, and executes workers. |

## Development

```bash
git clone https://github.com/yastrebovks/splime
cd splime
pip install -e '.[test]'
pytest
```

## Project status

Release **0.7.0**. See [release notes](docs/releases/release-notes-0.7.0.md) for features, trust boundaries and known limitations.

Alpha. The API may change between releases. Feedback and issues are welcome at
the [issue tracker](https://github.com/yastrebovks/splime/issues).

## Links

- Website: https://splime.io
- Source: https://github.com/yastrebovks/splime

## License

Licensed under the [Apache License 2.0](LICENSE).

For trusted local Python functions, native models and approved stdio tools, see [Personal on this computer](PERSONAL.md).

Personal and Console browser support: current and previous major Chrome/Edge,
Firefox including current ESR, and Safari on macOS/iOS; Chromium on Linux is
also supported. See [Personal browser policy](docs/local-ai/BROWSER_SUPPORT.md).
