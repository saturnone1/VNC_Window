import asyncio
import errno
import ipaddress
import json
import logging
import os
import socket
import sys
import threading
import urllib.parse
import webbrowser

from websockets.exceptions import ConnectionClosedError, ConnectionClosedOK
from websockets.legacy import server as ws_server

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')

if getattr(sys, 'frozen', False) and hasattr(sys, '_MEIPASS'):
    BASE_DIR = sys._MEIPASS
    CLIENT_DIR = os.path.join(BASE_DIR, 'client')
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    CLIENT_DIR = os.path.join(BASE_DIR, '..', 'client')
PORT = int(os.environ.get('VNC_RELAY_PORT', '8080'))
DISCOVERY_PORT = 37020
AGENT_DISCOVERY_PORT = 37021
DISCOVERY_REQUEST = b'VNC_BROWSER_DISCOVER_V1'
CONNECT_REQUEST_PREFIX = b'VNC_BROWSER_CONNECT_V1:'
MAX_MESSAGE_SIZE = 32 * 1024 * 1024

agents = {}  # id -> {'ws': websocket, 'viewers': set()}
agents_lock = asyncio.Lock()

MIME_TYPES = {
    '.html': 'text/html',
    '.js': 'application/javascript',
    '.css': 'text/css',
    '.json': 'application/json',
    '.png': 'image/png',
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.svg': 'image/svg+xml',
    '.txt': 'text/plain',
}


class DiscoveryProtocol(asyncio.DatagramProtocol):
    def __init__(self, relay_port):
        self.relay_port = relay_port
        self.transport = None

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        if data == DISCOVERY_REQUEST:
            response = ('VNC_BROWSER_RELAY_V1:%s' % self.relay_port).encode('ascii')
            self.transport.sendto(response, addr)


def get_content_type(path):
    return MIME_TYPES.get(os.path.splitext(path)[1].lower(), 'application/octet-stream')


async def serve_static(path):
    if path == '/':
        file_path = os.path.join(CLIENT_DIR, 'index.html')
    else:
        file_path = os.path.join(CLIENT_DIR, path.lstrip('/'))

    file_path = os.path.normpath(file_path)
    if not file_path.startswith(os.path.abspath(CLIENT_DIR)):
        return 403, [('Content-Type', 'text/plain')], b'Forbidden'
    if not os.path.exists(file_path) or not os.path.isfile(file_path):
        return 404, [('Content-Type', 'text/plain')], b'Not found'

    try:
        with open(file_path, 'rb') as f:
            body = f.read()
        return 200, [('Content-Type', get_content_type(file_path))], body
    except OSError:
        return 500, [('Content-Type', 'text/plain')], b'Internal server error'


async def process_request(path, request_headers):
    if not isinstance(path, str):
        path = str(path)
    parsed = urllib.parse.urlparse(path)
    if parsed.path == '/ws':
        return None
    status, headers, body = await serve_static(parsed.path)
    return status, headers, body


async def register_agent(agent_id, ws):
    async with agents_lock:
        old_rec = agents.get(agent_id)
        viewers = old_rec['viewers'] if old_rec else set()
        agents[agent_id] = {'ws': ws, 'viewers': viewers, 'screen_info': None}
    if old_rec and not old_rec['ws'].closed:
        await old_rec['ws'].close()
    logging.info('Agent registered: %s', agent_id)


async def unregister_agent(agent_id, ws):
    async with agents_lock:
        current = agents.get(agent_id)
        rec = agents.pop(agent_id, None) if current and current['ws'] is ws else None
    if rec:
        logging.info('Agent disconnected: %s', agent_id)
        for viewer in list(rec['viewers']):
            try:
                await viewer.send(json.dumps({'type': 'error', 'message': 'agent-disconnected'}))
                await send_agent_list(viewer)
            except Exception:
                pass


async def add_viewer(agent_id, ws):
    async with agents_lock:
        rec = agents.get(agent_id)
        if not rec:
            return False
        rec['viewers'].add(ws)
        screen_info = rec.get('screen_info')
    logging.info('Viewer connected for agent %s', agent_id)
    if screen_info:
        await ws.send(screen_info)
    return True


async def remove_viewer(agent_id, ws):
    async with agents_lock:
        rec = agents.get(agent_id)
        if rec:
            rec['viewers'].discard(ws)


async def broadcast_to_viewers(agent_id, message):
    async with agents_lock:
        rec = agents.get(agent_id)
        viewers = list(rec['viewers']) if rec else []

    for viewer in viewers:
        if viewer.closed:
            await remove_viewer(agent_id, viewer)
            continue
        try:
            await viewer.send(message)
        except Exception:
            await remove_viewer(agent_id, viewer)


