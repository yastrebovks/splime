import { CONSOLE_SNAPSHOT_REQUESTS } from "../api/snapshot.js";
import { ensureArray, resolveConsoleNow } from "../utils.js";

/**
 * Runtime enums are frozen because this project ships plain JavaScript rather
 * than a TypeScript build. The JSDoc unions make the contract visible to
 * editors while the exported values make it testable at runtime.
 */
export const TRUTH_STATES = Object.freeze({
  source: Object.freeze(["live", "preview", "cached", "unavailable"]),
  freshness: Object.freeze(["current", "stale", "unknown"]),
  completeness: Object.freeze(["complete", "partial", "unknown"]),
  connection: Object.freeze(["heartbeat_current", "offline", "unknown"]),
  execution: Object.freeze(["can_queue", "blocked", "unverified"]),
});

export const CONSOLE_TRUTH_ENDPOINTS = Object.freeze(
  Object.keys(CONSOLE_SNAPSHOT_REQUESTS),
);

export const OVERVIEW_COLLECTION_KEYS = Object.freeze([
  "teams",
  "libraries",
  "machines",
  "objects",
  "remote_runs",
  "machine_runs",
  "runs",
  "tokens",
  "grants",
  "requests",
  "activity",
  "notices",
  "operational_settings",
]);

export const REMOTE_RUN_STATES = Object.freeze([
  "queued",
  "assigned",
  "fetching_object",
  "preparing",
  "running",
  "succeeded",
  "failed",
  "cancelled",
  "stale",
]);

export const LOCAL_RUN_STATES = Object.freeze([
  "queued",
  "starting",
  "preparing_environment",
  "running",
  "succeeded",
  "failed",
]);

export const ACTIVE_RUN_STATES = Object.freeze([
  "queued",
  "assigned",
  "fetching_object",
  "preparing",
  "starting",
  "preparing_environment",
  "running",
  // Readable for compatibility with older server projections.
  "claiming",
]);

const REMOTE_TERMINAL_STATES = new Set([
  "succeeded",
  "failed",
  "cancelled",
  "stale",
]);
const LOCAL_TERMINAL_STATES = new Set(["succeeded", "failed"]);

/**
 * @typedef {"live"|"preview"|"cached"|"unavailable"} TruthSource
 * @typedef {"current"|"stale"|"unknown"} TruthFreshness
 * @typedef {"complete"|"partial"|"unknown"} TruthCompleteness
 * @typedef {"heartbeat_current"|"offline"|"unknown"} TruthConnection
 * @typedef {"can_queue"|"blocked"|"unverified"} TruthExecution
 * @typedef {{code: string, explanation: string}} TruthReason
 * @typedef {{
 *   state: string,
 *   label: string,
 *   tone: "success"|"warning"|"danger"|"info",
 *   reason: TruthReason,
 * }} TruthAxis
 */

/**
 * Derive the Console-wide evidence model. This is deliberately not an
 * aggregate health score: every axis retains its own scope and reason.
 */
export function deriveConsoleTruth(state, { now = resolveConsoleNow(state) } = {}) {
  const endpointStatus = fullSnapshotEndpointStatus(state);
  const observation = fullSnapshotObservation(state, endpointStatus);
  const coverage = deriveCoverage(state, endpointStatus);
  const source = deriveSource(state, endpointStatus, observation);
  const freshness = deriveFreshness(source, observation, coverage, now);
  const completeness = deriveCompleteness(state, source, coverage);
  const partial = {
    contractVersion: 1,
    scope: "console_snapshot",
    source,
    freshness,
    completeness,
    coverage,
    times: {
      checkedAt: observation.checkedAt,
      refreshedAt: observation.refreshedAt,
      sourceGeneratedAt: observation.sourceGeneratedAt,
    },
  };
  const connection = deriveWorkspaceConnection(state, partial);
  const execution = deriveExecutionTruth({
    state,
    consoleTruth: { ...partial, connection },
  });
  return {
    ...partial,
    connection,
    execution,
  };
}

/**
 * A Worker connection is proven only by a current, live overview projection.
 * The raw Machine lifecycle status is retained separately for callers.
 */
