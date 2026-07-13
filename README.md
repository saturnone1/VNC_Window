Prototype: Browser-based remote viewing via a WebSocket relay

Architecture

- `server` - Node.js WebSocket relay. Agents register and send frames; viewers subscribe and receive frames. Server simply relays frames and input events.
- `agent` - Python agent that captures the screen, encodes JPEG frames and sends them to the server. It also listens for input events and uses `pyautogui` to synthesize mouse events.
- `client` - A single-file HTML viewer that connects to the server and displays incoming frames.

Quick start (local test)

1) Server

```bash
cd prototype/server
npm install
npm start
```

2) Agent (on target Windows machine)

Create a Python virtualenv, then:

```bash
cd prototype/agent
python -m pip install -r requirements.txt
python agent.py --id agent1 --server ws://YOUR_SERVER:8080 --interval 0.5
```

3) Viewer (on any PC with a browser)

- Open `prototype/client/index.html` in a browser (or host it on a simple HTTP server).
- Enter server URL (e.g. `ws://YOUR_SERVER:8080`) and `agent1`, click Connect.

Security and production notes

- This is a minimal prototype. Do NOT expose this server to the open Internet without TLS, authentication, and access controls.
- Frame data is sent as base64 JPEG; for performance use binary frames and/or WebRTC for lower-latency streaming.
- Input handling is naive and assumes normalized coordinates; clicking/keyboard injection requires careful hardening.
- Consider using Apache Guacamole, MeshCentral, or RustDesk for production-grade features.

Next recommended steps

- Add TLS & authentication on the server.
- Use binary WebSocket frames and reduce latency.
- Implement viewer session lifecycle and agent authorization.
- Add quality/adaptive bitrate and optional audio.