async def send_agent_list(ws):
    async with agents_lock:
        agent_ids = sorted(agents.keys(), key=str.lower)
    await ws.send(json.dumps({'type': 'agent-list', 'agents': agent_ids}))


def request_agent_connection(target_ip):
    ipaddress.ip_address(target_ip)
    payload = CONNECT_REQUEST_PREFIX + str(PORT).encode('ascii')
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.sendto(payload, (target_ip, AGENT_DISCOVERY_PORT))


async def handler(ws, path):
    peer = ws.remote_address
    logging.info('Connection from %s path=%s', peer, path)
    agent_id = None
    viewing = None

    try:
        async for message in ws:
            if isinstance(message, bytes):
                if message and message[0] == 0 and agent_id:
                    await broadcast_to_viewers(agent_id, message)
                continue

            try:
                data = json.loads(message)
            except Exception:
                logging.warning('Invalid JSON from %s', peer)
                continue

            msg_type = data.get('type')
            if msg_type == 'register' and data.get('role') == 'agent' and data.get('id'):
                agent_id = data['id']
                await register_agent(agent_id, ws)
                continue

            if msg_type == 'view' and data.get('agent'):
                agent_target = data['agent']
                if viewing and viewing != agent_target:
                    await remove_viewer(viewing, ws)
                if not await add_viewer(agent_target, ws):
                    await ws.send(json.dumps({'type': 'error', 'message': 'agent-not-found'}))
                else:
                    viewing = agent_target
                continue

            if msg_type == 'list-agents':
                await send_agent_list(ws)
                continue

            if msg_type == 'connect-target' and data.get('ip'):
                try:
                    request_agent_connection(data['ip'].strip())
                    await ws.send(json.dumps({'type': 'connect-target-sent', 'ip': data['ip'].strip()}))
                except (ValueError, OSError) as exc:
                    await ws.send(json.dumps({'type': 'error', 'message': 'invalid-target-ip'}))
                    logging.warning('Failed to request target connection: %s', exc)
                continue

            if msg_type == 'screen-info' and agent_id:
                payload = json.dumps(data)
                async with agents_lock:
                    rec = agents.get(agent_id)
                    if rec:
                        rec['screen_info'] = payload
                await broadcast_to_viewers(agent_id, payload)
                continue

            if msg_type in ('input', 'select-monitor') and viewing:
                async with agents_lock:
                    rec = agents.get(viewing)
                if rec:
                    try:
                        await rec['ws'].send(json.dumps(data))
                    except Exception as exc:
                        logging.warning('Failed to forward input to agent %s: %s', viewing, exc)
                continue

    except ConnectionClosedOK:
        logging.info('Connection closed cleanly: %s', peer)
    except ConnectionClosedError as exc:
        logging.warning('Connection closed with error %s: %s', peer, exc)
    except Exception:
        logging.exception('Handler exception: %s', peer)
    finally:
        if agent_id:
            await unregister_agent(agent_id, ws)
        if viewing:
            await remove_viewer(viewing, ws)


async def main():
    candidate_ports = [PORT]

    last_exc = None
    for port in candidate_ports:
        try:
            server = await ws_server.serve(
                handler,
                '0.0.0.0',
                port,
                process_request=process_request,
                max_size=MAX_MESSAGE_SIZE,
                ping_interval=20,
                ping_timeout=30,
                close_timeout=5,
            )
        except OSError as exc:
            last_exc = exc
            if exc.errno == errno.EADDRINUSE:
                viewer_url = 'http://localhost:%s/' % port
                logging.info('Viewer is already running; opening %s', viewer_url)
                webbrowser.open(viewer_url)
                return
            logging.exception('Failed to start relay on port %s: %s', port, exc)
            raise

        logging.info('WebSocket/HTTP relay listening on ws://0.0.0.0:%s', port)
        viewer_url = 'http://localhost:%s/' % port
        loop = asyncio.get_running_loop()
        try:
            discovery_transport, _ = await loop.create_datagram_endpoint(
                lambda: DiscoveryProtocol(port), local_addr=('0.0.0.0', DISCOVERY_PORT)
            )
            logging.info('LAN discovery listening on UDP %s', DISCOVERY_PORT)
        except OSError as exc:
            discovery_transport = None
            logging.warning('LAN discovery unavailable: %s', exc)
        threading.Timer(0.5, lambda: webbrowser.open(viewer_url)).start()
        logging.info('Opening viewer: %s', viewer_url)
        try:
            await server.wait_closed()
        finally:
            if discovery_transport:
                discovery_transport.close()
        return

    if last_exc is not None:
        raise last_exc


if __name__ == '__main__':
    asyncio.run(main())
