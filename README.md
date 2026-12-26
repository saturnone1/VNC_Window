# VNC_Window

[한국어](README.ko.md) · **English**

> Prototype: browser-based remote viewing and basic control of a Windows PC through a WebSocket relay.

![Server](https://img.shields.io/badge/relay-Node.js%20%7C%20Python-339933)
![Agent](https://img.shields.io/badge/agent-Python-3776AB)
![Status](https://img.shields.io/badge/status-prototype-orange)

> **Prototype only.** There is no authentication or encryption. Do not expose it to the open Internet; for production use a mature tool such as Apache Guacamole, MeshCentral or RustDesk.

## Features

- Agent captures the screen, encodes JPEG frames and sends them to the relay (binary WebSocket frames).
- Single-file HTML viewer (`client/index.html`) with zoom; no install needed on the viewing PC.
- Agent injects mouse/keyboard events from the viewer (via `pyautogui`; may need elevated rights and can be blocked by security software).
- Agent options: `--id` (default: computer name), `--server` (default: automatic LAN discovery), `--interval`, `--scale`, `--quality`.
- Two relay implementations: Node.js (`server/index.js`) and Python (`server/server.py`, with LAN discovery and a packaged `vnc-relay.exe`).

## Architecture

```mermaid
flowchart LR
  agent["Agent (Python)<br/>screen capture · JPEG · input injection"] -- "frames (WebSocket)" --> relay["Relay server<br/>Node.js or Python :8080"]
  relay -- "frames" --> viewer[Browser viewer<br/>client/index.html]
  viewer -- "mouse / keyboard events" --> relay
  relay -- "input events" --> agent
```

```text
server/   WebSocket relay (index.js, server.py, vnc-relay.spec)
agent/    capture + input agent (agent.py, requirements.txt)
client/   single-file HTML viewer
dist/     prebuilt agent.exe and viewer.exe
```

## Quick start

```bash
# 1) relay (Node.js)
cd server && npm install && npm start        # listens on port 8080 (Python: VNC_RELAY_PORT overrides)

# 2) agent on the target Windows PC
cd agent && python -m pip install -r requirements.txt
python agent.py --id agent1 --server ws://RELAY_HOST:8080 --interval 0.5

# 3) viewer: open client/index.html, enter ws://RELAY_HOST:8080 and agent1, click Connect
```

Open TCP port 8080 on the relay host's firewall for other PCs. See [README.ko.md](README.ko.md) for the packaged `.exe` workflow and a troubleshooting checklist (Korean).

## Requirements

Node.js (Node relay) or Python with the packages in `server/requirements.txt`; Python and `agent/requirements.txt` on the target PC; a modern browser.

## License

No license file is present in this repository, so all rights are reserved by the owner by default. Dependencies (`ws`, `pyautogui`, `websockets`, …) keep their own licenses.