export function deriveWorkerTruth(machine, consoleTruth) {
  const rawStatus = normalizedRawStatus(machine?.status);
  const projectedConnection = (
    machine?.connection
    && typeof machine.connection === "object"
    && !Array.isArray(machine.connection)
  )
    ? machine.connection
    : null;
  const checkedAt = consoleTruth?.freshness?.checkedAt
    || consoleTruth?.times?.checkedAt
    || null;
  const refreshedAt = validIso(
    projectedConnection?.lastHeartbeatAt
    || projectedConnection?.last_heartbeat_at
    || machine?.lastSeen,
  ) || null;
  const evidenceCurrent = (
    consoleTruth?.source?.state === "live"
    && consoleTruth?.freshness?.state === "current"
    && consoleTruth?.coverage?.overviewOk === true
    && consoleTruth?.coverage?.overviewCollectionsComplete === true
  );

  if (!machine) {
    return connectionAxis("unknown", "SPL-TRUTH-CONNECTION-NOT-OBSERVED", "No Worker record was observed in the current Console snapshot.", {
      checkedAt,
      refreshedAt,
      resourceStatus: "unknown",
    });
  }
  if (!evidenceCurrent) {
    return connectionAxis("unknown", "SPL-TRUTH-CONNECTION-EVIDENCE-NOT-CURRENT", "Worker connection needs a current live overview response; cached, preview, partial-overview, or unavailable data cannot prove it.", {
      checkedAt,
      refreshedAt,
      resourceStatus: rawStatus,
    });
  }
  if (projectedConnection?.present === true) {
    if (projectedConnection.valid !== true) {
      return connectionAxis("unknown", "SPL-TRUTH-CONNECTION-PROJECTION-INVALID", "The server returned a Worker connection projection, but it was malformed or contradictory and cannot prove connectivity.", {
        checkedAt,
        refreshedAt,
        resourceStatus: rawStatus,
      });
    }
    if (projectedConnection.state === "heartbeat_current") {
      return connectionAxis("heartbeat_current", "SPL-TRUTH-CONNECTION-HEARTBEAT-CURRENT", "The server connection projection reports an unexpired Worker heartbeat lease for this current overview.", {
        checkedAt,
        refreshedAt,
        resourceStatus: rawStatus,
      });
    }
    if (projectedConnection.state === "offline") {
      return connectionAxis("offline", "SPL-TRUTH-CONNECTION-OFFLINE", "This Worker has stopped sending heartbeats. Start its daemon to accept queued Runs.", {
        checkedAt,
        refreshedAt,
        resourceStatus: rawStatus,
      });
    }
    return connectionAxis("unknown", "SPL-TRUTH-CONNECTION-PROJECTION-UNKNOWN", "The current server overview contains a connection projection, but it does not prove a current heartbeat or an authoritative offline state.", {
      checkedAt,
      refreshedAt,
      resourceStatus: rawStatus,
    });
  }
  if (rawStatus === "online") {
    return connectionAxis("heartbeat_current", "SPL-TRUTH-CONNECTION-HEARTBEAT-CURRENT", "This server did not return the additive connection projection; its legacy current overview status reports an unexpired Worker heartbeat lease.", {
      checkedAt,
      refreshedAt,
      resourceStatus: rawStatus,
    });
  }
  if (rawStatus === "offline") {
    return connectionAxis("offline", "SPL-TRUTH-CONNECTION-OFFLINE", "This server did not return the additive connection projection; its legacy current overview status reports no current Worker heartbeat lease.", {
      checkedAt,
      refreshedAt,
      resourceStatus: rawStatus,
    });
  }
  return connectionAxis("unknown", "SPL-TRUTH-CONNECTION-STATUS-UNSUPPORTED", `The Worker resource status "${rawStatus}" is not heartbeat evidence.`, {
    checkedAt,
    refreshedAt,
    resourceStatus: rawStatus,
  });
}

/**
 * Queue truth is scoped to one concrete request. Presence, heartbeat, or a
 * valid browser session never prove compatibility or future execution.
 */
