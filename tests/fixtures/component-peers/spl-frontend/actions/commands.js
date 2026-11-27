import { APP_VERSION } from "../config.js?release=splime-0.6.0-schema54";
import { deriveConsoleTruth, deriveWorkerTruth } from "../domain/truth.js?release=splime-0.6.0-schema54";
import {
  commercialFailurePresentation,
  billingAccountQueryPath,
  findCatalogPrice,
  findCommercialOffer,
  isCommercialApiFailure,
  isStaleCommercialRevision,
  normalizeCommercialGrant,
  normalizeCommercialInterest,
} from "../domain/commercial.js?release=splime-0.6.0-schema54";
import { fleetMetaFromData } from "../routes/pages/settings.js?release=splime-0.6.0-schema54";
import { buildConsoleStatusSnapshotV2 } from "../supportBundle.js?release=splime-0.6.0-schema54";
import { cleanError } from "../ui/format.js?release=splime-0.6.0-schema54";
import { isOwnedLibrary, libraryWritePath } from "../ui/libraryVisibility.js?release=splime-0.6.0-schema54";
import { tokenSecretValue } from "../ui/tokens.js?release=splime-0.6.0-schema54";
import { ensureArray, resolveConsoleNow } from "../utils.js?release=splime-0.6.0-schema54";
import {
  collectionRequestPath,
  mergeCollectionItems,
  mergeCollectionPage,
  normalizeCursorPageResponse,
} from "../domain/collectionPage.js?release=splime-0.6.0-schema54";

