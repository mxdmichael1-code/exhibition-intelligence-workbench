/*
 * XLSX presentation layer. Input is the SQLite-derived JSON payload assembled
 * by export.py; output is a formatted, editable workbook. This script performs
 * no research and makes no provider calls. Search `WORKBOOK SECTION` below to
 * find individual analyst-facing sheets.
 */

import fs from "node:fs/promises";
import path from "node:path";
import { pathToFileURL } from "node:url";

const [inputPath, outputPath, ...options] = process.argv.slice(2);
if (!inputPath || !outputPath) {
  throw new Error("Usage: workbook_export.mjs input.json output.xlsx [--verify-dir directory]");
}

const verifyIndex = options.indexOf("--verify-dir");
const verifyDir = verifyIndex >= 0 ? options[verifyIndex + 1] : null;
const packageDir = process.env.ARTIFACT_TOOL_PACKAGE;
if (!packageDir) throw new Error("ARTIFACT_TOOL_PACKAGE is required");
const artifactModule = pathToFileURL(path.join(packageDir, "dist", "artifact_tool.mjs")).href;
const { SpreadsheetFile, Workbook } = await import(artifactModule);
const payload = JSON.parse(await fs.readFile(inputPath, "utf8"));

const COLORS = {
  navy: "#173B6C",
  blue: "#1769E0",
  teal: "#148A7A",
  paleBlue: "#EAF2FD",
  paleTeal: "#E4F4F0",
  paleGold: "#FFF3D6",
  paleRed: "#FDE8EA",
  paleGray: "#F5F7FA",
  border: "#D7E0EC",
  text: "#172A46",
  muted: "#62748F",
  white: "#FFFFFF",
};

function asArray(value) {
  return Array.isArray(value) ? value : [];
}

function compact(values) {
  return values.filter(value => value !== null && value !== undefined && String(value).trim());
}

function text(value, limit = 32000) {
  if (value === null || value === undefined) return "";
  const result = typeof value === "string" ? value : JSON.stringify(value, null, 2);
  return result.length > limit ? `${result.slice(0, limit - 20)}\n[truncated]` : result;
}

function list(value) {
  return asArray(value).map(item => typeof item === "string" ? item : text(item, 2000)).filter(Boolean).join("\n• ");
}

function bulletList(value) {
  const result = list(value);
  return result ? `• ${result}` : "";
}