export function deriveExecutionTruth({
  state,
  consoleTruth,
  object,
  machine,
  acceptedRun,
  failure,
  preflight,
  preflightFailure,
  requireSelection = false,
} = {}) {
  if (acceptedRun && isServerRemoteRun(acceptedRun) && !isPreviewState(state, consoleTruth)) {
    return executionAxis(
      "can_queue",
      "SPL-TRUTH-EXECUTION-QUEUE-ACCEPTED",
      "The server accepted this specific remote Run request. Start, compatibility, capacity, and completion remain unproven.",
      { observedRunId: acceptedRun.id || null },
    );
  }

  const authoritativeFailure = executionFailure(failure);
  if (authoritativeFailure) {
    return executionAxis(
      "blocked",
      "SPL-TRUTH-EXECUTION-AUTHORITATIVE-REJECTION",
      authoritativeFailure,
      {
        status: Number(failure?.status) || null,
        failureCode: failure?.code || null,
      },
    );
  }

  if (isPreviewState(state, consoleTruth)) {
    return executionAxis(
      "blocked",
      "SPL-TRUTH-EXECUTION-PREVIEW-NO-SERVER",
      "Preview mode has no server session, so it cannot submit a remote Run.",
    );
  }
  if (!state?.session?.token) {
    return executionAxis(
      "blocked",
      "SPL-TRUTH-EXECUTION-NO-SESSION",
      "A server session is required before a remote Run can be submitted.",
    );
  }
  if (requireSelection && !object) {
    return executionAxis(
      "blocked",
      "SPL-TRUTH-EXECUTION-OBJECT-NOT-SELECTED",
      "Select a published object before submitting a remote Run.",
    );
  }
  if (requireSelection && !machine) {
    return executionAxis(
      "blocked",
      "SPL-TRUTH-EXECUTION-WORKER-NOT-SELECTED",
      "Select a registered Worker before submitting a remote Run.",
    );
  }
  if (
    machine?.lifecycle?.authoritative === true
    && machine.lifecycle.state === "disabled"
  ) {
    return executionAxis(
      "blocked",
      "SPL-TRUTH-EXECUTION-WORKER-DISABLED",
      "The selected Worker is durably disabled. New claims are blocked and queued Runs remain held without automatic retargeting.",
      {
        lifecycleRevision: machine.lifecycle.revision ?? null,
        checkedAt: machine.lifecycle.changedAt || null,
      },
    );
  }

  if (preflightFailure?.provenBlocker) {
    return executionAxis(
      "blocked",
      preflightFailure.reasonCode || "SPL-TRUTH-EXECUTION-PREFLIGHT-BLOCKED",
      preflightFailure.message || "The server proved that this Run request cannot be queued.",
      {
        checkedAt: null,
        status: Number(preflightFailure.status) || null,
        failureCode: preflightFailure.serverCode || preflightFailure.code || null,
      },
    );
  }

  if (preflight?.valid && preflight.provenBlocker) {
    const blocker = preflight.checks?.find((check) => check.state === "blocker");
    return executionAxis(
      "blocked",
      blocker?.reasonCode
        || blocker?.code
        || "SPL-TRUTH-EXECUTION-PREFLIGHT-BLOCKED",
      blocker?.explanation
        || "The current server preflight proved that this Run request cannot be queued.",
      {
        checkedAt: preflight.checkedAt || null,
        preflightContract: preflight.contract || null,
      },
    );
  }

  if (preflight?.valid && preflight.canQueue === true) {
    return executionAxis(
      "unverified",
      "SPL-TRUTH-EXECUTION-PREFLIGHT-NO-PROVEN-BLOCKER",
      "Preflight found no proven queue blocker for this exact request at the check time. It reserved nothing; only the queue response can prove acceptance.",
      {
        checkedAt: preflight.checkedAt || null,
        preflightContract: preflight.contract || null,
        pointInTime: preflight.pointInTime === true,
        reservation: preflight.reservation === true,
      },
    );
  }

  if (preflightFailure || (preflight && preflight.valid === false)) {
    return executionAxis(
      "unverified",
      preflightFailure?.reasonCode || "SPL-TRUTH-EXECUTION-PREFLIGHT-INVALID",
      preflightFailure?.message
        || "The preflight response could not be verified. The existing queue endpoint remains authoritative when submitted.",
      {
        checkedAt: preflight?.checkedAt || null,
        failureCode: preflightFailure?.serverCode || preflightFailure?.code || null,
      },
    );
  }

  const overviewCanProveAbsence = (
    consoleTruth?.source?.state === "live"
    && consoleTruth?.freshness?.state === "current"
    && consoleTruth?.coverage?.overviewOk === true
    && consoleTruth?.coverage?.overviewCollectionsComplete === true
  );
  if (!requireSelection && overviewCanProveAbsence && !ensureArray(state?.data?.objects).length) {
    return executionAxis(
      "blocked",
      "SPL-TRUTH-EXECUTION-NO-PUBLISHED-OBJECT",
      "The current overview contains no published object to submit.",
    );
  }
  if (!requireSelection && overviewCanProveAbsence && !ensureArray(state?.data?.machines).length) {
    return executionAxis(
      "blocked",
      "SPL-TRUTH-EXECUTION-NO-REGISTERED-WORKER",
      "The current overview contains no registered Worker target.",
    );
  }

  return executionAxis(
    "unverified",
    "SPL-TRUTH-EXECUTION-SERVER-CHECKS-ON-SUBMIT",
    "Authorization, routing, and queue policy are checked on submit; compatibility, capacity, and immediate start are not preflighted.",
  );
}

