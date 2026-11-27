import { ensureArray } from "../utils.js";
import { ACTIVE_RUN_STATES } from "../domain/truth.js";

export function runStatusTone(status) {
  if (["succeeded"].includes(status)) return "success";
  if (isRunActiveStatus(status)) return "warning";
  if (["failed", "cancelled", "stale"].includes(status)) return "danger";
  return "info";
}

export function isRunActiveStatus(status) {
  return ACTIVE_RUN_STATES.includes(status);
}

export function isSessionExpired(session, now = Date.now()) {
  if (!session?.expiresAt) return false;
  const expiresAt = new Date(session.expiresAt).getTime();
  return Number.isFinite(expiresAt) && expiresAt <= now;
}

export function isTokenExpired(token, now = Date.now()) {
  if (!token?.expiresAt) return false;
  const expiresAt = new Date(token.expiresAt).getTime();
  return Number.isFinite(expiresAt) && expiresAt <= now;
}

export function dangerousScopes(scopes) {
  return ensureArray(scopes).filter((scope) => (
    scope === "admin:write" ||
    scope === "analytics:read" ||
    scope === "tokens:write" ||
    scope.endsWith(":write") ||
    scope === "remote_runs:update" ||
    scope === "jobs:poll"
  ));
}

export function aliasFromName(value) {
  const normalized = String(value || "")
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9_.-]+/g, "-")
    .replace(/-+/g, "-")
    .replace(/^[-.]+|[-.]+$/g, "");
  return normalized || `library-${Date.now().toString(36)}`;
}

export function splitCsv(value) {
  return value.split(",").map((item) => item.trim()).filter(Boolean);
}

export function parseJsonField(value, label, fallback) {
  const trimmed = value.trim();
  if (!trimmed) return { value: fallback };
  try {
    return { value: JSON.parse(trimmed) };
  } catch (error) {
    return { error: `${label} is not valid JSON: ${error.message}` };
  }
}

export function isoFromDateTimeLocal(value) {
  if (!value) return null;
  const date = new Date(value);
  return Number.isFinite(date.getTime()) ? date.toISOString() : null;
}

export function cleanError(error) {
  let message = error?.message || "request failed";
  try {
    const parsed = JSON.parse(message);
    if (parsed?.error) message = parsed.error;
  } catch {
    // Plain-text errors are already readable.
  }
  const serverCode = String(error?.serverCode || "").trim();
  const suffix = serverCode && !message.includes(serverCode) ? ` [${serverCode}]` : "";
  const messageLimit = Math.max(24, 120 - suffix.length);
  const readable = message.length > messageLimit
    ? `${message.slice(0, messageLimit - 3)}...`
    : message;
  return `${readable}${suffix}`;
}

export function shortDate(value) {
  if (!value) return "never";
  const date = new Date(value);
  return date.toLocaleString("en-US", { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

export function shortHash(value) {
  if (!value) return "not set";
  const text = String(value);
  return text.length > 12 ? `${text.slice(0, 12)}...` : text;
}

export function title(value) {
  return value.charAt(0).toUpperCase() + value.slice(1);
}

export function escapeHtml(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}
