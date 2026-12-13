"""Read-only curated showcase projects and on-demand cloning for hosted workspaces."""

from __future__ import annotations

import copy
import hashlib
import json
import re
import shutil
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from ..path_safety import resolve_contained_path
from ..research_service import ResearchService

SHOWCASE_PREFIX = "showcase:"
SHOWCASE_STUDY_PREFIX = "showcase-study:"
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_SAFE_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$")
_MAX_PROJECTION_CACHE = 16
_MAX_CLONE_BYTES = 48 * 1024 * 1024
_CLONE_SKIP_DIRS = frozenset({".simjecture_writing", "__pycache__", ".git", ".pytest_cache"})
_CLONE_SKIP_SUFFIXES = frozenset({".npz", ".ply", ".stl", ".olean", ".h5", ".hdf5", ".vtu"})


def is_showcase_id(value: Any) -> bool:
    """Return True when ``value`` is a syntactically valid ``showcase:<slug>`` identifier."""
    if not isinstance(value, str) or not value.startswith(SHOWCASE_PREFIX):
        return False
    return bool(_SLUG_RE.fullmatch(value[len(SHOWCASE_PREFIX) :]))


def is_showcase_study_id(value: Any) -> bool:
    """Return True for a valid ``showcase-study:<slug>[:<id>]`` identifier."""
    if not isinstance(value, str) or not value.startswith(SHOWCASE_STUDY_PREFIX):
        return False
    rest = value[len(SHOWCASE_STUDY_PREFIX) :]
    slug, _, study_name = rest.partition(":")
    if not _SLUG_RE.fullmatch(slug):
        return False
    return not study_name or bool(_SAFE_ID_RE.fullmatch(study_name))


def showcase_slug(identifier: str) -> str:
    """Extract and validate the slug from ``showcase:<slug>`` or raw ``<slug>``."""
    raw = (
        identifier[len(SHOWCASE_PREFIX) :] if identifier.startswith(SHOWCASE_PREFIX) else identifier
    )
    if not isinstance(raw, str) or not _SLUG_RE.fullmatch(raw):
        raise ValueError("Invalid showcase identifier")
    return raw


