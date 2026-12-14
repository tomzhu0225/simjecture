"""Hosted Writing (LaTeX & PDF) API with tenant isolation and lab_broker confinement."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import socket
import threading
import time
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from .. import writing_engine
from ..web._writing_api_comments import handle_writing_comments
from ..web._writing_api_documents import _list_writing_files
from ..web._writing_api_target import (
    WritingTarget,
    _download_url,
    _enrich_pages,
    _is_binary_sample,
    _sha256_file,
)
from ..web.application import WebApplicationError
from ..web.file_viewer import file_language
from ..writing.compiler import _choose_engine, parse_latex_log
from ..writing.paths import _atomic_write_bytes, _atomic_write_json, _state_root
from ..writing.pdf_render import _render_pdf_file_cached
from ..writing.types import (
    DEFAULT_RENDER_DPI,
    MAX_SNAPSHOT_PDF_BYTES,
    MAX_SOURCE_BYTES,
    WRITING_STATE_DIR,
)

_HOSTED_COMPILE_SEMAPHORE = threading.BoundedSemaphore(2)
_MAX_PROJECT_STORAGE_BYTES = 512 * 1024 * 1024
_MAX_BROKER_INPUT_BYTES = 64 * 1024 * 1024
_MAX_BROKER_INPUT_FILES = 512
_HOSTED_COMPILE_MAX_TIMEOUT = 60

_TEX_BROKER_DRIVER = """import json, os, shutil, subprocess, sys
from pathlib import Path

cfg = json.loads(Path(".simjecture-tex-job.json").read_text(encoding="utf-8"))
tex_rel = cfg["tex_relpath"]
engine_bin = cfg["engine_bin"]
engine_name = cfg["engine_name"]
timeout = int(cfg["timeout_seconds"])
tex_path = Path(tex_rel)
rel_build = "simjecture_tex_build"
build_dir = tex_path.parent / rel_build
build_dir.mkdir(parents=True, exist_ok=True)
env = os.environ.copy()
env.update({"openin_any": "p", "openout_any": "p", "shell_escape": "f"})
env["BIBINPUTS"] = ".:" + env.get("BIBINPUTS", "")
env["BSTINPUTS"] = ".:" + env.get("BSTINPUTS", "")
base_cmd = [
    engine_bin,
    "-no-shell-escape",
    "-interaction=nonstopmode",
    "-halt-on-error",
    "-file-line-error",
    f"-output-directory={rel_build}",
    tex_path.name,
]
out_parts, err_parts = [], []
rc = 0
ran_bib = False
for pass_idx in range(3):
    proc = subprocess.run(
        base_cmd, cwd=str(tex_path.parent), env=env,
        capture_output=True, text=True, timeout=timeout, check=False,
    )
    out_parts.append(proc.stdout or "")
    err_parts.append(proc.stderr or "")
    rc = proc.returncode
    if rc != 0:
        break
    aux = build_dir / f"{tex_path.stem}.aux"
    bcf = build_dir / f"{tex_path.stem}.bcf"
    if pass_idx == 0 and not ran_bib:
        if bcf.is_file() and cfg.get("biber_bin"):
            bp = subprocess.run(
                [cfg["biber_bin"], "--input-directory", rel_build,
                 "--output-directory", rel_build, tex_path.stem],
                cwd=str(tex_path.parent), env=env,
                capture_output=True, text=True, timeout=min(timeout, 30), check=False,
            )
            out_parts.append(bp.stdout or "")
            err_parts.append(bp.stderr or "")
            ran_bib = True
        elif aux.is_file() and cfg.get("bibtex_bin"):
            aux_txt = aux.read_text(encoding="utf-8", errors="replace")
            if "\\\\bibdata{" in aux_txt:
                bp = subprocess.run(
                    [cfg["bibtex_bin"], f"{rel_build}/{tex_path.stem}"],
                    cwd=str(tex_path.parent), env=env,
                    capture_output=True, text=True, timeout=min(timeout, 30), check=False,
                )
                out_parts.append(bp.stdout or "")
                err_parts.append(bp.stderr or "")
                ran_bib = True
    log_file = build_dir / f"{tex_path.stem}.log"
    log_txt = log_file.read_text(encoding="utf-8", errors="replace") if log_file.is_file() else ""
    needs_rerun = (pass_idx == 0 and ran_bib) or (
        "Rerun" in log_txt
        or "There were undefined" in log_txt
        or "undefined on input line" in log_txt
    )
    if not needs_rerun:
        break
out_dir = Path("tex_out")
out_dir.mkdir(exist_ok=True)
pdf_src = build_dir / f"{tex_path.stem}.pdf"
log_src = build_dir / f"{tex_path.stem}.log"
if pdf_src.is_file():
    shutil.copy2(pdf_src, out_dir / "output.pdf")
if log_src.is_file():
    (out_dir / "output.log").write_bytes(log_src.read_bytes()[-262144:])
