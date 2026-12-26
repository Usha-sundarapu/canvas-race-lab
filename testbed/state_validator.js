/**
 * Canvas Race Lab — Mathematical State Validator & Structured Exception Boundary
 *
 * Validates every incoming WebSocket state payload BEFORE it is allowed to
 * mutate the Canvas rendering state. Rejects fractional balances where whole
 * integer units are required, scientific notation strings (e.g. "1e+7"),
 * NaN/Infinity, out-of-range coordinates, and malformed payloads.
 */
(function (global) {
  "use strict";

  class StateValidationError extends Error {
    /**
     * @param {string} code - Machine-readable error code.
     * @param {string} message - Human-readable failure reason.
     * @param {string} field - Payload field that failed validation.
     * @param {*} receivedValue - Offending raw value (stringified safely).
     * @param {*} rawPayload - Raw message string or object.
     */
    constructor(code, message, field, receivedValue, rawPayload) {
      super(message);
      this.name = "StateValidationError";
      this.code = code;
      this.field = field;
      this.receivedValue = receivedValue;
      this.rawPayload = rawPayload;
      this.timestamp = new Date().toISOString();
      this.perfMs = typeof performance !== "undefined" ? performance.now() : 0;
    }

    toJSON() {
      return {
        error_type: this.name,
        code: this.code,
        message: this.message,
        field: this.field,
        received_value:
          typeof this.receivedValue === "number" && !Number.isFinite(this.receivedValue)
            ? String(this.receivedValue)
            : this.receivedValue,
        raw_payload: this.rawPayload,
        timestamp: this.timestamp,
        perf_ms: Number(this.perfMs.toFixed(3)),
      };
    }
  }

  const ALLOWED_STATES = new Set(["loading", "active", "stale", "error", "reset"]);
  const SCIENTIFIC_NOTATION_RE = /^[+-]?\d+(?:\.\d+)?[eE][+-]?\d+$/;
  const INTEGER_STRING_RE = /^[+-]?\d+$/;
  const FLOAT_STRING_RE = /^[+-]?\d+\.\d+$/;
  const NON_FINITE_STRING_RE = /^[+-]?(?:nan|inf|infinity)$/i;
  const HEX_COLOR_RE = /^#[0-9a-fA-F]{6}$/;

  /**
   * Strictly validates an integer balance field.
   * Rejects scientific notation (even numeric strings like "1e+7"),
   * fractional numbers (e.g. 12.34 or "12.3456"), NaN, Infinity, booleans,
   * negative values (configurable), and arbitrary strings.
   */
  function validateBalance(value, rawPayload) {
    if (value === undefined || value === null) {
      throw new StateValidationError(
        "MISSING_BALANCE",
        "Balance field is missing or null.",
        "balance",
        value,
        rawPayload
      );
    }

    if (typeof value === "boolean") {
      throw new StateValidationError(
        "INVALID_BALANCE_TYPE",
        "Balance must be a strict integer, not boolean.",
        "balance",
        value,
        rawPayload
      );
    }

    if (typeof value === "string") {
      const trimmed = value.trim();
      if (NON_FINITE_STRING_RE.test(trimmed)) {
        throw new StateValidationError(
          "NON_FINITE_BALANCE",
          `Rejected non-finite balance string '${trimmed}'.`,
          "balance",
          value,
          rawPayload
        );
      }
      if (SCIENTIFIC_NOTATION_RE.test(trimmed)) {
        throw new StateValidationError(
          "SCIENTIFIC_NOTATION_REJECTED",
          `Rejected scientific notation balance '${trimmed}'.`,
          "balance",
          value,
          rawPayload
        );
      }
      if (FLOAT_STRING_RE.test(trimmed)) {
        throw new StateValidationError(
          "FRACTIONAL_BALANCE_REJECTED",
          `Rejected fractional balance string '${trimmed}'. Whole integer units required.`,
          "balance",
          value,
          rawPayload
        );
      }
      if (!INTEGER_STRING_RE.test(trimmed)) {
        throw new StateValidationError(
          "MALFORMED_BALANCE_STRING",
          `Rejected malformed balance string '${trimmed}'.`,
          "balance",
          value,
          rawPayload
        );
      }
      // Valid integer string still must not exceed safe integer bounds
      const parsed = Number(trimmed);
      if (!Number.isSafeInteger(parsed)) {
        throw new StateValidationError(
          "UNSAFE_INTEGER_BALANCE",
          `Balance '${trimmed}' exceeds Number.MAX_SAFE_INTEGER.`,
          "balance",
          value,
          rawPayload
        );
      }
      if (parsed < 0) {
        throw new StateValidationError(
          "NEGATIVE_BALANCE_REJECTED",
          `Rejected negative balance '${trimmed}'.`,
          "balance",
          value,
          rawPayload
        );
      }
      return parsed;
    }

    if (typeof value === "number") {
      if (!Number.isFinite(value)) {
        throw new StateValidationError(
          "NON_FINITE_BALANCE",
          `Rejected non-finite numeric balance '${String(value)}'.`,
          "balance",
          String(value),
          rawPayload
        );
      }
      if (!Number.isInteger(value)) {
        throw new StateValidationError(
          "FRACTIONAL_BALANCE_REJECTED",
          `Rejected fractional numeric balance '${value}'. Whole integer units required.`,
          "balance",
          value,
          rawPayload
        );
      }
      if (!Number.isSafeInteger(value)) {
        throw new StateValidationError(
          "UNSAFE_INTEGER_BALANCE",
          `Balance '${value}' exceeds Number.MAX_SAFE_INTEGER.`,
          "balance",
          value,
          rawPayload
        );
      }
      if (value < 0) {
        throw new StateValidationError(
          "NEGATIVE_BALANCE_REJECTED",
          `Rejected negative numeric balance '${value}'.`,
          "balance",
          value,
          rawPayload
        );
      }
      return value;
    }

    throw new StateValidationError(
      "INVALID_BALANCE_TYPE",
      `Balance must be a strict integer, got '${typeof value}'.`,
      "balance",
      value,
      rawPayload
    );
  }

  /**
   * Checks raw JSON text for scientific notation or fractional tokens inside
   * a "balance" field BEFORE JSON.parse silently coerces e.g. 1e+7 -> 10000000.
   */
  function preflightCheckRawBalance(rawText) {
    const match = rawText.match(/"balance"\s*:\s*([^,\}\s]+)/);
    if (!match) {
      return;
    }
    const token = match[1];
    // Quoted strings are inspected by validateBalance after JSON.parse.
    if (token.startsWith('"')) {
      return;
    }
    if (SCIENTIFIC_NOTATION_RE.test(token)) {
      throw new StateValidationError(
        "SCIENTIFIC_NOTATION_REJECTED",
        `Rejected raw JSON scientific notation balance literal '${token}' before coercion.`,
        "balance",
        token,
        rawText
      );
    }
    if (FLOAT_STRING_RE.test(token)) {
      throw new StateValidationError(
        "FRACTIONAL_BALANCE_REJECTED",
        `Rejected raw JSON fractional balance literal '${token}'.`,
        "balance",
        token,
        rawText
      );
    }
  }

  function validateCoordinate(name, value, minVal, maxVal, rawPayload) {
    if (typeof value !== "number" || !Number.isFinite(value)) {
      throw new StateValidationError(
        "INVALID_COORDINATE",
        `Coordinate '${name}' must be a finite number.`,
        name,
        value,
        rawPayload
      );
    }
    if (value < minVal || value > maxVal) {
      throw new StateValidationError(
        "COORDINATE_OUT_OF_BOUNDS",
        `Coordinate '${name}' (${value}) is outside [${minVal}, ${maxVal}].`,
        name,
        value,
        rawPayload
      );
    }
    return value;
  }

  /**
   * Validates a raw WebSocket message string against the Canvas Race Lab schema.
   * Returns a normalized immutable state object or throws StateValidationError.
   */
  function validateStateMessage(rawText, canvasWidth, canvasHeight) {
    if (typeof rawText !== "string" || rawText.trim().length === 0) {
      throw new StateValidationError(
        "EMPTY_MESSAGE",
        "Incoming WebSocket message is empty or not a string.",
        "payload",
        rawText,
        rawText
      );
    }

    // Catch raw numeric scientific notation like {"balance": 1e+7} before JSON.parse turns it into 10000000.
    preflightCheckRawBalance(rawText);

    let data;
    try {
      data = JSON.parse(rawText);
    } catch (err) {
      throw new StateValidationError(
        "JSON_PARSE_ERROR",
        `Failed to parse WebSocket JSON: ${err.message}`,
        "payload",
        rawText,
        rawText
      );
    }

    if (!data || typeof data !== "object" || Array.isArray(data)) {
      throw new StateValidationError(
        "INVALID_SCHEMA",
        "State message must be a JSON object.",
        "payload",
        data,
        rawText
      );
    }

    if (typeof data.state !== "string" || !ALLOWED_STATES.has(data.state)) {
      throw new StateValidationError(
        "INVALID_STATE",
        `Unsupported state '${String(data.state)}'.`,
        "state",
        data.state,
        rawText
      );
    }

    const frameId = data.frame_id;
    if (typeof frameId !== "number" || !Number.isInteger(frameId) || frameId < 0) {
      throw new StateValidationError(
        "INVALID_FRAME_ID",
        "frame_id must be a non-negative integer.",
        "frame_id",
        frameId,
        rawText
      );
    }

    const maxW = canvasWidth || 800;
    const maxH = canvasHeight || 480;
    const target = data.target;
    if (!target || typeof target !== "object") {
      throw new StateValidationError(
        "MISSING_TARGET",
        "target object is required.",
        "target",
        target,
        rawText
      );
    }

    const x = validateCoordinate("target.x", target.x, 0, maxW, rawText);
    const y = validateCoordinate("target.y", target.y, 0, maxH, rawText);
    const radius = validateCoordinate("target.radius", target.radius, 8, 120, rawText);
    const color = target.color;
    if (typeof color !== "string" || !HEX_COLOR_RE.test(color)) {
      throw new StateValidationError(
        "INVALID_COLOR",
        `target.color must be a 6-digit hex color, got '${String(color)}'.`,
        "target.color",
        color,
        rawText
      );
    }

    const balance = validateBalance(data.balance, rawText);

    return Object.freeze({
      type: data.type || "canvas_state",
      state: data.state,
      frame_id: frameId,
      seq: typeof data.seq === "number" ? data.seq : frameId,
      balance,
      server_timestamp_ms:
        typeof data.server_timestamp_ms === "number" ? data.server_timestamp_ms : Date.now(),
      target: Object.freeze({
        x,
        y,
        radius,
        color,
        label: typeof target.label === "string" ? target.label : "",
      }),
      scenario: typeof data.scenario === "string" ? data.scenario : "default",
      stale_hint: Boolean(data.stale_hint),
    });
  }

  /**
   * Structured exception boundary wrapping message validation.
   * Never throws into the WebSocket event loop; returns { ok, state, error }.
   */
  function safeValidateBoundary(rawText, canvasWidth, canvasHeight) {
    try {
      const state = validateStateMessage(rawText, canvasWidth, canvasHeight);
      return { ok: true, state, error: null };
    } catch (err) {
      if (err instanceof StateValidationError) {
        return { ok: false, state: null, error: err.toJSON() };
      }
      return {
        ok: false,
        state: null,
        error: new StateValidationError(
          "UNEXPECTED_BOUNDARY_ERROR",
          err && err.message ? err.message : String(err),
          "unknown",
          rawText,
          rawText
        ).toJSON(),
      };
    }
  }

  global.CanvasStateValidator = {
    StateValidationError,
    validateBalance,
    validateStateMessage,
    safeValidateBoundary,
  };
})(window);
