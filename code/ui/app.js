"use strict";

const $ = id => document.getElementById(id);
const main = $("decision");
const picker = $("picker");
const replayIDs = ["case_636", "case_637"];
let catalog = [];
let activeRoute = "";
let controller;
let labController;

function escape(value) {
  return String(value ?? "—").replaceAll("&", "&amp;").replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;").replaceAll('"', "&quot;").replaceAll("'", "&#39;");
}

const label = value => escape(value).replaceAll("_", " ");
const usd = new Intl.NumberFormat("en-US", {style: "currency", currency: "USD"});
const amount = value => Number.isFinite(value) ? usd.format(value).replace(/\.00$/, "") : "—";
const idText = id => label(id).replace(/^\w/, char => char.toUpperCase());
const cents = value => Math.round(value * 100);
const price = item => item.allocation_usd;
const proposed = plan => plan.comparisons.find(item => item.status === "proposed");
const disclosed = value => value != null && value !== "";

function numbers({request, plan}) {
  const total = Number(request.budget_usd);
  const assigned = plan.allocations.reduce((sum, item) => sum + cents(price(item)), 0) / 100;
  const held = plan.unallocated_budget_usd;
  const matches = Number.isFinite(held) && total >= 0 && held >= 0 &&
    plan.allocations.every(item => Number.isFinite(price(item)) && price(item) >= 0) &&
    cents(total) === cents(assigned) + cents(held);
  return {total, assigned, held, matches};
}

function testLine(comparison) {
  if (!comparison) return "";
  const {fits_budget: fits, fits_deadline: timely, estimated_cost_usd: cost, available_for_test_usd: left} = comparison;
  const priced = Number.isFinite(cost) && Number.isFinite(left);
  const diff = priced ? (cents(left) - cents(cost)) / 100 : null;
  let status = "Cost not established";
  if (priced) status = diff < 0 ? `${amount(-diff)} short` : diff === 0 ? "Exact fit" : `${amount(diff)} spare`;
  const consistent = priced && typeof fits === "boolean" && (diff >= 0) === fits;
  if (priced && !consistent) status += " · check plan";
  return `<div class="test line">
    <span>Proposed test${Number.isFinite(cost) ? " · " + amount(cost) : ""}${timely === false ? " · misses deadline" : ""}</span>
    <strong class="${consistent && fits && timely !== false ? "positive" : "negative"}">${status}</strong>
  </div>`;
}

function client(trace) {
  const name = trace?.events?.find(event => event.tool === "read_brief")?.title?.split(" · ")[0];
  return name ? `<i>/</i> ${escape(name)}` : "";
}

function fundedRow(data) {
  const [ad] = data.plan.allocations;
  return data.plan.allocations.length === 1 && data.trace?.candidates?.find(row =>
    row.ad_id === ad.ad_variant_id && row.scope_id === ad.scope.scope_id);
}

