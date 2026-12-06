"""Remote worker provisioning scripts and source bundle packaging."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

HOST_SETUP = r"""
import json, os, pathlib, pwd, shutil, subprocess, sys
request = json.load(sys.stdin)
user = request.get("run_as")
if user:
    if os.geteuid() != 0:
        raise ValueError("Run-as provisioning requires a root SSH login")
    try: account = pwd.getpwnam(user)
    except KeyError:
        subprocess.run(["useradd","--system","--create-home","--home-dir","/var/lib/"+user,
                        "--shell","/usr/sbin/nologin",user], check=True,
                       stdout=sys.stderr, stderr=sys.stderr)
        account = pwd.getpwnam(user)
    root = pathlib.Path(request["root"])
    root.mkdir(parents=True,exist_ok=True)
    os.chown(root,account.pw_uid,account.pw_gid)
needed = "proot" if request["backend"] == "proot-cooperative" else "bwrap"
if request["backend"] != "process-cooperative" and not shutil.which(needed):
    if os.geteuid() != 0 or not shutil.which("apt-get"):
        raise ValueError("Install "+needed+" before preparing this worker")
    subprocess.run(["apt-get","update"],check=True,stdout=sys.stderr,stderr=sys.stderr)
    subprocess.run(["apt-get","install","-y","proot" if needed=="proot" else "bubblewrap"],
                   check=True,stdout=sys.stderr,stderr=sys.stderr)
print(json.dumps({"ok":True,"result":{"ready":True}}))
"""

BOOTSTRAP = r"""
import base64, hashlib, io, json, os, pathlib, shutil, subprocess, sys, urllib.request, zipfile
request = json.load(sys.stdin)
root = pathlib.Path(request["root"])
root.mkdir(parents=True,exist_ok=True)
os.chdir(root)
bundle = base64.b64decode(request["source"])
digest = hashlib.sha256(bundle + request["package_version"].encode()).hexdigest()
program = root / "programs" / digest
program.mkdir(parents=True, exist_ok=True)
source = program / "source"
source.mkdir(exist_ok=True)
with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
    for entry in archive.infolist():
        path = pathlib.Path(entry.filename)
        if path.is_absolute() or ".." in path.parts:
            raise ValueError("Unsafe worker source bundle")
        target = source / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(archive.read(entry))
        if path.name == "ssh_askpass.py": target.chmod(0o755)
venv = program / "venv"
python = venv / "bin/python"
if not (program / "install-complete").exists():
    uv = shutil.which("uv")
    if not uv and (root / "bootstrap/bin/uv").is_file():
        uv = str(root / "bootstrap/bin/uv")
    if not uv:
        bootstrap = root / "bootstrap"
        bootstrap.mkdir(exist_ok=True)
        installer = bootstrap / "uv-install.sh"
        if shutil.which("curl"):
            subprocess.run(["curl","--fail","--location","--silent","--show-error",
                            "--retry","3","--connect-timeout","20","--max-time","120",
                            "--output",str(installer),"https://astral.sh/uv/install.sh"],
                           check=True,stdout=sys.stderr,stderr=sys.stderr)
        else:
            download = urllib.request.Request("https://astral.sh/uv/install.sh",
                                               headers={"User-Agent":"simjecture-worker"})
            with urllib.request.urlopen(download,timeout=60) as response:
                installer.write_bytes(response.read())
        environment = dict(os.environ, UV_INSTALL_DIR=str(bootstrap / "bin"), UV_NO_MODIFY_PATH="1")
        subprocess.run(["sh",str(installer)],env=environment,check=True,
                       stdout=sys.stderr,stderr=sys.stderr)
        uv = str(bootstrap / "bin/uv")
    environment = dict(os.environ, UV_PYTHON_INSTALL_DIR=str(root / "python"),
                       UV_CACHE_DIR=str(root / "cache"), UV_NO_CONFIG="1")
    if not python.exists():
        subprocess.run([uv,"venv","--python","3.12","--python-preference","only-managed",str(venv)],
                       env=environment,check=True,stdout=sys.stderr,stderr=sys.stderr)
    subprocess.run([uv,"pip","install","--python",str(python),
                    "simjecture[process,flash-demo]=="+request["package_version"]],env=environment,
                   check=True,stdout=sys.stderr,stderr=sys.stderr)
    subprocess.run([str(python), "-c",
      "import sysconfig,pathlib; pathlib.Path(sysconfig.get_paths()['purelib'],"
      "'simjecture-worker-source.pth').write_text("
      + repr("import sys; sys.path.insert(0, " + repr(str(source)) + ")\n") + ")"], check=True)
    subprocess.run([str(python),"-c","import numpy,h5py,psutil,pydantic"],check=True)
    (program / "install-complete").write_text(digest)
print(json.dumps({"ok":True,"result":{"python":str(python),
                 "source_sha256":hashlib.sha256(bundle).hexdigest(),"program_sha256":digest}}))
"""


def build_source_bundle() -> bytes:
    package_dir = Path(__file__).parent
    source = io.BytesIO()
    with zipfile.ZipFile(source, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(package_dir.rglob("*.py")):
            if "__pycache__" not in path.parts and "builtin_skills" not in path.parts:
                rel = path.relative_to(package_dir).as_posix()
                entry = zipfile.ZipInfo("conjecture_solver/" + rel)
                entry.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(entry, path.read_bytes())
    return source.getvalue()
