import { classifyApiFailure } from "./client.js";
import { collectionRequestPath } from "../domain/collectionPage.js";
import {
  billingAccountQueryPath,
  resolveBillingAccountSelection,
} from "../domain/commercial.js";

export const CONSOLE_SNAPSHOT_REQUESTS = {
  overview: "/console/overview",
  whoami: "/whoami",
  users: "/users",
  providers: "/auth/providers",
  commercialCatalog: "/commercial/catalog",
  teamInvites: "/team-invites",
  librariesLifecycle: "/libraries?include_accessible=1&include_archived=1",
  machinesLifecycle: "/machines?include_disabled=1",
  version: "/version",
};

export const CONSOLE_RUN_REQUESTS = {
  runs: collectionRequestPath("/runs", { limit: 50 }),
};

export const CONSOLE_ACTIVITY_REQUESTS = {
  activity: collectionRequestPath("/activity", {
    limit: 50,
    itemContract: "activity_feed/v1",
  }),
};

export const CONSOLE_SESSION_REQUESTS = {
  sessions: "/auth/sessions",
};

export const BILLING_ACCOUNT_REQUEST = "/billing/accounts";
export const ACCOUNT_SCOPED_COMMERCIAL_REQUESTS = Object.freeze({
  billingSummary: "/billing/summary",
  commercialAccessGrant: "/commercial/early-access-grants/current",
});

export const SNAPSHOT_TTLS_MS = {
  whoami: 5 * 60 * 1000,
  users: 5 * 60 * 1000,
  providers: 15 * 60 * 1000,
  commercialCatalog: 60 * 1000,
  teamInvites: 60 * 1000,
};

