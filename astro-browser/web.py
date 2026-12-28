"""Render health/wake listener. No public browser-control endpoint or CDP port."""
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
import os
import signal
import threading
import time
from agent import run

class State:
    connected = False
    last_failure = False

def load_config():
    config = json.loads(os.environ['ASTRO_BROWSER_CONFIG'])
    if config.get('origin') != 'https://astro-host-telegram-gateway.nearbyzinnia16.chatgpt.site':
        raise ValueError('Unexpected gateway')
    if not config.get('agentKey') or not config.get('serverId'):
        raise ValueError('Missing Agent configuration')
    # This is hosted outside the chat but remains subject to Render idle suspension.
    config['temporary'] = True
    return config

def worker(config):
    while True:
        try:
            asyncio.run(run(config))
            # Revoked keys return normally. Stop rather than reconnect indefinitely.
            State.last_failure = True
            return
        except Exception:
            State.last_failure = True
            print('Browser start failed; retrying in 15 seconds', flush=True)
            time.sleep(15)

def handler_for(key):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass
        def send_json(self, code, value):
            payload = json.dumps(value).encode()
            self.send_response(code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        def do_GET(self):
            if self.path == '/health':
                # HTTP availability deliberately does not claim Chromium is ready.
                self.send_json(200, {'http': True, 'browserReady': 'check ASTRO heartbeat'})
            else:
                self.send_json(404, {'error': 'Not found'})
        def do_POST(self):
            expected = 'Bearer ' + key
            if self.path != '/wake' or not hmac.compare_digest(self.headers.get('Authorization', ''), expected):
                self.send_json(404, {'error': 'Not found'})
                return
            self.send_json(202, {'accepted': True, 'browserReady': 'check ASTRO heartbeat'})
    return Handler

if __name__ == '__main__':
    config = load_config()
    threading.Thread(target=worker, args=(config,), daemon=True).start()
    server = ThreadingHTTPServer(('0.0.0.0', int(os.environ.get('PORT', '10000'))), handler_for(config['agentKey']))
    signal.signal(signal.SIGTERM, lambda *_: os._exit(0))
    server.serve_forever()