export function createCommandActions({
  addActivity,
  apiFetch,
  canUseApi,
  clearSession = () => {},
  closeModal,
  mapServerRuns = (runs) => runs,
  mapServerActivity = (items) => items,
  mapServerTokens = (tokens) => tokens,
  persistData,
  persistSession = () => {},
  persistUi,
  refreshFromServer,
  render,
  state,
}) {
  return {
    archiveResource,
    cancelRun,
    cancelAccessRequest,
    changeMemberRole,
    changeResourceLifecycle,
    claimHandle,
    confirmAction,
    copyText,
    downloadArtifact,
    dismissNotice,
    exportSupportBundle,
    buildSupportSnapshotV2,
    loadMoreCollection,
    labelSession,
    removeTeamMember,
    recordCommercialPlanSelected,
    recordPricingViewed,
    requestEarlyAccess,
    reserveCommercialInterest,
    selectBillingAccount,
    selectWorkerEligibility,
    submitCommercialFeatureInterest,
    resolveTeamInvite,
    retryCommercialAction,
    retryRun,
    removeLibraryEntry,
    restoreAttention,
    restoreResource,
    revokeGrant,
    revokeOtherSessions,
    revokeSession,
    revokeToken,
    rotateTokenAndCopy,
    setRouteFilter,
    switchTeam,
    toggleDense,
    toggleFavoriteLibrary,
    toggleReviewedAttention,
    togglePolicy,
    reviewAttention,
    updateOperationalSettings,
    withdrawCommercialInterest,
  };

  async function selectBillingAccount(formOrRequest = {}) {
    const billingAccountId = billingAccountSelectionRequest(formOrRequest);
    const account = ensureArray(state.billingAccounts?.accounts).find(
      (candidate) => candidate.id === billingAccountId && candidate.status === "active",
    );
    const retryingPendingSelection = Boolean(
      billingAccountId
      && billingAccountId === String(state.pendingBillingAccountId || "").trim(),
    );
    if (!account && !retryingPendingSelection) {
      state.pendingBillingAccountId = null;
      setCommercialFeedback({
        tone: "danger",
        category: "billing_account",
        title: "Select an available billing account",
        message: "The selected account is not in the current authorization-filtered account list. Refresh and choose again.",
        code: "billing_account_selection_invalid",
      });
      return false;
    }
    if (!canUseApi()) {
      setCommercialFeedback({
        tone: "warning",
        category: "preview",
        title: "Preview cannot change billing context",
        message: "A live server session must authorize and load the selected billing account.",
        code: "SPL-CONSOLE-BILLING-ACCOUNT-PREVIEW",
      });
      return false;
    }

    state.pendingBillingAccountId = billingAccountId;
    state.activeBillingAccountId = billingAccountId;
    state.billingAccountSelectionReason = "selected";
    clearAccountScopedCommercialData();
    persistData();
    state.commercialAction = {
      pending: "billing-account",
      feedback: null,
      retry: null,
    };
    render();
    const refreshed = await refreshFromServer({
      silent: true,
      forceStatic: true,
    });
    const loaded = (
      refreshed
      && state.activeBillingAccountId === billingAccountId
      && state.endpointStatus?.billingSummary?.ok === true
      && state.endpointStatus?.billingSummary?.skipped !== true
    );
    if (loaded) {
      state.pendingBillingAccountId = null;
      state.commercialAction = {
        pending: null,
        retry: null,
        feedback: {
          tone: "success",
          category: "billing_account",
          title: "Billing account selected",
          message: "Commercial details now reflect the explicitly selected account.",
          code: "billing_account_selected",
        },
      };
      render();
      return true;
    }
    const accountDiscoverySucceeded = state.endpointStatus?.billingAccounts?.ok === true;
    const selectionStillVisible = ensureArray(state.billingAccounts?.accounts).some(
      (candidate) => candidate.id === billingAccountId && candidate.status === "active",
    );
    if (accountDiscoverySucceeded && !selectionStillVisible) {
      state.pendingBillingAccountId = null;
      state.commercialAction = {
        pending: null,
        retry: null,
        feedback: {
          tone: "danger",
          category: "billing_account",
          title: "Billing account is no longer available",
          message: "The refreshed authorization-filtered account list no longer includes that account. Choose an available account before continuing.",
          code: "billing_account_selection_invalid",
          retryable: false,
        },
      };
      render();
      return false;
    }
    state.commercialAction = {
      pending: null,
      feedback: {
        tone: "danger",
        category: "service_unavailable",
        title: "Billing account details did not load",
        message: "The account selection is retained for this session. Retry the account-scoped refresh.",
        code: "billing_account_refresh_failed",
        retryable: true,
      },
      retry: {
        type: "billing-account",
        request: { billingAccountId },
      },
    };
    render();
    return false;
  }

  async function reserveCommercialInterest(formOrRequest, options = {}) {
    const request = commercialInterestRequest(formOrRequest);
    const billingAccountId = commercialRequestAccountId(request.billingAccountId);
    if (!billingAccountId) return false;
    const catalog = state.data?.commercialCatalog;
    const selected = findCatalogPrice(catalog, request.planPriceId);
    if (!selected) {
      setCommercialFeedback({
        tone: "danger",
        category: "validation",
        title: "Select a current catalog price",
        message: "The selected plan price is not present in the current server catalog. Refresh before trying again.",
        code: "SPL-CONSOLE-COMMERCIAL-PRICE",
      });
      return false;
    }
    if (!request.launchNoticeConsent) {
      setCommercialFeedback({
        tone: "danger",
        category: "validation",
        title: "Launch notification consent is required",
        message: "Confirm the selected-plan launch notification before reserving Early Access. Product marketing remains optional.",
        code: "consent_required",
      });
      return false;
    }
    if (!canUseApi()) {
      setCommercialFeedback({
        tone: "warning",
        category: "preview",
        title: "Preview cannot create a reservation",
        message: "A live authenticated server session must derive verified identity and record the immutable plan price.",
        code: "SPL-CONSOLE-COMMERCIAL-PREVIEW",
      });
      return false;
    }

    const context = commercialActionContext();
    const idempotencyKey = request.idempotencyKey || commercialIdempotencyKey("interest");
    state.commercialAction = {
      pending: "reserve",
      feedback: null,
      retry: null,
    };
    let contractPath = request.contractPath;
    render();
    try {
      const planOfferKey = selected.plan.key === "scale" ? "scale_plan" : "team_plan";
      const planCtaId = selected.plan.key === "scale"
        ? "console_billing_scale"
        : "console_billing_team";
      const advertisedPlanOffer = findCommercialOffer(
        catalog,
        planOfferKey,
        "console",
        planCtaId,
      );
      const planOffer = (
        advertisedPlanOffer?.planKey === selected.plan.key
        && advertisedPlanOffer?.planPriceId === selected.price.id
      ) ? advertisedPlanOffer : null;
      contractPath ||= advertisedPlanOffer ? "feature" : "legacy";
      if (contractPath === "feature") {
        if (!planOffer) {
          throw Object.assign(
            new Error("The advertised feature-interest contract is no longer current."),
            {
              status: 409,
              serverCode: "commercial_offer_unavailable",
            },
          );
        }
        const response = await apiFetch(
          "/commercial/feature-interests",
          {
            method: "POST",
            headers: { "Idempotency-Key": idempotencyKey },
            body: JSON.stringify({
              billing_account_id: billingAccountId,
              offer_key: planOffer.offerKey,
              catalog_revision: catalog.catalogRevision,
              source_surface: "console",
              cta_id: planCtaId,
              requested_trial_days: planOffer.requestedTrialDays,
              launch_notice_consent: true,
              marketing_consent: Boolean(request.marketingConsent),
              consent_version: request.consentVersion || catalog.consentVersion,
            }),
          },
        );
        if (!isCurrentCommercialContext(context)) return false;
        state.data.commercialFeatureInterest = response;
        persistData();
        const canonicalInterestId = String(response?.commercial_interest_id || "").trim();
        let refreshed = false;
        try {
          refreshed = await refreshFromServer({ silent: true });
        } catch (_refreshError) {
          refreshed = false;
        }
        if (!isCurrentCommercialContext(context)) return false;
        if (
          !canonicalInterestId
          || refreshed !== true
          || state.data?.commercialInterest?.id !== canonicalInterestId
        ) {
          state.commercialAction = {
            pending: null,
            feedback: {
              tone: "warning",
              category: "reservation",
              title: "Interest recorded; refresh unconfirmed",
              message: "The feature-interest endpoint recorded the request, but Console could not confirm the authoritative reservation snapshot. Retry uses the same endpoint and idempotency key.",
              code: "commercial_interest_recorded_refresh_unconfirmed",
              retryable: true,
            },
            retry: {
              context,
              type: "reserve",
              request: {
                ...request,
                contractPath: "feature",
                idempotencyKey,
                billingAccountId,
              },
            },
          };
          render();
          return true;
        }
      } else {
        const response = await apiFetch("/commercial/interests", {
          method: "POST",
          headers: { "Idempotency-Key": idempotencyKey },
          body: JSON.stringify({
            plan_price_id: request.planPriceId,
            catalog_revision: catalog.catalogRevision,
            source: request.source,
            launch_notice_consent: true,
            consent_version: request.consentVersion || catalog.consentVersion,
            marketing_consent: Boolean(request.marketingConsent),
            billing_account_id: billingAccountId,
          }),
        });
        if (!isCurrentCommercialContext(context)) return false;
        rememberCommercialInterest(response);
        await refreshFromServer({ silent: true });
      }
      if (!isCurrentCommercialContext(context)) return false;
      state.commercialAction = {
        pending: null,
        retry: null,
        feedback: {
          tone: "success",
          category: "reservation",
          title: "Early Access reservation confirmed",
          message: "The server recorded the selected plan price and consent. No payment was collected and no subscription was created.",
          code: "commercial_interest_confirmed",
        },
      };
      persistData();
      render();
      return true;
    } catch (error) {
      if (!isCurrentCommercialContext(context)) return false;
      if (isStaleCommercialRevision(error) && options.allowStaleRetry !== false) {
        const previousRevision = catalog.catalogRevision;
        const recovery = await refreshCommercialRecovery(context, error);
        if (!recovery.current) return false;
        if (!recovery.fresh) error = recovery.error;
        const refreshedCatalog = state.data?.commercialCatalog;
        if (
          recovery.fresh && refreshedCatalog?.catalogRevision !== previousRevision
          && Number.isInteger(refreshedCatalog?.catalogRevision)
        ) {
          return reserveCommercialInterest({
            ...request,
            contractPath,
            idempotencyKey: contractPath === "feature"
              ? idempotencyKey
              : commercialIdempotencyKey("interest-refreshed"),
            billingAccountId,
          }, { allowStaleRetry: false });
        }
      }
      const feedback = commercialFailurePresentation(
        error,
        "The server did not accept this Early Access reservation.",
      );
      state.commercialAction = {
        pending: null,
        feedback: { ...feedback, retryable: true },
        retry: {
          context,
          refreshKey: error.recoveryKey || null,
          type: "reserve",
          request: {
            ...request,
            contractPath,
            idempotencyKey,
            billingAccountId,
          },
        },
      };
      render();
      return false;
    }
  }

  async function submitCommercialFeatureInterest(form) {
    if (state.modal?.type !== "commercialInterest") return false;
    const modalState = state.modal;
    const catalog = state.data?.commercialCatalog;
    const data = new FormData(form);
    const offer = findCommercialOffer(
      catalog,
      String(data.get("offerKey") || ""),
      "console",
      String(data.get("ctaId") || ""),
    );
    const billingAccountId = commercialRequestAccountId();
    if (!offer || !billingAccountId || !canUseApi()) {
      state.modal.feedback = {
        tone: "danger",
        text: "The live server offer or billing account is unavailable. Refresh and try again.",
      };
      render();
      return false;
    }
    if (data.get("launchNoticeConsent") !== "true") {
      state.modal.feedback = {
        tone: "danger",
        text: "Consent to record this exact interest is required. Product marketing remains optional.",
      };
      render();
      return false;
    }
    modalState.featureInterestKey ||= commercialIdempotencyKey("feature-interest");
    modalState.grantKey ||= commercialIdempotencyKey("feature-grant");
    modalState.submitting = true;
    modalState.feedback = null;
    modalState.grantFailure = "";
    render();
    try {
      const interest = await apiFetch("/commercial/feature-interests", {
        method: "POST",
        headers: { "Idempotency-Key": modalState.featureInterestKey },
        body: JSON.stringify({
          billing_account_id: billingAccountId,
          offer_key: offer.offerKey,
          catalog_revision: catalog.catalogRevision,
          source_surface: "console",
          cta_id: String(data.get("ctaId") || ""),
          requested_trial_days: offer.requestedTrialDays,
          launch_notice_consent: true,
          marketing_consent: data.get("marketingConsent") === "true",
          consent_version: catalog.consentVersion,
        }),
      });
      state.data.commercialFeatureInterest = interest;
      modalState.interestResult = interest;

      const entitlementKey = String(data.get("entitlementKey") || "").trim();
      if (offer.requestedTrialDays && entitlementKey) {
        try {
          const grant = await apiFetch("/commercial/early-access-requests", {
            method: "POST",
            headers: { "Idempotency-Key": modalState.grantKey },
            body: JSON.stringify({
              billing_account_id: billingAccountId,
              plan_price_id: offer.planPriceId,
              catalog_revision: catalog.catalogRevision,
              entitlement_key: entitlementKey,
              source: "plan_limit_reached",
            }),
          });
          rememberCommercialGrant(grant);
          modalState.grantResult = grant;
        } catch (grantError) {
          const failure = commercialFailurePresentation(
            grantError,
            "The server did not grant temporary Early Access.",
          );
          modalState.grantFailure = failure.message;
        }
      }
      await refreshFromServer({ silent: true });
      persistData();
      modalState.submitting = false;
      modalState.feedback = {
        tone: modalState.grantFailure ? "warning" : "success",
        text: modalState.grantFailure
          ? "Interest was recorded. The separate grant request was not activated."
          : modalState.grantResult
            ? "Interest was recorded and the server returned an authoritative active grant."
            : "Interest was recorded. No subscription or activation was created.",
      };
      render();
      return true;
    } catch (error) {
      const failure = commercialFailurePresentation(
        error,
        "The server did not record this paid-feature interest.",
      );
      modalState.submitting = false;
      modalState.feedback = { tone: "danger", text: failure.message };
      render();
      return false;
    }
  }

  async function withdrawCommercialInterest(id) {
    const billingAccountId = commercialRequestAccountId();
    if (!billingAccountId) return false;
    const interestId = String(id || state.data?.commercialInterest?.id || "").trim();
    if (!interestId || !canUseApi()) {
      setCommercialFeedback({
        tone: "danger",
        category: "authorization",
        title: "Reservation withdrawal unavailable",
        message: "A live authenticated server session and an active reservation are required.",
        code: "commercial_interest_not_found",
      });
      return false;
    }
    state.commercialAction = { pending: "withdraw", feedback: null, retry: null };
    render();
    try {
      const response = await apiFetch(billingAccountQueryPath(
        `/commercial/interests/${encodeURIComponent(interestId)}`,
        billingAccountId,
      ), {
        method: "DELETE",
      });
      const returned = normalizeCommercialInterest(response);
      const current = returned || state.data?.commercialInterest;
      if (current) {
        state.data.commercialInterest = {
          ...current,
          status: "withdrawn",
          withdrawnAt: current.withdrawnAt || new Date().toISOString(),
        };
        if (state.data.billingSummary) {
          state.data.billingSummary.interest = state.data.commercialInterest;
        }
      }
      await refreshFromServer({ silent: true });
      state.commercialAction = {
        pending: null,
        retry: null,
        feedback: {
          tone: "success",
          category: "withdrawal",
          title: "Reservation withdrawn",
          message: "The server withdrew launch and optional marketing consent and canceled pending optional notification work.",
          code: "commercial_interest_withdrawn",
        },
      };
      persistData();
      render();
      return true;
    } catch (error) {
      const feedback = commercialFailurePresentation(
        error,
        "The server did not complete reservation withdrawal.",
      );
      state.commercialAction = {
        pending: null,
        feedback: { ...feedback, retryable: true },
        retry: {
          type: "withdraw",
          request: { id: interestId, billingAccountId },
        },
      };
      render();
      return false;
    }
  }

  async function requestEarlyAccess(request = {}, options = {}) {
    const billingAccountId = commercialRequestAccountId(request.billingAccountId);
    if (!billingAccountId) return false;
    const catalog = state.data?.commercialCatalog;
    const summary = state.data?.billingSummary;
    const interest = state.data?.commercialInterest || summary?.interest || null;
    const interestId = String(
      request.interestId
      || interest?.id
      || "",
    ).trim();
    const entitlementKey = String(request.entitlementKey || "").trim();
    const source = request.source === "pricing" ? "pricing" : "plan_limit_reached";
    const planPriceId = String(
      request.planPriceId
      || interest?.planPriceId
      || catalog?.promotion?.planPriceId
      || ensureArray(catalog?.plans).find((plan) => plan.key === "team")?.prices?.[0]?.id
      || "",
    ).trim();
    const selected = planPriceId ? findCatalogPrice(catalog, planPriceId) : null;
    if (!entitlementKey || (!interestId && (!selected || !Number.isInteger(catalog?.catalogRevision)))) {
      setCommercialFeedback({
        tone: "warning",
        category: "validation",
        title: !entitlementKey ? "A server entitlement is required" : "Refresh the current catalog before requesting Early Access",
        message: !entitlementKey
          ? "Console cannot infer which entitlement triggered this request. Refresh current usage and retry from its contextual limit notice."
          : "The server requires either the current interest or an immutable catalog price and catalog revision. Console will not invent either value.",
        code: !entitlementKey ? "entitlement_required" : "commercial_catalog_required",
      });
      return false;
    }
    if (!canUseApi()) {
      setCommercialFeedback({
        tone: "warning",
        category: "preview",
        title: "Preview cannot grant Early Access",
        message: "The server must recheck current usage, billing authority, and one-time eligibility inside the grant transaction.",
        code: "SPL-CONSOLE-COMMERCIAL-PREVIEW",
      });
      return false;
    }
    const context = commercialActionContext();
    const idempotencyKey = request.idempotencyKey || commercialIdempotencyKey("grant");
    state.commercialAction = { pending: "grant", feedback: null, retry: null };
    render();
    try {
      const payload = {
        billing_account_id: billingAccountId,
        ...(interestId
          ? { interest_id: interestId }
          : {
              plan_price_id: planPriceId,
              catalog_revision: catalog.catalogRevision,
            }),
        entitlement_key: entitlementKey,
        source,
      };
      const response = await apiFetch("/commercial/early-access-requests", {
        method: "POST",
        headers: { "Idempotency-Key": idempotencyKey },
        body: JSON.stringify(payload),
      });
      if (!isCurrentCommercialContext(context)) return false;
      rememberCommercialGrant(response);
      await refreshFromServer({ silent: true });
      if (!isCurrentCommercialContext(context)) return false;
      state.commercialAction = {
        pending: null,
        retry: null,
        feedback: {
          tone: "success",
          category: "grant",
          title: "Early Access grant active",
          message: "The server granted temporary access. This is not a subscription and no payment was collected.",
          code: "early_access_granted",
        },
      };
      persistData();
      render();
      return true;
    } catch (error) {
      if (!isCurrentCommercialContext(context)) return false;
      if (isStaleCommercialRevision(error) && options.allowStaleRetry !== false) {
        const priorRevision = summary?.entitlementRevision;
        const priorCatalogRevision = catalog?.catalogRevision;
        const recovery = await refreshCommercialRecovery(context, error);
        if (!recovery.current) return false;
        if (!recovery.fresh) error = recovery.error;
        if (
          recovery.fresh && (
            state.data?.billingSummary?.entitlementRevision !== priorRevision
            || state.data?.commercialCatalog?.catalogRevision !== priorCatalogRevision
          )
        ) {
          if (!interestId && !findCatalogPrice(state.data?.commercialCatalog, planPriceId)) {
            setCommercialFeedback({
              tone: "warning", category: "validation",
              title: "Select a current catalog price",
              message: "The selected price is no longer offered. Review the current catalog and select a price before requesting Early Access.",
              code: "SPL-CONSOLE-COMMERCIAL-PRICE",
            });
            return false;
          }
          return requestEarlyAccess({
            ...request,
            interestId,
            entitlementKey,
            planPriceId,
            source,
            idempotencyKey: commercialIdempotencyKey("grant-refreshed"),
            billingAccountId,
          }, { allowStaleRetry: false });
        }
      }
      const feedback = commercialFailurePresentation(
        error,
        "The server did not grant temporary Early Access.",
      );
      state.commercialAction = {
        pending: null,
        feedback: { ...feedback, retryable: true },
        retry: {
          context,
          refreshKey: error.recoveryKey || null,
          type: "grant",
          request: {
            ...request,
            interestId,
            entitlementKey,
            planPriceId,
            source,
            idempotencyKey,
            billingAccountId,
          },
        },
      };
      render();
      return false;
    }
  }

  async function selectWorkerEligibility(formOrRequest = {}) {
    const request = workerEligibilityRequest(formOrRequest);
    const billingAccountId = commercialRequestAccountId(request.billingAccountId);
    if (!billingAccountId) return false;
    const selection = state.data?.billingSummary?.workerEligibility;
    const required = selection?.requiredEligibleWorkerCount;
    if (
      selection?.canSelect !== true
      || !Number.isInteger(required)
      || !Number.isInteger(request.stateRevision)
      || request.stateRevision < 1
      || !Number.isInteger(request.entitlementRevision)
      || request.entitlementRevision < 1
    ) {
      setCommercialFeedback({
        tone: "danger",
        category: "authorization",
        title: "Worker eligibility selection unavailable",
        message: "Refresh Billing with the billing-account owner. Console will not infer payer authority, the eligible count, or commercial revisions.",
        code: "billing_account_owner_required",
      });
      return false;
    }
    if (request.eligibleWorkerIds.length !== required) {
      setCommercialFeedback({
        tone: "warning",
        category: "validation",
        title: `Select exactly ${required} Worker${required === 1 ? "" : "s"}`,
        message: "The server owns the current allowance. Grandfathered Workers are preserved separately and cannot be changed by this selection.",
        code: "worker_eligibility_selection_invalid",
      });
      return false;
    }
    if (!canUseApi()) {
      setCommercialFeedback({
        tone: "warning",
        category: "preview",
        title: "Preview cannot change Worker eligibility",
        message: "A live server session must verify billing ownership and replace the exact eligible Worker set transactionally.",
        code: "SPL-CONSOLE-COMMERCIAL-PREVIEW",
      });
      return false;
    }
    const context = commercialActionContext();
    state.commercialAction = {
      pending: "worker-eligibility",
      feedback: null,
      retry: null,
    };
    render();
    try {
      await apiFetch("/billing/worker-eligibility", {
        method: "PUT",
        body: JSON.stringify({
          billing_account_id: billingAccountId,
          eligible_worker_ids: request.eligibleWorkerIds,
          state_revision: request.stateRevision,
          entitlement_revision: request.entitlementRevision,
        }),
      });
      if (!isCurrentCommercialContext(context)) return false;
      await refreshFromServer({ silent: true });
      if (!isCurrentCommercialContext(context)) return false;
      state.commercialAction = {
        pending: null,
        retry: null,
        feedback: {
          tone: "success",
          category: "worker_eligibility",
          title: "Eligible Workers updated",
          message: "The server replaced the eligible set without enabling, disabling, or deleting any Worker.",
          code: "worker_eligibility_selected",
        },
      };
      persistData();
      render();
      return true;
    } catch (error) {
      if (!isCurrentCommercialContext(context)) return false;
      if (isStaleCommercialRevision(error)) {
        const recovery = await refreshCommercialRecovery(context, error);
        if (!recovery.current) return false;
        if (!recovery.fresh) {
          setCommercialFeedback({
            ...commercialFailurePresentation(recovery.error),
            retryable: true,
          });
          return false;
        }
        state.commercialAction = {
          pending: null,
          retry: null,
          feedback: {
            ...commercialFailurePresentation(
              error,
              "Commercial state changed before the Worker selection committed.",
            ),
            message: "Console refreshed the current Worker allowance and revisions. Review the current list and submit again; the prior choice was not replayed.",
            retryable: false,
          },
        };
        render();
        return false;
      }
      const feedback = commercialFailurePresentation(
        error,
        "The server did not update Worker eligibility.",
      );
      state.commercialAction = {
        pending: null,
        feedback: { ...feedback, retryable: true },
        retry: {
          context,
          type: "worker-eligibility",
          request: { ...request, billingAccountId },
        },
      };
      render();
      return false;
    }
  }

  async function retryCommercialAction() {
    const retry = state.commercialAction?.retry;
    if (!retry) return false;
    if (retry.context && !isCurrentCommercialContext(retry.context)) return false;
    if (retry.refreshKey) {
      const recovery = await refreshCommercialRecovery(retry.context, {
        serverCode: retry.refreshKey === "commercialCatalog" ? "catalog_revision_stale" : "entitlement_revision_stale",
      });
      if (!recovery.current || !recovery.fresh) return false;
      // The legacy endpoints bind the key to the revision-bearing request;
      // feature interests intentionally retain their original logical key.
      if (retry.type === "grant" || retry.request.contractPath !== "feature") {
        retry.request = { ...retry.request, idempotencyKey: commercialIdempotencyKey(`${retry.type}-refreshed`) };
      }
    }
    if (retry.type === "reserve") return reserveCommercialInterest(retry.request);
    if (retry.type === "billing-account") {
      return selectBillingAccount(retry.request);
    }
    if (retry.type === "withdraw") {
      if (!commercialRequestAccountId(retry.request.billingAccountId)) return false;
      return withdrawCommercialInterest(retry.request.id);
    }
    if (retry.type === "grant") return requestEarlyAccess(retry.request);
    if (retry.type === "worker-eligibility") {
      return selectWorkerEligibility(retry.request);
    }
    return false;
  }

  async function recordPricingViewed() {
    const revision = state.data?.commercialCatalog?.catalogRevision;
    if (!Number.isInteger(revision) || !canUseApi()) return false;
    const intent = ensureCommercialIntentState();
    if (intent.pricingViewedRevisions.includes(revision)) return false;
    intent.pricingViewedRevisions.push(revision);
    return recordCommercialIntent("pricing_viewed", {
      surface: "console_settings",
      catalog_revision: revision,
      authenticated: true,
      referral_category: null,
    });
  }

  async function recordCommercialPlanSelected(planPriceId, surface = "console_settings") {
    if (!canUseApi()) return false;
    const selected = findCatalogPrice(state.data?.commercialCatalog, planPriceId);
    if (!selected) return false;
    const normalizedSurface = surface === "limit_recovery"
      ? "limit_recovery"
      : "console_settings";
    const intent = ensureCommercialIntentState();
    const selectionKey = `${normalizedSurface}:${selected.price.id}`;
    if (intent.lastPlanSelection === selectionKey) return false;
    intent.lastPlanSelection = selectionKey;
    return recordCommercialIntent("plan_selected", {
      plan_key: selected.plan.key,
      billing_interval: selected.price.billingInterval,
      plan_price_id: selected.price.id,
      surface: normalizedSurface,
    });
  }

  async function recordCommercialIntent(eventName, properties) {
    try {
      const idempotencyKey = commercialIdempotencyKey(`intent-${eventName}`);
      const billingAccountId = commercialRequestAccountId(undefined, { feedback: false });
      if (!billingAccountId) return false;
      await apiFetch(billingAccountQueryPath("/commercial/events", billingAccountId), {
        method: "POST",
        body: JSON.stringify({
          event_name: eventName,
          schema_version: 1,
          idempotency_key: idempotencyKey,
          properties,
        }),
      });
      return true;
    } catch {
      // Commercial intent analytics are explicitly best effort. A sink or
      // validation failure must never block pricing, reservation, or recovery.
      return false;
    }
  }

  function ensureCommercialIntentState() {
    state.commercialIntent = {
      pricingViewedRevisions: ensureArray(
        state.commercialIntent?.pricingViewedRevisions,
      ).filter(Number.isInteger),
      lastPlanSelection: String(
        state.commercialIntent?.lastPlanSelection || "",
      ),
    };
    return state.commercialIntent;
  }

  function commercialInterestRequest(formOrRequest) {
    if (formOrRequest && typeof formOrRequest === "object" && !formOrRequest.elements) {
      return {
        planPriceId: String(formOrRequest.planPriceId || "").trim(),
        source: String(formOrRequest.source || "console_settings").trim(),
        launchNoticeConsent: Boolean(formOrRequest.launchNoticeConsent),
        marketingConsent: Boolean(formOrRequest.marketingConsent),
        consentVersion: String(formOrRequest.consentVersion || "").trim(),
        idempotencyKey: String(formOrRequest.idempotencyKey || "").trim(),
        billingAccountId: String(formOrRequest.billingAccountId || "").trim(),
        contractPath: ["feature", "legacy"].includes(formOrRequest.contractPath)
          ? formOrRequest.contractPath
          : "",
      };
    }
    const data = new FormData(formOrRequest);
    return {
      planPriceId: String(data.get("planPriceId") || "").trim(),
      source: "console_settings",
      launchNoticeConsent: data.get("launchNoticeConsent") === "true",
      marketingConsent: data.get("marketingConsent") === "true",
      consentVersion: String(data.get("consentVersion") || "").trim(),
      idempotencyKey: "",
      billingAccountId: "",
      contractPath: "",
    };
  }

  function workerEligibilityRequest(formOrRequest) {
    if (formOrRequest && typeof formOrRequest === "object" && !formOrRequest.elements) {
      return {
        eligibleWorkerIds: [...new Set(ensureArray(
          formOrRequest.eligibleWorkerIds,
        ).map((value) => String(value).trim()).filter(Boolean))].sort(),
        stateRevision: Number(formOrRequest.stateRevision),
        entitlementRevision: Number(formOrRequest.entitlementRevision),
        billingAccountId: String(formOrRequest.billingAccountId || "").trim(),
      };
    }
    const data = new FormData(formOrRequest);
    return {
      eligibleWorkerIds: [...new Set(
        data.getAll("eligibleWorkerIds")
          .map((value) => String(value).trim())
          .filter(Boolean),
      )].sort(),
      stateRevision: Number(data.get("stateRevision")),
      entitlementRevision: Number(data.get("entitlementRevision")),
      billingAccountId: "",
    };
  }

  function billingAccountSelectionRequest(formOrRequest) {
    if (typeof formOrRequest === "string") return formOrRequest.trim();
    if (formOrRequest && typeof formOrRequest === "object" && !formOrRequest.elements) {
      return String(formOrRequest.billingAccountId || "").trim();
    }
    return String(new FormData(formOrRequest).get("billingAccountId") || "").trim();
  }

  function commercialActionContext() {
    return {
      session: state.session,
      identity: JSON.stringify([
        state.session?.token, state.session?.userId, state.session?.ownerId,
        state.session?.team, state.session?.role, state.session?.scopes,
        state.activeBillingAccountId,
      ]),
    };
  }

  function isCurrentCommercialContext(context) {
    return state.session === context.session
      && context.identity === commercialActionContext().identity;
  }

  async function refreshCommercialRecovery(context, error) {
    const key = error.serverCode === "catalog_revision_stale" ? "commercialCatalog" : "billingSummary";
    let refreshed = false;
    try {
      refreshed = await refreshFromServer({ silent: true, refreshKeys: [key] });
    } catch {
      // Keep the original operation recoverable without claiming fresh data.
    }
    if (!isCurrentCommercialContext(context)) return { current: false, fresh: false };
    const status = state.endpointStatus?.[key];
    const fresh = refreshed === true && status?.ok === true && status.cached !== true && status.skipped !== true;
    return {
      current: true, fresh,
      error: Object.assign(new Error("Current commercial data could not be refreshed. Retry after the service recovers; the request was not replayed."), {
        serverCode: "commercial_recovery_refresh_failed", recoveryKey: key,
      }),
    };
  }

  function commercialRequestAccountId(requestedId = "", { feedback = true } = {}) {
    const current = String(state.activeBillingAccountId || "").trim();
    const requested = String(requestedId || "").trim();
    if (current && (!requested || requested === current)) return current;
    if (feedback) {
      setCommercialFeedback({
        tone: "warning",
        category: "billing_account",
        title: requested && requested !== current
          ? "Billing account selection changed"
          : "Select a billing account",
        message: requested && requested !== current
          ? "The prior request belonged to a different billing-account context and was not replayed. Review the current account and submit again."
          : "Choose an authorized billing account before loading or changing commercial data.",
        code: requested && requested !== current
          ? "billing_account_context_changed"
          : "billing_account_selection_required",
      });
    }
    return "";
  }

  function clearAccountScopedCommercialData() {
    if (!state.data) return;
    state.data.billingSummary = null;
    state.data.commercialInterest = null;
    state.data.commercialAccessGrant = null;
    state.data.entitlementSnapshot = null;
    state.data.usage = [];
    state.data.overLimitResources = [];
    state.commercialIntent = {
      pricingViewedRevisions: [],
      lastPlanSelection: "",
    };
    state.endpointStatus = {
      ...(state.endpointStatus || {}),
      billingSummary: {
        ok: true,
        skipped: true,
        path: "/billing/summary",
      },
      commercialAccessGrant: {
        ok: true,
        skipped: true,
        path: "/commercial/early-access-grants/current",
      },
    };
  }

  function rememberCommercialInterest(response) {
    const interest = normalizeCommercialInterest(response);
    if (!interest) return;
    state.data.commercialInterest = interest;
    if (state.data.billingSummary) state.data.billingSummary.interest = interest;
  }

  function rememberCommercialGrant(response) {
    const grant = normalizeCommercialGrant(response);
    if (!grant) return;
    state.data.commercialAccessGrant = grant;
    if (state.data.billingSummary) state.data.billingSummary.activeGrant = grant;
  }

  function setCommercialFeedback(feedback) {
    state.commercialAction = { pending: null, retry: null, feedback };
    render();
  }

  function commercialIdempotencyKey(prefix) {
    if (typeof globalThis.crypto?.randomUUID === "function") {
      return `${prefix}:${globalThis.crypto.randomUUID()}`;
    }
    return `${prefix}:${Date.now()}:${Math.random().toString(16).slice(2)}`;
  }

  async function loadMoreCollection(scope) {
    const page = state.collectionPages?.[scope];
    if (!["runs", "activity"].includes(scope) || !page?.hasMore || !page.nextCursor) return false;
    if (!canUseApi()) {
      state.toast = { tone: "danger", text: "Loading more records requires a live server session." };
      render();
      return false;
    }
    state.collectionPages[scope] = { ...page, loading: true, error: "", diagnosticCode: "" };
    render();
    try {
      const path = collectionRequestPath(scope === "runs" ? "/runs" : "/activity", {
        cursor: page.nextCursor,
        limit: page.limit,
        itemContract: scope === "activity" ? "activity_feed/v1" : "",
      });
      const response = await apiFetch(path);
      const normalized = normalizeCursorPageResponse(response, {
        expectedItemContract: scope === "activity" ? "activity_feed/v1" : "",
      });
      if (normalized.page.error) throw new Error(normalized.page.error);
      const mapped = scope === "runs"
        ? mapServerRuns(normalized.items)
        : mapServerActivity(normalized.items);
      state.data[scope] = mergeCollectionItems(state.data[scope], mapped, { append: true });
      state.collectionPages[scope] = mergeCollectionPage(page, normalized.page, { append: true });
      persistData();
      render();
      return true;
    } catch (error) {
      state.collectionPages[scope] = {
        ...page,
        loading: false,
        error: cleanError(error),
        diagnosticCode: `SPL-CONSOLE-${scope.toUpperCase()}-PAGE`,
      };
      render();
      return false;
    }
  }

  async function dismissNotice(id) {
    if (!id || !canUseApi()) return;
    try {
      await apiFetch(`/console/notices/${encodeURIComponent(id)}/dismiss`, {
        method: "POST",
      });
      state.data.notices = ensureArray(state.data.notices).filter((notice) => notice.id !== id);
      persistData();
      render();
    } catch (error) {
      state.toast = {
        tone: "danger",
        text: `Server could not dismiss this notice: ${cleanError(error)}`,
      };
      render();
    }
  }

  async function confirmAction(form) {
    const formData = new FormData(form);
    const command = formData.get("command")?.toString() || "";
    if (command === "revokeToken") {
      const revoked = await revokeToken(formData.get("id")?.toString() || "");
      if (revoked) closeModal();
      return;
    }
    if (command === "archiveResource") {
      archiveResource({
        resourceType: formData.get("resourceType")?.toString() || "",
        id: formData.get("id")?.toString() || "",
        name: formData.get("name")?.toString() || "",
      });
      closeModal();
      return;
    }
    if (command === "changeResourceLifecycle") {
      closeModal();
      await changeResourceLifecycle({
        resourceType: formData.get("resourceType")?.toString() || "",
        id: formData.get("id")?.toString() || "",
        targetState: formData.get("targetState")?.toString() || "",
        expectedRevision: Number(formData.get("expectedRevision") || 0),
      });
      return;
    }
    if (command === "cancelAccessRequest") {
      closeModal();
      await cancelAccessRequest(formData.get("id")?.toString() || "");
      return;
    }
    if (command === "revokeSession") {
      closeModal();
      await revokeSession(
        formData.get("id")?.toString() || "",
        formData.get("current")?.toString() === "true",
      );
      return;
    }
    if (command === "revokeOtherSessions") {
      closeModal();
      await revokeOtherSessions();
      return;
    }
    closeModal();
    if (command === "revokeGrant") {
      await revokeGrant({
        resourceType: formData.get("resourceType")?.toString() || "",
        resourceRef: formData.get("resourceRef")?.toString() || "",
        grantee: formData.get("grantee")?.toString() || "",
        granteeId: formData.get("granteeId")?.toString() || "",
        granteeType: formData.get("granteeType")?.toString() || "user",
        grantId: formData.get("grantId")?.toString() || "",
        sourceTable: formData.get("sourceTable")?.toString() || "",
      });
      return;
    }
    if (command === "removeLibraryEntry") {
      await removeLibraryEntry({
        libraryId: formData.get("libraryId")?.toString() || "",
        libraryRef: formData.get("libraryRef")?.toString() || "",
        entryId: formData.get("entryId")?.toString() || "",
        displayName: formData.get("displayName")?.toString() || "this entry",
      });
      return;
    }
    if (command === "cancelRun") {
      await cancelRun(formData.get("id")?.toString() || "");
      return;
    }
    if (command === "retryRun") {
      await retryRun(formData.get("id")?.toString() || "");
      return;
    }
    if (command === "removeMember") {
      await removeTeamMember(
        formData.get("teamRef")?.toString() || "",
        formData.get("id")?.toString() || "",
      );
    }
  }

  function labelKey(value) {
    return String(value || "").trim().replace(/\s+/g, " ").toLowerCase();
  }

  function switchTeam(teamId) {
    const team = state.data.teams.find((item) => item.id === teamId || item.slug === teamId);
    if (!team) return;
    state.activeTeamId = team.id;
    state.data.team = team;
    persistData();
    render();
  }

  function invalidateLibraryDetail(library) {
    if (!library || !state.details?.libraries) return;
    delete state.details.libraries[library.id];
    delete state.details.libraries[library.slug];
  }

  async function resolveTeamInvite(id, action) {
    if (!canUseApi()) {
      state.toast = { tone: "danger", text: "Team invite flow requires a server connection." };
      render();
      return;
    }
    try {
      await apiFetch(`/team-invites/${encodeURIComponent(id)}/${action}`, { method: "POST" });
      await refreshFromServer({ silent: true });
      state.toast = { tone: "success", text: `Invite ${action === "accept" ? "accepted" : "rejected"}.` };
      render();
    } catch (error) {
      state.toast = { tone: "danger", text: `Server could not update this invite: ${cleanError(error)}` };
      render();
    }
  }

  async function changeMemberRole(teamRef, memberId, role) {
    if (!teamRef || !memberId) return;
    if (canUseApi()) {
      try {
        await apiFetch(`/teams/${encodeURIComponent(teamRef)}/members/${encodeURIComponent(memberId)}`, {
          method: "PUT",
          body: JSON.stringify({ role }),
        });
        await refreshFromServer({ silent: true });
        state.toast = { tone: "success", text: `${memberId} role updated.` };
        render();
        return;
      } catch (error) {
        state.toast = { tone: "danger", text: `Server could not update member role: ${cleanError(error)}` };
        await refreshFromServer({ silent: true });
        render();
        return;
      }
    }

    const member = state.data.team.members.find((item) => item.id === memberId);
    if (member) member.role = role;
    addActivity("team", "Member role updated", `${memberId} -> ${role}`);
    persistData();
    render();
  }

  async function removeTeamMember(teamRef, memberId) {
    if (!teamRef || !memberId) return;
    if (canUseApi()) {
      try {
        await apiFetch(`/teams/${encodeURIComponent(teamRef)}/members/${encodeURIComponent(memberId)}`, { method: "DELETE" });
        await refreshFromServer({ silent: true });
        state.toast = { tone: "success", text: `${memberId} removed.` };
        render();
        return;
      } catch (error) {
        state.toast = { tone: "danger", text: `Server could not remove this member: ${cleanError(error)}` };
        render();
        return;
      }
    }

    state.data.team.members = state.data.team.members.filter((member) => member.id !== memberId);
    addActivity("team", "Member removed", memberId);
    persistData();
    render();
  }

  async function revokeGrant({ resourceType, resourceRef, grantee, granteeId, granteeType, grantId, sourceTable }) {
    const revokeGrantee = granteeId || grantee;
    if (!resourceType || !resourceRef || (!revokeGrantee && !grantId)) return;

    if (canUseApi()) {
      try {
        const library = resourceType === "library"
          ? ensureArray(state.data.libraries).find((item) => item.id === resourceRef)
          : null;
        if (library && !isOwnedLibrary(library, state.session.userId)) {
          throw new Error("Read-only library. Only the owner can revoke its grants.");
        }
        const path = sourceTable === "access_grants" && grantId
          ? `/access/grants/${encodeURIComponent(grantId)}`
          : resourceType === "machine"
            ? `/machines/${encodeURIComponent(resourceRef)}/grants/${encodeURIComponent(revokeGrantee)}/revoke`
            : libraryWritePath(
                library,
                `/grants/${encodeURIComponent(revokeGrantee)}/revoke`,
              );
        await apiFetch(path, {
          method: sourceTable === "access_grants" && grantId ? "DELETE" : "POST",
        });
        await refreshFromServer({ silent: true });
        state.toast = { tone: "success", text: "Access grant revoked." };
        render();
        return;
      } catch (error) {
        state.toast = { tone: "danger", text: `Server could not revoke this grant: ${cleanError(error)}` };
        render();
        return;
      }
    }

    state.data.grants = state.data.grants.filter((grant) => !(
      grant.resourceType === resourceType &&
      (grant.resourceRef === resourceRef || grant.resourceId === resourceRef || grant.resourceName === resourceRef) &&
      [grant.granteeId, grant.granteeRef, grant.grantee].map(labelKey).includes(labelKey(revokeGrantee || grantee)) &&
      (grant.granteeType || "user") === (granteeType || "user")
    ));
    addActivity("access", "Access revoked", `${resourceRef} revoked for ${grantee}`);
    persistData();
    render();
  }

  async function removeLibraryEntry({ libraryId, libraryRef, entryId, displayName }) {
    if (!libraryId || !entryId) return;
    const library = state.data.libraries.find((item) => item.id === libraryId || item.slug === libraryRef);
    if (!canUseApi()) {
      state.toast = { tone: "danger", text: "Removing library entries requires a server connection." };
      render();
      return;
    }
    if (!isOwnedLibrary(library, state.session.userId)) {
      state.toast = { tone: "danger", text: "Read-only library. Only the owner can remove entries." };
      render();
      return;
    }

    try {
      await apiFetch(libraryWritePath(library, `/entries/${encodeURIComponent(entryId)}`), {
        method: "DELETE",
      });
      invalidateLibraryDetail(library);
      await refreshFromServer({ silent: true });
      state.toast = { tone: "success", text: `${displayName} removed from ${library?.name || libraryRef}.` };
      render();
    } catch (error) {
      state.toast = { tone: "danger", text: `Server could not remove this entry: ${cleanError(error)}` };
      render();
    }
  }

  async function revokeToken(id) {
    const token = state.data.tokens.find((item) => item.id === id);
    if (!token) return false;

    if (canUseApi()) {
      try {
        await apiFetch(`/tokens/${encodeURIComponent(id)}/revoke`, { method: "POST" });
        await refreshFromServer({ silent: true });
        state.toast = { tone: "success", text: `${token.name} revoked on server.` };
        render();
        return true;
      } catch (error) {
        state.toast = {
          tone: "danger",
          text: `Server could not revoke this credential: ${cleanError(error)}`,
        };
        render();
        return false;
      }
    }

    token.status = "revoked";
    addActivity("token", "Credential revoked", token.name);
    persistData();
    render();
    return true;
  }

  async function rotateTokenAndCopy(id) {
    const token = state.data.tokens.find((item) => item.id === id);
    if (!token) return false;
    if (!canUseApi()) {
      state.toast = { tone: "danger", text: "Credential rotation requires a server connection." };
      render();
      return false;
    }

    state.pendingAction = `rotate-token:${id}`;
    render();
    try {
      const rotated = await apiFetch(`/tokens/${encodeURIComponent(id)}/rotate`, { method: "POST" });
      const mapped = mapServerTokens([rotated])[0] || rotated;
      const secret = tokenSecretValue(mapped) || rotated.token || "";
      if (!secret) throw new Error("server did not return the full token secret");
      Object.assign(token, mapped, {
        token: secret,
        tokenSecret: secret,
        secret,
      });
      persistData();
      try {
        await navigator.clipboard.writeText(secret);
      } catch {
        state.toast = { tone: "danger", text: `${token.name} rotated, but clipboard is unavailable.` };
        return false;
      }
      addActivity("token", "Credential rotated", `${token.name} rotated and its token secret copied`);
      state.toast = { tone: "success", text: `${token.name} rotated and its token secret copied.` };
      return true;
    } catch (error) {
      state.toast = {
        tone: "danger",
        text: `Server could not rotate this token: ${cleanError(error)}`,
      };
      return false;
    } finally {
      state.pendingAction = null;
      render();
    }
  }

  function archiveResource({ resourceType, id, name }) {
    const key = archiveKey(resourceType);
    if (!key || !id) return;
    ensureArchiveState();
    if (!state.ui.archived[key].includes(id)) {
      state.ui.archived[key] = [...state.ui.archived[key], id];
    }
    state.toast = { tone: "success", text: `${name || resourceLabel(resourceType)} hidden in this browser only.` };
    persistUi();
    render();
  }

  function restoreResource(resourceType, id) {
    const key = archiveKey(resourceType);
    if (!key || !id) return;
    ensureArchiveState();
    state.ui.archived[key] = state.ui.archived[key].filter((item) => item !== id);
    state.toast = { tone: "success", text: `${resourceLabel(resourceType)} shown again in this browser.` };
    persistUi();
    render();
  }

  function toggleFavoriteLibrary(id) {
    if (!id) return;
    state.ui.libraryShortcuts = {
      favorites: ensureArray(state.ui.libraryShortcuts?.favorites),
      recent: ensureArray(state.ui.libraryShortcuts?.recent),
    };
    const favorites = state.ui.libraryShortcuts.favorites;
    const isFavorite = favorites.includes(id);
    state.ui.libraryShortcuts.favorites = isFavorite
      ? favorites.filter((item) => item !== id)
      : [id, ...favorites.filter((item) => item !== id)];
    state.toast = {
      tone: "success",
      text: isFavorite
        ? "Library removed from browser favorites."
        : "Library added to browser favorites.",
    };
    persistUi();
    render();
  }

  function reviewAttention(fingerprint) {
    if (!fingerprint) return;
    ensureAttentionReviewState();
    state.ui.attention.reviewedFingerprints = [
      ...state.ui.attention.reviewedFingerprints.filter(
        (item) => item !== fingerprint,
      ),
      fingerprint,
    ].slice(-200);
    persistUi();
    render();
  }

  function restoreAttention(fingerprint) {
    if (!fingerprint) return;
    ensureAttentionReviewState();
    state.ui.attention.reviewedFingerprints =
      state.ui.attention.reviewedFingerprints.filter(
        (item) => item !== fingerprint,
      );
    persistUi();
    render();
  }

  function toggleReviewedAttention() {
    ensureAttentionReviewState();
    state.ui.attention.showReviewed = !state.ui.attention.showReviewed;
    persistUi();
    render();
  }

  function ensureAttentionReviewState() {
    state.ui.attention = {
      reviewedFingerprints: ensureArray(
        state.ui.attention?.reviewedFingerprints,
      ),
      showReviewed: Boolean(state.ui.attention?.showReviewed),
    };
  }

  function ensureArchiveState() {
    state.ui.archived = {
      libraries: [],
      machines: [],
      ...(state.ui.archived || {}),
    };
    state.ui.archived.libraries = ensureArray(state.ui.archived.libraries);
    state.ui.archived.machines = ensureArray(state.ui.archived.machines);
  }

  function archiveKey(resourceType) {
    if (resourceType === "library" || resourceType === "libraries") return "libraries";
    if (resourceType === "machine" || resourceType === "machines" || resourceType === "daemon") return "machines";
    return "";
  }

  function resourceLabel(resourceType) {
    return archiveKey(resourceType) === "machines" ? "Worker" : "Library";
  }

  async function changeResourceLifecycle({
    resourceType,
    id,
    targetState,
    expectedRevision,
  }) {
    const config = lifecycleCommandConfig(resourceType, targetState);
    if (!config || !id) return false;
    if (!canUseApi()) {
      state.toast = {
        tone: "danger",
        text: `${config.label} requires a live server session. Preview and browser hiding do not change durable lifecycle.`,
      };
      render();
      return false;
    }
    state.pendingAction = `lifecycle:${resourceType}:${id}`;
    render();
    try {
      const response = await apiFetch(`/${config.collection}/${encodeURIComponent(id)}/${config.command}`, {
        method: "POST",
        body: JSON.stringify({ expected_revision: Number(expectedRevision) || 0 }),
      });
      const resource = config.collection === "libraries"
        ? ensureArray(state.data?.libraries).find((item) => item.id === id)
        : ensureArray(state.data?.machines).find((item) => item.id === id);
      const lifecycle = response?.lifecycle || (
        response?.state ? response : null
      );
      if (resource && lifecycle) {
        resource.lifecycle = {
          contract: lifecycle.contract || "resource_lifecycle/v1",
          state: lifecycle.state || targetState,
          revision: Number.isInteger(lifecycle.revision)
            ? lifecycle.revision
            : Number(expectedRevision) + 1,
          changedAt: lifecycle.changed_at || lifecycle.changedAt || new Date().toISOString(),
          changedBy: lifecycle.changed_by || lifecycle.changedBy || state.session.userId,
          reasonCode: lifecycle.reason_code || lifecycle.reasonCode || "operator_request",
          authoritative: true,
        };
      }
      await refreshFromServer({ silent: true });
      state.toast = { tone: "success", text: config.success };
      render();
      return true;
    } catch (error) {
      const revision = error?.serverDetails?.actual_revision
        ?? error?.serverDetails?.current_revision;
      const conflict = error?.serverCode === "resource_lifecycle_conflict"
        ? ` The server retained its current lifecycle${revision === undefined ? "" : ` at revision ${revision}`}.`
        : "";
      const commercial = commercialMutationFailure(error);
      state.toast = {
        tone: "danger",
        text: commercial
          ? `${commercial.title}: ${commercial.message}`
          : `${config.label} failed: ${cleanError(error)}${conflict}`,
      };
      if (commercial) {
        state.commercialAction = {
          pending: null,
          retry: null,
          feedback: commercial,
        };
      }
      await refreshFromServer({ silent: true });
      render();
      return false;
    } finally {
      state.pendingAction = null;
    }
  }

  async function cancelAccessRequest(id) {
    const request = ensureArray(state.data?.requests).find((item) => item.id === id);
    if (!request || request.direction !== "outbound" || request.status !== "pending") return false;
    if (!canUseApi()) {
      request.status = "cancelled";
      request.cancelledAt = new Date().toISOString();
      request.closedAt = request.cancelledAt;
      request.closedByUserId = state.session.userId;
      request.terminalReasonCode = "requester_cancelled";
      persistData();
      state.toast = { tone: "success", text: "Preview access request cancelled." };
      render();
      return true;
    }
    state.pendingAction = `cancel-request:${id}`;
    render();
    try {
      await apiFetch(`/access/requests/${encodeURIComponent(id)}/cancel`, {
        method: "POST",
      });
      await refreshFromServer({ silent: true });
      state.toast = { tone: "success", text: "Access request cancelled. No Grant was created." };
      render();
      return true;
    } catch (error) {
      const closedState = error?.serverDetails?.status
        ?? error?.serverDetails?.current_state;
      state.toast = {
        tone: "danger",
        text: error?.serverCode === "access_request_already_closed"
          ? `Cancellation lost a concurrent decision. The server retained ${closedState || "the current terminal state"}; refresh Access before acting again.`
          : `Server could not cancel this request: ${cleanError(error)}`,
      };
      await refreshFromServer({ silent: true });
      render();
      return false;
    } finally {
      state.pendingAction = null;
    }
  }

  async function revokeSession(id, current = false) {
    if (!id || !canUseApi()) {
      state.toast = { tone: "danger", text: "Session revocation requires a live server session." };
      render();
      return false;
    }
    state.pendingAction = `revoke-session:${id}`;
    render();
    try {
      await apiFetch(`/auth/sessions/${encodeURIComponent(id)}/revoke`, {
        method: "POST",
      });
      if (current) {
        clearSession();
        render();
        return true;
      }
      await refreshFromServer({ silent: true, scope: "sessions" });
      state.toast = { tone: "success", text: "Console session revoked." };
      render();
      return true;
    } catch (error) {
      state.toast = { tone: "danger", text: `Server could not revoke this session: ${cleanError(error)}` };
      render();
      return false;
    } finally {
      state.pendingAction = null;
    }
  }

  async function labelSession(form) {
    const formData = new FormData(form);
    const id = formData.get("sessionId")?.toString() || "";
    const clientLabel = formData.get("clientLabel")?.toString() || "";
    if (!id || !canUseApi()) {
      state.toast = {
        tone: "danger",
        text: "Session labels require a live server session.",
      };
      render();
      return false;
    }
    state.pendingAction = `label-session:${id}`;
    render();
    try {
      await apiFetch(`/auth/sessions/${encodeURIComponent(id)}`, {
        method: "PATCH",
        body: JSON.stringify({ client_label: clientLabel }),
      });
      await refreshFromServer({ silent: true, scope: "sessions" });
      state.toast = {
        tone: "success",
        text: clientLabel.trim() ? "Console session label saved." : "Console session label cleared.",
      };
      render();
      return true;
    } catch (error) {
      state.toast = {
        tone: "danger",
        text: `Server could not update this session label: ${cleanError(error)}`,
      };
      render();
      return false;
    } finally {
      state.pendingAction = null;
    }
  }

  async function revokeOtherSessions() {
    if (!canUseApi()) {
      state.toast = { tone: "danger", text: "Session revocation requires a live server session." };
      render();
      return false;
    }
    state.pendingAction = "revoke-other-sessions";
    render();
    try {
      await apiFetch("/auth/sessions/revoke-others", { method: "POST" });
      await refreshFromServer({ silent: true, scope: "sessions" });
      state.toast = {
        tone: "success",
        text: "Other Console sessions revoked. This current session remains active.",
      };
      render();
      return true;
    } catch (error) {
      state.toast = { tone: "danger", text: `Server could not revoke other sessions: ${cleanError(error)}` };
      render();
      return false;
    } finally {
      state.pendingAction = null;
    }
  }

  function lifecycleCommandConfig(resourceType, targetState) {
    if (resourceType === "library" && targetState === "archived") {
      return {
        collection: "libraries",
        command: "archive",
        label: "Library archive",
        success: "Library archived. Queued Runs targeting it were cancelled by server policy.",
      };
    }
    if (resourceType === "library" && targetState === "active") {
      return {
        collection: "libraries",
        command: "restore",
        label: "Library restore",
        success: "Library restored. Prior grants are effective only if they remain active.",
      };
    }
    if (resourceType === "machine" && targetState === "disabled") {
      return {
        collection: "machines",
        command: "disable",
        label: "Worker disable",
        success: "Worker disabled. Queued Runs remain held and are not retargeted.",
      };
    }
    if (resourceType === "machine" && targetState === "enabled") {
      return {
        collection: "machines",
        command: "enable",
        label: "Worker enable",
        success: "Worker enabled. Connection and execution evidence remain independent.",
      };
    }
    return null;
  }

  async function cancelRun(id) {
    if (!canUseApi()) {
      state.toast = { tone: "danger", text: "Run cancellation requires a server connection." };
      render();
      return;
    }
    state.pendingAction = `cancel:${id}`;
    render();
    try {
      const cancellation = await apiFetch(`/remote-runs/${encodeURIComponent(id)}/cancel`, { method: "POST" });
      delete state.details.runs[id];
      await refreshFromServer({ silent: true });
      state.toast = { tone: cancellation?.status==='cancelled'?"success":"info", text: cancellation?.status==='cancelled'?"Run cancelled.":cancellation?.status==='cancel_unknown'?"Worker END is unknown. The run will not be replayed.":"Cancellation requested. Waiting for worker END." };
      render();
    } catch (error) {
      state.toast = { tone: "danger", text: `Server could not cancel this run: ${cleanError(error)}` };
      render();
    } finally {
      state.pendingAction = null;
      render();
    }
  }

  async function retryRun(id) {
    if (!canUseApi()) {
      state.toast = { tone: "danger", text: "Run retry requires a server connection." };
      render();
      return;
    }
    state.pendingAction = `retry:${id}`;
    render();
    try {
      const retried = await apiFetch(`/remote-runs/${encodeURIComponent(id)}/retry`, { method: "POST" });
      if (!retried || typeof retried.id !== "string" || !retried.id.trim()) {
        throw new Error("retry response did not include a child Run ID");
      }
      if (retried.parent_run_id && retried.parent_run_id !== id) {
        throw new Error("retry response identified a different parent Run");
      }
      const [child] = mapServerRuns([retried]);
      if (!child?.id) {
        throw new Error("retry response could not be normalized as a child Run");
      }
      upsertRun(child);
      recordVisibleRetryChild(id, child);
      persistData();
      await refreshFromServer({ silent: true });
      // A partial refresh must not erase the authoritative child returned by
      // the successful create response.
      upsertRun(child);
      window.location.hash = `#run:${encodeURIComponent(child.id)}`;
      state.toast = {
        tone: "success",
        text: `Child Run ${child.id} created. User code may execute again.`,
      };
      render();
    } catch (error) {
      state.toast = { tone: "danger", text: `Server could not retry this run: ${cleanError(error)}` };
      render();
    } finally {
      state.pendingAction = null;
      render();
    }
  }

  function upsertRun(run) {
    const runs = ensureArray(state.data?.runs);
    const index = runs.findIndex((item) => item.id === run.id);
    if (index === -1) runs.unshift(run);
    else runs[index] = { ...runs[index], ...run };
    state.data.runs = runs;
  }

  function recordVisibleRetryChild(parentId, child) {
    const parentDetail = state.details?.runs?.[parentId];
    if (!parentDetail?.loaded) return;
    const lineage = parentDetail.lineage || {
      parentRunId: parentDetail.run?.parentRunId || "",
      parentState: parentDetail.run?.parentRunId ? "visible" : "none",
      parent: null,
      children: [],
      visibleChildCount: 0,
    };
    const childSummary = {
      id: child.id,
      status: child.status || "unknown",
      parentRunId: parentId,
      objectName: child.objectName || "",
      objectVersion: child.objectVersion ?? null,
      objectVersionId: child.objectVersionId || "",
      machineId: child.machineId || "",
      claimAttempts: child.claimAttempts ?? null,
      createdAt: child.createdAt || null,
      finishedAt: child.finishedAt || null,
      updatedAt: child.updatedAt || child.createdAt || null,
    };
    const children = ensureArray(lineage.children).filter((item) => item.id !== child.id);
    parentDetail.lineage = {
      ...lineage,
      children: [...children, childSummary],
      visibleChildCount: Math.max(
        Number(lineage.visibleChildCount) || 0,
        children.length + 1,
      ),
    };
    parentDetail.fieldPresence = {
      ...(parentDetail.fieldPresence || {}),
      lineage: true,
    };
  }

  async function togglePolicy(id) {
    const policy = state.data.team.policies.find((item) => item.id === id);
    if (!policy) return;

    if (canUseApi()) {
      try {
        await apiFetch(`/teams/${encodeURIComponent(state.data.team.id)}/policies/${encodeURIComponent(id)}`, {
          method: "PUT",
          body: JSON.stringify({ enabled: !policy.enabled }),
        });
        await refreshFromServer({ silent: true });
        state.toast = { tone: "success", text: "Team policy updated." };
        render();
        return;
      } catch (error) {
        state.toast = {
          tone: "danger",
          text: `Server could not update this team policy: ${cleanError(error)}`,
        };
        render();
        return;
      }
    }

    policy.enabled = !policy.enabled;
    addActivity("access", "Team policy changed", policy.label);
    persistData();
    render();
  }

  async function claimHandle(form) {
    if (!canUseApi()) {
      state.handleClaimError = "Handle claiming requires a server connection.";
      state.toast = { tone: "danger", text: state.handleClaimError };
      render();
      return;
    }
    const formData = new FormData(form);
    const handle = (formData.get("handle") || "").toString();
    state.pendingAction = "claim-handle";
    state.handleClaimError = "";
    render();
    try {
      const user = await apiFetch(`/users/${encodeURIComponent(state.session.userId)}/handle`, {
        method: "POST",
        body: JSON.stringify({ handle }),
      });
      if (
        !user?.handle
        || !Object.prototype.hasOwnProperty.call(user, "handle_claimed_at")
        || !user.handle_claimed_at
      ) {
        throw new Error("The server did not confirm the permanent handle claim.");
      }
      state.session.handle = user.handle;
      state.session.handleClaimedAt = user.handle_claimed_at;
      state.data.users = {
        ...(state.data.users || {}),
        [state.session.userId]: {
          ...(state.data.users?.[state.session.userId] || {}),
          handle: state.session.handle,
          display_name: user.display_name || state.session.name,
          status: user.status || "active",
        },
      };
      persistSession();
      persistData();
      await refreshFromServer({ silent: true });
      state.toast = { tone: "success", text: `@${state.session.handle} is now permanent.` };
      if (state.modal?.type === "chooseHandle") closeModal({ dismissed: false });
    } catch (error) {
      const message = error?.message || "request failed";
      state.handleClaimError = message;
      state.toast = { tone: "danger", text: message };
    } finally {
      state.pendingAction = null;
      render();
    }
  }

  async function updateOperationalSettings(form) {
    if (!canUseApi()) {
      state.toast = { tone: "danger", text: "Operational settings require a server connection." };
      render();
      return;
    }
    if (!hasServerScope("admin:write")) {
      state.toast = { tone: "danger", text: "This session cannot update operational settings." };
      render();
      return;
    }

    const formData = new FormData(form);
    const defaultLibrarySlug = formData.get("defaultLibrarySlug").toString().trim();
    const jobLeaseSeconds = Number(formData.get("jobLeaseSeconds").toString());
    const maxJobClaimAttempts = Number.parseInt(formData.get("maxJobClaimAttempts").toString(), 10);
    const remoteRunRetentionDays = Number(formData.get("remoteRunRetentionDays").toString());
    const staleConnectionRetentionDays = Number(formData.get("staleConnectionRetentionDays").toString());
    if (
      !defaultLibrarySlug ||
      !Number.isFinite(jobLeaseSeconds) ||
      jobLeaseSeconds <= 0 ||
      !Number.isFinite(maxJobClaimAttempts) ||
      maxJobClaimAttempts < 1 ||
      !Number.isFinite(remoteRunRetentionDays) ||
      remoteRunRetentionDays <= 0 ||
      !Number.isFinite(staleConnectionRetentionDays) ||
      staleConnectionRetentionDays <= 0
    ) {
      state.toast = { tone: "danger", text: "Operational settings must use a library slug and positive numeric values." };
      render();
      return;
    }

    try {
      await apiFetch("/settings/operational", {
        method: "PUT",
        body: JSON.stringify({
          values: {
            default_library_slug: defaultLibrarySlug,
            job_lease_seconds: jobLeaseSeconds,
            max_job_claim_attempts: maxJobClaimAttempts,
            remote_run_retention_days: remoteRunRetentionDays,
            stale_connection_retention_days: staleConnectionRetentionDays,
          },
        }),
      });
      await refreshFromServer({ silent: true });
      state.toast = { tone: "success", text: "Operational settings updated." };
      render();
    } catch (error) {
      state.toast = { tone: "danger", text: `Server could not update operational settings: ${cleanError(error)}` };
      render();
    }
  }

  function hasServerScope(scope) {
    return ensureArray(state.data?.serverIdentity?.scopes).includes(scope);
  }

  function commercialMutationFailure(error) {
    if (!isCommercialApiFailure(error)) return null;
    return commercialFailurePresentation(error);
  }

  function toggleDense(target) {
    if (!target) return;
    state.ui.dense[target] = !state.ui.dense[target];
    persistUi();
    render();
  }

  function setRouteFilter(scope, value) {
    if (!scope) return;
    state.ui.filters = state.ui.filters || {};
    state.ui.filters[scope] = value || "all";
    persistUi();
    render();
  }

  async function copyText(text, message = "") {
    try {
      await navigator.clipboard.writeText(text);
      state.toast = { tone: "success", text: message || "Copied to clipboard." };
    } catch {
      state.toast = { tone: "danger", text: "Clipboard is unavailable." };
    }
    render();
  }

  async function downloadArtifact(runId, name, runKind = "remote") {
    if (!runId || !name || !canUseApi()) {
      state.toast = { tone: "danger", text: "Artifact download requires a server connection." };
      render();
      return;
    }
    try {
      const base = runKind === "local" ? "machine-runs" : "remote-runs";
      const response = await fetch(`${API_PREFIX}/${base}/${encodeURIComponent(runId)}/artifacts/${encodeURIComponent(name)}`, {
        headers: { Authorization: `Bearer ${state.session.token}` },
      });
      if (!response.ok) throw new Error(await response.text() || `HTTP ${response.status}`);
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = name;
      document.body.append(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(url);
      state.toast = { tone: "success", text: `${name} downloaded.` };
    } catch (error) {
      state.toast = { tone: "danger", text: `Could not download artifact: ${cleanError(error)}` };
    }
    render();
  }

  function exportSupportBundle(form = null) {
    const accountFields = form
      ? new FormData(form).getAll("accountFields").map(String)
      : [];
    const bundle = buildSupportSnapshotV2(accountFields);
    const blob = new Blob([JSON.stringify(bundle, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = `splime-console-status-${new Date().toISOString().replace(/[:.]/g, "-")}.json`;
    document.body.append(anchor);
    anchor.click();
    anchor.remove();
    URL.revokeObjectURL(url);
    state.toast = { tone: "success", text: "Console status snapshot exported." };
    closeModal();
    render();
  }

  function buildSupportSnapshotV2(accountFields = []) {
    const truth = deriveConsoleTruth(state, { now: resolveConsoleNow(state) });
    return buildConsoleStatusSnapshotV2({
      appVersion: APP_VERSION,
      session: state.session,
      data: state.data || {},
      dataSource: state.dataSource,
      lastCheckedAt: state.lastCheckedAt,
      lastSyncAt: state.lastSyncAt,
      serverReachable: state.serverReachable,
      endpointStatus: state.endpointStatus,
      truth,
      fleet: fleetMetaFromData(
        state.data || {},
        (machine) => deriveWorkerTruth(machine, truth),
      ),
      accountFields,
    });
  }

}
