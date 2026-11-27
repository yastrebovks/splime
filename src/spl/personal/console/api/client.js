// HTTP client helpers for the console API.
//
// Design rules:
// * server error bodies are `{"error": "..."}` — surface the message, never
//   raw JSON, so toasts and callouts stay human-readable;
// * every request has a timeout — a hung daemon must not freeze the console
//   behind an endless spinner;
// * error responses are always thrown, never returned as data.

export const DEFAULT_TIMEOUT_MS = 15000;

export const API_FAILURE_KINDS = Object.freeze({
  UNAUTHENTICATED: "unauthenticated",
  FORBIDDEN: "forbidden",
  NOT_FOUND: "not_found",
  CLIENT_ERROR: "client_error",
  SERVER_ERROR: "server_error",
  TIMEOUT: "timeout",
  NETWORK: "network",
  ABORTED: "aborted",
  INVALID_RESPONSE: "invalid_response",
  UNAVAILABLE: "unavailable",
  UNKNOWN: "unknown",
});

export class ApiError extends Error {
  constructor(message, {
    status = 0,
    path = "",
    kind = apiFailureKindForStatus(status),
    code = apiDiagnosticCode(kind, status),
    serverCode = "",
    serverDetails = {},
    cause,
  } = {}) {
    super(message, cause ? { cause } : undefined);
    this.name = "ApiError";
    this.status = status;
    this.path = path;
    this.kind = kind;
    this.code = code;
    this.serverCode = serverCode;
    this.serverDetails = serverDetails;
  }
}

export function createApiFetch({
  apiPrefix,
  getSession,
  isSessionExpired,
  onSessionExpired,
  onAuthFailure,
  onPermissionDenied,
  fetchFn = globalThis.fetch?.bind(globalThis),
  defaultTimeoutMs = DEFAULT_TIMEOUT_MS,
}) {
  const unsignalled = new Map();
  const bySignal = new WeakMap();
  const invalidations = new Set();
  const apiFetch = function (path, options = {}) {
    const session = getSession();
    const identity = sessionIdentity(session);
    const method = String(options.method || "GET").toUpperCase();
    let pending = unsignalled;
    if (options.signal) {
      if (!bySignal.has(options.signal)) bySignal.set(options.signal, new Map());
      pending = bySignal.get(options.signal);
    }
    // Identical GETs share only a cancellation domain and authentication
    // identity. Different views with independent AbortSignals remain separate.
    const key = JSON.stringify([identity, path, options.headers, options.timeoutMs]);
    if (method === "GET" && pending.has(key)) return pending.get(key);
    const task = perform(path, options).then(value => {
      if (options.signal?.aborted) throw options.signal.reason || new DOMException("Request cancelled", "AbortError");
      if (sessionIdentity(getSession()) !== identity) throw new DOMException("Session changed", "AbortError");
      if (method !== "GET" && method !== "HEAD") {
        invalidations.add("overview");
        if (/\/(?:auth|users|teams|team-invites|tokens|grants|requests)(?:\/|$)/.test(path)) {
          for (const key of ["whoami", "users", "teamInvites"]) invalidations.add(key);
        }
        if (/\/(?:billing|commercial)(?:\/|$)/.test(path)) invalidations.add("commercialCatalog");
      }
      return value;
    }).catch(error => {
      if (sessionIdentity(getSession()) !== identity) throw new DOMException("Session changed", "AbortError");
      if (options.signal?.aborted) throw options.signal.reason || error;
      // An authoritative revision conflict invalidates the affected read even
      // though the write did not commit. Preserve all unrelated TTL metadata.
      if (error?.status === 409 && error?.serverCode === "catalog_revision_stale"
          && /^\/(?:billing|commercial)(?:\/|$)/.test(path)) {
        invalidations.add("commercialCatalog");
      }
      throw error;
    }).finally(() => { if (pending.get(key) === task) pending.delete(key); });
    if (method === "GET") pending.set(key, task);
    return task;
  };
  apiFetch.takeSnapshotInvalidations = () => { const keys = [...invalidations]; invalidations.clear(); return keys; };
  return apiFetch;

  async function perform(path, options = {}) {
    const session = getSession();
    const identity = sessionIdentity(session);
    if (isSessionExpired(session)) {
      onSessionExpired();
      throw new Error("Session expired");
    }

    const { timeoutMs = defaultTimeoutMs, headers: optionHeaders, ...requestOptions } = options;
    const headers = {
      Accept: "application/json",
      Authorization: `Bearer ${session.token}`,
      ...(requestOptions.body ? { "Content-Type": "application/json" } : {}),
      ...(optionHeaders || {}),
    };
    return fetchWithTimeout(
      fetchFn,
      `${apiPrefix}${path}`,
      { ...requestOptions, headers },
      { timeoutMs, path, consume: async response => {
        if (!response.ok) {
          const error = await errorFromResponse(response, path);
          if (sessionIdentity(getSession()) !== identity) throw new DOMException("Session changed", "AbortError");
          if (response.status === 401) onAuthFailure?.(error);
          if (response.status === 403) onPermissionDenied?.(error);
          throw error;
        }
        if (response.status === 204) return null;
        const contentType = response.headers.get("content-type") || "";
        if (!contentType.includes("application/json")) {
          throw new ApiError(`${path} returned ${contentType || "non-JSON response"}`, {
            status: response.status, path, kind: API_FAILURE_KINDS.INVALID_RESPONSE,
          });
        }
        return response.json();
      } },
    );
  };
}

