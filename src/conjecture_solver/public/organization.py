"""Account-owned hosted workspaces and projects (collections of conversations)."""

import secrets
import time


def text(value, label, maximum, *, optional=False):
    if not isinstance(value, str) or len(value) > maximum or (not optional and not value.strip()):
        raise ValueError(f"{label} must be {'0' if optional else '1'}–{maximum} characters")
    return value.strip()


class Organization:
    def __init__(self, store, owner, workspace="personal"):
        self.store, self.owner = store, owner
        if not isinstance(workspace, str) or not 1 <= len(workspace) <= 100:
            raise ValueError("Invalid workspace")
        self.workspace = workspace
        with store.connect() as db:
            row = db.execute(
                "SELECT a.id,a.github_id,a.login,a.name,w.id AS workspace_id "
                "FROM visitors v JOIN accounts a ON a.id=v.account_id "
                "LEFT JOIN hosted_workspaces w ON w.tenant=a.id AND w.id=? "
                "WHERE v.id=?",
                (workspace, owner),
            ).fetchone()
        if row:
            self.account = {
                "id": row["id"],
                "github_id": row["github_id"],
                "login": row["login"],
                "name": row["name"],
            }
            self.tenant = self.account["id"]
            if row["workspace_id"] is None:
                if workspace == "personal":
                    with store.connect(write=True) as db:
                        db.execute(
                            "INSERT OR IGNORE INTO hosted_workspaces(tenant,id,name,created) "
                            "VALUES(?,'personal','Personal',?)",
                            (self.tenant, time.time()),
                        )
                else:
                    raise LookupError("Workspace not found")
        else:
            self.account = None
            self.tenant = None
            if workspace != "personal":
                raise PermissionError("Sign in to use saved workspaces")

    def require_member(self):
        if not self.account:
            raise PermissionError("Sign in to manage workspaces, projects, and knowledge")

    def require_workspace(self):
        self.require_member()
        with self.store.connect() as db:
            row = db.execute(
                "SELECT * FROM hosted_workspaces WHERE tenant=? AND id=?",
                (self.tenant, self.workspace),
            ).fetchone()
        if not row:
            raise LookupError("Workspace not found")
        return dict(row)

    def spaces(self):
        self.require_member()
        with self.store.connect() as db:
            return [
                dict(row)
                for row in db.execute(
                    "SELECT id,name,created AS created_at FROM hosted_workspaces "
                    "WHERE tenant=? ORDER BY created,id",
                    (self.tenant,),
                )
            ]

    def create_workspace(self, values):
        self.require_member()
        if set(values) != {"name"}:
            raise ValueError("Choose a workspace name")
        name = text(values["name"], "Workspace name", 100)
        identifier = "space-" + secrets.token_hex(12)
        with self.store.connect(write=True) as db:
            if (
                db.execute(
                    "SELECT count(*) FROM hosted_workspaces WHERE tenant=?",
                    (self.tenant,),
                ).fetchone()[0]
                >= 30
            ):
                raise ValueError("Workspace limit reached (30 max)")
            db.execute(
                "INSERT INTO hosted_workspaces(tenant,id,name,created) VALUES(?,?,?,?)",
                (self.tenant, identifier, name, time.time()),
            )
        return {"id": identifier, "name": name}

    def collections(self):
        self.require_member()
        with self.store.connect() as db:
            return [
                dict(row) | {"files": []}
                for row in db.execute(
                    "SELECT id,name,description,instructions,created AS created_at "
                    "FROM hosted_collections WHERE tenant=? AND workspace=? ORDER BY created,id",
                    (self.tenant, self.workspace),
                )
            ]

    def collection(self, identifier):
        self.require_member()
        if not isinstance(identifier, str) or not 1 <= len(identifier) <= 100:
            raise ValueError("Invalid project identifier")
        with self.store.connect() as db:
            row = db.execute(
                "SELECT * FROM hosted_collections WHERE tenant=? AND workspace=? AND id=?",
                (self.tenant, self.workspace, identifier),
            ).fetchone()
        if not row:
            raise LookupError("Project not found")
        return dict(row)

    def save_collection(self, values):
        self.require_member()
        if set(values) - {"id", "name", "description", "instructions"}:
            raise ValueError("Unsupported project field")
        identifier = values.get("id")
        if identifier:
            existing = self.collection(identifier)
        else:
            existing = None
            identifier = "project-" + secrets.token_hex(12)
        name = text(values.get("name"), "Project name", 100)
        description = text(
            values.get("description", existing["description"] if existing else ""),
            "Description",
            4000,
            optional=True,
        )
        instructions = text(
            values.get("instructions", existing["instructions"] if existing else ""),
            "Instructions",
            12000,
            optional=True,
        )
        with self.store.connect(write=True) as db:
            if (
                not values.get("id")
                and db.execute(
                    "SELECT count(*) FROM hosted_collections WHERE tenant=? AND workspace=?",
                    (self.tenant, self.workspace),
                ).fetchone()[0]
                >= 100
            ):
                raise ValueError("Project limit reached (100 max)")
            db.execute(
                "INSERT INTO hosted_collections(id,tenant,workspace,name,description,"
                "instructions,created) VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                "name=excluded.name,description=excluded.description,instructions=excluded.instructions",
                (
                    identifier,
                    self.tenant,
                    self.workspace,
                    name,
                    description,
                    instructions,
                    time.time(),
                ),
            )
        return self.collection(identifier) | {"files": []}

    def delete_collection(self, identifier, confirm):
        self.require_member()
        if not isinstance(identifier, str) or confirm != identifier:
            raise ValueError("Confirm the project before deleting it")
        self.collection(identifier)
        with self.store.connect(write=True) as db:
            if db.execute(
                "SELECT 1 FROM jobs JOIN projects ON jobs.project=projects.id "
                "WHERE projects.collection=? AND projects.workspace=? "
                "AND jobs.status IN ('queued','running')",
                (identifier, self.workspace),
            ).fetchone():
                raise ValueError("Wait for current tasks before deleting the project")
            db.execute(
                "UPDATE projects SET collection=NULL WHERE collection=? AND workspace=?",
                (identifier, self.workspace),
            )
            db.execute(
                "DELETE FROM hosted_collections WHERE id=? AND tenant=? AND workspace=?",
                (identifier, self.tenant, self.workspace),
            )
        return {"id": identifier}

    def conversation(self, identifier):
        if not isinstance(identifier, str) or not 1 <= len(identifier) <= 100:
            raise ValueError("Invalid conversation identifier")
        project = self.store.project_header(identifier, self.owner, workspace=self.workspace)
        if not project:
            raise LookupError("Conversation not found in this workspace")
        return project

    def assign(self, identifier, collection):
        self.require_member()
        self.conversation(identifier)
        if collection:
            self.collection(collection)
        with self.store.connect(write=True) as db:
            if db.execute(
                "SELECT 1 FROM jobs WHERE project=? AND status IN ('queued','running')",
                (identifier,),
            ).fetchone():
                raise ValueError("Wait for the current task before moving this conversation")
            db.execute(
                "UPDATE projects SET collection=? WHERE id=?", (collection or None, identifier)
            )

    def context(self, project):
        if not project.get("collection"):
            return None
        collection = self.collection(project["collection"])
        return {key: collection[key] for key in ("id", "name", "description", "instructions")}
