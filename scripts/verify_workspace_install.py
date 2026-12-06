"""Install a release bundle in a fresh HOME and verify its GUI without an agent/API key."""

from __future__ import annotations

import argparse
import functools
import json
import os
import shutil
import socket
import subprocess
import threading
import time
import urllib.request
from html.parser import HTMLParser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlencode


class _AssetReferenceParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.assets: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for attr, value in attrs:
            if attr in ("src", "href") and value and value.startswith("/assets/"):
                self.assets.append(value.split("#", 1)[0])


def verify(release: Path, destination: Path, uv_cache_dir: Path | None = None) -> None:
    destination.mkdir(parents=True, exist_ok=False)
    home = destination / "home"
    home.mkdir()
    # Run outside the checkout: otherwise the installer discovers pyproject.toml
    # above dist/install.sh and silently skips downloading/verifying the bundle.
    bootstrap = destination / "bootstrap"
    bootstrap.mkdir()
    installer = bootstrap / "install.sh"
    shutil.copyfile(release / "install.sh", installer)
    cache_dir = uv_cache_dir if uv_cache_dir is not None else destination / "cache"
    env = {
        "HOME": str(home),
        "PATH": "/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "UV_CACHE_DIR": str(cache_dir),
        "UV_NO_CONFIG": "1",
        "SIMJECTURE_INSTALL_DIR": str(home / "simjecture"),
    }
    # Honor network routing only; never copy CLI credentials or model API settings.
    for name in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
    ):
        if name in os.environ:
            env[name] = os.environ[name]
    requested_assets = set()

    class ReleaseHandler(SimpleHTTPRequestHandler):
        def do_GET(self):
            requested_assets.add(self.path)
            super().do_GET()

    handler = functools.partial(ReleaseHandler, directory=str(release))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    ).start()
    env["SIMJECTURE_RELEASE_BASE"] = f"http://127.0.0.1:{server.server_port}"
    print(f"Testing fresh-home installation in {destination}", flush=True)
    try:
        with (destination / "install.log").open("w") as log:
            subprocess.run(
                ["bash", str(installer), "--no-start", "--no-system-packages"],
                env=env,
                cwd=home,
                stdout=log,
                stderr=subprocess.STDOUT,
                check=True,
                timeout=900,
            )
    finally:
        server.shutdown()
        server.server_close()
    if "/SHA256SUMS" not in requested_assets or not any(
        path.endswith("-workspace.tar.gz") for path in requested_assets
    ):
        raise RuntimeError("Installer did not download the workspace bundle and checksums")
    install_log = (destination / "install.log").read_text(encoding="utf-8", errors="replace")
    if shutil.which("bwrap", path=env["PATH"]):
        if "Numerical execution: bubblewrap" not in install_log:
            raise RuntimeError(
                "Installer did not confirm Bubblewrap numerical execution in install.log"
            )
    elif (
        "Numerical execution:" not in install_log
        and "GUI available; numerical execution needs attention:" not in install_log
    ):
        raise RuntimeError(
            "Installer did not report numerical execution readiness in install.log"
        )
    root = home / "simjecture"
    version = (root / ".current-version").read_text().strip()
    app = root / "app" / version
    python = app / ".venv/bin/python"
    probe_specs = (
        (
            [
                str(python),
                "-c",
                "import pyvista as pv; "
                "grid = pv.ImageData(dimensions=(3,3,3)); "
                "assert grid.n_cells == 8; print('Installed PyVista:', pv.__version__)",
            ],
            home,
        ),
        (
            [
                str(python),
                "-c",
                "import h5py, mcp, pypdf, smolagents; "
                "from conjecture_solver.agent_skills import research_skills; "
                "assert 'flash-mhd' in research_skills()",
            ],
            app,
        ),
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with (destination / "server.log").open("w") as log:
        child = subprocess.Popen(
            [str(root / "start-workspace"), "--no-open", "--port", str(port)],
            env=env,
            cwd=home,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        probes = [subprocess.Popen(cmd, cwd=cwd, env=env) for cmd, cwd in probe_specs]
        try:
            url = f"http://127.0.0.1:{port}"
            deadline = time.monotonic() + 30
            while True:
                try:
                    with urllib.request.urlopen(
                        url + "/api/workspace/bootstrap", timeout=2
                    ) as response:
                        bootstrap = json.load(response)
                    break
                except OSError:
                    if child.poll() is not None or time.monotonic() >= deadline:
                        raise RuntimeError("Installed web server did not become ready") from None
                    time.sleep(0.05)
            assert bootstrap["projects"] == []
            assert not bootstrap["settings"]["api_configured"]
            assert bootstrap["knowledge_available"]
            with urllib.request.urlopen(url + "/api/bootstrap", timeout=2) as response:
                monitor_bootstrap = json.load(response)
            assert monitor_bootstrap["modes"] == ["minimal"]
            assert monitor_bootstrap["default_engine"] == "native"
            with urllib.request.urlopen(url + "/", timeout=10) as response:
                index_body = response.read()
                assert response.status == 200 and index_body
            asset_parser = _AssetReferenceParser()
            asset_parser.feed(index_body.decode("utf-8"))
            html_assets = list(dict.fromkeys(asset_parser.assets))
            assert "/assets/workspace.js" in html_assets and len(html_assets) >= 20, html_assets
            resources = list(
                dict.fromkeys(
                    [
                        *html_assets,
                        "/assets/workspace-theme.js",
                        "/assets/study-navigation.js",
                        "/assets/brand/simjecture-lockup-light.svg",
                        "/assets/brand/simjecture-lockup-dark.svg",
                        "/favicon.svg",
                        "/favicon.ico",
                        "/assets/workspace-monitor.js",
                        "/assets/workspace-knowledge.js",
                        "/assets/workspace-knowledge.css",
                        "/assets/vendor/webawesome-3.14.0/components/tab/tab.js",
                        "/api/workspace/tools",
                    ]
                )
            )
            for resource in resources:
                with urllib.request.urlopen(url + resource, timeout=10) as response:
                    assert response.status == 200 and response.read(), resource

            def post(endpoint, payload):
                request = urllib.request.Request(
                    url + "/api/workspace/" + endpoint,
                    data=json.dumps(payload).encode(),
                    headers={
                        "Content-Type": "application/json",
                        "X-Simjecture-Token": bootstrap["control_token"],
                    },
                )
                with urllib.request.urlopen(request, timeout=10) as response:
                    return json.load(response)

            references = home / "research-notes"
            references.mkdir()
            (references / "reference.md").write_text(
                "# Fresh install reference\nA magnetic diffusion installation sentinel.\n"
            )
            post("knowledge-source", {"path": str(references), "name": "Research notes"})
            conversation = post("projects", {"name": "Fresh conversation"})
            query = urlencode({"q": "sentinel", "conversation": conversation["id"]})
            deadline = time.monotonic() + 15
            while True:
                with urllib.request.urlopen(
                    url + "/api/workspace/knowledge-search?" + query, timeout=10
                ) as response:
                    matches = json.load(response)["results"]
                if matches:
                    break
                if time.monotonic() >= deadline:
                    raise RuntimeError("Installed knowledge library did not index the source")
                time.sleep(0.1)
            query = urlencode(
                {
                    "id": matches[0]["id"],
                    "revision": matches[0]["revision"],
                    "conversation": conversation["id"],
                }
            )
            with urllib.request.urlopen(
                url + "/api/workspace/knowledge-read?" + query, timeout=10
            ) as response:
                passage = json.load(response)
            assert "magnetic diffusion installation sentinel" in passage["text"]
            assert passage["evidence_status"] == "context_only"
            for proc in probes:
                returncode = proc.wait(timeout=60)
                if returncode != 0:
                    raise subprocess.CalledProcessError(returncode, proc.args)
        finally:
            for proc in probes:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5)
            if child.poll() is None:
                child.terminate()
            try:
                child.wait(timeout=15)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)
                raise
    result = dict(
        version=version,
        fresh_home=True,
        downloaded_workspace_bundle=True,
        agent_or_api_key_required=False,
        system_package_changes=False,
        gui=True,
        skill_resources=True,
        hdf5_reader=True,
        knowledge_library=True,
        minimal_only=True,
    )
    (destination / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release-dir", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--uv-cache-dir", type=Path, default=None)
    args = parser.parse_args()
    verify(
        args.release_dir.resolve(),
        args.work_dir.resolve(),
        uv_cache_dir=args.uv_cache_dir.resolve() if args.uv_cache_dir is not None else None,
    )
