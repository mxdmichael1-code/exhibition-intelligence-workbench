/*
 * Browser controller for the research workbench.
 *
 * Search `UI STAGE` to navigate the user journey:
 * 1 input/submission, 2 monitoring, 3 relative list, 4 evidence inspector,
 * 5 focused follow-up research. Formatting/evidence helpers precede the stages.
 * The browser presents saved research; it does not make provider API calls.
 */

const sampleCompanies = [
  "Aster Robotics GmbH",
  "Novagrid Controls AG",
  "MicroForge Labs Ltd",
  "LocalMotion Systems Sp. z o.o.",
  "QuantaSight Analytics BV",
  "HelioTherm Process SAS",
  "SinoPulse Sensors Co., Ltd.",
  "Axiom Dynamics",
  "NordWerk Circular AB",
  "TerraFlux Drives S.r.l.",
];
const state = {
  jobId: null,
  eventSequence: 0,
  allEvents: [],
  companies: [],
  selectedCompany: null,
  track: "foreign_to_china",
  poller: null,
  incrementalPoller: null,
  incrementalCompanyId: null,
  incrementalRefreshing: false,
};

const $ = (id) => document.getElementById(id);
const badge = (value) => `<span class="badge ${String(value || "neutral").toLowerCase()}">${escapeHtml(value || "—")}</span>`;
const escapeHtml = (value) => String(value ?? "").replace(/[&<>'"]/g, ch => ({"&":"&amp;","<":"&lt;",">":"&gt;","'":"&#39;",'"':"&quot;"}[ch]));
const pretty = (value) => JSON.stringify(value, null, 2);
const tooltipAttrs = (title, text) => `data-tooltip-title="${escapeHtml(title)}" data-tooltip-text="${escapeHtml(text)}"`;

const COUNTRY_LABELS = {
  "美国": "United States", "usa": "United States", "u.s.": "United States", "us": "United States",
  "加拿大": "Canada", "新西兰": "New Zealand", "中国": "China", "中国大陆": "China",
  "德国": "Germany", "法国": "France", "英国": "United Kingdom", "意大利": "Italy",
  "西班牙": "Spain", "日本": "Japan", "韩国": "South Korea", "澳大利亚": "Australia",
  "荷兰": "Netherlands", "比利时": "Belgium", "瑞士": "Switzerland", "奥地利": "Austria",
  "瑞典": "Sweden", "挪威": "Norway", "丹麦": "Denmark", "芬兰": "Finland",
  "波兰": "Poland", "葡萄牙": "Portugal", "巴西": "Brazil", "墨西哥": "Mexico",
  "印度": "India", "新加坡": "Singapore",
};

function displayCountry(value) {
  const raw = String(value || "").trim();
  return COUNTRY_LABELS[raw] || COUNTRY_LABELS[raw.toLowerCase()] || raw || "Unknown";
}

function shortCompanyName(value) {
  const raw = String(value || "").trim();
  return raw.replace(/（[^）]*）/g, "").replace(/\([^)]*\)/g, "").trim() || raw || "This company";
}

function confidenceLevel(value) {
  const raw = String(value || "").trim().toLowerCase();
  if (["high", "高", "高置信度"].includes(raw)) return "high";
  if (["medium", "中", "中等", "中高", "较高", "medium-high", "medium high"].includes(raw)) return "medium";
  if (["low", "低", "较低", "低置信度"].includes(raw)) return "low";
  return "low";
}

function displayConfidence(value) {
  const level = confidenceLevel(value);
  return level.charAt(0).toUpperCase() + level.slice(1);
}

function displayPresence(value) {
  const raw = String(value || "").trim().toLowerCase();
  const labels = {
    absent: "No established presence",
    distributor: "Distributor-led presence",
    retailer: "Retailer-led presence",
    office: "Local office",
    factory: "Local manufacturing",
    "established operations": "Established operations",
    "established operations with exclusive distributor": "Established operations via an exclusive distributor",
    unclear: "Presence unclear",
    unknown: "Presence unknown",
  };
  return labels[raw] || (raw ? raw.charAt(0).toUpperCase() + raw.slice(1) : "Presence unknown");
}

function hasEntryWhitespace(value) {
  return ["absent", "distributor", "retailer"].includes(String(value || "").trim().toLowerCase());
}

function summarizeEvidenceGap(value) {
  const gap = String(value || "").trim();
  const lower = gap.toLowerCase();
  if (/revenue|sales data|营收|销售数据/.test(lower)) return "Revenue scope or current financial data is not independently verified.";
  if (/exhibition|exhibitor|参展|展会/.test(lower)) return "Exhibition participation is not confirmed by an official source.";
  if (/factory|office|operations|工厂|办公室|分公司|本土化产能/.test(lower)) return "The company's local operating footprint is not fully verified.";
  if (/distributor|distribution|代理|经销/.test(lower)) return "The exact scope of the company's distributor relationship is not fully verified.";
  if (/market size|market share|市场规模|市场份额/.test(lower)) return "The relevant market-size evidence is incomplete.";
  return /[\u3400-\u9fff]/.test(gap)
    ? "A source-level evidence gap remains in the underlying research record."
    : gap || "A material evidence gap remains.";
}

function displayExpansionSignal(value) {
  const raw = String(value || "").trim().toLowerCase();
  if (raw === "strong") return "Strong expansion signal";
  if (["medium", "moderate"].includes(raw)) return "Moderate expansion signal";
  if (raw === "weak") return "Weak expansion signal";
  return "No confirmed expansion signal";
}

function uniqueStrings(values) {
  const seen = new Set();
  return (values || []).filter(value => {
    const text = String(value || "").trim();
    const key = text.toLowerCase();
    if (!text || seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

function formatList(values, limit = 3) {
  const items = uniqueStrings(values).slice(0, limit);
  if (!items.length) return "";
  if (items.length === 1) return items[0];
  if (items.length === 2) return `${items[0]} and ${items[1]}`;
  return `${items.slice(0, -1).join(", ")}, and ${items.at(-1)}`;
}

function contactCandidates(triage) {
  const order = {primary: 0, secondary: 1, supporting: 2};
  return [...(Array.isArray(triage.key_contacts) ? triage.key_contacts : [])]
    .filter(contact => contact && contact.verification_status !== "rejected")
    .sort((a, b) => Number(!isNamedDecisionMaker(a)) - Number(!isNamedDecisionMaker(b))
      || Number(!["verified", "corroborated"].includes(effectiveContactStatus(a))) - Number(!["verified", "corroborated"].includes(effectiveContactStatus(b)))
      || (order[a.priority] ?? 3) - (order[b.priority] ?? 3));
}

function demandCandidates(triage) {
  const basis = {company_evidence: 0, mixed: 1, industry_inference: 2};
  const confidence = {high: 0, medium: 1, low: 2};
  return [...(Array.isArray(triage.overseas_demand_analysis) ? triage.overseas_demand_analysis : [])]
    .sort((a, b) => (basis[a.basis] ?? 3) - (basis[b.basis] ?? 3)
      || Number(!(a.evidence_urls || []).length) - Number(!(b.evidence_urls || []).length)
      || (confidence[a.confidence] ?? 3) - (confidence[b.confidence] ?? 3));
}

function rowEvidenceUrls(row) {
  const values = Array.isArray(row?.evidence_urls) ? row.evidence_urls : [];
  return uniqueStrings([...values, row?.evidence_url]).filter(url => /^https?:\/\//i.test(url || ""));
}

function contactEvidenceUrls(contact) {
  return uniqueStrings([
    contact?.evidence_url, contact?.contact_page, contact?.linkedin_url,
  ]).filter(url => /^https?:\/\//i.test(url || ""));
}

function isNamedDecisionMaker(contact) {
  return Boolean(String(contact?.name || "").trim() && String(contact?.title || contact?.department || "").trim());
}

function hasOfficialContactRoute(contact) {
  return Boolean(
    String(contact?.public_email || "").trim()
    || String(contact?.public_phone || "").trim()
    || /^https?:\/\//i.test(String(contact?.contact_page || ""))
  );
}

function effectiveContactStatus(contact) {
  const status = String(contact?.verification_status || "candidate").toLowerCase();
  return ["verified", "corroborated"].includes(status) && !contactEvidenceUrls(contact).length
    ? "unverified"
    : status;
}

function normalizedDecisionStep(row, origin, fallbackBasis) {
  const evidenceUrls = rowEvidenceUrls(row);
  const basis = String(row?.basis || fallbackBasis || "industry_inference").trim().toLowerCase();
  const observed = evidenceUrls.length > 0 && basis === "company_evidence";
  return {
    action: String(row?.action || row?.recommended_next_step || "").trim(),
    country: String(row?.country || "").trim(),
    ownerRole: String(row?.owner_role || "").trim(),
    timeframe: String(row?.timeframe || "").trim(),
    altiosRole: String(row?.altios_role || "").trim(),
    basis,
    origin,
    evidenceUrls,
    observed,
  };
}

function compareRelativeKeys(left, right) {
  const length = Math.max(left.length, right.length);
  for (let index = 0; index < length; index += 1) {
    const difference = Number(right[index] || 0) - Number(left[index] || 0);
    if (difference) return difference;
  }
  return 0;
}

function decisionSignals(triage) {
  const outbound = triage.outbound_evidence || {};
  const contactRows = contactCandidates(triage);
  const namedContacts = contactRows.filter(isNamedDecisionMaker);
  const verifiedContact = namedContacts.find(contact => ["verified", "corroborated"].includes(effectiveContactStatus(contact)));
  const namedContact = verifiedContact || namedContacts[0] || null;
  const officialFallback = contactRows.find(contact => !isNamedDecisionMaker(contact) && hasOfficialContactRoute(contact)) || null;
  const primaryContact = namedContact || officialFallback;
  const contacts = primaryContact
    ? [primaryContact, ...contactRows.filter(contact => contact !== primaryContact && (isNamedDecisionMaker(contact) || hasOfficialContactRoute(contact)))]
    : [];
  const nextSteps = Array.isArray(triage.recommended_next_steps) ? triage.recommended_next_steps : [];
  const outboundSteps = Array.isArray(outbound.next_steps) ? outbound.next_steps : [];
  const interventions = Array.isArray(outbound.intervention_needs) ? outbound.intervention_needs : [];
  const strategies = Array.isArray(outbound.strategy_signals) ? outbound.strategy_signals : [];
  const demands = demandCandidates(triage);
  const activities = Array.isArray(outbound.foreign_activities) ? outbound.foreign_activities : [];
  const footprint = [outbound.overseas_sales, outbound.foreign_entities, activities]
    .some(rows => Array.isArray(rows) && rows.length);
  const audit = triage.track === "china_to_overseas" ? outboundOpportunityAudit(triage) : null;
  const outboundDecisionSteps = outboundSteps
    .map(row => normalizedDecisionStep(row, "outbound_evidence", "company_evidence"));
  const recommendedDecisionSteps = nextSteps
    .map(row => normalizedDecisionStep(row, "analyst_recommendation", row.basis || "industry_inference"));
  const demandDecisionSteps = demands
    .filter(row => row.recommended_next_step)
    .map(row => normalizedDecisionStep({
      action: row.recommended_next_step,
      country: (row.target_countries || [])[0] || "",
      altios_role: row.altios_service,
      basis: row.basis,
      evidence_urls: row.evidence_urls,
    }, "demand_analysis", row.basis || "industry_inference"));
  const opportunityDecisionSteps = (triage.opportunities || [])
    .filter(row => row.outreach_angle)
    .map(row => normalizedDecisionStep({
      action: row.outreach_angle,
      basis: "industry_inference",
      evidence_urls: row.evidence_urls,
    }, "opportunity_analysis", "industry_inference"));
  const stepRows = triage.track === "china_to_overseas"
    ? [...outboundDecisionSteps, ...recommendedDecisionSteps, ...demandDecisionSteps]
    : [...recommendedDecisionSteps, ...demandDecisionSteps, ...opportunityDecisionSteps];
  const seenSteps = new Set();
  const allSteps = stepRows.filter(step => {
    const key = `${step.action}|${step.country}`.toLowerCase();
    if (!step.action || seenSteps.has(key)) return false;
    seenSteps.add(key);
    return true;
  }).sort((a, b) => Number(b.observed) - Number(a.observed));
  const observedSteps = allSteps.filter(step => step.observed);
  const suggestedSteps = allSteps.filter(step => !step.observed);

  const citedInterventions = interventions.filter(row => rowEvidenceUrls(row).length);
  const citedCompanyDemands = demands.filter(row => row.basis === "company_evidence" && row.altios_service && rowEvidenceUrls(row).length);
  const opportunityHypotheses = (triage.opportunities || []).filter(row => row.outreach_angle);
  const hypothesisDemands = demands.filter(row => row.altios_service && !(row.basis === "company_evidence" && rowEvidenceUrls(row).length));
  const uncitedInterventions = interventions.filter(row => !rowEvidenceUrls(row).length);
  const supportedAltiosOpening = citedInterventions[0]
    ? {
        text: `${citedInterventions[0].service || "Altios support"}: ${citedInterventions[0].need || "validate the mandate"}${citedInterventions[0].country ? ` in ${citedInterventions[0].country}` : ""}`,
        sources: rowEvidenceUrls(citedInterventions[0]),
      }
    : citedCompanyDemands[0]
      ? {text: `${citedCompanyDemands[0].altios_service}: ${citedCompanyDemands[0].need}`, sources: rowEvidenceUrls(citedCompanyDemands[0])}
      : null;
  const hypothesisAltiosOpening = hypothesisDemands[0]
    ? {text: `${hypothesisDemands[0].altios_service}: ${hypothesisDemands[0].need}`, sources: rowEvidenceUrls(hypothesisDemands[0])}
    : uncitedInterventions[0]
      ? {text: `${uncitedInterventions[0].service || "Altios support"}: ${uncitedInterventions[0].need || "validate the mandate"}`, sources: []}
      : opportunityHypotheses[0]
        ? {text: opportunityHypotheses[0].outreach_angle, sources: rowEvidenceUrls(opportunityHypotheses[0])}
        : null;
  const signs = [];
  if (verifiedContact) signs.push({key:"contact", label:"Decision maker verified", tone:"contact"});
  else if (namedContact) signs.push({key:"contact", label:"Decision-maker candidate", tone:"contact-gap"});
  else if (officialFallback) signs.push({key:"contact_route", label:"Official contact route", tone:"contact-gap"});
  if (observedSteps.length) signs.push({key:"next_step", label:"Cited next step", tone:"next"});
  else if (suggestedSteps.length) signs.push({key:"suggested_step", label:"Suggested Altios follow-up", tone:"hypothesis"});
  if (triage.track === "china_to_overseas") {
    if (strategies.some(item => (item.target_countries || []).length)) signs.push({key:"target", label:"Target market named", tone:"market"});
    if (supportedAltiosOpening) signs.push({key:"altios", label:"Cited Altios opening", tone:"altios"});
    else if (hypothesisAltiosOpening) signs.push({key:"altios_hypothesis", label:"Possible Altios role", tone:"hypothesis"});
    if (footprint) signs.push({key:"footprint", label:"Existing overseas footprint", tone:"footprint"});
    if (audit?.needsCountryResolution) signs.push({key:"country_gap", label:"Country unresolved", tone:"gap"});
  } else {
    if (["strong", "medium", "weak"].includes(String(triage.china_expansion_signal || "").toLowerCase())) signs.push({key:"target", label:"China expansion signal", tone:"market"});
    if (hasEntryWhitespace(triage.china_presence)) signs.push({key:"whitespace", label:"China entry whitespace", tone:"market"});
    if ((triage.opportunities || []).some(item => (item.evidence_urls || []).length)) signs.push({key:"fit", label:"Product-market fit", tone:"fit"});
    if (supportedAltiosOpening) signs.push({key:"altios", label:"Cited Altios opening", tone:"altios"});
    else if (hypothesisAltiosOpening) signs.push({key:"altios_hypothesis", label:"Possible Altios role", tone:"hypothesis"});
  }
  if (demands.some(item => item.basis === "company_evidence" && rowEvidenceUrls(item).length)) signs.push({key:"demand", label:"Cited company demand", tone:"demand"});
  else if (demands.some(item => item.basis === "company_evidence")) signs.push({key:"demand_hypothesis", label:"Company demand needs citation", tone:"hypothesis"});
  else if (demands.some(item => item.basis === "mixed")) signs.push({key:"demand_hypothesis", label:"Mixed-evidence demand", tone:"hypothesis"});
  else if (demands.length) signs.push({key:"demand_hypothesis", label:"Industry demand hypothesis", tone:"hypothesis"});
  const firstStep = observedSteps[0] || suggestedSteps[0] || null;
  const nextMove = firstStep?.action
    || (triage.track === "china_to_overseas" ? audit?.signals?.[0] : "")
    || "No concrete next move verified";
  const altiosOpening = supportedAltiosOpening?.text || hypothesisAltiosOpening?.text || "No specific Altios opening verified";
  const targetSignal = triage.track === "china_to_overseas"
    ? Boolean(audit?.targetCountries?.length)
    : hasEntryWhitespace(triage.china_presence) || ["strong", "medium", "weak"].includes(String(triage.china_expansion_signal || "").toLowerCase());
  const citedDemand = demands.some(item => item.basis === "company_evidence" && rowEvidenceUrls(item).length);
  const productFit = triage.track === "foreign_to_china"
    && (triage.opportunities || []).some(item => (item.evidence_urls || []).length);
  const expansionSuitability = Boolean(
    observedSteps.length || supportedAltiosOpening || targetSignal || citedDemand || productFit
  );
  const relativeKey = [
    Number(expansionSuitability),
    Number(Boolean(verifiedContact && observedSteps.length && supportedAltiosOpening)),
    Number(Boolean(observedSteps.length)),
    Number(Boolean(supportedAltiosOpening)),
    Number(Boolean(targetSignal)),
    Number(Boolean(citedDemand)),
    Number(Boolean(productFit)),
    Number(Boolean(verifiedContact)),
    Number(Boolean(namedContact)),
    Number(Boolean(officialFallback)),
  ];
  return {
    contacts, namedContact, primaryContact, verifiedContact, officialFallback, demands,
    nextSteps, outboundSteps, allSteps, observedSteps, suggestedSteps, firstStep,
    interventions, supportedAltiosOpening, hypothesisAltiosOpening, signs,
    nextMove, altiosOpening, footprint, audit, relativeKey,
  };
}

function evidenceMetrics(triage) {
  const urls = [];
  const addUrls = values => (values || []).forEach(url => {
    if (/^https?:\/\//i.test(url || "")) urls.push(url);
  });
  addUrls(triage.evidence_urls);
  addUrls((triage.revenue || {}).evidence_urls);
  (triage.products || []).forEach(product => addUrls(product.evidence_urls));
  (triage.opportunities || []).forEach(opportunity => addUrls(opportunity.evidence_urls));
  const uniqueUrls = uniqueStrings(urls);
  const gaps = uniqueStrings(triage.evidence_gaps || []);
  let websiteHost = "";
  try { websiteHost = new URL(triage.website || "").hostname.replace(/^www\./, ""); } catch (_) {}
  const officialSourcePresent = uniqueUrls.some(url => {
    try {
      const host = new URL(url).hostname.replace(/^www\./, "");
      return Boolean(websiteHost && (host === websiteHost || host.endsWith(`.${websiteHost}`)))
        || host === "sec.gov" || host.endsWith(".sec.gov") || host.endsWith(".gov");
    } catch (_) { return false; }
  });
  return {urls: uniqueUrls, sourceCount: uniqueUrls.length, gaps, officialSourcePresent};
}

function currentEvidenceConfidence(metrics) {
  if (metrics.sourceCount >= 4 && metrics.officialSourcePresent && metrics.gaps.length <= 1) return "High";
  if (metrics.sourceCount >= 2 && metrics.gaps.length <= 3) return "Medium";
  return "Low";
}

function currencyCode(rawValue) {
  const raw = String(rawValue || "").toUpperCase();
  if (raw.includes("USD") || raw.includes("美元")) return "USD";
  if (raw.includes("EUR") || raw.includes("欧元")) return "EUR";
  if (raw.includes("CAD") || raw.includes("加元")) return "CAD";
  if (raw.includes("GBP") || raw.includes("英镑")) return "GBP";
  if (raw.includes("CNY") || raw.includes("RMB") || raw.includes("人民币")) return "CNY";
  if (raw.includes("NZD") || raw.includes("新西兰元")) return "NZD";
  return raw.match(/\b[A-Z]{3}\b/)?.[0] || "";
}

function cleanNumber(value, digits = 2) {
  const number = Number(value);
  if (!Number.isFinite(number)) return "—";
  return number.toFixed(digits).replace(/\.0+$|(?<=\.[0-9]*?)0+$/g, "");
}

function compactBaseAmount(baseValue, currency) {
  const value = Number(baseValue);
  if (!Number.isFinite(value)) return "Not publicly verified";
  if (Math.abs(value) >= 1e9) {
    const billions = value / 1e9;
    return `${currency ? `${currency} ` : ""}${cleanNumber(billions, Math.abs(billions) < 10 ? 2 : 1)}B`;
  }
  if (Math.abs(value) >= 1e6) {
    return `${currency ? `${currency} ` : ""}${cleanNumber(value / 1e6, 1)}M`;
  }
  return `${currency ? `${currency} ` : ""}${cleanNumber(value, 2)}`;
}

function formatReportedRevenue(value, rawCurrency) {
  const numeric = Number(value);
  if (!Number.isFinite(numeric)) return "Not publicly verified";
  const raw = String(rawCurrency || "");
  const currency = currencyCode(raw);
  if (raw.includes("亿")) return compactBaseAmount(numeric * 1e8, currency);
  if (/billion/i.test(raw) || /\bB\b/.test(raw)) return compactBaseAmount(numeric * 1e9, currency);
  if (/million/i.test(raw) || /\bM\b/.test(raw)) return compactBaseAmount(numeric * 1e6, currency);
  return compactBaseAmount(numeric, currency);
}

function formatRevenueRange(rawValue) {
  const raw = String(rawValue || "").replace(/\([^)]*\)|（[^）]*）/g, "").trim();
  const values = [...raw.matchAll(/\d+(?:\.\d+)?/g)].map(match => Number(match[0])).slice(0, 2);
  if (values.length < 2) return raw || "Not publicly verified";
  const currency = currencyCode(raw);
  let unit = "";
  if (raw.includes("亿")) unit = "hundred-million";
  else if (/billion/i.test(raw) || /\d(?:\.\d+)?\s*B\b/i.test(raw)) unit = "B";
  else if (/million/i.test(raw) || /\d(?:\.\d+)?\s*M\b/i.test(raw)) unit = "M";
  if (unit === "hundred-million") {
    return `${compactBaseAmount(values[0] * 1e8, currency)}–${compactBaseAmount(values[1] * 1e8, "")}`;
  }
  if (unit === "B") {
    const lower = values[0] < 10 ? values[0].toFixed(2) : cleanNumber(values[0], 1);
    const upper = values[1] < 10 ? values[1].toFixed(2) : cleanNumber(values[1], 1);
    return `${currency ? `${currency} ` : ""}${lower}B–${upper}B`;
  }
  if (unit === "M") {
    return `${currency ? `${currency} ` : ""}${cleanNumber(values[0], 1)}M–${cleanNumber(values[1], 1)}M`;
  }
  return `${currency ? `${currency} ` : ""}${cleanNumber(values[0])}–${cleanNumber(values[1])}`;
}

function revenueDisplay(revenue) {
  const status = String(revenue.verification_status || "unverified").toLowerCase();
  const isReported = status === "verified"
    && revenue.reported_value !== null && revenue.reported_value !== undefined;
  const history = Array.isArray(revenue.historical_values) ? revenue.historical_values : [];
  const sources = uniqueStrings((revenue.evidence_urls || []).filter(url => /^https?:\/\//i.test(url)));
  const confidence = isReported ? displayConfidence(revenue.confidence) : "Low";
  if (isReported) {
    const value = formatReportedRevenue(revenue.reported_value, revenue.reported_currency);
    const periodLabels = {
      annual: "FY", full_year: "FY", quarter: "Quarter", quarterly: "Quarter",
      half_year: "Half year", month: "Month", unclear: "Period unclear",
    };
    const period = periodLabels[String(revenue.reported_period || "annual").toLowerCase()] || "Period";
    const year = revenue.reported_year ? `${period} ${revenue.reported_year}` : period;
    return {
      value, kind: "Reported value", confidence, year, isReported: true, supportedEstimate: false,
      explanation: `${value} was matched to an extracted passage for ${year}. ${sources.length} validated revenue source${sources.length === 1 ? " is" : "s are"} attached to the record.`,
    };
  }
  const supportedEstimate = status === "verified_estimate" && history.length >= 3;
  if (supportedEstimate && revenue.estimated_range_eur) {
    const value = formatRevenueRange(revenue.estimated_range_eur);
    const isProxy = /proxy|not .* revenue|parent|母公司/i.test(`${revenue.scope || ""} ${revenue.estimation_method || ""}`);
    return {
      value, kind: isProxy ? "Parent-company proxy" : "Estimated range", confidence: "Low", year: "",
      isReported: false, supportedEstimate: true,
      explanation: `${value} is ${isProxy ? "a parent-company proxy, not standalone company or brand revenue" : "an observed historical range"}. ${revenue.estimation_method || `It is based on ${history.length} validated annual observations.`}`,
    };
  }
  return {
    value: "Not publicly verified", kind: "No defensible estimate", confidence: "Low", year: "",
    isReported: false, supportedEstimate: false,
    explanation: revenue.estimated_range_eur
      ? "A stored model-generated range is hidden because its cited passages, units, entity, or reporting period were not validated."
      : "No exact public revenue figure has been matched to an extracted source passage.",
  };
}

function expansionEvidenceSummary(triage, companyName) {
  const signals = uniqueStrings(triage.overseas_expansion_signals || []);
  const text = signals.join(" ").toLowerCase();
  const evidenceTypes = [];
  if (/exhibition|exhibitor|fair pet|展会|参展|亚洲宠物展/.test(text)) evidenceTypes.push("exhibition participation");
  if (/distributor|distribution|代理|经销|渠道/.test(text)) evidenceTypes.push("an active distributor or channel network");
  if (/e-commerce|ecommerce|tmall|retail|电商|零售|跨境/.test(text)) evidenceTypes.push("Chinese e-commerce or retail availability");
  if (/office|flagship|store|factory|办公室|旗舰店|工厂/.test(text)) evidenceTypes.push("local physical investment");
  if (/year|years|年|持续|深耕/.test(text)) evidenceTypes.push("continued China-market activity");
  if (evidenceTypes.length) return `${companyName}: the record shows ${formatList(evidenceTypes)}.`;
  if (signals.length) return `${companyName} has ${signals.length} recorded expansion signals, but the retained evidence is not summarized in a canonical category.`;
  return `${companyName} is marked as expansion-ready, but no underlying expansion signal is retained in this record.`;
}

function outboundNeedsRerun(triage) {
  return triage.track === "china_to_overseas"
    && triage.classification_basis?.algorithm !== "outbound_expansion_readiness";
}

function effectiveTier(triage) {
  if (outboundNeedsRerun(triage)) return "C";
  return String(triage.tier || "").toUpperCase();
}

function outboundCountryComparison(outbound) {
  const established = new Map();
  const targets = new Map();
  const add = (map, value) => {
    const country = String(value || "").trim();
    if (country) map.set(country.toLowerCase(), country);
  };
  (outbound.overseas_sales || []).forEach(item => add(established, item.country));
  (outbound.foreign_entities || []).forEach(item => {
    if (!/planned|planning|forming|opening|early|new|pilot/i.test(item.maturity || item.status || "")) add(established, item.country);
  });
  (outbound.foreign_activities || []).forEach(item => {
    if (!/planned|planning|forming|opening|early|new|pilot/i.test(item.status || "")) add(established, item.country);
  });
  (outbound.strategy_signals || []).forEach(item => (item.target_countries || []).forEach(country => add(targets, country)));
  (outbound.next_steps || []).forEach(item => add(targets, item.country));
  (outbound.intervention_needs || []).forEach(item => add(targets, item.country));
  const newTargets = [...targets].filter(([key]) => !established.has(key)).map(([, value]) => value);
  const existingExpansion = [...targets].filter(([key]) => established.has(key)).map(([, value]) => value);
  return {established:[...established.values()], targets:[...targets.values()], newTargets, existingExpansion};
}

const OUTBOUND_COUNTRY_TERMS = [
  ["United States", /(?:United States|U\.S\.|USA|美国)/i], ["Canada", /(?:Canada|加拿大)/i],
  ["Mexico", /(?:Mexico|墨西哥)/i], ["Brazil", /(?:Brazil|巴西)/i],
  ["United Kingdom", /(?:United Kingdom|\bUK\b|英国)/i], ["France", /(?:France|法国)/i],
  ["Germany", /(?:Germany|德国)/i], ["Italy", /(?:Italy|意大利)/i],
  ["Spain", /(?:Spain|西班牙)/i], ["Netherlands", /(?:Netherlands|荷兰)/i],
  ["Poland", /(?:Poland|波兰)/i], ["Singapore", /(?:Singapore|新加坡)/i],
  ["Indonesia", /(?:Indonesia|印度尼西亚|印尼)/i], ["India", /(?:India|印度)/i],
  ["Vietnam", /(?:Vietnam|越南)/i], ["Malaysia", /(?:Malaysia|马来西亚)/i],
  ["Thailand", /(?:Thailand|泰国)/i], ["Philippines", /(?:Philippines|菲律宾)/i],
  ["Japan", /(?:Japan|日本)/i], ["South Korea", /(?:South Korea|韩国)/i],
  ["Australia", /(?:Australia|澳大利亚)/i], ["United Arab Emirates", /(?:United Arab Emirates|\bUAE\b|阿联酋)/i],
  ["Saudi Arabia", /(?:Saudi Arabia|沙特)/i], ["Hong Kong", /(?:Hong Kong|香港)/i],
  ["Cayman Islands", /(?:Cayman Islands|开曼群岛)/i], ["Taiwan", /(?:Taiwan|台湾)/i], ["Europe", /(?:Europe|欧洲)/i],
  ["North America", /(?:North America|北美)/i], ["South America", /(?:South America|南美)/i],
  ["Southeast Asia", /(?:Southeast Asia|东南亚)/i], ["Asia-Pacific", /(?:Asia[- ]?Pacific|亚太)/i],
  ["Middle East", /(?:Middle East|中东)/i], ["Africa", /(?:Africa|非洲)/i],
];

function countriesFromPreliminarySignals(signals) {
  const text = uniqueStrings(signals || []).join(" ");
  return OUTBOUND_COUNTRY_TERMS.filter(([, pattern]) => pattern.test(text)).map(([label]) => label);
}

function countriesByNarrativeRole(signals) {
  const targets = [];
  const established = [];
  const unresolved = [];
  const markerIndexes = (text, pattern) => [...text.matchAll(pattern)].map(match => match.index);
  const nearestDistance = (position, indexes) => indexes.length
    ? Math.min(...indexes.map(index => Math.abs(index - position)))
    : Number.POSITIVE_INFINITY;
  for (const signal of uniqueStrings(signals || [])) {
    for (const clause of signal.split(/[。；;，,]/).map(value => value.trim()).filter(Boolean)) {
      const planningMarkers = markerIndexes(clause, /plan(?:ning|ned|s)?|intend|target|expand|entry|enter|next|opening|launch|new market|计划|拟|意向|拓展|扩大|进入|开拓|下一步|新市场/gi);
      const establishedMarkers = markerIndexes(clause, /existing|established|already|office|subsidiar|sales|revenue|customer|node|operate|已|设有|办公室|办事处|子公司|销售|收入|客户|节点|运营|覆盖/gi);
      for (const [country, pattern] of OUTBOUND_COUNTRY_TERMS) {
        const countryIndex = clause.search(pattern);
        if (countryIndex < 0) continue;
        const targetDistance = nearestDistance(countryIndex, planningMarkers);
        const establishedDistance = nearestDistance(countryIndex, establishedMarkers);
        if (targetDistance < establishedDistance) targets.push(country);
        else if (establishedDistance < targetDistance) established.push(country);
        else unresolved.push(country);
      }
    }
  }
  return {targets: uniqueStrings(targets), established: uniqueStrings(established), unresolved: uniqueStrings(unresolved)};
}

function normalizeOutboundCountryLabel(value) {
  const raw = String(value || "").trim();
  if (/^(?:global|worldwide|international|overseas|全球|海外|国际)$/i.test(raw)) return "";
  const match = OUTBOUND_COUNTRY_TERMS.find(([, pattern]) => pattern.test(raw));
  return match ? match[0] : raw;
}

function outboundOpportunityAudit(triage) {
  const stored = triage.classification_basis?.preliminary_audit || {};
  const outbound = triage.outbound_evidence || triage.classification_basis?.outbound_evidence || {};
  const signals = uniqueStrings(triage.overseas_expansion_signals || stored.signals || []);
  const structuredRows = ["strategy_signals", "overseas_sales", "foreign_entities", "foreign_activities", "intervention_needs", "next_steps"]
    .reduce((total, key) => total + (Array.isArray(outbound[key]) ? outbound[key].length : 0), 0);
  const text = signals.join(" ").toLowerCase();
  const planning = /plan|planning|intend|target|expand|entry|strategy|计划|拟|出海战略|海外战略|拓展海外|扩大海外|进入海外|开拓海外/.test(text);
  const action = /launch|open|register|hire|build|invest|acquir|签署|落地|上线|开放|设立|注册|开设|建设|招聘|投资|收购|部署|扩容|升级/.test(text);
  const mature = /mature|established|longstanding|stable|成熟|稳定|长期|已覆盖|全球布局/.test(text);
  const hasNext = (outbound.next_steps || []).length > 0;
  const hasIntervention = (outbound.intervention_needs || []).length > 0;
  const hasStrategy = (outbound.strategy_signals || []).length > 0;
  const hasExecution = ["overseas_sales", "foreign_entities", "foreign_activities"].some(key => (outbound[key] || []).length);
  const matureStructuredFootprint = (outbound.foreign_entities || []).some(item => /stable|established|mature|longstanding|long-standing/i.test(item.maturity || item.status || ""));
  let status = stored.status;
  if (!status) {
    if (hasNext || hasIntervention || (Number(triage.score || 0) >= 70 && hasStrategy)) status = "priority";
    else if (hasStrategy || planning || action) status = "human_review";
    else if (hasExecution || signals.length) status = mature || matureStructuredFootprint ? "monitor" : "human_review";
    else status = "no_signal";
  }
  const labels = {
    priority: "Priority candidate", human_review: "Human review suggested",
    monitor: "Monitor existing footprint", no_signal: "No outbound signal found",
  };
  const structuredCountries = uniqueStrings([
    ...(outbound.established_countries || []),
    ...(outbound.target_countries || []),
    ...(outbound.strategy_signals || []).flatMap(item => item.target_countries || []),
    ...(outbound.overseas_sales || []).map(item => item.country),
    ...(outbound.foreign_entities || []).map(item => item.country),
    ...(outbound.foreign_activities || []).map(item => item.country),
    ...(outbound.intervention_needs || []).map(item => item.country),
    ...(outbound.next_steps || []).map(item => item.country),
  ]).map(normalizeOutboundCountryLabel).filter(Boolean);
  const narrativeCountries = countriesFromPreliminarySignals(signals);
  const countries = uniqueStrings([...structuredCountries, ...narrativeCountries]);
  const comparison = outboundCountryComparison(outbound);
  const narrativeRoles = countriesByNarrativeRole(signals);
  const establishedCountries = uniqueStrings([...(comparison.established || []), ...narrativeRoles.established].map(normalizeOutboundCountryLabel).filter(Boolean));
  const targetCountries = uniqueStrings([...(comparison.targets || []), ...narrativeRoles.targets].map(normalizeOutboundCountryLabel).filter(Boolean));
  const classifiedCountryKeys = new Set([...establishedCountries, ...targetCountries].map(country => country.toLowerCase()));
  const unresolvedRoleCountries = uniqueStrings([...narrativeRoles.unresolved, ...narrativeCountries.filter(country => !classifiedCountryKeys.has(country.toLowerCase()))]);
  const flags = uniqueStrings(stored.flags || []).filter(flag => !/score|numeric/i.test(flag));
  if (signals.length && structuredRows === 0) flags.push(`${signals.length} narrative signal${signals.length === 1 ? " was" : "s were"} not mapped into the structured decision fields.`);
  if (signals.length && structuredRows === 0) flags.push("Legacy ranking data does not reflect the retained overseas clues; review the evidence directly.");
  if (signals.length && !countries.length) flags.push("An overseas/global claim was found, but no destination country or region has been resolved yet.");
  const genericExpansionClaim = /overseas|global|international|出海|海外|全球|国际化/.test(text);
  if ((planning || action || genericExpansionClaim) && !targetCountries.length) flags.push("Existing-country context may be known, but the destination of the next expansion step remains unresolved.");
  const questions = uniqueStrings(stored.human_questions || []);
  if ((planning || action) && !hasNext) questions.push("What is the next target country and the concrete operational step?");
  if ((signals.length || hasExecution) && !hasIntervention) questions.push("Where can Altios support partner search, entity setup, hiring, validation, site selection, investment, or M&A?");
  return {
    status, label: stored.label || labels[status], signals, structuredRows, countries,
    establishedCountries, targetCountries, unresolvedRoleCountries,
    flags: uniqueStrings(flags), questions: uniqueStrings(questions),
    needsCountryResolution: signals.length > 0 && !targetCountries.length && (planning || action || genericExpansionClaim),
    rule: stored.rule || "High-recall AI screening: plausible expansion signals are surfaced for human judgment; automatic priority still requires structured, cited actionability.",
  };
}

function outboundReasoning(triage) {
  const outbound = triage.outbound_evidence || triage.classification_basis?.outbound_evidence || {};
  const components = triage.classification_basis?.components || triage.score_components || {};
  const companyName = shortCompanyName(triage.confirmed_name || triage.company_name);
  const evidence = evidenceMetrics(triage);
  const evidenceConfidence = currentEvidenceConfidence(evidence);
  const revenueInfo = revenueDisplay(triage.revenue || {});
  const investors = Array.isArray(outbound.foreign_investors) ? outbound.foreign_investors : [];
  const strategies = Array.isArray(outbound.strategy_signals) ? outbound.strategy_signals : [];
  const sales = Array.isArray(outbound.overseas_sales) ? outbound.overseas_sales : [];
  const entities = Array.isArray(outbound.foreign_entities) ? outbound.foreign_entities : [];
  const activities = Array.isArray(outbound.foreign_activities) ? outbound.foreign_activities : [];
  const interventionNeeds = Array.isArray(outbound.intervention_needs) ? outbound.intervention_needs : [];
  const nextSteps = Array.isArray(outbound.next_steps) ? outbound.next_steps : [];
  const countries = uniqueStrings(outbound.named_countries || []);
  const countryComparison = outboundCountryComparison(outbound);
  const preliminaryAudit = outboundOpportunityAudit(triage);
  const reasons = [];
  const cautions = [];

  if (strategies.length) {
    reasons.push(`${companyName}: ${strategies.map(item => `${item.claim}${(item.target_countries || []).length ? ` — targets ${formatList(item.target_countries)}` : ""}`).join("; ")}.`);
  } else if (preliminaryAudit.signals.length) {
    reasons.push(`${companyName} has preliminary overseas signals for human review: ${formatList(preliminaryAudit.signals, Math.min(3, preliminaryAudit.signals.length))}.`);
    cautions.push(`These signals were not fully mapped into cited strategy rows, so they should be reviewed rather than treated as absent.`);
  } else {
    cautions.push(`${companyName} has no cited overseas strategy or stated intention to expand abroad.`);
  }
  if (sales.length) {
    reasons.push(`${companyName} already sells ${formatList(sales.map(item => item.product || "products"))} overseas in ${formatList(uniqueStrings(sales.map(item => item.country)))}.`);
  } else {
    cautions.push(`No product has been verified as already selling outside China for ${companyName}.`);
  }
  const matureEntities = entities.filter(item => /stable|established|mature|longstanding|long-standing/i.test(item.maturity || item.status || ""));
  if (entities.length) {
    reasons.push(`${companyName}'s existing foreign footprint is recorded for context: ${formatList(entities.map(item => `${item.entity_name} (${item.entity_type || "entity"}, ${item.country}${item.maturity ? `, ${item.maturity}` : ""})`), entities.length)}.`);
    if (matureEntities.length && !countryComparison.newTargets.length) cautions.push(`${matureEntities.length} foreign operation${matureEntities.length === 1 ? " appears" : "s appear"} stable or mature; existing offices alone do not make ${companyName} a primary expansion target.`);
  } else {
    if (strategies.length || nextSteps.length) reasons.push(`${companyName} has no established foreign entity in the record, leaving market-entry whitespace where expansion support may be useful.`);
    else cautions.push(`No named foreign subsidiary, registered company, office, warehouse, or factory was verified for ${companyName}.`);
  }
  if (activities.length) {
    reasons.push(`${activities.length} explicit foreign activit${activities.length === 1 ? "y/operation was" : "ies/operations were"} found for ${companyName}: ${formatList(activities.map(item => `${item.activity}${item.country ? ` — ${item.country}` : ""}${item.counterparty_or_entity ? ` (${item.counterparty_or_entity})` : ""}`), activities.length)}.`);
  } else {
    cautions.push(`No separately cited foreign project, partnership, distribution activity, registration, investment, or market launch was retained for ${companyName}.`);
  }
  if (interventionNeeds.length) {
    reasons.push(`Where Altios can step in for ${companyName}: ${formatList(interventionNeeds.map(item => `${item.service}: ${item.need} in ${item.country}${item.trigger ? ` — trigger: ${item.trigger}` : ""}`), interventionNeeds.length)}.`);
  } else if (strategies.length || nextSteps.length) {
    cautions.push(`The expansion mandate is visible, but the retained evidence does not yet identify a cited, service-specific Altios intervention need.`);
  }
  if (countryComparison.established.length) reasons.push(`Established/current foreign markets: ${formatList(countryComparison.established, countryComparison.established.length)}.`);
  if (countryComparison.newTargets.length) reasons.push(`New target-market whitespace: ${formatList(countryComparison.newTargets, countryComparison.newTargets.length)}. Existing operations in ${formatList(countryComparison.established, countryComparison.established.length) || "other markets"} do not reduce the opportunity in these different countries.`);
  if (countryComparison.existingExpansion.length) reasons.push(`Deeper-expansion markets already entered: ${formatList(countryComparison.existingExpansion, countryComparison.existingExpansion.length)}; Altios fit depends on the new mandate within each market.`);
  if (investors.length) {
    reasons.push(`${companyName} has foreign-investor evidence: ${formatList(investors.map(item => `${item.investor_name}${item.country ? ` (${item.country})` : ""}`))}; openness is recorded as ${outbound.foreign_investor_openness || "unclear"}.`);
  } else {
    cautions.push(`No named foreign investor or evidence of openness to foreign investment was verified for ${companyName}.`);
  }
  if (nextSteps.length) {
    reasons.push(`${companyName}'s cited next step is ${formatList(nextSteps.map(item => `${item.action} in ${item.country}${item.entity_name ? ` through ${item.entity_name}` : ""}${item.timeframe ? ` (${item.timeframe})` : ""}`))}.`);
  } else {
    cautions.push(`${companyName} has no cited next action tied to a named destination country, such as registering a company or opening another office.`);
  }
  if (countries.length) {
    reasons.push(`The verified outbound footprint or plan names ${countries.length} countr${countries.length === 1 ? "y" : "ies"}: ${formatList(countries)}.`);
  }
  if (evidenceConfidence === "Low") {
    cautions.push(`Outbound conclusions for ${companyName} need stronger direct or first-party citations.`);
  }

  const headline = nextSteps.length || interventionNeeds.length
    ? `${companyName} has a cited expansion action or serviceable overseas mandate for outreach review.`
    : preliminaryAudit.signals.length
      ? `${companyName} has preliminary overseas clues that require human validation before outreach.`
      : `${companyName} currently shows no actionable expansion mandate beyond any established footprint.`;
  const tableReason = nextSteps.length
    ? `${nextSteps[0].action} in ${nextSteps[0].country}${countryComparison.newTargets.some(country => country.toLowerCase() === String(nextSteps[0].country).toLowerCase()) ? " — a new target market" : " — deeper expansion in an existing market"}.`
    : entities.length
      ? `${entities.length} existing foreign ${entities.length === 1 ? "entity" : "entities"} recorded as context; ${countryComparison.newTargets.length ? `new targets: ${formatList(countryComparison.newTargets, countryComparison.newTargets.length)}` : "no different target market verified"}.`
      : sales.length
        ? (() => {
            const salesCountries = uniqueStrings(sales.map(item => item.country));
            return salesCountries.length
              ? `Existing overseas sales in ${formatList(salesCountries)}; legal footprint and next step still need verification.`
              : "Existing overseas sales were reported, but the destination country is unresolved and requires follow-up research.";
          })()
        : strategies.length
          ? `Planning-stage mandate: ${strategies[0].claim}${(strategies[0].target_countries || []).length ? ` — ${formatList(strategies[0].target_countries)}` : ""}.`
          : preliminaryAudit.signals[0] || cautions[0] || headline;
  const sourceSummary = `${evidence.sourceCount} distinct sources · ${evidence.gaps.length} material gap${evidence.gaps.length === 1 ? "" : "s"} · ${evidence.officialSourcePresent ? "official source present" : "no first-party source identified"}.`;
  return {headline, reasons, cautions, sourceSummary, evidence, evidenceConfidence, revenueInfo, tableReason, outbound, activities, interventionNeeds, matureEntities, countryComparison, preliminaryAudit};
}

function tierReasoning(triage) {
  if (triage.track === "china_to_overseas") return outboundReasoning(triage);
  const components = triage.classification_basis?.components || triage.score_components || {};
  const revenue = triage.revenue || {};
  const opportunities = Array.isArray(triage.opportunities) ? triage.opportunities : [];
  const companyName = shortCompanyName(triage.confirmed_name || triage.company_name);
  const country = displayCountry(triage.country);
  const opportunityNames = opportunities.map(item => item.product_name || item.name).filter(Boolean);
  const evidence = evidenceMetrics(triage);
  const revenueInfo = revenueDisplay(revenue);
  const reasons = [];
  const cautions = [];

  if (opportunities.length) {
    reasons.push(`${companyName} has ${opportunities.length} documented product opportunit${opportunities.length === 1 ? "y" : "ies"}: ${formatList(opportunityNames)}.`);
  } else {
    cautions.push(`No product-level market opportunity has been documented for ${companyName}.`);
  }

  const expansionSignal = String(triage.china_expansion_signal || "none").toLowerCase();
  if (expansionSignal === "strong") {
    const expansionReason = expansionEvidenceSummary(triage, companyName);
    if ((triage.overseas_expansion_signals || []).length) reasons.push(expansionReason);
    else cautions.push(expansionReason);
  } else if (["medium", "weak"].includes(expansionSignal)) {
    cautions.push(`For ${companyName}, the China-expansion signal is ${expansionSignal}; the record does not yet demonstrate a firm commitment.`);
  } else {
    cautions.push(`No credible China-expansion signal has been identified for ${companyName}.`);
  }

  const presence = String(triage.china_presence || "unclear").toLowerCase();
  if (presence === "absent") {
    reasons.push(`${companyName} has no established China presence, leaving meaningful market-entry whitespace.`);
  } else if (["distributor", "retailer"].includes(presence)) {
    reasons.push(`${companyName}: China presence is channel-led (${displayPresence(presence)}), leaving room for deeper local expansion.`);
  } else if (/factory|established operations/.test(presence)) {
    cautions.push(`${companyName} already has ${displayPresence(presence).toLowerCase()} in China, reducing the whitespace for a new market-entry mandate.`);
  } else {
    cautions.push(`${companyName}: China presence is recorded as ${displayPresence(presence).toLowerCase()}, so the available whitespace needs review.`);
  }

  if (revenueInfo.isReported) {
    reasons.push(`${companyName}: the financial-capacity signal is based on ${revenueInfo.value} (${revenueInfo.year}), with ${uniqueStrings(revenue.evidence_urls || []).length} attached revenue source${uniqueStrings(revenue.evidence_urls || []).length === 1 ? "" : "s"}.`);
  } else if (revenueInfo.supportedEstimate) {
    cautions.push(`${companyName}: financial capacity uses ${revenueInfo.value} as a ${revenueInfo.kind.toLowerCase()}, not verified standalone revenue.`);
  } else {
    cautions.push(`${companyName} has no verified standalone revenue figure; unsupported model-generated ranges are hidden.`);
  }

  const evidenceConfidence = currentEvidenceConfidence(evidence);
  const confidence = evidenceConfidence.toLowerCase();
  if (confidence === "high") {
    reasons.push(`The assessment for ${companyName} uses ${evidence.sourceCount} distinct sources${evidence.officialSourcePresent ? ", including first-party or official evidence" : ""}, with ${evidence.gaps.length} material gap${evidence.gaps.length === 1 ? "" : "s"}.`);
  } else if (evidence.gaps.length) {
    cautions.push(`The record for ${companyName} contains ${evidence.gaps.length} material evidence gap${evidence.gaps.length === 1 ? "" : "s"}; the most important is: ${summarizeEvidenceGap(evidence.gaps[0])}`);
  } else {
    cautions.push(`Stored confidence for ${companyName} is ${displayConfidence(confidence)}, based on ${evidence.sourceCount} distinct sources; first-party coverage should be checked before outreach.`);
  }

  const headline = opportunities.length && hasEntryWhitespace(triage.china_presence)
    ? `${companyName} has cited product relevance and remaining China entry whitespace.`
    : opportunities.length
      ? `${companyName} has documented product relevance, while the incremental China mandate still needs validation.`
      : `${companyName} needs stronger company-specific evidence before outreach.`;
  const tableReason = opportunities.length
    ? `${opportunities.length} documented opportunit${opportunities.length === 1 ? "y" : "ies"}, led by ${opportunityNames[0] || "the researched product set"}.`
    : cautions.find(item => /evidence|revenue/.test(item)) || cautions[0] || headline;
  const sourceSummary = `${evidence.sourceCount} distinct sources · ${evidence.gaps.length} material gap${evidence.gaps.length === 1 ? "" : "s"} · ${evidence.officialSourcePresent ? "official source present" : "no first-party source identified"}.`;
  return {headline, reasons, cautions, sourceSummary, evidence, evidenceConfidence, revenueInfo, tableReason};
}

let activeReasonTooltip = null;

function positionReasonTooltip(target, event) {
  if (!activeReasonTooltip) return;
  const rect = target.getBoundingClientRect();
  const tooltipRect = activeReasonTooltip.getBoundingClientRect();
  const desiredLeft = event?.clientX ?? rect.left;
  const desiredTop = event?.clientY ? event.clientY + 14 : rect.bottom + 8;
  const left = Math.min(Math.max(12, desiredLeft), window.innerWidth - tooltipRect.width - 12);
  const top = desiredTop + tooltipRect.height > window.innerHeight - 12
    ? Math.max(12, rect.top - tooltipRect.height - 8)
    : desiredTop;
  activeReasonTooltip.style.left = `${left}px`;
  activeReasonTooltip.style.top = `${top}px`;
}

function showReasonTooltip(target, event) {
  if (!target?.dataset.tooltipText) return;
  activeReasonTooltip?.remove();
  activeReasonTooltip = document.createElement("div");
  activeReasonTooltip.className = "reason-tooltip";
  activeReasonTooltip.setAttribute("role", "tooltip");
  activeReasonTooltip.innerHTML = `<strong>${escapeHtml(target.dataset.tooltipTitle || "Why")}</strong><span>${escapeHtml(target.dataset.tooltipText)}</span>`;
  document.body.appendChild(activeReasonTooltip);
  positionReasonTooltip(target, event);
}

document.addEventListener("pointerover", event => {
  const target = event.target.closest("[data-tooltip-text]");
  if (target) showReasonTooltip(target, event);
});
document.addEventListener("pointermove", event => {
  const target = event.target.closest("[data-tooltip-text]");
  if (target && activeReasonTooltip) positionReasonTooltip(target, event);
});
document.addEventListener("pointerout", event => {
  if (event.target.closest("[data-tooltip-text]")) {
    activeReasonTooltip?.remove();
    activeReasonTooltip = null;
  }
});
document.addEventListener("focusin", event => {
  const target = event.target.closest("[data-tooltip-text]");
  if (target) showReasonTooltip(target);
});
document.addEventListener("focusout", event => {
  if (event.target.closest("[data-tooltip-text]")) {
    activeReasonTooltip?.remove();
    activeReasonTooltip = null;
  }
});

// UI STAGE 1 — collect/validate input and submit a new research job.
function manualCompanies() {
  const seen = new Set();
  return $("companyNames").value.split(/\r?\n/).map(name => name.trim()).filter(name => {
    const key = name.toLowerCase();
    if (!name || seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

function updateRunState() {
  const count = manualCompanies().length;
  $("manualCompanyCount").textContent = `${count} ${count === 1 ? "company" : "companies"}`;
  const ready = Boolean($("exhibitionName").value.trim() && $("exhibitionYear").value && count);
  $("runButton").disabled = !ready;
  if ($("mode").value === "demo" && count) {
    $("formMessage").textContent = "Offline demo recognizes sample companies only. Use Live mode for real company names.";
  } else if (ready) {
    $("formMessage").textContent = `${count} target ${count === 1 ? "company" : "companies"} ready for comparative research.`;
  }
}

["exhibitionName", "exhibitionYear", "exhibitionIndustry", "companyNames"].forEach(id => {
  $(id).addEventListener("input", updateRunState);
});
$("mode").addEventListener("change", updateRunState);

$("demoButton").addEventListener("click", () => {
  $("exhibitionName").value = "Future Industries Expo 2026";
  $("exhibitionYear").value = "2026";
  $("exhibitionIndustry").value = "Industrial Technology";
  $("companyNames").value = sampleCompanies.join("\n");
  $("mode").value = "demo";
  updateRunState();
  $("formMessage").textContent = "Sample loaded: 10 synthetic companies in one comparative list.";
});

$("runButton").addEventListener("click", async () => {
  $("runButton").disabled = true;
  $("formMessage").textContent = "Starting research…";
  const payload = {
    mode: $("mode").value,
    reasoning_effort: $("reasoningEffort").value,
  };
  payload.exhibition = {
    name: $("exhibitionName").value.trim(),
    year: Number($("exhibitionYear").value),
    industry: $("exhibitionIndustry").value.trim(),
  };
  payload.companies = manualCompanies();
  try {
    const response = await fetch("/api/jobs", {
      method: "POST",
      headers: {"Content-Type":"application/json"},
      body: JSON.stringify(payload),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Could not start job");
    state.jobId = data.job_id;
    resetSelection();
    $("formMessage").textContent = `Run ${state.jobId} started.`;
    await refreshJobs();
    startPolling();
  } catch (error) {
    $("formMessage").textContent = error.message;
    updateRunState();
  }
});

$("jobSelect").addEventListener("change", () => {
  state.jobId = $("jobSelect").value || null;
  resetSelection();
  if (state.jobId) startPolling();
});

$("companySearch").addEventListener("input", () => renderCompanies(state.companies));
$("decisionFilter").addEventListener("change", () => renderCompanies(state.companies));
document.querySelectorAll("[data-track]").forEach(button => {
  button.addEventListener("click", () => {
    const trackChanged = state.track !== button.dataset.track;
    state.track = button.dataset.track;
    document.querySelectorAll("[data-track]").forEach(item => {
      const active = item === button;
      item.classList.toggle("active", active);
      item.setAttribute("aria-selected", active ? "true" : "false");
    });
    if (trackChanged) {
      $("decisionFilter").value = "all";
      clearSelectedCompany();
    }
    renderMethodologyForTrack();
    renderCompanies(state.companies);
  });
});

function renderMethodologyForTrack() {
  const outbound = state.track === "china_to_overseas";
  $("opportunityHeader").textContent = outbound ? "Overseas / Altios opening" : "China / Altios opening";
  $("methodologyTitle").textContent = outbound
    ? "How outbound evidence is reviewed"
    : "How inbound evidence is reviewed";
  $("methodologySubtitle").textContent = outbound
    ? "Show outbound evidence logic"
    : "Show inbound evidence logic";
  document.querySelectorAll("[data-method-track]").forEach(section => {
    section.hidden = section.dataset.methodTrack !== state.track;
  });
  document.querySelectorAll("[data-filter-track]").forEach(option => {
    const relevant = option.dataset.filterTrack === state.track;
    option.hidden = !relevant;
    option.disabled = !relevant;
  });
}

function clearSelectedCompany() {
  stopIncrementalPolling();
  state.selectedCompany = null;
  $("events").innerHTML = '<p class="empty-cell">Select a company to inspect its processing trace.</p>';
  $("eventCount").textContent = "0 events";
  $("artifacts").innerHTML = '<p class="empty-cell">Select a company as soon as it appears.</p>';
  $("opportunities").innerHTML = "";
  $("revenueExplanation").innerHTML = "";
  $("decisionBrief").innerHTML = "";
  $("aiAudit").innerHTML = "";
  $("classificationExplanation").innerHTML = "";
  $("detailTitle").textContent = "Select a company";
  $("detailStatus").className = "badge neutral";
  $("detailStatus").textContent = "Waiting";
}

function resetSelection() {
  clearSelectedCompany();
  state.eventSequence = 0;
  state.allEvents = [];
  state.companies = [];
  $("supervisorActivity").innerHTML = '<span>The Kimi supervisor is waiting for the first persisted handoff.</span>';
}

async function refreshJobs() {
  const data = await fetchJson("/api/jobs");
  const select = $("jobSelect");
  select.innerHTML = "";
  if (!data.jobs.length) {
    select.innerHTML = '<option value="">No runs yet</option>';
    return;
  }
  for (const job of data.jobs) {
    const option = document.createElement("option");
    option.value = job.id;
    option.textContent = `${job.id} · ${job.status} · ${job.mode}`;
    option.selected = job.id === state.jobId;
    select.appendChild(option);
  }
}

// UI STAGE 2 — poll job summaries/events while background research runs.
function startPolling() {
  if (state.poller) clearInterval(state.poller);
  poll();
  state.poller = setInterval(poll, 850);
}

async function poll() {
  if (!state.jobId) return;
  try {
    const [job, eventData] = await Promise.all([
      fetchJson(`/api/jobs/${state.jobId}`),
      fetchJson(`/api/jobs/${state.jobId}/events?after=${state.eventSequence}`),
    ]);
    renderJob(job);
    storeEvents(eventData.events);
    if (["completed", "failed"].includes(job.status)) {
      clearInterval(state.poller);
      state.poller = null;
      updateRunState();
      refreshJobs();
    }
  } catch (error) {
    $("formMessage").textContent = error.message;
  }
}

function renderJob(job) {
  const total = job.company_count || 0;
  const done = (job.completed_company_count || 0) + (job.failed_company_count || 0);
  const percent = total ? Math.round(done / total * 100) : 0;
  $("runSummary").classList.remove("empty");
  $("runSummary").innerHTML = [
    [total, "Companies", "total"],
    [job.completed_company_count || 0, "Completed", "success"],
    [job.failed_company_count || 0, "Failed", "danger"],
  ].map(([value,label,tone]) => `<div class="metric ${tone}"><strong>${value}</strong><span>${label}</span></div>`).join("");
  $("progressBar").style.width = `${percent}%`;
  $("progressText").textContent = `${percent}%`;
  $("stageStrip").innerHTML = `${badge(job.status)} <span>${done} of ${total} company pipelines finished</span>${job.error ? `<span class="subtle">${escapeHtml(job.error)}</span>` : ""}`;
  const usage = job.usage || {};
  const providers = usage.providers || {};
  $("usageSummary").innerHTML = [
    [usage.searches || 0, "Searches"],
    [providers.doubao?.searches || 0, "Doubao search"],
    [providers.kimi?.requests || 0, "Kimi finalists"],
    [`¥${Number(usage.estimated_cost_cny || 0).toFixed(3)}`, "Doubao model"],
  ].map(([value, label]) => `<span><strong>${escapeHtml(value)}</strong>${escapeHtml(label)}</span>`).join("");
  state.companies = job.companies || [];
  const exportButton = $("exportExcel");
  exportButton.disabled = job.status !== "completed" || !state.companies.length;
  exportButton.title = exportButton.disabled
    ? "Available after the selected research run completes"
    : "Download editable research tables, reasoning, and citation URLs";
  renderSearchActivity(job);
  renderCompanies(state.companies);
}

$("exportExcel").addEventListener("click", () => {
  if (!state.jobId || $("exportExcel").disabled) return;
  window.location.href = `/api/jobs/${encodeURIComponent(state.jobId)}/export.xlsx`;
});

function renderSearchActivity(job) {
  const companies = job.companies || [];
  const usage = job.usage || {};
  const searches = Number(usage.searches || 0);
  const researched = companies.filter(company => (company.triage_json || {}).evidence_urls?.length);
  const active = companies.filter(company => company.research_status === "running");
  let stage = "Waiting for the first search.";
  let topics = ["Exhibition and China market overview", "Product clusters, competitors, and market gaps"];
  if (job.status === "completed") {
    stage = `Search complete · ${searches} Doubao searches recorded.`;
  } else if (companies.length === 0 && searches) {
    stage = `Preparing shared market research · ${searches} searches completed.`;
  } else if (companies.length) {
    stage = researched.length
      ? `Company research arriving · ${researched.length} of ${companies.length} records have cited sources.`
      : `Screening ${companies.length} companies · ${searches} searches completed.`;
    topics = [
      "Official identity, website, and product portfolio",
      "Revenue evidence and company capacity",
      "China presence, distributors, offices, and expansion signals",
      "Product-market gaps, local competitors, and outreach fit",
    ];
  }
  const sources = [];
  companies.forEach(company => {
    const triage = company.triage_json || {};
    (triage.evidence_urls || []).forEach(url => {
      if (/^https?:\/\//i.test(url) && !sources.includes(url)) sources.push(url);
    });
  });
  const activeText = active.length
    ? `<p class="search-active"><strong>Active:</strong> ${active.map(company => escapeHtml(company.confirmed_name || company.raw_name)).join(", ")}</p>`
    : "";
  const sourceHtml = sources.length
    ? `<div class="search-sources"><strong>Sources received</strong>${sources.slice(0, 6).map(url => {
        let label = url;
        try { label = new URL(url).hostname; } catch (_) {}
        return `<a href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(label)}</a>`;
      }).join("")}</div>`
    : '<p class="search-waiting">Source links will appear as each company response is saved.</p>';
  $("searchActivity").innerHTML = `
    <details open>
      <summary><strong>Search activity</strong><span>${escapeHtml(stage)}</span></summary>
      ${activeText}
      <div class="search-topics">${topics.map(topic => `<span>${escapeHtml(topic)}</span>`).join("")}</div>
      ${sourceHtml}
    </details>`;
}

function renderRunAudit(companies) {
  const container = $("runAuditSummary");
  const researched = companies.filter(company => company.research_status === "completed" && company.triage_json?.track === state.track);
  if (!researched.length) {
    container.innerHTML = "";
    return;
  }
  const decisions = researched.map(company => decisionSignals(company.triage_json || {}));
  const countSign = key => decisions.filter(decision => decision.signs.some(sign => sign.key === key)).length;
  const verifiedContacts = decisions.filter(decision => decision.verifiedContact).length;
  const officialRoutes = decisions.filter(decision => !decision.namedContact && decision.officialFallback).length;
  const candidateContacts = decisions.filter(decision => decision.namedContact && !decision.verifiedContact).length;
  const noUsableContact = decisions.filter(decision => !decision.verifiedContact && !decision.officialFallback && !decision.namedContact).length;
  const nextSteps = countSign("next_step");
  const altiosOpenings = countSign("altios");
  const countryGaps = countSign("country_gap");
  const hypotheses = decisions.filter(decision => decision.demands.some(item => item.basis === "industry_inference")).length;
  container.innerHTML = `
    <section class="run-audit-card">
      <div><small>Relative decision review · ${state.track === "china_to_overseas" ? "outbound" : "inbound"}</small><strong>Companies are ordered by decision usefulness within this list</strong><p>No visible fixed score or tier is used. Review order reflects contact quality, a concrete next move, market specificity, Altios fit, and evidence completeness.</p></div>
      <div class="run-audit-metrics">
        <span><strong>${verifiedContacts}</strong>Verified named contacts</span>
        <span><strong>${nextSteps}</strong>Cited next steps</span>
        <span><strong>${altiosOpenings}</strong>Cited Altios openings</span>
        <span><strong>${countryGaps}</strong>Country gaps</span>
      </div>
      <div class="run-audit-flags">
        <span><strong>${researched.length}</strong> companies compared only against this selected direction.</span>
        <span><strong>${hypotheses}</strong> companies include industry-derived demand hypotheses that require human validation.</span>
        <span><strong>${officialRoutes}</strong> companies have an official fallback route but no named decision maker.</span>
        <span><strong>${candidateContacts}</strong> companies have a named decision-maker candidate that still needs verification.</span>
        <span><strong>${noUsableContact}</strong> companies still lack both a named decision-maker candidate and an official fallback route.</span>
      </div>
    </section>`;
}

// UI STAGE 3 — render companies relative to the selected inbound/outbound list.
function renderCompanies(companies) {
  renderRunAudit(companies);
  const body = $("companyRows");
  const query = $("companySearch").value.trim().toLowerCase();
  const decisionFilter = $("decisionFilter").value;
  const filtered = companies.filter(company => {
    const triage = company.triage_json || {};
    const track = triage.track || "unknown";
    const decision = decisionSignals(triage);
    const haystack = `${company.confirmed_name || company.raw_name} ${company.country || ""} ${company.exhibition_name || ""} ${decision.primaryContact?.name || ""} ${decision.primaryContact?.title || ""} ${decision.nextMove}`.toLowerCase();
    const classified = company.research_status === "completed"
      && Boolean(company.triage_json)
      && ["foreign_to_china", "china_to_overseas"].includes(track);
    const decisionMatch = decisionFilter === "all"
      || (decisionFilter === "contact" && Boolean(decision.namedContact))
      || (decisionFilter === "contact_route" && !decision.namedContact && Boolean(decision.officialFallback))
      || (decisionFilter === "next_step" && decision.observedSteps.length)
      || (decisionFilter === "suggested_step" && decision.suggestedSteps.length)
      || (decisionFilter === "altios" && decision.signs.some(sign => sign.key === "altios"))
      || (decisionFilter === "altios_hypothesis" && decision.signs.some(sign => sign.key === "altios_hypothesis"))
      || (decisionFilter === "whitespace" && decision.signs.some(sign => sign.key === "whitespace"))
      || (decisionFilter === "country_gap" && decision.signs.some(sign => sign.key === "country_gap"))
      || (decisionFilter === "footprint" && decision.footprint);
    return classified && track === state.track && (!query || haystack.includes(query))
      && decisionMatch;
  }).sort((a, b) => {
    const relativeDifference = compareRelativeKeys(
      decisionSignals(a.triage_json || {}).relativeKey,
      decisionSignals(b.triage_json || {}).relativeKey
    );
    if (relativeDifference) return relativeDifference;
    const evidenceDifference = evidenceMetrics(b.triage_json || {}).sourceCount - evidenceMetrics(a.triage_json || {}).sourceCount;
    if (evidenceDifference) return evidenceDifference;
    return String(a.confirmed_name || a.raw_name).localeCompare(
      String(b.confirmed_name || b.raw_name)
    );
  });
  const classifiedCount = companies.filter(company => (
    company.research_status === "completed"
    && company.triage_json
    && company.triage_json.track === state.track
  )).length;
  $("companyCount").textContent = `${filtered.length} shown · ${classifiedCount} classified`;
  if (!companies.length) {
    body.innerHTML = '<tr><td colspan="7" class="empty-cell">Companies will appear here when the run starts.</td></tr>';
    return;
  }
  if (!filtered.length) {
    const unresearched = companies.filter(company => company.research_status !== "completed").length;
    body.innerHTML = `<tr><td colspan="7" class="empty-cell">${
      unresearched
        ? `${unresearched} compan${unresearched === 1 ? "y is" : "ies are"} still unresearched and will appear only after classification.`
        : "No researched companies match the current direction and decision filters."
    }</td></tr>`;
    return;
  }
  body.innerHTML = filtered.map(company => {
    const triage = company.triage_json || {};
    const decision = decisionSignals(triage);
    const metrics = evidenceMetrics(triage);
    const confidence = currentEvidenceConfidence(metrics);
    const contact = decision.primaryContact;
    const targetMarkets = decision.audit?.targetCountries || [];
    const establishedMarkets = decision.audit?.establishedCountries || [];
    const selected = state.selectedCompany === company.id ? "selected" : "";
    return `<tr class="${selected}" data-id="${escapeHtml(company.id)}" tabindex="0" role="button" aria-label="Inspect ${escapeHtml(company.confirmed_name || company.raw_name)}">
      <td><span class="company-name">${escapeHtml(company.confirmed_name || company.raw_name)}</span><span class="subtle">${escapeHtml(displayCountry(triage.country || company.country))} · ${escapeHtml(company.exhibition_name)}</span></td>
      <td><div class="signal-chips">${decision.signs.length ? decision.signs.slice(0, 5).map(sign => `<span class="signal-chip ${escapeHtml(sign.tone)}">${escapeHtml(sign.label)}</span>`).join("") : '<span class="signal-chip gap">Needs evidence</span>'}</div><span class="subtle">Ordered relative to this ${state.track === "china_to_overseas" ? "outbound" : "inbound"} list</span></td>
      <td>${contact ? `<strong class="contact-name">${escapeHtml(contact.name || contact.department || "Official company channel")}</strong><span class="subtle">${escapeHtml(contact.title || contact.department || (isNamedDecisionMaker(contact) ? "Role not verified" : "Fallback route; no named decision maker"))}</span><span class="contact-status ${isNamedDecisionMaker(contact) ? escapeHtml(effectiveContactStatus(contact)) : "official-route"}">${isNamedDecisionMaker(contact) ? escapeHtml(effectiveContactStatus(contact)) : "official route"}</span>` : '<span class="empty-cell">No public contact route found</span>'}</td>
      <td><strong class="decision-line">${escapeHtml(decision.nextMove)}</strong>${decision.firstStep?.country ? `<span class="subtle">${escapeHtml(decision.firstStep.country)}</span>` : ""}<span class="subtle ${decision.firstStep?.observed ? "evidence-supported" : "hypothesis-text"}">${decision.firstStep?.observed ? "Cited company step" : decision.firstStep ? "Analyst suggestion · validate before outreach" : "No concrete action verified"}</span></td>
      <td><strong class="decision-line">${escapeHtml(decision.altiosOpening)}</strong><span class="subtle ${decision.supportedAltiosOpening ? "evidence-supported" : "hypothesis-text"}">${decision.supportedAltiosOpening ? "Supported by company evidence" : decision.hypothesisAltiosOpening ? "Hypothesis · validate with the company" : "No specific opening verified"}</span>${targetMarkets.length ? `<span class="subtle">Target markets: ${escapeHtml(formatList(targetMarkets, 4))}</span>` : ""}${establishedMarkets.length ? `<span class="subtle footprint-context">Existing footprint: ${escapeHtml(formatList(establishedMarkets, 4))}</span>` : ""}</td>
      <td><strong>${metrics.sourceCount} source${metrics.sourceCount === 1 ? "" : "s"}</strong><span class="subtle">${escapeHtml(confidence)} confidence · ${metrics.gaps.length} open gap${metrics.gaps.length === 1 ? "" : "s"}</span></td>
      <td>${badge(company.research_status)}${triage.verified ? '<span class="subtle">Independent verification completed</span>' : '<span class="subtle">Verification pending</span>'}${company.last_error ? `<span class="subtle error-text">${escapeHtml(company.last_error)}</span>` : ""}</td>
    </tr>`;
  }).join("");
  body.querySelectorAll("tr[data-id]").forEach(row => {
    const inspect = () => selectCompany(row.dataset.id);
    row.addEventListener("click", inspect);
    row.addEventListener("keydown", event => {
      if (!["Enter", " "].includes(event.key)) return;
      event.preventDefault();
      inspect();
    });
  });
}

function storeEvents(events) {
  if (!events.length) return;
  for (const event of events) {
    state.eventSequence = Math.max(state.eventSequence, event.sequence);
    state.allEvents.push(event);
  }
  renderSupervisorActivity();
  if (state.selectedCompany && events.some(event => event.company_id === state.selectedCompany)) renderSelectedEvents();
}

function renderSupervisorActivity() {
  const container = $("supervisorActivity");
  const events = state.allEvents.filter(event =>
    event.agent_name === "kimi_job_supervisor"
      || event.event_type === "workflow_handoff"
      || String(event.event_type || "").startsWith("supervisor_")
  ).slice(-12);
  if (!events.length) {
    container.innerHTML = '<span>The Kimi supervisor is waiting for the first persisted handoff.</span>';
    return;
  }
  container.innerHTML = `
    <details open>
      <summary><strong>Workflow &amp; Kimi supervisor activity</strong><span>${events.length} recent handoff${events.length === 1 ? "" : "s"}</span></summary>
      <div class="supervisor-event-list">${events.map(event => {
        const payload = event.payload_json || {};
        const label = payload.tool || payload.stage || event.agent_name;
        const tool = label ? `<small>${escapeHtml(label)}</small>` : "";
        return `<div class="supervisor-event"><span>${escapeHtml(event.message)}</span>${tool}</div>`;
      }).join("")}</div>
    </details>`;
}

function renderSelectedEvents() {
  const container = $("events");
  container.innerHTML = "";
  if (!state.selectedCompany) {
    container.innerHTML = '<p class="empty-cell">Select a company to inspect its processing trace.</p>';
    $("eventCount").textContent = "0 events";
    return;
  }
  const selectedEvents = state.allEvents.filter(event => event.company_id === state.selectedCompany);
  if (!selectedEvents.length) {
    container.innerHTML = '<p class="empty-cell">This company is queued; agent processing has not started yet.</p>';
    $("eventCount").textContent = "0 events";
    return;
  }
  for (const event of selectedEvents) {
    const details = document.createElement("details");
    details.className = `event ${event.level || "info"}`;
    const summary = document.createElement("summary");
    summary.textContent = event.message;
    const meta = document.createElement("span");
    meta.className = "event-meta";
    meta.textContent = `#${event.sequence} · ${event.agent_name || event.event_type} · ${event.level}`;
    summary.appendChild(meta);
    details.appendChild(summary);
    if (event.payload_json !== null) {
      const pre = document.createElement("pre");
      pre.textContent = pretty(event.payload_json);
      details.appendChild(pre);
    }
    container.appendChild(details);
  }
  $("eventCount").textContent = `${selectedEvents.length} events`;
}

function stopIncrementalPolling() {
  if (state.incrementalPoller) clearInterval(state.incrementalPoller);
  state.incrementalPoller = null;
  state.incrementalCompanyId = null;
  state.incrementalRefreshing = false;
}

function hasActiveIncrementalResearch(company) {
  return (company.incremental_research || []).some(request =>
    ["pending", "running"].includes(request.status)
  );
}

function publicSourceLink(url, label = "source") {
  return /^https?:\/\//i.test(String(url || ""))
    ? `<a href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(label)}</a>`
    : "";
}

// UI STAGE 4 — evidence inspector: decision-maker, next move, market, Altios opening.
function renderDecisionBrief(company) {
  const container = $("decisionBrief");
  const triage = company.triage_json || {};
  if (!triage.track) {
    container.innerHTML = "";
    return;
  }
  const decision = decisionSignals(triage);
  const contacts = decision.contacts.slice(0, 3);
  const contactHtml = contacts.length ? contacts.map((contact, index) => {
    const links = contactEvidenceUrls(contact);
    const channels = [
      contact.public_email ? `<a href="mailto:${escapeHtml(contact.public_email)}">${escapeHtml(contact.public_email)}</a>` : "",
      contact.public_phone ? `<span>${escapeHtml(contact.public_phone)}</span>` : "",
    ].filter(Boolean).join(" · ");
    const named = isNamedDecisionMaker(contact);
    return `<article class="contact-card ${index === 0 ? "primary" : ""}">
      <div><small>${named ? (index === 0 ? "Primary decision-maker line" : "Alternative decision maker") : "Official fallback route"}</small><strong>${escapeHtml(contact.name || contact.department || "Official company channel")}</strong><span>${escapeHtml(contact.title || contact.department || (named ? "Role not publicly verified" : "No named decision maker verified"))}</span></div>
      <span class="contact-status ${named ? escapeHtml(effectiveContactStatus(contact)) : "official-route"}">${named ? escapeHtml(effectiveContactStatus(contact)) : "official route"}</span>
      ${contact.decision_area ? `<p><strong>Decision area:</strong> ${escapeHtml(contact.decision_area)}</p>` : ""}
      ${contact.why_relevant ? `<p><strong>Why this person:</strong> ${escapeHtml(contact.why_relevant)}</p>` : ""}
      ${channels ? `<p class="contact-channel"><strong>Public channel:</strong> ${channels}</p>` : ""}
      <p class="contact-sources"><strong>Sources:</strong> ${links.length ? links.map((url, linkIndex) => publicSourceLink(url, linkIndex ? `source ${linkIndex + 1}` : "role/contact source")).join(" · ") : "No direct public source retained"}</p>
    </article>`;
  }).join("") : `<article class="contact-card missing"><small>Contact gap</small><strong>No public decision maker verified</strong><p>Use an official company contact channel and request a dedicated leadership search before outreach.</p></article>`;
  const demands = decision.demands.slice(0, 3);
  const demandHtml = demands.length ? demands.map(demand => {
    const basisLabel = demand.basis === "company_evidence" ? "Observed company demand"
      : demand.basis === "mixed" ? "Company evidence + industry inference"
      : "Industry-derived hypothesis";
    return `<article class="demand-card ${escapeHtml(demand.basis || "industry_inference")}">
      <div><small>${escapeHtml(basisLabel)}</small><strong>${escapeHtml(demand.need)}</strong></div>
      ${demand.why_now ? `<p>${escapeHtml(demand.why_now)}</p>` : ""}
      ${demand.market_scope ? `<p><strong>Market scope:</strong> ${escapeHtml(demand.market_scope)}</p>` : ""}
      ${demand.target_countries?.length ? `<p><strong>Markets:</strong> ${escapeHtml(formatList(demand.target_countries, demand.target_countries.length))}</p>` : ""}
      ${demand.altios_service ? `<p><strong>Altios role:</strong> ${escapeHtml(demand.altios_service)}</p>` : ""}
      ${demand.recommended_next_step ? `<p><strong>Suggested next step:</strong> ${escapeHtml(demand.recommended_next_step)}</p>` : ""}
      ${demand.assumptions?.length ? `<p class="assumption"><strong>Assumptions:</strong> ${escapeHtml(formatList(demand.assumptions, demand.assumptions.length))}</p>` : ""}
      <p class="contact-sources"><strong>Sources:</strong> ${(demand.evidence_urls || []).length ? demand.evidence_urls.map((url, index) => publicSourceLink(url, `source ${index + 1}`)).join(" · ") : "No source retained"}</p>
    </article>`;
  }).join("") : '<p class="empty-cell">No industry-demand analysis is stored for this run. Rerun with the updated workflow to generate it.</p>';
  const stepHtml = decision.allSteps.length ? decision.allSteps.slice(0, 6).map(step => {
    const basisLabel = step.observed ? "Company-stated / cited step"
      : step.basis === "mixed" ? "Mixed-evidence analyst suggestion"
      : step.basis === "analyst_recommendation" ? "Suggested Altios follow-up"
      : "Analyst-suggested step";
    const context = [
      step.country ? `Market: ${step.country}` : "",
      step.ownerRole ? `Owner: ${step.ownerRole}` : "",
      step.timeframe ? `Timing: ${step.timeframe}` : "",
    ].filter(Boolean).join(" · ");
    return `<article class="next-step-card ${step.observed ? "observed" : "hypothesis"}">
      <div><small>${escapeHtml(basisLabel)}</small><strong>${escapeHtml(step.action)}</strong></div>
      ${context ? `<p>${escapeHtml(context)}</p>` : ""}
      ${step.altiosRole ? `<p><strong>Altios role:</strong> ${escapeHtml(step.altiosRole)}</p>` : ""}
      <p class="contact-sources"><strong>Sources:</strong> ${step.evidenceUrls.length ? step.evidenceUrls.map((url, index) => publicSourceLink(url, `source ${index + 1}`)).join(" · ") : "No direct company-step source; validate before outreach"}</p>
    </article>`;
  }).join("") : '<article class="next-step-card missing"><small>Next-step gap</small><strong>No concrete company action or analyst suggestion is stored.</strong></article>';
  const firstStep = decision.firstStep || {};
  const stepSources = firstStep.evidenceUrls || [];
  const targetMarkets = decision.audit?.targetCountries || [];
  const establishedMarkets = decision.audit?.establishedCountries || [];
  const marketContext = triage.track === "china_to_overseas"
    ? `${targetMarkets.length ? `Target markets: ${escapeHtml(formatList(targetMarkets, targetMarkets.length))}` : "Target market unresolved."}${establishedMarkets.length ? `<br>Existing footprint: ${escapeHtml(formatList(establishedMarkets, establishedMarkets.length))}` : ""}`
    : `Market: China · ${escapeHtml(displayPresence(triage.china_presence))}${hasEntryWhitespace(triage.china_presence) ? " · entry whitespace remains" : " · incremental mandate required"}`;
  const openingSources = decision.supportedAltiosOpening?.sources || decision.hypothesisAltiosOpening?.sources || [];
  const openingSourceHtml = openingSources.length
    ? `<br>${openingSources.map((url, index) => publicSourceLink(url, `opening source ${index + 1}`)).join(" · ")}`
    : "";
  container.innerHTML = `
    <section class="decision-brief-card">
      <div class="decision-brief-heading"><span><small>Business-development decision brief</small><strong>Who to contact and what to discuss next</strong></span><em>Relative to this ${triage.track === "china_to_overseas" ? "outbound" : "inbound"} list</em></div>
      <div class="signal-chips">${decision.signs.length ? decision.signs.map(sign => `<span class="signal-chip ${escapeHtml(sign.tone)}">${escapeHtml(sign.label)}</span>`).join("") : '<span class="signal-chip gap">Needs more evidence</span>'}</div>
      <div class="decision-summary-grid">
        <span><small>${decision.namedContact ? "Primary decision maker" : decision.officialFallback ? "Official fallback route" : "Contact gap"}</small><strong>${escapeHtml(decision.primaryContact?.name || decision.primaryContact?.department || "Not verified")}</strong><p>${escapeHtml(decision.primaryContact?.title || (decision.officialFallback ? "No named decision maker verified" : "Dedicated contact search required"))}${decision.verifiedContact ? " · verified" : decision.namedContact ? " · candidate" : ""}</p></span>
        <span class="${firstStep.observed ? "observed-summary" : firstStep.action ? "hypothesis-summary" : ""}"><small>${firstStep.observed ? "Cited next move" : firstStep.action ? "Suggested next move" : "Expansion clue"}</small><strong>${escapeHtml(decision.nextMove)}</strong><p>${stepSources.length ? stepSources.map((url, index) => publicSourceLink(url, `step source ${index + 1}`)).join(" · ") : firstStep.action ? "Analyst suggestion · validate before outreach." : "No concrete action verified."}</p></span>
        <span class="${decision.supportedAltiosOpening ? "observed-summary" : decision.hypothesisAltiosOpening ? "hypothesis-summary" : ""}"><small>${triage.track === "china_to_overseas" ? "Overseas opportunity / Altios role" : "China opportunity / Altios role"}</small><strong>${escapeHtml(decision.altiosOpening)}</strong><p>${marketContext}${openingSourceHtml}</p></span>
      </div>
      <details class="decision-section" open><summary>Key contacts and public sources</summary><div class="contact-list">${contactHtml}</div></details>
      <details class="decision-section" open><summary>Next steps, ownership, and sources</summary><div class="next-step-list">${stepHtml}</div></details>
      <details class="decision-section"><summary>Likely market demands and suggested approach</summary><div class="demand-list">${demandHtml}</div></details>
    </section>`;
}

function renderCompanyDetail(company) {
  if (state.selectedCompany !== company.id) return;
  $("detailTitle").textContent = company.confirmed_name || company.raw_name;
  $("detailStatus").className = `badge ${company.research_status}`;
  $("detailStatus").textContent = company.research_status;
  const container = $("artifacts");
  container.innerHTML = "";
  renderDecisionBrief(company);
  renderAiAudit(company);
  renderOpportunities(company);
  renderClassificationExplanation(company);
  renderRevenueExplanation(company);
  addArtifact(container, "Exhibition source package", company.source_package_json);
  addArtifact(container, "Raw exhibitor record", company.raw_exhibitor_json);
  addArtifact(container, "Verified identity", company.identity_json);
  addArtifact(container, "Doubao triage and ranking", company.triage_json);
  addArtifact(container, "Provider usage", company.provider_usage, false);
  addArtifact(container, "Incremental research", company.incremental_research, false);
  const supervisorResearch = (company.artifacts || [])
    .filter(item => item.stage === "supervisor_focused_research")
    .map(item => item.payload_json);
  addArtifact(container, "Supervisor focused opportunity research", supervisorResearch, false);
  for (const run of company.agent_runs || []) {
    addArtifact(container, `${run.agent_name} · input`, run.input_json, false);
    addArtifact(container, `${run.agent_name} · output (${run.status})`, run.output_json || {error: run.error}, false);
  }
  if ((company.source_documents || []).length) addArtifact(container, "Stored source documents", company.source_documents, false);
  renderCompanies(state.companies);
  if (hasActiveIncrementalResearch(company)) {
    startIncrementalPolling(company.id);
  } else if (state.incrementalCompanyId === company.id) {
    stopIncrementalPolling();
  }
}

function renderAiAudit(company) {
  const container = $("aiAudit");
  const triage = company.triage_json || {};
  const supervisor = triage.classification_basis?.supervisor_quality || {};
  const supervisorIssues = Array.isArray(supervisor.remaining_issues) ? supervisor.remaining_issues : [];
  const supervisorReruns = Array.isArray(supervisor.reruns) ? supervisor.reruns : [];
  const supervisorHtml = Object.keys(supervisor).length ? `
    <details class="ai-audit-card supervisor-audit" open>
      <summary class="ai-audit-heading">
        <span><small>Kimi workflow supervisor</small><strong>${escapeHtml(String(supervisor.disposition || "reviewed").replaceAll("_", " "))}</strong></span>
        <em>Show opportunity and quality judgment</em>
      </summary>
      <p><strong>Company-specific judgment:</strong> ${escapeHtml(supervisor.reasoning || "Supervisor reasoning was not retained.")}</p>
      ${supervisorReruns.length ? `<div class="audit-signals">${supervisorReruns.map(item => `<span>${escapeHtml(item.tool || "rerun")} · ${escapeHtml(item.reason || "targeted follow-up")}</span>`).join("")}</div>` : ""}
      ${supervisorIssues.length ? `<div class="audit-questions"><strong>What still needs human validation</strong>${supervisorIssues.map(item => `<span>${escapeHtml(item)}</span>`).join("")}</div>` : '<p class="subtle">No remaining issue was recorded in the supervisor audit.</p>'}
    </details>` : "";
  if (triage.track !== "china_to_overseas") {
    container.innerHTML = supervisorHtml;
    return;
  }
  const audit = outboundOpportunityAudit(triage);
  const outbound = triage.outbound_evidence || {};
  const countryEvidenceRows = [
    ...(outbound.strategy_signals || []), ...(outbound.overseas_sales || []),
    ...(outbound.foreign_entities || []), ...(outbound.foreign_activities || []),
    ...(outbound.intervention_needs || []), ...(outbound.next_steps || []),
  ];
  const sourcesForCountries = countries => {
    const keys = new Set(countries.map(country => normalizeOutboundCountryLabel(country).toLowerCase()));
    return uniqueStrings(countryEvidenceRows.flatMap(row => {
      const rowCountries = uniqueStrings([row.country, ...(Array.isArray(row.target_countries) ? row.target_countries : [])])
        .map(normalizeOutboundCountryLabel).filter(Boolean).map(country => country.toLowerCase());
      return rowCountries.some(country => keys.has(country)) ? rowEvidenceUrls(row) : [];
    }));
  };
  const evidenceLabel = audit.targetCountries.length ? "Target-market evidence found"
    : audit.establishedCountries.length ? "Existing overseas footprint found"
    : audit.signals.length ? "Overseas clue needs resolution"
    : "No outbound evidence found";
  const signalHtml = audit.signals.length
    ? `<div class="audit-signals">${audit.signals.map(signal => `<span>${escapeHtml(signal)}</span>`).join("")}</div>`
    : '<p class="empty-cell">No preliminary overseas signal was retained.</p>';
  const countryText = audit.countries.length
    ? formatList(audit.countries, audit.countries.length)
    : "Country/region unresolved — follow-up country research required";
  const countryGroups = [
    ["Next-step / target markets", audit.targetCountries],
    ["Existing footprint / entity context", audit.establishedCountries],
    ["Mentioned in source text · role to verify", audit.unresolvedRoleCountries],
  ].filter(([, values]) => values.length);
  const countryGroupHtml = countryGroups.length
    ? `<div class="audit-country-groups">${countryGroups.map(([label, values]) => {
        const sources = sourcesForCountries(values);
        return `<span><small>${escapeHtml(label)}</small><strong>${escapeHtml(formatList(values, values.length))}</strong>${sources.length ? `<small class="country-source-links">${sources.map((url, index) => publicSourceLink(url, `source ${index + 1}`)).join(" · ")}</small>` : ""}</span>`;
      }).join("")}</div>`
    : "";
  const evidenceTone = audit.targetCountries.length ? "target-evidence"
    : audit.establishedCountries.length ? "footprint-evidence"
    : audit.signals.length ? "evidence-gap"
    : "no-evidence";
  container.innerHTML = supervisorHtml + `
    <details class="ai-audit-card ${evidenceTone}">
      <summary class="ai-audit-heading">
        <span><small>Overseas evidence map</small><strong>${escapeHtml(evidenceLabel)}</strong></span>
        <em>Show countries, signals, and checks</em>
      </summary>
      <p><strong>Countries/regions found:</strong> ${escapeHtml(countryText)}</p>
      ${countryGroupHtml}
      ${signalHtml}
      ${audit.flags.length ? `<div class="audit-flags"><strong>AI consistency checks</strong>${audit.flags.map(flag => `<span>${escapeHtml(flag)}</span>`).join("")}</div>` : ""}
      ${audit.questions.length ? `<div class="audit-questions"><strong>Questions for human validation</strong>${audit.questions.map(question => `<span>${escapeHtml(question)}</span>`).join("")}</div>` : ""}
      <p class="subtle">${escapeHtml(audit.rule)}</p>
    </details>`;
}

async function selectCompany(companyId) {
  if (state.selectedCompany !== companyId) stopIncrementalPolling();
  state.selectedCompany = companyId;
  renderSelectedEvents();
  $("detailStatus").className = "badge running";
  $("detailStatus").textContent = "Loading";
  try {
    const company = await fetchJson(`/api/companies/${companyId}`);
    renderCompanyDetail(company);
    if (window.matchMedia("(max-width: 1080px)").matches) {
      window.requestAnimationFrame(() => {
        $("detailPanel").scrollIntoView({behavior: "smooth", block: "start"});
        $("detailPanel").focus({preventScroll: true});
      });
    }
  } catch (error) {
    $("detailStatus").className = "badge failed";
    $("detailStatus").textContent = "Unavailable";
    $("decisionBrief").innerHTML = `<p class="empty-cell">${escapeHtml(error.message)}</p>`;
  }
}

// UI STAGE 5 — monitor focused additional-info research for one company/product.
function startIncrementalPolling(companyId) {
  if (state.incrementalPoller && state.incrementalCompanyId === companyId) return;
  stopIncrementalPolling();
  state.incrementalCompanyId = companyId;
  const refresh = async () => {
    if (state.selectedCompany !== companyId || state.incrementalRefreshing) return;
    state.incrementalRefreshing = true;
    try {
      const requests = [fetchJson(`/api/companies/${companyId}`)];
      if (state.jobId) {
        requests.push(fetchJson(`/api/jobs/${state.jobId}/events?after=${state.eventSequence}`));
      }
      const [company, eventData] = await Promise.all(requests);
      if (eventData?.events) storeEvents(eventData.events);
      renderCompanyDetail(company);
    } catch (error) {
      $("formMessage").textContent = error.message;
    } finally {
      state.incrementalRefreshing = false;
    }
  };
  state.incrementalPoller = setInterval(refresh, 1000);
  refresh();
}

function renderRevenueExplanation(company) {
  const container = $("revenueExplanation");
  const revenue = (company.triage_json || {}).revenue || {};
  if (!Object.keys(revenue).length) {
    container.innerHTML = "";
    return;
  }
  const info = revenueDisplay(revenue);
  const history = Array.isArray(revenue.historical_values) ? revenue.historical_values : [];
  const historyHtml = history.length
    ? `<div class="revenue-history">${history.map(item => {
        const source = /^https?:\/\//i.test(item.evidence_url || "")
          ? `<a href="${escapeHtml(item.evidence_url)}" target="_blank" rel="noopener noreferrer">source</a>`
          : "no link";
        const historicalValue = formatReportedRevenue(item.value, `${item.currency || ""} ${item.unit || ""}`);
        return `<span><strong>FY${escapeHtml(item.year)}</strong>${escapeHtml(historicalValue)}<small>${escapeHtml(item.scope || revenue.scope || "Scope not stated")} · ${source}</small></span>`;
      }).join("")}</div>`
    : "";
  const sources = (revenue.evidence_urls || []).filter(url => /^https?:\/\//i.test(url));
  container.innerHTML = `
    <details class="revenue-card">
      <summary><span><small>Revenue data and derivation</small><strong>${escapeHtml(info.value)}</strong><b>${escapeHtml(info.kind)} · ${escapeHtml(info.confidence)} confidence${info.year ? ` · ${escapeHtml(info.year)}` : ""}</b></span><em>Show sources and method</em></summary>
      <div class="revenue-card-body">
        <p><strong>What this number means:</strong> ${escapeHtml(info.explanation)}</p>
        <p><strong>Scope:</strong> ${escapeHtml(revenue.scope || (info.isReported ? "Reported company scope; verify the attached source for exact consolidation boundaries." : "No standalone revenue scope has been established."))}</p>
        <p><strong>Verification:</strong> ${escapeHtml(info.isReported ? "The company identity and normalized amount matched an extracted passage from a permitted revenue source." : "The figure is hidden unless the company identity and amount match an extracted cited passage.")}</p>
        ${revenue.source_quote ? `<p><strong>Source passage:</strong> “${escapeHtml(revenue.source_quote)}”</p>` : ""}
        ${revenue.calculation ? `<p><strong>Unit normalization:</strong> ${escapeHtml(revenue.calculation)}</p>` : ""}
        <p><strong>Derivation rule:</strong> ${escapeHtml(revenue.estimation_method || (info.isReported ? "The displayed value is the cited amount normalized into base currency units; no model-generated FX range replaces it." : "No reproducible method is stored, so the raw model-generated estimate is not displayed."))}</p>
        ${historyHtml}
        ${sources.length ? `<p class="revenue-sources"><strong>Revenue evidence (${sources.length}):</strong> ${sources.map(url => {
          let label = url;
          try { label = new URL(url).hostname.replace(/^www\./, ""); } catch (_) {}
          return `<a href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(label)}</a>`;
        }).join("")}</p>` : '<p><strong>Revenue evidence:</strong> No source URL is attached.</p>'}
      </div>
    </details>`;
}

function renderClassificationExplanation(company) {
  const container = $("classificationExplanation");
  const triage = company.triage_json || {};
  if (!triage.track) {
    container.innerHTML = "";
    return;
  }
  {
    const decisionView = decisionSignals(triage);
    const evidenceView = evidenceMetrics(triage);
    const reasoningView = tierReasoning(triage);
    const companyViewName = shortCompanyName(triage.confirmed_name || triage.company_name || company.confirmed_name || company.raw_name);
    const positives = uniqueStrings([
      ...decisionView.signs.filter(sign => sign.key !== "country_gap").map(sign => sign.label),
      ...reasoningView.reasons,
    ]).slice(0, 6);
    const gaps = uniqueStrings([
      ...(triage.evidence_gaps || []),
      ...decisionView.signs.filter(sign => sign.key === "country_gap").map(sign => sign.label),
      ...reasoningView.cautions,
    ]).slice(0, 6);
    container.innerHTML = `
      <details class="classification-card">
        <summary><span><small>Relative review rationale</small><strong>Why ${escapeHtml(companyViewName)} appears where it does in this list</strong></span><em>Show evidence logic</em></summary>
        <div class="classification-card-body">
          <p>There is no visible fixed score or tier. The current list is ordered by decision-maker quality, next-step specificity, market clarity, Altios service fit, and direct evidence compared with the other companies in this same direction.</p>
          <div class="reasoning-summary">
            <section class="supports"><strong>Evidence highlights</strong>${positives.length ? positives.map(item => `<span>${escapeHtml(item)}</span>`).join("") : '<span>No strong decision-facing highlight has been verified.</span>'}</section>
            <section class="cautions"><strong>What still needs validation</strong>${gaps.length ? gaps.map(item => `<span>${escapeHtml(summarizeEvidenceGap(item))}</span>`).join("") : '<span>No material gap is recorded.</span>'}</section>
          </div>
          <p><strong>Evidence coverage:</strong> ${evidenceView.sourceCount} distinct source${evidenceView.sourceCount === 1 ? "" : "s"}; ${evidenceView.officialSourcePresent ? "an official/first-party source is present" : "no official/first-party source is clearly identified"}; ${evidenceView.gaps.length} open gap${evidenceView.gaps.length === 1 ? "" : "s"}.</p>
        </div>
      </details>`;
    return;
  }
  const legacyOutbound = outboundNeedsRerun(triage);
  const components = triage.classification_basis?.components || triage.score_components || {};
  const total = legacyOutbound ? 0 : (triage.classification_basis?.total_score ?? triage.score);
  const storedConfidence = displayConfidence(triage.evidence_confidence);
  const confidenceBasis = triage.confidence_basis || {};
  const reasoning = tierReasoning(triage);
  const confidence = reasoning.evidenceConfidence;
  const companyName = shortCompanyName(triage.confirmed_name || triage.company_name || company.confirmed_name || company.raw_name);
  const country = displayCountry(triage.country || company.country);
  const presence = displayPresence(triage.china_presence);
  const opportunities = Array.isArray(triage.opportunities) ? triage.opportunities : [];
  const opportunityNames = opportunities.map(item => item.product_name || item.name).filter(Boolean);
  const expansionSummary = expansionEvidenceSummary(triage, companyName);
  const confidenceReason = confidenceBasis.rule
    ? `${confidenceBasis.rule} Observed: ${confidenceBasis.source_count} distinct sources, ${confidenceBasis.official_source_present ? "official source present" : "no official source detected"}, and ${confidenceBasis.evidence_gap_count} material gaps.`
    : `${confidence} under the current rule: the visible record contains ${reasoning.evidence.sourceCount} distinct sources and ${reasoning.evidence.gaps.length} material gap${reasoning.evidence.gaps.length === 1 ? "" : "s"}; ${reasoning.evidence.officialSourcePresent ? "at least one first-party or official source is present" : "no first-party source is clearly identified"}.${storedConfidence !== confidence ? ` The legacy run stored a ${storedConfidence.toLowerCase()} label; the page now shows the current-rule result.` : ""}`;
  const trackLabel = triage.track === "foreign_to_china"
    ? `Inbound · company from ${country} evaluated for China`
    : triage.track === "china_to_overseas"
      ? `Outbound · Chinese company evaluated for overseas expansion from China`
      : "Unclassified direction";
  const revenue = triage.revenue || {};
  const revenueInfo = reasoning.revenueInfo;
  const signalCount = uniqueStrings(triage.overseas_expansion_signals || []).length;
  const isOutbound = triage.track === "china_to_overseas";
  const outbound = reasoning.outbound || {};
  const investorCount = (outbound.foreign_investors || []).length;
  const strategyCount = (outbound.strategy_signals || []).length;
  const salesCount = (outbound.overseas_sales || []).length;
  const entityCount = (outbound.foreign_entities || []).length;
  const activityCount = (outbound.foreign_activities || []).length;
  const interventionCount = (outbound.intervention_needs || []).length;
  const nextStepCount = (outbound.next_steps || []).length;
  const namedCountries = uniqueStrings(outbound.named_countries || []);
  const preliminaryAudit = isOutbound ? outboundOpportunityAudit(triage) : null;
  const componentRows = isOutbound ? [
    ["Expansion intent and planning", strategyCount ? `${strategyCount} cited strateg${strategyCount === 1 ? "y" : "ies"}` : preliminaryAudit.signals.length ? `${preliminaryAudit.signals.length} preliminary signal${preliminaryAudit.signals.length === 1 ? "" : "s"} for review` : "No expansion signal found", strategyCount ? `${companyName}: ${(outbound.strategy_signals || []).map(item => `${item.claim}${(item.target_countries || []).length ? ` — ${item.target_countries.join(", ")}` : ""}`).join("; ")}` : preliminaryAudit.signals.length ? formatList(preliminaryAudit.signals, Math.min(3, preliminaryAudit.signals.length)) : `${companyName} has no direct source confirming a current overseas expansion plan.`, components.expansion_intent, 20],
    ["Specific next step", nextStepCount ? `${nextStepCount} country-specific action${nextStepCount === 1 ? "" : "s"}` : "No country-specific action", nextStepCount ? formatList((outbound.next_steps || []).map(item => `${item.action} in ${item.country}`)) : `${companyName} has not publicly tied its next overseas action to a named country.`, components.specific_next_step, 20],
    ["Where Altios can step in", interventionCount ? `${interventionCount} cited serviceable need${interventionCount === 1 ? "" : "s"}` : `${components.altios_intervention_fit || 0} of 20`, interventionCount ? formatList((outbound.intervention_needs || []).map(item => `${item.service}: ${item.need} in ${item.country}${item.trigger ? ` — ${item.trigger}` : ""}`), interventionCount) : reasoning.countryComparison.newTargets.length ? `Altios can help execute entry into ${formatList(reasoning.countryComparison.newTargets, reasoning.countryComparison.newTargets.length)}, which are not among ${companyName}'s established markets.` : reasoning.countryComparison.existingExpansion.length ? `The mandate concerns deeper expansion in ${formatList(reasoning.countryComparison.existingExpansion, reasoning.countryComparison.existingExpansion.length)}; the exact service need requires validation.` : `${companyName} has no clearly differentiated target-country intervention opportunity.`, components.altios_intervention_fit, 20],
    ["Target-market whitespace", reasoning.countryComparison.newTargets.length ? `${reasoning.countryComparison.newTargets.length} new target countr${reasoning.countryComparison.newTargets.length === 1 ? "y" : "ies"}` : reasoning.countryComparison.existingExpansion.length ? "Deeper expansion in an existing market" : "No target-market gap verified", reasoning.countryComparison.newTargets.length ? `${formatList(reasoning.countryComparison.newTargets, reasoning.countryComparison.newTargets.length)} are targeted but not established; current operations in ${formatList(reasoning.countryComparison.established, reasoning.countryComparison.established.length) || "other countries"} do not cancel this whitespace.` : reasoning.countryComparison.existingExpansion.length ? `${formatList(reasoning.countryComparison.existingExpansion, reasoning.countryComparison.existingExpansion.length)} already have operations, so only the incremental mandate counts.` : `No country-level difference between current footprint and future targets was verified for ${companyName}.`, components.target_market_whitespace, 15],
    ["Existing overseas execution", salesCount || entityCount ? `${salesCount} sales route${salesCount === 1 ? "" : "s"} · ${entityCount} foreign entit${entityCount === 1 ? "y" : "ies"}` : "No verified execution", salesCount || entityCount ? `${companyName}'s established-market evidence supports execution credibility but does not by itself determine expansion priority.` : `No cited foreign sale or foreign entity was verified for ${companyName}.`, components.existing_overseas_execution, 10],
    ["Explicit foreign activities", activityCount ? `${activityCount} activit${activityCount === 1 ? "y/operation" : "ies/operations"} found` : "No explicit activity retained", activityCount ? formatList((outbound.foreign_activities || []).map(item => `${item.activity}${item.country ? ` — ${item.country}` : ""}${item.counterparty_or_entity ? ` (${item.counterparty_or_entity})` : ""}`), activityCount) : `No separately cited foreign project, partnership, distribution activity, registration, investment, or market launch was retained for ${companyName}.`, components.explicit_foreign_activity, 5],
    ["Foreign investor openness", investorCount ? `${investorCount} named investor${investorCount === 1 ? "" : "s"}` : displayConfidence(outbound.foreign_investor_openness || "unclear"), investorCount ? formatList((outbound.foreign_investors || []).map(item => `${item.investor_name} — ${item.country}`)) : `No named foreign investor or direct openness signal was verified for ${companyName}.`, components.foreign_investor_openness, 5],
    ["Outbound evidence quality", `${confidence} confidence`, `${companyName}: ${reasoning.sourceSummary}`, components.evidence_quality, 5],
  ] : [
    ["Market fit", opportunities.length ? `${opportunities.length} documented opportunit${opportunities.length === 1 ? "y" : "ies"}` : "Needs product research", `For ${companyName}, the researched opportunity set is ${opportunityNames.length ? formatList(opportunityNames) : "not yet established"}.`, components.market_fit, 30],
    ["Expansion readiness", signalCount ? `${signalCount} recorded signal${signalCount === 1 ? "" : "s"}` : "Signal needs evidence", expansionSummary, components.expansion_signal, 20],
    ["Financial capacity", revenueInfo.kind, `${companyName}: ${revenueInfo.explanation}`, components.revenue_capacity, 15],
    ["China whitespace", hasEntryWhitespace(triage.china_presence) ? "Entry room remains" : "Limited entry whitespace", `${companyName} is recorded as having ${presence.toLowerCase()} in China. ${hasEntryWhitespace(triage.china_presence) ? "This leaves room for a deeper local mandate." : "This reduces the case for a new market-entry mandate."}`, components.china_presence_white_space, 15],
    ["Altios reach", triage.altios_covered ? "Covered market" : "Not covered", `${country} ${triage.altios_covered ? "is inside" : "is outside"} the configured Altios country coverage for this workflow.`, components.altios_coverage, 10],
    ["Evidence quality", `${confidence} confidence`, `${companyName}: ${reasoning.sourceSummary}${reasoning.evidence.gaps[0] ? ` Main recorded gap: ${summarizeEvidenceGap(reasoning.evidence.gaps[0])}` : ""}`, components.evidence_confidence, 10],
  ];
  container.innerHTML = `
    <details class="classification-card">
      <summary><span><small>Priority rationale</small><strong>Tier ${escapeHtml(effectiveTier(triage))} — ${escapeHtml(reasoning.headline)}</strong></span><em>Show full reasoning</em></summary>
      <div class="classification-card-body">
        <p><strong>${escapeHtml(trackLabel)}</strong>${legacyOutbound ? " · This result predates the dedicated outbound algorithm. It is held at Tier C until the company is rerun with country-specific outbound evidence." : (preliminaryAudit && ["priority", "human_review"].includes(preliminaryAudit.status) ? ` · Stored tier uses the structured score; the high-recall AI audit separately surfaces ${preliminaryAudit.signals.length} preliminary signal${preliminaryAudit.signals.length === 1 ? "" : "s"} for human judgment.` : (triage.classification_basis?.override ? ` · ${escapeHtml(triage.classification_basis.override)}` : ""))}</p>
        <div class="reasoning-summary">
          ${reasoning.reasons.length ? `<section class="supports"><strong>Why ${escapeHtml(companyName)} is prioritized</strong>${reasoning.reasons.map(reason => `<span>${escapeHtml(reason)}</span>`).join("")}</section>` : ""}
          ${reasoning.cautions.length ? `<section class="cautions"><strong>What ${escapeHtml(companyName)} still needs to validate</strong>${reasoning.cautions.map(reason => `<span>${escapeHtml(reason)}</span>`).join("")}</section>` : ""}
        </div>
        <div class="classification-components">${componentRows.map(([label, status, reason, points, maximum]) => `
          <span tabindex="0" ${tooltipAttrs(`${label} score audit`, `${points ?? 0} of ${maximum} internal points. The number is retained for auditability; the company-specific written rationale is the decision-facing explanation.`)}>
            <strong>${escapeHtml(label)}</strong>
            <em>${escapeHtml(status)}</em>
            <small>${escapeHtml(reason)}</small>
          </span>
        `).join("")}</div>
        <p><strong>Why ${escapeHtml(confidence.toLowerCase())} confidence for ${escapeHtml(companyName)}:</strong> ${escapeHtml(confidenceReason)}</p>
        <details class="score-audit">
          <summary>Show internal score audit</summary>
          <p>${legacyOutbound ? "The legacy inbound-style score is ignored for this Chinese company. " : ""}Stored-run total: ${escapeHtml(total ?? "—")} internal points. Tier A is 70+, Tier B is 45–69, and Tier C is below 45.${storedConfidence !== confidence ? ` The stored evidence-confidence points predate the current ${escapeHtml(confidence)} display rule.` : ""}</p>
          <div>${componentRows.map(([label, , , points, maximum]) => `<span><strong>${escapeHtml(label)}</strong>${escapeHtml(points ?? 0)} / ${maximum}</span>`).join("")}</div>
        </details>
      </div>
    </details>`;
}

function renderOpportunities(company) {
  const container = $("opportunities");
  const opportunities = company.opportunities || (company.triage_json || {}).opportunities || [];
  if (!opportunities.length) {
    container.innerHTML = '<p class="empty-cell">No detailed product opportunities for this company.</p>';
    return;
  }
  const requests = company.incremental_research || [];
  container.innerHTML = opportunities.slice(0, 3).map(opportunity => {
    const request = requests.find(item => item.product_id === opportunity.product_id);
    const active = request && ["pending", "running"].includes(request.status);
    const completed = Number(request?.completed_search_count || 0);
    const budget = Number(request?.search_budget || 0);
    let requestStatus = "";
    if (active) {
      requestStatus = `<p class="research-request-status running"><span class="status-dot"></span><strong>Real Doubao search in progress</strong> · ${completed} of ${budget} completed</p>`;
    } else if (request?.status === "completed") {
      requestStatus = `<p class="research-request-status completed"><strong>Last request completed</strong> · ${Number(request.result_json?.searches_used || budget)} searches</p>`;
    } else if (request?.status === "failed") {
      requestStatus = `<p class="research-request-status failed"><strong>Last request failed</strong> · ${escapeHtml(request.error || "Unknown error")}</p>`;
    }
    return `
      <article class="opportunity-card">
        <div class="opportunity-heading"><div><span class="eyebrow">Product opportunity</span><h3>${escapeHtml(opportunity.product_name || opportunity.product_id)}</h3></div>${opportunity.confidence ? badge(`${displayConfidence(opportunity.confidence)} confidence`) : ""}</div>
        <p>${escapeHtml(opportunity.market_gap || "Market gap not yet established.")}</p>
        <div class="opportunity-grid"><span><strong>Differentiators</strong>${escapeHtml((opportunity.differentiators || []).join(" · ") || "Unknown")}</span><span><strong>Value-chain fit</strong>${escapeHtml((opportunity.value_chain_fit || []).join(" · ") || "Unknown")}</span></div>
        ${opportunity.outreach_angle ? `<p class="outreach-angle"><strong>Outreach angle</strong>${escapeHtml(opportunity.outreach_angle)}</p>` : ""}
        ${requestStatus}
        <button class="secondary research-more" data-product-id="${escapeHtml(opportunity.product_id)}" ${active ? "disabled" : ""}>${active ? `Searching · ${completed}/${budget}` : "Request additional info"}</button>
      </article>`;
  }).join("");
  container.querySelectorAll(".research-more").forEach(button => button.addEventListener("click", async () => {
    const question = window.prompt("What specific information should be researched?");
    if (!question) return;
    const budgetValue = window.prompt("Search budget (1–3)", "1");
    const searchBudget = Math.max(1, Math.min(3, Number(budgetValue || 1)));
    button.disabled = true;
    button.textContent = "Research queued…";
    try {
      const response = await fetch(`/api/companies/${company.id}/research`, {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({product_id: button.dataset.productId, question, search_budget: searchBudget}),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || "Could not queue research");
      button.textContent = `Searching · 0/${searchBudget}`;
      startIncrementalPolling(company.id);
    } catch (error) {
      button.disabled = false;
      button.textContent = error.message;
    }
  }));
}

function addArtifact(container, title, value, open = false) {
  if (value === null || value === undefined) return;
  const details = document.createElement("details");
  details.className = "artifact";
  details.open = open;
  const summary = document.createElement("summary");
  summary.textContent = title;
  const pre = document.createElement("pre");
  pre.textContent = pretty(value);
  details.append(summary, pre);
  container.appendChild(details);
}

async function fetchJson(url) {
  const response = await fetch(url);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || `Request failed: ${response.status}`);
  return data;
}

refreshJobs().then(() => {
  const option = $("jobSelect").options[0];
  if (option && option.value) {
    state.jobId = option.value;
    startPolling();
  }
});
updateRunState();
renderMethodologyForTrack();