/**
 * Keep the Run lifecycle, target connection, and snapshot freshness separate.
 */
export function deriveRunTruth(run, { consoleTruth, machine } = {}) {
  const kind = run?.kind === "local" || run?.run_type === "local" ? "local" : "remote";
  const rawState = normalizedRawStatus(run?.status);
  const vocabulary = kind === "local" ? LOCAL_RUN_STATES : REMOTE_RUN_STATES;
  const known = vocabulary.includes(rawState);
  const terminal = known
    ? (kind === "local" ? LOCAL_TERMINAL_STATES : REMOTE_TERMINAL_STATES).has(rawState)
    : null;
  const runAxis = {
    state: known ? rawState : "unknown",
    label: known ? humanize(rawState) : "Unknown",
    tone: runTone(rawState, terminal),
    terminal,
    kind,
    reason: known
      ? reason("SPL-TRUTH-RUN-STATE-OBSERVED", `The server or daemon reported Run state "${rawState}" for this Run.`)
      : reason("SPL-TRUTH-RUN-STATE-UNKNOWN", "No supported Run lifecycle state was observed."),
  };
  return {
    run: runAxis,
    source: consoleTruth?.source || unavailableSource(),
    freshness: consoleTruth?.freshness || unknownFreshness(),
    connection: deriveWorkerTruth(machine, consoleTruth),
    execution: deriveExecutionTruth({
      state: { session: { token: "observed-run" } },
      consoleTruth,
      acceptedRun: kind === "remote" ? run : null,
    }),
  };
}

export function truthTone(state) {
  if (["live", "current", "complete", "heartbeat_current", "can_queue"].includes(state)) {
    return "success";
  }
  if (["preview", "cached", "stale", "partial", "offline"].includes(state)) {
    return "warning";
  }
  if (["unavailable", "blocked"].includes(state)) return "danger";
  return "info";
}

function deriveSource(state, endpointStatus, observation) {
  if (isPreviewState(state)) {
    return axis(
      "preview",
      "Preview sample",
      "SPL-TRUTH-SOURCE-PREVIEW",
      "This view uses the versioned preview fixture, not server observations.",
    );
  }
  const overview = endpointStatus.overview;
  if (overview?.ok === true && overview.cached !== true) {
    return axis(
      "live",
      "Live",
      "SPL-TRUTH-SOURCE-LIVE",
      "The operational overview returned successfully during the latest Console check.",
    );
  }
  if (
    observation.refreshedAt
    || state?.dataSource === "stale"
    || (state?.dataSource === "server-pending" && state?.data?.overview)
  ) {
    return axis(
      "cached",
      "Cached",
      "SPL-TRUTH-SOURCE-CACHED",
      "The Console retained a previous server snapshot because no current overview was proven.",
    );
  }
  return unavailableSource();
}

