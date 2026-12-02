"""把采集节点的【开箱即用 exe 包】打成内存 zip,供网页下载。

下发的是 collector/dist_pack/ 目录(本机 PyInstaller 预打好的成品):
  collector-node.exe    带 Python 运行时,双击即用,不用装 Python
  config.toml.example   配置模板(用户复制成 config.toml 填云端地址+密钥)
  使用说明.md

为什么下发预打好的 exe、而不是现打:PyInstaller 的 exe 与打包机 OS 绑定,
云端一般是 Linux 容器,打不出 Windows exe。所以由开发者在 Windows 本机
`python build_exe.py` 打好,产物落到 dist_pack/(build_exe 会自动同步),
随后 COPY 进镜像,这里原样打 zip 吐出去。

绝不带:登录态(browser_data)、真实 config.toml(含密钥)——dist_pack 里本就没有,
只有空模板。用户解压后自己填 config.toml,泄露不了密钥或登录态。

dist_pack 定位:app/ -> backend/ -> 根/容器 /app 下的 collector/dist_pack。
容器里由 Dockerfile COPY collector/ 带入(见 backend/Dockerfile)。
"""
import io
import os
import zipfile
from pathlib import Path

# app/ -> backend/ -> 根 -> collector/dist_pack
PACK_DIR = Path(__file__).resolve().parent.parent.parent / "collector" / "dist_pack"


def build_zip_bytes() -> bytes:
    """打包 dist_pack 成 zip,返回字节。

    目录不存在或为空(开发者还没跑 build_exe.py 生成 exe)则抛 FileNotFoundError,
    路由层据此回 500 提示"服务端未包含采集节点安装包"。
    """
    if not PACK_DIR.is_dir():
        raise FileNotFoundError(f"找不到采集节点安装包目录: {PACK_DIR}")

    buf = io.BytesIO()
    has_file = False
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for dirpath, _dirnames, filenames in os.walk(PACK_DIR):
            for fn in filenames:
                full = os.path.join(dirpath, fn)
                rel = os.path.relpath(full, PACK_DIR)
                # 下发时把 config.toml.example 改名成 config.toml,
                # 用户解压出来直接填,不用手动去 .example 后缀。
                # 源目录里保留 .example 命名,明确它只是模板。
                if rel == "config.toml.example":
                    rel = "config.toml"
                # zip 内统一放 collector-node/ 前缀下,解压出来就是一个文件夹(用英文名避免乱码)
                zf.write(full, os.path.join("collector-node", rel))
                has_file = True
    if not has_file:
        raise FileNotFoundError(f"采集节点安装包目录为空: {PACK_DIR}")
    return buf.getvalue()
