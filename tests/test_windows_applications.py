"""Shared application protocol, snapshot integrity and adapter contracts."""

import copy
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from conjecture_solver import cst, windows
from conjecture_solver import solidworks_windows as solidworks
from conjecture_solver import windows_runtime as runtime
from conjecture_solver.agent_skills import research_skills
from conjecture_solver.cli import build_parser


@pytest.mark.parametrize("code", [5, 32, 33])
def test_receipt_write_retries_windows_sharing_errors_without_losing_old_state(
    tmp_path, monkeypatch, code
):
    path = tmp_path / "state.json"
    runtime.write(path, {"status": "queued"})
    replace = runtime.os.replace
    attempts = []

    def shared(source, destination):
        attempts.append(destination)
        if len(attempts) == 1:
            assert runtime.read(path) == {"status": "queued"}
            error = PermissionError("Windows reader holds the receipt")
            error.winerror = code
            raise error
        return replace(source, destination)

    monkeypatch.setattr(runtime.os, "replace", shared)
    monkeypatch.setattr(runtime.time, "sleep", lambda _: None)
    runtime.write(path, {"status": "running"})
    assert len(attempts) == 2
    assert runtime.read(path) == {"status": "running"}
    assert not list(tmp_path.glob("*.tmp"))


def test_receipt_write_preserves_permanent_errors_and_bounds_windows_retries(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    runtime.write(path, {"status": "queued"})
    failure = PermissionError("Persistent access denial")
    attempts = []

    def denied(*_):
        attempts.append(True)
        raise failure

    monkeypatch.setattr(runtime.os, "replace", denied)
    with pytest.raises(PermissionError) as raised:
        runtime.write(path, {"status": "running"})
    assert raised.value is failure and len(attempts) == 1
    failure.winerror = 5
    clock = iter((0, 0, 5))
    monkeypatch.setattr(runtime.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(runtime.time, "sleep", lambda _: None)
    with pytest.raises(PermissionError) as raised:
        runtime.write(path, {"status": "running"})
    assert raised.value is failure and len(attempts) == 3
    assert runtime.read(path) == {"status": "queued"}
    assert not list(tmp_path.glob("*.tmp"))


@pytest.fixture(scope="module")
def cli_parser():
    return build_parser()


def _build_sealed_job(root: Path):
    job = root / "job"
    (job / "inputs/project/Model").mkdir(parents=True)
    (job / "inputs/project.cst").write_bytes(b"original project")
    (job / "inputs/project/Model/model.dat").write_bytes(b"original model")
    (job / "runtime").mkdir()
    for name in runtime.BUNDLE:
        shutil.copyfile(Path(runtime.__file__).with_name(name), job / "runtime" / name)
    python = root / "python.exe"
    python.write_bytes(b"Windows interpreter")
    request = dict(
        protocol=runtime.PROTOCOL,
        application="cst",
        operation="magnetostatic.solve",
        installation="C:\\CST",
        python=str(python),
        arguments={"parameters": {"r": 2}, "results": ["1D Results\\L"]},
        inputs=runtime.inventory(job / "inputs", "inputs"),
        runtime=runtime.inventory(job / "runtime", "runtime"),
        python_sha256=runtime.sha(python),
        created_at=time.time(),
        timeout=60,
    )
    runtime.validate_request(request)
    runtime.write(job / "request.json", request)
    runtime.write(
        job / "state.json",
        dict(
            status="queued",
            request_sha256=runtime.sha(job / "request.json"),
        ),
    )
    return job, request


@pytest.fixture
def sealed_job(tmp_path):
    return _build_sealed_job(tmp_path)


@pytest.fixture(scope="module")
def request_template(tmp_path_factory):
    _, request = _build_sealed_job(tmp_path_factory.mktemp("sealed_request_template"))
    return request


@pytest.mark.parametrize("change", ["added", "removed", "changed", "directory_link", "runtime"])
def test_complete_snapshot_inventory_detects_queued_changes(sealed_job, tmp_path, change):
    job, request = sealed_job
    runtime.verify_inputs(job, request)
    if change == "added":
        (job / "inputs/project/Model/late.dat").write_bytes(b"not in request")
    elif change == "removed":
        (job / "inputs/project/Model/model.dat").unlink()
    elif change == "changed":
        (job / "inputs/project.cst").write_bytes(b"changed")
    elif change == "directory_link":
        outside = tmp_path / "outside"
        outside.mkdir()
        (job / "inputs/project/Model/link").symlink_to(outside, target_is_directory=True)
    else:
        (job / "runtime/unrecorded.py").write_text("raise AssertionError('must not execute')")
    with pytest.raises(ValueError, match="inventory changed|symlinks"):
        runtime.verify_inputs(job, request)


@pytest.mark.parametrize(
    "field,value",
    [
        ("application", "comsol"),
        ("application", []),
        ("operation", "invented.operation"),
        ("timeout", True),
        ("timeout", float("nan")),
        ("arguments", {"parameters": {"r": float("inf")}, "results": ["1D Results\\L"]}),
        ("runtime", {"runtime/windows_runtime.py": "a" * 64}),
        ("inputs", {"inputs/../escape": "a" * 64}),
    ],
)
def test_shared_request_refuses_unsupported_tasks(request_template, field, value):
    request = copy.deepcopy(request_template)
    request[field] = value
    with pytest.raises(ValueError):
        runtime.validate_request(request)


def test_worker_checks_working_copy_before_any_application_call(sealed_job, monkeypatch):
    job, _ = sealed_job
    (job / "assigned").touch()
    copytree = runtime.shutil.copytree
    native = runtime.adapter("cst")
    calls = []

    def mixed_copy(source, destination, *args, **kwargs):
        copytree(source, destination, *args, **kwargs)
        if Path(source).name == "inputs":
            (Path(destination) / "project.cst").write_bytes(b"torn working copy")

    monkeypatch.setattr(runtime.shutil, "copytree", mixed_copy)
    monkeypatch.setattr(
        runtime,
        "adapter",
        lambda _: SimpleNamespace(
            validate=native.validate,
            execute=lambda *a: calls.append(a),
        ),
    )
    with pytest.raises(ValueError, match="Working copy differs"):
        runtime.worker(job)
    assert calls == []


def test_changed_adapter_is_refused_before_import(sealed_job, monkeypatch):
    job, _ = sealed_job
    (job / "assigned").touch()
    (job / "runtime/cst_windows.py").write_text("raise AssertionError('must not import')")
    monkeypatch.setattr(runtime, "adapter", lambda _: pytest.fail("modified code must not load"))
    with pytest.raises(ValueError, match="runtime inventory changed"):
        runtime.worker(job)


def test_shared_worker_collects_and_verifies_adapter_artifacts(sealed_job, monkeypatch, tmp_path):
    job, _ = sealed_job
    (job / "assigned").touch()
    native = runtime.adapter("cst")
    monkeypatch.chdir(tmp_path)

    def execute(job, request, context):
        assert request["operation"] == "magnetostatic.solve"
        assert callable(context["claim_process"])
        (job / "work/measurement.csv").write_text("radius,inductance\n2,0.01\n")
        return {"measurement": 0.01}

    monkeypatch.setattr(
        runtime,
        "adapter",
        lambda _: SimpleNamespace(
            validate=native.validate,
            execute=execute,
        ),
    )
    runtime.worker(job)
    result = runtime.read(job / "results.json")
    assert result["application"] == "cst" and result["measurement"] == 0.01
    assert not result["evidence_eligible"] and result["stage"] == "exploration"
    assert (job / "inputs/project.cst").read_bytes() == b"original project"
    state = runtime.read(job / "state.json")
    state.update(status="succeeded", results_sha256=runtime.sha(job / "results.json"))
    runtime.write(job / "state.json", state)
    paths = {item["path"] for item in windows.artifacts(job)["artifacts"]}
    assert "work/measurement.csv" in paths
    (job / "work/measurement.csv").write_text("changed after completion")
    with pytest.raises(ValueError, match="artifact changed"):
        windows.artifacts(job)


def test_offline_discovery_and_cli_do_not_require_vendor_installations(cli_parser, capsys):
    descriptions = runtime.describe()
    products = {item["application"]: item for item in descriptions["applications"]}
    assert set(products) == {"cst", "solidworks", "zemax"}
    assert "project.python" in products["cst"]["operations"]
    assert "part.rebuild_export" in products["solidworks"]["operations"]
    assert "experimental" in products["solidworks"]["qualification"]
    assert "sequential.analyze" in products["zemax"]["operations"]
    assert products["zemax"]["lock_scope"] == "seat-pool"
    args = cli_parser.parse_args(["windows", "describe"])
    assert args.handler(args) == 0
    assert json.loads(capsys.readouterr().out)["protocol"] == runtime.PROTOCOL


def test_common_windows_skill_exposes_the_interface_and_current_adapter_limits():
    catalogue = research_skills()
    assert "windows-applications" in catalogue
    content = catalogue.read("windows-applications", "SKILL.md", max_chars=32000)["content"]
    assert "simjecture windows describe" in content
    assert "dimensions_si" in content and "project.python" in content
    assert "COMSOL is a future adapter" in content
    assert "evidence_eligible=false" in content


@pytest.mark.parametrize("command", ["cst", "windows"])
def test_cancelled_wait_exits_nonzero_but_cancel_request_succeeds(
    tmp_path, cli_parser, command, capsys
):
    runtime.write(tmp_path / "state.json", {"status": "cancelled"})
    args = cli_parser.parse_args([command, "wait", str(tmp_path)])
    assert args.handler(args) == 130
    args = cli_parser.parse_args([command, "cancel", str(tmp_path)])
    assert args.handler(args) == 0
    assert not (tmp_path / "cancel").exists()
    capsys.readouterr()


def test_frozen_runtime_is_launched_and_contains_all_adapter_files(tmp_path, monkeypatch):
    installation = tmp_path / "CST"
    (installation / "AMD64/python_cst_libraries").mkdir(parents=True)
    python = installation / "python.exe"
    python.write_bytes(b"Windows interpreter")
    source = tmp_path / "project.cst"
    source.write_bytes(b"source")
    monkeypatch.setattr(cst, "windows_path", lambda p: "C:\\" + str(p).lstrip("/"))
    bridge = cst.CSTBridge(installation, python)
    calls = []
    monkeypatch.setattr(bridge, "call", lambda *a, **kw: calls.append((a, kw)))
    receipt = bridge.submit(source, tmp_path / "jobs", {}, ["1D Results\\L"])
    job = Path(receipt["directory"])
    request = runtime.read(job / "request.json")
    assert set(request["runtime"]) == {"runtime/" + name for name in runtime.BUNDLE}
    assert runtime.inventory(job / "runtime", "runtime") == request["runtime"]
    assert calls[0][1]["runner"] == job / "runtime/windows_runtime.py"
    # The standalone bundle can bootstrap both adapters without the Linux package.
    process = subprocess.run(
        [sys.executable, "-I", "-B", str(job / "runtime/windows_runtime.py"), "describe"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(process.stdout)["applications"][0]["application"] == "cst"


def test_new_companion_model_directory_is_detected_during_snapshot(tmp_path, monkeypatch):
    installation = tmp_path / "CST"
    (installation / "AMD64/python_cst_libraries").mkdir(parents=True)
    python = installation / "python.exe"
    python.write_bytes(b"Windows interpreter")
    source = tmp_path / "project.cst"
    source.write_bytes(b"project")
    monkeypatch.setattr(cst, "windows_path", lambda p: "C:\\" + str(p).lstrip("/"))
    bridge = cst.CSTBridge(installation, python)
    copyfile = windows.shutil.copyfile

    def copy_and_create_model(src, dst, *args, **kwargs):
        result = copyfile(src, dst, *args, **kwargs)
        if src == source:
            model = source.with_suffix("") / "Model"
            model.mkdir(parents=True)
            (model / "new.dat").write_bytes(b"created during snapshot")
        return result

    monkeypatch.setattr(windows.shutil, "copyfile", copy_and_create_model)
    monkeypatch.setattr(bridge, "call", lambda *a, **kw: pytest.fail("must not launch"))
    with pytest.raises(ValueError, match="changed during snapshotting"):
        bridge.submit(source, tmp_path / "jobs", {}, ["1D Results\\L"])
    job = next((tmp_path / "jobs").iterdir())
    assert runtime.read(job / "state.json")["status"] == "failed"


def test_windows_containment_checks_ignore_path_case_before_copying(tmp_path, monkeypatch):
    installation = tmp_path / "CST"
    (installation / "AMD64/python_cst_libraries").mkdir(parents=True)
    python = installation / "python.exe"
    python.write_bytes(b"Windows interpreter")
    source = tmp_path / "Project.cst"
    source.write_bytes(b"project")
    # These spellings name the same companion directory on Windows.
    root = tmp_path / "PROJECT/Model/jobs"
    monkeypatch.setattr(cst, "windows_path", lambda p: "C:\\" + str(p).lstrip("/"))
    bridge = cst.CSTBridge(installation, python)
    with pytest.raises(ValueError, match="outside.*companion"):
        bridge.submit(source, root, {}, ["1D Results\\L"])
    assert not root.exists()


@pytest.mark.parametrize("bom", [False, True])
def test_cst_native_script_uses_owned_copy_and_saves_without_starting_solver(
    tmp_path,
    monkeypatch,
    bom,
):
    native = runtime.adapter("cst")
    job = tmp_path / "job"
    (job / "work").mkdir(parents=True)
    (job / "inputs").mkdir()
    (job / "work/project.cst").write_bytes(b"working project")
    script = job / "inputs/automation.py"
    source = (
        "import sys\n"
        "assert sys.argv == [__file__]\n"
        "if __name__ == '__main__':\n"
        "    work_directory.joinpath('geometry.txt').write_text('new geometry')\n"
        "    parameters['scratch'] = 5\n"
        "    result = {'edited': True}\n"
    )
    script.write_bytes((b"\xef\xbb\xbf" if bom else b"") + source.encode())
    events = []
    project = SimpleNamespace(
        save=lambda: events.append("save"), close=lambda: events.append("close_project")
    )
    environment = SimpleNamespace(
        pid=lambda: 1,
        version=lambda: "fake CST",
        set_quiet_mode=lambda _: None,
        open_project=lambda _: project,
        close=lambda: events.append("close_application"),
    )
    monkeypatch.setattr(native, "load_cst", lambda _: (None, None, []))
    monkeypatch.setattr(native, "launch_frontend", lambda *a: environment)
    monkeypatch.setattr(native, "inspect_project", lambda *a: {"results": {}, "tree": []})
    request = dict(
        installation="CST",
        operation="project.python",
        arguments={
            "parameters": {},
            "results": [],
            "script": "inputs/automation.py",
        },
    )
    native.validate(
        request["operation"],
        request["arguments"],
        {
            "inputs/project.cst": "a" * 64,
            "inputs/automation.py": "b" * 64,
        },
    )
    result = native.execute(job, request, {})
    assert result["script_result"] == {"edited": True}
    assert request["arguments"]["parameters"] == {}
    assert (job / "work/geometry.txt").read_text() == "new geometry"
    assert events == ["save", "close_project", "close_application"]


@pytest.fixture
def solidworks_case(tmp_path, monkeypatch):
    job = tmp_path / "job"
    (job / "work").mkdir(parents=True)
    (job / "work/project.sldprt").write_bytes(b"part copy")
    events = []
    dimensions = {"D1@Sketch1": SimpleNamespace(SystemValue=0.01)}
    failures = {"claim": False, "rebuild": False, "export": False}

    def export(path, *args):
        events.append("export")
        assert args[2].kind == 9 and args[2].value is None
        if failures["export"]:
            return False
        Path(path).write_bytes(b"CAD export")
        return True

    model = SimpleNamespace(
        Parameter=lambda name: dimensions.get(name),
        ForceRebuild3=lambda _: not failures["rebuild"],
        Save3=lambda *a: True,
        GetTitle=lambda: "project.sldprt",
        ClearSelection2=lambda _: events.append("clear_selection"),
        Extension=SimpleNamespace(SaveAs=export),
    )

    def open_document(*args):
        events.append("open")
        return model

    application = SimpleNamespace(
        GetProcessID=lambda: 42,
        SetCurrentWorkingDirectory=lambda _: None,
        OpenDoc6=open_document,
        ActivateDoc3=lambda *a: model,
        CloseDoc=lambda _: events.append("close_document"),
        RevisionNumber=lambda: "fake revision",
        ExitApp=lambda: events.append("exit"),
    )
    pythoncom = SimpleNamespace(
        VT_BYREF=0x4000,
        VT_I4=3,
        VT_DISPATCH=9,
        CoInitialize=lambda: events.append("initialize"),
        CoUninitialize=lambda: events.append("uninitialize"),
        CreateBindCtx=lambda _: None,
        IID_IDispatch="IDispatch",
        com_error=type("COMError", (Exception,), {}),
    )
    moniker = SimpleNamespace(GetDisplayName=lambda *_: "SolidWorks_PID_42")
    table = [moniker]
    bindings = {id(moniker): application}

    class RunningObjectTable(list):
        def GetObject(self, entry):
            return SimpleNamespace(QueryInterface=lambda _: bindings[id(entry)])

    pythoncom.GetRunningObjectTable = lambda: RunningObjectTable(table)
    client = SimpleNamespace(
        Dispatch=lambda value: value,
        VARIANT=lambda kind, value: SimpleNamespace(kind=kind, value=value),
    )
    monkeypatch.setattr(solidworks, "load_com", lambda: (pythoncom, client))
    process = SimpleNamespace(pid=42, poll=lambda: None)
    monkeypatch.setattr(solidworks.subprocess, "Popen", lambda _: process)

    def claim(pid, start, executable):
        events.append("claim")
        assert pid == 42 and start > 0
        assert executable.name == "SLDWORKS.exe"
        if failures["claim"]:
            raise RuntimeError("Refusing an existing application session")

    request = dict(
        application="solidworks",
        installation="C:/SOLIDWORKS",
        operation="part.rebuild_export",
        arguments={
            "dimensions_si": {"D1@Sketch1": 0.02},
            "exports": ["step"],
        },
    )
    return SimpleNamespace(
        job=job,
        request=request,
        context={"claim_process": claim, "begin_external_activation": lambda _: time.time()},
        events=events,
        failures=failures,
        dimensions=dimensions,
        application=application,
        model=model,
        client=client,
        pythoncom=pythoncom,
        process=process,
        table=table,
        bindings=bindings,
    )


class LateBoundDispatch:
    """Model pywin32 invoking no-argument COM methods during attribute lookup."""

    def __init__(self, target, implicit):
        self.target = target
        self.implicit = set(implicit)
        self.methods = set()

    def _FlagAsMethod(self, *names):
        self.methods.update(names)

    def __getattr__(self, name):
        member = getattr(self.target, name)
        if name in self.implicit and name not in self.methods:
            return member()
        return member


def test_solidworks_check_resolves_registration_without_activating_com(tmp_path, monkeypatch):
    (tmp_path / "SLDWORKS.exe").write_bytes(b"fixture")
    monkeypatch.setattr(solidworks, "load_com", lambda: (None, None))
    monkeypatch.setitem(
        sys.modules, "pywintypes", SimpleNamespace(IID=lambda name: "registered-" + name)
    )
    result = solidworks.check(str(tmp_path))
    assert result["com_class"] == "registered-SldWorks.Application"
    assert result["application_started"] is False and result["model_tested"] is False


def test_solidworks_late_bound_com_methods_are_not_invoked_as_properties(solidworks_case):
    case = solidworks_case
    model = LateBoundDispatch(case.model, ("GetTitle",))
    case.application.OpenDoc6 = lambda *args: model
    case.application.ActivateDoc3 = lambda *args: model
    application = LateBoundDispatch(
        case.application, ("GetProcessID", "RevisionNumber", "ExitApp")
    )
    case.client.Dispatch = lambda _: application
    result = solidworks.execute(case.job, case.request, case.context)
    assert result["solidworks_runtime"] == {"pid": 42, "revision": "fake revision"}
    assert result["exports"] == ["work/project.step"]
    assert case.events.count("exit") == 1
    assert case.events.count("close_document") == 1


def test_solidworks_exports_all_formats_with_native_iges_suffix(solidworks_case):
    case = solidworks_case
    case.request["arguments"]["exports"] = ["step", "iges", "stl"]
    result = solidworks.execute(case.job, case.request, case.context)
    assert result["exports"] == ["work/project.step", "work/project.igs", "work/project.stl"]
    assert all((case.job / name).is_file() for name in result["exports"])


def test_solidworks_reports_actual_export_filename_casing(solidworks_case):
    case = solidworks_case
    case.request["arguments"]["exports"] = ["stl"]

    def export(path, *_):
        Path(path).with_suffix(".STL").write_bytes(b"native STL export")
        return True

    case.model.Extension.SaveAs = export
    assert solidworks.execute(case.job, case.request, case.context)["exports"] == [
        "work/project.STL"
    ]


def test_solidworks_startup_ignores_unrelated_running_sessions(solidworks_case):
    case = solidworks_case
    case.table.insert(0, SimpleNamespace(GetDisplayName=lambda *_: "SolidWorks_PID_999"))
    result = solidworks.execute(case.job, case.request, case.context)
    assert result["solidworks_runtime"]["pid"] == 42
    assert case.events.index("claim") < case.events.index("open")


def test_solidworks_startup_skips_unreadable_rot_entries(solidworks_case):
    case = solidworks_case

    def unreadable(*_):
        raise case.pythoncom.com_error("E_NOTIMPL: no display name")

    case.table.insert(0, SimpleNamespace(GetDisplayName=unreadable))
    result = solidworks.execute(case.job, case.request, case.context)
    assert result["solidworks_runtime"]["pid"] == 42
    assert case.events.index("claim") < case.events.index("open")
    assert case.events.count("exit") == 1


@pytest.mark.parametrize("stage", ["display_name", "get_object", "dispatch", "process_id"])
def test_solidworks_startup_retries_transient_com_failures(solidworks_case, monkeypatch, stage):
    case = solidworks_case
    calls = []
    table = case.pythoncom.GetRunningObjectTable()
    case.pythoncom.GetRunningObjectTable = lambda: table
    target, name = {
        "display_name": (case.table[0], "GetDisplayName"),
        "get_object": (table, "GetObject"),
        "dispatch": (case.client, "Dispatch"),
        "process_id": (case.application, "GetProcessID"),
    }[stage]
    original = getattr(target, name)

    def busy_once(*args):
        calls.append(args)
        if len(calls) == 1:
            raise case.pythoncom.com_error("RPC_E_CALL_REJECTED")
        return original(*args)

    monkeypatch.setattr(target, name, busy_once)
    monkeypatch.setattr(solidworks.time, "sleep", lambda _: None)
    result = solidworks.execute(case.job, case.request, case.context)
    assert result["solidworks_runtime"]["pid"] == 42
    assert len(calls) >= 2 and case.events.count("open") == 1


def test_solidworks_startup_bounds_persistent_com_failures(solidworks_case, monkeypatch):
    case = solidworks_case

    def unavailable(_):
        raise case.pythoncom.com_error("Disconnected object")

    case.client.Dispatch = unavailable
    clock = iter((0, 0, 121))
    monkeypatch.setattr(solidworks.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(solidworks.time, "sleep", lambda _: None)
    with pytest.raises(TimeoutError, match="startup timed out"):
        solidworks.execute(case.job, case.request, case.context)
    assert case.events == ["initialize", "claim", "uninitialize"]


@pytest.mark.parametrize("failure", ["exited", "timeout", "different_pid"])
def test_solidworks_startup_failure_never_opens_or_exits_an_unbound_session(
    solidworks_case, monkeypatch, failure,
):
    case = solidworks_case
    if failure == "exited":
        case.process.poll = lambda: 1
    elif failure == "timeout":
        case.table.clear()
        clock = iter((0, 0, 121))
        monkeypatch.setattr(solidworks.time, "monotonic", lambda: next(clock))
        monkeypatch.setattr(solidworks.time, "sleep", lambda _: None)
    else:
        case.application.GetProcessID = lambda: 999
    with pytest.raises((RuntimeError, TimeoutError)):
        solidworks.execute(case.job, case.request, case.context)
    assert "open" not in case.events and "exit" not in case.events
    assert case.events[-1] == "uninitialize"


@pytest.fixture
def solidworks_session(solidworks_case, monkeypatch):
    case = solidworks_case
    case.model.GetPathName = lambda: str(case.job / "original.sldprt")
    case.model.GetType = lambda: 1
    case.model.GetSaveFlag = lambda: True
    case.model.IsOpenedReadOnly = lambda: False
    model = LateBoundDispatch(
        case.model, ("GetTitle", "GetPathName", "GetType", "GetSaveFlag", "IsOpenedReadOnly")
    )
    case.application.GetDocuments = lambda: (model,)
    case.application.ActiveDoc = model
    application = LateBoundDispatch(
        case.application, ("GetProcessID", "RevisionNumber", "GetDocuments", "ExitApp")
    )
    case.bindings[id(case.table[0])] = application
    monkeypatch.setattr(
        solidworks, "process_executable", lambda _: Path("C:/SOLIDWORKS/SLDWORKS.exe").resolve()
    )
    monkeypatch.setattr(solidworks, "check", lambda _: {})
    return case


def test_solidworks_inspection_preserves_existing_unsaved_document(solidworks_session):
    case = solidworks_session
    result = solidworks.inspect_project("C:/SOLIDWORKS")
    assert result["pid"] == 42
    assert result["active_document"] == result["documents"][0]
    assert result["active_document"]["modified"] is True
    assert result["active_document"]["type"] == "part"
    assert result["model_modified"] is False and result["session_owned"] is False
    assert result["application_started"] is False
    assert case.events == ["initialize", "uninitialize"]


def test_solidworks_inspection_filters_open_document_without_opening_another(solidworks_session):
    case = solidworks_session
    path = case.model.GetPathName()
    assert len(solidworks.inspect_project("C:/SOLIDWORKS", path)["documents"]) == 1
    with pytest.raises(ValueError, match="not open"):
        solidworks.inspect_project("C:/SOLIDWORKS", case.job / "other.sldprt")
    assert "open" not in case.events and "exit" not in case.events
    assert case.events[-1] == "uninitialize"


def test_solidworks_inspection_accepts_an_empty_running_session(solidworks_session):
    case = solidworks_session
    case.application.GetDocuments = lambda: None
    case.application.ActiveDoc = None
    result = solidworks.inspect_project("C:/SOLIDWORKS")
    assert result["documents"] == [] and result["active_document"] is None


def test_solidworks_inspection_does_not_start_a_missing_session(solidworks_session):
    case = solidworks_session
    case.table.clear()
    with pytest.raises(RuntimeError, match="same Windows user and elevation"):
        solidworks.inspect_project("C:/SOLIDWORKS")
    assert case.events == ["initialize", "uninitialize"]


@pytest.fixture
def solidworks_multiple_sessions(solidworks_session):
    case = solidworks_session
    other = SimpleNamespace(
        GetProcessID=lambda: 999,
        RevisionNumber=lambda: "second session",
        GetDocuments=lambda: (),
        ActiveDoc=None,
    )
    entry = SimpleNamespace(GetDisplayName=lambda *_: "SolidWorks_PID_999")
    case.table.insert(0, entry)
    case.bindings[id(entry)] = other
    return case


def test_solidworks_inspection_selects_only_the_requested_installation(
    solidworks_multiple_sessions, monkeypatch,
):
    case = solidworks_multiple_sessions
    selected = Path("C:/SOLIDWORKS/SLDWORKS.exe").resolve()
    other = Path("C:/Another-SOLIDWORKS/SLDWORKS.exe").resolve()
    monkeypatch.setattr(
        solidworks, "process_executable", lambda pid: selected if pid == 42 else other
    )
    dispatched = []

    def dispatch(value):
        dispatched.append(value)
        return value

    case.client.Dispatch = dispatch
    result = solidworks.inspect_project("C:/SOLIDWORKS")
    assert result["pid"] == 42 and len(dispatched) == 1
    assert case.events == ["initialize", "uninitialize"]
    with pytest.raises(ValueError, match="different installation"):
        solidworks.inspect_project("C:/SOLIDWORKS", pid=999)
    assert len(dispatched) == 1


def test_solidworks_inspection_requires_pid_when_matching_sessions_are_ambiguous(
    solidworks_multiple_sessions,
):
    case = solidworks_multiple_sessions
    with pytest.raises(ValueError, match=r"Multiple.*--pid.*42, 999"):
        solidworks.inspect_project("C:/SOLIDWORKS")
    assert case.events == ["initialize", "uninitialize"]
    assert solidworks.inspect_project("C:/SOLIDWORKS", pid=42)["pid"] == 42
    result = solidworks.inspect_project("C:/SOLIDWORKS", pid=999)
    assert result["pid"] == 999 and result["revision"] == "second session"
    assert result["documents"] == [] and result["active_document"] is None
    assert case.events == ["initialize", "uninitialize"] * 3


def test_solidworks_inspection_does_not_fall_back_from_a_missing_pid(solidworks_session):
    case = solidworks_session
    with pytest.raises(RuntimeError, match="No matching"):
        solidworks.inspect_project("C:/SOLIDWORKS", pid=123)
    assert case.events == ["initialize", "uninitialize"]


@pytest.mark.parametrize("pid", [None, 42])
def test_solidworks_inspection_rejects_unverifiable_processes(
    solidworks_session, monkeypatch, pid,
):
    case = solidworks_session

    def denied(_):
        raise PermissionError("Cannot query process")

    monkeypatch.setattr(solidworks, "process_executable", denied)
    with pytest.raises(RuntimeError, match="No matching|Cannot verify"):
        solidworks.inspect_project("C:/SOLIDWORKS", pid=pid)
    assert case.events == ["initialize", "uninitialize"]


def test_solidworks_inspection_rejects_a_mismatched_moniker_pid(solidworks_session):
    case = solidworks_session
    case.application.GetProcessID = lambda: 999
    with pytest.raises(RuntimeError, match="different application process"):
        solidworks.inspect_project("C:/SOLIDWORKS", pid=42)
    assert case.events == ["initialize", "uninitialize"]


def test_solidworks_inspection_skips_unreadable_entries_and_reports_busy_session(
    solidworks_session,
):
    case = solidworks_session

    def unreadable(*_):
        raise case.pythoncom.com_error("No display name")

    case.table.insert(0, SimpleNamespace(GetDisplayName=unreadable))
    assert solidworks.inspect_project("C:/SOLIDWORKS")["pid"] == 42
    case.client.Dispatch = unreadable
    with pytest.raises(RuntimeError, match="PID 42.*busy"):
        solidworks.inspect_project("C:/SOLIDWORKS", pid=42)
    assert case.events == ["initialize", "uninitialize"] * 2


@pytest.mark.parametrize("pid", [0, -1, True, "42", 2**32])
def test_solidworks_inspection_validates_pid_before_native_access(pid):
    with pytest.raises(ValueError, match="positive Windows process ID"):
        solidworks.inspect_project("C:/SOLIDWORKS", pid=pid)


@pytest.mark.parametrize("kwargs", [{"paths": ["result"]}, {"allow_open": True}])
def test_solidworks_inspection_rejects_opening_and_solver_results(kwargs):
    with pytest.raises(ValueError, match="omit --result and --allow-open"):
        solidworks.inspect_project("C:/SOLIDWORKS", **kwargs)


@pytest.mark.parametrize("pid", [None, 42])
def test_windows_inspection_cli_forwards_optional_native_arguments(
    cli_parser, monkeypatch, capsys, pid
):
    calls = []
    monkeypatch.setattr(windows.WindowsBridge, "__init__", lambda *args: None)
    monkeypatch.setattr(
        windows.WindowsBridge, "inspect",
        lambda self, project, results, **kwargs:
        calls.append((project, results, kwargs)) or {"documents": []},
    )
    argv = [
        "windows", "inspect", "--application", "solidworks",
        "--installation", "C:/SOLIDWORKS", "--python", "C:/Python/python.exe",
    ]
    if pid is not None:
        argv.extend(("--pid", str(pid)))
    args = cli_parser.parse_args(argv)
    assert windows.main(args) == 0
    assert calls == [(None, [], {"allow_open": False, "pid": pid})]
    assert json.loads(capsys.readouterr().out) == {"documents": []}


def test_windows_inspection_passes_cst_paths_and_flags_to_native_runner(monkeypatch):
    bridge = object.__new__(windows.WindowsBridge)
    bridge.application = "cst"
    bridge._windows_path = lambda _: "C:\\work\\project.cst"
    calls = []
    bridge.call = lambda *args: calls.append(args) or {}
    with pytest.raises(ValueError, match="requires --project"):
        bridge.inspect()
    bridge.inspect("project.cst", ["1D Results\\test"], allow_open=True)
    assert calls == [(
        "inspect", "--project", "C:\\work\\project.cst", "--result",
        "1D Results\\test", "--allow-open",
    )]
    with pytest.raises(ValueError, match="only for SOLIDWORKS"):
        bridge.inspect("project.cst", pid=42)


def test_windows_inspection_forwards_selected_solidworks_pid():
    bridge = object.__new__(windows.WindowsBridge)
    bridge.application = "solidworks"
    calls = []
    bridge.call = lambda *args: calls.append(args) or {}
    bridge.inspect(pid=42)
    assert calls == [("inspect", "--pid", "42")]


@pytest.mark.parametrize(
    "application,pid", [("solidworks", None), ("solidworks", 42), ("cst", None)]
)
def test_native_inspection_parser_forwards_pid_only_when_requested(
    monkeypatch, capsys, application, pid,
):
    calls = []
    module = SimpleNamespace(
        inspect_project=lambda *args, **kwargs: calls.append((args, kwargs)) or {}
    )
    monkeypatch.setattr(runtime, "adapter", lambda _: module)
    argv = ["runner", "inspect", "--application", application, "--installation", "C:/Application"]
    if pid is not None:
        argv.extend(("--pid", str(pid)))
    monkeypatch.setattr(sys, "argv", argv)
    runtime.main()
    assert calls == [(("C:/Application", None, [], False), {"pid": pid} if pid else {})]
    assert json.loads(capsys.readouterr().out)["application"] == application


def test_native_inspection_parser_rejects_cst_pid(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["runner", "inspect", "--application", "cst", "--pid", "42"])
    with pytest.raises(ValueError, match="only for SOLIDWORKS"):
        runtime.main()


def test_solidworks_adapter_claims_session_then_edits_rebuilds_and_exports(solidworks_case):
    case = solidworks_case
    solidworks.validate(
        case.request["operation"],
        case.request["arguments"],
        {
            "inputs/project.sldprt": "a" * 64,
        },
    )
    result = solidworks.execute(case.job, case.request, case.context)
    assert result["dimensions_si"] == {"D1@Sketch1": 0.02}
    assert result["exports"] == ["work/project.step"]
    assert case.events == [
        "initialize",
        "claim",
        "open",
        "clear_selection",
        "export",
        "close_document",
        "exit",
        "uninitialize",
    ]


@pytest.mark.parametrize("failure", ["claim", "rebuild", "export"])
def test_solidworks_failure_preserves_unowned_sessions_and_closes_owned_ones(
    solidworks_case,
    failure,
):
    case = solidworks_case
    case.failures[failure] = True
    with pytest.raises(RuntimeError):
        solidworks.execute(case.job, case.request, case.context)
    if failure == "claim":
        assert "open" not in case.events and "exit" not in case.events
    else:
        assert "exit" in case.events
    assert case.events[-1] == "uninitialize"


@pytest.mark.parametrize(
    "arguments",
    [
        {"dimensions_si": {"D1@Sketch1": True}, "exports": ["step"]},
        {"dimensions_si": {"D1@Sketch1": float("nan")}, "exports": ["step"]},
        {"dimensions_si": {}, "exports": ["unknown"]},
        {"dimensions_si": {}, "exports": ["step", "step"]},
    ],
)
def test_solidworks_refuses_ambiguous_dimensions_and_formats(arguments):
    with pytest.raises(ValueError):
        solidworks.validate("part.rebuild_export", arguments, {"inputs/project.sldprt": "a" * 64})


def test_begin_external_activation_uses_coarse_clock_and_margin(tmp_path, monkeypatch):
    import ctypes

    calls = []
    # Fixed timestamp: 2026-01-01T00:00:00Z in 100-ns Windows FILETIME ticks.
    epoch_seconds = 1767225600.0
    ticks = int((epoch_seconds + 11_644_473_600) * 10_000_000)

    class FakeFileTime(ctypes.Structure):
        _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]

    class FakeKernel32:
        def __init__(self):
            def get_coarse(ptr):
                calls.append("GetSystemTimeAsFileTime")
                ft = ctypes.cast(ptr, ctypes.POINTER(FakeFileTime)).contents
                ft.dwLowDateTime = ticks & 0xFFFFFFFF
                ft.dwHighDateTime = ticks >> 32

            self.GetSystemTimeAsFileTime = get_coarse

        def __getattr__(self, name):
            if name == "GetSystemTimePreciseAsFileTime":
                raise AssertionError("Must use coarse GetSystemTimeAsFileTime, not precise clock")
            raise AttributeError(name)

    fake_wintypes = SimpleNamespace(FILETIME=FakeFileTime)
    monkeypatch.setattr(runtime.sys, "platform", "win32")
    monkeypatch.setattr(runtime.ctypes, "WinDLL", lambda *_a, **_kw: FakeKernel32(), raising=False)
    monkeypatch.setitem(sys.modules, "ctypes.wintypes", fake_wintypes)
    monkeypatch.setattr(ctypes, "wintypes", fake_wintypes, raising=False)

    not_before = runtime.begin_external_activation(tmp_path, r"C:\App\app.exe")
    assert calls == ["GetSystemTimeAsFileTime"]
    record = runtime.read(tmp_path / "external-activation.json")
    assert record["stage"] == "pending"
    assert record["started_at"] == pytest.approx(epoch_seconds, abs=1e-5)
    assert record["not_before"] == pytest.approx(
        epoch_seconds - runtime.EXTERNAL_ACTIVATION_CLOCK_MARGIN_SECONDS, abs=1e-5
    )
    assert not_before == record["not_before"]
    # A process created in the same 15.625 ms coarse tick must not be rejected.
    assert (epoch_seconds - 0.015625) >= not_before
    # A pre-existing process started 1 second earlier is still rejected.
    assert (epoch_seconds - 1.0) < not_before


def test_wait_and_worker_use_monotonic_deadlines_immune_to_wall_clock_skew(
    sealed_job, tmp_path, monkeypatch
):
    job, _ = sealed_job
    runtime.write(job / "state.json", {"status": "running"})
    # Skew created_at 2 hours into the past relative to wall-clock time.time().
    request = runtime.read(job / "request.json")
    request["created_at"] = 1000.0
    request["timeout"] = 60.0
    runtime.write(job / "request.json", request)

    # 1) windows.wait() reads request.json once and survives huge wall-clock jumps.
    reads = []
    real_read = runtime.read

    def counting_read(path):
        reads.append(Path(path).name)
        return real_read(path)

    poll_count = [0]
    mono = [10.0]

    def fake_sleep(_):
        poll_count[0] += 1
        mono[0] += 1.0
        if poll_count[0] == 2:
            runtime.write(job / "state.json", {"status": "cancelled"})

    monkeypatch.setattr(runtime, "read", counting_read)
    monkeypatch.setattr(windows.time, "time", lambda: 1000.0 + 7200.0)
    monkeypatch.setattr(windows.time, "monotonic", lambda: mono[0])
    monkeypatch.setattr(windows.time, "sleep", fake_sleep)
    assert windows.wait(job)["status"] == "cancelled"
    assert reads.count("request.json") == 1

    # 2) runtime.worker() assignment wait uses monotonic clock, not skewed wall clock.
    worker_job = tmp_path / "worker_job"
    worker_job.mkdir()
    runtime.write(worker_job / "request.json", request)
    worker_mono = iter((0.0, 10.0, 65.0))
    monkeypatch.setattr(runtime.time, "time", lambda: 1000.0 + 7200.0)
    monkeypatch.setattr(runtime.time, "monotonic", lambda: next(worker_mono))
    monkeypatch.setattr(runtime.time, "sleep", lambda _: None)
    with pytest.raises(TimeoutError, match="assignment deadline"):
        runtime.worker(worker_job)


def test_installation_lock_key_canonicalization_and_localappdata_fallback(monkeypatch, tmp_path):
    keys = {
        runtime.installation_lock_key(variant)
        for variant in (
            r"C:\Program Files (x86)\CST Studio Suite 2024",
            r"C:\Program Files (x86)\CST Studio Suite 2024\\",
            "c:/Program Files (x86)/CST Studio Suite 2024/",
            r"C:\Program Files (x86)\Other\..\CST Studio Suite 2024",
        )
    }
    assert len(keys) == 1

    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.setenv("TEMP", str(tmp_path / "win_temp"))
    assert runtime.lock_directory("cst") == tmp_path / "win_temp" / "Simjecture" / "cst-locks"

    monkeypatch.setenv("LOCALAPPDATA", "   ")
    monkeypatch.delenv("TEMP", raising=False)
    monkeypatch.delenv("TMP", raising=False)
    monkeypatch.setattr(runtime.tempfile, "gettempdir", lambda: str(tmp_path / "sys_tmp"))
    assert runtime.lock_directory("solidworks") == (
        tmp_path / "sys_tmp" / "Simjecture" / "solidworks-locks"
    )


def test_path_translation_bare_drives_uncreated_roots_native_win32_and_missing_wslpath(
    tmp_path, monkeypatch
):
    wsl_calls = []

    def fake_run(argv, **kwargs):
        wsl_calls.append((argv, kwargs))
        assert kwargs.get("encoding") == "utf-8" and kwargs.get("errors") == "replace"
        flag, target = argv[1], argv[2]
        if flag == "-u":
            assert target.startswith(("C:\\", "c:\\"))
            return SimpleNamespace(returncode=0, stdout="/mnt/c\n", stderr="")
        if flag == "-w":
            assert Path(target).exists(), f"wslpath -w received nonexistent path: {target}"
            return SimpleNamespace(returncode=0, stdout="C:\\existing_root\n", stderr="")
        raise AssertionError(argv)

    monkeypatch.setattr(windows.shutil, "which", lambda name: "/usr/bin/wslpath")
    monkeypatch.setattr(windows.subprocess, "run", fake_run)

    # Bare drive prefixes convert cleanly; drive-relative paths are rejected explicitly.
    assert windows.linux_path("C:") == Path("/mnt/c")
    assert windows.linux_path("c:") == Path("/mnt/c")
    assert windows.windows_path("C:") == "C:\\"
    with pytest.raises(ValueError, match="drive root"):
        windows.linux_path("C:relative.cst")

    # Uncreated multi-level --job-root translates via deepest existing ancestor.
    uncreated = tmp_path / "level1" / "level2" / "jobs"
    assert not uncreated.exists()
    translated = windows.windows_path(uncreated)
    assert translated == r"C:\existing_root\level1\level2\jobs"
    assert not uncreated.exists()

    # Missing wslpath on non-WSL Linux raises clean RuntimeError, never FileNotFoundError.
    monkeypatch.setattr(windows.shutil, "which", lambda _: None)
    with pytest.raises(RuntimeError, match="wslpath is unavailable"):
        windows.windows_path(tmp_path)
    with pytest.raises(RuntimeError, match="wslpath is unavailable"):
        windows.linux_path(r"C:\CST")

    # Native Windows resolves directly without ever invoking wslpath.
    monkeypatch.setattr(windows.sys, "platform", "win32")
    monkeypatch.setattr(
        windows.subprocess, "run", lambda *a, **kw: pytest.fail("must not invoke wslpath on win32")
    )
    assert windows.linux_path(tmp_path) == tmp_path.resolve()
    assert windows.windows_path(tmp_path) == str(tmp_path.resolve())


def test_windows_bridge_call_uses_utf8_and_parses_json_past_vendor_banners(monkeypatch):
    bridge = object.__new__(windows.WindowsBridge)
    bridge.application = "cst"
    bridge.installation = Path("/mnt/c/CST")
    bridge.python = Path("/mnt/c/Python/python.exe")
    bridge.runner = Path(runtime.__file__).resolve()
    bridge._windows_path = lambda p: "C:\\" + str(p).lstrip("/")
    observed = {}
    payload = {"protocol": runtime.PROTOCOL, "application": "cst", "ok": True, "label": "μm"}

    def fake_run(command, **kwargs):
        observed.update(command=command, kwargs=kwargs)
        stdout = (
            "Vendor startup banner\r\n"
            + json.dumps(payload, ensure_ascii=False)
            + "\r\nVendor shutdown notice\r\n\r\n"
        )
        return SimpleNamespace(returncode=0, stdout=stdout, stderr="")

    monkeypatch.setattr(windows.subprocess, "run", fake_run)
    assert bridge.call("check") == payload
    assert observed["kwargs"]["encoding"] == "utf-8"
    assert observed["kwargs"]["errors"] == "replace"

    monkeypatch.setattr(
        windows.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(returncode=0, stdout="  \r\n\n", stderr=""),
    )
    with pytest.raises(RuntimeError, match="no response"):
        bridge.call("check")

    monkeypatch.setattr(
        windows.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(returncode=0, stdout="non-json banner\n", stderr=""),
    )
    with pytest.raises(ValueError, match="invalid JSON"):
        bridge.call("check")



def test_check_and_inspect_cli_forward_custom_timeout_and_reject_invalid_values(
    cli_parser, monkeypatch, capsys
):
    bridge = object.__new__(windows.WindowsBridge)
    bridge.application = "cst"
    bridge._windows_path = lambda _: "C:\\work\\project.cst"
    with pytest.raises(ValueError, match="positive finite"):
        bridge.check(timeout=0)
    with pytest.raises(ValueError, match="positive finite"):
        bridge.inspect("project.cst", timeout=float("nan"))

    recorded = []
    monkeypatch.setattr(windows.WindowsBridge, "__init__", lambda *args: None)
    monkeypatch.setattr(
        windows.WindowsBridge,
        "check",
        lambda self, **kw: recorded.append(("check", kw)) or {"interfaces_loaded": True},
    )
    monkeypatch.setattr(
        windows.WindowsBridge,
        "inspect",
        lambda self, project, results, **kw: (
            recorded.append(("inspect", project, results, kw)) or {"mode": "offline"}
        ),
    )
    check_args = cli_parser.parse_args(
        [
            "windows",
            "check",
            "--application",
            "zemax",
            "--installation",
            "C:/Zemax",
            "--python",
            "C:/Python/python.exe",
            "--timeout",
            "120",
        ]
    )
    assert windows.main(check_args) == 0
    inspect_args = cli_parser.parse_args(
        [
            "windows",
            "inspect",
            "--application",
            "zemax",
            "--installation",
            "C:/Zemax",
            "--python",
            "C:/Python/python.exe",
            "--extension",
            "--timeout",
            "95",
        ]
    )
    assert windows.main(inspect_args) == 0
    capsys.readouterr()
    assert recorded == [
        ("check", {"timeout": 120.0}),
        (
            "inspect",
            None,
            [],
            {"allow_open": False, "pid": None, "extension": True, "timeout": 95.0},
        ),
    ]


def test_cli_windows_and_cst_convert_value_errors_into_clean_parser_errors(capsys):
    from conjecture_solver import cli

    with pytest.raises(SystemExit) as raised_win:
        cli.main(
            [
                "windows",
                "submit",
                "--application",
                "cst",
                "--installation",
                "/nonexistent/cst",
                "--python",
                "/nonexistent/python.exe",
                "--project",
                "/nonexistent/p.cst",
                "--job-root",
                "/nonexistent/jobs",
                "--operation",
                "magnetostatic.solve",
                "--arguments",
                "{invalid-json",
            ]
        )
    assert raised_win.value.code == 2
    assert "error:" in capsys.readouterr().err

    with pytest.raises(SystemExit) as raised_cst:
        cli.main(["cst", "check", "--installation", "/nonexistent/cst", "--python", "/nonexistent"])
    assert raised_cst.value.code == 2
    assert "error:" in capsys.readouterr().err



@pytest.mark.parametrize("worker_exits_in_grace", [True, False])
def test_supervise_two_stage_graceful_shutdown_and_single_terminate(
    sealed_job, tmp_path, monkeypatch, worker_exits_in_grace
):
    job, request = sealed_job
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "appdata"))
    events = []
    sleeps = []

    class FakeJob:
        def __init__(self, name=None):
            events.append(("create_job", name))

        def assign(self, child):
            events.append(("assign", child.pid))

        def terminate(self):
            events.append(("terminate",))

        def close(self):
            events.append(("close",))

    class FakeChild:
        pid = 777
        returncode = None

        def poll(self):
            if (job / "soft-stop").exists() and worker_exits_in_grace:
                self.returncode = 0
            return self.returncode

        def wait(self, timeout=None):
            self.returncode = 125 if self.returncode is None else self.returncode
            return self.returncode

        def kill(self):
            events.append(("kill",))

    fake_adapter = SimpleNamespace(
        LOCK_SCOPE="seat-pool",
        GRACE_SECONDS=2.0,
        POST_KILL_COOLDOWN_SECONDS=0.5,
        validate=lambda *a: None,
    )
    mono = [100.0]

    def fake_sleep(dt):
        sleeps.append(dt)
        mono[0] += max(0.5, dt)

    poll_calls = [0]

    def fake_stopped(job_dir, req, *, deadline=None):
        poll_calls[0] += 1
        if poll_calls[0] >= 4:
            return "timed_out"
        return None

    monkeypatch.setattr(runtime, "WindowsJob", FakeJob)
    monkeypatch.setattr(runtime, "adapter", lambda _: fake_adapter)
    monkeypatch.setattr(runtime, "verify_inputs", lambda *a: None)
    monkeypatch.setattr(runtime, "stopped", fake_stopped)
    monkeypatch.setattr(runtime.subprocess, "Popen", lambda *a, **kw: FakeChild())
    monkeypatch.setattr(runtime.time, "monotonic", lambda: mono[0])
    monkeypatch.setattr(runtime.time, "sleep", fake_sleep)

    runtime.supervise(job, _try_lock=lambda _h: None)
    state = runtime.read(job / "state.json")
    assert state["status"] == "timed_out"
    assert state["lock_scope"] == "seat-pool"
    assert state["lock_slot"] == 0
    assert (job / "soft-stop").is_file()
    # W-14: native_job.terminate() must be called exactly once, never duplicated in finally.
    assert events.count(("terminate",)) == 1
    assert events.count(("close",)) == 1
    if worker_exits_in_grace:
        assert 0.5 not in sleeps
    else:
        assert 0.5 in sleeps


def test_delegated_inspect_validation_rejects_unsupported_flags_without_hardcoding():
    with pytest.raises(ValueError, match="--extension is not supported"):
        runtime.validate_inspect_args("cst", project="model.cst", extension=True)
    with pytest.raises(ValueError, match="--extension is not supported"):
        runtime.validate_inspect_args("solidworks", extension=True)
    with pytest.raises(ValueError, match="only for SOLIDWORKS"):
        runtime.validate_inspect_args("zemax", project="lens.zmx", pid=42)
