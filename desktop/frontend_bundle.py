"""Pin development UI assets so a later build cannot break an already open window."""
import hashlib
import json
from pathlib import Path
import re
import shutil
import tempfile

MARKER = '.offer-ui-snapshot.json'


def _validate(files):
    try:
        manifest = json.loads(files['.vite/manifest.json'])
        html = files['index.html'].decode('utf-8')
        if not isinstance(manifest, dict) or not manifest: raise ValueError()
        required = set()
        for item in manifest.values():
            required.add(item['file'])
            required.update(item.get('css', [])); required.update(item.get('assets', []))
            for dependency in [*item.get('imports', []), *item.get('dynamicImports', [])]:
                if dependency not in manifest: raise ValueError()
        for name in re.findall(r'\b(?:src|href)\s*=\s*["\']/?([^"\']+)', html):
            if not name.startswith(('https:', 'http:', '//', 'data:')): required.add(name)
        if not required.issubset(files): raise ValueError()
    except (KeyError, ValueError, TypeError) as error:
        raise RuntimeError('前端资源缺失或不完整，请重新构建界面') from error


def _remove_owned(path, root):
    target, parent = path.resolve(), root.resolve()
    # Cleanup stays in this app's UI cache and requires our exact ownership marker.
    if target.parent != parent or not re.fullmatch(r'[a-f0-9]{64}', target.name): return
    try:
        marker = json.loads((target/MARKER).read_text(encoding='utf-8'))
    except (OSError, ValueError): return
    if marker != {'version': 1, 'id': target.name}: return
    shutil.rmtree(target)


def snapshot_frontend(source, cache):
    source, cache = Path(source).resolve(), Path(cache).resolve()
    try:
        files = {}
        for path in sorted(source.rglob('*')):
            if not path.is_file() or path.name == MARKER: continue
            if not path.resolve().is_relative_to(source): raise RuntimeError('前端资源不能位于界面目录外')
            files[path.relative_to(source).as_posix()] = path.read_bytes()
    except OSError as error:
        raise RuntimeError('前端资源正在更新，请完成构建后重试') from error
    _validate(files)
    digest = hashlib.sha256()
    for name, data in sorted(files.items()):
        digest.update(name.encode()); digest.update(b'\0'); digest.update(hashlib.sha256(data).digest())
    key = digest.hexdigest()
    cache.mkdir(parents=True, exist_ok=True)
    destination = cache/key
    if destination.exists() and not all((destination/name).is_file() and (destination/name).read_bytes() == data
                                        for name, data in files.items()):
        _remove_owned(destination, cache)
        if destination.exists(): raise RuntimeError('前端资源缓存损坏，未覆盖未知目录')
    if not destination.exists():
        temporary = Path(tempfile.mkdtemp(prefix='.preparing-', dir=cache))
        try:
            for name, data in files.items():
                path = temporary/name; path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(data)
            (temporary/MARKER).write_text(json.dumps({'version':1,'id':key}), encoding='utf-8')
            temporary.replace(destination)
        finally:
            # The temporary path was created here, and must remain inside the cache.
            if temporary.exists() and temporary.resolve().parent == cache: shutil.rmtree(temporary)
    destination.touch()
    previous = sorted((path for path in cache.iterdir() if path.is_dir() and path != destination),
                      key=lambda path: path.stat().st_mtime_ns, reverse=True)
    owned = [path for path in previous if re.fullmatch(r'[a-f0-9]{64}',path.name) and (path/MARKER).is_file()]
    for path in owned[1:]: _remove_owned(path, cache)
    return destination
