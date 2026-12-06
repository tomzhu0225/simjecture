"""Linked-folder attachment helpers mixed into ``ProjectCollections``."""

from __future__ import annotations

import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .research_storage import put

if TYPE_CHECKING:
    from .research_protocols import WorkspaceHostProtocol

    class _ProjectFoldersHost(WorkspaceHostProtocol):
        def collection_path(self, key: Any) -> Path: ...
        def collection(self, key: Any) -> dict[str, Any]: ...
        def _conversation_running(self, conversation_id: str) -> bool: ...

    _ProjectFoldersBase = _ProjectFoldersHost
else:
    _ProjectFoldersBase = object


def _read_metadata(path: Path) -> dict[str, Any]:
    from .workspace_projects import read

    return read(path)


class ProjectFoldersMixin(_ProjectFoldersBase):
    """Project-level and ad-hoc conversation folder attachment operations."""

    def folders(self, collection_id: Any) -> dict[str, Any]:
        col = self.collection(collection_id)
        return {"folders": col["folders"], "defaults": col["defaults"]}

    def add_folder(self, payload: dict[str, Any]) -> dict[str, Any]:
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
            record = _read_metadata(path / "collection.json")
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


    def update_folder(self, payload: dict[str, Any]) -> dict[str, Any]:
        from .linked_folders import enrich_folder_entry, validate_folder_label

        collection_id = payload.get("collection_id") or payload.get("id")
        folder_id = str(payload.get("folder_id") or "").strip()
        if not folder_id:
            raise ValueError("Specify folder_id")
        with self.lock():
            path = self.collection_path(collection_id)
            record = _read_metadata(path / "collection.json")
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

    def remove_folder(self, payload: dict[str, Any]) -> dict[str, Any]:
        collection_id = payload.get("collection_id") or payload.get("id")
        folder_id = str(payload.get("folder_id") or "").strip()
        if not folder_id:
            raise ValueError("Specify folder_id")
        with self.lock():
            path = self.collection_path(collection_id)
            record = _read_metadata(path / "collection.json")
            existing = list(record.get("folders") or [])
            if not any(isinstance(f, dict) and f.get("id") == folder_id for f in existing):
                raise ValueError(f"Unknown folder: {folder_id}")
            members = [p for p in self.projects() if p.get("collection") == collection_id]
            detached_from = []
            for member in members:
                if self._conversation_running(member["id"]):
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

    def set_folder_defaults(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Backward-compatible no-op: Project folders apply to all Project conversations."""
        collection_id = payload.get("collection_id") or payload.get("id")
        return self.folders(collection_id)

    def conversation_folders(self, conversation_id: Any) -> dict[str, Any]:
        from .linked_folders import conversation_attachments

        return {"attachments": conversation_attachments(self, conversation_id)}


    def set_conversation_folders(self, payload: dict[str, Any]) -> dict[str, Any]:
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
            record = _read_metadata(rec_path)
            col_id = record.get("collection")
            col_folder_ids: set[str] = set()
            col_labels: set[str] = set()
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
            cleaned: list[dict[str, Any]] = []
            seen_ids: set[str] = set()
            seen_paths: set[str] = set()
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
