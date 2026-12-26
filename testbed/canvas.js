/**
 * Canvas Race Lab — WebSocket-Driven HTML5 Canvas Renderer & Telemetry
 *
 * Renders all interactive target state strictly on a 2D HTML5 Canvas.
 * No DOM elements or locators represent the target; visual consumers must
 * inspect Canvas pixels directly via CanvasRenderingContext2D.getImageData().
 */
(function () {
  "use strict";

  const canvas = document.getElementById("race-canvas");
  const ctx = canvas.getContext("2d", { willReadFrequently: true });

  const statusPill = document.getElementById("status-pill");
  const frameReadout = document.getElementById("frame-readout");
  const balanceReadout = document.getElementById("balance-readout");
  const wsReadout = document.getElementById("ws-readout");
  const lastActionReadout = document.getElementById("last-action-readout");
  const errorBanner = document.getElementById("error-banner");

  const BACKGROUND_COLOR = "#11161f";
  const GRID_COLOR = "#1b2432";

  const state = {
    current: {
      state: "loading",
      frame_id: 0,
      seq: 0,
      balance: 1000,
      server_timestamp_ms: Date.now(),
      target: {
        x: 320,
        y: 240,
        radius: 36,
        color: "#8a94a6", // neutral gray loading state
        label: "SYNC",
      },
      scenario: "boot",
      stale_hint: false,
    },
    wsConnected: false,
    wsUrl: null,
    messagesReceived: 0,
    messagesAccepted: 0,
    messagesRejected: 0,
    renderCount: 0,
    lastRenderPerfMs: 0,
    lastAcceptedPerfMs: 0,
    lastError: null,
    errorHistory: [],
    receivedLog: [],
    pointer: {
      hoverCount: 0,
      down: false,
      downPos: null,
      lastMovePos: null,
      upPos: null,
      dragDeltaX: 0,
      dragDeltaY: 0,
      lastDragDeltaX: 0,
      lastDragDeltaY: 0,
      dragCount: 0,
      clickCount: 0,
      lastClickPos: null,
      events: [],
    },
    feedbackPulse: 0,
  };

  let ws = null;
  let rafHandle = null;

  function toCanvasCoords(clientX, clientY) {
    const rect = canvas.getBoundingClientRect();
    const scaleX = canvas.width / (rect.width || canvas.width);
    const scaleY = canvas.height / (rect.height || canvas.height);
    return {
      x: Number(((clientX - rect.left) * scaleX).toFixed(2)),
      y: Number(((clientY - rect.top) * scaleY).toFixed(2)),
      clientX: Number(clientX.toFixed(2)),
      clientY: Number(clientY.toFixed(2)),
      perfMs: Number(performance.now().toFixed(3)),
    };
  }

  function pointInTarget(x, y) {
    const t = state.current.target;
    const dx = x - t.x;
    const dy = y - t.y;
    return Math.hypot(dx, dy) <= t.radius + 20;
  }

  function recordPointerEvent(type, clientX, clientY) {
    const pt = toCanvasCoords(clientX, clientY);
    pt.type = type;
    pt.targetAtEvent = {
      x: state.current.target.x,
      y: state.current.target.y,
      state: state.current.state,
      frame_id: state.current.frame_id,
    };
    state.pointer.events.push(pt);
    if (state.pointer.events.length > 200) {
      state.pointer.events.shift();
    }
    return pt;
  }

  canvas.addEventListener("pointermove", (ev) => {
    const pt = recordPointerEvent("pointermove", ev.clientX, ev.clientY);
    state.pointer.lastMovePos = pt;
    if (pointInTarget(pt.x, pt.y)) {
      state.pointer.hoverCount += 1;
    }
    if (state.pointer.down && state.pointer.downPos) {
      state.pointer.dragDeltaX = Number((pt.x - state.pointer.downPos.x).toFixed(2));
      state.pointer.dragDeltaY = Number((pt.y - state.pointer.downPos.y).toFixed(2));
    }
  });

  canvas.addEventListener("pointerdown", (ev) => {
    const pt = recordPointerEvent("pointerdown", ev.clientX, ev.clientY);
    state.pointer.down = true;
    state.pointer.downPos = pt;
    state.pointer.dragDeltaX = 0;
    state.pointer.dragDeltaY = 0;
  });

  canvas.addEventListener("pointerup", (ev) => {
    const pt = recordPointerEvent("pointerup", ev.clientX, ev.clientY);
    state.pointer.down = false;
    state.pointer.upPos = pt;
    if (state.pointer.downPos) {
      const dx = Number((pt.x - state.pointer.downPos.x).toFixed(2));
      const dy = Number((pt.y - state.pointer.downPos.y).toFixed(2));
      state.pointer.dragDeltaX = dx;
      state.pointer.dragDeltaY = dy;
      if (Math.hypot(dx, dy) > 0.5) {
        state.pointer.lastDragDeltaX = dx;
        state.pointer.lastDragDeltaY = dy;
        state.pointer.dragCount += 1;
      }
    }
  });

  canvas.addEventListener("click", (ev) => {
    const pt = recordPointerEvent("click", ev.clientX, ev.clientY);
    state.pointer.clickCount += 1;
    state.pointer.lastClickPos = pt;
    state.feedbackPulse = 1.0;

    if (lastActionReadout) {
      lastActionReadout.textContent =
        `dx=${state.pointer.lastDragDeltaX.toFixed(1)}px click=(${pt.x.toFixed(0)},${pt.y.toFixed(0)})`;
    }

    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(
        JSON.stringify({
          type: "interaction_event",
          event: "click",
          frame_id: state.current.frame_id,
          state: state.current.state,
          click_pos: { x: pt.x, y: pt.y },
          drag_delta_x: state.pointer.lastDragDeltaX,
          drag_delta_y: state.pointer.lastDragDeltaY,
          perf_ms: pt.perfMs,
        })
      );
    }
  });

  function drawGrid() {
    ctx.fillStyle = BACKGROUND_COLOR;
    ctx.fillRect(0, 0, canvas.width, canvas.height);

    ctx.strokeStyle = GRID_COLOR;
    ctx.lineWidth = 1;
    for (let x = 0; x <= canvas.width; x += 40) {
      ctx.beginPath();
      ctx.moveTo(x + 0.5, 0);
      ctx.lineTo(x + 0.5, canvas.height);
      ctx.stroke();
    }
    for (let y = 0; y <= canvas.height; y += 40) {
      ctx.beginPath();
      ctx.moveTo(0, y + 0.5);
      ctx.lineTo(canvas.width, y + 0.5);
      ctx.stroke();
    }
  }

  function renderFrame() {
    drawGrid();

    const t = state.current.target;
    const isActive = state.current.state === "active";

    // Subtle outer halo for active target (pure Canvas visual, no DOM element)
    if (isActive) {
      ctx.beginPath();
      ctx.arc(t.x, t.y, t.radius + 10, 0, Math.PI * 2);
      ctx.fillStyle = "rgba(0, 212, 168, 0.14)";
      ctx.fill();
    }

    // Core interactive target disc with uniform solid fill for reliable pixel detection
    ctx.beginPath();
    ctx.arc(t.x, t.y, t.radius, 0, Math.PI * 2);
    ctx.fillStyle = t.color;
    ctx.fill();

    // Crisp rim
    ctx.lineWidth = 2;
    ctx.strokeStyle = isActive ? "#7efae0" : "#5e6778";
    ctx.stroke();

    // Small center crosshair dot inside target (keeps >85% solid target pixels)
    ctx.beginPath();
    ctx.arc(t.x, t.y, 3, 0, Math.PI * 2);
    ctx.fillStyle = isActive ? "#052e27" : "#2f3542";
    ctx.fill();

    // Click confirmation ring
    if (state.feedbackPulse > 0.01 && state.pointer.lastClickPos) {
      const cp = state.pointer.lastClickPos;
      ctx.beginPath();
      ctx.arc(cp.x, cp.y, 12 + (1 - state.feedbackPulse) * 28, 0, Math.PI * 2);
      ctx.strokeStyle = `rgba(126, 250, 224, ${state.feedbackPulse.toFixed(2)})`;
      ctx.lineWidth = 2;
      ctx.stroke();
      state.feedbackPulse *= 0.88;
    }

    state.renderCount += 1;
    state.lastRenderPerfMs = performance.now();

    // Sync lightweight diagnostic header (purely informational; never used as target locator)
    if (frameReadout) frameReadout.textContent = String(state.current.frame_id);
    if (balanceReadout) balanceReadout.textContent = String(state.current.balance);
    if (statusPill) {
      statusPill.textContent = state.current.state.toUpperCase();
      statusPill.dataset.state = state.current.state;
    }

    rafHandle = window.requestAnimationFrame(renderFrame);
  }

  function resolveWsUrl() {
    const params = new URLSearchParams(window.location.search);
    const explicit = params.get("ws");
    if (explicit) return explicit;
    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    const host = window.location.hostname || "127.0.0.1";
    const port = params.get("ws_port") || "8765";
    return `${protocol}//${host}:${port}/ws`;
  }

  function connectWebSocket() {
    const url = resolveWsUrl();
    state.wsUrl = url;
    if (wsReadout) wsReadout.textContent = "CONNECTING";

    ws = new WebSocket(url);

    ws.addEventListener("open", () => {
      state.wsConnected = true;
      if (wsReadout) wsReadout.textContent = "CONNECTED";
      const params = new URLSearchParams(window.location.search);
      ws.send(
        JSON.stringify({
          type: "client_hello",
          scenario: params.get("scenario") || "default",
          canvas: { width: canvas.width, height: canvas.height },
        })
      );
    });

    ws.addEventListener("close", () => {
      state.wsConnected = false;
      if (wsReadout) wsReadout.textContent = "CLOSED";
    });

    ws.addEventListener("error", () => {
      state.wsConnected = false;
      if (wsReadout) wsReadout.textContent = "ERROR";
    });

    ws.addEventListener("message", (event) => {
      const receivedPerfMs = Number(performance.now().toFixed(3));
      const rawText = typeof event.data === "string" ? event.data : "";
      state.messagesReceived += 1;

      const result = window.CanvasStateValidator.safeValidateBoundary(
        rawText,
        canvas.width,
        canvas.height
      );

      if (!result.ok) {
        // Structured exception boundary: reject safely and keep previous valid state intact.
        state.messagesRejected += 1;
        state.lastError = result.error;
        state.errorHistory.push(result.error);
        state.receivedLog.push({
          perf_ms: receivedPerfMs,
          accepted: false,
          code: result.error.code,
          raw: rawText,
        });

        if (errorBanner) {
          errorBanner.hidden = false;
          errorBanner.textContent = `[BOUNDARY REJECTED] ${result.error.code}: ${result.error.message}`;
        }

        if (ws && ws.readyState === WebSocket.OPEN) {
          ws.send(
            JSON.stringify({
              type: "validation_error",
              error: result.error,
              preserved_frame_id: state.current.frame_id,
              preserved_balance: state.current.balance,
            })
          );
        }
        return;
      }

      // Apply validated immutable state atomically.
      state.current = result.state;
      state.messagesAccepted += 1;
      state.lastAcceptedPerfMs = receivedPerfMs;
      state.receivedLog.push({
        perf_ms: receivedPerfMs,
        accepted: true,
        frame_id: result.state.frame_id,
        state: result.state.state,
        x: result.state.target.x,
        y: result.state.target.y,
        balance: result.state.balance,
      });
      if (state.receivedLog.length > 200) {
        state.receivedLog.shift();
      }
      if (errorBanner && state.messagesRejected === 0) {
        errorBanner.hidden = true;
      }
    });
  }

  function resetPointerTelemetry() {
    state.pointer.hoverCount = 0;
    state.pointer.down = false;
    state.pointer.downPos = null;
    state.pointer.lastMovePos = null;
    state.pointer.upPos = null;
    state.pointer.dragDeltaX = 0;
    state.pointer.dragDeltaY = 0;
    state.pointer.lastDragDeltaX = 0;
    state.pointer.lastDragDeltaY = 0;
    state.pointer.dragCount = 0;
    state.pointer.clickCount = 0;
    state.pointer.lastClickPos = null;
    state.pointer.events = [];
  }

  // Expose read-only diagnostic snapshot & reset helper (NOT used to locate the target).
  window.__canvasRaceLab = {
    getSnapshot() {
      return {
        current: state.current,
        wsConnected: state.wsConnected,
        wsUrl: state.wsUrl,
        messagesReceived: state.messagesReceived,
        messagesAccepted: state.messagesAccepted,
        messagesRejected: state.messagesRejected,
        renderCount: state.renderCount,
        lastRenderPerfMs: Number(state.lastRenderPerfMs.toFixed(3)),
        lastAcceptedPerfMs: Number(state.lastAcceptedPerfMs.toFixed(3)),
        lastError: state.lastError,
        errorHistory: state.errorHistory.slice(),
        receivedLog: state.receivedLog.slice(-50),
        pointer: {
          hoverCount: state.pointer.hoverCount,
          down: state.pointer.down,
          downPos: state.pointer.downPos,
          lastMovePos: state.pointer.lastMovePos,
          upPos: state.pointer.upPos,
          dragDeltaX: state.pointer.dragDeltaX,
          dragDeltaY: state.pointer.dragDeltaY,
          lastDragDeltaX: state.pointer.lastDragDeltaX,
          lastDragDeltaY: state.pointer.lastDragDeltaY,
          dragCount: state.pointer.dragCount,
          clickCount: state.pointer.clickCount,
          lastClickPos: state.pointer.lastClickPos,
          eventCount: state.pointer.events.length,
        },
      };
    },
    resetPointerTelemetry,
    sendClientCommand(cmd) {
      if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify(cmd));
        return true;
      }
      return false;
    },
    stop() {
      if (rafHandle !== null) {
        cancelAnimationFrame(rafHandle);
        rafHandle = null;
      }
      if (ws) {
        ws.close();
      }
    },
  };

  renderFrame();
  connectWebSocket();
})();