export async function fetchJsonPublic(apiPrefix, path, {
  fetchFn = globalThis.fetch?.bind(globalThis),
  timeoutMs = DEFAULT_TIMEOUT_MS,
} = {}) {
  return fetchWithTimeout(fetchFn, `${apiPrefix}${path}`, { headers: { Accept: "application/json" } }, {
    timeoutMs, path, consume: async response => {
      if (!response.ok) throw await errorFromResponse(response, path);
      const contentType = response.headers.get("content-type") || "";
      if (!contentType.includes("application/json")) {
        throw new ApiError(`${apiPrefix}${path} returned ${contentType || "non-JSON response"}`, {
          status: response.status, path, kind: API_FAILURE_KINDS.INVALID_RESPONSE,
        });
      }
      return response.json();
    },
  });
}

async function fetchWithTimeout(fetchFn, url, options, { timeoutMs, path, consume }) {
  if (typeof fetchFn !== "function") {
    throw new ApiError(`${path} is unavailable: fetch is not supported here`, {
      path,
      kind: API_FAILURE_KINDS.UNAVAILABLE,
    });
  }
  const guard = createTimeoutGuard(timeoutMs, options.signal);
  let responseStatus = 0;
  try {
    return await new Promise((resolve, reject) => {
      const aborted = () => reject(guard.signal.reason || new DOMException("Aborted", "AbortError"));
      if (guard.signal?.aborted) { aborted(); return; }
      guard.signal?.addEventListener("abort", aborted, { once: true });
      let fetchResult;
      try { fetchResult = fetchFn(url, { ...options, signal: guard.signal }); }
      catch (error) { reject(error); return; }
      Promise.resolve(fetchResult).then(response => {
        responseStatus = response.status || 0;
        return consume(response);
      }).then(resolve, reject).finally(() => guard.signal?.removeEventListener("abort", aborted));
    });
  } catch (error) {
    if (guard.timedOut()) {
      throw new ApiError(`${path} timed out after ${formatTimeout(timeoutMs)}`, {
        path,
        kind: API_FAILURE_KINDS.TIMEOUT,
        status: responseStatus,
        code: apiDiagnosticCode(API_FAILURE_KINDS.TIMEOUT),
        cause: error,
      });
    }
    if (options.signal?.aborted || error?.name === "AbortError" || error instanceof ApiError) throw error;
    if (responseStatus && error instanceof SyntaxError) {
      throw new ApiError(`${path} returned invalid JSON`, { path, status: responseStatus, kind: API_FAILURE_KINDS.INVALID_RESPONSE, code: apiDiagnosticCode(API_FAILURE_KINDS.INVALID_RESPONSE), cause: error });
    }
    throw new ApiError(`${path} could not reach the server: ${networkErrorMessage(error)}`, {
      path,
      kind: API_FAILURE_KINDS.NETWORK,
      status: responseStatus,
      code: apiDiagnosticCode(API_FAILURE_KINDS.NETWORK),
      cause: error,
    });
  } finally {
    guard.finish();
  }
}

function createTimeoutGuard(timeoutMs, externalSignal) {
  if (!(timeoutMs > 0)) {
    return { signal: externalSignal, finish: () => {}, timedOut: () => false };
  }
  const controller = new AbortController();
  let fired = false;
  // The timer is always cleared in `finish()` once the request settles, so it
  // never outlives the request (and must NOT be unref'ed: an unref'ed timer
  // can silently never fire in Node when it is the only pending work).
  const timer = setTimeout(() => {
    fired = true;
    controller.abort();
  }, timeoutMs);

  const onExternalAbort = () => controller.abort(externalSignal.reason);
  if (externalSignal) {
    if (externalSignal.aborted) onExternalAbort();
    else externalSignal.addEventListener("abort", onExternalAbort, { once: true });
  }
  return {
    signal: controller.signal,
    finish() {
      clearTimeout(timer);
      externalSignal?.removeEventListener?.("abort", onExternalAbort);
    },
    timedOut: () => fired,
  };
}

async function errorFromResponse(response, path) {
  const fallback = `API request failed: ${response.status}`;
  let raw = "";
  try {
    raw = await response.text();
  } catch {
    // An unreadable body still produces the status-based fallback below.
  }
  const body = parseErrorBody(raw, fallback);
  return new ApiError(body.message, {
    status: response.status,
    path,
    kind: apiFailureKindForStatus(response.status),
    serverCode: body.serverCode,
    serverDetails: body.serverDetails,
  });
}