export async function fetchServerSnapshot(
  apiFetch,
  cleanError,
  {
    signal,
    concurrency = 4,
    scope = "full",
    cache = new Map(),
    now = Date.now(),
    forceStatic = false,
    activeBillingAccountId = "",
    onProgress,
  } = {},
) {
  const requestMap = {
    runs: CONSOLE_RUN_REQUESTS,
    activity: CONSOLE_ACTIVITY_REQUESTS,
    sessions: CONSOLE_SESSION_REQUESTS,
  }[scope] || CONSOLE_SNAPSHOT_REQUESTS;
  const requests = Object.entries(requestMap);
  const entries = [];
  const progress = {};
  const checkedAt = isoAt(now);
  let billingAccountSelection = null;

  const billingTask = (async () => {
  if (scope === "full") {
    let discovery;
    try {
      const value = await apiFetch(BILLING_ACCOUNT_REQUEST, { signal });
      discovery = {
        ok: true,
        value,
        cached: false,
        checkedAt,
        refreshedAt: checkedAt,
        path: BILLING_ACCOUNT_REQUEST,
      };
      billingAccountSelection = resolveBillingAccountSelection(
        value,
        activeBillingAccountId,
      );
    } catch (error) {
      if (signal?.aborted || error?.name === "AbortError") throw error;
      discovery = {
        ok: false,
        error: cleanError(error),
        failure: classifyApiFailure(error),
        checkedAt,
        refreshedAt: null,
        path: BILLING_ACCOUNT_REQUEST,
      };
    }
    entries.push(["billingAccounts", discovery]);

    const selectedId = billingAccountSelection?.selectedId || "";
    for (const [key, basePath] of Object.entries(ACCOUNT_SCOPED_COMMERCIAL_REQUESTS)) {
      if (selectedId) {
        const path = billingAccountQueryPath(basePath, selectedId);
        try {
          const value = await apiFetch(path, { signal });
          if (signal?.aborted) throw signal.reason || abortError();
          entries.push([key, {ok:true, value, cached:false, checkedAt, refreshedAt:checkedAt, path:publicEndpointPath(path)}]);
        } catch (error) {
          if (signal?.aborted || error?.name === "AbortError") throw error;
          entries.push([key, {ok:false, error:cleanError(error), failure:classifyApiFailure(error), checkedAt, refreshedAt:null, path:publicEndpointPath(path)}]);
        }
      } else {
        entries.push([key, {
          ok: null,
          value: null,
          cached: false,
          skipped: true,
          checkedAt,
          refreshedAt: null,
          path: basePath,
        }]);
      }
    }
  }

  })();
  const requestEntries = new Array(requests.length);
  let nextIndex = 0;

  async function worker() {
    while (nextIndex < requests.length) {
      if (signal?.aborted) throw signal.reason || abortError();
      const index = nextIndex;
      nextIndex += 1;
      const [key, path] = requests[index];
      const ttlMs = scope === "full" ? SNAPSHOT_TTLS_MS[key] || 0 : 0;
      const cached = !forceStatic && ttlMs > 0 ? cache.get(key) : null;
      if (cached && cached.expiresAt > now) {
        requestEntries[index] = [
          key,
          {
            ok: true,
            value: cached.value,
            cached: true,
            checkedAt,
            refreshedAt: cached.refreshedAt || null,
            path: publicEndpointPath(path),
          },
        ];
        continue;
      }
      try {
        const value = await apiFetch(path, { signal });
        if (signal?.aborted) throw signal.reason || abortError();
        if (key === "overview" || key === "version") {
          progress[key] = value;
          if (progress.overview && progress.version) onProgress?.({ scope, ...progress, endpointStatus: { overview: { ok:true, cached:false, checkedAt, refreshedAt:checkedAt } } });
        }
        requestEntries[index] = [
          key,
          {
            ok: true,
            value,
            cached: false,
            checkedAt,
            refreshedAt: checkedAt,
            path: publicEndpointPath(path),
          },
        ];
        if (ttlMs > 0) {
          cache.set(key, {
            value,
            expiresAt: now + ttlMs,
            refreshedAt: checkedAt,
          });
        }
      } catch (error) {
        if (signal?.aborted || error?.name === "AbortError") throw error;
        requestEntries[index] = [
          key,
          {
            ok: false,
            error: cleanError(error),
            failure: classifyApiFailure(error),
            checkedAt,
            refreshedAt: null,
            path: publicEndpointPath(path),
          },
        ];
      }
    }
  }

  const workerCount = Math.max(1, Math.min(Number(concurrency) || 1, requests.length));
  await Promise.all([billingTask, ...Array.from({ length: workerCount }, () => worker())]);
  entries.push(...requestEntries);
  const snapshot = {
    checkedAt,
    endpointStatus: {},
    refreshedAt: null,
    scope,
    ...(billingAccountSelection
      ? {
          selectedBillingAccountId: billingAccountSelection.selectedId,
          billingAccountSelectionReason: billingAccountSelection.reason,
        }
      : {}),
  };
  entries.forEach(([key, result]) => {
    snapshot.endpointStatus[key] = {
      ok: result.ok,
      path: result.path,
      error: result.error || "",
      cached: Boolean(result.cached),
      checkedAt: result.checkedAt,
      refreshedAt: result.refreshedAt,
      skipped: Boolean(result.skipped),
      ...(result.failure
        ? {
            kind: result.failure.kind,
            status: result.failure.status,
            code: result.failure.code,
          }
        : {}),
    };
    if (result.ok) snapshot[key] = result.value;
  });
  snapshot.allFailed = !entries.some(([, result]) => result.ok && !result.skipped);
  snapshot.hasFreshSuccess = entries.some(
    ([, result]) => result.ok && !result.cached && !result.skipped,
  );
  snapshot.refreshedAt = latestIso(
    entries
      .filter(([, result]) => result.ok && !result.cached && !result.skipped)
      .map(([, result]) => result.refreshedAt),
  );
  return snapshot;
}

function publicEndpointPath(path) {
  return String(path || "").split("?", 1)[0];
}

function abortError() {
  if (typeof DOMException === "function") return new DOMException("Aborted", "AbortError");
  const error = new Error("Aborted");
  error.name = "AbortError";
  return error;
}

function isoAt(value) {
  const timestamp = Number(value);
  return Number.isFinite(timestamp)
    ? new Date(timestamp).toISOString()
    : new Date().toISOString();
}

function latestIso(values) {
  const timestamps = values
    .map((value) => Date.parse(value || ""))
    .filter(Number.isFinite);
  return timestamps.length ? new Date(Math.max(...timestamps)).toISOString() : null;
}
