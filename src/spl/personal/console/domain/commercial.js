import { ensureArray } from "../utils.js";

export const COMMERCIAL_AVAILABILITY = Object.freeze([
  "coming_soon",
  "invite_only",
  "live",
]);

export const COMMERCIAL_ENFORCEMENT = Object.freeze([
  "shadow",
  "soft",
  "cohort",
  "live",
]);

export const COMMERCIAL_RECOVERY_ACTIONS = Object.freeze([
  "none",
  "reserve_early_access",
  "request_grant",
  "checkout",
  "contact_sales",
]);

export const COMING_SOON_PRIMARY_DISCLOSURE =
  "No payment today. This records your selected plan and launch-contact consent; it is not a subscription, activation, or delivery confirmation. No email is sent by this deployment.";

export const LAUNCH_NOTICE_CONSENT_COPY =
  "Record this selected plan and contact me if launch-notification delivery becomes available.";

export const PRODUCT_MARKETING_CONSENT_COPY =
  "Send occasional splime product updates.";

const PLAN_LABELS = Object.freeze({
  cloud_free: "Cloud Free",
  team: "Team",
  scale: "Scale",
  enterprise: "Enterprise",
});

export const COMMERCIAL_HANDOFF_PLAN_KEYS = Object.freeze(["team", "scale"]);

export function normalizeBillingAccounts(raw) {
  if (
    !isRecord(raw)
    || scalarString(raw.contract) !== "billing_accounts/v1"
    || !Array.isArray(raw.accounts)
  ) {
    return {
      contract: "",
      accounts: [],
      defaultBillingAccountId: null,
      selectionRequired: false,
    };
  }
  const seen = new Set();
  const accounts = [];
  for (const account of raw.accounts) {
    if (!isRecord(account)) return invalidBillingAccounts();
    const id = scalarString(account.id);
    const kind = scalarString(account.kind);
    const status = scalarString(account.status);
    const currency = scalarString(account.currency).toUpperCase();
    const role = scalarString(account.role);
    if (
      !id
      || seen.has(id)
      || !["personal", "organization"].includes(kind)
      || !status
      || !/^[A-Z]{3}$/.test(currency)
      || !["owner", "billing_admin", "billing_viewer"].includes(role)
    ) {
      return invalidBillingAccounts();
    }
    seen.add(id);
    accounts.push({ id, kind, status, currency, role });
  }
  const requestedDefault = scalarString(
    raw.default_billing_account_id ?? raw.defaultBillingAccountId,
  );
  const defaultBillingAccountId = accounts.some(
    (account) => account.id === requestedDefault && account.status === "active",
  ) ? requestedDefault : null;
  return {
    contract: "billing_accounts/v1",
    accounts,
    defaultBillingAccountId,
    selectionRequired: raw.selection_required === true || raw.selectionRequired === true,
  };
}

function invalidBillingAccounts() {
  return {
    contract: "",
    accounts: [],
    defaultBillingAccountId: null,
    selectionRequired: false,
  };
}

export function resolveBillingAccountSelection(raw, requestedId = "") {
  const billingAccounts = normalizeBillingAccounts(raw);
  const activeAccounts = billingAccounts.accounts.filter(
    (account) => account.status === "active",
  );
  const explicitId = scalarString(requestedId);
  const explicit = explicitId
    ? activeAccounts.find((account) => account.id === explicitId)
    : null;
  if (explicit) {
    return {
      billingAccounts,
      selectedId: explicit.id,
      selectionSource: "explicit",
      reason: "selected",
    };
  }

  const sole = activeAccounts.length === 1 ? activeAccounts[0] : null;
  const safePersonalDefault = Boolean(
    sole
    && sole.kind === "personal"
    && billingAccounts.defaultBillingAccountId === sole.id
    && billingAccounts.selectionRequired === false
  );
  if (!explicitId && safePersonalDefault) {
    return {
      billingAccounts,
      selectedId: sole.id,
      selectionSource: "server_default",
      reason: "selected",
    };
  }
  return {
    billingAccounts,
    selectedId: null,
    selectionSource: "none",
    reason: explicitId
      ? "invalid"
      : activeAccounts.length > 1
        ? "ambiguous"
        : activeAccounts.length === 1
          ? "required"
          : "unavailable",
  };
}

