"""WebSocket manager pushing live call session updates to connected UI tabs."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

ws_router = APIRouter()


class CallWebSocketManager:
    def __init__(self) -> None:
        self._connections: dict[str, set[WebSocket]] = defaultdict(set)

    async def connect(self, call_id: str, websocket: WebSocket) -> None:
        await websocket.accept()
        self._connections[call_id].add(websocket)

    def disconnect(self, call_id: str, websocket: WebSocket) -> None:
        self._connections[call_id].discard(websocket)
        if not self._connections[call_id]:
            self._connections.pop(call_id, None)

    async def broadcast(self, call_id: str, payload: dict[str, Any]) -> None:
        dead: list[WebSocket] = []
        for ws in list(self._connections.get(call_id, ())):
            try:
                await ws.send_json(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(call_id, ws)


@ws_router.websocket("/ws/calls/{call_id}")
async def call_updates_ws(websocket: WebSocket, call_id: str) -> None:
    manager: CallWebSocketManager = websocket.app.state.ws_manager
    await manager.connect(call_id, websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(call_id, websocket)