function deriveFreshness(source, observation, coverage, now) {
  const base = {
    checkedAt: observation.checkedAt,
    refreshedAt: observation.refreshedAt,
    sourceGeneratedAt: observation.sourceGeneratedAt,
    ageMs: ageFrom(observation.refreshedAt, now),
  };
  if (source.state === "live" && observation.refreshedAt) {
    return {
      ...axis(
        "current",
        "Current",
        "SPL-TRUTH-FRESHNESS-CURRENT",
        "The latest operational overview check succeeded; its observation time is shown.",
      ),
      ...base,
    };
  }
  if (source.state === "cached" && observation.refreshedAt) {
    return {
      ...axis(
        "stale",
        "Stale",
        "SPL-TRUTH-FRESHNESS-STALE",
        "A prior server snapshot is retained after the latest overview could not be proven.",
      ),
      ...base,
    };
  }
  if (
    source.state === "preview"
    && observation.refreshedAt
    && coverage.cached.length > 0
  ) {
    return {
      ...axis(
        "stale",
        "Stale sample",
        "SPL-TRUTH-FRESHNESS-PREVIEW-STALE",
        "This preview scenario intentionally models retained endpoint evidence with an older sample refresh time; it is not a live server observation.",
      ),
      ...base,
    };
  }
  return {
    ...unknownFreshness(),
    ...base,
  };
}

function deriveCompleteness(state, source, coverage) {
  if (source.state === "preview") {
    if (coverage.failed.length > 0) {
      const restricted = coverage.forbidden.length
        ? ` Permission is denied in the sample for: ${coverage.forbidden.join(", ")}.`
        : "";
      return {
        ...axis(
          "partial",
          "Partial sample",
          "SPL-TRUTH-COMPLETENESS-PREVIEW-PARTIAL",
          `This preview scenario intentionally models failed or unavailable endpoint evidence.${restricted}`.trim(),
        ),
        coverage,
      };
    }
    return {
      ...axis(
        "complete",
        "Complete sample",
        "SPL-TRUTH-COMPLETENESS-PREVIEW",
        "The versioned preview fixture covers every current Console route; it is sample coverage, not server completeness.",
      ),
      coverage,
    };
  }
  if (!coverage.observed.length) {
    return {
      ...axis(
        "unknown",
        "Unknown coverage",
        "SPL-TRUTH-COMPLETENESS-NOT-OBSERVED",
        "No endpoint coverage record is available for this snapshot.",
      ),
      coverage,
    };
  }
  if (
    coverage.ok.length === coverage.expected.length
    && coverage.missing.length === 0
    && coverage.failed.length === 0
    && coverage.overviewCollectionsComplete
  ) {
    return {
      ...axis(
        "complete",
        "Complete",
        "SPL-TRUTH-COMPLETENESS-COMPLETE",
        "Every required Console endpoint and overview collection was covered by the latest check.",
      ),
      coverage,
    };
  }
  if (coverage.ok.length > 0) {
    const restricted = coverage.forbidden.length
      ? ` Permission was denied for: ${coverage.forbidden.join(", ")}.`
      : "";
    const missingCollections = coverage.missingOverviewCollections.length
      ? ` Missing overview collections: ${coverage.missingOverviewCollections.join(", ")}.`
      : "";
    return {
      ...axis(
        "partial",
        "Partial",
        "SPL-TRUTH-COMPLETENESS-PARTIAL",
        `Some required Console evidence is missing or failed.${restricted}${missingCollections}`.trim(),
      ),
      coverage,
    };
  }
  const permissionExplanation = coverage.forbidden.length
    ? "The latest check was permission-restricted and returned no usable required endpoint coverage."
    : "The latest check returned no usable required endpoint coverage.";
  return {
    ...axis(
      "unknown",
      "Unknown coverage",
      coverage.forbidden.length
        ? "SPL-TRUTH-COMPLETENESS-PERMISSION-RESTRICTED"
        : "SPL-TRUTH-COMPLETENESS-NO-USABLE-COVERAGE",
      permissionExplanation,
    ),
    coverage,
  };
}

