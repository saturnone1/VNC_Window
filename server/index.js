const WebSocket = require('ws');
const wss = new WebSocket.Server({ port: 8080 });

// agents: id -> { ws, viewers: Set<ws> }
const agents = new Map();

wss.on('connection', (ws) => {
  ws.isAlive = true;
  ws.on('pong', () => ws.isAlive = true);

  ws.on('message', (msg) => {
    let data;
    try { data = JSON.parse(msg); } catch (e) { return; }

    if (data.type === 'register' && data.role === 'agent' && data.id) {
      agents.set(data.id, { ws, viewers: new Set(), screenInfo: null });
      ws._agentId = data.id;
      console.log(`Agent registered: ${data.id}`);
      return;
    }

    if (data.type === 'view' && data.agent) {
      const agent = agents.get(data.agent);
      if (!agent) {
        ws.send(JSON.stringify({ type: 'error', message: 'agent-not-found' }));
        return;
      }
      if (ws._viewing && ws._viewing !== data.agent) {
        const previous = agents.get(ws._viewing);
        if (previous) previous.viewers.delete(ws);
      }
      agent.viewers.add(ws);
      ws._viewing = data.agent;
      if (agent.screenInfo) ws.send(agent.screenInfo);
      console.log(`Viewer connected for agent ${data.agent}`);
      return;
    }

    if (data.type === 'screen-info' && ws._agentId) {
      const agentRec = agents.get(ws._agentId);
      if (!agentRec) return;
      const payload = JSON.stringify(data);
      agentRec.screenInfo = payload;
      for (const v of agentRec.viewers) {
        if (v.readyState === WebSocket.OPEN) v.send(payload);
      }
      return;
    }

    if (data.type === 'list-agents') {
      ws.send(JSON.stringify({ type: 'agent-list', agents: [...agents.keys()].sort() }));
      return;
    }

    // Relay frame from agent to its viewers
    if (data.type === 'frame' && ws._agentId) {
      const agentRec = agents.get(ws._agentId);
      if (!agentRec) return;
      const payload = JSON.stringify({ type: 'frame', data: data.data });
      for (const v of agentRec.viewers) {
        if (v.readyState === WebSocket.OPEN) v.send(payload);
      }
      return;
    }

    // Relay input from viewer to agent
    if ((data.type === 'input' || data.type === 'select-monitor') && ws._viewing) {
      const agentRec = agents.get(ws._viewing);
      if (!agentRec) return;
      if (agentRec.ws.readyState === WebSocket.OPEN) {
        agentRec.ws.send(JSON.stringify(data));
      }
      return;
    }
  });

  ws.on('close', () => {
    if (ws._agentId) {
      console.log(`Agent disconnected: ${ws._agentId}`);
      const current = agents.get(ws._agentId);
      if (current && current.ws === ws) agents.delete(ws._agentId);
    }
    if (ws._viewing) {
      const agent = agents.get(ws._viewing);
      if (agent) agent.viewers.delete(ws);
    }
  });
});

// simple ping to keep connections alive
setInterval(() => {
  wss.clients.forEach((ws) => {
    if (!ws.isAlive) return ws.terminate();
    ws.isAlive = false;
    ws.ping();
  });
}, 30000);

console.log('WebSocket relay server listening on ws://0.0.0.0:8080');