function validUrls(value) {
  return asArray(value).map(item => String(item || "").trim()).filter(item => /^https?:\/\//i.test(item));
}

function unique(values) {
  return [...new Set(values.filter(Boolean))];
}

function colName(number) {
  let value = number;
  let output = "";
  while (value > 0) {
    value -= 1;
    output = String.fromCharCode(65 + (value % 26)) + output;
    value = Math.floor(value / 26);
  }
  return output;
}

function safeName(value) {
  return String(value || "sheet").replace(/[^a-z0-9_-]+/gi, "-").replace(/^-|-$/g, "").toLowerCase();
}

function companyName(company) {
  return company.triage_json?.confirmed_name || company.confirmed_name || company.raw_name || "Unknown company";
}

function directionLabel(track) {
  if (track === "foreign_to_china") return "Inbound";
  if (track === "china_to_overseas") return "Outbound";
  return "Unclassified";
}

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

function confidenceLevel(value) {
  const raw = String(value || "").trim().toLowerCase();
  if (["high", "高", "高置信度"].includes(raw)) return "High";
  if (["medium", "中", "中等", "中高", "较高", "medium-high", "medium high"].includes(raw)) return "Medium";
  return "Low";
}

function displayPresence(value) {
  const raw = String(value || "").trim().toLowerCase();
  const labels = {
    absent: "No established presence", distributor: "Distributor-led presence",
    retailer: "Retailer-led presence", office: "Local office", factory: "Local manufacturing",
    "established operations": "Established operations",
    "established operations with exclusive distributor": "Established operations via an exclusive distributor",
    unclear: "Presence unclear", unknown: "Presence unknown",
  };
  return labels[raw] || (raw ? raw.charAt(0).toUpperCase() + raw.slice(1) : "Presence unknown");
}

function displayExpansionSignal(value) {
  const raw = String(value || "").trim().toLowerCase();
  if (raw === "strong") return "Strong";
  if (["medium", "moderate"].includes(raw)) return "Moderate";
  if (raw === "weak") return "Weak";
  return "None confirmed";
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

function compactAmount(value, currency) {
  const numeric = Number(value);
  if (!Number.isFinite(numeric)) return "No supported public figure";
  let amount = numeric;
  const rawCurrency = String(currency || "");
  if (rawCurrency.includes("亿")) amount *= 1e8;
  else if (/billion/i.test(rawCurrency) || /\bB\b/.test(rawCurrency)) amount *= 1e9;
  else if (/million/i.test(rawCurrency) || /\bM\b/.test(rawCurrency)) amount *= 1e6;
  const code = currencyCode(rawCurrency);
  const formatted = Math.abs(amount) >= 1e9
    ? `${(amount / 1e9).toFixed(2).replace(/\.00$/, "")}B`
    : Math.abs(amount) >= 1e6
      ? `${(amount / 1e6).toFixed(1).replace(/\.0$/, "")}M`
      : amount.toLocaleString("en-US", { maximumFractionDigits: 2 });
  return `${code ? `${code} ` : ""}${formatted}`;
}

function revenueDisplay(revenue) {
  const status = String(revenue?.verification_status || "unverified").toLowerCase();
  if (status === "verified" && revenue?.reported_value !== null && revenue?.reported_value !== undefined && Number.isFinite(Number(revenue.reported_value))) {
    const period = String(revenue.reported_period || "annual").toLowerCase() === "annual" ? "FY" : revenue.reported_period || "period";
    return `${compactAmount(revenue.reported_value, revenue.reported_currency)}${revenue.reported_year ? ` (${period} ${revenue.reported_year})` : ""}`;
  }
  const supportedEstimate = status === "verified_estimate" && asArray(revenue?.historical_values).length >= 3;
  if (supportedEstimate && revenue?.estimated_range_eur && !/^unknown$/i.test(revenue.estimated_range_eur)) {
    return revenue.estimated_range_eur;
  }
  return "No supported public figure";
}

function confidenceExplanation(triage) {
  const basis = triage.confidence_basis || {};
  const sources = Number(basis.distinct_source_count ?? validUrls(triage.evidence_urls).length);
  const gaps = Number(basis.material_gap_count ?? asArray(triage.evidence_gaps).length);
  const official = basis.official_source_present;
  const parts = [`${confidenceLevel(triage.evidence_confidence)} confidence`];
  parts.push(`${sources} distinct company-level citation${sources === 1 ? "" : "s"}`);
  parts.push(`${gaps} recorded evidence gap${gaps === 1 ? "" : "s"}`);
  if (official === true) parts.push("official company source present");
  if (official === false) parts.push("official company source not confirmed");
  return parts.join(" · ");
}

function outboundCountryComparison(outbound) {
  const established = new Map();
  const targets = new Map();
  const add = (map, value) => {
    const country = String(value || "").trim();
    if (country) map.set(country.toLowerCase(), country);
  };
  asArray(outbound.overseas_sales).forEach(item => add(established, item.country));
  asArray(outbound.foreign_entities).forEach(item => {
    if (!/planned|planning|forming|opening|early|new|pilot/i.test(item.maturity || item.status || "")) add(established, item.country);
  });
  asArray(outbound.foreign_activities).forEach(item => {
    if (!/planned|planning|forming|opening|early|new|pilot/i.test(item.status || "")) add(established, item.country);
  });
  asArray(outbound.strategy_signals).forEach(item => asArray(item.target_countries).forEach(country => add(targets, country)));
  asArray(outbound.next_steps).forEach(item => add(targets, item.country));
  asArray(outbound.intervention_needs).forEach(item => add(targets, item.country));
  return {
    established: [...established.values()],
    targets: [...targets.values()],
    newTargets: [...targets].filter(([key]) => !established.has(key)).map(([, value]) => value),
    existingExpansion: [...targets].filter(([key]) => established.has(key)).map(([, value]) => value),
  };
}

function tierSupport(triage) {
  if (triage.track === "china_to_overseas") {
    const outbound = triage.outbound_evidence || triage.classification_basis?.outbound_evidence || {};
    const parts = [];
    const strategies = asArray(outbound.strategy_signals);
    const sales = asArray(outbound.overseas_sales);
    const entities = asArray(outbound.foreign_entities);
    const activities = asArray(outbound.foreign_activities);
    const interventionNeeds = asArray(outbound.intervention_needs);
    const countryComparison = outboundCountryComparison(outbound);
    const investors = asArray(outbound.foreign_investors);
    const nextSteps = asArray(outbound.next_steps);
    if (strategies.length) parts.push(`overseas strategy: ${compact(strategies.map(item => item.claim)).join("; ")}`);
    if (sales.length) parts.push(`foreign sales: ${compact(sales.map(item => `${item.product} in ${item.country}`)).join("; ")}`);
    if (entities.length) parts.push(`foreign entities: ${compact(entities.map(item => `${item.entity_name} in ${item.country}`)).join("; ")}`);
    if (activities.length) parts.push(`${activities.length} explicit foreign activities/operations: ${compact(activities.map(item => `${item.activity}${item.country ? ` in ${item.country}` : ""}${item.counterparty_or_entity ? ` with ${item.counterparty_or_entity}` : ""}`)).join("; ")}`);
    if (interventionNeeds.length) parts.push(`where Altios can step in: ${compact(interventionNeeds.map(item => `${item.service}: ${item.need} in ${item.country}`)).join("; ")}`);
    if (countryComparison.newTargets.length) parts.push(`new target-market whitespace: ${countryComparison.newTargets.join(", ")} (distinct from established markets: ${countryComparison.established.join(", ") || "none verified"})`);
    if (countryComparison.existingExpansion.length) parts.push(`deeper expansion in existing markets: ${countryComparison.existingExpansion.join(", ")}`);
    if (investors.length) parts.push(`foreign investors: ${compact(investors.map(item => `${item.investor_name} (${item.country})`)).join("; ")}`);
    if (nextSteps.length) parts.push(`next step: ${compact(nextSteps.map(item => `${item.action} in ${item.country}`)).join("; ")}`);
    return parts.length ? parts.join("; ") : "No concrete outbound execution signal was recorded.";
  }
  const opportunities = asArray(triage.opportunities);
  const opportunityNames = compact(opportunities.map(item => item.product_name));
  const parts = [];
  if (opportunityNames.length) parts.push(`${opportunityNames.length} documented product opportunities: ${opportunityNames.join(", ")}`);
  if (["strong", "medium", "weak"].includes(String(triage.china_expansion_signal || "").toLowerCase())) {
    parts.push(`${triage.china_expansion_signal} China expansion signal`);
  }
  if (!triage.revenue?.no_public_revenue) parts.push(`public revenue evidence: ${revenueDisplay(triage.revenue)}`);
  if (triage.altios_covered) parts.push("confirmed country is within Altios coverage");
  if (triage.evidence_confidence) parts.push(`${confidenceLevel(triage.evidence_confidence)} overall evidence confidence`);
  return parts.length ? parts.join("; ") : "No strong supporting signal was recorded.";
}

function tierLimits(triage) {
  if (triage.track === "china_to_overseas") {
    const outbound = triage.outbound_evidence || triage.classification_basis?.outbound_evidence || {};
    const parts = [];
    if (!asArray(outbound.strategy_signals).length) parts.push("no cited overseas strategy");
    if (!asArray(outbound.overseas_sales).length) parts.push("no verified product-country foreign sale");
    if (!asArray(outbound.foreign_entities).length) parts.push("no named foreign legal entity or office");
    if (!asArray(outbound.next_steps).length) parts.push("no cited country-specific next step");
    if (!asArray(outbound.foreign_investors).length) parts.push("no named foreign investor or openness evidence");
    if ((asArray(outbound.strategy_signals).length || asArray(outbound.next_steps).length) && !asArray(outbound.intervention_needs).length) parts.push("exact Altios intervention need still requires validation");
    if (confidenceLevel(triage.evidence_confidence) === "Low") parts.push("low evidence confidence");
    const matureEntities = asArray(outbound.foreign_entities).filter(item => /stable|established|mature|longstanding|long-standing/i.test(item.maturity || item.status || ""));
    if (matureEntities.length && !asArray(outbound.next_steps).length) parts.push(`${matureEntities.length} stable or mature foreign operations without a new expansion mandate`);
    return parts.length ? parts.join("; ") : "No material outbound-readiness limitation was recorded.";
  }
  const parts = [];
  const presence = String(triage.china_presence || "unclear").toLowerCase();
  if (!["absent", "none"].includes(presence)) parts.push(`China presence is ${presence}, reducing available whitespace`);
  if (triage.revenue?.no_public_revenue) parts.push("no supported public company revenue figure");
  if (confidenceLevel(triage.evidence_confidence) === "Low") parts.push("low evidence confidence");
  if (!validUrls(triage.evidence_urls).length) parts.push("no company-level citation URL");
  if (asArray(triage.evidence_gaps).length) parts.push(`${triage.evidence_gaps.length} recorded evidence gaps`);
  return parts.length ? parts.join("; ") : "No material limiting signal was recorded.";
}

function marketFitRationale(triage) {
  const opportunities = asArray(triage.opportunities);
  if (!opportunities.length) return "No documented product opportunity yet.";
  return opportunities.map(item => {
    const completeness = compact([item.market_gap, asArray(item.differentiators).length ? "differentiators" : "", asArray(item.value_chain_fit).length ? "value-chain fit" : ""]);
    const citations = validUrls(item.evidence_urls).length;
    return `${item.product_name || item.product_id}: ${completeness.length ? completeness.join(" + ") : "partial description"}; ${citations} citation${citations === 1 ? "" : "s"}; ${confidenceLevel(item.confidence)} confidence`;
  }).join("\n");
}

function expansionRationale(triage) {
  if (triage.track === "china_to_overseas") {
    const outbound = triage.outbound_evidence || triage.classification_basis?.outbound_evidence || {};
    const lines = [];
    const countryComparison = outboundCountryComparison(outbound);
    if (countryComparison.established.length) lines.push(`Established/current foreign markets: ${countryComparison.established.join(", ")}`);
    if (countryComparison.newTargets.length) lines.push(`New target markets: ${countryComparison.newTargets.join(", ")} — these remain whitespace despite operations elsewhere`);
    if (countryComparison.existingExpansion.length) lines.push(`Deeper-expansion markets already entered: ${countryComparison.existingExpansion.join(", ")}`);
    asArray(outbound.strategy_signals).forEach(item => lines.push(`Strategy: ${item.claim}${asArray(item.target_countries).length ? ` — ${item.target_countries.join(", ")}` : ""}`));
    asArray(outbound.overseas_sales).forEach(item => lines.push(`Sale: ${item.product} — ${item.country}${item.channel ? ` via ${item.channel}` : ""}`));
    asArray(outbound.foreign_entities).forEach(item => lines.push(`Entity: ${item.entity_name} — ${item.entity_type || "entity"}, ${item.country}`));
    asArray(outbound.foreign_activities).forEach(item => lines.push(`Activity/operation: ${item.activity} — ${item.activity_type || "foreign activity"}${item.country ? `, ${item.country}` : ""}${item.counterparty_or_entity ? `, ${item.counterparty_or_entity}` : ""}`));
    asArray(outbound.intervention_needs).forEach(item => lines.push(`Altios intervention: ${item.service} — ${item.need}, ${item.country}${item.trigger ? `; trigger: ${item.trigger}` : ""}`));
    asArray(outbound.next_steps).forEach(item => lines.push(`Next step: ${item.action} — ${item.country}${item.timeframe ? `, ${item.timeframe}` : ""}`));
    return lines.length ? lines.join("\n") : "No cited outbound strategy, execution, or next step.";
  }
  const signals = asArray(triage.overseas_expansion_signals);
  const summary = `${displayExpansionSignal(triage.china_expansion_signal)} China expansion signal; China presence: ${displayPresence(triage.china_presence)}`;
  return signals.length ? `${summary}\n${bulletList(signals)}` : summary;
}

function contactCandidates(triage) {
  return asArray(triage.key_contacts).filter(
    contact => String(contact?.verification_status || "").toLowerCase() !== "rejected",
  );
}

function primaryContact(triage) {
  const contacts = contactCandidates(triage);
  const verified = contact => ["verified", "corroborated"].includes(String(contact?.verification_status || "").toLowerCase());
  return contacts.find(contact => verified(contact) && contact.priority === "primary")
    || contacts.find(contact => verified(contact))
    || contacts.find(contact => contact.priority === "primary")
    || contacts[0]
    || {};
}

function contactSourceUrls(contact) {
  return unique([
    ...validUrls(contact?.evidence_urls),
    ...validUrls([contact?.evidence_url, contact?.contact_page, contact?.official_contact_page, contact?.linkedin_url]),
  ]);
}

function contactChannels(contact) {
  return compact([
    contact?.public_email ? `Email: ${contact.public_email}` : "",
    contact?.public_phone ? `Phone: ${contact.public_phone}` : "",
    (contact?.contact_page || contact?.official_contact_page) ? `Official contact page: ${contact.contact_page || contact.official_contact_page}` : "",
    contact?.linkedin_url ? `LinkedIn: ${contact.linkedin_url}` : "",
  ]).join("\n");
}

function itemSourceUrls(item) {
  return unique(validUrls([...(asArray(item?.evidence_urls)), item?.evidence_url, item?.source_url, item?.url]));
}

function likelyNextMove(triage) {
  const outbound = triage.outbound_evidence || triage.classification_basis?.outbound_evidence || {};
  const observed = asArray(outbound.next_steps);
  const citedObserved = observed.filter(step => itemSourceUrls(step).length);
  const observedSteps = citedObserved.length ? citedObserved : observed;
  if (observedSteps.length) {
    return observedSteps.slice(0, 3).map(step => compact([
      step.action,
      step.country ? `Market: ${step.country}` : "",
      step.timeframe ? `Timing: ${step.timeframe}` : "",
    ]).join(" — ")).join("\n");
  }
  const steps = asArray(triage.recommended_next_steps);
  if (steps.length) {
    return steps.slice(0, 3).map(step => compact([
      step.basis === "company_evidence" ? step.action : `Analyst suggestion: ${step.action || "Follow up"}`,
      step.country ? `Market: ${step.country}` : "",
      step.timeframe ? `Timing: ${step.timeframe}` : "",
    ]).join(" — ")).join("\n");
  }
  const outreachAngles = compact(asArray(triage.opportunities).map(item => item.outreach_angle));
  return outreachAngles.slice(0, 3).map(angle => `Analyst suggestion: ${angle}`).join("\n");
}

function likelyDemand(triage) {
  const demands = asArray(triage.overseas_demand_analysis);
  return demands.slice(0, 3).map(demand => compact([
    `${demandBasisLabel(demand.basis)}: ${demand.need}`,
    demand.target_countries?.length ? `Markets: ${demand.target_countries.join(", ")}` : "",
    demand.why_now,
  ]).join(" — ")).join("\n");
}

function demandBasisLabel(value) {
  const raw = String(value || "").toLowerCase();
  if (raw === "company_evidence") return "Observed company evidence";
  if (raw === "mixed") return "Mixed evidence and industry inference";
  if (raw === "industry_inference") return "Industry hypothesis for human review";
  if (raw === "analyst_recommendation") return "Analyst recommendation for human review";
  return raw ? raw.replace(/_/g, " ") : "Not specified";
}

function demandBasisSummary(triage) {
  return unique(asArray(triage.overseas_demand_analysis).map(item => demandBasisLabel(item.basis))).join("\n");
}

function altiosOpening(triage) {
  const steps = asArray(triage.recommended_next_steps);
  const demands = asArray(triage.overseas_demand_analysis);
  const outbound = triage.outbound_evidence || triage.classification_basis?.outbound_evidence || {};
  const interventions = asArray(outbound.intervention_needs);
  const openings = [
    ...steps.map(step => compact([
      step.basis === "company_evidence" ? step.altios_role : `Hypothesis: ${step.altios_role || "Altios follow-up"}`,
      step.country,
      step.action,
    ]).join(" — ")),
    ...demands.map(demand => compact([
      demand.basis === "company_evidence" ? demand.altios_service : `Hypothesis: ${demand.altios_service || "Altios service fit"}`,
      asArray(demand.target_countries).join(", "),
      demand.need,
    ]).join(" — ")),
    ...interventions.map(item => compact([item.service, item.country, item.need]).join(" — ")),
  ];
  if (triage.track === "foreign_to_china") {
    asArray(triage.opportunities).forEach(opportunity => {
      if (opportunity.outreach_angle) openings.push(opportunity.outreach_angle);
      else if (asArray(opportunity.value_chain_fit).length) openings.push(`${opportunity.product_name || "Product"}: ${opportunity.value_chain_fit.join(", ")}`);
    });
  }
  return unique(compact(openings)).slice(0, 4).join("\n");
}

function hasSupportedNextMove(triage) {
  const outbound = triage.outbound_evidence || triage.classification_basis?.outbound_evidence || {};
  if (asArray(outbound.next_steps).some(step => step.action && itemSourceUrls(step).length)) return true;
  return asArray(triage.recommended_next_steps).some(
    step => step.action && step.basis === "company_evidence" && itemSourceUrls(step).length,
  );
}

function hasSupportedAltiosOpening(triage) {
  const outbound = triage.outbound_evidence || triage.classification_basis?.outbound_evidence || {};
  if (asArray(outbound.intervention_needs).some(item => item.service && itemSourceUrls(item).length)) return true;
  if (asArray(triage.recommended_next_steps).some(
    step => step.altios_role && step.basis === "company_evidence" && itemSourceUrls(step).length,
  )) return true;
  if (asArray(triage.overseas_demand_analysis).some(
    demand => demand.altios_service && demand.basis === "company_evidence" && itemSourceUrls(demand).length,
  )) return true;
  return triage.track === "foreign_to_china" && asArray(triage.opportunities).some(
    opportunity => (opportunity.outreach_angle || asArray(opportunity.value_chain_fit).length) && itemSourceUrls(opportunity).length,
  );
}

function citedOutboundCountryComparison(outbound) {
  const cited = {};
  ["overseas_sales", "foreign_entities", "foreign_activities", "strategy_signals", "next_steps", "intervention_needs"].forEach(key => {
    cited[key] = asArray(outbound?.[key]).filter(item => itemSourceUrls(item).length);
  });
  return outboundCountryComparison(cited);
}

function evidenceHighlights(triage) {
  const signs = [];
  if (hasSupportedNextMove(triage)) signs.push("Cited next move found");
  if (hasSupportedAltiosOpening(triage)) signs.push("Supported Altios opening");
  const outbound = triage.outbound_evidence || triage.classification_basis?.outbound_evidence || {};
  const comparison = citedOutboundCountryComparison(outbound);
  if (comparison.newTargets.length) signs.push(`New target market: ${comparison.newTargets.join(", ")}`);
  if (comparison.established.length) signs.push(`Existing foreign footprint: ${comparison.established.join(", ")}`);
  if (triage.track === "foreign_to_china") {
    if (["strong", "medium", "moderate"].includes(String(triage.china_expansion_signal || "").toLowerCase())) signs.push("China expansion signal");
    if (["absent", "none", "distributor", "retailer", "unclear", "unknown"].includes(String(triage.china_presence || "").toLowerCase())) signs.push("China market-entry whitespace");
    if (asArray(triage.opportunities).some(item => itemSourceUrls(item).length)) signs.push("Cited product-market evidence");
  }
  if (asArray(triage.overseas_demand_analysis).some(
    item => item.basis === "company_evidence" && itemSourceUrls(item).length,
  )) signs.push("Cited company demand");
  return signs.length ? bulletList(signs.slice(0, 4)) : "No cited expansion signal yet";
}

function relativeDecisionKey(triage) {
  const outbound = triage.outbound_evidence || triage.classification_basis?.outbound_evidence || {};
  const citedRows = (key, required = []) => asArray(outbound[key]).filter(
    item => required.every(field => Array.isArray(item?.[field]) ? item[field].length : String(item?.[field] || "").trim())
      && itemSourceUrls(item).length,
  );
  const contacts = contactCandidates(triage);
  const verifiedContacts = contacts.filter(contact => (
    ["verified", "corroborated"].includes(String(contact.verification_status || "").toLowerCase())
    && String(contact.name || "").trim()
    && String(contact.title || contact.department || "").trim()
    && contactSourceUrls(contact).length
  ));
  const primaryContacts = contacts.filter(contact => contact.priority === "primary" && String(contact.name || "").trim());
  const citedDemands = asArray(triage.overseas_demand_analysis).filter(
    item => ["company_evidence", "mixed"].includes(item.basis) && itemSourceUrls(item).length,
  );
  let expansionLevel = 0;
  let serviceable = 0;
  let actionCount = 0;
  let supportingCount = 0;
  if (triage.track === "china_to_overseas") {
    const steps = citedRows("next_steps", ["action", "country"]);
    const interventions = citedRows("intervention_needs", ["need", "country", "service"]);
    const strategies = citedRows("strategy_signals", ["claim", "target_countries"]);
    const activities = citedRows("foreign_activities", ["activity", "activity_type", "country"]);
    expansionLevel = steps.length || interventions.length ? 3 : strategies.length || citedDemands.length ? 2 : activities.length ? 1 : 0;
    serviceable = Number(Boolean(interventions.length || citedDemands.length));
    actionCount = steps.length + interventions.length;
    supportingCount = strategies.length + citedDemands.length + activities.length;
  } else if (triage.track === "foreign_to_china") {
    const opportunities = asArray(triage.opportunities).filter(item => itemSourceUrls(item).length);
    const observedSteps = asArray(triage.recommended_next_steps).filter(
      item => item.basis === "company_evidence" && itemSourceUrls(item).length,
    );
    const signal = String(triage.china_expansion_signal || "none").trim().toLowerCase();
    expansionLevel = signal === "strong" || observedSteps.length ? 3
      : ["medium", "moderate", "weak"].includes(signal) || citedDemands.length ? 2
        : opportunities.length ? 1 : 0;
    serviceable = Number(Boolean(opportunities.length || citedDemands.length || observedSteps.length));
    actionCount = observedSteps.length + citedDemands.length;
    supportingCount = opportunities.length;
  }
  return [
    expansionLevel, serviceable, actionCount, supportingCount,
    verifiedContacts.length, primaryContacts.length, validUrls(triage.evidence_urls).length,
  ];
}

function compareRelativeKeys(left, right) {
  const size = Math.max(left.length, right.length);
  for (let index = 0; index < size; index += 1) {
    const difference = Number(right[index] || 0) - Number(left[index] || 0);
    if (difference) return difference;
  }
  return 0;
}

function shortText(value, limit = 260) {
  const result = String(value || "").trim();
  return result.length > limit ? `${result.slice(0, limit - 1).trimEnd()}…` : result;
}

function evidenceSummary(triage) {
  const sources = Number(triage.confidence_basis?.distinct_source_count ?? validUrls(triage.evidence_urls).length);
  const gaps = Number(triage.confidence_basis?.material_gap_count ?? asArray(triage.evidence_gaps).length);
  return `${confidenceLevel(triage.evidence_confidence)} · ${sources} citation${sources === 1 ? "" : "s"} · ${gaps} gap${gaps === 1 ? "" : "s"}`;
}

function addTitle(sheet, title, subtitle, lastColumn) {
  sheet.showGridLines = false;
  sheet.getRange(`A1:${lastColumn}1`).merge();
  sheet.getRange("A1").values = [[title]];
  sheet.getRange("A1").format = {
    fill: COLORS.navy,
    font: { bold: true, color: COLORS.white, size: 18 },
    verticalAlignment: "center",
  };
  sheet.getRange("A1").format.rowHeight = 34;
  sheet.getRange(`A2:${lastColumn}2`).merge();
  sheet.getRange("A2").values = [[subtitle]];
  sheet.getRange("A2").format = {
    fill: COLORS.paleBlue,
    font: { color: COLORS.muted, italic: true },
    wrapText: true,
  };
  sheet.getRange("A2").format.rowHeight = 30;
}

function addTable(sheet, headers, rows, name, widths, startRow = 4) {
  const endColumn = colName(headers.length);
  const data = [headers, ...rows];
  const endRow = startRow + data.length - 1;
  const range = sheet.getRange(`A${startRow}:${endColumn}${endRow}`);
  range.values = data;
  range.format = {
    font: { color: COLORS.text, size: 10 },
    verticalAlignment: "top",
    wrapText: true,
    borders: { insideHorizontal: { style: "thin", color: COLORS.border } },
  };
  const header = sheet.getRange(`A${startRow}:${endColumn}${startRow}`);
  header.format = {
    fill: COLORS.blue,
    font: { bold: true, color: COLORS.white, size: 10 },
    verticalAlignment: "center",
    wrapText: true,
  };
  header.format.rowHeight = 32;
  if (rows.length) {
    const table = sheet.tables.add(`A${startRow}:${endColumn}${endRow}`, true, name);
    table.style = "TableStyleMedium2";
    table.showFilterButton = true;
    table.showBandedRows = true;
  }
  widths.forEach((width, index) => {
    sheet.getRange(`${colName(index + 1)}${startRow}:${colName(index + 1)}${Math.max(endRow, startRow + 1)}`).format.columnWidth = width;
  });
  if (rows.length) sheet.getRange(`A${startRow + 1}:${endColumn}${endRow}`).format.rowHeight = 54;
  sheet.freezePanes.freezeRows(startRow);
  sheet.freezePanes.freezeColumns(1);
  return { endRow, endColumn };
}

const workbook = Workbook.create();
const job = payload.job || {};
const exhibitions = asArray(payload.exhibitions);
const directionOrder = { china_to_overseas: 0, foreign_to_china: 1, unknown: 2 };
const companies = [...asArray(payload.companies)].sort((left, right) => {
  const leftTriage = {
    ...(left.triage_json || {}),
    opportunities: asArray(left.opportunities).length ? left.opportunities : asArray(left.triage_json?.opportunities),
  };
  const rightTriage = {
    ...(right.triage_json || {}),
    opportunities: asArray(right.opportunities).length ? right.opportunities : asArray(right.triage_json?.opportunities),
  };
  const directionDifference = (directionOrder[leftTriage.track] ?? 2) - (directionOrder[rightTriage.track] ?? 2);
  if (directionDifference) return directionDifference;
  const evidenceDifference = compareRelativeKeys(relativeDecisionKey(leftTriage), relativeDecisionKey(rightTriage));
  if (evidenceDifference) return evidenceDifference;
  return companyName(left).localeCompare(companyName(right));
});
const primaryExhibition = exhibitions[0] || {};

// WORKBOOK SECTION 1 — run-level status, scope, and provider totals.
const summary = workbook.worksheets.add("Run Summary");
addTitle(summary, "Research export", "Editable decision tables with the saved reasoning and source URLs from the selected completed run.", "H");
summary.getRange("A4:B10").values = [
  ["Run", job.id || ""],
  ["Status", job.status || ""],
  ["Mode", job.mode || ""],
  ["Exhibition", primaryExhibition.name || "Multiple exhibitions"],
  ["Year", primaryExhibition.year || ""],
  ["Industry", primaryExhibition.industry || ""],
  ["Exported (UTC)", payload.exported_at || ""],
];
summary.getRange("A4:A10").format = { fill: COLORS.paleGray, font: { bold: true, color: COLORS.text } };
summary.getRange("A4:B10").format.borders = { preset: "outside", style: "thin", color: COLORS.border };
summary.getRange("A4:A10").format.columnWidth = 22;
summary.getRange("B4:B10").format.columnWidth = 44;
summary.getRange("B10").format.numberFormat = "yyyy-mm-dd hh:mm";
summary.getRange("D4:E8").values = [
  ["Live summary", "Count"],
  ["Companies", null],
  ["Completed", null],
  ["Inbound", null],
  ["Outbound", null],
];
const companyMaxRow = Math.max(companies.length + 4, 1004);
summary.getRange("E5:E8").formulas = [
  [`=COUNTA(Companies!A5:A${companyMaxRow})`],
  [`=COUNTIF(Companies!I5:I${companyMaxRow},\"completed\")`],
  [`=COUNTIF(Companies!B5:B${companyMaxRow},\"Inbound\")`],
  [`=COUNTIF(Companies!B5:B${companyMaxRow},\"Outbound\")`],
];
summary.getRange("D4:E4").format = { fill: COLORS.teal, font: { bold: true, color: COLORS.white } };
summary.getRange("D4:E8").format.borders = { preset: "outside", style: "thin", color: COLORS.border };
summary.getRange("D4:D8").format.columnWidth = 22;
summary.getRange("E4:E8").format.columnWidth = 14;
summary.getRange("D11:E15").values = [
  ["Decision coverage", "Companies"],
  ["Cited expansion sign", null],
  ["Named contact", null],
  ["Cited next move", null],
  ["Supported Altios opening", null],
];
const decisionCoverage = companies.reduce((counts, company) => {
  const stored = company.triage_json || {};
  const triage = {
    ...stored,
    opportunities: asArray(company.opportunities).length ? company.opportunities : asArray(stored.opportunities),
  };
  if (evidenceHighlights(triage) !== "No cited expansion signal yet") counts.expansion += 1;
  if (String(primaryContact(triage).name || "").trim()) counts.contact += 1;
  if (hasSupportedNextMove(triage)) counts.nextMove += 1;
  if (hasSupportedAltiosOpening(triage)) counts.altios += 1;
  return counts;
}, { expansion: 0, contact: 0, nextMove: 0, altios: 0 });
summary.getRange("E12:E15").values = [
  [decisionCoverage.expansion],
  [decisionCoverage.contact],
  [decisionCoverage.nextMove],
  [decisionCoverage.altios],
];
summary.getRange("D11:E11").format = { fill: COLORS.blue, font: { bold: true, color: COLORS.white } };
summary.getRange("D11:E15").format.borders = { preset: "outside", style: "thin", color: COLORS.border };
const decisionChart = summary.charts.add("bar", summary.getRange("D11:E15"));
decisionChart.title = "Decision coverage across researched companies";
decisionChart.hasLegend = false;
decisionChart.xAxis = { axisType: "textAxis" };
decisionChart.yAxis = { numberFormatCode: "0" };
decisionChart.setPosition("A16", "H31");
summary.getRange("A33:H36").merge();
summary.getRange("A33").values = [["How to use this workbook\nStart with Companies for the short decision view, then inspect Contacts, Next Steps, and Market Demands. Opportunities and Expansion Evidence hold supporting detail; Citations opens the source trail. Company rows are ordered by evidence-backed expansion usefulness within each direction, while hypotheses stay visibly separate from company evidence. Raw Audit Trail is retained only for deep review."]];
summary.getRange("A33").format = { fill: COLORS.paleTeal, font: { color: COLORS.text }, wrapText: true, verticalAlignment: "top" };
summary.getRange("A33").format.rowHeight = 74;
summary.freezePanes.freezeRows(2);

const companyRows = companies.map(company => {
  const triage = company.triage_json || {};
  const outbound = triage.outbound_evidence || triage.classification_basis?.outbound_evidence || {};
  const countryComparison = outboundCountryComparison(outbound);
  const opportunities = asArray(company.opportunities).length ? company.opportunities : asArray(triage.opportunities);
  const contact = primaryContact(triage);
  const contactStatus = String(contact.verification_status || "").replace(/_/g, " ").replace(/\b\w/g, letter => letter.toUpperCase());
  const targetMarkets = triage.track === "foreign_to_china"
    ? "China"
    : unique([...countryComparison.newTargets, ...countryComparison.existingExpansion]).join(", ");
  const contactLine = contact.name
    ? compact([contact.name, contact.title || contact.department, contactStatus]).join(" — ")
    : "Not found";
  const nextMove = String(likelyNextMove({ ...triage, opportunities }) || "").split("\n")[0];
  const opening = String(altiosOpening({ ...triage, opportunities }) || "").split("\n")[0];
  const supportedOpening = hasSupportedAltiosOpening({ ...triage, opportunities });
  const cleanOpening = opening.replace(/^Hypothesis:\s*/i, "");
  const marketOpening = compact([
    targetMarkets ? `Market: ${targetMarkets}` : "Market requires validation",
    opening
      ? `${supportedOpening ? "Altios" : "Hypothesis"}: ${cleanOpening}`
      : "No supported Altios opening yet",
  ]).join("\n");
  return [
    companyName(company),
    directionLabel(triage.track),
    displayCountry(triage.country || company.country),
    evidenceHighlights({ ...triage, opportunities }),
    shortText(contactLine, 180),
    shortText(nextMove || "No cited next move yet", 180),
    shortText(marketOpening, 220),
    evidenceSummary(triage),
    company.research_status || "",
  ];
});
// WORKBOOK SECTION 2 — compact relative decision view, matching the webpage.
const companiesSheet = workbook.worksheets.add("Companies");
addTitle(companiesSheet, "Company research", "Start here. Use the Direction filter; rows are ordered by evidence-backed expansion usefulness within each direction. Full detail stays in the focused tabs.", "I");
const companiesRange = addTable(companiesSheet, [
  "Company", "Direction", "Country", "Cited expansion signs", "Primary contact", "Next move / hypothesis",
  "Altios opening / hypothesis", "Evidence quality", "Research status",
], companyRows, "CompaniesTable", [27, 13, 15, 35, 31, 42, 45, 22, 16]);
if (companiesRange.endRow >= 5) {
  companiesSheet.getRange(`B5:B${companiesRange.endRow}`).dataValidation = { rule: { type: "list", values: ["Inbound", "Outbound", "Unclassified"] } };
  companiesSheet.getRange(`I5:I${companiesRange.endRow}`).dataValidation = { rule: { type: "list", values: ["pending", "running", "completed", "failed", "not researched"] } };
  const companyContactRange = companiesSheet.getRange(`E5:E${companiesRange.endRow}`);
  companyContactRange.conditionalFormats.add("containsText", { text: "Verified", format: { fill: COLORS.paleTeal, font: { color: COLORS.teal, bold: true } } });
  companyContactRange.conditionalFormats.add("containsText", { text: "Candidate", format: { fill: COLORS.paleGold, font: { color: "#9A5A00" } } });
  companyContactRange.conditionalFormats.add("containsText", { text: "Rejected", format: { fill: COLORS.paleRed, font: { color: "#B52F3A" } } });
}

// Create the decision sheets before the detailed evidence tabs so the workbook opens in the same order as the web workflow.
// WORKBOOK SECTION 3 — actionable contacts, next moves, demands, opportunities.
const contactsSheet = workbook.worksheets.add("Contacts");
const nextStepsSheet = workbook.worksheets.add("Next Steps");
const demandsSheet = workbook.worksheets.add("Market Demands");

const opportunityRows = [];
for (const company of companies) {
  const triage = company.triage_json || {};
  const opportunities = asArray(company.opportunities).length ? company.opportunities : asArray(triage.opportunities);
  opportunities.forEach(opportunity => opportunityRows.push([
    companyName(company),
    directionLabel(triage.track),
    opportunity.product_id || "",
    opportunity.product_name || "",
    opportunity.market_gap || "",
    bulletList(opportunity.differentiators),
    bulletList(opportunity.value_chain_fit),
    confidenceLevel(opportunity.confidence),
    opportunity.outreach_angle || "",
    bulletList(opportunity.evidence_gaps),
    validUrls(opportunity.evidence_urls).join("\n"),
  ]));
}
const opportunitiesSheet = workbook.worksheets.add("Opportunities");
addTitle(opportunitiesSheet, "Product opportunities", "One editable row per researched product opportunity, with the company-specific reasoning fields and direct citation URLs side by side.", "K");
const opportunitiesRange = addTable(opportunitiesSheet, [
  "Company", "Direction", "Product ID", "Product opportunity", "Market gap", "Differentiators",
  "Value-chain fit", "Confidence", "Recommended outreach angle", "Evidence gaps", "Citation URLs",
], opportunityRows, "OpportunitiesTable", [24, 13, 14, 24, 44, 36, 36, 14, 48, 40, 42]);
if (opportunitiesRange.endRow >= 5) opportunitiesSheet.getRange(`H5:H${opportunitiesRange.endRow}`).dataValidation = { rule: { type: "list", values: ["High", "Medium", "Low"] } };

const expansionRows = companies.map(company => {
  const triage = company.triage_json || {};
  const outbound = triage.outbound_evidence || triage.classification_basis?.outbound_evidence || {};
  const comparison = outboundCountryComparison(outbound);
  const opportunities = asArray(company.opportunities).length ? company.opportunities : asArray(triage.opportunities);
  return [
    companyName(company),
    company.raw_name || "",
    company.exhibition_name || primaryExhibition.name || "",
    company.exhibition_year || primaryExhibition.year || "",
    company.industry || primaryExhibition.industry || "",
    directionLabel(triage.track),
    confidenceExplanation(triage),
    triage.revenue?.estimation_method || (triage.revenue?.no_public_revenue ? "No supported public figure" : "Reported figure"),
    confidenceLevel(triage.revenue?.confidence),
    displayExpansionSignal(triage.china_expansion_signal),
    bulletList(asArray(triage.products).map(item => `${item.name}${item.category ? ` (${item.category})` : ""}`)),
    bulletList(opportunities.map(item => `${item.product_name}: ${item.market_gap || "No market-gap statement"}`)),
    bulletList(asArray(outbound.foreign_investors).map(item => `${item.investor_name} — ${item.country}${item.status ? ` (${item.status})` : ""}`)),
    bulletList(asArray(outbound.overseas_sales).map(item => `${item.product} — ${item.country}${item.channel ? ` via ${item.channel}` : ""}`)),
    bulletList(asArray(outbound.foreign_entities).map(item => `${item.entity_name} — ${item.entity_type || "entity"}, ${item.country}`)),
    bulletList(asArray(outbound.next_steps).map(item => `${item.action} — ${item.country}${item.timeframe ? ` (${item.timeframe})` : ""}`)),
    bulletList(asArray(outbound.foreign_activities).map(item => `${item.activity} — ${item.activity_type || "foreign activity"}${item.country ? `, ${item.country}` : ""}${item.counterparty_or_entity ? `, ${item.counterparty_or_entity}` : ""}`)),
    bulletList(asArray(outbound.intervention_needs).map(item => `${item.service} — ${item.need}, ${item.country}${item.trigger ? `; trigger: ${item.trigger}` : ""}`)),
    comparison.established.join(", "),
    comparison.newTargets.join(", "),
    compact(asArray(outbound.named_countries)).join(", "),
    validUrls(triage.evidence_urls).join("\n"),
  ];
});
// WORKBOOK SECTION 4 — detailed direction-specific expansion evidence.
const expansionSheet = workbook.worksheets.add("Expansion Evidence");
addTitle(expansionSheet, "Detailed expansion evidence", "Use this secondary sheet when the concise decision view needs deeper company context. Direct citations remain alongside the evidence.", "V");
const expansionRange = addTable(expansionSheet, [
  "Company", "Original name", "Exhibition", "Year", "Industry", "Direction", "Confidence derivation", "Revenue method",
  "Revenue confidence", "China expansion signal", "Products", "Opportunity summary", "Named foreign investors", "Verified overseas sales",
  "Named foreign entities / offices", "Observed country-specific next steps", "Explicit foreign activities / operations", "Where Altios can step in",
  "Established foreign markets", "New target markets", "All named outbound countries", "Company citation URLs",
], expansionRows, "ExpansionEvidenceTable", [24, 22, 24, 9, 18, 13, 42, 42, 16, 20, 38, 46, 38, 42, 42, 42, 48, 48, 30, 30, 28, 48]);
if (expansionRange.endRow >= 5) expansionSheet.getRange(`I5:I${expansionRange.endRow}`).dataValidation = { rule: { type: "list", values: ["High", "Medium", "Low"] } };

const contactRows = [];
for (const company of companies) {
  const triage = company.triage_json || {};
  contactCandidates(triage).forEach(contact => contactRows.push([
    companyName(company),
    directionLabel(triage.track),
    contact.name || "",
    contact.title || "",
    contact.department || "",
    contact.decision_area || "",
    String(contact.priority || "supporting").replace(/_/g, " "),
    contact.why_relevant || "",
    String(contact.verification_status || "candidate").replace(/_/g, " ").replace(/\b\w/g, letter => letter.toUpperCase()),
    contact.confidence ? confidenceLevel(contact.confidence) : "",
    contact.public_email || "",
    contact.public_phone || "",
    contact.contact_page || contact.official_contact_page || "",
    contact.linkedin_url || "",
    contactSourceUrls(contact).join("\n"),
    contact.verification_note || "",
    "Unreviewed",
    "",
    "",
    "",
  ]));
}
addTitle(contactsSheet, "Decision-maker contacts", "Publicly evidenced contact candidates, with verification status and direct source URLs. Private contact details are never inferred. The final columns form an editable outreach tracker.", "T");
const contactsRange = addTable(contactsSheet, [
  "Company", "Direction", "Contact name", "Title", "Department", "Decision area", "Relative role", "Why relevant",
  "Verification status", "Confidence", "Public email", "Public phone", "Official contact page", "LinkedIn", "Evidence URLs", "Verification note",
  "Outreach status", "Altios owner", "Next follow-up", "Analyst notes",
], contactRows, "ContactsTable", [24, 13, 22, 28, 24, 28, 16, 46, 18, 14, 28, 20, 44, 44, 48, 46, 22, 22, 20, 42]);
if (contactsRange.endRow >= 5) {
  contactsSheet.getRange(`G5:G${contactsRange.endRow}`).dataValidation = { rule: { type: "list", values: ["primary", "secondary", "supporting"] } };
  contactsSheet.getRange(`I5:I${contactsRange.endRow}`).dataValidation = { rule: { type: "list", values: ["Verified", "Corroborated", "Candidate", "Unverified", "Rejected"] } };
  contactsSheet.getRange(`J5:J${contactsRange.endRow}`).dataValidation = { rule: { type: "list", values: ["High", "Medium", "Low"] } };
  contactsSheet.getRange(`Q5:Q${contactsRange.endRow}`).dataValidation = { rule: { type: "list", values: ["Unreviewed", "Ready for outreach", "Contacted", "Replied", "Not suitable"] } };
  contactsSheet.getRange(`S5:S${contactsRange.endRow}`).format.numberFormat = "yyyy-mm-dd";
  const verificationRange = contactsSheet.getRange(`I5:I${contactsRange.endRow}`);
  verificationRange.conditionalFormats.add("containsText", { text: "Verified", format: { fill: COLORS.paleTeal, font: { color: COLORS.teal, bold: true } } });
  verificationRange.conditionalFormats.add("containsText", { text: "Candidate", format: { fill: COLORS.paleGold, font: { color: "#9A5A00" } } });
  verificationRange.conditionalFormats.add("containsText", { text: "Rejected", format: { fill: COLORS.paleRed, font: { color: "#B52F3A" } } });
}

const nextStepRows = [];
for (const company of companies) {
  const triage = company.triage_json || {};
  const outbound = triage.outbound_evidence || triage.classification_basis?.outbound_evidence || {};
  const observedSteps = asArray(outbound.next_steps).map(step => ({
    ...step,
    basis: "company_evidence",
    altios_role: step.altios_role || "",
    evidence_urls: step.evidence_urls || (step.evidence_url ? [step.evidence_url] : []),
  }));
  const steps = [...observedSteps, ...asArray(triage.recommended_next_steps)];
  steps.forEach(step => nextStepRows.push([
    companyName(company),
    directionLabel(triage.track),
    step.action || "",
    step.owner_role || "",
    step.country || "",
    step.timeframe || "",
    step.altios_role || "",
    demandBasisLabel(step.basis),
    validUrls(step.evidence_urls).join("\n"),
    step.basis === "company_evidence" ? "Review" : "Needs human validation",
  ]));
}
addTitle(nextStepsSheet, "Likely next steps", "Company-specific actions and the Altios role they may create. Evidence-based actions remain separate from analyst hypotheses.", "J");
const nextStepsRange = addTable(nextStepsSheet, [
  "Company", "Direction", "Action", "Likely owner role", "Country", "Timeframe", "Potential Altios role", "Basis", "Evidence URLs", "Review status",
], nextStepRows, "NextStepsTable", [24, 13, 48, 26, 18, 18, 42, 30, 48, 22]);
if (nextStepsRange.endRow >= 5) nextStepsSheet.getRange(`J5:J${nextStepsRange.endRow}`).dataValidation = { rule: { type: "list", values: ["Review", "Needs human validation", "Validated", "Dismissed"] } };

const demandRows = [];
for (const company of companies) {
  const triage = company.triage_json || {};
  const nextMove = likelyNextMove(triage);
  asArray(triage.overseas_demand_analysis).forEach(demand => demandRows.push([
    companyName(company),
    directionLabel(triage.track),
    demand.need || "",
    demand.why_now || "",
    demand.industry_trigger || "",
    asArray(demand.target_countries).join(", "),
    demand.altios_service || "",
    demand.recommended_next_step || nextMove,
    demandBasisLabel(demand.basis),
    demand.confidence ? confidenceLevel(demand.confidence) : "",
    bulletList(demand.assumptions),
    validUrls(demand.evidence_urls).join("\n"),
    demand.basis === "industry_inference" ? "Needs human validation" : "Review",
  ]));
}
addTitle(demandsSheet, "Likely market-expansion demands", "Observed company needs, mixed assessments, and industry hypotheses are labeled separately so analysts can expand the opportunity set without confusing inference for fact.", "M");
const demandsRange = addTable(demandsSheet, [
  "Company", "Direction", "Likely need", "Why now", "Industry trigger", "Target markets", "Potential Altios service",
  "Related next move", "Basis", "Confidence", "Assumptions", "Evidence URLs", "Review status",
], demandRows, "MarketDemandsTable", [24, 13, 42, 48, 38, 28, 40, 48, 34, 14, 42, 48, 22]);
if (demandsRange.endRow >= 5) {
  demandsSheet.getRange(`J5:J${demandsRange.endRow}`).dataValidation = { rule: { type: "list", values: ["High", "Medium", "Low"] } };
  demandsSheet.getRange(`M5:M${demandsRange.endRow}`).dataValidation = { rule: { type: "list", values: ["Review", "Needs human validation", "Validated", "Dismissed"] } };
}

const revenueRows = [];
for (const company of companies) {
  const triage = company.triage_json || {};
  const revenue = triage.revenue || {};
  const revenueStatus = String(revenue.verification_status || "unverified").toLowerCase();
  let history = ["verified", "verified_estimate"].includes(revenueStatus)
    ? asArray(revenue.historical_values).filter(
    item => Number.isFinite(Number(item?.value)) && itemSourceUrls(item).length,
    )
    : [];
  if (revenueStatus === "verified_estimate" && history.length < 3) history = [];
  if (history.length) {
    history.forEach(item => revenueRows.push([
      companyName(company), item.year || "", item.value ?? "", item.currency || revenue.reported_currency || "",
      item.scope || revenue.scope || "", itemSourceUrls(item).join("\n"), "Historical value with a direct source",
      revenue.estimation_method || "", confidenceLevel(revenue.confidence), item.notes || "",
    ]));
  } else {
    const verifiedReported = revenue.verification_status === "verified"
      && Number.isFinite(Number(revenue.reported_value));
    revenueRows.push([
      companyName(company), verifiedReported ? (revenue.reported_year || "") : "",
      verifiedReported ? Number(revenue.reported_value) : "",
      verifiedReported ? (revenue.reported_currency || "") : "",
      revenue.scope || "", validUrls(revenue.evidence_urls).join("\n"),
      verifiedReported ? "Validated reported value" : revenueDisplay(revenue),
      revenue.estimation_method || "", confidenceLevel(revenue.confidence),
      verifiedReported
        ? [revenue.source_quote, revenue.calculation].filter(Boolean).join(" · ")
        : compact([
          "No exact value was placed in the numeric column because the citation, entity, unit, amount, or period did not pass validation.",
          revenue.calculation ? `Estimate calculation: ${revenue.calculation}` : "",
        ]).join(" "),
    ]);
  }
}
// WORKBOOK SECTION 5 — financial claims, historical basis, and validation notes.
const revenueSheet = workbook.worksheets.add("Revenue History");
addTitle(revenueSheet, "Revenue evidence", "Reported values, historical observations, estimated ranges, and the method used. Blank numeric cells are intentionally left editable.", "J");
const revenueRange = addTable(revenueSheet, [
  "Company", "Year", "Value", "Currency", "Scope", "Source URL", "Figure type / range", "Estimation method", "Confidence", "Notes",
], revenueRows, "RevenueHistoryTable", [24, 10, 18, 12, 28, 42, 28, 48, 14, 42]);
revenueSheet.getRange(`C5:C${revenueRange.endRow}`).format.numberFormat = "#,##0.00";
revenueSheet.getRange(`I5:I${revenueRange.endRow}`).dataValidation = { rule: { type: "list", values: ["High", "Medium", "Low"] } };

const citations = [];
const citationKeys = new Set();
function addCitation(company, area, item, url, source = {}) {
  if (!/^https?:\/\//i.test(String(url || ""))) return;
  const key = `${company}\u0000${area}\u0000${url}`;
  if (citationKeys.has(key)) return;
  citationKeys.add(key);
  citations.push([
    company, area, item || "", url, source.title || "", source.source_type || "",
    source.document_date || source.date || "", source.retrieval_error || "",
  ]);
}
for (const company of companies) {
  const name = companyName(company);
  const triage = company.triage_json || {};
  const sourceMap = new Map(asArray(company.source_documents).map(source => [source.url, source]));
  validUrls(triage.evidence_urls).forEach(url => addCitation(name, "Company", "Company-level evidence", url, sourceMap.get(url)));
  validUrls(triage.revenue?.evidence_urls).forEach(url => addCitation(name, "Revenue", revenueDisplay(triage.revenue), url, sourceMap.get(url)));
  asArray(triage.products).forEach(product => validUrls(product.evidence_urls).forEach(url => addCitation(name, "Product", product.name, url, sourceMap.get(url))));
  const opportunities = asArray(company.opportunities).length ? company.opportunities : asArray(triage.opportunities);
  opportunities.forEach(opportunity => validUrls(opportunity.evidence_urls).forEach(url => addCitation(name, "Opportunity", opportunity.product_name, url, sourceMap.get(url))));
  contactCandidates(triage).forEach(contact => contactSourceUrls(contact).forEach(url => addCitation(
    name, "Contact", compact([contact.name, contact.title]).join(" — ") || "Contact candidate", url, sourceMap.get(url),
  )));
  asArray(triage.overseas_demand_analysis).forEach(demand => itemSourceUrls(demand).forEach(url => addCitation(
    name, "Market demand", demand.need, url, sourceMap.get(url),
  )));
  asArray(triage.recommended_next_steps).forEach(step => itemSourceUrls(step).forEach(url => addCitation(
    name, "Next step", step.action, url, sourceMap.get(url),
  )));
  asArray(company.source_documents).forEach(source => addCitation(name, "Collected source", source.title, source.url, source));
  validUrls(company.outreach_json?.evidence_sources).forEach(url => addCitation(name, "Outreach", "Outreach strategy", url, sourceMap.get(url)));
}
// WORKBOOK SECTION 6 — source index and unresolved evidence gaps.
const citationsSheet = workbook.worksheets.add("Citations");
addTitle(citationsSheet, "Citation index", "Plain-text URLs in a dedicated column make every source easy to open, copy, replace, or audit.", "H");
addTable(citationsSheet, ["Company", "Evidence area", "Claim / item", "URL", "Source title", "Source type", "Date", "Retrieval note"], citations, "CitationsTable", [24, 18, 34, 48, 34, 18, 14, 34]);

const gapRows = [];
const gapKeys = new Set();
function addGap(name, type, detail, product, status) {
  const normalized = String(detail || "").toLowerCase().replace(/[^a-z0-9\u3400-\u9fff]+/g, "");
  const key = `${name}\u0000${normalized}`;
  if (!normalized || gapKeys.has(key)) return;
  gapKeys.add(key);
  gapRows.push([name, type, detail, product || "", status]);
}
for (const company of companies) {
  const triage = company.triage_json || {};
  asArray(triage.evidence_gaps).forEach(gap => addGap(companyName(company), "Company evidence gap", gap, "", "Open"));
  asArray(triage.opportunities).forEach(opportunity => asArray(opportunity.evidence_gaps).forEach(gap => addGap(
    companyName(company), "Opportunity gap", gap, opportunity.product_name || "", "Open",
  )));
  asArray(company.identity_json?.ambiguity_notes).forEach(note => addGap(companyName(company), "Identity ambiguity", note, "", "Review"));
  if (company.last_error) addGap(companyName(company), "Research error", company.last_error, "", "Open");
}
const gapsSheet = workbook.worksheets.add("Evidence Gaps");
addTitle(gapsSheet, "Evidence gaps and ambiguities", "Editable review queue for unsupported, contradictory, missing, or ambiguous information.", "E");
const gapsRange = addTable(gapsSheet, ["Company", "Gap type", "Detail", "Related product", "Review status"], gapRows, "EvidenceGapsTable", [24, 22, 70, 24, 16]);
if (gapsRange.endRow >= 5) gapsSheet.getRange(`E5:E${gapsRange.endRow}`).dataValidation = { rule: { type: "list", values: ["Open", "Review", "Resolved", "Accepted limitation"] } };

// Keep the raw audit trail last; most users should reach the readable methodology and usage sheets first.
// WORKBOOK SECTION 7 — methodology, usage telemetry, and raw audit trail.
const methodologySheet = workbook.worksheets.add("Methodology");
const usageSheet = workbook.worksheets.add("Provider Usage");

const auditRows = [];
for (const company of companies) {
  asArray(company.artifacts).forEach(artifact => auditRows.push([
    companyName(company), "Artifact", artifact.stage || "", artifact.created_at || "", text(artifact.payload_json), "", "", "",
  ]));
  asArray(company.agent_runs).forEach(run => auditRows.push([
    companyName(company), "Agent run", run.agent_name || "", run.finished_at || run.started_at || "",
    text(run.output_json), text(run.input_json), run.status || "", run.error || "",
  ]));
  asArray(company.incremental_research).forEach(request => auditRows.push([
    companyName(company), "Additional research", request.question || "", request.updated_at || request.created_at || "",
    text(request.result_json), request.product_id || "", request.status || "", request.error || "",
  ]));
}
const auditSheet = workbook.worksheets.add("Raw Audit Trail");
addTitle(auditSheet, "Raw audit trail", "Saved intermediate outputs remain visible here for traceability. Long JSON cells are capped only at Excel's cell-size limit.", "H");
const auditRange = addTable(auditSheet, ["Company", "Record type", "Stage / question", "Timestamp", "Saved output", "Input / product", "Status", "Error"], auditRows, "AuditTrailTable", [24, 18, 24, 22, 80, 46, 14, 34]);
auditSheet.getRange(`D5:D${auditRange.endRow}`).format.numberFormat = "yyyy-mm-dd hh:mm";

const methodologyRows = [
  ["Direction", "Inbound", "Confirmed country is outside China; company is evaluated for entering or expanding in China.", "Company country evidence", "Direction label, not a score"],
  ["Direction", "Outbound", "Confirmed country is China; company is evaluated for overseas expansion.", "Company country evidence", "Direction label, not a score"],
  ["Relative ordering", "Current run only", "Companies are compared with other researched companies in the selected direction. The dashboard uses hidden ordering signals only to arrange the list; it does not publish a deterministic score or fixed tier.", "Supported contact, next move, target market, Altios opening, direction-specific evidence, and evidence gaps", "A navigation aid for human review, not a verdict"],
  ["Evidence sign", "Decision maker", "Green only when a named person is verified or corroborated by a direct public source. A department or unverified candidate remains amber and is not represented as a verified decision maker.", "Name, title, department, verification status, direct source URL", "Who Altios may approach"],
  ["Evidence sign", "Next move", "Green only for a cited company action or a recommendation explicitly based on company evidence. Mixed or industry-inferred actions remain hypotheses for human validation.", "Action, country, timeframe, basis, direct URLs", "What the company may do next"],
  ["Evidence sign", "Altios opening", "Show the specific service, market, and trigger when supported. Industry hypotheses can be displayed, but are labeled and do not outrank cited openings.", "Intervention need, recommended step, demand analysis, citations", "Where Altios could add value"],
  ["Outbound selection", "Expansion opportunity", "Prefer a cited planned action, a new target market, or a current expansion mandate where Altios can intervene. A long-established foreign office alone is context, not a primary selection reason.", "Strategy signals, next steps, intervention needs, foreign activities and entities", "Outbound only"],
  ["Outbound country logic", "Country A does not exclude Country B", "Compare established markets with every cited strategy, action, intervention, and target country. Existing operations in one country do not remove whitespace in another, and deeper expansion in an existing country remains visible when a new mandate exists.", "Established countries and target countries", "Outbound only"],
  ["Outbound context", "Foreign execution", "List explicit foreign offices, entities, sales, partnerships, and other operations with their countries. These signals demonstrate execution ability but do not automatically imply an unmet Altios need.", "Foreign activities, entities, sales, investors, direct URLs", "Outbound only"],
  ["Inbound selection", "China-entry opportunity", "Prefer a cited China expansion intention, product-market evidence, an identifiable decision owner, and a concrete China-entry service need. Existing China operations reduce whitespace only for the same mandate and channel.", "China expansion signal, China presence, opportunities, contacts, recommended steps", "Inbound only"],
  ["Demand analysis", "Observed company evidence", "The company or a reliable source explicitly states the need, plan, target market, or operational trigger.", "Direct company-specific URLs", "May support a decision sign"],
  ["Demand analysis", "Mixed evidence and inference", "Company evidence supports part of the conclusion, while the likely service need or timing is inferred. Assumptions must be listed.", "Company URLs plus industry context", "Human validation required"],
  ["Demand analysis", "Industry hypothesis", "The need is plausible for the sector but not confirmed for this company. It stays visible to widen the opportunity scan, clearly separated from fact.", "Industry trigger, assumptions, optional industry sources", "Does not independently drive a green sign"],
  ["Contact verification", "Finder and verifier", "The first pass identifies senior expansion, international, China/APAC, strategy, or business-development roles. A separate verification pass confirms the person, role, and public source. No private email or phone is inferred.", "Official leadership/contact pages and other direct public sources", "Prioritizes decision makers while preserving uncertainty"],
  ["Registry fallback", "Registered capital", "QCC or Tianyancha may support legal identity and registered capital when accessible. Registered capital is labeled as registered capital and never substituted for revenue or sales.", "Registry page and date", "Backup capacity context only"],
  ["Company confidence", "High", "At least four distinct sources, including the official company website, and no more than one material gap.", "Company and opportunity citations", "Strongly supported"],
  ["Company confidence", "Medium", "At least two distinct sources and no more than three material gaps.", "Company and opportunity citations", "Usable with review"],
  ["Company confidence", "Low", "Fewer than two distinct sources or more than three material gaps.", "Company and opportunity citations", "Needs more evidence"],
  ["Revenue confidence", "High / medium / low", "High requires an exact figure with at least two sources; medium requires an exact figure with one source; estimates or no supported public figure are low.", "Revenue history and URLs", "Communicates provenance, not precision alone"],
  ["Opportunity confidence", "High / medium / low", "High requires at least two URLs and no recorded gap; medium requires at least one URL; otherwise low.", "Opportunity URLs and gaps", "Reliability of each product opportunity"],
];
addTitle(methodologySheet, "Relative selection and confidence methodology", "The system is an AI preliminary scan: evidence signs organize the review, hypotheses stay labeled, and the analyst makes the final outreach decision.", "E");
addTable(methodologySheet, ["Area", "Rule / level", "Exact calculation or test", "Inputs used", "Interpretation"], methodologyRows, "MethodologyTable", [22, 20, 78, 42, 42]);

const usageRows = [];
for (const [provider, usage] of Object.entries(payload.usage?.providers || {})) {
  usageRows.push([provider, usage.requests || 0, usage.searches || 0, usage.input_tokens || 0, usage.output_tokens || 0, usage.cached_tokens || 0, usage.cost_usd || 0, usage.cost_cny || 0, usage.cache_hits || 0]);
}
addTitle(usageSheet, "Provider usage", "Saved request, search, token, cache, and estimated cost totals for the completed run.", "I");
const usageRange = addTable(usageSheet, ["Provider", "Requests", "Searches", "Input tokens", "Output tokens", "Cached tokens", "Estimated USD", "Estimated CNY", "Cache hits"], usageRows, "ProviderUsageTable", [18, 13, 13, 16, 16, 16, 16, 16, 13]);
usageSheet.getRange(`G5:H${usageRange.endRow}`).format.numberFormat = "0.0000";

function scanFormulaErrors() {
  const errors = [];
  const patterns = ["#REF!", "#DIV/0!", "#VALUE!", "#NAME?", "#N/A"];
  for (const sheet of workbook.worksheets.items) {
    const used = sheet.getUsedRange();
    if (!used) continue;
    const values = used.values || [];
    values.forEach((row, rowIndex) => row.forEach((value, columnIndex) => {
      if (patterns.some(pattern => String(value || "").includes(pattern))) {
        errors.push(`${sheet.name}!${colName(columnIndex + 1)}${rowIndex + 1}: ${value}`);
      }
    }));
  }
  return errors;
}

const formulaErrors = scanFormulaErrors();
if (formulaErrors.length) throw new Error(`Formula errors detected:\n${formulaErrors.join("\n")}`);

await fs.mkdir(path.dirname(outputPath), { recursive: true });
const output = await SpreadsheetFile.exportXlsx(workbook);
await output.save(outputPath);

if (verifyDir) {
  await fs.mkdir(verifyDir, { recursive: true });
  const inspection = await workbook.inspect({ kind: "workbook,sheet,table,formula", maxChars: 16000, tableMaxRows: 8, tableMaxCols: 12 });
  await fs.writeFile(path.join(verifyDir, "inspection.json"), typeof inspection === "string" ? inspection : JSON.stringify(inspection, null, 2));
  await fs.writeFile(path.join(verifyDir, "formula-errors.json"), JSON.stringify(formulaErrors, null, 2));
  const renderFailures = [];
  for (const sheet of workbook.worksheets.items) {
    try {
      const preview = await workbook.render({ sheetName: sheet.name, autoCrop: "all", scale: 1, format: "png" });
      await fs.writeFile(path.join(verifyDir, `${safeName(sheet.name)}.png`), new Uint8Array(await preview.arrayBuffer()));
    } catch (error) {
      const used = sheet.getUsedRange();
      const address = String(used?.address || "").replace(/^.*!/, "");
      const bounds = address.match(/^([A-Z]+)(\d+):([A-Z]+)(\d+)$/i);
      if (!bounds) {
        renderFailures.push(`${sheet.name}: ${error instanceof Error ? error.message : String(error)}`);
        continue;
      }
      const firstColumn = bounds[1];
      const firstRow = Number(bounds[2]);
      const lastColumn = bounds[3];
      const lastRow = Number(bounds[4]);
      try {
        let part = 0;
        for (let row = firstRow; row <= lastRow; row += 80) {
          part += 1;
          const range = `${firstColumn}${row}:${lastColumn}${Math.min(lastRow, row + 79)}`;
          const preview = await workbook.render({ sheetName: sheet.name, range, scale: 1, format: "png" });
          await fs.writeFile(
            path.join(verifyDir, `${safeName(sheet.name)}-part-${String(part).padStart(2, "0")}.png`),
            new Uint8Array(await preview.arrayBuffer()),
          );
        }
      } catch (fallbackError) {
        renderFailures.push(`${sheet.name}: ${fallbackError instanceof Error ? fallbackError.message : String(fallbackError)}`);
      }
    }
  }
  if (renderFailures.length) {
    console.error(`Workbook preview failures:\n${renderFailures.join("\n")}`);
    process.exitCode = 1;
  }
}
