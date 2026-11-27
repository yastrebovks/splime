import { startConsoleApp } from "./bootstrap/consoleApp.js?release=splime-0.6.0-schema54";
import {
  APP_RELEASE_ID,
  API_PREFIX,
  routes,
} from "./config.js?release=splime-0.6.0-schema54";
import { enforceReleaseMatch } from "./releaseCoherence.js";
import { getInitialRoute as readInitialRoute } from "./routes/router.js";
import { createInitialConsoleState } from "./state/session.js";

if (window.__SPLIME_STARTUP__?.signal.aborted) throw new Error("Startup cancelled");
window.__SPLIME_STARTUP__?.stage("session", "Restoring your session…");
const app = document.querySelector("#app");
const loadedRelease = enforceReleaseMatch({
  window,
  expected: APP_RELEASE_ID,
  observed: window.__SPLIME_SHELL_RELEASE_ID__,
  reason: "loaded shell",
});

if (!loadedRelease.coherent) {
  if (!loadedRelease.reloading) {
    app.innerHTML = `<main class="release-failure" role="alert"><h1>Console release mismatch</h1><p>${loadedRelease.message}</p></main>`;
  }
} else {
  const state = createInitialConsoleState({
    initialRoute: readInitialRoute(window.location, routes),
    location: window.location,
  });

  startConsoleApp({
    apiPrefix: API_PREFIX,
    app,
    document,
    routes,
    state,
    window,
  });
}
