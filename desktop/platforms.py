"""Desktop browser roles shared with the Electron host."""
import json
from pathlib import Path
from urllib.parse import urlsplit

PLATFORMS = json.loads(Path(__file__).with_name('platforms.json').read_text(encoding='utf-8'))
MEDIA_PLATFORMS = {key: value for key, value in PLATFORMS.items() if value['kind'] == 'content'}


def platform_url_allowed(platform, value):
    try:
        parsed = urlsplit(value)
        host = parsed.hostname or ''
        return parsed.scheme == 'https' and not parsed.username and not parsed.password and any(
            host == domain or host.endswith('.' + domain) for domain in PLATFORMS[platform]['hosts'])
    except (ValueError, KeyError):
        return False
