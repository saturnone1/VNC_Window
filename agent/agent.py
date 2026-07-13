import argparse
import asyncio
import ctypes
import json
import logging
import socket
import sys
from io import BytesIO

import mss
import pyautogui
import websockets
from PIL import Image
from websockets.exceptions import ConnectionClosedError, ConnectionClosedOK

pyautogui.FAILSAFE = False
logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')

DEFAULT_SERVER_URL = 'ws://localhost:8080/ws'
DEFAULT_SCALE = 1.0
DEFAULT_QUALITY = 88
DISCOVERY_PORT = 37020
AGENT_DISCOVERY_PORT = 37021
DISCOVERY_REQUEST = b'VNC_BROWSER_DISCOVER_V1'
CONNECT_REQUEST_PREFIX = b'VNC_BROWSER_CONNECT_V1:'

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002


def set_keep_awake(enabled):
    if sys.platform != 'win32':
        return
    flags = ES_CONTINUOUS
    if enabled:
        flags |= ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED
    result = ctypes.windll.kernel32.SetThreadExecutionState(flags)
    if not result:
        logging.warning('Failed to update Windows idle prevention state')
    elif enabled:
        logging.info('Windows idle sleep and display timeout prevention enabled')


def normalize_server_url(url):
    if not url:
        return DEFAULT_SERVER_URL
    url = url.strip()
    if url.startswith('http://'):
        url = 'ws://' + url[len('http://'):]
    elif url.startswith('https://'):
        url = 'wss://' + url[len('https://'):]
    if not url.startswith('ws://') and not url.startswith('wss://'):
        url = 'ws://' + url
    url = url.rstrip('/')
    if not url.endswith('/ws'):
        url += '/ws'
    return url


def discover_server(timeout=3.0):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(timeout)
        sock.bind(('', AGENT_DISCOVERY_PORT))
        destinations = {'255.255.255.255'}
        try:
            for address in socket.gethostbyname_ex(socket.gethostname())[2]:
                octets = address.split('.')
                if len(octets) == 4 and not address.startswith('127.'):
                    destinations.add('.'.join(octets[:3] + ['255']))
        except OSError:
            pass
        for destination in destinations:
            try:
                sock.sendto(DISCOVERY_REQUEST, (destination, DISCOVERY_PORT))
            except OSError:
                pass
        while True:
            payload, address = sock.recvfrom(256)
            response = payload.decode('ascii', errors='ignore')
            if response.startswith('VNC_BROWSER_RELAY_V1:'):
                port = int(response.rsplit(':', 1)[1])
                return 'ws://%s:%s/ws' % (address[0], port)
            if payload.startswith(CONNECT_REQUEST_PREFIX):
                port = int(payload[len(CONNECT_REQUEST_PREFIX):].decode('ascii'))
                return 'ws://%s:%s/ws' % (address[0], port)


def get_monitor_bounds(sct, monitor_spec):
    if str(monitor_spec).lower() == 'all':
        return sct.monitors[0]
    try:
        monitor_id = int(monitor_spec)
        return sct.monitors[monitor_id]
    except Exception:
        return sct.monitors[0]


def capture_frame(monitor_spec, scale, quality):
    resample = getattr(Image, 'Resampling', Image).BILINEAR
    with mss.MSS() as sct:
        monitor = get_monitor_bounds(sct, monitor_spec)
        img = sct.grab(monitor)
    im = Image.frombytes('RGB', img.size, img.rgb)
    if scale < 1.0:
        target_width = max(1, int(im.width * scale))
        target_height = max(1, int(im.height * scale))
        im = im.resize((target_width, target_height), resample=resample)
    buf = BytesIO()
    im.save(
        buf,
        format='JPEG',
        quality=quality,
        subsampling=1,
        optimize=False,
        progressive=False,
    )
    return b'\x00' + buf.getvalue()


async def capture_and_send(ws, interval, scale, quality, selection):
    while True:
        started = asyncio.get_running_loop().time()
        frame = await asyncio.to_thread(capture_frame, selection['monitor'], scale, quality)
        await ws.send(frame)
        elapsed = asyncio.get_running_loop().time() - started
        await asyncio.sleep(max(0, interval - elapsed))


async def receive_input(ws, selection):
    async for message in ws:
        if isinstance(message, bytes):
            continue
        try:
            data = json.loads(message)
        except Exception:
            continue
        
        if data.get('type') == 'select-monitor':
            selected = str(data.get('monitor', '')).lower()
            with mss.MSS() as sct:
                valid = selected == 'all' or (selected.isdigit() and 1 <= int(selected) < len(sct.monitors))
            if valid:
                logging.info('Viewer selected monitor: %s', selected)
                selection['monitor'] = selected
                await send_screen_info(ws, selected)
            else:
                logging.warning('Ignored invalid monitor selection: %s', selected)
            continue
        
        if data.get('type') != 'input':
            continue
        inp = data.get('input', {})
        ex = inp.get('x')
        ey = inp.get('y')
        ev = inp.get('event')
        if ex is None or ey is None or ev is None:
            continue
        
        with mss.MSS() as sct:
            current_monitor = get_monitor_bounds(sct, selection['monitor'])
        
        px = int(current_monitor['left'] + ex * current_monitor['width'])
        py = int(current_monitor['top'] + ey * current_monitor['height'])
        try:
            if ev == 'mousedown':
                pyautogui.mouseDown(px, py)
            elif ev == 'mouseup':
                pyautogui.mouseUp(px, py)
            elif ev == 'mousemove':
                pyautogui.moveTo(px, py)
            elif ev == 'click':
                pyautogui.click(px, py)
        except Exception as exc:
            logging.warning('Failed to apply input event %s: %s', ev, exc)


