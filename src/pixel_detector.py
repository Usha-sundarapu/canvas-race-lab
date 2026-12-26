"""Custom browser-side Canvas pixel-state detection engine.

Executes JavaScript directly in Chromium using ``requestAnimationFrame``
polling and ``CanvasRenderingContext2D.getImageData()`` pixel inspection.

No DOM visibility polling, no target bounding-box checks, and no fixed sleep
delays are used for synchronization.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

from playwright.async_api import Page

from src.diagnostics import VisualStateTimeline

logger = logging.getLogger("canvas_race_lab.pixel_detector")


@dataclass(frozen=True)
class PixelThresholds:
    """Configurable RGB chroma & luminance thresholds for state detection.

    Default color model (matches the localized testbed background ``#11161f``):
    - **Gray loading state**: low chroma ``max(R,G,B) - min(R,G,B) <= gray_max_chroma``
      and mid luminance ``min_gray_luma <= luma <= max_gray_luma`` (excludes dark
      background ``luma ~ 22``).
    - **Active colored state**: high chroma ``chroma >= active_min_chroma`` with
      green/cyan dominance ``G >= active_min_green`` and ``G - R >= active_min_g_minus_r``.
    """

    gray_max_chroma: int = 34
    min_gray_luma: int = 90
    max_gray_luma: int = 210
    active_min_chroma: int = 80
    active_min_green: int = 120
    active_min_g_minus_r: int = 40
    min_pixel_count: int = 180
    sample_step: int = 2
    max_stale_frames: int = 45
    timeout_ms: int = 12000


@dataclass
class PixelDetectionResult:
    """Structured diagnostic result returned by the browser pixel engine."""

    detected_state: str  # "active" | "loading" | "stale" | "unexpected" | "unavailable" | "timeout"
    ok: bool
    coordinates: tuple[float, float] | None
    canvas_coordinates: tuple[float, float] | None
    validation_perf_ns: int
    browser_perf_ms: float
    timestamp_iso: str
    confidence: float
    frame_count: int
    stale_frame_count: int
    matched_pixel_count: int
    avg_rgb: list[float]
    chroma: float
    color_variation: float
    saw_gray_loading: bool
    frame_id_snapshot: int | None
    thresholds: dict[str, Any] = field(default_factory=dict)
    diagnostics: dict[str, Any] = field(default_factory=dict)
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "detected_state": self.detected_state,
            "ok": self.ok,
            "coordinates": list(self.coordinates) if self.coordinates else None,
            "canvas_coordinates": list(self.canvas_coordinates) if self.canvas_coordinates else None,
            "browser_perf_ms": self.browser_perf_ms,
            "timestamp_iso": self.timestamp_iso,
            "confidence": self.confidence,
            "frame_count": self.frame_count,
            "stale_frame_count": self.stale_frame_count,
            "matched_pixel_count": self.matched_pixel_count,
            "avg_rgb": self.avg_rgb,
            "chroma": self.chroma,
            "color_variation": self.color_variation,
            "saw_gray_loading": self.saw_gray_loading,
            "frame_id_snapshot": self.frame_id_snapshot,
            "thresholds": self.thresholds,
            "diagnostics": self.diagnostics,
            "reason": self.reason,
        }


_PIXEL_POLL_JS = r"""
(config) => new Promise((resolve) => {
  const startPerf = performance.now();
  const canvas = document.getElementsByTagName("canvas")[0];

  function finish(payload) {
    resolve(Object.assign({
      timestamp_iso: new Date().toISOString(),
      browser_perf_ms: Number(performance.now().toFixed(3)),
      elapsed_ms: Number((performance.now() - startPerf).toFixed(3)),
      thresholds: config,
    }, payload));
  }

  if (!canvas) {
    return finish({
      detected_state: "unavailable",
      ok: false,
      coordinates: null,
      canvas_coordinates: null,
      confidence: 0,
      frame_count: 0,
      stale_frame_count: 0,
      matched_pixel_count: 0,
      avg_rgb: [0, 0, 0],
      chroma: 0,
      color_variation: 0,
      saw_gray_loading: false,
      frame_id_snapshot: null,
      reason: "HTML5 Canvas element not found in document.",
      diagnostics: {},
    });
  }

  let ctx;
  try {
    ctx = canvas.getContext("2d", { willReadFrequently: true });
  } catch (err) {
    return finish({
      detected_state: "unavailable",
      ok: false,
      coordinates: null,
      canvas_coordinates: null,
      confidence: 0,
      frame_count: 0,
      stale_frame_count: 0,
      matched_pixel_count: 0,
      avg_rgb: [0, 0, 0],
      chroma: 0,
      color_variation: 0,
      saw_gray_loading: false,
      frame_id_snapshot: null,
      reason: `Canvas 2D context unavailable: ${err.message}`,
      diagnostics: {},
    });
  }

  if (!ctx || canvas.width === 0 || canvas.height === 0) {
    return finish({
      detected_state: "unavailable",
      ok: false,
      coordinates: null,
      canvas_coordinates: null,
      confidence: 0,
      frame_count: 0,
      stale_frame_count: 0,
      matched_pixel_count: 0,
      avg_rgb: [0, 0, 0],
      chroma: 0,
      color_variation: 0,
      saw_gray_loading: false,
      frame_id_snapshot: null,
      reason: "Canvas context or dimensions unavailable.",
      diagnostics: { width: canvas.width, height: canvas.height },
    });
  }

  const width = canvas.width;
  const height = canvas.height;
  const step = Math.max(1, config.sample_step || 2);
  const region = config.region || { x: 0, y: 0, w: width, h: height };
  const rx = Math.max(0, Math.min(width - 1, Math.floor(region.x)));
  const ry = Math.max(0, Math.min(height - 1, Math.floor(region.y)));
  const rw = Math.max(1, Math.min(width - rx, Math.floor(region.w)));
  const rh = Math.max(1, Math.min(height - ry, Math.floor(region.h)));

  let frameCount = 0;
  let staleCount = 0;
  let prevHash = null;
  let prevFrameId = null;
  let sawGray = false;
  let lastAnalysis = null;

  function analyzeFrame() {
    let img;
    try {
      img = ctx.getImageData(rx, ry, rw, rh);
    } catch (err) {
      return { error: `getImageData failed: ${err.message}` };
    }
    const data = img.data;
    if (!data || data.length === 0) {
      return { error: "Pixel buffer returned empty." };
    }

    let hash = 2166136261;
    let activeCount = 0;
    let activeSumX = 0;
    let activeSumY = 0;
    let activeR = 0, activeG = 0, activeB = 0;
    let activeChromaSum = 0;

    let grayCount = 0;
    let graySumX = 0;
    let graySumY = 0;
    let grayR = 0, grayG = 0, grayB = 0;

    let unexpectedCount = 0;
    let unexpectedR = 0, unexpectedG = 0, unexpectedB = 0;

    let totalSampled = 0;
    let minChroma = 255;
    let maxChroma = 0;

    for (let y = 0; y < rh; y += step) {
      const rowOffset = y * rw * 4;
      for (let x = 0; x < rw; x += step) {
        const idx = rowOffset + x * 4;
        const r = data[idx];
        const g = data[idx + 1];
        const b = data[idx + 2];
        const a = data[idx + 3];
        if (a < 10) continue;

        totalSampled += 1;
        // Fast FNV-1a subsample checksum for stale-frame pixel comparison
        if (((x + y) & 15) === 0) {
          hash ^= (r << 16) | (g << 8) | b;
          hash = Math.imul(hash, 16777619) >>> 0;
        }

        const maxC = Math.max(r, g, b);
        const minC = Math.min(r, g, b);
        const chroma = maxC - minC;
        const luma = 0.2126 * r + 0.7152 * g + 0.0722 * b;

        if (chroma < minChroma) minChroma = chroma;
        if (chroma > maxChroma) maxChroma = chroma;

        if (
          chroma >= config.active_min_chroma &&
          g >= config.active_min_green &&
          (g - r) >= config.active_min_g_minus_r
        ) {
          activeCount += 1;
          activeSumX += rx + x;
          activeSumY += ry + y;
          activeR += r;
          activeG += g;
          activeB += b;
          activeChromaSum += chroma;
        } else if (
          chroma <= config.gray_max_chroma &&
          luma >= config.min_gray_luma &&
          luma <= config.max_gray_luma
        ) {
          grayCount += 1;
          graySumX += rx + x;
          graySumY += ry + y;
          grayR += r;
          grayG += g;
          grayB += b;
        } else if (chroma >= config.active_min_chroma && luma >= 55) {
          unexpectedCount += 1;
          unexpectedR += r;
          unexpectedG += g;
          unexpectedB += b;
        }
      }
    }

    const rect = canvas.getBoundingClientRect();
    const scaleX = rect.width / width;
    const scaleY = rect.height / height;

    const result = {
      hash,
      totalSampled,
      colorVariation: maxChroma - minChroma,
      activeCount,
      grayCount,
      unexpectedCount,
      rect: { left: rect.left, top: rect.top, width: rect.width, height: rect.height },
    };

    if (activeCount >= config.min_pixel_count) {
      const cx = activeSumX / activeCount;
      const cy = activeSumY / activeCount;
      const avgChroma = activeChromaSum / activeCount;
      // Transparent, formula-based confidence: combines chroma margin above threshold
      // with cluster fill density relative to min_pixel_count.
      const chromaMargin = Math.min(1, (avgChroma - config.active_min_chroma) / 100);
      const densityScore = Math.min(1, activeCount / (config.min_pixel_count * 2));
      result.mode = "active";
      result.canvasCoords = [Number(cx.toFixed(2)), Number(cy.toFixed(2))];
      result.viewportCoords = [
        Number((rect.left + cx * scaleX).toFixed(2)),
        Number((rect.top + cy * scaleY).toFixed(2)),
      ];
      result.avgRgb = [
        Number((activeR / activeCount).toFixed(1)),
        Number((activeG / activeCount).toFixed(1)),
        Number((activeB / activeCount).toFixed(1)),
      ];
      result.avgChroma = Number(avgChroma.toFixed(2));
      result.confidence = Number((0.5 * chromaMargin + 0.5 * densityScore).toFixed(4));
      result.matchedCount = activeCount;
    } else if (grayCount >= config.min_pixel_count) {
      const cx = graySumX / grayCount;
      const cy = graySumY / grayCount;
      result.mode = "loading";
      result.canvasCoords = [Number(cx.toFixed(2)), Number(cy.toFixed(2))];
      result.viewportCoords = [
        Number((rect.left + cx * scaleX).toFixed(2)),
        Number((rect.top + cy * scaleY).toFixed(2)),
      ];
      result.avgRgb = [
        Number((grayR / grayCount).toFixed(1)),
        Number((grayG / grayCount).toFixed(1)),
        Number((grayB / grayCount).toFixed(1)),
      ];
      result.avgChroma = 0;
      result.confidence = Number(Math.min(1, grayCount / (config.min_pixel_count * 2)).toFixed(4));
      result.matchedCount = grayCount;
    } else if (unexpectedCount >= config.min_pixel_count) {
      result.mode = "unexpected";
      result.canvasCoords = null;
      result.viewportCoords = null;
      result.avgRgb = [
        Number((unexpectedR / unexpectedCount).toFixed(1)),
        Number((unexpectedG / unexpectedCount).toFixed(1)),
        Number((unexpectedB / unexpectedCount).toFixed(1)),
      ];
      result.avgChroma = Number((maxChroma).toFixed(2));
      result.confidence = 0;
      result.matchedCount = unexpectedCount;
    } else {
      result.mode = "none";
      result.canvasCoords = null;
      result.viewportCoords = null;
      result.avgRgb = [0, 0, 0];
      result.avgChroma = 0;
      result.confidence = 0;
      result.matchedCount = 0;
    }
    return result;
  }

  function stepFrame() {
    frameCount += 1;
    const analysis = analyzeFrame();
    if (analysis.error) {
      return finish({
        detected_state: "unavailable",
        ok: false,
        coordinates: null,
        canvas_coordinates: null,
        confidence: 0,
        frame_count: frameCount,
        stale_frame_count: staleCount,
        matched_pixel_count: 0,
        avg_rgb: [0, 0, 0],
        chroma: 0,
        color_variation: 0,
        saw_gray_loading: sawGray,
        frame_id_snapshot: null,
        reason: analysis.error,
        diagnostics: {},
      });
    }

    lastAnalysis = analysis;
    const snap = window.__canvasRaceLab ? window.__canvasRaceLab.getSnapshot() : null;
    const currentFrameId = snap && snap.current ? snap.current.frame_id : null;
    const staleHint = Boolean(snap && snap.current && snap.current.stale_hint);

    if (prevHash !== null && analysis.hash === prevHash && currentFrameId === prevFrameId) {
      staleCount += 1;
    } else {
      staleCount = 0;
    }
    prevHash = analysis.hash;
    prevFrameId = currentFrameId;

    if (analysis.mode === "loading") {
      sawGray = true;
    }

    const commonDiag = {
      sampled_region: { x: rx, y: ry, w: rw, h: rh },
      sample_step: step,
      total_sampled_pixels: analysis.totalSampled,
      active_pixels: analysis.activeCount,
      gray_pixels: analysis.grayCount,
      unexpected_pixels: analysis.unexpectedCount,
      pixel_hash: analysis.hash,
      stale_hint: staleHint,
      canvas_rect: analysis.rect,
    };

    // Single-shot mode for inspecting current gray loading state directly
    if (config.target_mode === "loading" && analysis.mode === "loading") {
      return finish({
        detected_state: "loading",
        ok: true,
        coordinates: analysis.viewportCoords,
        canvas_coordinates: analysis.canvasCoords,
        confidence: analysis.confidence,
        frame_count: frameCount,
        stale_frame_count: staleCount,
        matched_pixel_count: analysis.matchedCount,
        avg_rgb: analysis.avgRgb,
        chroma: analysis.avgChroma,
        color_variation: analysis.colorVariation,
        saw_gray_loading: true,
        frame_id_snapshot: currentFrameId,
        reason: null,
        diagnostics: commonDiag,
      });
    }

    // Immediate stale-frame guard when explicitly checking staleness
    if (config.detect_stale && (staleHint || staleCount >= config.max_stale_frames)) {
      return finish({
        detected_state: "stale",
        ok: false,
        coordinates: analysis.viewportCoords,
        canvas_coordinates: analysis.canvasCoords,
        confidence: 0,
        frame_count: frameCount,
        stale_frame_count: staleCount,
        matched_pixel_count: analysis.matchedCount,
        avg_rgb: analysis.avgRgb,
        chroma: analysis.avgChroma,
        color_variation: analysis.colorVariation,
        saw_gray_loading: sawGray,
        frame_id_snapshot: currentFrameId,
        reason: staleHint
          ? "Stale frame hint active with unchanged frame signature."
          : `Canvas pixel hash unchanged for ${staleCount} consecutive rAF ticks.`,
        diagnostics: commonDiag,
      });
    }

    // Active target detection (optionally requiring prior gray loading observation)
    if (
      config.target_mode === "active" &&
      analysis.mode === "active" &&
      (!config.require_gray_first || sawGray)
    ) {
      return finish({
        detected_state: "active",
        ok: true,
        coordinates: analysis.viewportCoords,
        canvas_coordinates: analysis.canvasCoords,
        confidence: analysis.confidence,
        frame_count: frameCount,
        stale_frame_count: staleCount,
        matched_pixel_count: analysis.matchedCount,
        avg_rgb: analysis.avgRgb,
        chroma: analysis.avgChroma,
        color_variation: analysis.colorVariation,
        saw_gray_loading: sawGray,
        frame_id_snapshot: currentFrameId,
        reason: null,
        diagnostics: commonDiag,
      });
    }

    // Abort early if unexpected colored state persists for several frames
    if (config.fail_on_unexpected && analysis.mode === "unexpected" && frameCount >= 3) {
      return finish({
        detected_state: "unexpected",
        ok: false,
        coordinates: null,
        canvas_coordinates: null,
        confidence: 0,
        frame_count: frameCount,
        stale_frame_count: staleCount,
        matched_pixel_count: analysis.matchedCount,
        avg_rgb: analysis.avgRgb,
        chroma: analysis.avgChroma,
        color_variation: analysis.colorVariation,
        saw_gray_loading: sawGray,
        frame_id_snapshot: currentFrameId,
        reason: `Unexpected non-gray, non-target color detected: rgb(${analysis.avgRgb.join(", ")}).`,
        diagnostics: commonDiag,
      });
    }

    if ((performance.now() - startPerf) >= config.timeout_ms) {
      return finish({
        detected_state: "timeout",
        ok: false,
        coordinates: lastAnalysis ? lastAnalysis.viewportCoords : null,
        canvas_coordinates: lastAnalysis ? lastAnalysis.canvasCoords : null,
        confidence: 0,
        frame_count: frameCount,
        stale_frame_count: staleCount,
        matched_pixel_count: lastAnalysis ? lastAnalysis.matchedCount : 0,
        avg_rgb: lastAnalysis ? lastAnalysis.avgRgb : [0, 0, 0],
        chroma: lastAnalysis ? lastAnalysis.avgChroma : 0,
        color_variation: lastAnalysis ? lastAnalysis.colorVariation : 0,
        saw_gray_loading: sawGray,
        frame_id_snapshot: currentFrameId,
        reason: `Timed out after ${config.timeout_ms} ms waiting for '${config.target_mode}' pixel state.`,
        diagnostics: commonDiag,
      });
    }

    window.requestAnimationFrame(stepFrame);
  }

  window.requestAnimationFrame(stepFrame);
});
"""


class CanvasPixelDetector:
    """Runs the requestAnimationFrame pixel detection engine inside Chromium."""

    def __init__(
        self,
        thresholds: PixelThresholds | None = None,
        timeline: VisualStateTimeline | None = None,
    ) -> None:
        self.thresholds = thresholds or PixelThresholds()
        self.timeline = timeline

    async def detect(
        self,
        page: Page,
        *,
        target_mode: str = "active",
        require_gray_first: bool = False,
        detect_stale: bool = False,
        fail_on_unexpected: bool = True,
        timeout_ms: int | None = None,
        max_stale_frames: int | None = None,
        region: dict[str, int] | None = None,
    ) -> PixelDetectionResult:
        """Poll Canvas pixels via ``requestAnimationFrame`` until target state or guard triggers."""
        t = self.thresholds
        config: dict[str, Any] = {
            "target_mode": target_mode,
            "require_gray_first": require_gray_first,
            "detect_stale": detect_stale,
            "fail_on_unexpected": fail_on_unexpected,
            "gray_max_chroma": t.gray_max_chroma,
            "min_gray_luma": t.min_gray_luma,
            "max_gray_luma": t.max_gray_luma,
            "active_min_chroma": t.active_min_chroma,
            "active_min_green": t.active_min_green,
            "active_min_g_minus_r": t.active_min_g_minus_r,
            "min_pixel_count": t.min_pixel_count,
            "sample_step": t.sample_step,
            "max_stale_frames": max_stale_frames if max_stale_frames is not None else t.max_stale_frames,
            "timeout_ms": timeout_ms if timeout_ms is not None else t.timeout_ms,
            "region": region,
        }

        raw = await page.evaluate(_PIXEL_POLL_JS, config)
        validation_perf_ns = time.perf_counter_ns()

        coords = tuple(raw["coordinates"]) if raw.get("coordinates") else None
        canvas_coords = tuple(raw["canvas_coordinates"]) if raw.get("canvas_coordinates") else None

        result = PixelDetectionResult(
            detected_state=str(raw["detected_state"]),
            ok=bool(raw["ok"]),
            coordinates=(float(coords[0]), float(coords[1])) if coords else None,
            canvas_coordinates=(float(canvas_coords[0]), float(canvas_coords[1])) if canvas_coords else None,
            validation_perf_ns=validation_perf_ns,
            browser_perf_ms=float(raw.get("browser_perf_ms", 0.0)),
            timestamp_iso=str(raw.get("timestamp_iso", "")),
            confidence=float(raw.get("confidence", 0.0)),
            frame_count=int(raw.get("frame_count", 0)),
            stale_frame_count=int(raw.get("stale_frame_count", 0)),
            matched_pixel_count=int(raw.get("matched_pixel_count", 0)),
            avg_rgb=[float(v) for v in raw.get("avg_rgb", [0.0, 0.0, 0.0])],
            chroma=float(raw.get("chroma", 0.0)),
            color_variation=float(raw.get("color_variation", 0.0)),
            saw_gray_loading=bool(raw.get("saw_gray_loading", False)),
            frame_id_snapshot=raw.get("frame_id_snapshot"),
            thresholds=raw.get("thresholds", config),
            diagnostics=raw.get("diagnostics", {}),
            reason=raw.get("reason"),
        )

        if self.timeline is not None:
            event_name = (
                "pixel_active_validated"
                if result.detected_state == "active" and result.ok
                else f"pixel_{result.detected_state}_detected"
            )
            self.timeline.record(
                event_name,
                ok=result.ok,
                coords=result.coordinates,
                canvas_coords=result.canvas_coordinates,
                confidence=result.confidence,
                frames=result.frame_count,
                saw_gray=result.saw_gray_loading,
                reason=result.reason,
            )

        logger.info(
            "PixelDetector state=%s ok=%s coords=%s conf=%.3f frames=%d saw_gray=%s",
            result.detected_state,
            result.ok,
            result.coordinates,
            result.confidence,
            result.frame_count,
            result.saw_gray_loading,
        )
        return result
