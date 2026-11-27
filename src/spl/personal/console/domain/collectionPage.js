import { ensureArray } from "../utils.js";

export const CURSOR_PAGE_CONTRACT = "cursor_page/v1";
export const CURSOR_PAGE_SCHEMA_VERSION = 1;
export const DEFAULT_CURSOR_PAGE_LIMIT = 50;

export function emptyCollectionPage() {
  return {
    contract: "legacy_array",
    schemaVersion: null,
    limit: DEFAULT_CURSOR_PAGE_LIMIT,
    returnedCount: 0,
    hasMore: false,
    nextCursor: null,
    snapshotAt: null,
    total: { state: "unavailable", count: null },
    coverage: null,
    loadedPages: 0,
    loading: false,
    error: "",
    diagnosticCode: "",
    refreshedAt: null,
  };
}

export function normalizeCursorPageResponse(raw, {
  expectedItemContract = "",
} = {}) {
  if (Array.isArray(raw)) {
    const projectionRequired = Boolean(expectedItemContract);
    return {
      items: projectionRequired ? [] : raw,
      page: {
        ...emptyCollectionPage(),
        returnedCount: raw.length,
        loadedPages: 1,
        ...(projectionRequired
          ? {
              error: "The server did not return the required safe item projection.",
              diagnosticCode: "SPL-CONSOLE-COLLECTION-PROJECTION",
            }
          : {}),
      },
    };
  }

  if (!isRecord(raw) || !Array.isArray(raw.items)) {
    return {
      items: [],
      page: {
        ...emptyCollectionPage(),
        error: "The collection response was neither a legacy array nor a cursor page.",
        diagnosticCode: "SPL-CONSOLE-COLLECTION-INVALID-RESPONSE",
      },
    };
  }

  const page = isRecord(raw.page) ? raw.page : {};
  const contract = String(raw.contract || "");
  const schemaVersion = finiteInteger(raw.schema_version);
  const contractValid = contract === CURSOR_PAGE_CONTRACT
    && schemaVersion === CURSOR_PAGE_SCHEMA_VERSION;
  const observedItemContract = String(
    raw.activity_contract || raw.item_contract || "",
  );
  const itemContractValid = !expectedItemContract
    || observedItemContract === expectedItemContract;
  const total = normalizeTotal(page.total);
  const hasMore = page.has_more === true;
  const nextCursor = hasMore && typeof page.next_cursor === "string" && page.next_cursor
    ? page.next_cursor
    : null;
  const error = !contractValid
    ? "The server returned an unsupported cursor-page contract."
    : !itemContractValid
      ? "The server returned an unexpected item projection."
      : hasMore && !nextCursor
        ? "The server reported more records without an opaque next cursor."
        : "";

  return {
    items: error ? [] : raw.items,
    page: {
      contract: contractValid ? (
        contract
      ) : "invalid",
      schemaVersion: contractValid ? schemaVersion : null,
      limit: positiveInteger(page.limit) || DEFAULT_CURSOR_PAGE_LIMIT,
      returnedCount: nonNegativeInteger(page.returned_count) ?? raw.items.length,
      hasMore: Boolean(hasMore && nextCursor && !error),
      nextCursor: error ? null : nextCursor,
      snapshotAt: validIso(page.snapshot_at),
      total,
      coverage: normalizeCoverage(raw.coverage),
      loadedPages: 1,
      loading: false,
      error,
      diagnosticCode: error ? "SPL-CONSOLE-COLLECTION-CONTRACT" : "",
      refreshedAt: validIso(page.snapshot_at) || null,
    },
  };
}

export function mergeCollectionItems(previous, incoming, {
  append = false,
  preserveLoadedTail = false,
} = {}) {
  const prior = ensureArray(previous);
  const next = ensureArray(incoming);
  if (append) return dedupeById([...prior, ...next]);
  if (!preserveLoadedTail) return dedupeById(next);
  const incomingIds = new Set(next.map(itemIdentity).filter(Boolean));
  return dedupeById([
    ...next,
    ...prior.filter((item) => !incomingIds.has(itemIdentity(item))),
  ]);
}

