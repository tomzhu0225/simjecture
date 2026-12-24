# Projects and workspaces

Start a conversation as usual. Simjecture opens the Personal workspace by
default; creating a project or another workspace is optional. Existing
conversations, file paths and study links continue to work.

The browser takes the conversation title from the first line of your initial
message. Its storage folder uses the date and a shortened, sanitized title;
the title portion is limited to 65 UTF-8 bytes so long Chinese and other
multibyte titles fit safely in generated filenames. This only shortens the
folder name, not the displayed title. Existing conversation folders stay in
place and can continue to receive messages.

In a `/btw` **Side Chat**, **Produced files** starts collapsed. The row shows
the file count and up to two filenames. Select the row to expand the scrollable
list and access each file's copy action. The workspace file index supplies up
to 200 files from the conversation folder.

A **project** groups conversations around a question, device, or program. Its
shared instructions and files provide context for those conversations. Each
conversation can still have its own interactive work and autonomous studies.

A **workspace** is a separate local place for research, with its own conversations,
projects, saved model connections and machine registrations. Use the workspace
name above **New conversation** to switch or create one. Switching does not stop
running agents or studies. Selection is recorded in the URL, so two browser tabs
can work in different spaces at the same time.

## Use a project

Choose **+** beside **Projects**, give it a name and optionally add instructions.
The project overview shows its conversations and shared files. Start a conversation
there to include it in the project. For an existing conversation, use the **Project**
selector below its title. Choose **No project** to remove that membership.

On desktop, drag a conversation from the sidebar onto a project. The destination
highlights while you hover; confirm the move or cancel to keep its membership.
To move out, drag a conversation from the project overview onto the sidebar's
**Conversations** heading or list and confirm. This removes membership without
deleting messages or files. The sidebar continues to list all conversations.
The selector remains available for touch and keyboard use.

Right-click a conversation in the sidebar or project overview (or press
**Shift+F10** / the Menu key while focused) to **Rename conversation** or
**Delete conversation**. Renaming updates the display name (up to 200 characters)
while keeping the conversation ID, storage path, messages, and study records
intact; deletion prompts for confirmation before removing files.

![Conversation context menu on desktop](../_static/conversation-management/desktop.png)

![Conversation context menu in a narrow viewport](../_static/conversation-management/narrow.png)

Uploaded shared files are limited to 20 MB each (up to 1,024 files and 512 MB
total per project; symbolic links are rejected). Place larger files directly in
the project's `files/` directory shown by the CLI, keeping reference inputs and
compact indexes rather than copying full raw archives.

Every interactive turn and autonomous launch snapshots the current shared files,
instructions, and their hashes as starting context for the agent. Updating a
shared file applies to subsequent turns and launches without altering prior
snapshots.

Project membership does not move conversation directories or rewrite historical
study records. Moving is blocked while the interactive agent is working. A running
autonomous study retains its launch context.

Right-click a project in the sidebar to **Rename project** or **Delete project**.
Renaming keeps its shared instructions and files. Deletion asks for confirmation
and moves its conversations back to the ungrouped list, preserving their files
and historical context snapshots. Local project files and settings are archived
under `.workspace/deleted-collections/`; hosted project settings are removed.
Wait for active conversation turns (or hosted queued/running tasks) before deleting.

## CLI and external agents

The CLI and browser use the same local services and records. No browser or running
HTTP server is required for the following commands. Commands return JSON; validation
failures return an error object and exit code 2. Place common options before the
action, and use IDs from the returned records.

```bash
simjecture workspace --runs-root artifacts list
simjecture workspace --runs-root artifacts create --name "Example lab" --id lab

simjecture project --runs-root artifacts --workspace lab create \
  --name "Magnetic-field study" --instructions-file instructions.md

simjecture conversation --runs-root artifacts --workspace lab create \
  --name "Check the reference case" --project PROJECT_ID

simjecture project --runs-root artifacts --workspace lab add-file \
  PROJECT_ID reference.json
simjecture project --runs-root artifacts --workspace lab show PROJECT_ID
simjecture conversation --runs-root artifacts --workspace lab move \
  CONVERSATION_ID --project PROJECT_ID
```

`project update` accepts `--name`, `--description` and `--instructions-file`.
`conversation move` without `--project` removes membership. Omit `--workspace`
for Personal; each CLI command selects its workspace independently.