function deriveCoverage(state, endpointStatus) {
  const expected = [...CONSOLE_TRUTH_ENDPOINTS];
  const observed = expected.filter((key) => endpointStatus[key]);
  const ok = expected.filter((key) => endpointStatus[key]?.ok === true);
  const cached = ok.filter((key) => endpointStatus[key]?.cached === true);
  const failed = expected.filter((key) => endpointStatus[key]?.ok === false);
  const missing = expected.filter((key) => !endpointStatus[key]);
  const forbidden = failed.filter((key) => (
    endpointStatus[key]?.status === 403
    || endpointStatus[key]?.kind === "forbidden"
  ));
  const overview = state?.data?.overview;
  const collections = overview?.collections;
  const overviewOk = endpointStatus.overview?.ok === true
    && endpointStatus.overview?.cached !== true;
  const missingOverviewCollections = overviewOk
    ? OVERVIEW_COLLECTION_KEYS.filter((key) => !Object.prototype.hasOwnProperty.call(collections || {}, key))
    : [...OVERVIEW_COLLECTION_KEYS];
  const overviewCollectionsComplete = overviewOk
    && isRecord(collections)
    && missingOverviewCollections.length === 0;
  return {
    scope: "console_snapshot",
    expected,
    observed,
    ok,
    cached,
    failed,
    missing,
    forbidden,
    overviewOk,
    overviewCollectionsComplete,
    missingOverviewCollections,
    endpoints: expected.map((key) => ({
      key,
      path: CONSOLE_SNAPSHOT_REQUESTS[key],
      ok: endpointStatus[key]?.ok ?? null,
      cached: endpointStatus[key]?.cached === true,
      kind: endpointStatus[key]?.kind || null,
      status: Number(endpointStatus[key]?.status) || null,
      code: endpointStatus[key]?.code || null,
      checkedAt: validIso(endpointStatus[key]?.checkedAt),
      refreshedAt: validIso(endpointStatus[key]?.refreshedAt),
    })),
  };
}

function deriveWorkspaceConnection(state, consoleTruth) {
  const workers = ensureArray(state?.data?.machines);
  if (!workers.length) {
    return connectionAxis(
      "unknown",
      "SPL-TRUTH-CONNECTION-NO-WORKER",
      "No Worker record is available for a connection observation.",
      {
        checkedAt: consoleTruth?.freshness?.checkedAt || null,
        refreshedAt: null,
        counts: { heartbeatCurrent: 0, offline: 0, unknown: 0, total: 0 },
      },
    );
  }
  const observations = workers.map((worker) => deriveWorkerTruth(worker, consoleTruth));
  const counts = {
    heartbeatCurrent: observations.filter((item) => item.state === "heartbeat_current").length,
    offline: observations.filter((item) => item.state === "offline").length,
    unknown: observations.filter((item) => item.state === "unknown").length,
    total: observations.length,
  };
  if (counts.heartbeatCurrent > 0) {
    return connectionAxis(
      "heartbeat_current",
      "SPL-TRUTH-CONNECTION-WORKSPACE-CURRENT",
      `${counts.heartbeatCurrent} of ${counts.total} observed Workers had a current heartbeat lease; this does not prove execution readiness.`,
      {
        checkedAt: consoleTruth?.freshness?.checkedAt || null,
        refreshedAt: latestIso(workers.map((worker) => worker?.lastSeen)),
        counts,
      },
    );
  }
  if (counts.offline === counts.total) {
    return connectionAxis(
      "offline",
      "SPL-TRUTH-CONNECTION-WORKSPACE-OFFLINE",
      "Every Worker in the current overview lacked a current heartbeat lease.",
      {
        checkedAt: consoleTruth?.freshness?.checkedAt || null,
        refreshedAt: latestIso(workers.map((worker) => worker?.lastSeen)),
        counts,
      },
    );
  }
  return connectionAxis(
    "unknown",
    "SPL-TRUTH-CONNECTION-WORKSPACE-UNKNOWN",
    "Current heartbeat evidence is unavailable for one or more observed Workers.",
    {
      checkedAt: consoleTruth?.freshness?.checkedAt || null,
      refreshedAt: latestIso(workers.map((worker) => worker?.lastSeen)),
      counts,
    },
  );
}