function receipt(data, replay) {
  const {plan} = data;
  const {assigned, held, total, matches} = numbers(data);
  const percent = total > 0 ? Math.max(0, Math.min(100, assigned * 100 / total)) : 0;
  const ad = plan.allocations.length === 1 && plan.allocations[0];
  const funded = fundedRow(data);
  const location = funded?.region ? escape(funded.region) : ad && idText(ad.scope.scope_id);
  const placement = ad ? `${idText(ad.ad_variant_id)} · ${location}` :
    plan.allocations.length ? `${plan.allocations.length} placements` : "No rollout";
  return `<article class="receipt">
    <div class="line"><span class="code">${idText(plan.case_id)}</span>
      ${replay ? `<a href="#${escape(plan.case_id)}">Inspect case <svg aria-hidden="true" viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M3 13 13 3M4 3h9v9"/></svg></a>` :
        `<span>${amount(total)} budget</span>`}
    </div>
    <div class="sum line">
      <div><strong>${amount(assigned)}</strong><span>Rollout</span></div>
      <div><strong>${amount(held)}</strong><span>Unallocated</span></div>
    </div>
    <div class="track" aria-hidden="true"><div style="width:${Number.isFinite(percent) ? percent : 0}%"></div></div>
    <div class="line allocation"><span>${placement}</span><span>${matches ? `${amount(total)} total` : "Budget mismatch"}</span></div>
    ${testLine(proposed(plan))}
  </article>`;
}

function flip(data, second) {
  const a = numbers(data);
  const b = numbers(second);
  const one = proposed(data.plan);
  const two = proposed(second.plan);
  const delta = amount(Math.abs(cents(a.assigned) - cents(b.assigned)) / 100);
  const cap = entry => {
    const row = fundedRow(entry);
    if (!row || row.ad_cap_usd !== numbers(entry).assigned) return null;
    return entry.plan.evidence_refs.find(ref => row.limit_ids?.includes(ref.source_id));
  };
  const firstCap = cap(data);
  const nextCap = cap(second);
  if (a.total !== b.total || a.assigned >= b.assigned || !a.matches || !b.matches ||
      !firstCap || !nextCap || !one?.fits_budget || two?.fits_budget !== false ||
      !Number.isFinite(one.estimated_cost_usd) || one.estimated_cost_usd !== two.estimated_cost_usd ||
      one.available_for_test_usd !== a.held || two.available_for_test_usd !== b.held) {
    return `<p>${escape(data.plan.rationale)}</p><p>${escape(second.plan.rationale)}</p>`;
  }
  return `<p>The rollout cap rises from ${amount(a.assigned)} to ${amount(b.assigned)}. Booking the extra ${delta}
    leaves just ${amount(b.held)} for a ${amount(one.estimated_cost_usd)} test.</p>
    <div class="citations"><a href="#${escape(data.plan.case_id)}">${escape(firstCap.source_id)}</a>
    <span aria-hidden="true">→</span><a href="#${escape(second.plan.case_id)}">${escape(nextCap.source_id)}</a></div>`;
}

function measure(metric) {
  const {value, unit, status} = metric;
  const formatted = value == null ? "—" : unit === "USD" ? amount(value) :
    unit === "percent" ? `${escape(value)}%` : `${escape(value)} ${label(unit ?? "")}`;
  return `${formatted}<small>${label(status)}</small>`;
}

function metrics(plan, paired = false) {
  if (!plan.decision_metrics.length) return "<p>No decision metrics reported.</p>";
  return `<div class="metrics">${plan.decision_metrics.map(row => {
    const {primary, secondary, ad_variant_id: ad, scope} = row;
    const valid = secondary.meets_limit;
    const verdict = valid === true ? "Pass" : valid === false ? "Fail" : "Unsettled";
    const operator = ({"<=":"≤", ">=":"≥"})[secondary.operator] ?? escape(secondary.operator);
    const cost = disclosed(row.spend_usd) && disclosed(row.qualifying_outcomes);
    const rate = disclosed(secondary.numerator) && disclosed(secondary.denominator);
    return `<div class="metric">
      <div><b>${idText(ad)}</b><small>${paired ? "Both cases" : idText(scope.scope_id)}</small></div>
      <div><b>${measure(primary)}</b><small>${label(primary.name)}${cost ? ` · ${amount(row.spend_usd)} spent / ${escape(row.qualifying_outcomes)} qualifying` : ""}</small></div>
      <div><b>${measure(secondary)}</b><small>${label(secondary.name)} ${operator} ${escape(secondary.limit)}${secondary.unit === "percent" ? "%" : ""}${rate ? ` · ${escape(secondary.numerator)}/${escape(secondary.denominator)}` : ""}</small></div>
      <strong class="${valid === true ? "positive" : valid === false ? "negative" : ""}">${verdict}</strong>
    </div>`;
  }).join("")}</div>`;
}

function replayView([one, two]) {
  const a = numbers(one);
  const b = numbers(two);
  const sharedBudget = a.total === b.total;
  const different = proposed(one.plan)?.fits_budget !== proposed(two.plan)?.fits_budget;
  const comparable = data => JSON.stringify(data.plan.decision_metrics, (key, v) => key === "scope" ? undefined : v);
  const sameMetrics = comparable(one) === comparable(two);
  const costs = one.plan.decision_metrics.filter(row =>
    row.primary.name === "cost_per_outcome" && row.primary.status === "confirmed" &&
    Number.isFinite(row.primary.value));
  const funded = costs.find(row => one.plan.allocations.some(item =>
    item.ad_variant_id === row.ad_variant_id && item.scope.scope_id === row.scope.scope_id));
  const cheaperFails = funded && costs.some(row =>
    row.secondary.meets_limit === false && row.primary.value < funded.primary.value);
  return `<div class="headline">
      <div>
        <div class="eyebrow">Decision replay <i>/</i> ${idText(one.request.campaign_id)} ${client(one.trace)}</div>
        <h1>${sharedBudget && different ? "Same budget. <em>Different call.</em>" : "Decision replay"}</h1>
      </div>
      <div class="meta">${sharedBudget ? `<strong>${amount(a.total)} per brief</strong>` : ""}
        Evidence through ${escape(one.request.as_of)}</div>
    </div>
    <div class="ledger pair">${receipt(one, true)}${receipt(two, true)}</div>
    <div class="footnote">A proposed test is priced against the balance, not deducted from it.</div>
    <div class="replay-story">
      <section><div class="eyebrow">01 <i>/</i> Budget sensitivity</div>
        <h2>What flips the decision?</h2>${flip(one, two)}</section>
      <section><div class="eyebrow">02 <i>/</i> ${sameMetrics ? "Both cases" : idText(one.plan.case_id)}</div>
        <h2>${cheaperFails ? "Why the cheaper ad lost" : "The eligibility check"}</h2>${metrics(one.plan, sameMetrics)}</section>
    </div>
    ${sameMetrics ? "" : `<section class="block"><h2>${idText(two.plan.case_id)} metrics</h2>${metrics(two.plan)}</section>`}
    <aside class="lab-callout">
      <div><div class="eyebrow">03 <i>/</i> Stress test</div><h2>Break this plan.</h2>
        <p>Change one field. See exactly why the evaluator rejects it.</p></div>
      <a class="lab-link" href="#challenge">Open evaluator challenge →</a>
    </aside>
    <div class="line endnote"><span>Worked requests · ${idText(one.plan.case_id)} and ${idText(two.plan.case_id)}</span>
      <button data-browse>Explore more cases →</button></div>`;
}

function comparisonView(row) {
  return `<article class="comparison">
    <div class="eyebrow">${row.status === "analyzed" ? `Completed · ${escape(row.comparison_id)}` : "Proposed experiment"}</div>
    <h3>${row.arms.map(escape).join(' <span class="versus">vs.</span> ')}</h3>
    <p>${escape(row.finding ?? row.decision_rule)}</p>
    <dl>
      <dt>Changes</dt><dd>${row.varied.map(escape).join(", ")}</dd>
      <dt>Held fixed</dt><dd>${row.held_fixed.map(escape).join(", ")}</dd>
      ${[["Cost", row.estimated_cost_usd], ["Available", row.available_for_test_usd]]
        .filter(([, n]) => Number.isFinite(n)).map(([k,n]) => `<dt>${k}</dt><dd>${amount(n)}</dd>`).join("")}
      ${[["Fits budget", row.fits_budget], ["Fits deadline", row.fits_deadline]]
        .filter(([, v]) => typeof v === "boolean").map(([k,v]) => `<dt>${k}</dt><dd>${v ? "Yes" : "No"}</dd>`).join("")}
    </dl>
  </article>`;
}

function detailsView({request, plan, trace, verdict}) {
  const {case_id: id, question, campaign_id: campaign, objective, as_of: cutoff} = request;
  const sample = catalog.find(row => row.case_id === id)?.sample;
  const {creative_recommendations: creative, evidence_refs: sources, allocations, comparisons} = plan;
  const json = obj => `<pre tabindex="0">${escape(JSON.stringify(obj, null, 2))}</pre>`;
  return `<div class="headline">
      <div><div class="eyebrow">${sample ? "Sample" : "Scored request"} <i>/</i> ${idText(campaign)} ${client(trace)} <i>/</i> ${label(objective)}</div>
      <h1>${idText(id)} <em>receipt</em></h1></div>
      <div class="meta"><strong>Evaluator: ${label(verdict?.status ?? "not run")}</strong>Evidence through ${escape(cutoff)}</div>
    </div>
    <div class="story">
      <div class="ledger">${receipt({request, plan, trace}, false)}</div>
      <section><h2>Funding decision</h2>
        ${allocations.map(row => `<div class="line entry"><strong>${idText(row.ad_variant_id)} · ${idText(row.scope.scope_id)}</strong>
          <strong>${amount(price(row))}</strong></div>`).join("")}
        <p>${escape(plan.rationale)}</p>
        <details><summary>Client brief</summary><p>${escape(question)}</p></details>
        ${trace?.candidates?.length ? `<details><summary>Placement decisions</summary>
          <dl>${trace.candidates.map(row => `<dt>${idText(row.ad_id)} · ${idText(row.scope_id)}</dt>
          <dd><strong>${idText(row.disposition)} · ${amount(row.allocated_usd)}</strong> · ${escape(row.region)}
          <div>${[...(row.blockers || []), ...(row.binding_constraints || [])].map(escape).join("; ")}</div></dd>`).join("")}</dl>
        </details>` : ""}
      </section>
    </div>
    <section class="block"><h2>Decision metrics</h2>${metrics(plan)}</section>
    ${comparisons.length ? `<section class="block"><h2>${proposed(plan) ? "What flips the decision?" : "Comparison findings"}</h2>
      ${comparisons.map(comparisonView).join("")}</section>` : ""}
    ${creative.length ? `<section class="block"><h2>Creative direction</h2>
      ${creative.map(item => `<article><h3>${item.ad_variant_id ? idText(item.ad_variant_id) : "New creative"} · ${escape(item.element)}</h3>
        ${item.reference ? `<blockquote>${escape(item.reference)}</blockquote>` : ""}
        <p>${escape(item.proposed_change)} ${escape(item.reason || "")}</p>
        ${item.source_id ? `<code>${escape(item.source_id)}</code>` : ""}</article>`).join("")}</section>` : ""}
    <section class="block">
      <div class="line audit-head"><h2>Audit trail</h2><a href="#challenge" class="lab-link">Break this plan →</a></div>
      <details open><summary>Evidence · ${sources.length} records</summary>
        <dl>${sources.map(row => `<dt><code>${escape(row.source_id)}</code></dt><dd>${escape(row.detail)}</dd>`).join("")}</dl>
      </details>
      <details><summary>Evaluator checks · ${label(verdict?.status ?? "not run")}</summary>${json(verdict)}</details>
      <details><summary>Tool trace</summary>${json(trace)}</details>
      <details><summary>Full plan · JSON</summary>${json(plan)}</details>
    </section>`;
}

function labView({case_id: baseline, scenarios}) {
  return `<div class="headline">
    <div><div class="eyebrow">Evaluator challenge <i>/</i> Worked request</div>
      <h1>Break <em>this plan.</em></h1></div>
    <div class="meta"><strong>Sandbox · no changes saved</strong>
      <a href="#${escape(baseline)}">Inspect ${idText(baseline)} →</a></div>
  </div>
  <p class="lab-intro">The original is a valid campaign plan. Pick one change and run the same evaluator used in the scored batch.</p>
  <div class="lab-grid" aria-label="Choose a scenario">${scenarios.map((row, i) => `
    <button class="lab-scenario" data-scenario="${escape(row.id)}" aria-pressed="false">
      <span class="eyebrow">Attempt 0${i+1}</span>
      <strong>${escape(row.label)}</strong><span>${escape(row.hint)}</span>
    </button>`).join("")}</div>
  <section class="lab-result" id="lab-result" aria-live="polite" aria-busy="false">
    <p>Pick a scenario to compare it with the original.</p>
  </section>
  <div class="line endnote"><span>This runs on a copy. The original and output.csv do not change.</span>
    <a href="#replay">Back to decision replay →</a></div>`;
}

async function runLab(button) {
  labController?.abort();
  labController = new AbortController();
  const {signal} = labController;
  const result = $("lab-result");
  if (!result) return;
  for (const item of main.querySelectorAll("[data-scenario]")) {
    item.setAttribute("aria-pressed", String(item === button));
  }
  result.setAttribute("aria-busy", "true");
  result.innerHTML = "<p>Running the evaluator…</p>";
  try {
    const data = await get(`/api/evaluator-lab?scenario=${encodeURIComponent(button.dataset.scenario)}`, signal);
    if (signal.aborted) return;
    const {baseline, mutation, verdict} = data;
    const rejected = verdict.status === "fail";
    const literal = value => escape(JSON.stringify(value));
    result.innerHTML = `<div class="line lab-status">
      <span class="eyebrow">Original · ${label(baseline)}</span>
      <strong class="${rejected ? "negative" : ""}">${rejected ? "Rejected" : "Evaluator: " + label(verdict.status)}</strong>
    </div>
      <div class="lab-change"><code>${escape(mutation.field)}</code><span>${escape(mutation.context)}</span></div>
      <div class="lab-values"><div><span>Original</span><code>${literal(mutation.before)}</code></div>
        <div><span>Changed</span><code>${literal(mutation.after)}</code></div></div>
      <h2>What the evaluator found</h2>
      ${verdict.issues.length ? `<ul>${verdict.issues.map(issue => `<li>${escape(issue)}</li>`).join("")}</ul>` :
        "<p>No violations reported for this change.</p>"}`;
  } catch (error) {
    if (!signal.aborted) result.innerHTML = `<p>Couldn’t run this check. ${escape(error.message)}</p>`;
  } finally {
    if (!signal.aborted) result.setAttribute("aria-busy", "false");
  }
}

async function get(path, signal) {
  const response = await fetch(path, {signal});
  if (!response.ok) throw new Error(`Server error (${response.status})`);
  return response.json();
}

async function show() {
  controller?.abort();
  labController?.abort();
  controller = new AbortController();
  const {signal} = controller;
  main.setAttribute("aria-busy", "true");
  main.innerHTML = `<p class="loading">Loading decisions…</p>`;
  try {
    let fallback = catalog[0]?.case_id;
    if (!catalog.length) {
      const data = await get("/api/cases", signal);
      catalog = Array.isArray(data.cases) ? data.cases : [];
      if (!catalog.length) throw new Error("No cases available.");
      fallback = data.default_case ?? catalog[0].case_id;
      $("browse").disabled = false;
    }
    const has = id => catalog.some(row => row.case_id === id);
    const available = replayIDs.every(has);
    const key = location.hash.slice(1);
    const replay = available && (!key || key === "replay");
    if (key === "challenge") {
      const lab = await get("/api/evaluator-lab", signal);
      if (signal.aborted) return;
      $("replay").hidden = !available;
      $("replay").setAttribute("aria-pressed", "false");
      main.innerHTML = labView(lab);
      document.title = "Evaluator challenge · Next Dollar";
      if (activeRoute) main.focus();
      activeRoute = key;
      window.scrollTo(0, 0);
      return;
    }
    const ids = replay ? replayIDs : [key || fallback];
    $("replay").hidden = !available;
    $("replay").setAttribute("aria-pressed", String(replay));
    if (!ids.every(has)) throw new Error("Case not found. Choose another case.");
    const entries = await Promise.all(ids.map(id => get(`/api/case?case_id=${encodeURIComponent(id)}`, signal)));
    if (signal.aborted) return;
    main.innerHTML = replay ? replayView(entries) : detailsView(entries[0]);
    document.title = `${replay ? "Decision replay" : idText(ids[0])} · Next Dollar`;
    if (activeRoute) main.focus();
    activeRoute = replay ? "replay" : ids[0];
    window.scrollTo(0, 0);
  } catch (error) {
    if (signal.aborted) return;
    main.innerHTML = `<h2>Unable to open this decision</h2><p>${escape(error.message)}</p><button id="retry">Try again</button>`;
    $("retry").onclick = show;
  } finally {
    if (!signal.aborted) main.setAttribute("aria-busy", "false");
  }
}

function filterCases() {
  const search = $("query").value.trim().toLowerCase().replace(/\s+/g, " ");
  const matches = catalog.filter(row =>
    `${row.case_id} ${row.campaign_id} ${row.objective} ${row.sample ? "sample" : "scored"} ${row.question}`
      .toLowerCase().replaceAll("_", " ").includes(search.replaceAll("_", " ")));
  $("found").textContent = `${matches.length} of ${catalog.length} cases`;
  $("results").innerHTML = matches.map(row => `<a href="#${escape(row.case_id)}">
    <b>${idText(row.case_id)} · ${idText(row.campaign_id)} · ${amount(Number(row.budget_usd))}${row.sample ? " · Sample" : ""}</b>
    <span>${escape(row.question)}</span></a>`).join("") || "<p>No matches. Try a case number or campaign.</p>";
  $("results").scrollTop = 0;
}

function browse() {
  if (!catalog.length) return;
  $("query").value = "";
  filterCases();
  picker.showModal();
  $("query").focus();
}

$("query").oninput = filterCases;
$("query").onkeydown = event => {
  const first = $("results").querySelector("a");
  if (event.key === "Escape") {
    event.preventDefault();
    picker.close();
  }
  if (event.key === "Enter") first?.click();
  if (event.key === "ArrowDown") {
    event.preventDefault();
    first?.focus();
  }
};
$("browse").onclick = browse;
$("close").onclick = () => picker.close();
$("results").onclick = event => { if (event.target.closest("a")) picker.close(); };
$("replay").onclick = () => { location.hash = "replay"; };
main.onclick = event => {
  const scenario = event.target.closest("[data-scenario]");
  if (scenario) runLab(scenario);
  else if (event.target.closest("[data-browse]")) browse();
};
document.addEventListener("keydown", event => {
  if (!picker.open && event.key === "/" && !event.altKey && !event.ctrlKey && !event.metaKey) {
    event.preventDefault();
    browse();
  }
});
window.addEventListener("hashchange", show);
show();