(out_dir / "meta.json").write_text(json.dumps({
    "returncode": rc,
    "stdout": "\\n".join(out_parts)[-16384:],
    "stderr": "\\n".join(err_parts)[-16384:],
}), encoding="utf-8")
"""

_LATEXDIFF_BROKER_DRIVER = """import json, os, shutil, subprocess
from pathlib import Path

cfg = json.loads(Path(".simjecture-diff-job.json").read_text(encoding="utf-8"))
env = os.environ.copy()
env.update({"openin_any": "p", "openout_any": "p", "shell_escape": "f"})
out_dir = Path("diff_out")
out_dir.mkdir(exist_ok=True)
last_err = "error"
compiled_mode = None
for mode in ("UNDERLINE", "CFONT"):
    proc = subprocess.run(
        [cfg["perl_bin"], cfg["latexdiff_bin"], "--math-markup=whole",
         "--encoding=utf8", f"--type={mode}", ".simjecture-old.tex", ".simjecture-new.tex"],
        capture_output=True, text=True, timeout=30, check=False, env=env,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        last_err = (proc.stderr or "latexdiff failed").strip()[-300:]
        continue
    diff_tex = Path(cfg["tex_dir"]) / "simjecture_diff_tmp.tex"
    diff_tex.parent.mkdir(parents=True, exist_ok=True)
    diff_tex.write_text(proc.stdout, encoding="utf-8")
    build_dir = Path("simjecture_diff_build")
    build_dir.mkdir(exist_ok=True)
    cmd = [
        cfg["engine_bin"], "-no-shell-escape", "-interaction=nonstopmode",
        "-halt-on-error", "-file-line-error",
        f"-output-directory={build_dir.resolve()}", diff_tex.name,
    ]
    tp = subprocess.run(
        cmd, cwd=str(diff_tex.parent), env=env,
        capture_output=True, text=True, timeout=45, check=False,
    )
    pdf = build_dir / "simjecture_diff_tmp.pdf"
    if tp.returncode == 0 and pdf.is_file():
        shutil.copy2(pdf, out_dir / "diff.pdf")
        compiled_mode = mode
        break
    last_err = (tp.stderr or tp.stdout or "compile failed").strip()[-300:]
(out_dir / "meta.json").write_text(
    json.dumps({"compiled": compiled_mode is not None, "mode": compiled_mode, "error": last_err}),
    encoding="utf-8",
)
"""


def _broker_rpc(
    socket_path: str, command: str, files: dict[str, bytes], outputs: list[str], timeout: int
) -> tuple[dict[str, Any], dict[str, bytes]]:
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED) as zf:
        for rel, content in files.items():
            info = zipfile.ZipInfo(rel)
            info.external_attr = (0o100000 | 0o600) << 16
            info.compress_type = zipfile.ZIP_STORED
            zf.writestr(info, content)
    message = {
        "command": command,
        "inputs": base64.b64encode(archive.getvalue()).decode("ascii"),
        "outputs": outputs,
        "timeout": timeout,
    }
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(timeout + 30)
        client.connect(socket_path)
        client.sendall(json.dumps(message).encode("utf-8") + b"\n")
        with client.makefile("rb") as stream:
            response = json.loads(stream.readline(64 * 1024**2))
    if "error" in response:
        raise RuntimeError(str(response["error"]))
    extracted: dict[str, bytes] = {}
    raw_zip = base64.b64decode(response.pop("outputs"), validate=True)
    with zipfile.ZipFile(io.BytesIO(raw_zip)) as zf:
        for entry in zf.infolist():
            name = Path(entry.filename)
            if (
                name.is_absolute()
                or ".." in name.parts
                or not name.parts
                or "\x00" in entry.filename
                or any(part.startswith(".executor-") for part in name.parts)
            ):
                raise ValueError("Unsafe broker output path")
            extracted[name.as_posix()] = zf.read(entry)
    return response, extracted


def _collect_project_inputs(files_root: Path) -> dict[str, bytes]:
    collected: dict[str, bytes] = {}
    total = 0
    resolved_root = files_root.resolve()
    for path in sorted(files_root.rglob("*")):
        if len(collected) >= _MAX_BROKER_INPUT_FILES:
            break
        if path.is_symlink() or not path.is_file():
            continue
        rel = path.relative_to(files_root)
        if not rel.parts or rel.parts[0] == WRITING_STATE_DIR:
            continue
        if any(part.startswith(".executor-") for part in rel.parts):
            continue
        try:
            if not path.resolve().is_relative_to(resolved_root):
                continue
            size = path.stat().st_size
        except OSError:
            continue
        if size > MAX_SNAPSHOT_PDF_BYTES or total + size > _MAX_BROKER_INPUT_BYTES:
            continue
        collected[rel.as_posix()] = path.read_bytes()
        total += size
    return collected


def _compile_tex_via_broker(
    socket_path: str,
    files_root: Path,
    tex_relpath: str,
    *,
    engine: str,
    timeout_seconds: int,
    dpi: int,
) -> dict[str, Any]:
    tex_path, clean_tex = writing_engine.resolve_writing_path(
        files_root, tex_relpath, must_exist=True
    )
    if tex_path.suffix.lower() != ".tex":
        raise ValueError("Only .tex files can be compiled")
    if tex_path.stat().st_size > MAX_SOURCE_BYTES:
        raise ValueError("Source .tex file exceeds the 2 MiB compilation limit")
    source_text = tex_path.read_text(encoding="utf-8", errors="replace")
    tc = writing_engine.detect_writing_toolchain()
    chosen_name, chosen_bin = _choose_engine(source_text, engine, tc)
    started = time.monotonic()
    if not chosen_name or not chosen_bin:
        return {
            "ok": False,
            "engine": None,
            "tex_relpath": clean_tex,
            "pdf_relpath": None,
            "duration_ms": int((time.monotonic() - started) * 1000),
            "errors": [{"file": clean_tex, "line": None, "message": "No LaTeX engine available"}],
            "warnings": [],
            "log_excerpt": "",
            "page_count": 0,
            "sha256": None,
            "pages": [],
            "compiled_at": time.time(),
        }
    engines_map = tc.get("engines") or {}
    aux_map = tc.get("aux_tools") or {}
    files = _collect_project_inputs(files_root)
    files[".simjecture-tex-driver.py"] = _TEX_BROKER_DRIVER.encode("utf-8")
    files[".simjecture-tex-job.json"] = json.dumps(
        {
            "tex_relpath": clean_tex,
            "engine_name": chosen_name,
            "engine_bin": chosen_bin,
            "bibtex_bin": (engines_map.get("bibtex") or aux_map.get("bibtex") or {}).get("path"),
            "biber_bin": (engines_map.get("biber") or aux_map.get("biber") or {}).get("path"),
            "timeout_seconds": timeout_seconds,
        }
    ).encode("utf-8")
    resp, outputs = _broker_rpc(
        socket_path,
        "python .simjecture-tex-driver.py",
        files,
        ["tex_out/output.pdf", "tex_out/output.log", "tex_out/meta.json"],
        timeout=timeout_seconds,
    )
    meta = json.loads(outputs.get("tex_out/meta.json", b"{}").decode("utf-8", errors="replace"))
    log_text = outputs.get("tex_out/output.log", b"").decode("utf-8", errors="replace")
    stdout = str(meta.get("stdout") or resp.get("stdout") or "")
    stderr = str(meta.get("stderr") or resp.get("stderr") or "")
    rc = int(meta.get("returncode", resp.get("returncode", 1)))
    if resp.get("stop_reason") == "timeout":
        return {
            "ok": False,
            "engine": chosen_name,
            "tex_relpath": clean_tex,
            "pdf_relpath": None,
            "duration_ms": int((time.monotonic() - started) * 1000),
            "errors": [
                {
                    "file": clean_tex,
                    "line": None,
                    "message": f"Compilation timed out after {timeout_seconds}s",
                }
            ],
            "warnings": [],
            "log_excerpt": "",
            "page_count": 0,
            "sha256": None,
            "pages": [],
            "compiled_at": time.time(),
        }
    errors, warnings = parse_latex_log(log_text, stderr + "\n" + stdout)
    pdf_bytes = outputs.get("tex_out/output.pdf")
    excerpt = (stderr.strip() + "\n" + stdout.strip() + "\n" + log_text[-4000:]).strip()[-8000:]
    if rc != 0 or not pdf_bytes or len(pdf_bytes) > MAX_SNAPSHOT_PDF_BYTES:
        if not errors:
            msg = (
                "Compiled PDF exceeds 20 MiB limit"
                if pdf_bytes and len(pdf_bytes) > MAX_SNAPSHOT_PDF_BYTES
                else f"{chosen_name} exited with code {rc}"
            )
            errors.append({"file": clean_tex, "line": None, "message": msg})
        return {
            "ok": False,
            "engine": chosen_name,
            "tex_relpath": clean_tex,
            "pdf_relpath": None,
            "duration_ms": int((time.monotonic() - started) * 1000),
            "errors": errors,
            "warnings": warnings,
            "log_excerpt": excerpt,
            "page_count": 0,
            "sha256": None,
            "pages": [],
            "compiled_at": time.time(),
        }
    pdf_rel = str(Path(clean_tex).with_suffix(".pdf").as_posix())
    pdf_dest, clean_pdf = writing_engine.resolve_writing_path(files_root, pdf_rel, must_exist=False)
    _atomic_write_bytes(pdf_dest, pdf_bytes)
    pdf_sha = hashlib.sha256(pdf_bytes).hexdigest()
    rendered = (
        _render_pdf_file_cached(files_root, pdf_dest, dpi=dpi)
        if tc["can_render_pdf"]
        else {"page_count": 0, "sha256": pdf_sha, "pages": []}
    )
    return {
        "ok": True,
        "engine": chosen_name,
        "tex_relpath": clean_tex,
        "pdf_relpath": clean_pdf,
        "out_of_tree": False,
        "duration_ms": int((time.monotonic() - started) * 1000),
        "errors": errors,
        "warnings": warnings,
        "log_excerpt": excerpt,
        "page_count": rendered["page_count"],
        "sha256": pdf_sha,
        "pages": rendered["pages"],
        "compiled_at": time.time(),
    }


def _try_latexdiff_via_broker(
    socket_path: str,
    files_root: Path,
    old_file: Path,
    new_file: Path,
    tex_relpath: str,
    tc: dict[str, Any],
) -> dict[str, Any]:
    if not tc.get("can_latexdiff"):
        return {
            "available": False,
            "used": False,
            "compiled": False,
            "reason": "latexdiff/perl not installed; using built-in word-level diff",
        }
    old_bytes = old_file.read_bytes()
    new_bytes = new_file.read_bytes()
    diff_hash = hashlib.sha256(old_bytes + b"\0" + new_bytes).hexdigest()[:16]
    diff_dir = _state_root(files_root) / "diffs" / diff_hash
    diff_pdf = diff_dir / "diff.pdf"
    meta_path = diff_dir / "meta.json"
    if diff_pdf.is_file() and meta_path.is_file():
        try:
            cached = json.loads(meta_path.read_text(encoding="utf-8"))
            if cached.get("diff_hash") == diff_hash and cached.get("compiled") is True:
                rendered = _render_pdf_file_cached(files_root, diff_pdf, dpi=DEFAULT_RENDER_DPI)
                return {
                    "available": True,
                    "used": True,
                    "compiled": True,
                    "mode": cached.get("mode", "UNDERLINE"),
                    "render_key": rendered.get("sha256"),
                    "page_count": rendered.get("page_count", 0),
                    "pages": rendered.get("pages", []),
                }
        except (OSError, ValueError):
            pass
    new_text = new_bytes.decode("utf-8", errors="replace")
    chosen_name, chosen_bin = _choose_engine(new_text, "auto", tc)
    if not chosen_name or not chosen_bin:
        return {"available": True, "used": True, "compiled": False}
    files = _collect_project_inputs(files_root)
    files[".simjecture-diff-driver.py"] = _LATEXDIFF_BROKER_DRIVER.encode("utf-8")
    files[".simjecture-old.tex"] = old_bytes
    files[".simjecture-new.tex"] = new_bytes
    tex_parent = Path(tex_relpath).parent.as_posix()
    files[".simjecture-diff-job.json"] = json.dumps(
        {
            "perl_bin": tc["diff_tools"]["perl"]["path"],
            "latexdiff_bin": tc["diff_tools"]["latexdiff"]["path"],
            "engine_bin": chosen_bin,
            "tex_dir": "." if tex_parent in {"", "."} else tex_parent,
        }
    ).encode("utf-8")
    _, outputs = _broker_rpc(
        socket_path,
        "python .simjecture-diff-driver.py",
        files,
        ["diff_out/diff.pdf", "diff_out/meta.json"],
        timeout=_HOSTED_COMPILE_MAX_TIMEOUT,
    )
    meta = json.loads(outputs.get("diff_out/meta.json", b"{}").decode("utf-8", errors="replace"))
    pdf_bytes = outputs.get("diff_out/diff.pdf")
    if meta.get("compiled") and pdf_bytes and len(pdf_bytes) <= MAX_SNAPSHOT_PDF_BYTES:
        diff_dir.mkdir(parents=True, exist_ok=True)
        _atomic_write_bytes(diff_pdf, pdf_bytes)
        mode = str(meta.get("mode") or "UNDERLINE")
        _atomic_write_json(meta_path, {"diff_hash": diff_hash, "mode": mode, "compiled": True})
        rendered = _render_pdf_file_cached(files_root, diff_pdf, dpi=DEFAULT_RENDER_DPI)
        return {
            "available": True,
            "used": True,
            "compiled": True,
            "mode": mode,
            "render_key": rendered.get("sha256"),
            "page_count": rendered.get("page_count", 0),
            "pages": rendered.get("pages", []),
        }
    return {
        "available": True,
        "used": True,
        "compiled": False,
        "reason": f"latexdiff output failed to compile ({tex_relpath}): {meta.get('error', '')}",
    }


def _resolve_hosted_target(
    workspace: Any,
    organization: Any,
    *,
    project_id: str | None,
    scope: str | None = None,
    root: str | None = None,
) -> WritingTarget:
    req_scope = (scope or "").strip().lower()
    if req_scope not in {"", "conversation"}:
        raise ValueError("Hosted writing operates within a conversation")
    req_root = (root or "").strip()
    if req_root and req_root != "conversation":
        raise PermissionError("Linked folders are not supported in hosted workspaces")
    pid = (project_id or "").strip()
    if not pid:
        raise ValueError("Specify a project_id")
    from .showcase import is_showcase_id

    if is_showcase_id(pid):
        return workspace.showcase.writing_target(pid)
    conv = organization.conversation(pid)
    files_root = workspace.files_root(conv["id"])
    return WritingTarget(
        scope="conversation",
        target_id=conv["id"],
        name=str(conv.get("name") or conv["id"]),
        root_dir=files_root.parent,
        files_root=files_root,
        member_conversations=((conv["id"], files_root.parent),),
        root_id="conversation",
        root_label="Conversation files",
        state_root=None,
        mode="rw",
        is_linked=False,
        is_git=False,
        build_in_place=True,
    )


def _check_storage_budget(files_root: Path, added_bytes: int = 0) -> None:
    used = 0
    for p in files_root.rglob("*"):
        if p.is_symlink():
            continue
        try:
            if p.is_file():
                used += p.stat().st_size
        except OSError:
            continue
    if used + added_bytes > _MAX_PROJECT_STORAGE_BYTES:
        raise ValueError("Project storage limit reached (512 MiB max)")


class _HostedCommentsAdapter:
    """Tenant-scoped shim providing ``directory()`` for ``handle_writing_comments``."""

    def __init__(self, target: WritingTarget) -> None:
        self._target = target

    def directory(self, project_id: str) -> Path:
        if project_id != self._target.target_id:
            raise LookupError("Project not found")
        return self._target.root_dir


def _hosted_discover_artifacts(
    workspace: Any, target: WritingTarget, owner: str, space: str
) -> list[dict[str, Any]]:
    from .showcase import is_showcase_id

    if is_showcase_id(target.target_id):
        return workspace.showcase.writing_artifacts(target.target_id, space=space)
    artifacts: list[dict[str, Any]] = []
    project = workspace.require_project(target.target_id, owner)
    for job in project.get("jobs") or []:
        for sim in workspace.simulations(job):
            sim_id = str(sim.get("id") or "")
            for f in sim.get("files") or []:
                rel = str(f.get("path") or f.get("name") or "")
                if not rel:
                    continue
                q = urlencode({"id": target.target_id, "simulation": sim_id, "path": rel})
                artifacts.append(
                    {
                        "id": f"sim:{sim_id}:{rel}",
                        "source": "simulation",
                        "simulation": sim_id,
                        "path": rel,
                        "name": Path(rel).name,
                        "bytes": int(f.get("size") or 0),
                        "download_url": f"/api/workspace/simulation-file?{q}",
                    }
                )
                if len(artifacts) >= 120:
                    return artifacts
    return artifacts


def hosted_writing_get(
    workspace: Any,
    space: str,
    endpoint: str,
    query: dict[str, str],
    owner: str,
    organization: Any,
) -> Any:
    if endpoint == "status":
        refresh = query.get("refresh") in {"1", "true", "yes"}
        tc = writing_engine.detect_writing_toolchain(force_refresh=refresh)
        return tc | {"plugin_id": "writing", "enabled": True, "hosted": True}
    target = _resolve_hosted_target(
        workspace,
        organization,
        project_id=query.get("project_id") or query.get("id"),
        scope=query.get("scope"),
        root=query.get("root"),
    )
    if endpoint == "snapshots":
        tc = writing_engine.detect_writing_toolchain()
        return {
            "project_id": target.target_id,
            "scope": target.scope,
            "enabled": True,
            "can_latexdiff": bool(tc.get("can_latexdiff")),
            "snapshots": writing_engine.list_snapshots(target.files_root),
        }
    if endpoint == "workspace":
        files = _list_writing_files(target, space)
        return {
            "project_id": target.target_id,
            "scope": target.scope,
            "root": target.root_id,
            "root_label": target.root_label,
            "mode": target.mode,
            "is_git": False,
            "is_linked": False,
            "build_in_place": True,
            "also_editing": [],
            "name": target.name,
            "enabled": True,
            "toolchain": writing_engine.detect_writing_toolchain(),
            "files": files,
            "active_tex_candidates": [f["path"] for f in files if f["is_tex"]],
            "artifacts": _hosted_discover_artifacts(workspace, target, owner, space),
            "snapshots": writing_engine.list_snapshots(target.files_root),
            "ledger": writing_engine.load_ledger(target.files_root),
            "templates": writing_engine.list_templates(),
        }
    if endpoint == "file":
        rel_path = query.get("path") or ""
        resolved, clean_path = writing_engine.resolve_writing_path(
            target.files_root, rel_path, must_exist=True
        )
        stat = resolved.stat()
        if stat.st_size > MAX_SOURCE_BYTES:
            raise ValueError(f"File exceeds the {MAX_SOURCE_BYTES // (1024 * 1024)} MiB limit")
        raw = resolved.read_bytes()
        if _is_binary_sample(raw):
            raise ValueError("Binary files cannot be opened in the text editor")
        return {
            "project_id": target.target_id,
            "scope": target.scope,
            "root": target.root_id,
            "root_label": target.root_label,
            "mode": target.mode,
            "is_git": False,
            "also_editing": [],
            "path": clean_path,
            "name": resolved.name,
            "bytes": len(raw),
            "mtime": stat.st_mtime,
            "sha256": hashlib.sha256(raw).hexdigest(),
            "language": file_language(clean_path),
            "editable": target.mode != "ro",
            "content": raw.decode("utf-8", errors="replace"),
        }
    if endpoint == "pdf-page":
        return _resolve_hosted_pdf_page(workspace, target, query, owner)
    raise LookupError("Workspace writing endpoint not found")


def _resolve_hosted_pdf_page(
    workspace: Any, target: WritingTarget, query: dict[str, str], owner: str
) -> tuple[Path, str]:
    raw_page = query.get("page") or "1"
    try:
        page = int(raw_page)
    except ValueError as error:
        raise ValueError("page must be a positive integer") from error
    render_key = query.get("render_key")
    if render_key:
        png_path = writing_engine.get_render_artifact_path(target.files_root, render_key, page)
        return png_path, f"page_{page:03d}.png"
    rel_path = query.get("path") or ""
    if not rel_path:
        raise ValueError("Specify path or render_key for PDF page preview")
    if target.mode == "ro":
        # Read-only showcase bundles never render/write on demand; serve pre-rendered cache only.
        pdf_path, _ = writing_engine.resolve_writing_path(
            target.files_root, rel_path, must_exist=True
        )
        if pdf_path.suffix.lower() != ".pdf":
            raise ValueError("Only .pdf files can be rendered")
        cached_sha = _sha256_file(pdf_path)
        try:
            png_path = writing_engine.get_render_artifact_path(
                target.files_root, cached_sha, page
            )
        except ValueError as error:
            raise LookupError("Pre-rendered PDF page not found") from error
        return png_path, f"page_{page:03d}.png"
    raw_dpi = query.get("dpi")
    if raw_dpi:
        try:
            dpi = max(72, min(300, int(raw_dpi)))
        except (TypeError, ValueError) as error:
            raise ValueError("dpi must be an integer") from error
    else:
        dpi = DEFAULT_RENDER_DPI
    source = (query.get("source") or "files").strip()
    prefer_compiled = query.get("compiled") in {"1", "true"}
    with workspace._upload_lock(target.target_id):
        if source == "simulation":
            sim_id = query.get("simulation") or ""
            job_id, _, exp_id = sim_id.partition(".")
            if not job_id or not exp_id:
                raise ValueError("Specify a simulation for simulation PDF previews")
            job = workspace.require_job(job_id, owner)
            if job["project"] != target.target_id:
                raise LookupError("Simulation not found")
            pdf_path = workspace.artifact(
                job_id, f"experiments/{exp_id}/workspace/{rel_path}", owner
            )
            if pdf_path.suffix.lower() != ".pdf":
                raise ValueError("Only .pdf files can be rendered")
            meta = _render_pdf_file_cached(target.files_root, pdf_path, dpi=dpi)
            if not meta.get("ok"):
                raise ValueError(meta.get("error") or "Unable to render PDF")
            png_path = writing_engine.get_render_artifact_path(
                target.files_root, meta["sha256"], page
            )
            return png_path, f"page_{page:03d}.png"
        png_path = writing_engine.get_rendered_pdf_page(
            target.files_root, rel_path, page, dpi=dpi, prefer_compiled=prefer_compiled
        )
    return png_path, f"page_{page:03d}.png"


def _save_hosted_file(
    workspace: Any, target: WritingTarget, payload: dict[str, Any]
) -> dict[str, Any]:
    with workspace._upload_lock(target.target_id):
        template_id = payload.get("template_id")
        if template_id:
            _check_storage_budget(target.files_root, 128 * 1024)
            created = writing_engine.create_from_template(
                target.files_root,
                str(template_id),
                payload.get("filename") or payload.get("path"),
                overwrite=bool(payload.get("overwrite", False)),
            )
            resolved, clean_path = writing_engine.resolve_writing_path(
                target.files_root, created["path"], must_exist=True
            )
            return created | {
                "project_id": target.target_id,
                "scope": target.scope,
                "root": target.root_id,
                "name": resolved.name,
                "mtime": resolved.stat().st_mtime,
                "language": file_language(clean_path),
                "created": True,
            }
        rel_path = payload.get("path")
        content = payload.get("content")
        if not isinstance(rel_path, str) or not rel_path.strip():
            raise ValueError("Specify path or template_id")
        if not isinstance(content, str):
            raise ValueError("content must be a string")
        raw = content.encode("utf-8")
        if len(raw) > MAX_SOURCE_BYTES:
            raise ValueError(f"File content exceeds {MAX_SOURCE_BYTES // (1024 * 1024)} MiB limit")
        resolved, clean_path = writing_engine.resolve_writing_path(
            target.files_root, rel_path, must_exist=False
        )
        existed = resolved.is_file()
        base_sha = payload.get("base_sha256")
        if base_sha is None:
            base_sha = payload.get("expected_sha256")
        if base_sha is not None and str(base_sha).strip():
            current_sha = _sha256_file(resolved) if existed else None
            current_mtime = resolved.stat().st_mtime if existed else None
            if current_sha != str(base_sha).strip():
                raise WebApplicationError(
                    "conflict",
                    status=409,
                    payload={
                        "error": "conflict",
                        "current_sha256": current_sha,
                        "current_mtime": current_mtime,
                    },
                )
        existing_size = resolved.stat().st_size if existed else 0
        _check_storage_budget(target.files_root, max(0, len(raw) - existing_size))
        _atomic_write_bytes(resolved, raw)
        stat = resolved.stat()
    return {
        "project_id": target.target_id,
        "scope": target.scope,
        "root": target.root_id,
        "path": clean_path,
        "name": resolved.name,
        "bytes": len(raw),
        "mtime": stat.st_mtime,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "language": file_language(clean_path),
        "created": not existed,
        "content": content,
    }


def _insert_hosted_artifact(
    workspace: Any, target: WritingTarget, payload: dict[str, Any], owner: str
) -> dict[str, Any]:
    source = str(payload.get("source") or "simulation").strip()
    rel_path = str(payload.get("path") or "").strip()
    if not rel_path:
        raise ValueError("Specify artifact path to insert")
    if source == "simulation":
        sim_id = str(payload.get("simulation") or "").strip()
        job_id, _, exp_id = sim_id.partition(".")
        if not job_id or not exp_id:
            raise ValueError("Specify simulation ID")
        job = workspace.require_job(job_id, owner)
        if job["project"] != target.target_id:
            raise LookupError("Simulation not found")
        src_path = workspace.artifact(job_id, f"experiments/{exp_id}/workspace/{rel_path}", owner)
    else:
        src_path, _ = writing_engine.resolve_writing_path(
            target.files_root, rel_path, must_exist=True
        )
    if src_path.stat().st_size > MAX_SNAPSHOT_PDF_BYTES:
        raise ValueError("Artifact exceeds 20 MiB limit")
    raw = src_path.read_bytes()
    if len(raw) > MAX_SNAPSHOT_PDF_BYTES:
        raise ValueError("Artifact exceeds 20 MiB limit")
    dest_name = str(payload.get("dest") or f"figures/{src_path.name}").strip()
    dest_path, clean_dest = writing_engine.resolve_writing_path(
        target.files_root, dest_name, must_exist=False
    )
    with workspace._upload_lock(target.target_id):
        _check_storage_budget(target.files_root, len(raw))
        _atomic_write_bytes(dest_path, raw)
    return {
        "project_id": target.target_id,
        "scope": target.scope,
        "path": clean_dest,
        "bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
    }


def hosted_writing_post(
    workspace: Any,
    space: str,
    endpoint: str,
    payload: dict[str, Any],
    owner: str,
    organization: Any,
) -> dict[str, Any]:
    if endpoint == "plugin":
        raise PermissionError("Writing plugin availability is managed by the host")
    target = _resolve_hosted_target(
        workspace,
        organization,
        project_id=payload.get("project_id") or payload.get("id"),
        scope=payload.get("scope"),
        root=payload.get("root"),
    )
    from .showcase import is_showcase_id

    if is_showcase_id(target.target_id):
        if endpoint == "diff":
            tex_path = payload.get("path") or payload.get("tex_relpath") or ""
            snapshot = (
                payload.get("snapshot")
                or payload.get("snapshot_name")
                or payload.get("against")
                or ""
            )
            if not isinstance(tex_path, str) or not tex_path.strip():
                raise ValueError("Specify path to diff")
            if not isinstance(snapshot, str) or not snapshot.strip():
                raise ValueError("Specify snapshot name to diff against")
            return workspace.showcase.writing_diff(
                target.target_id, tex_path, snapshot, space=space
            )
        raise PermissionError(
            "This showcase project is read-only. Copy it to your workspace to edit or compile."
        )
    if endpoint == "file":
        return _save_hosted_file(workspace, target, payload)
    if endpoint == "seed-sample":
        with workspace._upload_lock(target.target_id):
            _check_storage_budget(target.files_root, 256 * 1024)
            seeded = writing_engine.seed_sample_paper(
                target.files_root, overwrite=bool(payload.get("overwrite", False))
            )
        return seeded | {
            "project_id": target.target_id,
            "scope": target.scope,
            "root": target.root_id,
            "snapshots": writing_engine.list_snapshots(target.files_root),
        }
    if endpoint == "snapshot":
        name = str(payload.get("name") or "").strip()
        desc = str(payload.get("description") or "")[:400]
        with workspace._upload_lock(target.target_id):
            _check_storage_budget(target.files_root, 1024 * 1024)
            manifest = writing_engine.create_snapshot(
                target.files_root,
                name,
                description=desc,
                overwrite=bool(payload.get("overwrite", False)),
            )
        return {
            "project_id": target.target_id,
            "scope": target.scope,
            "root": target.root_id,
            "snapshot": manifest,
            "snapshots": writing_engine.list_snapshots(target.files_root),
        }
    if endpoint == "comments":
        adapter = _HostedCommentsAdapter(target)
        clean_payload = {
            **payload,
            "project_id": target.target_id,
            "collection_id": None,
            "scope": "conversation",
            "root": None,
        }
        with workspace._upload_lock(target.target_id):
            if str(payload.get("action") or "").strip().lower() == "scaffold_response_letter":
                _check_storage_budget(target.files_root, 256 * 1024)
            return handle_writing_comments(adapter, clean_payload)
    if endpoint == "insert-artifact":
        return _insert_hosted_artifact(workspace, target, payload, owner)
    cfg = workspace.settings()
    use_broker = bool(cfg.get("executor_qualified") and cfg.get("executor_socket"))
    if endpoint == "compile":
        tex_path = payload.get("path") or payload.get("tex_relpath") or ""
        if not isinstance(tex_path, str) or not tex_path.strip():
            raise ValueError("Specify path of a .tex file to compile")
        engine = str(payload.get("engine") or "auto")
        try:
            raw_dpi = payload.get("dpi")
            dpi = max(
                72,
                min(300, int(raw_dpi if raw_dpi not in (None, "") else DEFAULT_RENDER_DPI)),
            )
            raw_timeout = payload.get("timeout_seconds")
            timeout = max(
                5,
                min(
                    _HOSTED_COMPILE_MAX_TIMEOUT,
                    int(raw_timeout if raw_timeout not in (None, "") else 60),
                ),
            )
        except (TypeError, ValueError) as error:
            raise ValueError("Invalid compile numeric parameter") from error
        with _HOSTED_COMPILE_SEMAPHORE:
            if use_broker:
                result = _compile_tex_via_broker(
                    str(cfg["executor_socket"]),
                    target.files_root,
                    tex_path,
                    engine=engine,
                    timeout_seconds=timeout,
                    dpi=dpi,
                )
            else:
                result = writing_engine.compile_tex(
                    target.files_root,
                    tex_path,
                    engine=engine,
                    timeout_seconds=timeout,
                    render_pages=True,
                    dpi=dpi,
                    build_in_place=True,
                )
        pdf_rel = result.get("pdf_relpath")
        pages = _enrich_pages(
            target,
            result.get("pages") or [],
            space,
            path=pdf_rel,
            default_render_key=result.get("sha256"),
            dpi=dpi,
        )
        return result | {
            "project_id": target.target_id,
            "scope": target.scope,
            "root": target.root_id,
            "pages": pages,
            "pdf_download_url": _download_url(target, pdf_rel, space) if pdf_rel else None,
        }
    if endpoint == "diff":
        tex_path = payload.get("path") or payload.get("tex_relpath") or ""
        snapshot = (
            payload.get("snapshot") or payload.get("snapshot_name") or payload.get("against") or ""
        )
        if not isinstance(tex_path, str) or not tex_path.strip():
            raise ValueError("Specify path to diff")
        if not isinstance(snapshot, str) or not snapshot.strip():
            raise ValueError("Specify snapshot name to diff against")
        if snapshot == "git:HEAD":
            raise ValueError("Git diffs are not available in hosted workspaces")
        want_latexdiff = bool(payload.get("compile_latexdiff", True))
        want_visual = bool(payload.get("include_visual_diff", True))
        result = writing_engine.diff_against_snapshot(
            target.files_root,
            tex_path,
            snapshot,
            compile_latexdiff=(want_latexdiff and not use_broker),
            include_visual_diff=want_visual,
        )
        if want_latexdiff and use_broker:
            new_path, clean_rel = writing_engine.resolve_writing_path(
                target.files_root, tex_path, must_exist=True
            )
            snap_dir = _state_root(target.files_root) / "snapshots" / snapshot
            old_path = (snap_dir / "files" / clean_rel).resolve()
            if old_path.is_file() and old_path.is_relative_to((snap_dir / "files").resolve()):
                tc = writing_engine.detect_writing_toolchain()
                with _HOSTED_COMPILE_SEMAPHORE:
                    result["latexdiff"] = _try_latexdiff_via_broker(
                        str(cfg["executor_socket"]),
                        target.files_root,
                        old_path,
                        new_path,
                        clean_rel,
                        tc,
                    )
        ld = dict(result.get("latexdiff") or {})
        if ld.get("pages"):
            ld["pages"] = _enrich_pages(
                target, ld["pages"], space, default_render_key=ld.get("render_key")
            )
        vd = dict(result.get("visual_diff") or {})
        if vd.get("pages"):
            vd["pages"] = _enrich_pages(
                target, vd["pages"], space, default_render_key=vd.get("render_key")
            )
        return result | {
            "project_id": target.target_id,
            "scope": target.scope,
            "root": target.root_id,
            "latexdiff": ld,
            "visual_diff": vd,
        }
    raise LookupError("Workspace writing endpoint not found")
