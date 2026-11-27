export const SESSION_KEY = "splime.console.session.v1";
export const DATA_KEY = "splime.console.data.v4";
export const LEGACY_DATA_KEYS = ["splime.console.data.v3"];
export const UI_KEY = "splime.console.ui.v1";
export const API_PREFIX = "/api";
export const SPL_SERVER_URL = "https://splime.io/api";
export const APP_VERSION = "0.6.0";
export const APP_RELEASE_ID = "splime-0.6.0";
export const SERVER_SCHEMA_TARGET = 54;
export const RELEASE_MANIFEST_URL = "https://github.com/yastrebovks/splime/releases/download/v0.6.0/release-manifest.json";
export const PYPI_RELEASE_URL = "https://pypi.org/project/splime/0.6.0/";
export const FIREBASE_AUTH_CDN_VERSION = "10.12.5";
export const PROJECT_ANALYTICS_PURPOSE = "all";
export const PACKAGE_VERSIONS = {
  framework: "0.6.0",
  daemon: "0.6.0",
};

// Canonical task destinations. Historical route ids remain supported by the
// router as aliases, but only these seven destinations appear in primary
// navigation.
export const routes = [
  { id: "overview", label: "Overview", icon: "grid", group: "work" },
  { id: "registry", label: "Registry", icon: "library", group: "work" },
  { id: "adapters", label: "Adapters", icon: "adapter", group: "work" },
  { id: "runs", label: "Runs", icon: "play", group: "work" },
  { id: "workers", label: "Workers", icon: "machine", group: "work" },
  { id: "team-access", label: "Team & access", icon: "key", group: "administration" },
  { id: "settings", label: "Settings", icon: "settings", group: "administration" },
];

// Ordered nav sections shown in the sidebar.
export const navGroups = [
  { id: "work", label: "Work" },
  { id: "administration", label: "Administration" },
];

// Primary destinations surfaced directly in the mobile bottom tab bar; the
// remaining routes live behind the "More" sheet.
export const mobilePrimaryRoutes = ["overview", "registry", "runs", "workers"];