export function billingAccountQueryPath(path, billingAccountId) {
  const accountId = scalarString(billingAccountId);
  if (!accountId) return String(path || "");
  const separator = String(path || "").includes("?") ? "&" : "?";
  return `${path}${separator}billing_account_id=${encodeURIComponent(accountId)}`;
}

export function resolveCommercialHandoff(handoff, catalog, interest = null) {
  if (!handoff) return null;
  const activeInterest = interest && !["withdrawn", "expired"].includes(interest.status)
    ? interest
    : null;
  if (activeInterest && ["pending", "accepted"].includes(handoff.status)) {
    return {
      ...handoff,
      status: "superseded",
      selectedPlanPriceId: activeInterest.planPriceId || "",
      message: "Your existing active reservation remains selected for this billing account.",
    };
  }
  if (handoff.status !== "pending") return handoff;
  if (!catalog || !Number.isInteger(catalog.catalogRevision)) return handoff;
  if (
    Number.isInteger(handoff.catalogRevision)
    && handoff.catalogRevision !== catalog.catalogRevision
  ) {
    return {
      ...handoff,
      status: "discarded",
      selectedPlanPriceId: "",
      message: "The linked catalog revision is no longer current. Review the current plans before reserving.",
    };
  }
  const plan = findCatalogPlan(catalog, handoff.planKey);
  const price = ensureArray(plan?.prices).find(
    (candidate) => candidate.unitAmountMinor > 0,
  );
  if (!plan || !price || !COMMERCIAL_HANDOFF_PLAN_KEYS.includes(plan.key)) {
    return {
      ...handoff,
      status: "discarded",
      selectedPlanPriceId: "",
      message: "The linked plan is not available in the current catalog. Review the current plans before reserving.",
    };
  }
  return {
    ...handoff,
    status: "accepted",
    selectedPlanPriceId: price.id,
    message: `${displayPlanName(plan)} was selected from the public pricing page. Review the current server price before reserving.`,
  };
}

const ENTITLEMENT_LABELS = Object.freeze({
  editor_seat_max: "Billable editors",
  viewer_seat_max: "Viewers",
  machine_max_enabled: "Enabled Workers",
  run_metadata_retention_days: "Metadata retention",
  managed_ai_analysis_credits: "Managed AI credits",
  audit_export_enabled: "Audit export",
  service_accounts_enabled: "Service accounts",
});

export function normalizeCommercialCatalog(raw) {
  if (!isRecord(raw)) return null;
  const plans = ensureArray(raw.plans).map(normalizeCommercialPlan).filter(Boolean);
  const catalogRevision = positiveIntegerOrNull(
    raw.catalog_revision ?? raw.catalogRevision,
  );
  const availability = enumOrUnknown(
    raw.availability ?? raw.commercial_availability,
    COMMERCIAL_AVAILABILITY,
  );
  const enforcement = enumOrUnknown(
    raw.enforcement ?? raw.commercial_enforcement,
    COMMERCIAL_ENFORCEMENT,
  );
  const disclosures = isRecord(raw.disclosures)
    ? raw.disclosures
    : isRecord(raw.disclosure)
      ? raw.disclosure
      : {};
  const cta = isRecord(raw.cta_metadata)
    ? raw.cta_metadata
    : isRecord(raw.cta)
      ? raw.cta
      : {};
  return {
    catalogRevision,
    enabled: raw.enabled === true,
    availability,
    enforcement,
    plans,
    interestOffers: ensureArray(
      raw.interest_offers ?? raw.interestOffers,
    ).map(normalizeCommercialOffer).filter(Boolean),
    promotion: normalizePromotion(
      raw.promotion ?? ensureArray(raw.promotions)[0],
    ),
    cta: {
      label: scalarString(cta.label) || scalarString(raw.cta),
      action: scalarString(cta.action),
      enabled: cta.enabled !== false,
      recoveryAction: recoveryAction(
        cta.recovery_action ?? cta.recoveryAction ?? cta.action,
      ),
    },
    disclosures: {
      primary: scalarString(disclosures.primary),
      foundingTeam: scalarString(
        disclosures.founding_team ?? disclosures.foundingTeam,
      ),
    },
    consentVersion: scalarString(
      raw.consent_version
      ?? raw.consentVersion
      ?? raw.contact_consent_version
      ?? raw.contactConsentVersion,
    ),
    anonymousWaitlistEnabled: Boolean(
      raw.anonymous_waitlist_enabled ?? raw.anonymousWaitlistEnabled,
    ),
  };
}

