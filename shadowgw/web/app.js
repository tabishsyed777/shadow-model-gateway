"use strict";

const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => Array.from(document.querySelectorAll(selector));

let currentPair = null;

async function getJSON(url, options) {
  const response = await fetch(url, options);
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body?.error?.message || `HTTP ${response.status}`);
  return body;
}

function fmt(value) {
  if (value === null || value === undefined) return "undefined";
  if (typeof value === "number") return Number.isInteger(value) ? value : value.toFixed(4);
  return String(value);
}

function pct(value) {
  return value === null || value === undefined ? "undefined" : `${(value * 100).toFixed(1)}%`;
}

function esc(text) {
  const div = document.createElement("div");
  div.textContent = text ?? "";
  return div.innerHTML;
}

function showTab(name) {
  $$("#tabs button").forEach((button) => button.classList.toggle("active", button.dataset.tab === name));
  $$(".tab-panel").forEach((panel) => panel.classList.toggle("active", panel.id === `tab-${name}`));
}

$$("#tabs button").forEach((button) => {
  button.addEventListener("click", () => {
    showTab(button.dataset.tab);
    if (button.dataset.tab === "dashboard") loadDashboard();
    if (button.dataset.tab === "decision") loadDecision();
    if (button.dataset.tab === "ops") loadOps();
  });
});

// ---- blind review -----------------------------------------------------
function renderSide(letter, side) {
  $(`#answer-${letter}`).textContent = side.response || "";
  const tools = $(`#tools-${letter}`);
  const pre = tools.querySelector("pre");
  if (side.tool_calls && side.tool_calls.length) {
    pre.textContent = JSON.stringify(side.tool_calls, null, 2);
    tools.classList.remove("hidden");
  } else {
    tools.classList.add("hidden");
  }
}

async function loadPair() {
  const status = $("#review-status");
  status.textContent = "";
  try {
    const body = await getJSON("/api/review/next");
    currentPair = body.pair;
    if (!currentPair) {
      $("#review-card").classList.add("hidden");
      $("#review-empty").classList.remove("hidden");
      return;
    }
    $("#review-empty").classList.add("hidden");
    $("#review-card").classList.remove("hidden");
    $("#pair-task").textContent = currentPair.task_type;
    $("#pair-id").textContent = `pair ${currentPair.pair_id.slice(0, 8)}`;
    $("#pair-prompt").textContent = currentPair.prompt;
    renderSide("a", currentPair.a);
    renderSide("b", currentPair.b);
    $("#reason").value = "";
    $("#relationship").value = "same";
    $$('input[type="radio"][value="yes"]').forEach((input) => (input.checked = true));
  } catch (error) {
    status.textContent = error.message;
  }
}

$("#refresh-pair").addEventListener("click", loadPair);

