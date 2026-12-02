"""一键打包采集节点为单个 exe。

用法:在 collector 目录里执行
    python build_exe.py

前提:pip install pyinstaller
产物:dist/collector-node.exe(带 Python 运行时,双击即用,不用装 Python)
     (文件名用英文,避免中文名在某些环境下乱码/无法执行)

打完后把这三样放同一目录发给使用者即可:
    collector-node.exe
    config.toml            (由 config.toml.example 改好:云端地址 + 密钥)
    使用说明.md
浏览器登录态目录 browser_data 会在首次"起浏览器登录"后自动生成,不用手动带。
"""
import subprocess
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent
_SPEC = _ROOT / "collector-node.spec"


def main():
    if not _SPEC.exists():
        print(f"[错误] 找不到 spec 文件:{_SPEC}")
        sys.exit(1)
    # 【打包环境自检】企业线本地还原要 py_mini_racer(自带 V8),它目前只在 3.13 有
    # 预编译 wheel。用当前解释器打包,所以当前解释器必须是 3.13 且已装 py_mini_racer,
    # 否则打出来的 exe 一跑企业线就报"mini_racer 不可用"。这里提前拦下,给清楚指引。
    if sys.version_info[:2] != (3, 13):
        print(f"[错误] 当前 Python 是 {sys.version.split()[0]},企业线依赖的 py_mini_racer "
              "需用 Python 3.13 打包。请用 3.13 的解释器/venv 跑本脚本(如 py -3.13)。")
        sys.exit(1)
    try:
        import py_mini_racer  # noqa: F401
    except Exception:
        print("[错误] 未装 py_mini_racer。请先:pip install -r requirements.txt")
        sys.exit(1)
    # 用当前解释器调 PyInstaller,避免 Scripts 不在 PATH 的问题
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm",
           "--clean", str(_SPEC)]
    print("[打包] 执行:", " ".join(cmd))
    ret = subprocess.call(cmd, cwd=str(_ROOT))
    if ret != 0:
        print(f"[失败] PyInstaller 退出码 {ret}")
        sys.exit(ret)
    out = _ROOT / "dist" / "collector-node.exe"
    if not out.exists():
        print("[完成] PyInstaller 跑完,但没找到 dist/collector-node.exe,检查上面输出。")
        return
    size_mb = out.stat().st_size / 1024 / 1024
    print(f"\n[完成] 产物:{out}  ({size_mb:.1f} MB)")
    # 同步到 dist_pack:云端"下载采集节点"接口打包的就是这个目录(exe+模板+说明),
    # 所以每次重打 exe 都要更新它,否则用户下到的还是旧 exe。
    _sync_dist_pack(out)


def _sync_dist_pack(exe_path: Path):
    """把最新 exe + config 模板 + 使用说明 同步进 dist_pack(下载接口的取件处)。"""
    import shutil
    pack = _ROOT / "dist_pack"
    pack.mkdir(exist_ok=True)
    shutil.copy2(exe_path, pack / "collector-node.exe")
    for name in ("config.toml.example", "使用说明.md"):
        src = _ROOT / name
        if src.exists():
            shutil.copy2(src, pack / name)
    print(f"[同步] 已更新 {pack}(exe + config.toml.example + 使用说明.md)。")
    print("云端『下载采集节点』现在下发的就是这个包,双击 exe 即用。")


if __name__ == "__main__":
    main()