function normalizeCommercialOffer(raw) {
  if (!isRecord(raw)) return null;
  const offerKey = scalarString(raw.offer_key ?? raw.offerKey);
  const featureKey = scalarString(raw.feature_key ?? raw.featureKey);
  const planKey = scalarString(raw.plan_key ?? raw.planKey);
  const planPriceId = scalarString(raw.plan_price_id ?? raw.planPriceId);
  const ctaIds = isRecord(raw.cta_ids ?? raw.ctaIds)
    ? (raw.cta_ids ?? raw.ctaIds)
    : {};
  const consoleCtas = ensureArray(ctaIds.console)
    .map(scalarString)
    .filter(Boolean);
  const landingCtas = ensureArray(ctaIds.landing)
    .map(scalarString)
    .filter(Boolean);
  if (!offerKey || !featureKey || !planKey || !planPriceId) return null;
  if (!consoleCtas.length && !landingCtas.length) return null;
  const trialValue = raw.requested_trial_days ?? raw.requestedTrialDays;
  const requestedTrialDays = trialValue == null
    ? null
    : positiveIntegerOrNull(trialValue);
  if (trialValue != null && requestedTrialDays === null) return null;
  return {
    offerKey,
    featureKey,
    label: scalarString(raw.label) || humanize(featureKey),
    planKey,
    planPriceId,
    requestedTrialDays,
    ctaIds: {
      console: [...new Set(consoleCtas)],
      landing: [...new Set(landingCtas)],
    },
  };
}

export function normalizeBillingSummary(raw) {
  if (!isRecord(raw)) return null;
  const usage = ensureArray(raw.usage).map(normalizeCommercialUsage).filter(Boolean);
  const activeGrant = normalizeCommercialGrant(
    raw.active_grant ?? raw.activeGrant,
  );
  const latestGrant = normalizeCommercialGrant(
    raw.latest_grant ?? raw.latestGrant,
  );
  const workerEligibility = normalizeWorkerEligibility(
    raw.worker_eligibility ?? raw.workerEligibility,
  );
  const interest = normalizeCommercialInterest(raw.interest);
  return {
    availability: enumOrUnknown(raw.availability, COMMERCIAL_AVAILABILITY),
    enforcement: enumOrUnknown(raw.enforcement, COMMERCIAL_ENFORCEMENT),
    effectivePlan: scalarString(raw.effective_plan ?? raw.effectivePlan),
    subscription: isRecord(raw.subscription) ? { ...raw.subscription } : null,
    activeGrant,
    latestGrant,
    workerEligibility,
    interest,
    usage,
    overLimitResources: ensureArray(
      raw.over_limit_resources ?? raw.overLimitResources,
    ).map(normalizeOverLimitResource).filter(Boolean),
    catalogRevision: positiveIntegerOrNull(
      raw.catalog_revision ?? raw.catalogRevision,
    ),
    entitlementRevision: positiveIntegerOrNull(
      raw.entitlement_revision ?? raw.entitlementRevision,
    ),
    stateRevision: positiveIntegerOrNull(
      raw.state_revision ?? raw.stateRevision,
    ),
    entitlementSnapshot: isRecord(
      raw.entitlement_snapshot ?? raw.entitlementSnapshot,
    )
      ? { ...(raw.entitlement_snapshot ?? raw.entitlementSnapshot) }
      : null,
    recoveryAction: recoveryAction(
      raw.recovery_action ?? raw.recoveryAction,
    ),
    verifiedContactHint: scalarString(
      raw.verified_contact_hint
      ?? raw.verifiedContactHint
      ?? raw.contact_hint
      ?? raw.contactHint,
    ),
  };
}

export function normalizeCommercialInterest(raw) {
  const source = isRecord(raw?.interest) ? raw.interest : raw;
  if (!isRecord(source)) return null;
  const id = scalarString(source.id ?? source.interest_id ?? source.interestId);
  if (!id) return null;
  return {
    id,
    status: scalarString(source.status) || "unknown",
    planVersionId: scalarString(
      source.plan_version_id ?? source.planVersionId,
    ),
    planPriceId: scalarString(source.plan_price_id ?? source.planPriceId),
    source: scalarString(source.source),
    priceAcknowledgedAt: nullableString(
      source.price_acknowledged_at ?? source.priceAcknowledgedAt,
    ),
    createdAt: nullableString(source.created_at ?? source.createdAt),
    confirmedAt: nullableString(source.confirmed_at ?? source.confirmedAt),
    withdrawnAt: nullableString(source.withdrawn_at ?? source.withdrawnAt),
    marketingConsent: Boolean(
      source.marketing_consent ?? source.marketingConsent,
    ),
    promotionReservation: isRecord(
      source.promotion_reservation ?? source.promotionReservation,
    )
      ? { ...(source.promotion_reservation ?? source.promotionReservation) }
      : null,
  };
}

