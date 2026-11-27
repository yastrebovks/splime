import { createActivity } from "../actions/activity.js?release=splime-0.6.0-schema54";
import {
  APP_RELEASE_ID,
  PROJECT_ANALYTICS_PURPOSE,
} from "../config.js?release=splime-0.6.0-schema54";
import { createCommandActions } from "../actions/commands.js?release=splime-0.6.0-schema54";
import { createModalActions } from "../actions/modals.js?release=splime-0.6.0-schema54";
import { initializePipelineGraphs } from "../components/pipelineGraph.js?release=splime-0.6.0-schema54";
import { createApiFetch } from "../api/client.js?release=splime-0.6.0-schema54";
import { createRouteWidgets } from "../components/routeWidgets.js?release=splime-0.6.0-schema54";
import { createShellView } from "../components/shell.js?release=splime-0.6.0-schema54";
import { renderModal as renderModalView } from "../components/modals/index.js?release=splime-0.6.0-schema54";
import { bindConsoleEvents } from "../controllers/events.js?release=splime-0.6.0-schema54";
import { createLaunchPreflightController } from "../controllers/launchPreflight.js?release=splime-0.6.0-schema54";
import { createLibraryAdapterCatalogController } from "../controllers/libraryAdapterCatalog.js?release=splime-0.6.0-schema54";
import { createLivePoll } from "../controllers/livePoll.js?release=splime-0.6.0-schema54";
import { createObjectPublicationController } from "../controllers/objectPublication.js?release=splime-0.6.0-schema54";
import { createSessionController } from "../controllers/sessionController.js?release=splime-0.6.0-schema54";
import { createFleetDeliveryController112 } from "../controllers/fleetDelivery112.js";
import { createOperationFeedback119, focusOperationResult119 } from "../components/fleetDelivery112.js";
import { createWorkerPairingController } from "../controllers/workerPairing.js?release=splime-0.6.0-schema54";
import {
  deriveConsoleTruth,
  deriveExecutionTruth,
  deriveRunTruth,
  deriveWorkerTruth,
} from "../domain/truth.js?release=splime-0.6.0-schema54";
import { deriveWorkerOperationalView } from "../domain/workers.js?release=splime-0.6.0-schema54";
import { resolveCommercialHandoff } from "../domain/commercial.js?release=splime-0.6.0-schema54";
import { readPublicAuthReturn } from "../domain/authReturn.js?release=splime-0.6.0-schema54";
import {
  completeHandleOnboarding,
  dismissHandleOnboarding,
  handleOnboardingPresentation,
} from "../domain/handleOnboarding.js?release=splime-0.6.0-schema54";
import { renderRoutePage } from "../routes/pages/index.js?release=splime-0.6.0-schema54";
import { renderGrantRow, renderRequestRow } from "../routes/pages/access.js?release=splime-0.6.0-schema54";
import { renderDaemonConnectPanel } from "../routes/pages/tokens.js?release=splime-0.6.0-schema54";
import {
  getInitialRoute as readInitialRoute,
  parentListRoute,
  readCommercialHandoff,
  routeHash,
  routeLocationKey,
  sameRouteLocation,
} from "../routes/router.js?release=splime-0.6.0-schema54";
import { enforceReleaseMatch } from "../releaseCoherence.js?release=splime-0.6.0-schema54";
import { createDetailLoaders } from "../state/details.js?release=splime-0.6.0-schema54";
import { createServerSnapshotMappers } from "../state/serverSnapshot.js?release=splime-0.6.0-schema54";
import {
  activeModalContinuityKey,
  captureFormDrafts,
  clearModalDrafts,
  restoreFormDrafts,
} from "../state/formDrafts.js?release=splime-0.6.0-schema54";
import {
  clearConsoleSession,
  persistConsoleData,
  persistConsoleSession,
  persistConsoleUi,
} from "../state/session.js?release=splime-0.6.0-schema54";
import {
  cleanError,
  escapeHtml,
  isSessionExpired,
} from "../ui/format.js?release=splime-0.6.0-schema54";
import { daemonCredentialGroups } from "../ui/tokens.js?release=splime-0.6.0-schema54";
import {
  captureRenderContinuity,
  focusRouteHeading,
  replaceContentAroundPreservedNode,
  restoreRenderContinuity,
} from "../ui/renderContinuity.js?release=splime-0.6.0-schema54";
import { resolveConsoleNow } from "../utils.js?release=splime-0.6.0-schema54";

