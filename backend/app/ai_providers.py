"""Provider-specific capabilities; compatible gateways retain their own limits."""
from urllib.parse import urlsplit

DEEPSEEK_MAX_OUTPUT = 393216


def is_deepseek_official(base):
    try:
        address = urlsplit(base.strip())
        return (address.scheme == 'https' and address.hostname == 'api.deepseek.com'
                and address.port in (None, 443) and not address.username and not address.password
                and not address.query and not address.fragment)
    except ValueError:
        return False


def validate_output_limit(base, limit):
    if is_deepseek_official(base) and limit and limit > DEEPSEEK_MAX_OUTPUT:
        raise ValueError(f'DeepSeek 官方最大输出为 {DEEPSEEK_MAX_OUTPUT} Token（384K）')