export function normalizeCommercialGrant(raw) {
  const source = isRecord(raw?.grant) ? raw.grant : raw;
  if (!isRecord(source)) return null;
  const id = scalarString(source.id ?? source.grant_id ?? source.grantId);
  if (!id) return null;
  return {
    id,
    status: scalarString(source.status) || "unknown",
    planVersionId: scalarString(
      source.plan_version_id ?? source.planVersionId,
    ),
    reason: scalarString(source.reason),
    validFromAt: nullableString(source.valid_from_at ?? source.validFromAt),
    validUntilAt: nullableString(source.valid_until_at ?? source.validUntilAt),
  };
}

export function normalizeCommercialUsage(raw) {
  if (!isRecord(raw)) return null;
  const entitlementKey = scalarString(
    raw.entitlement_key ?? raw.entitlementKey ?? raw.entitlement ?? raw.key,
  );
  if (!entitlementKey) return null;
  return {
    entitlementKey,
    allow: typeof raw.allow === "boolean" ? raw.allow : null,
    decision: ["allow", "hypothetical_deny", "deny"].includes(raw.decision)
      ? raw.decision
      : "unknown",
    current: finiteNumberOrNull(raw.current),
    limit: finiteNumberOrNull(raw.limit),
    reserved: finiteNumberOrNull(
      raw.reserved ?? raw.pending_reservations ?? raw.pendingReservations,
    ),
    projectedCurrent: finiteNumberOrNull(
      raw.projected_current ?? raw.projectedCurrent,
    ),
    unit: scalarString(raw.unit),
    state: scalarString(raw.state),
    reasonCode: scalarString(raw.reason_code ?? raw.reasonCode),
    recoveryAction: recoveryAction(
      raw.recovery_action ?? raw.recoveryAction,
    ),
    entitlementRevision: positiveIntegerOrNull(
      raw.entitlement_revision ?? raw.entitlementRevision,
    ),
    stateRevision: positiveIntegerOrNull(
      raw.state_revision ?? raw.stateRevision,
    ),
  };
}

export function normalizeWorkerEligibility(raw) {
  if (!isRecord(raw)) return null;
  const workers = ensureArray(raw.workers).map((worker) => {
    if (!isRecord(worker)) return null;
    const id = scalarString(worker.id ?? worker.machine_id ?? worker.machineId);
    if (!id) return null;
    const state = scalarString(worker.state);
    return {
      id,
      state: ["eligible", "over_limit", "grandfathered"].includes(state)
        ? state
        : "unknown",
      lifecycleState: scalarString(
        worker.lifecycle_state ?? worker.lifecycleState,
      ) || "unknown",
      stateRevision: positiveIntegerOrNull(
        worker.state_revision ?? worker.stateRevision,
      ),
      reasonCode: scalarString(worker.reason_code ?? worker.reasonCode),
      selectable: worker.selectable === true,
    };
  }).filter(Boolean);
  return {
    contract: scalarString(raw.contract),
    workers,
    limit: finiteNumberOrNull(raw.limit),
    enabledGrandfatheredWorkerCount: nonNegativeIntegerOrNull(
      raw.enabled_grandfathered_worker_count
      ?? raw.enabledGrandfatheredWorkerCount,
    ),
    requiredEligibleWorkerCount: nonNegativeIntegerOrNull(
      raw.required_eligible_worker_count ?? raw.requiredEligibleWorkerCount,
    ),
    currentEligibleWorkerCount: nonNegativeIntegerOrNull(
      raw.current_eligible_worker_count ?? raw.currentEligibleWorkerCount,
    ),
    canSelect: raw.can_select === true || raw.canSelect === true,
    stateRevision: positiveIntegerOrNull(
      raw.state_revision ?? raw.stateRevision,
    ),
    entitlementRevision: positiveIntegerOrNull(
      raw.entitlement_revision ?? raw.entitlementRevision,
    ),
  };
}