def build_screen_info(sct, current='all'):
    monitors = [{
        'id': 'all',
        'name': 'All Monitors',
        'left': sct.monitors[0]['left'],
        'top': sct.monitors[0]['top'],
        'width': sct.monitors[0]['width'],
        'height': sct.monitors[0]['height'],
    }]
    for index, monitor in enumerate(sct.monitors[1:], 1):
        monitors.append({
            'id': str(index),
            'name': f'Monitor {index}',
            'left': monitor['left'],
            'top': monitor['top'],
            'width': monitor['width'],
            'height': monitor['height'],
        })
    selected = get_monitor_bounds(sct, current)
    return {
        'type': 'screen-info',
        'current': str(current),
        'width': selected['width'],
        'height': selected['height'],
        'monitor_count': len(sct.monitors) - 1,
        'monitors': monitors,
    }


async def send_screen_info(ws, current='all'):
    with mss.MSS() as sct:
        info = build_screen_info(sct, current)
    await ws.send(json.dumps(info))


async def run_agent(agent_id, server_url, interval, scale, quality):
    backoff = 1
    while True:
        try:
            if server_url == 'auto':
                logging.info('Discovering viewer on the local network...')
                connect_url = await asyncio.to_thread(discover_server)
            else:
                connect_url = normalize_server_url(server_url)
            logging.info('Connecting to %s', connect_url)
            async with websockets.connect(connect_url, ping_interval=20, ping_timeout=30, close_timeout=5) as ws:
                await ws.send(json.dumps({'type': 'register', 'role': 'agent', 'id': agent_id}))
                logging.info('Registered as agent %s', agent_id)
                backoff = 1

                selection = {'monitor': 'all'}
                await send_screen_info(ws, selection['monitor'])

                sender = asyncio.create_task(capture_and_send(ws, interval, scale, quality, selection))
                receiver = asyncio.create_task(receive_input(ws, selection))
                done, pending = await asyncio.wait(
                    [sender, receiver],
                    return_when=asyncio.FIRST_EXCEPTION,
                )

                for task in pending:
                    task.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)
                errors = []
                for task in done:
                    if not task.cancelled():
                        error = task.exception()
                        if error:
                            errors.append(error)
                if errors:
                    raise errors[0]
        except ConnectionClosedOK:
            logging.info('Connection closed gracefully, reconnecting...')
        except ConnectionClosedError as exc:
            logging.warning('Connection closed unexpectedly: %s', exc)
        except (OSError, websockets.InvalidURI, websockets.InvalidHandshake) as exc:
            logging.warning('Connection failed: %s', exc)
        except Exception as exc:
            logging.exception('Agent runtime error: %s', exc)
        logging.info('Reconnecting in %s seconds...', backoff)
        await asyncio.sleep(backoff)
        backoff = min(backoff * 2, 30)


def prompt_default(prompt, default):
    return default


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--id', help='agent id (default: Windows computer name)')
    parser.add_argument('--server', default='auto', help='relay server URL (default: automatic LAN discovery)')
    parser.add_argument('--interval', type=float, default=0.10, help='frame interval seconds')
    parser.add_argument('--scale', type=float, default=DEFAULT_SCALE, help='screen downscale factor (0.2-1.0)')
    parser.add_argument('--quality', type=int, default=DEFAULT_QUALITY, help='JPEG quality (40-100)')
    args = parser.parse_args()

    if False:
        print('Agent 실행 정보를 입력하세요. Enter를 누르면 기본값이 사용됩니다.')

    agent_id = args.id or socket.gethostname()
    server_url = prompt_default('Server URL', args.server)
    interval_str = prompt_default('Frame interval seconds', str(args.interval))
    scale_str = prompt_default('Scale (0.2-1.0)', str(args.scale))
    quality_str = prompt_default('JPEG quality (40-100)', str(args.quality))
    try:
        interval = float(interval_str)
    except ValueError:
        logging.warning('Invalid interval value, using default 0.25')
        interval = 0.25
    try:
        scale = float(scale_str)
        if not 0.2 <= scale <= 1.0:
            raise ValueError
    except ValueError:
        logging.warning('Invalid scale value, using default %.2f', DEFAULT_SCALE)
        scale = DEFAULT_SCALE
    try:
        quality = int(quality_str)
        if not 40 <= quality <= 100:
            raise ValueError
    except ValueError:
        logging.warning('Invalid quality value, using default %s', DEFAULT_QUALITY)
        quality = DEFAULT_QUALITY
    set_keep_awake(True)
    try:
        try:
            asyncio.run(run_agent(agent_id, server_url, interval, scale, quality))
        except KeyboardInterrupt:
            logging.info('Agent exiting')
    finally:
        set_keep_awake(False)


if __name__ == '__main__':
    main()
