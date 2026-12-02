"""构建管理页面、Python 服务与自带 Chromium 的 Electron 便携软件。"""
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
DIRECTORY = ROOT / "desktop"


def main():
    if sys.version_info[:2] != (3, 13) or sys.platform != "win32":
        raise RuntimeError("请使用 Windows x64 上的 Python 3.13 构建")
    npm = shutil.which("npm.cmd")
    if not npm:
        raise RuntimeError("构建机需要 Node.js/npm")
    subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-s', 'desktop/tests',
                    '-p', 'test_storage_upgrade.py', '-v'], cwd=ROOT, check=True)
    subprocess.run([npm, "run", "install-runtime"], cwd=DIRECTORY, check=True)
    subprocess.run([npm, "run", "build"], cwd=ROOT / "frontend", check=True)
    subprocess.run([
        sys.executable, "-m", "PyInstaller", "--noconfirm",
        "--distpath", str(DIRECTORY / "dist" / "worker"),
        "--workpath", str(DIRECTORY / "build" / "package"),
        str(DIRECTORY / "offer-desktop.spec"),
    ], cwd=ROOT, check=True)
    subprocess.run([npm, "run", "package"], cwd=DIRECTORY, check=True)
    output = DIRECTORY / "dist" / "electron" / "offer-desktop-electron.exe"
    print(f"[完成] {output} ({output.stat().st_size / 1024 / 1024:.1f} MiB)")


if __name__ == "__main__":
    main()