export function commercialUsageFor(data, entitlementKey) {
  return ensureArray(data?.usage).find(
    (item) => item?.entitlementKey === entitlementKey,
  ) || null;
}

export function commercialQuotaState(data, entitlementKey, {
  includeReserved = false,
  resourceId = "",
} = {}) {
  const summary = data?.billingSummary;
  const usage = commercialUsageFor(summary, entitlementKey)
    || commercialUsageFor(data, entitlementKey);
  const summaryEnforcement = summary?.enforcement;
  const catalogEnforcement = data?.commercialCatalog?.enforcement;
  const enforcement = summaryEnforcement && summaryEnforcement !== "unknown"
    ? summaryEnforcement
    : catalogEnforcement || "unknown";
  const current = usage?.current ?? null;
  const limit = usage?.limit ?? null;
  const reserved = usage?.reserved ?? null;
  const projected = includeReserved && usage?.projectedCurrent != null
    ? usage?.projectedCurrent
    : current === null
      ? null
      : current + (includeReserved && reserved !== null ? reserved : 0);
  const atLimit = projected !== null && limit !== null && projected >= limit;
  // A cohort label alone does not say whether this account belongs to the
  // enabled cohort. Only the account-filtered server decision may turn a
  // commercial explanation into a disabled action.
  const hardEnforced = atLimit && (
    usage?.allow === false || usage?.decision === "deny"
  );
  const overLimitResource = ensureArray(
    summary?.overLimitResources ?? data?.overLimitResources,
  ).find((resource) => (
    resource?.id === resourceId
    && (!resource.entitlementKey || resource.entitlementKey === entitlementKey)
  )) || null;
  const usageRecovery = usage?.recoveryAction;
  const recoveryAction = usageRecovery && usageRecovery !== "none"
    ? usageRecovery
    : summary?.recoveryAction || "none";
  return {
    atLimit,
    current,
    decision: usage?.decision || "unknown",
    enforcement,
    hardEnforced,
    limit,
    overLimitResource,
    projected,
    reasonCode: overLimitResource?.reasonCode || usage?.reasonCode || "",
    recoveryAction,
    reserved,
    usage,
  };
}

export function findCatalogPlan(catalog, ref) {
  const value = scalarString(ref);
  return ensureArray(catalog?.plans).find((plan) => (
    plan.id === value || plan.key === value
  )) || null;
}

export function findCatalogPrice(catalog, priceId) {
  const value = scalarString(priceId);
  for (const plan of ensureArray(catalog?.plans)) {
    const price = ensureArray(plan.prices).find((item) => item.id === value);
    if (price) return { plan, price };
  }
  return null;
}

export function findCommercialOffer(catalog, offerKey, surface, ctaId) {
  const normalizedSurface = surface === "landing" ? "landing" : "console";
  return ensureArray(catalog?.interestOffers).find((offer) => (
    offer.offerKey === scalarString(offerKey)
    && offer.ctaIds[normalizedSurface].includes(scalarString(ctaId))
    && Boolean(findCatalogPrice(catalog, offer.planPriceId))
  )) || null;
}

export function displayPlanName(planOrKey) {
  if (isRecord(planOrKey)) {
    return scalarString(planOrKey.displayName)
      || PLAN_LABELS[planOrKey.key]
      || humanize(planOrKey.key);
  }
  return PLAN_LABELS[planOrKey] || humanize(planOrKey);
}

export function entitlementLabel(key) {
  return ENTITLEMENT_LABELS[key] || humanize(key);
}

export function formatCatalogPrice(price) {
  if (!price || !Number.isInteger(price.unitAmountMinor) || !price.currency) {
    return "Price unavailable";
  }
  const amount = price.unitAmountMinor / 100;
  let formatted = `${price.currency} ${amount.toFixed(2)}`;
  try {
    formatted = new Intl.NumberFormat("en-US", {
      style: "currency",
      currency: price.currency,
      maximumFractionDigits: amount % 1 === 0 ? 0 : 2,
    }).format(amount);
  } catch {
    // The explicit currency and minor-unit value remain available above.
  }
  const interval = price.billingInterval === "month"
    ? "/month"
    : price.billingInterval === "year"
      ? "/year"
      : "";
  return `${formatted}${interval}`;
}

