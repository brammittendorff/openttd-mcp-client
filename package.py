"""Makes the ready-to-use archive for Linux or macOS from a finished build: the client, OpenGFX, a private Python with all libraries, and
every licence text. Run it on the system it is for, after client/build.sh. Needs Git. Windows has package.ps1.

usage: python3 package.py [ARCHIVE]"""
import hashlib, os, platform, re, shutil, subprocess, sys, tarfile, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT, TMP = ROOT / "build" / "out", ROOT / "build" / "package"
P = TMP / "openttd-trainbot"
MAC = sys.platform == "darwin"
# Python without an installer, from https://github.com/astral-sh/python-build-standalone
RELEASE, VERSION = "20261215", "3.13.18"
PYTHONS = {("linux", "x86_64"): ("linux-x64", "x86_64-unknown-linux-gnu", "ff74eb4cbfedf13968cb04545b4626bbcd1c05bf976f7dbaa625cb5143ef44b7"),
           ("darwin", "arm64"): ("macos-arm64", "aarch64-apple-darwin", "d48c41b0e03bb060c3a87e18b00e4b1947671fb0286fa6c9066e1637f40c82c8")}
BUILD = "https://github.com/astral-sh/python-build-standalone"
FORBIDDEN = re.compile(r"(\.env|\.env\.(?!example$).*|secrets\.cfg|private\.cfg|openttd\.cfg|\.mcp\.json|queue\.json|.*token.*\.txt|.*\.sav|.*\.log)$")


def run(*args, **kw):
    subprocess.run([str(a) for a in args], check=True, **kw)


def fetch(url, sha=None):
    f = TMP / url.rsplit("/", 1)[1]
    with urllib.request.urlopen(url) as r, open(f, "wb") as o:
        shutil.copyfileobj(r, o)
    if sha and hashlib.sha256(f.read_bytes()).hexdigest() != sha:
        sys.exit(f"{f.name} is not the expected file")
    return f


def main():
    key = (sys.platform, platform.machine())
    if key not in PYTHONS:
        sys.exit(f"No package for {key}: the Python library numba has no ready-made build for it.")
    name, triple, sha = PYTHONS[key]
    archive = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / f"openttd-trainbot-{name}.tar.gz").absolute()
    if not (OUT / "openttd").exists() or not (OUT / "licences").exists():
        sys.exit("Build the client first: client/build.sh")
    shutil.rmtree(TMP, ignore_errors=True)
    (P / "build" / "out").mkdir(parents=True)

    # This project: only files in the repository, so never .env or data. The Windows scripts are of no use here.
    for f in subprocess.run(["git", "-C", ROOT, "ls-files"], check=True, capture_output=True, text=True).stdout.splitlines():
        if not f.startswith(".git") and not f.endswith((".ps1", ".cmd")):
            (P / f).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / f, P / f)

    # The client and its graphics.
    exe = P / "build" / "out" / "openttd"
    shutil.copy(OUT / "openttd", exe)
    run("strip", *(["-S"] if MAC else []), exe)
    if MAC:
        run("codesign", "--force", "--sign", "-", exe)           # no identity: Apple Silicon only runs programs with at least this
    for d in ("baseset", "lang", "ai", "game"):
        shutil.copytree(OUT / d, P / "build" / "out" / d)
    shutil.copytree(OUT / "licences", P / "licences")
    gfx, = (P / "build" / "out" / "baseset").glob("opengfx*.tar")
    with tarfile.open(gfx) as t:
        for m in t.getmembers():
            if m.name.endswith(("/license.txt", "/readme.txt")):
                to = "OpenGFX-GPL-2.0.txt" if m.name.endswith("license.txt") else "OpenGFX-readme.txt"
                (P / "licences" / to).write_bytes(t.extractfile(m).read())

    # A private Python: nothing is installed on the computer. The libraries keep their licence texts in site-packages/*.dist-info.
    with tarfile.open(fetch(f"{BUILD}/releases/download/{RELEASE}/cpython-{VERSION}+{RELEASE}-{triple}-install_only_stripped.tar.gz", sha)) as t:
        t.extractall(P, filter="tar")
    py, lib = P / "python" / "bin" / "python3", P / "python" / "lib" / "python3.13"
    shutil.copy(lib / "LICENSE.txt", P / "licences" / "Python.txt")
    with tarfile.open(fetch(f"{BUILD}/archive/refs/tags/{RELEASE}.tar.gz")) as t:
        texts = [m for m in t.getmembers() if re.fullmatch(r"[^/]+/LICENSE\.[^/]+\.txt", m.name)]
        if len(texts) < 10:
            sys.exit("The licence texts of the libraries inside Python were not found")
        (P / "licences" / "python-libraries").mkdir()
        for m in texts:
            (P / "licences" / "python-libraries" / m.name.split("/")[1]).write_bytes(t.extractfile(m).read())
    env = {**{k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}, "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    run(py, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "--no-compile", "--no-deps", "--only-binary", ":all:", "-r", ROOT / "requirements-package.txt", env=env)
    run(py, "-m", "pip", "check", env=env)
    run(py, "-c", "import bot, server, live_view, service, link_game, autostart", cwd=P / "trainbot", env=env | {"PYTHONPATH": str(P / "trainbot")})
    for d in ("test", "idlelib", "tkinter", "turtledemo", "ensurepip", "site-packages/pip"):     # not used, and large
        shutil.rmtree(lib / d, ignore_errors=True)
    for f in [*(P / "python" / "lib").glob("t[ck]*"), *(P / "python" / "lib").glob("itcl*"), *lib.glob("lib-dynload/_tkinter*"), *lib.glob("site-packages/pip-*")]:
        shutil.rmtree(f) if f.is_dir() else f.unlink()
    for f in (P / "python" / "bin").iterdir():                  # launchers with the path of the build computer
        if not re.fullmatch(r"python3(\.13)?", f.name):
            f.unlink()

    bad = [str(f) for f in P.rglob("*") if FORBIDDEN.match(f.name)]
    if bad or (P / "data").exists():
        sys.exit(f"These files must not be in the package: {bad or 'data'}")
    archive.unlink(missing_ok=True)

    def nobody(m):                                              # without the user name of the build computer
        m.uid = m.gid = 0
        m.uname = m.gname = ""
        return m
    with tarfile.open(archive, "w:gz") as t:
        t.add(P, "openttd-trainbot", filter=nobody)
    print(f"Made {archive.name} ({archive.stat().st_size >> 20} MB)")


if __name__ == "__main__":
    main()
