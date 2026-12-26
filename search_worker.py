# SPDX-License-Identifier: AGPL-3.0-or-later
"""SearXNG companion for Model Desk. Source is included in the Windows ZIP."""
from __future__ import annotations

import hmac
import json
import logging
import os
from pathlib import Path
import secrets
import sys
import threading
from urllib.parse import parse_qs


def protected(application, key):
    """Expose only health and JSON search requests to this Desk session."""
    def handle(environ, respond):
        def reject():
            respond("403 Forbidden", [("Content-Length","0")])
            return [b'']
        token = environ.pop('HTTP_X_DESK_SEARCH', '')
        if (environ.get('REQUEST_METHOD') != 'GET' or environ.get('REMOTE_ADDR') != '127.0.0.1'
                or not token.isascii() or not hmac.compare_digest(token,key)):
            return reject()
        path = environ['PATH_INFO']
        if path == '/search':
            fields = parse_qs(environ.get('QUERY_STRING',''), keep_blank_values=True)
            if (set(fields) != {'q','format'} or fields['format'] != ['json'] or
                    len(fields['q']) != 1 or not 1 <= len(fields['q'][0].strip()) <= 500):
                return reject()
        elif path != '/healthz':
            return reject()
        environ['HTTP_X_REAL_IP'] = '127.0.0.1'
        return application(environ, respond)
    return handle


def monitor_owner():
    # The private pipe reaches EOF on normal shutdown, a console close or a crash.
    try:
        sys.stdin.buffer.read(1)
    finally:
        os._exit(0)


def main():
    threading.Thread(target=monitor_owner, daemon=True).start()
    root = Path(__file__).resolve().parent / 'runtime' / 'search'
    sys.path.insert(0,str(root))
    os.chdir(root)
    for name in list(os.environ):
        if name.upper().startswith(('SEARXNG_', 'FLASK_', 'WERKZEUG_')):
            del os.environ[name]
    os.environ.update(SEARXNG_SETTINGS_PATH=str(root/'desk-settings.yml'),
                      SEARXNG_SECRET=secrets.token_hex(32))
    # An ASCII path also works in Windows user profiles containing Korean names.
    if os.name == 'nt' and (root/'certifi/cacert.pem').is_file():
        os.environ['SSL_CERT_FILE'] = 'certifi/cacert.pem'
    if sys.platform=='win32':
        import asyncio
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    logging.disable(logging.WARNING)
    from waitress import create_server
    from searx.webapp import app
    from searx.engines import engines
    if not engines:
        raise RuntimeError('SearXNG engines unavailable')
    key = secrets.token_hex(32)
    server = create_server(protected(app,key),host='127.0.0.1',port=0,threads=3,
                           channel_timeout=15,max_request_body_size=1024,max_request_header_size=16384)
    print(json.dumps(dict(port=int(server.effective_port), token=key)),flush=True)
    server.run()


if __name__ == '__main__':
    main()