export function maskVerifiedEmail(value) {
  const email = scalarString(value).trim();
  if (!email) return "Verified email unavailable";
  if (/[•*]/.test(email)) return email;
  const separator = email.lastIndexOf("@");
  if (separator <= 0 || separator === email.length - 1) return "Verified identity";
  const local = email.slice(0, separator);
  const domain = email.slice(separator + 1);
  const domainParts = domain.split(".");
  const host = domainParts.shift() || "";
  const suffix = domainParts.length ? `.${domainParts.join(".")}` : "";
  return `${local.slice(0, 1)}•••@${host.slice(0, 1)}•••${suffix}`;
}

export function commercialFailurePresentation(error, fallback = "The commercial request could not be completed.") {
  const status = Number(error?.status) || 0;
  const code = scalarString(error?.serverCode || error?.code);
  const details = isRecord(error?.serverDetails) ? error.serverDetails : {};
  const recovery = recoveryAction(details.recovery_action ?? details.recoveryAction);
  const entitlement = scalarString(details.entitlement);
  const count = quotaCountLabel(details.current, details.limit, entitlement);
  if (status === 403) {
    const delegatedBillingAccount = code === "billing_account_access_required";
    return {
      tone: "danger",
      category: "authorization",
      title: "Billing authority is required",
      message: delegatedBillingAccount
        ? "This workspace uses a billing account you do not administer. Ask the Team owner or an explicit billing admin to review Billing and the available recovery action."
        : "The server authenticated this identity but did not authorize this billing action. This is an authorization boundary, not a plan quota.",
      code,
      recoveryAction: "none",
    };
  }
  if (status === 402) {
    return {
      tone: "warning",
      category: "plan_feature",
      title: "This feature is outside the effective plan",
      message: scalarString(error?.message) || fallback,
      code,
      recoveryAction: recovery,
    };
  }
  if (status === 409 && isStaleCommercialRevision(error)) {
    return {
      tone: "warning",
      category: "stale_revision",
      title: "Commercial information changed",
      message: "Commercial information changed. Review the current catalog and entitlement revisions before retrying this action.",
      code,
      recoveryAction: recovery,
    };
  }
  if (status === 409 && code === "plan_limit_reached") {
    return {
      tone: "warning",
      category: "plan_quota",
      title: "Plan quota reached",
      message: count || scalarString(error?.message) || fallback,
      code,
      recoveryAction: recovery,
    };
  }
  if (status === 409 && code === "worker_eligibility_selection_invalid") {
    return {
      tone: "warning",
      category: "plan_quota",
      title: "Worker selection no longer matches the allowance",
      message: scalarString(error?.message) || fallback,
      code,
      recoveryAction: "none",
    };
  }
  if (status === 409 && code === "early_access_already_used") {
    return {
      tone: "warning",
      category: "grant_state",
      title: "Early Access was already used",
      message: "The server reports that this billing account has already consumed its one-time Early Access grant.",
      code,
      recoveryAction: recovery,
    };
  }
  if (status === 429) {
    return {
      tone: "danger",
      category: "operational_safety",
      title: "Operational safety limit",
      message: "The server applied an operational protection. Retrying or changing plans does not override this safety boundary.",
      code,
      recoveryAction: "none",
    };
  }
  if (!status || status >= 500) {
    return {
      tone: "danger",
      category: "service_unavailable",
      title: "Commercial service unavailable",
      message: scalarString(error?.message) || fallback,
      code,
      recoveryAction: recovery,
    };
  }
  return {
    tone: "danger",
    category: "request",
    title: "Commercial request not completed",
    message: scalarString(error?.message) || fallback,
    code,
    recoveryAction: recovery,
  };
}

export function isStaleCommercialRevision(error) {
  return [
    "catalog_revision_stale",
    "entitlement_revision_stale",
    "state_revision_stale",
    "commercial_revision_stale",
    "commercial_state_revision_conflict",
  ].includes(scalarString(error?.serverCode));
}

export function isCommercialApiFailure(error) {
  const status = Number(error?.status) || 0;
  const code = scalarString(error?.serverCode);
  if ([402, 403, 429].includes(status)) return true;
  if (status !== 409) return false;
  return (
    code.startsWith("plan_")
    || code.startsWith("early_access_")
    || code.includes("entitlement")
    || code.includes("commercial")
    || code.includes("catalog_revision")
    || code === "state_revision_stale"
  );
}