class ShowcaseLibrary:
    """Immutable server-side catalogue of curated Simjecture showcase projects."""

    def __init__(self, store: Any, settings_getter: Callable[[], dict[str, Any]]) -> None:
        self.store = store
        self._settings = settings_getter
        self._lock = threading.Lock()
        self._manifest_cache: (
            tuple[tuple[str, int, int, int] | None, list[dict[str, Any]]] | None
        ) = None
        self._projection_cache: OrderedDict[tuple[str, str], dict[str, Any]] = OrderedDict()

    def root(self) -> Path:
        cfg = self._settings()
        configured = cfg.get("showcase_dir")
        if isinstance(configured, str) and configured.strip():
            return Path(configured).expanduser()
        return Path(self.store.root) / "showcase"

    def _bundle_dir(self, identifier: str) -> Path:
        slug = showcase_slug(identifier)
        base = self.root().resolve()
        if not base.is_dir():
            raise LookupError("Showcase not found")
        target = resolve_contained_path(base, slug, allow_hidden=False)
        if not target.is_dir() or not (target / "project.json").is_file():
            raise LookupError("Showcase not found")
        return target

    def _read_json(self, path: Path) -> Any:
        return json.loads(path.read_text(encoding="utf-8"))

    def list_showcases(self) -> list[dict[str, Any]]:
        base = self.root()
        manifest_path = base / "manifest.json"
        try:
            st = manifest_path.stat()
            sig: tuple[str, int, int, int] | None = (
                str(manifest_path),
                st.st_ino,
                st.st_mtime_ns,
                st.st_size,
            )
        except OSError:
            with self._lock:
                self._manifest_cache = None
            return []
        with self._lock:
            cached = self._manifest_cache
            if cached is not None and cached[0] == sig:
                return copy.deepcopy(cached[1])
        try:
            raw = self._read_json(manifest_path)
        except (OSError, ValueError):
            return []
        entries = raw.get("showcases") if isinstance(raw, dict) else raw
        if not isinstance(entries, list):
            return []
        items: list[dict[str, Any]] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            slug = entry.get("slug")
            if not isinstance(slug, str) or not _SLUG_RE.fullmatch(slug):
                continue
            try:
                bundle = self._bundle_dir(slug)
            except (LookupError, ValueError):
                continue
            meta_path = bundle / "meta.json"
            meta = self._read_json(meta_path) if meta_path.is_file() else {}
            if not isinstance(meta, dict):
                meta = {}
            merged = dict(meta) | dict(entry)
            merged["slug"] = slug
            merged["id"] = f"{SHOWCASE_PREFIX}{slug}"
            merged["readonly"] = True
            items.append(merged)
        with self._lock:
            self._manifest_cache = (sig, copy.deepcopy(items))
        return items

    def has_showcase(self, identifier: Any) -> bool:
        if not is_showcase_id(identifier):
            return False
        try:
            self._bundle_dir(identifier)
            return True
        except (LookupError, ValueError):
            return False

    def _resolve_study_dir(self, campaign_id: str) -> tuple[str, Path, Path]:
        if not is_showcase_study_id(campaign_id):
            raise LookupError("Study not found")
        rest = campaign_id[len(SHOWCASE_STUDY_PREFIX) :]
        slug, _, sub = rest.partition(":")
        bundle = self._bundle_dir(slug)
        if sub:
            candidate = resolve_contained_path(bundle / "studies", sub, allow_hidden=False)
        else:
            candidate = bundle / "study"
        if not candidate.is_dir() or not (candidate / "research.json").is_file():
            raise LookupError("Study not found")
        return slug, bundle, candidate

    def has_study(self, campaign_id: Any) -> bool:
        if not is_showcase_study_id(campaign_id):
            return False
        try:
            self._resolve_study_dir(campaign_id)
            return True
        except (LookupError, ValueError):
            return False

    def _meta(self, identifier: str) -> dict[str, Any]:
        slug = showcase_slug(identifier)
        for item in self.list_showcases():
            if item["slug"] == slug:
                return item
        bundle = self._bundle_dir(slug)
        meta_path = bundle / "meta.json"
        meta = self._read_json(meta_path) if meta_path.is_file() else {}
        if not isinstance(meta, dict):
            meta = {}
        return meta | {"slug": slug, "id": f"{SHOWCASE_PREFIX}{slug}", "readonly": True}

    def files_root(self, identifier: str) -> Path:
        bundle = self._bundle_dir(identifier)
        root = bundle / "files"
        if not root.is_dir():
            raise LookupError("Showcase files not found")
        return root

    def project_files(self, identifier: str) -> list[dict[str, Any]]:
        root = self.files_root(identifier)
        rows: list[dict[str, Any]] = []
        for path in sorted(root.rglob("*")):
            if path.is_symlink() or not path.is_file():
                continue
            rel = path.relative_to(root).as_posix()
            if any(part.startswith(".") for part in Path(rel).parts):
                continue
            st = path.stat()
            rows.append(
                {
                    "name": rel,
                    "bytes": st.st_size,
                    "size": st.st_size,
                    "mtime": st.st_mtime,
                }
            )
        return rows

    def project_file(self, identifier: str, rel_path: str) -> Path:
        if not isinstance(rel_path, str) or not rel_path.strip():
            raise ValueError("Invalid file path")
        root = self.files_root(identifier).resolve()
        target = resolve_contained_path(root, rel_path, allow_hidden=False)
        if not target.is_file():
            raise LookupError("File not found")
        return target

    def _load_swarms(self, bundle: Path) -> list[dict[str, Any]]:
        swarms_dir = bundle / "swarms"
        if not swarms_dir.is_dir():
            return []
        records: list[dict[str, Any]] = []
        for path in sorted(swarms_dir.glob("*.json")):
            if path.is_symlink() or not path.is_file():
                continue
            try:
                data = self._read_json(path)
            except (OSError, ValueError):
                continue
            if isinstance(data, dict) and data.get("id"):
                records.append(data)
        return records

    def swarms(self, identifier: str) -> list[dict[str, Any]]:
        bundle = self._bundle_dir(identifier)
        return self._load_swarms(bundle)

    def swarm_detail(self, identifier: str, swarm_id: str) -> dict[str, Any]:
        if not isinstance(swarm_id, str) or not swarm_id.strip():
            raise LookupError("Swarm not found")
        for record in self.swarms(identifier):
            if str(record.get("id")) == swarm_id:
                return record
        raise LookupError("Swarm not found")

    def project(self, identifier: str, *, space: str = "personal") -> dict[str, Any]:
        del space
        bundle = self._bundle_dir(identifier)
        slug = showcase_slug(identifier)
        pid = f"{SHOWCASE_PREFIX}{slug}"
        meta = self._meta(pid)
        raw = self._read_json(bundle / "project.json")
        if not isinstance(raw, dict):
            raise LookupError("Showcase metadata is invalid")
        swarms = self._load_swarms(bundle)
        files = self.project_files(pid)
        return {
            "id": pid,
            "name": str(raw.get("name") or meta.get("name") or slug),
            "collection": None,
            "readonly": True,
            "showcase": meta,
            "running": False,
            "agent": raw.get("agent")
            or {"backend": "showcase", "model": "Recorded v0.9.0 archive", "reasoning_effort": ""},
            "swarm_mode": str(raw.get("swarm_mode") or ("auto" if swarms else "off")),
            "brief": raw.get("brief"),
            "brief_launched": bool(raw.get("brief_launched", True)),
            "messages": list(raw.get("messages") or []),
            "files": files,
            "files_directory": str(raw.get("files_directory") or f"showcase/{slug}"),
            "simulations": list(raw.get("simulations") or []),
            "swarms": swarms,
            "studies": list(raw.get("studies") or []),
            "knowledge_sources": None,
            "attachments": [],
        }

    def simulation(self, identifier: str, sim_id: str) -> dict[str, Any]:
        proj = self.project(identifier)
        for sim in proj.get("simulations") or []:
            if str(sim.get("id")) == str(sim_id):
                return copy.deepcopy(sim)
        raise LookupError("Simulation not found")

    def simulation_file(self, identifier: str, sim_id: str, rel_path: str) -> Path:
        if not isinstance(sim_id, str) or not _SAFE_ID_RE.fullmatch(sim_id):
            raise LookupError("Simulation not found")
        if not isinstance(rel_path, str) or not rel_path.strip():
            raise ValueError("Invalid simulation file path")
        bundle = self._bundle_dir(identifier).resolve()
        sim_root = resolve_contained_path(bundle / "simulations", sim_id, allow_hidden=False)
        if not sim_root.is_dir():
            raise LookupError("Simulation not found")
        target = resolve_contained_path(sim_root, rel_path, allow_hidden=False)
        if not target.is_file():
            raise LookupError("Simulation file not found")
        return target

    def _pdf_view_readonly(
        self,
        identifier: str,
        path: Path,
        space: str,
        *,
        base: dict[str, Any],
        source: str = "files",
        simulation: str | None = None,
        writing_enabled: bool = True,
    ) -> dict[str, Any]:
        fallback = base | {"kind": "binary", "truncated": False}
        if not writing_enabled:
            return fallback
        from ..writing.paths import _sha256_file, _state_root

        files_root = self.files_root(identifier)
        sha = _sha256_file(path)
        cache_dir = _state_root(files_root) / "renders" / sha
        meta_path = cache_dir / "meta.json"
        rendered: dict[str, Any] | None = None
        if meta_path.is_file():
            try:
                cached = json.loads(meta_path.read_text(encoding="utf-8"))
                if (
                    isinstance(cached, dict)
                    and cached.get("ok")
                    and cached.get("pages")
                    and all(
                        (cache_dir / f"page_{p['page']:03d}.png").is_file() for p in cached["pages"]
                    )
                ):
                    rendered = cached
            except (OSError, ValueError, KeyError, TypeError):
                rendered = None
        if rendered is None:
            # Read-only showcase bundles never write new render artifacts to disk.
            return fallback
        if not rendered.get("ok") or not rendered.get("pages"):
            return fallback
        render_sha = str(rendered.get("sha256") or sha)
        pages: list[dict[str, Any]] = []
        for entry in rendered["pages"]:
            q: dict[str, str] = {
                "project_id": identifier,
                "page": str(entry["page"]),
                "render_key": str(entry.get("render_key") or render_sha),
            }
            if space and space != "personal":
                q["workspace"] = space
            if source == "simulation" and simulation:
                q["source"] = "simulation"
                q["simulation"] = simulation
            pages.append(
                {
                    "page": entry["page"],
                    "width": entry.get("width"),
                    "height": entry.get("height"),
                    "bytes": entry.get("bytes"),
                    "render_key": str(entry.get("render_key") or render_sha),
                    "url": f"/api/workspace/writing/pdf-page?{urlencode(q)}",
                }
            )
        return base | {
            "kind": "pdf",
            "pages": pages,
            "total_pages": int(rendered.get("page_count") or len(pages)),
            "sha256": render_sha,
            "truncated": False,
        }

    def file_content(
        self,
        identifier: str,
        rel_path: str,
        *,
        source: str = "files",
        simulation: str | None = None,
        space: str = "personal",
        writing_enabled: bool = True,
    ) -> dict[str, Any]:
        from ..web.file_viewer import (
            IMAGE_SUFFIXES,
            MARKDOWN_SUFFIXES,
            MAX_INLINE_BYTES,
            TABLE_SUFFIXES,
            _is_binary_bytes,
            _parse_table,
            _trim_incomplete_utf8_tail,
            file_category,
            file_language,
            read_file_view,
        )

        pid = f"{SHOWCASE_PREFIX}{showcase_slug(identifier)}"
        if source == "simulation":
            sim_id = str(simulation or "")
            path = self.simulation_file(pid, sim_id, rel_path)
            bundle = self._bundle_dir(pid).resolve()
            sim_root = (bundle / "simulations" / sim_id).resolve()
            rel = path.relative_to(sim_root).as_posix()
            st = path.stat()
            suffix = path.suffix.lower()
            q = urlencode({"id": pid, "simulation": sim_id, "path": rel})
            base: dict[str, Any] = {
                "path": rel,
                "name": path.name,
                "source": "simulation",
                "source_label": sim_id,
                "simulation": sim_id,
                "bytes": st.st_size,
                "mtime": st.st_mtime,
                "language": file_language(rel),
                "category": file_category(suffix),
                "editable": False,
                "download_url": f"/api/workspace/simulation-file?{q}",
                "change": "unchanged",
                "diff": {"has_diff": False, "added_lines": 0, "removed_lines": 0, "lines": []},
            }
            if suffix in IMAGE_SUFFIXES:
                return base | {
                    "kind": "image",
                    "preview_url": f"/api/workspace/simulation-file?{q}&preview=1",
                    "truncated": False,
                }
            if suffix == ".pdf":
                return self._pdf_view_readonly(
                    pid,
                    path,
                    space,
                    base=base,
                    source="simulation",
                    simulation=sim_id,
                    writing_enabled=writing_enabled,
                )
            with path.open("rb") as fh:
                raw = fh.read(MAX_INLINE_BYTES + 1)
            truncated = len(raw) > MAX_INLINE_BYTES
            payload_bytes = (
                _trim_incomplete_utf8_tail(raw[:MAX_INLINE_BYTES])
                if truncated
                else raw[:MAX_INLINE_BYTES]
            )
            if _is_binary_bytes(payload_bytes):
                return base | {"kind": "binary", "truncated": truncated}
            text_content = payload_bytes.decode("utf-8", errors="replace")
            kind = (
                "markdown"
                if suffix in MARKDOWN_SUFFIXES
                else "table"
                if suffix in TABLE_SUFFIXES
                else "text"
            )
            out = base | {
                "kind": kind,
                "content": text_content,
                "line_count": len(text_content.splitlines()),
                "truncated": truncated,
            }
            if kind == "table":
                out["table"] = _parse_table(text_content, "\t" if suffix == ".tsv" else ",")
            return out

        path = self.project_file(pid, rel_path)
        files_root = self.files_root(pid).resolve()
        clean_path = path.relative_to(files_root).as_posix()
        if path.suffix.lower() == ".pdf":
            st = path.stat()
            params: dict[str, str] = {"id": pid, "path": clean_path}
            if space and space != "personal":
                params["workspace"] = space
            base = {
                "path": clean_path,
                "name": path.name,
                "root": "conversation",
                "root_label": "Showcase files",
                "mode": "ro",
                "is_git": False,
                "is_linked": False,
                "also_editing": [],
                "source": "files",
                "source_label": "Showcase files",
                "simulation": None,
                "bytes": st.st_size,
                "mtime": st.st_mtime,
                "mime_type": "application/pdf",
                "language": file_language(clean_path),
                "category": file_category(".pdf"),
                "editable": False,
                "can_open_in_writer": False,
                "download_url": f"/api/workspace/file?{urlencode(params)}",
                "change": "unchanged",
                "diff": {"has_diff": False, "added_lines": 0, "removed_lines": 0, "lines": []},
            }
            return self._pdf_view_readonly(
                pid,
                path,
                space,
                base=base,
                source="files",
                writing_enabled=writing_enabled,
            )
        view = read_file_view(
            self._bundle_dir(pid),
            pid,
            clean_path,
            source="files",
            workspace_space=space,
        )
        view["editable"] = False
        view["mode"] = "ro"
        return view

    def study(self, campaign_id: str, *, since: str | None = None) -> dict[str, Any]:
        from ..study_status import build_live_experiments, build_live_now, build_live_timeline
        from ..web.application import SimjectureWebApplication
        from ..web.revisions import compute_revision

        slug, bundle, study_dir = self._resolve_study_dir(campaign_id)
        rev_raw = f"showcase:{campaign_id}:{compute_revision(None, root=study_dir)}"
        revision = hashlib.sha256(rev_raw.encode("utf-8")).hexdigest()[:20]
        if since and since == revision:
            return {"unchanged": True, "revision": revision}

        cache_key = (str(study_dir), revision)
        with self._lock:
            cached = self._projection_cache.get(cache_key)
            if cached is not None:
                self._projection_cache.move_to_end(cache_key)
                return copy.deepcopy(cached)

        service = ResearchService(study_dir)
        app = SimjectureWebApplication(
            initial_run=study_dir,
            scan_roots=(study_dir / ".no-discovery",),
            runs_root=study_dir / ".showcase-view",
            allow_mutations=False,
        )
        initial_cid = app.initial_campaign
        snapshot = (
            app.campaign_snapshot(initial_cid)
            if initial_cid is not None
            else {"snapshot": {}, "executions": [], "artifacts": []}
        )
        snapshot["controls"] = {"can_pause": False, "can_resume": False, "can_cancel": False}
        pid = f"{SHOWCASE_PREFIX}{slug}"
        proj_meta = self._meta(pid)
        snapshot["workspace_context"] = {
            "project_id": pid,
            "project_name": str(proj_meta.get("name") or slug),
        }
        engine = snapshot.get("engine")
        if isinstance(engine, dict):
            if not engine.get("backend") or engine.get("backend") == "unknown":
                engine["backend"] = "Simjecture v0.9.0"
            if not engine.get("model") or engine.get("model") == "unknown":
                engine["model"] = str(proj_meta.get("recorded_at") or "recorded-archive")

        swarms = self._load_swarms(bundle)
        study_swarm = None
        if swarms:
            total = sum(int((s.get("counts") or {}).get("total") or 0) for s in swarms)
            succeeded = sum(int((s.get("counts") or {}).get("succeeded") or 0) for s in swarms)
            study_swarm = {
                "swarms": swarms,
                "counts": {"total": total, "active": 0, "succeeded": succeeded, "failed": 0},
                "paused": False,
                "effective_max_workers": max(total, 1),
            }

        live_experiments = build_live_experiments(service.root)
        live_timeline = build_live_timeline(
            service.root,
            experiments=live_experiments,
            swarm=study_swarm,
            swarm_imports=[],
            steering_records=[],
        )
        results_md = study_dir / "research" / "RESULTS.md"
        results_text = (
            results_md.read_text(encoding="utf-8", errors="replace")
            if results_md.is_file()
            else str(proj_meta.get("summary") or "")
        )
        research_meta = self._read_json(study_dir / "research.json")
        archive_id = str(
            proj_meta.get("archive_id") or research_meta.get("archive_id") or ""
        ).strip()
        cost_note = (
            f"Recorded archive ({archive_id}); zero live tokens used."
            if archive_id
            else "Recorded showcase archive; zero live tokens used."
        )
        live: dict[str, Any] = {
            "status": str(research_meta.get("status") or "completed"),
            "mode": "showcase",
            "usage": {"requests": 0, "input_tokens": 0, "output_tokens": 0},
            "usage_details": {
                "by_role": {},
                "requests": 0,
                "cost_status": "unavailable",
                "cost_note": cost_note,
            },
            "remaining": None,
            "activity": str(proj_meta.get("subtitle") or "Completed recorded study"),
            "swarm": study_swarm,
            "swarm_policy": {
                "enabled": bool(study_swarm),
                "max_workers": study_swarm["effective_max_workers"] if study_swarm else None,
            },
            "experiments": live_experiments,
            "timeline": live_timeline,
        }
        live["now"] = build_live_now(live, experiments=live_experiments, steering_records=[])
        payload = {
            "revision": revision,
            "readonly": True,
            "snapshot": snapshot,
            "report": {
                "status": str(research_meta.get("status") or "completed"),
                "experiments": service._all("experiments"),
                "reviews": service._all("reviews"),
            },
            "live": live,
            "steering": {"messages": [], "queued_count": 0},
            "results": results_text,
        }
        with self._lock:
            self._projection_cache[cache_key] = copy.deepcopy(payload)
            self._projection_cache.move_to_end(cache_key)
            while len(self._projection_cache) > _MAX_PROJECTION_CACHE:
                self._projection_cache.popitem(last=False)
        return payload

    def study_experiment(self, campaign_id: str, experiment_id: str) -> dict[str, Any]:
        from ..study_status import read_study_experiment

        _, _, study_dir = self._resolve_study_dir(campaign_id)
        try:
            return read_study_experiment(study_dir, experiment_id)
        except FileNotFoundError as error:
            raise LookupError("Experiment not found") from error

    def writing_target(self, identifier: str) -> Any:
        from ..web._writing_api_target import WritingTarget

        bundle = self._bundle_dir(identifier)
        slug = showcase_slug(identifier)
        pid = f"{SHOWCASE_PREFIX}{slug}"
        meta = self._meta(pid)
        files_root = self.files_root(pid)
        return WritingTarget(
            scope="conversation",
            target_id=pid,
            name=str(meta.get("name") or slug),
            root_dir=bundle,
            files_root=files_root,
            member_conversations=((pid, bundle),),
            root_id="conversation",
            root_label="Showcase files",
            state_root=None,
            mode="ro",
            is_linked=False,
            is_git=False,
            build_in_place=True,
        )

    def writing_artifacts(self, identifier: str, space: str = "personal") -> list[dict[str, Any]]:
        del space
        pid = f"{SHOWCASE_PREFIX}{showcase_slug(identifier)}"
        proj = self.project(pid)
        artifacts: list[dict[str, Any]] = []
        for sim in proj.get("simulations") or []:
            sim_id = str(sim.get("id") or "")
            for f in sim.get("files") or []:
                rel = str(f.get("path") or f.get("name") or "")
                if not rel:
                    continue
                q = urlencode({"id": pid, "simulation": sim_id, "path": rel})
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
        return artifacts

    def writing_diff(
        self,
        identifier: str,
        tex_relpath: str,
        snapshot_name: str,
        *,
        space: str = "personal",
    ) -> dict[str, Any]:
        from .. import writing_engine
        from ..web._writing_api_target import _enrich_pages
        from ..writing.paths import _state_root

        target = self.writing_target(identifier)
        result = writing_engine.diff_against_snapshot(
            target.files_root,
            tex_relpath,
            snapshot_name,
            compile_latexdiff=False,
            include_visual_diff=False,
        )
        # Attach pre-rendered latexdiff PDF pages from immutable cache if present.
        new_path, clean_rel = writing_engine.resolve_writing_path(
            target.files_root, tex_relpath, must_exist=True
        )
        snap_dir = _state_root(target.files_root) / "snapshots" / snapshot_name
        old_path = (snap_dir / "files" / clean_rel).resolve()
        if old_path.is_file() and old_path.is_relative_to((snap_dir / "files").resolve()):
            diff_hash = hashlib.sha256(
                old_path.read_bytes() + b"\x00" + new_path.read_bytes()
            ).hexdigest()[:24]
            meta_path = _state_root(target.files_root) / "latexdiff" / diff_hash / "meta.json"
            if meta_path.is_file():
                try:
                    cached = json.loads(meta_path.read_text(encoding="utf-8"))
                    if cached.get("compiled") and cached.get("pages"):
                        result["latexdiff"] = {
                            "available": True,
                            "used": True,
                            "compiled": True,
                            "mode": cached.get("mode", "UNDERLINE"),
                            "render_key": cached.get("render_key"),
                            "page_count": int(cached.get("page_count") or len(cached["pages"])),
                            "pages": _enrich_pages(
                                target,
                                cached["pages"],
                                space,
                                default_render_key=cached.get("render_key"),
                            ),
                        }
                except (OSError, ValueError, KeyError, TypeError):
                    pass
        return result | {
            "project_id": target.target_id,
            "scope": target.scope,
            "root": target.root_id,
        }

    def clone_to_workspace(
        self,
        workspace: Any,
        identifier: str,
        owner: str,
        *,
        space: str = "personal",
    ) -> dict[str, Any]:
        slug = showcase_slug(identifier)
        pid = f"{SHOWCASE_PREFIX}{slug}"
        bundle = self._bundle_dir(pid)
        meta = self._meta(pid)
        raw_proj = self._read_json(bundle / "project.json")
        base_name = str(raw_proj.get("name") or meta.get("name") or slug).strip()
        clone_name = f"{base_name[:82]} (Copy)"
        created = workspace.store.create_project(owner, clone_name, workspace=space)
        dest_root = workspace.files_root(created["id"])
        src_root = self.files_root(pid)

        copied_bytes = 0
        copied_files: list[str] = []
        with workspace._upload_lock(created["id"]):
            for src in sorted(src_root.rglob("*")):
                if src.is_symlink() or not src.is_file():
                    continue
                rel = src.relative_to(src_root)
                if any(part in _CLONE_SKIP_DIRS or part.startswith(".") for part in rel.parts):
                    continue
                if src.suffix.lower() in _CLONE_SKIP_SUFFIXES:
                    continue
                size = src.stat().st_size
                if size > 16 * 1024 * 1024 or copied_bytes + size > _MAX_CLONE_BYTES:
                    continue
                target = dest_root / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, target)
                copied_bytes += size
                copied_files.append(rel.as_posix())

            # Copy snapshots metadata (if any) so Writing Diff works on the cloned copy too.
            src_snaps = src_root / ".simjecture_writing" / "snapshots"
            if src_snaps.is_dir():
                dest_snaps = dest_root / ".simjecture_writing" / "snapshots"
                dest_snaps.parent.mkdir(parents=True, exist_ok=True)
                shutil.copytree(src_snaps, dest_snaps, dirs_exist_ok=True)

        clone_intro = str(
            raw_proj.get("clone_welcome")
            or (
                f"Cloned from showcase **{base_name}** (`{len(copied_files)}` files copied).\n\n"
                "You can now ask follow-up physics questions, edit scripts, or recompile "
                "the LaTeX report directly in this writable workspace."
            )
        )
        now = time.time()
        with workspace.store.connect(write=True) as db:
            db.execute(
                "INSERT INTO messages(project,job,role,content,created) "
                "VALUES(?,NULL,'user',?,?)",
                (
                    created["id"],
                    f"Import showcase project: {base_name} ({pid})",
                    now,
                ),
            )
            db.execute(
                "INSERT INTO messages(project,job,role,content,created) "
                "VALUES(?,NULL,'assistant',?,?)",
                (created["id"], clone_intro, now + 0.001),
            )

        return {
            "id": created["id"],
            "name": created["name"],
            "copied_files": len(copied_files),
            "copied_bytes": copied_bytes,
            "source_showcase": pid,
        }