export function startConsoleApp({
  apiPrefix,
  app,
  document,
  routeRenderer = renderRoutePage,
  routes,
  state,
  window,
}) {
  let onboardingStorage = null;
  try { onboardingStorage = window.sessionStorage; } catch { /* Storage is optional. */ }
  const publicAuthReturn = readPublicAuthReturn(window.location);
  let modalReturnFocusSelector = "";
  let lastSuccessfulRouteLocation = null;
  // `null` makes the first mounted route a new context. Later refreshes in
  // the same signed-in/signed-out context preserve useful focus and scroll.
  let lastRenderedSessionState = null;
  let routeRenderFailure = null;
  let renderTruth = null;
  let lastModalMarkup = "";
  const routeContinuity = new Map();

  const {
    mapServerGrants,
    mapServerActivity,
    mapServerMachines,
    mapServerObjects,
    mapServerRequests,
    mapServerRuns,
    mapServerTokens,
    mergeServerSnapshot,
    normalizeObjectDecomposition,
  } = createServerSnapshotMappers(state);

  const apiFetch = createApiFetch({
    apiPrefix,
    getSession: () => state.session,
    isSessionExpired,
    onSessionExpired() {
      clearConsoleSession(state);
      render();
    },
    onAuthFailure() {
      // An HTTP response proves the server is reachable. Authentication
      // recovery is distinct from transport/offline recovery.
      state.serverReachable = "online";
    },
    onPermissionDenied() {
      // A 403 is an authorization boundary, never an offline signal.
      state.serverReachable = "online";
    },
  });

  const {
    dataSourceMeta,
    defaultMachineId,
    endpointBadge,
    endpointFailures,
    endpointSummary,
    healthMeta,
    machineDisplayName,
    renderConsoleShell,
    renderLogin,
    sessionExpiryLabel,
  } = createShellView({
    now: consoleNow,
    routes,
    state,
    truthModel,
  });

  const {
    bootstrapServerRefresh,
    canUseApi,
    checkHealth,
    enterPreview,
    handleBootstrapLogin,
    handleFirebaseGoogleLogin,
    handleLogin,
    logout,
    refreshFromServer,
    selectPreviewScenario,
  } = createSessionController({
    apiFetch,
    endpointFailures,
    checkServerRelease(observed) {
      return enforceReleaseMatch({
        window,
        expected: APP_RELEASE_ID,
        observed,
        reason: "server release",
      });
    },
    mergeServerSnapshot,
    onAuthenticatedSession() {
      if (redirectToPublicAfterAuth()) return;
      const presentation = handleOnboardingPresentation(
        state.session,
        onboardingStorage,
      );
      if (presentation === "hidden") {
        state.handleOnboarding = { reminder: false };
        return;
      }
      if (presentation === "reminder") {
        state.handleOnboarding = { reminder: true };
        return;
      }
      state.handleOnboarding = { reminder: true };
    },
    persistData,
    render,
    state,
    window,
  });

  const adapterCatalog = createLibraryAdapterCatalogController({
    apiFetch,
    canUseApi,
    render,
    state,
  });

  const {
    ensureLibraryDetail,
    ensureMachineDetail,
    ensureObjectDetail,
    ensureRunDetail,
    knownObjects,
  } = createDetailLoaders({
    apiFetch,
    canUseApi,
    mapServerGrants,
    mapServerObjects,
    render,
    state,
  });

  const launchPreflight = createLaunchPreflightController({
    apiFetch,
    canUseApi,
    knownObjects,
    render,
    state,
  });

  const fleetFeedback119 = createOperationFeedback119({ document, id:"fleet112-status119" });
  let fleetPending119 = null;
  const fleetScope119 = view => JSON.stringify([state.session?.token, state.session?.userId, state.session?.ownerId, state.detailId, view.key]);
  function renderFleet119() {
    if (state.route === "machineDetail") {
      const view = fleetDelivery.view(state.detailId), scope = fleetScope119(view), active = document.activeElement;
      if (!view.key) { fleetFeedback119.reset(); fleetPending119 = null; }
      if (view.busy && (!fleetPending119 || fleetPending119.scope !== scope)) fleetPending119 = { scope, action:view.busy, initiator:active, id:active?.id, moved:false };
      else if (fleetPending119 && active && active !== document.body && active !== fleetPending119.initiator && (!fleetPending119.id || active.id !== fleetPending119.id)) fleetPending119.moved = true;
    }
    render();
  }
  const fleetDelivery = createFleetDeliveryController112({
    apiFetch, canUseApi, render:renderFleet119, state,
    authority: `${window.location.origin}${apiPrefix}`,
    onSettled({ machineId, key, error, hasIntent, offline=false,terminal=false }) {
      if (state.route !== "machineDetail" || state.detailId !== machineId) return;
      const view = fleetDelivery.view(machineId), scope = fleetScope119(view), pending = fleetPending119;
      if (key !== view.key) return;
      fleetPending119 = null;
      if (!offline && !terminal) fleetFeedback119.publish(scope, view.intent, { error, uncertain:view.mustRead, resultRead:Boolean(view.result) });
      const active = document.activeElement;
      // Do not move focus from any field or control the user chose meanwhile,
      // including the offline editor inside this same Fleet panel.
      if (active !== document.body || pending?.moved || pending && pending.scope !== scope) return;
      if (!error && !offline && !terminal && pending?.action === "result" && view.result) {
        focusOperationResult119(document.getElementById?.("fleet112-result-title"));
        return;
      }
      document.getElementById?.(terminal?(error?'terminal115-error':'terminal115-title'):offline?(error?'offline114-error':'offline114-title'):error ? "fleet112-error" : pending?.action === "result" && view.result ? "fleet112-result-title" : hasIntent ? "fleet112-plan-title" : "fleet112-title")?.focus?.({ preventScroll: true });
    },
    onOperationKey(key, machineId) {
      if (state.route !== "machineDetail" || state.detailId !== machineId) return;
      state.detailParams = { ...(state.detailParams || {}) };
      if (key) state.detailParams.operation = key;
      else delete state.detailParams.operation;
      window.history?.replaceState?.(null, "", routeHash(currentRouteLocation()));
    },
  });

  const objectPublication = createObjectPublicationController({
    apiFetch,
    canUseApi,
    knownObjects,
    render,
    state,
  });

  const {
    filterAndSort,
    isDense,
    renderActivity,
    renderListControls,
    renderObjectTableFor,
    renderRunRow,
  } = createRouteWidgets({
    endpointBadge,
    normalizeObjectDecomposition,
    state,
  });

  const workerPairing = createWorkerPairingController({
    canUseApi,
    refreshFromServer,
    render,
    state,
  });

  const modalActions = createModalActions({
    addActivity,
    apiFetch,
    canUseApi,
    closeModal,
    knownObjects,
    mapServerGrants,
    mapServerTokens,
    persistData,
    refreshFromServer,
    render,
    state,
    workerPairing,
  });

  const commandActions = createCommandActions({
    addActivity,
    apiFetch,
    canUseApi,
    clearSession() {
      clearConsoleSession(state);
    },
    closeModal,
    mapServerRuns,
    mapServerActivity,
    mapServerTokens,
    persistData,
    persistSession,
    persistUi,
    refreshFromServer,
    render,
    state,
  });

  const livePoll = createLivePoll({
    canUseApi,
    document,
    refreshFromServer,
    state,
    window,
  });

  if (
    handleOnboardingPresentation(state.session, onboardingStorage)
    === "reminder"
  ) {
    state.handleOnboarding = { reminder: true };
  }
  canonicalizeLocationHash({ replace: true });
  rememberLibraryVisit(currentRouteLocation());
  render();
  bootstrapServerRefresh();
  livePoll.start();

  bindConsoleEvents({
    fleetDelivery,
    adapterCatalog,
    commandActions,
    document,
    checkHealth,
    closeModal,
    ensureProjectAnalytics,
    enterPreview,
    handleBootstrapLogin,
    handleFirebaseGoogleLogin,
    handleLogin,
    handleLocationChange,
    logout,
    modalActions,
    objectPublication,
    navigate,
    openModal,
    openLaunchRun,
    persistUi,
    readInitialRoute,
    refreshFromServer,
    refreshLaunchPreflight,
    render,
    retryRoute,
    routes,
    selectPreviewScenario,
    state,
    window,
    workerPairing,
  });

  return {
    adapterCatalog,
    canUseApi,
    checkHealth,
    closeModal,
    enterPreview,
    ensureProjectAnalytics,
    handleLogin,
    livePoll,
    logout,
    navigate,
    openModal,
    openLaunchRun,
    refreshFromServer,
    refreshLaunchPreflight,
    render,
    retryRoute,
    selectPreviewScenario,
    state,
  };

  function navigate(route) {
    if (state.modal) return false;
    const hash = String(route || "").startsWith("#") ? String(route) : `#${route}`;
    const next = readInitialRoute({ ...window.location, hash }, routes);
    return commitRoute(next, { updateHash: true });
  }

  function redirectToPublicAfterAuth() {
    if (
      !publicAuthReturn
      || state.session?.authType === "preview"
      || typeof window.location?.assign !== "function"
    ) return false;
    window.location.assign(publicAuthReturn);
    return true;
  }

  function handleLocationChange(next) {
    if (state.modal) return false;
    return commitRoute(next, {
      updateHash: false,
      renderSameRoute: false,
    });
  }

  function retryRoute() {
    routeRenderFailure = null;
    render({ continuityMode: "new-route" });
    return routeRenderFailure === null;
  }

  function commitRoute(next, {
    updateHash,
    renderSameRoute = true,
  }) {
    const previous = currentRouteLocation();
    if (previous.route === "adapters" && next.route === "adapterDetail") {
      state.adapterCatalog ||= {};
      state.adapterCatalog.lastListHash = routeHash(previous);
    }
    const canonicalHash = routeHash(next);
    updateCommercialHandoffForRoute(next);
    if (sameRouteLocation(previous, next)) {
      if (window.location.hash !== canonicalHash) {
        setLocationHash(canonicalHash, { replace: !updateHash });
      }
      if (renderSameRoute) render();
      return true;
    }

    const previousContinuity = captureRenderContinuity(document, window);
    routeContinuity.set(routeLocationKey(previous), previousContinuity);
    const savedListContinuity = parentListRoute(previous.route) === next.route
      ? routeContinuity.get(routeLocationKey(next))
      : null;

    state.route = next.route;
    state.detailId = next.detailId;
    state.detailParams = next.detailParams || {};
    rememberLibraryVisit(next);
    if (updateHash || window.location.hash !== canonicalHash) {
      setLocationHash(canonicalHash, { replace: !updateHash });
    }
    routeRenderFailure = null;
    render({
      continuity: savedListContinuity,
      continuityMode: savedListContinuity ? "restore" : "new-route",
    });
    return true;
  }

  function currentRouteLocation() {
    return {
      route: state.route,
      detailId: state.detailId,
      detailParams: state.detailParams || {},
    };
  }

  function canonicalizeLocationHash({ replace = false } = {}) {
    const canonicalHash = routeHash(currentRouteLocation());
    if (window.location.hash !== canonicalHash) {
      setLocationHash(canonicalHash, { replace });
    }
  }

  function updateCommercialHandoffForRoute(location) {
    const billing = (
      location.route === "settings"
      && location.detailParams?.view === "billing"
    );
    if (!billing) {
      state.commercialHandoff = null;
      return;
    }
    const nextHandoff = readCommercialHandoff({ hash: routeHash(location) });
    if (nextHandoff) state.commercialHandoff = nextHandoff;
    else state.commercialHandoff = null;
  }

  function reconcilePendingCommercialHandoff() {
    if (!state.commercialHandoff) return;
    state.commercialHandoff = resolveCommercialHandoff(
      state.commercialHandoff,
      state.data?.commercialCatalog,
      state.data?.commercialInterest || state.data?.billingSummary?.interest || null,
    );
    if (
      state.commercialHandoff?.status !== "pending"
      && state.route === "settings"
      && state.detailParams?.view === "billing"
      && (state.detailParams.plan || state.detailParams.catalog_revision)
    ) {
      state.detailParams = { view: "billing" };
      canonicalizeLocationHash({ replace: true });
    }
  }

  function setLocationHash(hash, { replace = false } = {}) {
    if (window.location.hash === hash) return;
    if (replace && typeof window.history?.replaceState === "function") {
      window.history.replaceState(window.history.state || null, "", hash);
      return;
    }
    window.location.hash = hash;
  }

  function rememberLibraryVisit(location) {
    if (!state.session || !state.data) return;
    const libraryId = libraryIdForLocation(location);
    if (!libraryId) return;
    state.ui.libraryShortcuts = {
      favorites: ensureStringList(state.ui.libraryShortcuts?.favorites),
      recent: ensureStringList(state.ui.libraryShortcuts?.recent),
    };
    const nextRecent = [
      libraryId,
      ...state.ui.libraryShortcuts.recent.filter((item) => item !== libraryId),
    ].slice(0, 5);
    if (nextRecent.join("\n") === state.ui.libraryShortcuts.recent.join("\n")) return;
    state.ui.libraryShortcuts.recent = nextRecent;
    persistUi();
  }

  function libraryIdForLocation(location) {
    if (location.route === "libraryDetail") {
      const library = state.data.libraries?.find((item) => (
        item.id === location.detailId || item.slug === location.detailId
      ));
      return library?.id || "";
    }
    if (location.route === "adapterDetail") {
      const ownerId = location.detailParams?.owner || "";
      const libraryRef = location.detailParams?.library || "";
      const library = state.data.libraries?.find((item) => (
        (!ownerId || item.ownerId === ownerId)
        && (item.id === libraryRef || item.slug === libraryRef)
      ));
      return library?.id || "";
    }
    if (location.route !== "objectDetail") return "";
    const objectRef = decodeURIComponent(String(location.detailId || "")).split("::")[0];
    const object = state.data.objects?.find((item) => (
      item.id === objectRef || item.name === objectRef
    ));
    return object?.libraryId || "";
  }

  function ensureStringList(value) {
    return Array.isArray(value)
      ? value.map((item) => String(item || "")).filter(Boolean)
      : [];
  }

  function ensureProjectAnalytics({ force = false, renderLoading = false } = {}) {
    const current = normalizeProjectAnalyticsState();
    if (current.loading || (current.loaded && !force)) return current;

    if (!canUseApi()) {
      state.projectAnalytics = {
        ...current,
        loading: false,
        loaded: false,
        error: "Project analytics requires a live admin server session.",
        data: null,
      };
      if (renderLoading) render();
      return state.projectAnalytics;
    }

    const scopes = state.data?.serverIdentity?.scopes;
    if (Array.isArray(scopes) && !scopes.includes("analytics:read") && !scopes.includes("admin:write")) {
      state.projectAnalytics = {
        ...current,
        loading: false,
        loaded: false,
        error: "Project-wide analytics requires analytics:read or admin:write scope.",
        data: null,
      };
      if (renderLoading) render();
      return state.projectAnalytics;
    }

    const windowDays = Number(current.windowDays || 30);
    state.projectAnalytics = {
      ...current,
      loading: true,
      loaded: false,
      error: "",
      windowDays,
    };
    if (renderLoading) render();

    const query = new URLSearchParams({
      purpose: PROJECT_ANALYTICS_PURPOSE,
      scope: "global",
      window_days: String(windowDays),
    });
    apiFetch(`/analytics/overview?${query.toString()}`)
      .then((data) => {
        state.projectAnalytics = {
          loading: false,
          loaded: true,
          error: "",
          data,
          windowDays,
          refreshedAt: new Date().toISOString(),
        };
        render();
      })
      .catch((error) => {
        state.projectAnalytics = {
          ...state.projectAnalytics,
          loading: false,
          loaded: false,
          error: cleanError(error),
        };
        render();
      });
    return state.projectAnalytics;
  }

  function normalizeProjectAnalyticsState() {
    state.projectAnalytics = {
      loading: false,
      loaded: false,
      error: "",
      data: null,
      windowDays: 30,
      ...(state.projectAnalytics || {}),
    };
    return state.projectAnalytics;
  }

  function persistData() {
    persistConsoleData(state);
  }

  function persistSession() {
    persistConsoleSession(state);
  }

  function persistUi() {
    persistConsoleUi(state);
  }

  function openModal(type, payload = {}) {
    modalReturnFocusSelector = focusSelectorFor(document.activeElement);
    state.modal = {
      type,
      draftKey: modalDraftKey(type, payload),
      ...payload,
    };
    render();
    focusModal();
  }

  function openLaunchRun(payload = {}) {
    const targetMachineId = payload.targetMachineId || defaultMachineId();
    openModal("launchRun", {
      ...payload,
      targetMachineId,
      preflight: {
        status: canUseApi() && targetMachineId ? "loading" : "unavailable",
        request: null,
        requestKey: "",
        plan: null,
        failure: null,
      },
    });
    void launchPreflight.refresh({
      targetMachineId,
      renderLoading: false,
    });
  }

  function refreshLaunchPreflight(targetMachineId) {
    return launchPreflight.refresh({ targetMachineId });
  }

  function closeModal({ dismissed = true } = {}) {
    const closingHandleOnboarding = state.modal?.type === "chooseHandle";
    if (closingHandleOnboarding || (dismissed && state.handleOnboarding?.reminder)) {
      if (dismissed) dismissHandleOnboarding(state, onboardingStorage);
      else completeHandleOnboarding(state);
    }
    launchPreflight.invalidate();
    clearModalDrafts(state, activeModalContinuityKey(state));
    state.modal = null;
    workerPairing.stop();
    // The old modal form is still mounted until render replaces the shell.
    // Do not recapture it after an explicit cancel or successful submit.
    render({ captureDrafts: false });
    restoreModalFocus();
  }

  function focusModal() {
    const modal = document.querySelector?.(".modal");
    if (!modal) return;
    const focusTarget = modalInitialFocusSelectors()
      .map((selector) => modal.querySelector?.(selector))
      .find(Boolean) || modal;
    if (typeof focusTarget.focus === "function") focusTarget.focus({ preventScroll: true });
  }

  function restoreModalFocus() {
    const target = modalReturnFocusSelector
      ? document.querySelector?.(modalReturnFocusSelector)
      : null;
    modalReturnFocusSelector = "";
    if (target && typeof target.focus === "function") {
      target.focus({ preventScroll: true });
    }
  }

  function modalInitialFocusSelectors() {
    return [
      "[autofocus]",
      "input:not([type='hidden']):not([disabled])",
      "select:not([disabled])",
      "textarea:not([disabled])",
      "button:not([disabled])",
      "a[href]",
      "summary",
      "[tabindex]:not([tabindex='-1'])",
    ];
  }

  function focusSelectorFor(element) {
    if (!element || element === document.body) return "";
    if (element.id) return `#${cssEscape(element.id)}`;
    const dataAction = element.dataset?.action;
    const dataRoute = element.dataset?.route;
    const dataModal = element.dataset?.modal;
    const dataId = element.dataset?.id;
    if (dataAction && dataModal) return `[data-action="${cssEscape(dataAction)}"][data-modal="${cssEscape(dataModal)}"]`;
    if (dataAction && dataId) return `[data-action="${cssEscape(dataAction)}"][data-id="${cssEscape(dataId)}"]`;
    if (dataAction) {
      const selector = `[data-action="${cssEscape(dataAction)}"]`;
      if (document.querySelectorAll?.(selector)?.length === 1) return selector;
    }
    if (dataRoute) return `[data-route="${cssEscape(dataRoute)}"]`;
    const href = typeof element.getAttribute === "function" ? element.getAttribute("href") : "";
    if (href) return `a[href="${cssEscape(href)}"]`;
    return "";
  }

  function cssEscape(value) {
    if (globalThis.CSS?.escape) return CSS.escape(value);
    return String(value).replace(/["\\]/g, "\\$&");
  }

  function renderModal() {
    return renderModalView(modalRenderContext());
  }

  function modalRenderContext() {
    return {
      state,
      canUseApi,
      defaultMachineId,
      executionTruth,
      ensureObjectDetail,
      knownObjects,
      now: consoleNow(),
      supportSnapshotPreview: commandActions.buildSupportSnapshotV2,
      truthModel,
      workerTruth,
      workerOperationalView,
    };
  }

  function render({
    captureDrafts = true,
    continuity: requestedContinuity,
    continuityMode = "refresh",
  } = {}) {
    // A late provider/API completion cannot replace bootstrap recovery with an
    // unbound application after initialization failed.
    if (window.__SPLIME_STARTUP__?.signal.aborted) return;
    if (!state.session || state.route !== "machineDetail") { fleetFeedback119.reset(); fleetPending119 = null; }
    reconcilePendingCommercialHandoff();
    if (captureDrafts) captureFormDrafts(state, app);
    const sessionStateChanged = lastRenderedSessionState !== Boolean(state.session);
    const effectiveContinuityMode = sessionStateChanged ? "new-route" : continuityMode;
    const continuity = requestedContinuity
      || captureRenderContinuity(document, window);
    renderTruth = state.session ? deriveConsoleTruth(state, { now: consoleNow() }) : null;
    document.body?.classList?.toggle("modal-open", Boolean(state.modal));
    if (!state.session) {
      app.innerHTML = renderLogin({ renderToast });
      lastModalMarkup = "";
      restoreFormDrafts(state, app);
      lastRenderedSessionState = false;
      settleRenderContinuity(effectiveContinuityMode, continuity);
      return;
    }

    rememberLibraryVisit(currentRouteLocation());
    const modalMarkup = renderModal();
    const mountedModal = app.querySelector?.(":scope > .modal-backdrop") || null;
    const activeModalKey = activeModalContinuityKey(state);
    const preserveMountedModal = Boolean(
      mountedModal
      && state.modal
      && mountedModal.dataset?.modalDraftKey === activeModalKey
      && mountedModal.dataset?.modalType === state.modal.type
      && modalMarkup === lastModalMarkup
      && lastRenderedSessionState === true
    );
    const shellMarkup = renderConsoleShell({
      renderModal: () => preserveMountedModal ? "" : modalMarkup,
      renderPage,
      renderToast,
    });
    if (
      !preserveMountedModal
      || !replaceContentAroundPreservedNode(app, document, shellMarkup, mountedModal)
    ) {
      app.innerHTML = shellMarkup;
    }
    lastModalMarkup = modalMarkup;
    restoreFormDrafts(state, app);
    lastRenderedSessionState = true;
    settleRenderContinuity(effectiveContinuityMode, continuity);
    initializePipelineGraphs({ document, window });
    if (state.route === "settings" && state.detailParams?.view === "billing") {
      void commandActions.recordPricingViewed();
    }
  }

  function settleRenderContinuity(mode, continuity) {
    if (mode === "new-route") {
      focusRouteHeading(document, window);
      // Hash updates and click focus settlement can run after the synchronous
      // render. Reassert the route context on the next frame so the browser
      // cannot restore the previous page position over the committed route.
      window.requestAnimationFrame?.(() => {
        focusRouteHeading(document, window);
      });
      return;
    }
    restoreRenderContinuity(document, window, continuity);
  }

  function modalDraftKey(type, payload) {
    if (type === "launchRun") {
      return `${type}:${String(payload.objectId || "unknown")}::${String(payload.function || "top-level")}`;
    }
    const identity = [
      payload.libraryId,
      payload.objectId,
      payload.machineId,
      payload.requestId,
      payload.resourcePublicId,
      payload.resourceRef,
      payload.id,
    ].find((value) => value !== undefined && value !== null && value !== "");
    return `${type}:${String(identity || "new")}`;
  }

  function renderPage() {
    try {
      const html = routeRenderer(routeRenderContext());
      routeRenderFailure = null;
      lastSuccessfulRouteLocation = currentRouteLocation();
      return html;
    } catch (error) {
      routeRenderFailure = {
        code: "SPL-CONSOLE-ROUTE-RENDER-001",
        message: cleanError(error),
        location: currentRouteLocation(),
      };
      globalThis.console?.error?.(
        `[${routeRenderFailure.code}] Failed to render ${routeLocationKey(routeRenderFailure.location)}`,
        error,
      );
      return renderRouteRecovery(routeRenderFailure);
    }
  }

  function renderRouteRecovery(failure) {
    const back = recoveryBackLocation(failure.location);
    return `
      <section
        class="panel route-recovery surface-stack"
        role="alert"
        aria-labelledby="route-recovery-title"
        data-diagnostic-code="${escapeHtml(failure.code)}"
      >
        <div class="panel-head">
          <div>
            <span class="panel-label">Route recovery</span>
            <h2 id="route-recovery-title">This view could not be rendered</h2>
          </div>
          <code>${escapeHtml(failure.code)}</code>
        </div>
        <p class="panel-copy">
          The Console shell is still available. Correct the source data if needed, then retry this view.
        </p>
        <p class="route-recovery-detail">${escapeHtml(failure.message)}</p>
        <div class="button-row">
          <button class="button primary" type="button" data-action="retry-route">Retry</button>
          <a class="button secondary" href="${escapeHtml(routeHash(back))}">${escapeHtml(recoveryBackLabel(back))}</a>
        </div>
      </section>
    `;
  }

  function recoveryBackLocation(failedLocation) {
    if (
      lastSuccessfulRouteLocation
      && !sameRouteLocation(lastSuccessfulRouteLocation, failedLocation)
    ) {
      return lastSuccessfulRouteLocation;
    }
    const parent = parentListRoute(failedLocation.route);
    if (parent) {
      return { route: parent, detailId: null, detailParams: {} };
    }
    return {
      route: failedLocation.route === "overview" ? "settings" : "overview",
      detailId: null,
      detailParams: {},
    };
  }

  function recoveryBackLabel(location) {
    const label = {
      libraryDetail: "Library",
      machineDetail: "Worker",
      objectDetail: "Object",
      runDetail: "Run",
      adapterDetail: "Library Adapter",
    }[location.route] || routes.find((item) => item.id === location.route)?.label;
    return `Back to ${label || "previous view"}`;
  }

  function routeRenderContext() {
    const ctx = {
      fleetDelivery,
      state,
      daemonCredentialGroups,
      dataSourceMeta,
      defaultMachineId,
      endpointBadge,
      endpointSummary,
      ensureProjectAnalytics,
      ensureAdapterCatalog: adapterCatalog.ensureCatalog,
      ensureAdapterDetail: adapterCatalog.ensureDetail,
      ensureLibraryDetail,
      ensureMachineDetail,
      ensureObjectDetail,
      ensureRunDetail,
      filterAndSort,
      healthMeta,
      canUseApi,
      isDense,
      knownObjects,
      machineDisplayName,
      mapServerMachines,
      mapServerRequests,
      mapServerRuns,
      normalizeObjectDecomposition,
      objectPublication,
      now: consoleNow(),
      executionTruth,
      renderActivity,
      renderGrantRow,
      renderListControls,
      renderObjectTableFor,
      renderRunRow,
      runTruth,
      sessionExpiryLabel,
      truthModel,
      workerTruth,
      workerOperationalView,
    };
    ctx.renderDaemonConnectPanel = (groups) => renderDaemonConnectPanel(groups, ctx);
    ctx.renderRequestRow = (request) => renderRequestRow(request, ctx);
    return ctx;
  }

  function truthModel() {
    return renderTruth || deriveConsoleTruth(state, { now: consoleNow() });
  }

  function consoleNow() {
    return resolveConsoleNow(state);
  }

  function workerTruth(machine) {
    return deriveWorkerTruth(machine, truthModel());
  }

  function workerOperationalView(machine, detail) {
    return deriveWorkerOperationalView({
      machine,
      state,
      consoleTruth: truthModel(),
      detail,
      now: consoleNow(),
    });
  }

  function executionTruth(options = {}) {
    return deriveExecutionTruth({
      state,
      consoleTruth: truthModel(),
      ...options,
    });
  }

  function runTruth(run) {
    const machine = state.data?.machines?.find((item) => item.id === run?.machineId);
    return deriveRunTruth(run, {
      consoleTruth: truthModel(),
      machine,
    });
  }

  function addActivity(type, titleText, detail) {
    state.data.activity.unshift(createActivity(state.session, type, titleText, detail));
  }

  function renderToast() {
    if (!state.toast) return "";
    const toast = state.toast;
    // Freshness already confirms routine snapshot reads without an extra row.
    if (toast.tone === "success" && /(?:data synced|session active|session restored|development session)/i.test(toast.text)) return "";
    setTimeout(() => {
      state.toast = null;
      const node = document.querySelector(".toast");
      if (node) node.remove();
    }, 2800);
    // Danger toasts interrupt screen readers (`alert`); the rest announce
    // politely after the current utterance (`status`).
    const role = toast.tone === "danger" ? "alert" : "status";
    return `<div class="toast ${toast.tone}" role="${role}" aria-live="${role === "alert" ? "assertive" : "polite"}">${escapeHtml(toast.text)}</div>`;
  }
}
