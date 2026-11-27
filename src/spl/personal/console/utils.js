export function ensureArray(value) {
  return Array.isArray(value) ? value : [];
}

export function resolveConsoleNow(state, fallback) {
  if (state?.dataSource === "preview") {
    const previewNow = Date.parse(state.previewReferenceTime || "");
    if (Number.isFinite(previewNow)) return previewNow;
  }
  const fallbackValue = fallback === undefined ? Date.now() : fallback;
  const fallbackNow = typeof fallbackValue === "number"
    ? fallbackValue
    : Date.parse(fallbackValue);
  return Number.isFinite(fallbackNow) ? fallbackNow : Date.now();
}

const HTTP_SERVER_URL_PATTERN = /^(https?):\/\/[^/?#\s]+/i;

export function normalizeHttpServerUrl(value) {
  const serverUrl = String(value || "").trim();
  if (!serverUrl) return "";
  let parsed;
  try {
    parsed = new URL(serverUrl);
  } catch {
    throw new Error("Server URL must be an absolute http or https URL with a host.");
  }
  if (
    !HTTP_SERVER_URL_PATTERN.test(serverUrl)
    || !["http:", "https:"].includes(parsed.protocol)
    || !parsed.host
  ) {
    throw new Error("Server URL must be an absolute http or https URL with a host.");
  }
  return serverUrl;
}

export function title(value) {
  return String(value || "")
    .replace(/[-_]+/g, " ")
    .replace(/\b\w/g, (char) => char.toUpperCase());
}

export function runDuration(run, now = Date.now()) {
  const started = run.started_at || run.assigned_at || run.created_at;
  const terminal = ["succeeded", "failed", "cancelled", "canceled", "stale"].includes(run.status);
  const ended = run.finished_at || (terminal ? run.updated_at : null);
  if (!started) return "pending";
  const from = new Date(started).getTime();
  const to = ended ? new Date(ended).getTime() : resolveTimestamp(now);
  if (!Number.isFinite(from) || !Number.isFinite(to) || to < from) return "pending";
  const seconds = Math.round((to - from) / 1000);
  if (seconds < 60) return `${seconds} sec`;
  const minutes = Math.floor(seconds / 60);
  const rest = String(seconds % 60).padStart(2, "0");
  return `${minutes}:${rest}`;
}

function resolveTimestamp(value) {
  if (typeof value === "number") return value;
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? parsed : Date.now();
}

export function capabilityLabels(capabilities) {
  if (Array.isArray(capabilities)) return capabilities.map(capabilityValue);
  const entries = Object.entries(capabilities || {});
  if (!entries.length) return [];
  return entries.slice(0, 5).map(([key, value]) => {
    if (typeof value === "boolean") return value ? key : `${key}: off`;
    return `${key}: ${capabilityValue(value)}`;
  });
}

function capabilityValue(value) {
  if (value === null || value === undefined) return "not reported";
  if (typeof value === "number" && !Number.isFinite(value)) return "not reported";
  if (Array.isArray(value)) return value.map(capabilityValue).join(", ") || "none";
  if (typeof value === "object") return Object.entries(value)
    .map(([name, detail]) => `${name} ${capabilityValue(detail)}`).join(" · ") || "supported";
  return String(value);
}

export function shortHash(value) {
  const text = String(value || "");
  if (!text) return "none";
  if (text.length <= 12) return text;
  return `${text.slice(0, 8)}...${text.slice(-4)}`;
}