export function mergeCollectionPage(previous, incoming, {
  append = false,
  preserveLoadedTail = false,
} = {}) {
  const base = { ...emptyCollectionPage(), ...(previous || {}) };
  const next = { ...emptyCollectionPage(), ...(incoming || {}) };
  if (append) {
    return {
      ...next,
      loadedPages: Math.max(1, Number(base.loadedPages) || 0) + 1,
      returnedCount: (Number(base.returnedCount) || 0) + (Number(next.returnedCount) || 0),
    };
  }
  if (preserveLoadedTail && (Number(base.loadedPages) || 0) > 1) {
    return {
      ...base,
      loading: false,
      error: next.error,
      diagnosticCode: next.diagnosticCode,
      refreshedAt: next.refreshedAt || base.refreshedAt,
      membershipStale: true,
    };
  }
  return next;
}

export function collectionCountCopy({
  loaded,
  shown = loaded,
  page,
  legacyLimit = null,
}) {
  const count = Math.max(0, Number(loaded) || 0);
  const visible = Math.max(0, Number(shown) || 0);
  const evidence = { ...emptyCollectionPage(), ...(page || {}) };
  const prefix = visible === count ? `${count} loaded` : `${visible} shown of ${count} loaded`;
  if (evidence.total?.state === "exact" && Number.isFinite(evidence.total.count)) {
    return `${prefix} of ${evidence.total.count} matching`;
  }
  if (evidence.hasMore) return `${prefix} · more available`;
  if (evidence.contract === CURSOR_PAGE_CONTRACT) {
    return `${prefix} · end of available list`;
  }
  if (legacyLimit) {
    return `${prefix} · refresh to check for newer Runs`;
  }
  return `${prefix} · total not reported by the server`;
}

export function collectionRequestPath(path, {
  cursor = null,
  includeTotal = false,
  limit = DEFAULT_CURSOR_PAGE_LIMIT,
  itemContract = "",
} = {}) {
  const [pathname, existingQuery = ""] = String(path || "").split("?");
  const query = new URLSearchParams(existingQuery);
  query.set("pagination", "cursor");
  query.set("limit", String(Math.min(200, Math.max(1, Number(limit) || DEFAULT_CURSOR_PAGE_LIMIT))));
  if (cursor) query.set("cursor", String(cursor));
  else query.delete("cursor");
  if (includeTotal) query.set("include_total", "exact");
  else query.delete("include_total");
  if (itemContract) query.set("contract", itemContract);
  return `${pathname}?${query.toString()}`;
}

function normalizeTotal(value) {
  if (!isRecord(value)) return { state: "unavailable", count: null };
  const state = ["not_requested", "exact", "unavailable"].includes(value.state)
    ? value.state
    : "unavailable";
  const count = state === "exact" ? nonNegativeInteger(value.count) : null;
  return {
    state: state === "exact" && count === null ? "unavailable" : state,
    count,
  };
}

function normalizeCoverage(value) {
  if (!isRecord(value)) return null;
  return {
    kind: typeof value.kind === "string" && value.kind
      ? value.kind
      : "unknown",
    retentionStart: validIso(value.retention_start),
  };
}

function dedupeById(items) {
  const seen = new Set();
  return items.filter((item, index) => {
    const identity = itemIdentity(item) || `position:${index}`;
    if (seen.has(identity)) return false;
    seen.add(identity);
    return true;
  });
}

function itemIdentity(item) {
  return item && typeof item === "object" ? String(item.id || "") : "";
}

function isRecord(value) {
  return Boolean(value && typeof value === "object" && !Array.isArray(value));
}

function finiteInteger(value) {
  const parsed = Number(value);
  return Number.isInteger(parsed) ? parsed : null;
}

function positiveInteger(value) {
  const parsed = finiteInteger(value);
  return parsed > 0 ? parsed : null;
}

function nonNegativeInteger(value) {
  const parsed = finiteInteger(value);
  return parsed >= 0 ? parsed : null;
}

function validIso(value) {
  return typeof value === "string" && Number.isFinite(Date.parse(value))
    ? value
    : null;
}