function fullSnapshotEndpointStatus(state) {
  const scoped = state?.snapshotEvidence?.full?.endpointStatus;
  if (isRecord(scoped) && Object.keys(scoped).length) return scoped;
  const status = isRecord(state?.endpointStatus) ? state.endpointStatus : {};
  return Object.fromEntries(
    CONSOLE_TRUTH_ENDPOINTS
      .filter((key) => status[key])
      .map((key) => [key, status[key]]),
  );
}

function fullSnapshotObservation(state, endpointStatus) {
  const scoped = state?.snapshotEvidence?.full || {};
  const checkedAt = validIso(scoped.checkedAt)
    || latestIso(Object.values(endpointStatus).map((item) => item?.checkedAt))
    || validIso(state?.lastCheckedAt);
  const sourceGeneratedAt = validIso(state?.data?.overview?.generated_at)
    || validIso(state?.data?.overview?.generatedAt);
  const refreshedAt = validIso(scoped.refreshedAt)
    || validIso(endpointStatus.overview?.refreshedAt)
    || sourceGeneratedAt
    || validIso(state?.lastSyncAt);
  return { checkedAt, refreshedAt, sourceGeneratedAt };
}

function executionFailure(failure) {
  const status = Number(failure?.status) || 0;
  if (![400, 401, 403, 404, 409, 422].includes(status)) return "";
  const message = String(failure?.message || failure?.error || "").trim();
  return message
    ? `The server rejected this specific queue request (HTTP ${status}): ${message}`
    : `The server rejected this specific queue request (HTTP ${status}).`;
}

function isServerRemoteRun(run) {
  if (!run?.id) return false;
  return run.kind !== "local" && run.run_type !== "local";
}

function isPreviewState(state, consoleTruth) {
  return (
    consoleTruth?.source?.state === "preview"
    || state?.dataSource === "preview"
    || state?.session?.authType === "preview"
    || state?.session?.previewExplicit === true
  );
}

function axis(state, label, code, explanation, extras = {}) {
  return {
    state,
    label,
    tone: truthTone(state),
    reason: reason(code, explanation),
    ...extras,
  };
}

function connectionAxis(state, code, explanation, extras = {}) {
  return axis(
    state,
    {
      heartbeat_current: "Heartbeat current",
      offline: "Offline",
      unknown: "Connection unknown",
    }[state],
    code,
    explanation,
    extras,
  );
}

function executionAxis(state, code, explanation, extras = {}) {
  return axis(
    state,
    {
      can_queue: "Can queue",
      blocked: "Blocked",
      unverified: "Unverified",
    }[state],
    code,
    explanation,
    extras,
  );
}

function unavailableSource() {
  return axis(
    "unavailable",
    "Unavailable",
    "SPL-TRUTH-SOURCE-UNAVAILABLE",
    "No current or retained operational overview can be proven for this view.",
  );
}

function unknownFreshness() {
  return axis(
    "unknown",
    "Freshness unknown",
    "SPL-TRUTH-FRESHNESS-UNKNOWN",
    "No successful server refresh time is available for this snapshot.",
    {
      checkedAt: null,
      refreshedAt: null,
      sourceGeneratedAt: null,
      ageMs: null,
    },
  );
}

function reason(code, explanation) {
  return { code, explanation };
}

function normalizedRawStatus(value) {
  const status = String(value || "").trim().toLowerCase();
  return status || "unknown";
}

function runTone(state, terminal) {
  if (state === "succeeded") return "success";
  if (["failed", "cancelled", "stale"].includes(state)) return "danger";
  if (terminal === false) return "warning";
  return "info";
}

function humanize(value) {
  return String(value || "unknown").replaceAll("_", " ");
}

function validIso(value) {
  if (!value) return null;
  const timestamp = Date.parse(value);
  return Number.isFinite(timestamp) ? new Date(timestamp).toISOString() : null;
}

function latestIso(values) {
  const timestamps = ensureArray(values)
    .map((value) => Date.parse(value || ""))
    .filter(Number.isFinite);
  return timestamps.length ? new Date(Math.max(...timestamps)).toISOString() : null;
}

function ageFrom(value, now) {
  const timestamp = Date.parse(value || "");
  const observedNow = Number(now);
  if (!Number.isFinite(timestamp) || !Number.isFinite(observedNow)) return null;
  return Math.max(0, observedNow - timestamp);
}

function isRecord(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}
