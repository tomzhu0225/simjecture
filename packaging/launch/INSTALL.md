# Simjecture Linux launch package

This archive contains the Python distribution and local workspace launcher.
See `VERSION` and `CHANGELOG.md` for release details. The workspace installer
linked from the repository README can also provision Python on a fresh host.

**Requirements:** Linux or WSL2, Python 3.11+ with `venv`/`pip`, Bubblewrap
with user namespaces enabled, and internet access for Python dependencies.
Log in to your native agent CLI or configure an API endpoint in **Settings**
after launch.

```bash
sha256sum -c SHA256SUMS
bash setup.sh
bash launch.sh
```

Setup creates a local `.venv` with the workspace UI and dependencies.

For a headless study using your configured backend and model:

```bash
.venv/bin/simjecture study --campaign campaigns/example \
  --hypothesis-file hypothesis.txt --instructions-file instructions.md \
  --backend codex-glm --model glm-5.3 --wall-seconds 3600
```

`launch.sh` forwards arguments to `simjecture web`. To inspect an older record:

```bash
bash launch.sh /absolute/path/to/existing/campaign --read-only
```

Back up `campaigns/` before upgrading or moving this installation. Scientific
solvers and remote machines are configured separately from the workspace after
launch.