$("#submit-review").addEventListener("click", async () => {
  if (!currentPair) return;
  const status = $("#review-status");
  const payload = {
    reviewer: $("#reviewer").value || "reviewer",
    a_acceptable: document.querySelector('input[name="a_ok"]:checked').value === "yes",
    b_acceptable: document.querySelector('input[name="b_ok"]:checked').value === "yes",
    same_or_different: $("#relationship").value,
    reason: $("#reason").value,
  };
  try {
    await getJSON(`/api/review/${currentPair.pair_id}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    status.textContent = "Review saved.";
    setTimeout(loadPair, 350);
  } catch (error) {
    status.textContent = error.message;
  }
});

// ---- dashboard --------------------------------------------------------
function taskQuery(prefix) {
  const task = $(`#${prefix}-task`)?.value || "";
  const run = $(`#${prefix}-run`)?.value || "live";
  const params = new URLSearchParams({ run_id: run });
  if (task) params.set("task_type", task);
  return params.toString();
}

async function loadDashboard() {
  try {
    const body = await getJSON(`/api/dashboard?${taskQuery("dash")}`);
    const metrics = body.metrics;
    const production = metrics.production;
    const candidate = metrics.candidate;
    const cards = [
      ["Reviewed pairs", fmt(metrics.pairs.reviewed)],
      ["Disagreement", pct(metrics.pairs.disagreement_rate)],
      ["Mean acceptability delta", fmt(metrics.paired_comparison.mean_acceptability_delta)],
      ["95% CI", `[${fmt(metrics.paired_comparison.bootstrap_ci.low)}, ${fmt(metrics.paired_comparison.bootstrap_ci.high)}]`],
    ];
    $("#dash-cards").innerHTML = cards
      .map(([label, value]) => `<div class="card"><span class="label">${esc(label)}</span><span class="value">${esc(value)}</span></div>`)
      .join("");
    const rows = [
      ["Calls", production.calls, candidate.calls],
      ["Failures", production.failed, candidate.failed],
      ["Timeouts", production.timeouts, candidate.timeouts],
      ["Spend (USD)", fmt(production.spend_usd), fmt(candidate.spend_usd)],
      ["Accepted answers", production.accepted_answers, candidate.accepted_answers],
      ["Cost / accepted (USD)", fmt(production.cost_per_accepted_usd), fmt(candidate.cost_per_accepted_usd)],
      ["p95 latency (ms)", fmt(production.latency_ms.p95), fmt(candidate.latency_ms.p95)],
      ["Mean slowest 5% (ms)", fmt(production.latency_ms.mean_slowest_5pct), fmt(candidate.latency_ms.mean_slowest_5pct)],
    ];
    $("#dash-table tbody").innerHTML = rows
      .map(([label, a, b]) => `<tr><td>${esc(label)}</td><td>${esc(a)}</td><td>${esc(b)}</td></tr>`)
      .join("");
    $("#task-table tbody").innerHTML = Object.entries(metrics.pairs.per_task_type)
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([task, block]) => `<tr><td>${esc(task)}</td><td>${block.pairs}</td><td>${block.reviewed}</td><td>${pct(block.disagreement_rate)}</td><td>${fmt(block.mean_delta)}</td></tr>`)
      .join("");
  } catch (error) {
    $("#dash-cards").innerHTML = `<div class="card error">${esc(error.message)}</div>`;
  }
}

$("#refresh-dashboard").addEventListener("click", loadDashboard);
$("#dash-task").addEventListener("change", loadDashboard);

// ---- decision ---------------------------------------------------------
async function loadDecision() {
  try {
    const report = await getJSON(`/api/decision?${taskQuery("decision")}`);
    const decision = report.decision;
    const banner = $("#decision-banner");
    banner.textContent = decision.decision;
    banner.className = `decision-banner ${decision.decision === "REPLACE" ? "good" : decision.decision === "DO NOT REPLACE" ? "bad" : "warn"}`;
    $("#decision-reasons").innerHTML = decision.reasons.map((reason) => `<li>${esc(reason)}</li>`).join("");
    $("#check-table tbody").innerHTML = Object.entries(decision.checks)
      .map(([name, check]) => {
        const value = check.value ?? check.ci_low ?? (check.missing ? check.missing.join(", ") : "");
        const threshold = check.threshold ?? check.noninferiority_margin ?? "";
        return `<tr><td>${esc(name)}</td><td>${esc(fmt(value))}</td><td>${esc(fmt(threshold))}</td><td class="${check.pass ? "pass" : "fail"}">${check.pass ? "pass" : "fail"}</td></tr>`;
      })
      .join("");
    $("#manifest").textContent = JSON.stringify(report.manifest, null, 2);
    const query = taskQuery("decision");
    $("#export-json").href = `/api/report?format=json&${query}`;
    $("#export-md").href = `/api/report?format=md&${query}`;
  } catch (error) {
    $("#decision-banner").textContent = error.message;
  }
}

$("#refresh-decision").addEventListener("click", loadDecision);
$("#decision-task").addEventListener("change", loadDecision);

// ---- ops --------------------------------------------------------------
async function loadOps() {
  try {
    const status = await getJSON("/api/admin/status");
    $("#kill-state").textContent = status.shadow_enabled ? "ENABLED" : "KILLED";
    $("#kill-state").className = `big-state ${status.shadow_enabled ? "good" : "bad"}`;
    $("#queue-dropped").textContent = status.queue_dropped;
    $("#audit-table tbody").innerHTML = status.audit
      .map((row) => `<tr><td>${esc(row.ts)}</td><td>${esc(row.kind)}</td><td class="mono">${esc(row.detail_json)}</td></tr>`)
      .join("");
  } catch (error) {
    $("#kill-state").textContent = error.message;
  }
}

$("#refresh-ops").addEventListener("click", loadOps);
$("#toggle-kill").addEventListener("click", async () => {
  const enabled = $("#kill-state").textContent !== "ENABLED";
  await getJSON("/api/admin/kill-switch", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ enabled }),
  });
  loadOps();
});

loadPair();
