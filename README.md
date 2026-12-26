# Canvas Race Lab — Visual State Resilience & Race Diagnostics

**Frugal Testing AI-Native Software Engineer Intern Assessment — Q1 (15 Marks)**  
*Dynamic HTML5 Canvas State Drift, Asynchronous WebSocket Interception, and Fault-Injection Testing*

> Canvas Race Lab is a local, reproducible engineering test harness for studying how browser automation behaves when a Canvas interface receives delayed, stale, drifting, or corrupted asynchronous state updates. It combines real WebSocket traffic, controlled fault injection, browser-side pixel evidence, guarded mouse interactions, recovery logic, and diagnostic reports.

## Table of Contents
- [Project Overview](#1-project-overview)
- [Problem and Motivation](#2-problem-and-motivation)
- [Goals and Approach](#3-goals-and-engineering-approach)
- [Architecture](#4-system-architecture)
- [End-to-End Workflow](#5-end-to-end-workflow)
- [Components](#6-main-components)
- [WebSocket Interception](#7-websocket-interception-and-fault-injection)
- [Fibonacci Jitter](#8-fibonacci-jitter-model)
- [Pixel Detection](#9-pixel-based-visual-state-detection)
- [Coordinates and Drift](#10-coordinate-mapping-and-drift-recovery)
- [Race Timing](#11-race-action-timing-validation)
- [Circuit Breaker](#12-circuit-breaker-and-recovery)
- [Corrupted State Validation](#13-corrupted-state-validation-boundary)
- [Scenarios](#14-fault-injection-scenarios)
- [Technology Stack](#15-technology-stack)
- [Setup](#16-installation-and-setup)
- [Run](#17-run-the-testbed-demo-and-tests)
- [Results](#18-verified-results-and-evidence)
- [Limitations](#19-limitations-and-design-trade-offs)
- [Walkthrough](#20-walkthrough-video-checklist)
- [Conclusion](#21-conclusion)

## 1. Project Overview

Canvas Race Lab is a localized fault-injection and visual-state resilience harness built to test asynchronous browser automation against an HTML5 `<canvas>` whose visual state is driven by WebSocket messages.

The target is rendered inside Canvas rather than represented by a dedicated DOM element. Therefore, the automation does not use a target button, overlay, or locator to decide that the object is ready. Instead, it examines rendered RGBA pixels, detects the expected visual transition, calculates the target location from the active pixel region, and then performs a measured mouse interaction.

The harness can also delay, modify, drop, or inject WebSocket frames. This allows the same local application to reproduce timing and state problems repeatedly instead of depending on unpredictable production traffic.

### Core capabilities

1. Pixel-state detection using browser-side `requestAnimationFrame()` and `getImageData()`.
2. Playwright WebSocket interception with Fibonacci delivery delays beginning at 1,000 ms and capped at 8,000 ms.
3. A controlled **Hover → Drag 15 px along X → Click** sequence with monotonic-clock timing telemetry.
4. Coordinate drift detection, stale-frame protection, dynamic offset recalibration, and a `CLOSED / OPEN / HALF_OPEN` circuit breaker.
5. Corrupted mathematical payload injection through the intercepted WebSocket stream and strict frontend validation.
6. Seven reproducible scenarios with JSON and Markdown diagnostic evidence.

## 2. Problem and Motivation

Canvas-based interfaces can be challenging to automate reliably. A target may exist only as rendered pixels, not as an independently addressable DOM element. Its appearance and location may depend on asynchronous server messages, browser repaint timing, delayed updates, or changing coordinates.

A test that waits a fixed amount of time or clicks a previously observed coordinate can act on an outdated state. Delayed messages can keep the UI loading; stale frames can make old state appear current; coordinate drift can move the target; and malformed data can cause invalid state changes if the frontend boundary is weak.

These conditions create a race between **message delivery, frontend validation, rendering, visual verification, and interaction**.

### Why a custom local testbed?

A production website cannot guarantee deterministic gray-to-active transitions, repeatable pixel drift, frozen stale frames, or safe injection of malformed mathematical payloads. The local HTTP and WebSocket testbed keeps the traffic, state transitions, pixel conditions, and error boundary controllable, repeatable, isolated, and suitable for automated grading.

The project is a controlled experiment harness. It does not claim that every production browser or website behaves identically.

## 3. Goals and Engineering Approach

The design follows these principles:

- **Observe actual rendered state:** pixel evidence, rather than elapsed time or DOM presence, is used to identify readiness.
- **Reproduce asynchronous faults:** frames can be delayed, changed, dropped, or injected.
- **Make interactions measurable:** mouse actions and timing boundaries are recorded with a monotonic clock.
- **Block unsafe retries:** drift, stale frames, unexpected colors, and timeouts can open a circuit breaker.
- **Recover explicitly:** a fresh visual probe can recalibrate coordinates before actions resume.
- **Reject invalid data at the boundary:** malformed mathematical payloads should not mutate accepted frontend state.
- **Keep evidence inspectable:** scenario outcomes, timelines, and metrics are reported in JSON and Markdown.

## 4. System Architecture

![Canvas Race Lab system architecture](docs/architecture.png)

### Architecture layers

**Scenario and automation layer**
- `tests/` and `run_demo.py` select scenarios, start fixtures, drive the browser, and assert expected behavior.
- Playwright launches Chromium and registers `page.route_web_socket()` to intercept the page's WebSocket connection.

**Local testbed and transport layer**
- `testbed/server.py` launches the local HTTP page and WebSocket service.
- `testbed/websocket_server.py` emits state frames and receives client acknowledgements.
- The WebSocket interceptor controls delivery by delaying, modifying, dropping, or injecting messages.

**Browser state and visual evidence layer**
- `testbed/canvas.js` receives messages, renders accepted state on Canvas, and records pointer telemetry.
- `testbed/state_validator.js` checks raw and parsed data before accepted state changes.
- `src/pixel_detector.py` samples Canvas pixels using `requestAnimationFrame()` and `getImageData()`.

**Safety, recovery, and diagnostics layer**
- `src/coordinate_engine.py` calculates centroids and drift.
- `src/race_controller.py` performs the timed mouse interaction.
- `src/circuit_breaker.py` blocks unsafe actions and manages recovery probes.
- `src/diagnostics.py` records the VisualStateTimeline and generates reports.

### WebSocket message path

```text
Local WebSocket server
      │ sends state frame
      ▼
Playwright route_web_socket interceptor
      │ delay / modify / drop / inject
      ▼
Canvas client receives frame
      │
      ▼
Raw payload preflight + strict state validator
      ├── valid ──► accepted state update ──► Canvas rendering
      └── invalid ─► structured error banner + WebSocket acknowledgement

Canvas pixels ─► pixel detector ─► coordinate mapping / drift check
                                      │
                              circuit breaker decision
                                      │
                      Hover → Drag 15 px X → Click
                                      │
                       assertions + timeline + reports
```

## 5. End-to-End Workflow

1. **Scenario selection:** the runner chooses normal flow or a fault such as jitter, drift, stale state, delayed repaint, corrupted math, or a combined fault.
2. **Local startup:** HTTP and WebSocket services start on local ports, and Playwright prepares Chromium with the WebSocket route handler.
3. **Frame generation:** the server emits JSON state frames describing Canvas state, frame sequence, balance, target coordinates, color, and scenario.
4. **Fault control:** the interceptor forwards a frame normally or delays, modifies, drops, or injects it according to the scenario.
5. **Frontend validation:** the Canvas client checks the incoming payload before mutating accepted state. Invalid payloads are rejected and acknowledged.
6. **Rendering:** accepted state is drawn to the HTML5 Canvas through the browser rendering loop.
7. **Pixel verification:** the detector checks whether the visual target is loading, active, stale, unexpected, or unavailable.
8. **Coordinate safety:** the coordinate engine derives the target centroid and compares drift against the configured baseline and offset.
9. **Guarded interaction:** the circuit breaker decides whether the controller may perform the required mouse sequence.
10. **Recovery:** unsafe conditions block interaction. A recovery probe may revalidate fresh pixels and recalibrate offsets.
11. **Evidence:** assertions and diagnostics record outcomes, timing, drift, state transitions, validation errors, and reports.

## 6. Main Components

| File / module | Responsibility |
|---|---|
| `testbed/server.py` | Starts local HTTP and WebSocket testbed services |
| `testbed/websocket_server.py` | Async WebSocket server, state frames, acknowledgements |
| `testbed/canvas.js` | WebSocket client, Canvas renderer, pointer telemetry |
| `testbed/state_validator.js` | Raw payload preflight, strict math validation, exception boundary |
| `src/websocket_interceptor.py` | Playwright WebSocket routing, delay, modification, drop, injection |
| `src/fibonacci_jitter.py` | Fibonacci delay progression and optional bounded jitter |
| `src/pixel_detector.py` | rAF pixel detection, stale and unexpected state checks |
| `src/coordinate_engine.py` | Pixel centroid conversion, drift measurement, offset tracking |
| `src/race_controller.py` | Hover, 15 px X drag, click, timing metrics |
| `src/circuit_breaker.py` | CLOSED / OPEN / HALF_OPEN action guard and recovery |
| `src/corrupted_state_injector.py` | Corrupted payload cases and silent-corruption verification |
| `src/scenarios.py` | Seven reproducible fault-injection scenarios |
| `src/diagnostics.py` | VisualStateTimeline and JSON/Markdown report generation |
| `run_demo.py` | CLI scenario runner and report generation |
| `tests/` | Unit, browser integration, timing, recovery, and end-to-end assertions |

## 7. WebSocket Interception and Fault Injection

### Mechanism

The project uses Playwright **1.66.1** `Page.route_web_socket(url_pattern, handler)` with `WebSocketRoute.connect_to_server()` in the asynchronous API.

Ordinary `page.route()` handles HTTP/HTTPS requests and does not intercept WebSocket frames. The WebSocket-specific route is used to control the connection created by the instrumented Chromium page.

### Capabilities

- Dynamically delay incoming server-to-client frames.
- Modify payload fields in flight, such as coordinates or state values.
- Drop messages through the modifier hook.
- Inject synthetic raw strings into the active client WebSocket stream.
- Observe client-to-server `validation_error` acknowledgements.
- Schedule delayed deliveries using asyncio tasks so Chromium's rendering loop remains responsive while frames are held.

### Scope limitation

`route_web_socket()` intercepts connections opened inside the instrumented Playwright page context. It is not a system-wide proxy for external processes or applications.

## 8. Fibonacci Jitter Model

The delay starts at 1,000 ms, grows using a Fibonacci progression, and is capped at 8,000 ms:

\[
F(0)=1000,\quad F(1)=1000,\quad F(n)=\min(8000,\;F(n-1)+F(n-2))
\]

With `jitter_ratio=0.0`, the sequence is:

```text
1000, 1000, 2000, 3000, 5000, 8000, 8000, 8000, ...
```

Each step records sequence index, raw Fibonacci delay, capped base delay, applied delay, and whether the cap was reached. Optional symmetric jitter is supported for `0.0 <= jitter_ratio <= 0.5`, with the final delay clamped to `[0, 8000]` ms.

This lets the harness increase message delivery latency while checking that automation responds to visual evidence instead of relying on a fixed wait.

## 9. Pixel-Based Visual State Detection

The detector executes browser-side JavaScript using `window.requestAnimationFrame()` and inspects RGBA pixels with `CanvasRenderingContext2D.getImageData()`.

It does not use DOM visibility polling, target bounding-box checks, or static sleeps as proof of target readiness.

### Detection thresholds

- **Gray loading state:** low chroma, `max(R,G,B) - min(R,G,B) <= 34`, and luminance `90 <= Y <= 210`, helping filter the dark `#11161f` background.
- **Active colored state:** chroma `>= 80`, `G >= 120`, and `G - R >= 40`, matching the active target color `#00d4a8`.
- **Minimum cluster:** `min_pixel_count = 180` sampled pixels with `sample_step = 2`.
- **Confidence:** calculated from active-color chroma and active pixel count using the configured thresholds.

### Safety checks

The detector checks for stale frames (including unchanged FNV-1a subsampled RGBA pixel hash across configured consecutive animation-frame ticks or active `stale_hint`), unexpected colors, missing Canvas/context, and detection timeouts.

These thresholds are tuned to the local testbed palette, not universal values for arbitrary websites.

## 10. Coordinate Mapping and Drift Recovery

The detector accumulates `(x, y)` positions matching the active target mask and calculates a centroid `(cx, cy)`.

Canvas pixel coordinates are converted to viewport coordinates using the Canvas layout rectangle:

```text
vx = rect.left + cx * (rect.width / canvas.width)
vy = rect.top  + cy * (rect.height / canvas.height)
```

The rectangle is used for coordinate conversion and layout scaling—not as proof that the target is active.

The coordinate engine measures Euclidean drift relative to the configured baseline plus offset. Excess drift can block interaction and trigger recovery. A successful fresh visual probe can recalibrate `(offset_x, offset_y)` before the circuit closes.

The original recorded test evidence reports ground-truth target `(320, 240)` detected at centroid `(319.57, 239.50)`, within 0.5 px in that run.

## 11. Race-Action Timing Validation

The controller uses Playwright mouse actions:

1. `page.mouse.move(x, y)` — Hover.
2. `page.mouse.down()` → `page.mouse.move(x + 15, y, steps=1)` → `page.mouse.up()` — Drag 15 px along X.
3. `page.mouse.click(x + 15, y)` — Click.

No artificial sleep is inserted between pixel validation and interaction.

Timing uses `time.perf_counter_ns()`:

- `validation_to_start_ms`: pixel validation return to hover start.
- `action_duration_ms`: hover start to click completion.
- `validation_to_complete_ms`: validation return to click completion.

The strict evaluation window is 30–100 ms. The project also records the upper-bound condition `0.0 < elapsed <= 100.0 ms`. Timing assertion violations raise `TimingViolationError` with measured metrics.

**Honest timing interpretation:** browser/CDP latency varies with machine load and interaction configuration. The recorded run showed reducing `drag_steps` from 3 to 1 reduced cold-start validation-to-completion from 105.84 ms to 28.83 ms. That is below the strict 30 ms lower bound but within the 100 ms upper bound. The project reports this difference rather than adding artificial delay.

## 12. Circuit Breaker and Recovery

The circuit breaker protects the interaction sequence from unsafe visual or coordinate conditions.

- **CLOSED:** detection and Euclidean drift are checked against the baseline plus current offset. Actions are permitted when within the configured threshold.
- **OPEN:** excessive drift, stale frames, repaint timeout, or unexpected color can trigger the breaker. Unsafe interactions are blocked immediately.
- **HALF_OPEN:** a recovery probe begins after the configured cooldown and within the retry limit. Fresh valid pixel evidence can recalibrate offsets and close the breaker; a failed probe reopens it.

Transitions, trigger reasons, recovery attempts, and offset updates are recorded in Python logs and the VisualStateTimeline.

## 13. Corrupted State Validation Boundary

Corrupted mathematical payloads are injected through the actual intercepted WebSocket stream rather than bypassing delivery and calling the validator directly.

`preflightCheckRawBalance()` inspects raw JSON text before `JSON.parse()` so raw numeric scientific notation such as `{"balance": 1e+7}` can be rejected before JavaScript converts it to a number.

`StateValidationError` records code, message, field, received value, raw payload, timestamp, and performance timing. Rejected frames do not mutate accepted `state.current`; the testbed displays a structured error banner and sends a `validation_error` acknowledgement over WebSocket.

### Recorded corrupted cases

| Case | Input | Expected rejection |
|---|---|---|
| `CORR-SCI-STR` | `"1e+7"` | `SCIENTIFIC_NOTATION_REJECTED` |
| `CORR-SCI-RAW` | Raw `1e+7` | `SCIENTIFIC_NOTATION_REJECTED` |
| `CORR-FRACTION-NUM` | `123.4567` | `FRACTIONAL_BALANCE_REJECTED` |
| `CORR-FRACTION-STR` | `"99.95"` | `FRACTIONAL_BALANCE_REJECTED` |
| `CORR-NAN` | `"NaN"` | `NON_FINITE_BALANCE` |
| `CORR-INFINITY` | `"Infinity"` | `NON_FINITE_BALANCE` |
| `CORR-MALFORMED-JSON` | Truncated JSON containing scientific notation | `SCIENTIFIC_NOTATION_REJECTED` |

`test_detector_flags_silent_corruption_if_validator_bypassed` checks that the assertion logic distinguishes structured rejection from silent state mutation.

## 14. Fault-Injection Scenarios

| Scenario | Behavior | Intended response |
|---|---|---|
| `SCN-01-NORMAL` | Normal WebSocket Canvas transition | Detect active pixels and interact |
| `SCN-02-FIB-JITTER` | Increasing Fibonacci message delays | Wait for actual visual state; keep rendering responsive |
| `SCN-03-COORD-DRIFT` | Target coordinate drift | Detect unsafe drift, open breaker, recalibrate, recover |
| `SCN-04-STALE-FRAME` | Stale frame / visual evidence | Detect stale state and block unsafe action |
| `SCN-05-DELAYED-REPAINT` | Delayed repaint / timeout | Detect timeout and follow guarded recovery |
| `SCN-06-CORRUPTED-MATH` | Invalid mathematical payloads | Reject invalid frames, preserve state, acknowledge errors |
| `SCN-07-COMBINED-FAULT` | Combined asynchronous and visual faults | Exercise interception, validation, drift protection, and recovery together |

Actual pass/fail is determined by scenario assertions and the test output.

## 15. Technology Stack

| Technology | Use |
|---|---|
| Python | Orchestration, fault controls, diagnostics, recovery |
| Playwright Async API | Browser automation and WebSocket interception |
| Chromium | Browser execution and rendering |
| asyncio | Async server and non-blocking delayed delivery |
| `websockets` | Local WebSocket server and message transport |
| JavaScript | Canvas rendering, pixel detection, validation, pointer telemetry |
| HTML5 Canvas 2D | Pixel-rendered target UI |
| pytest | Unit, integration, and end-to-end test execution |
| JSON / Markdown | Machine- and human-readable evidence reports |

## 16. Installation and Setup

Developed and tested in Windows PowerShell. Open a terminal in the project directory:

```powershell
# Create a virtual environment if needed
python -m venv .venv

# Activate it
.\.venv\Scripts\Activate.ps1

# Install pinned dependencies
python -m pip install -r requirements.txt

# Install Playwright Chromium
python -m playwright install chromium
```

The documented workspace used Python 3.14.0, `greenlet==3.5.6`, `playwright==1.66.1`, `pytest==9.2.0`, `websockets==17.4`, and Chromium 161.0.8219.4. Versions may vary in another environment.

## 17. Run the Testbed, Demo, and Tests

### Start the standalone testbed

```powershell
.\.venv\Scripts\python.exe -m testbed.server
```

Open in Chromium:

```text
http://127.0.0.1:8000/index.html?ws_port=8765&scenario=interactive
```

Optional flags include `--loading-ms 1500`, `--drift-x 25`, and `--stale`.

### Run all seven scenarios and generate reports

```powershell
.\.venv\Scripts\python.exe run_demo.py
```

To watch the browser:

```powershell
.\.venv\Scripts\python.exe run_demo.py --headed --verbose
```

Reports are written to:

```text
reports/execution_report.json
reports/execution_report.md
```

### Run the full pytest suite

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

## 18. Verified Results and Evidence

The original README's recorded run reported:

### Pytest

```text
19 passed in 26.84s
```

### Scenario demo

```text
[PASS] SCN-01-NORMAL            | Normal WebSocket Canvas Transition
[PASS] SCN-02-FIB-JITTER        | Fibonacci WebSocket Delay Escalation
[PASS] SCN-03-COORD-DRIFT       | Coordinate Drift & Dynamic Offset Recovery
[PASS] SCN-04-STALE-FRAME        | Stale Frame Detection & Guard Recovery
[PASS] SCN-05-DELAYED-REPAINT   | Delayed Repaint Timeout & Recovery
[PASS] SCN-06-CORRUPTED-MATH    | Corrupted Mathematical State Injection
[PASS] SCN-07-COMBINED-FAULT    | Combined Asynchronous Fault Resilience
----------------------------------------------------------------
Summary: 7/7 scenarios passed (0 failed)
```

### Selected measurements from the recorded report

- **Normal flow:** validation-to-start `0.071 ms`, action `28.761 ms`, validation-to-completion `28.832 ms`, reported drag X `15.0`.
- **Fibonacci jitter:** delays `[1000, 1000, 2000] ms`; 62 rAF ticks observed while waiting.
- **Coordinate drift:** drift `46.43 px`; breaker `CLOSED → OPEN → HALF_OPEN → CLOSED`; offset `(44.85, 12.02)`; post-recovery drag X `15.0`.
- **Corrupted math:** 7/7 cases rejected cleanly, 0 silent corruptions, 7/7 WebSocket error acknowledgements received.
- **Combined fault:** delays `[1000, 1000] ms`; `"1e+7"` rejected while accepted balance remained `2500`; drift `50.02 px` recovered with offset `(50.02, 0.03)`; final drag X `15.0`.

These values are the results documented in the source README. Re-run the suite before submission if you need fresh evidence for the current commit/environment.

## 19. Limitations and Design Trade-Offs

1. **No artificial timing padding:** browser/CDP latency varies by load and interaction configuration. Strict-window and upper-bound results are reported separately rather than hiding variation with sleeps.
2. **Recovery cooldown affects total duration:** drift scenarios include the configured 150 ms `OPEN → HALF_OPEN` cooldown, so the full recovery path can exceed the ordinary action window.
3. **Drag release can emit a click event:** `page.mouse.up()` after a 15 px drag also emits a browser click event. `canvas.js` preserves drag telemetry separately so later clicks do not overwrite it.
4. **Page-scoped WebSocket interception:** `route_web_socket()` intercepts the instrumented page's connections, not external OS traffic.
5. **Testbed-specific pixel thresholds:** defaults match the local palette (`#11161f` background, `#8a94a6` loading, `#00d4a8` active target). Other interfaces need threshold or detector tuning.
6. **Controlled local environment:** repeatability is useful for engineering experiments but does not prove resilience across every production site, network, browser version, or device.

## 20. Walkthrough Video Checklist

1. Show the project structure: `testbed/`, `src/`, `tests/`, `run_demo.py`, `requirements.txt`, and README.
2. Explain `testbed/index.html`, `canvas.js`, `state_validator.js`, and `websocket_server.py`; show why the target is not located through a DOM locator.
3. Walk through `fibonacci_jitter.py`, `websocket_interceptor.py`, `pixel_detector.py`, `race_controller.py`, `circuit_breaker.py`, and `corrupted_state_injector.py`.
4. Run `.\.venv\Scripts\python.exe run_demo.py --headed` and show visual transition, jitter, drift recovery, and rejection banner.
5. Run `.\.venv\Scripts\python.exe -m pytest -v` and show the current output.
6. Open `reports/execution_report.md` and `.json` and explain timelines, delay sequences, timing metrics, and corruption rejection.
7. Explain actual debugging work: the WebSocket handshake broadcast race, preserving `lastDragDeltaX` across click events, and reducing redundant CDP drag steps to address timing spikes.
8. Show the actual AI prompt history and explain which suggestions were adopted, tested, or changed.

**Walkthrough video:** Add the shareable view link here after uploading the final recording.

## 21. Conclusion

Canvas Race Lab demonstrates a structured way to investigate race conditions in asynchronous visual interfaces under controlled failure conditions. By combining WebSocket fault injection with pixel-based state observation, the harness avoids treating elapsed time or DOM presence as sufficient proof that a Canvas target is ready for interaction.

The system connects several resilience techniques into one measurable workflow: asynchronous message delay and corruption, strict frontend validation, rendered-pixel detection, coordinate drift measurement, timing telemetry, circuit-breaker protection, and explicit recovery. Its local testbed makes difficult race conditions reproducible, while scenario assertions and diagnostic reports make outcomes easier to inspect and debug.

The documented run reports seven scenario checks passing and a 19-test pytest suite passing, including clean rejection of corrupted mathematical payloads and recovery from simulated coordinate drift. The timing measurements also expose a practical engineering trade-off: an action can satisfy an upper latency bound while completing faster than a strict minimum duration. Recording that distinction honestly is more meaningful than adding artificial delays to force a result.

This remains a controlled local testing harness—not a universal network proxy or a guarantee of production reliability. Its contribution is to turn visual-state races and asynchronous fault behavior into repeatable engineering experiments that can be measured, explained, and extended with additional fault models, browser environments, and assertions.
