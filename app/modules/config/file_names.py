"""Filesystem-safe identity prefixes for saved configuration files."""
from ipaddress import IPv6Address

from werkzeug.utils import secure_filename


def server_config_prefix(address):
    text = str(address)
    if ':' in text and '%' not in text:
        try:
            IPv6Address(text)
        except ValueError:
            pass
        else:
            # Preserve the address's colons injectively rather than removing
            # them. The marker cannot be a valid DNS label or an IPv4 address.
            return 'ipv6_' + text.replace(':', '_')
    return secure_filename(text)
