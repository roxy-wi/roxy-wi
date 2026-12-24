"""Render the installer's real template with a self-contained health check."""
from pathlib import Path

from jinja2 import StrictUndefined, Template


if __name__ == '__main__':
    source = Path(__file__).resolve().parents[2] / 'app/scripts/ansible/roles/haproxy/templates/haproxy.cfg.j2'
    print(Template(source.read_text(), undefined=StrictUndefined).render(
        SOCK_PORT=1999, STAT_PORT=8085, STATS_USER='test', STATS_PASS='test-only'))
    print("""
backend roxywi_ci
    server one 127.0.0.1:8085 check inter 100ms rise 1 fall 1 weight 100
""")
