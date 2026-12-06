"""Optional local spaces and conversation collections; no implicit global selection.

The historical ``Workspace.projects`` API still denotes conversations. New
collections group those records without moving their files or study receipts.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import shutil
import time
import uuid
from pathlib import Path

from .research_service import put

DEFAULT_SPACE = "personal"
MAX_CONTEXT_BYTES = 512 * 1024**2


def conversation_name(name):
    if not isinstance(name, str):
        raise ValueError("Conversation name must contain 1 to 200 characters")
    cleaned = name.strip()
    if not cleaned or len(cleaned) > 200:
        raise ValueError("Conversation name must contain 1 to 200 characters")
    if any(ord(c) < 32 or ord(c) == 127 or c in "\u0085\u2028\u2029" for c in cleaned):
        raise ValueError("Conversation name must be a single line")
    return cleaned


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", value):
        raise ValueError("Supply a valid workspace or project ID")
    return value


def read(path):
    if path.is_symlink():
        raise ValueError("Symbolic links are not supported for metadata")
    return json.loads(path.read_text()) if path.exists() else {}


def fields(payload):
    result = {}
    for key, limit in (("name", 160), ("description", 2000), ("instructions", 20000)):
        if key in payload:
            value = payload[key]
            if not isinstance(value, str) or len(value) > limit:
                raise ValueError(f"{key} must be text of at most {limit} characters")
            result[key] = value.strip()
    if "name" in result and not result["name"]:
        raise ValueError("A name is required")
    return result


class WorkspaceDirectory:
    """Resolve one explicit local space. These are not OS security boundaries."""

    def __init__(self, runs_root):
        self.root = Path(runs_root).expanduser().resolve()
        self._opened = {}

    def path(self, space=DEFAULT_SPACE):
        identifier(space)
        if space == DEFAULT_SPACE:
            return self.root
        parent = self.root / "workspaces"
        path = parent / space
        if parent.is_symlink() or path.is_symlink() or not (path / "space.json").is_file():
            raise ValueError("Unknown workspace")
        record = read(path / "space.json")
        if record.get("id") != space:
            raise ValueError("Workspace metadata does not match its ID")
        return path

    def open(self, space=DEFAULT_SPACE):
        from .web.workspace import Workspace

        path = self.path(space) / ".workspace"
        if space not in self._opened:
            self._opened[space] = Workspace(path, runs_root=self.root)
        return self._opened[space]

    def list(self):
        rows = [{"id": DEFAULT_SPACE, "name": "Personal", "path": str(self.root)}]
        for path in sorted((self.root / "workspaces").glob("*/space.json")):
            self.path(path.parent.name)
            rows.append(read(path) | {"path": str(path.parent)})
        return rows

    def create(self, payload):
        values = fields(payload)
        if not values.get("name"):
            raise ValueError("A workspace name is required")
        space = identifier(payload.get("id") or "space-" + uuid.uuid4().hex[:12])
        if space == DEFAULT_SPACE:
            raise ValueError("The personal workspace already exists")
        parent = self.root / "workspaces"
        if parent.is_symlink():
            raise ValueError("Symbolic links are not supported for workspace storage")
        path = parent / space
        path.mkdir(parents=True, mode=0o700)
        record = {"schema_version": 1, "id": space, **values, "created_at": time.time()}
        put(path / "space.json", record)
        return record | {"path": str(path)}

    def all(self):
        return [self.open(row["id"]) for row in self.list()]


class ProjectCollections:
    """Mixin for the existing local workspace; methods shared by CLI and HTTP."""

    @property
    def collections_root(self):
        return self.root / "collections"

    def collection_path(self, key):
        path = self.collections_root / identifier(key)
        if self.collections_root.is_symlink() or path.is_symlink():
            raise ValueError("Symbolic links are not supported for project storage")
        if not (path / "collection.json").is_file():
            raise ValueError("Unknown project")
        return path

    def collections(self):
        return [
            self.collection(p.parent.name)
            for p in sorted(self.collections_root.glob("*/collection.json"))
        ]

    def collection(self, key):
        path = self.collection_path(key)
        record = read(path / "collection.json")
        if record.get("id") != key:
            raise ValueError("Project metadata does not match its ID")
        try:
            files, context_error = self.context_files(path / "files"), None
        except ValueError as error:
            files, context_error = [], str(error)
        from .linked_folders import enrich_folder_entry

        folders = [
            enrich_folder_entry(item)
            for item in (record.get("folders") or [])
            if isinstance(item, dict) and item.get("id")
        ]
        return record | {
            "path": str(path),
            "files": files,
            "context_error": context_error,
            "folders": folders,
            "defaults": [],
            "conversations": [p["id"] for p in self.projects() if p.get("collection") == key],
        }

    def save_collection(self, payload):
        values = fields(payload)
        with self.lock():
            if payload.get("id"):
                path = self.collection_path(payload["id"])
                record = read(path / "collection.json")
            else:
                if not values.get("name"):
                    raise ValueError("A project name is required")
                key = "project-" + uuid.uuid4().hex[:12]
                path = self.collections_root / key
                if self.collections_root.is_symlink():
                    raise ValueError("Symbolic links are not supported for project storage")
                (path / "files").mkdir(parents=True, mode=0o700)
                record = {"schema_version": 1, "id": key, "created_at": time.time()}
            record.update(values, updated_at=time.time())
            put(path / "collection.json", record)
        return self.collection(record["id"])

    def delete_collection(self, key, confirm):
        if not isinstance(key, str) or confirm != key:
            raise ValueError("Confirm the project before deleting it")
        with self.lock():
            path = self.collection_path(key)
            members = [p for p in self.projects() if p.get("collection") == key]
            if any(self.project(p["id"])["running"] for p in members):
                raise ValueError("Wait for active conversation turns before deleting the project")
            archive = self.root / "deleted-collections"
            if archive.is_symlink():
                raise ValueError("Symbolic links are not supported for archive storage")
            archive.mkdir(exist_ok=True, mode=0o700)
            target = archive / (key + "-" + uuid.uuid4().hex[:12])
            changed = []
            try:
                for member in members:
                    record_path = self.directory(member["id"]) / "project.json"
                    record = read(record_path)
                    changed.append((record_path, record))
                    kept_attachments = [
                        a
                        for a in (record.get("folder_attachments") or [])
                        if isinstance(a, dict) and a.get("adhoc")
                    ]
                    put(
                        record_path,
                        record
                        | {
                            "collection": None,
                            "previous_collection": key,
                            "folder_attachments": kept_attachments,
                            "updated_at": time.time(),
                        },
                    )
                path.rename(target)
            except Exception:
                for record_path, original in changed:
                    put(record_path, original)
                raise
        return {"id": key, "conversations_kept": len(members), "archived_path": str(target)}

    def rename_conversation(self, conversation, name):
        if not isinstance(conversation, str):
            raise ValueError("Unknown conversation")
        name = conversation_name(name)
        with self.lock():
            path = self.directory(conversation) / "project.json"
            record = read(path)
            record["name"] = name
            record["updated_at"] = time.time()
            put(path, record)
        return self.project(conversation)

    def assign_collection(self, conversation, collection):
        # Assignment affects future context only; old receipts and paths stay intact.
        with self.lock():
            path = self.directory(conversation)
            if self.project(conversation)["running"]:
                raise ValueError("Wait for the active conversation turn before moving it")
            if collection:
                self.collection_path(collection)
            elif collection not in (None, ""):
                raise ValueError("Provide a project ID, or leave blank to unassign")
            record = read(path / "project.json")
            if record.get("collection") != (collection or None):
                record["previous_collection"] = record.get("collection")
                record["folder_attachments"] = [
                    a
                    for a in (record.get("folder_attachments") or [])
                    if isinstance(a, dict) and a.get("adhoc")
                ]
            record["collection"] = collection or None
            record["updated_at"] = time.time()
            put(path / "project.json", record)
        return self.project(conversation)

    def collection_file(self, payload):
        from .workspace_agent import contained

        path = self.collection_path(payload.get("id")) / "files"
        if path.is_symlink():
            raise ValueError("Symbolic links are not supported for project files")
        name = payload.get("name")
        if not isinstance(name, str) or not name or len(name) > 500:
            raise ValueError("Supply a relative filename")
        target = contained(path, name)
        try:
            data = base64.b64decode(payload.get("content", ""), validate=True)
        except (ValueError, TypeError) as error:
            raise ValueError("File content must be base64") from error
        if len(data) > 20 * 1024**2:
            raise ValueError("Shared files may be at most 20 MB per upload")
        with self.lock():
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        return self.collection(payload["id"])

    @staticmethod
    def context_files(root):
        if root.is_symlink():
            raise ValueError("Symbolic links are not supported for shared files")
        files = []
        for path in sorted(root.rglob("*")):
            if path.is_symlink():
                raise ValueError("Shared context must contain real files, not symbolic links")
            if path.is_file():
                files.append(
                    {"name": path.relative_to(root).as_posix(), "size": path.stat().st_size}
                )
        if len(files) > 1024 or sum(f["size"] for f in files) > MAX_CONTEXT_BYTES:
            raise ValueError("Shared context exceeds 1024 files or 512 MB; select a smaller set")
        return files

    def freeze_context(self, conversation, destination):
        """Copy explicit shared context, retaining byte hashes and the source record.

        Must be called inside the workspace lock when used with a launch/turn.
        Historical studies are links, never automatically accepted new evidence.
        """
        record = read(self.directory(conversation) / "project.json")
        key = record.get("collection")
        if not key:
            return None
        source = self.collection_path(key)
        collection = self.collection(key)
        if collection.get("context_error"):
            raise ValueError(collection["context_error"])
        files = collection.pop("files")
        destination = Path(destination)
        destination.mkdir(parents=True, exist_ok=False)
        entries = []
        for info in files:
            original = source / "files" / info["name"]
            target = destination / "files" / info["name"]
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(original, target)
            with target.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            entries.append(info | {"size": target.stat().st_size, "sha256": digest})
        manifest = {
            "schema_version": 1,
            "project": collection,
            "files": entries,
            "conversation": conversation,
            "evidence_status": "context_only",
        }
        revision = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()
        manifest["revision"] = revision
        put(destination / "context.json", manifest)
        return manifest

    @staticmethod
    def context_prompt(manifest, location):
        if not manifest:
            return ""
        project = manifest["project"]
        return (
            f"\nCURRENT SHARED PROJECT CONTEXT: {project['name']}\n"
            "This snapshot replaces any project instructions from earlier turns.\n"
            f"Project instructions: {project.get('instructions', '')}\n"
            f"Description: {project.get('description', '')}\n"
            f"Frozen context manifest and files: {location}\n"
            f"Revision: {manifest['revision']}\n"
            "Read relevant files on demand. Shared material and earlier findings are context, "
            "not accepted evidence for this study. Distinguish experimental variants from "
            "verified references. The current user request takes precedence over project "
            "instructions.\n"
        )


    def folders(self, collection_id):
        col = self.collection(collection_id)
        return {"folders": col["folders"], "defaults": col["defaults"]}

    def add_folder(self, payload):
        from .linked_folders import (
            deduplicate_label,
            enrich_folder_entry,
            slugify_folder_label,
            validate_folder_label,
            validate_linked_folder_path,
        )

        collection_id = payload.get("collection_id") or payload.get("id")
        runs_root = getattr(self, "runs_root", self.root.parent)
        resolved = validate_linked_folder_path(payload.get("path"), runs_root)
        raw_label = payload.get("label")
        explicit_label = (
            validate_folder_label(raw_label)
            if isinstance(raw_label, str) and raw_label.strip()
            else None
        )
        with self.lock():
            path = self.collection_path(collection_id)
            record = read(path / "collection.json")
            existing = list(record.get("folders") or [])
            if any(
                str(Path(str(f.get("path") or "")).resolve()) == str(resolved)
                for f in existing
                if isinstance(f, dict) and f.get("path") and Path(str(f["path"])).exists()
            ):
                raise ValueError("This folder is already registered in the project")
            existing_ids = {str(f.get("id") or "") for f in existing if isinstance(f, dict)}
            existing_labels = {str(f.get("label") or "") for f in existing if isinstance(f, dict)}
            label = explicit_label or deduplicate_label(
                resolved.name or "Folder", existing_labels
            )
            folder_id = slugify_folder_label(label, existing_ids)
            entry = {
                "id": folder_id,
                "label": label,
                "path": str(resolved),
                "created_at": time.time(),
            }
            existing.append(entry)
            record["folders"] = existing
            record["updated_at"] = time.time()
            put(path / "collection.json", record)
        return enrich_folder_entry(entry)

    def update_folder(self, payload):
        from .linked_folders import enrich_folder_entry, validate_folder_label

        collection_id = payload.get("collection_id") or payload.get("id")
        folder_id = str(payload.get("folder_id") or "").strip()
        if not folder_id:
            raise ValueError("Specify folder_id")
        with self.lock():
            path = self.collection_path(collection_id)
            record = read(path / "collection.json")
            existing = list(record.get("folders") or [])
            target = next(
                (f for f in existing if isinstance(f, dict) and f.get("id") == folder_id), None
            )
            if target is None:
                raise ValueError(f"Unknown folder: {folder_id}")
            if "label" in payload and payload["label"] is not None:
                target["label"] = validate_folder_label(payload["label"])
            record["folders"] = existing
            record["updated_at"] = time.time()
            put(path / "collection.json", record)
        return enrich_folder_entry(target)

    def remove_folder(self, payload):
        collection_id = payload.get("collection_id") or payload.get("id")
        folder_id = str(payload.get("folder_id") or "").strip()
        if not folder_id:
            raise ValueError("Specify folder_id")
        with self.lock():
            path = self.collection_path(collection_id)
            record = read(path / "collection.json")
            existing = list(record.get("folders") or [])
            if not any(isinstance(f, dict) and f.get("id") == folder_id for f in existing):
                raise ValueError(f"Unknown folder: {folder_id}")
            members = [p for p in self.projects() if p.get("collection") == collection_id]
            detached_from = []
            for member in members:
                if self.project(member["id"])["running"]:
                    raise ValueError(
                        "Wait for active conversation turns before removing an attached folder"
                    )
                detached_from.append(
                    {"project_id": member["id"], "title": str(member.get("name") or member["id"])}
                )
            record["folders"] = [
                f for f in existing if not (isinstance(f, dict) and f.get("id") == folder_id)
            ]
            record.pop("folder_defaults", None)
            record["updated_at"] = time.time()
            put(path / "collection.json", record)
        info = self.folders(collection_id)
        return {"removed": folder_id, "detached_from": detached_from} | info


    def set_folder_defaults(self, payload):
        """Backward-compatible no-op: Project folders apply to all Project conversations."""
        collection_id = payload.get("collection_id") or payload.get("id")
        return self.folders(collection_id)

    def conversation_folders(self, conversation_id):
        from .linked_folders import conversation_attachments

        return {"attachments": conversation_attachments(self, conversation_id)}

    def set_conversation_folders(self, payload):
        from .linked_folders import (
            deduplicate_label,
            slugify_folder_label,
            validate_folder_label,
            validate_linked_folder_path,
        )

        conv_id = payload.get("project_id") or payload.get("id")
        raw_list = payload.get("attachments")
        if not isinstance(raw_list, list):
            raise ValueError("attachments must be a list")
        with self.lock():
            conv_dir = self.directory(conv_id)
            rec_path = conv_dir / "project.json"
            record = read(rec_path)
            col_id = record.get("collection")
            col_folder_ids = set()
            col_labels = set()
            if col_id:
                try:
                    col = self.collection(col_id)
                    col_folder_ids = {f["id"] for f in col.get("folders", [])}
                    col_labels = {f["label"] for f in col.get("folders", [])}
                except ValueError:
                    col_folder_ids = set()
            existing_adhoc = {
                str(a["folder_id"]): a
                for a in (record.get("folder_attachments") or [])
                if isinstance(a, dict) and a.get("adhoc") and a.get("folder_id")
            }
            used_ids = set(col_folder_ids)
            used_labels = set(col_labels)
            cleaned = []
            seen_ids = set()
            seen_paths = set()
            for item in raw_list:
                if not isinstance(item, dict):
                    raise ValueError("Each attachment must be an object")
                fid = str(item.get("folder_id") or "").strip()
                # Project folders are always derived from Project membership; skip copying them.
                if fid and fid in col_folder_ids and not item.get("path"):
                    continue
                if item.get("path"):
                    runs_root = getattr(self, "runs_root", self.root.parent)
                    resolved = validate_linked_folder_path(item["path"], runs_root)
                    if str(resolved) in seen_paths:
                        raise ValueError("Duplicate folder path in attachments")
                    raw_label = item.get("label")
                    if isinstance(raw_label, str) and raw_label.strip():
                        label = validate_folder_label(raw_label)
                    else:
                        label = deduplicate_label(resolved.name or "Folder", used_labels)
                    new_id = (
                        fid
                        if (fid and fid in existing_adhoc)
                        else slugify_folder_label(label, used_ids | seen_ids)
                    )
                    if new_id in seen_ids:
                        raise ValueError(f"Duplicate attachment: {new_id}")
                    seen_ids.add(new_id)
                    seen_paths.add(str(resolved))
                    used_labels.add(label)
                    cleaned.append(
                        {
                            "folder_id": new_id,
                            "label": label,
                            "path": str(resolved),
                            "adhoc": True,
                        }
                    )
                elif fid in existing_adhoc:
                    if fid in seen_ids:
                        raise ValueError(f"Duplicate attachment: {fid}")
                    prev = existing_adhoc[fid]
                    seen_ids.add(fid)
                    seen_paths.add(str(prev.get("path") or ""))
                    label = (
                        validate_folder_label(item["label"])
                        if isinstance(item.get("label"), str) and item["label"].strip()
                        else str(prev.get("label") or fid)
                    )
                    used_labels.add(label)
                    cleaned.append(
                        {
                            "folder_id": fid,
                            "label": label,
                            "path": str(prev.get("path") or ""),
                            "adhoc": True,
                        }
                    )
                else:
                    raise ValueError(f"Unknown folder_id: {fid}")
            record["folder_attachments"] = cleaned
            record["updated_at"] = time.time()
            put(rec_path, record)
        return self.conversation_folders(conv_id)