export function classifyApiFailure(error) {
  if (error instanceof ApiError) {
    return {
      kind: error.kind,
      status: error.status,
      path: error.path,
      code: error.code,
      message: error.message,
      ...(error.serverCode ? { serverCode: error.serverCode } : {}),
      ...(Object.keys(error.serverDetails || {}).length
        ? { serverDetails: error.serverDetails }
        : {}),
    };
  }
  const status = Number(error?.status) || 0;
  const kind = error?.name === "AbortError"
    ? API_FAILURE_KINDS.ABORTED
    : status
      ? apiFailureKindForStatus(status)
      : error instanceof TypeError
        ? API_FAILURE_KINDS.NETWORK
        : API_FAILURE_KINDS.UNKNOWN;
  return {
    kind,
    status,
    path: error?.path || "",
    code: apiDiagnosticCode(kind, status),
    message: error?.message || "request failed",
  };
}

function apiFailureKindForStatus(status) {
  if (status === 401) return API_FAILURE_KINDS.UNAUTHENTICATED;
  if (status === 403) return API_FAILURE_KINDS.FORBIDDEN;
  if (status === 404) return API_FAILURE_KINDS.NOT_FOUND;
  if (status >= 500) return API_FAILURE_KINDS.SERVER_ERROR;
  if (status >= 400) return API_FAILURE_KINDS.CLIENT_ERROR;
  return API_FAILURE_KINDS.UNKNOWN;
}

function apiDiagnosticCode(kind, status = 0) {
  if (status) return `SPL-CONSOLE-API-${status}`;
  const suffix = {
    [API_FAILURE_KINDS.TIMEOUT]: "TIMEOUT",
    [API_FAILURE_KINDS.NETWORK]: "NETWORK",
    [API_FAILURE_KINDS.ABORTED]: "ABORTED",
    [API_FAILURE_KINDS.INVALID_RESPONSE]: "INVALID-RESPONSE",
    [API_FAILURE_KINDS.UNAVAILABLE]: "UNAVAILABLE",
  }[kind] || "UNKNOWN";
  return `SPL-CONSOLE-API-${suffix}`;
}

function parseErrorBody(rawText, fallback) {
  const text = (rawText || "").trim();
  if (!text) {
    return { message: fallback, serverCode: "", serverDetails: {} };
  }
  if (text.startsWith("{") || text.startsWith("[")) {
    try {
      const parsed = JSON.parse(text);
      const message = typeof parsed?.error === "string" ? parsed.error.trim() : "";
      const serverCode = typeof parsed?.code === "string" ? parsed.code.trim() : "";
      if (message) {
        return {
          message,
          serverCode,
          serverDetails: safeServerErrorDetails(parsed),
        };
      }
    } catch {
      // Not JSON after all — fall through to the raw text.
    }
  }
  return { message: text, serverCode: "", serverDetails: {} };
}

function safeServerErrorDetails(payload) {
  if (!payload || typeof payload !== "object" || Array.isArray(payload)) return {};
  const nested = payload.details && typeof payload.details === "object" && !Array.isArray(payload.details)
    ? payload.details
    : {};
  const safeFields = [
    "actual_revision",
    "allowed_roles",
    "blocker_ids",
    "catalog_revision",
    "current_revision",
    "current_state",
    "current",
    "entitlement",
    "entitlement_revision",
    "existing_request_id",
    "existing_scopes",
    "expected_revision",
    "expires_at",
    "event_id",
    "grant_id",
    "member_id",
    "operation",
    "owner_transfer_supported",
    "request_id",
    "recovery_action",
    "resource_id",
    "resource_type",
    "scope_fingerprint",
    "scopes",
    "state_revision",
    "status",
    "team_id",
    "user_ref",
    "limit",
  ];
  const safe = Object.fromEntries(
    safeFields.flatMap((field) => {
      const value = Object.hasOwn(nested, field) ? nested[field] : payload[field];
      if (["string", "number", "boolean"].includes(typeof value) || value === null) {
        return [[field, value]];
      }
      if (
        Array.isArray(value)
        && value.every((item) => ["string", "number", "boolean"].includes(typeof item))
      ) {
        return [[field, Object.freeze([...value])]];
      }
      return [];
    }),
  );
  const blockers = Array.isArray(payload.blockers) ? payload.blockers : nested.blockers;
  if (Array.isArray(blockers)) {
    safe.blockers = Object.freeze(blockers.slice(0, 100).flatMap((item) => {
      if (!item || typeof item !== "object" || Array.isArray(item)) return [];
      const allowed = Object.fromEntries(
        ["path", "code", "identity", "reason", "remediation"].flatMap((field) => (
          typeof item[field] === "string" ? [[field, item[field].slice(0, 2_000)]] : []
        )),
      );
      return Object.keys(allowed).length ? [Object.freeze(allowed)] : [];
    }));
  }
  return Object.freeze(safe);
}

function formatTimeout(timeoutMs) {
  return timeoutMs >= 1000 ? `${Math.round(timeoutMs / 1000)}s` : `${timeoutMs}ms`;
}

function networkErrorMessage(error) {
  const message = String(error?.message || "").trim();
  return message && message.toLowerCase() !== "failed to fetch"
    ? message
    : "network request failed";
}

function sessionIdentity(session) {
  return JSON.stringify([
    session?.token, session?.userId, session?.ownerId,
    session?.team, session?.role, session?.scopes,
  ]);
}