External agents can export a frozen context into a new directory:

```bash
simjecture project --runs-root artifacts --workspace lab snapshot \
  --conversation CONVERSATION_ID --output ./selected-context
```

The JSON response includes the context revision, file hashes, and
`evidence_status: context_only` (or `null` if the conversation has no project).
Existing output directories are never overwritten. For standalone
`simjecture study` launches, pass the exported context directly, or launch
through the workspace conversation to attach the snapshot automatically.

For interactive work and autonomous handoff, `workspace call` exposes
`message`, `brief`, `launch`, `status`, and `stop`:

```bash
simjecture workspace --runs-root artifacts --workspace lab call message \
  --conversation CONVERSATION_ID --payload-file request.json
simjecture workspace --runs-root artifacts --workspace lab call status \
  --conversation CONVERSATION_ID
```

`message` takes `{"message": "..."}` and runs the configured interactive agent.
`brief` (and a native agent's `STUDY_BRIEF.json`) accepts:

| Field | Format and behavior |
| --- | --- |
| `question` | String (max 20,000 chars). |
| `success_criteria`, `constraints` | String or list of strings (joined with blank lines; max 20,000 chars each). |
| `hours`, `completion_policy` | Study wall budget and completion policy (`answer` or `repair`). |
| `instrument` | Optional catalog tool or variant ID required for the study (verified against available runtimes at launch; does not hide other tools). |
| `capability_directory` | `"auto"` for all available tools (default), a tool directory path to restrict tools, or `""` for Python only. |
| `machine_ids` | Prepared worker IDs for remote execution pools (their tool inventories are frozen with the pool). |

Invalid or oversized payloads are rejected without replacing the saved brief.
Redrafting without `instrument` or `capability_directory` preserves the previous
tool selection, and each study freezes its own tool bindings on launch. Under
**Execution settings → Tool access** in the browser, you can configure the same
tool restrictions.

`launch` requires a unique `request_key` and starts the autonomous study from the
saved brief and model settings. `stop` stops the active interactive turn.

The local HTTP counterparts live under `/api/workspace/` with `?workspace=WORKSPACE_ID`:
`GET bootstrap` returns spaces, collections, and conversations; `GET collection?id=PROJECT_ID`
returns shared context; `POST workspaces`, `collections`, `delete-collection`,
`assign-collection`, `rename-conversation`, and `collection-file` handle mutations
(requiring the local control token and disabled on read-only servers).

## Interactive simulation history

Calculations launched with `run_simulation` appear in **Simulations**; setup,
inspection and build jobs launched with `run_command` appear in **Commands**.
Both retain their execution status and logs. The full history stays accessible,
with no maximum number of simulations or commands. Lists initially show the
latest 50 entries; **Show more** reveals earlier entries. A direct link to an older
run opens it immediately. Polling uses compact records and loads detailed logs
for selected runs.

For a large conversation, pass `input_files=["case/flash.par", "case/drive.dat"]`
to `run_simulation` or the `start_simulation` bridge to copy only the required
project files. Pass `input_files=[]` when the command needs no copied inputs,
for example when using explicit paths to an installed runtime. Omitting the
field copies all eligible project files. Local interactive input snapshots have
no fixed size limit; copying depends on available storage. Select only the inputs
you need to avoid repeatedly copying unrelated archives.
Run outputs still belong in the returned simulation workspace.
Conversation links and figures can open saved files beyond the file pane's
200-entry index.

If an earlier solver run was launched as a command, open its monitor and choose
**Move to Simulations** (**Move to Commands** reverses it). This changes where
the job is displayed while keeping its request, files, execution status, and
provenance intact. Shared project files stay labeled as shared.

## Storage and deployment scope

Personal uses `artifacts/.workspace` and `artifacts/projects`; additional
workspaces live under `artifacts/workspaces/WORKSPACE_ID/`. Project metadata and
shared files live in `.workspace/collections/PROJECT_ID/`. New workspaces start
with separate settings and do not copy credentials from Personal, though
installed software and native CLI logins can be shared under the same OS account.

Local workspaces organize trusted research and are not multi-tenant security
boundaries; use separate OS or container accounts where isolation is required.
The hosted service provides account-owned workspaces and projects with
server-side access checks (upload files inside individual conversations on the
hosted service). See [hosted research](public-trials.md).