function normalizeCommercialPlan(raw) {
  if (!isRecord(raw)) return null;
  const id = scalarString(raw.plan_version_id ?? raw.planVersionId ?? raw.id);
  const key = scalarString(raw.plan_key ?? raw.planKey ?? raw.key);
  if (!id || !key) return null;
  return {
    id,
    key,
    displayName: scalarString(raw.display_name ?? raw.displayName),
    version: positiveIntegerOrNull(raw.version),
    entitlements: scalarRecord(raw.entitlements),
    prices: ensureArray(raw.prices).map(normalizeCommercialPrice).filter(Boolean),
  };
}

function normalizeCommercialPrice(raw) {
  if (!isRecord(raw)) return null;
  const id = scalarString(raw.plan_price_id ?? raw.planPriceId ?? raw.id);
  const billingInterval = scalarString(
    raw.billing_interval ?? raw.billingInterval,
  );
  const currency = scalarString(raw.currency).toUpperCase();
  const unitAmountMinor = nonNegativeIntegerOrNull(
    raw.unit_amount_minor ?? raw.unitAmountMinor,
  );
  if (!id || !["month", "year"].includes(billingInterval) || !currency || unitAmountMinor === null) {
    return null;
  }
  return { id, billingInterval, currency, unitAmountMinor };
}

function normalizePromotion(raw) {
  if (!isRecord(raw)) return null;
  return {
    campaignKey: scalarString(raw.campaign_key ?? raw.campaignKey),
    planPriceId: scalarString(raw.plan_price_id ?? raw.planPriceId),
    priceOverrideAmountMinor: nonNegativeIntegerOrNull(
      raw.price_override_amount_minor ?? raw.priceOverrideAmountMinor,
    ),
    durationBillingPeriods: positiveIntegerOrNull(
      raw.duration_billing_periods ?? raw.durationBillingPeriods,
    ),
    globalLimit: positiveIntegerOrNull(raw.global_limit ?? raw.globalLimit),
    disclosure: scalarString(raw.disclosure),
  };
}

function normalizeOverLimitResource(raw) {
  if (typeof raw === "string") return { id: raw, state: "over_limit" };
  if (!isRecord(raw)) return null;
  const id = scalarString(raw.id ?? raw.resource_id ?? raw.resourceId);
  if (!id) return null;
  return {
    id,
    resourceType: scalarString(raw.resource_type ?? raw.resourceType),
    state: scalarString(raw.state ?? raw.commercial_state ?? raw.commercialState),
    entitlementKey: scalarString(
      raw.entitlement_key ?? raw.entitlementKey ?? raw.entitlement,
    ),
    reasonCode: scalarString(raw.reason_code ?? raw.reasonCode),
  };
}

function scalarRecord(raw) {
  if (!isRecord(raw)) return {};
  return Object.fromEntries(Object.entries(raw).flatMap(([key, value]) => (
    ["string", "number", "boolean"].includes(typeof value) || value === null
      ? [[key, value]]
      : []
  )));
}

function quotaCountLabel(current, limit, entitlement) {
  const currentValue = finiteNumberOrNull(current);
  const limitValue = finiteNumberOrNull(limit);
  if (currentValue === null || limitValue === null) return "";
  const label = entitlement ? entitlementLabel(entitlement) : "quota";
  return `${currentValue} of ${limitValue} ${label} are in use.`;
}

function recoveryAction(value) {
  return COMMERCIAL_RECOVERY_ACTIONS.includes(value) ? value : "none";
}

function enumOrUnknown(value, allowed) {
  return allowed.includes(value) ? value : "unknown";
}

function scalarString(value) {
  return typeof value === "string" ? value.trim() : "";
}

function nullableString(value) {
  return typeof value === "string" && value ? value : null;
}

function positiveIntegerOrNull(value) {
  const number = Number(value);
  return Number.isSafeInteger(number) && number > 0 ? number : null;
}

function nonNegativeIntegerOrNull(value) {
  const number = Number(value);
  return Number.isSafeInteger(number) && number >= 0 ? number : null;
}

function finiteNumberOrNull(value) {
  const number = Number(value);
  return Number.isFinite(number) && value !== null && value !== "" ? number : null;
}

function humanize(value) {
  return scalarString(value)
    .replaceAll("_", " ")
    .replace(/\b\w/g, (letter) => letter.toUpperCase()) || "Unknown";
}

function isRecord(value) {
  return Boolean(value && typeof value === "object" && !Array.isArray(value));
}
