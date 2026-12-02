"use strict";

const byId = (id) => document.getElementById(id);
const api = "/api/v1/training";
const pendingStatuses = new Set(["queued", "running", "cancelling"]);
const phaseLabels = {
  scanning: "Checking dataset folders",
  extracting_train: "Extracting training features",
  training: "Fitting the candidate model",
  extracting_test: "Extracting test features",
  evaluating: "Comparing models on the test set",
  exporting: "Saving the model and test report",
};
const statusLabels = {
  queued: "Preparing training",
  running: "Training",
  cancelling: "Cancelling training",
  completed: "Training completed",
  failed: "Training failed",
  cancelled: "Training cancelled",
  interrupted: "Training interrupted",
};
const metrics = [
  ["AI detection rate", "ai_detection_rate_of_comparable_ai", "ai_detection_rate_of_comparable_ai_denominator"],
  ["Human false positive rate", "false_positive_rate_of_comparable_human", "false_positive_rate_of_comparable_human_denominator"],
  ["Decision coverage", "decision_coverage_of_completed", "completed"],
  ["Correct decisions across all test songs", "correct_decisions_of_all_inputs", "total"],
];
const aiRate = metrics[0][1];
const percent = new Intl.NumberFormat("en", { style: "percent", maximumFractionDigits: 1 });
let workspace = null;
let currentJob = null;
let reportJobId = null;
let reportRequest = 0;
let refreshing = false;
let polling = false;
let commandPending = false;

class RequestError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

async function request(path, options = {}) {
  const response = await fetch(path, {
    cache: "no-store",
    signal: AbortSignal.timeout(6000),
    ...options,
  });
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = body?.detail;
    const message = typeof detail === "string" ? detail : detail?.message;
    throw new RequestError(message || `The training service returned HTTP ${response.status}.`, response.status);
  }
  if (!body) throw new Error("The training service did not return readable data.");
  return body;
}

function setMessage(id, message = "") {
  const element = byId(id);
  message ||= "";
  if (element.textContent !== message) element.textContent = message;
  element.hidden = !message;
}

function shortModel(id) {
  return `Trained model ${id.slice(0, 8)}`;
}

function activeModelId() {
  return workspace?.active_model_id || "builtin";
}

function jobInProgress() {
  return pendingStatuses.has(currentJob?.status);
}

function jobPath(id) {
  return `${api}/jobs/${encodeURIComponent(id)}`;
}

function artifactPath(id, name) {
  return `${jobPath(id)}/artifacts/${name}`;
}

function jobError(job) {
  return typeof job.error === "string" ? job.error : job.error?.message;
}

function renderControls() {
  const allowed = Boolean(workspace && !commandPending);
  const inProgress = jobInProgress();
  byId("open-dataset").disabled = !allowed;
  byId("start-training").disabled = !allowed || inProgress;
  byId("cancel-training").hidden = !inProgress;
  byId("cancel-training").disabled = !allowed || currentJob?.status === "cancelling";
  byId("restore-builtin").hidden = activeModelId() === "builtin" && !workspace?.warning;
  byId("restore-builtin").disabled = !allowed || inProgress;
  byId("activate-model").disabled = !allowed || inProgress || !reportJobId || activeModelId() === reportJobId;
  byId("activate-model").textContent = reportJobId && activeModelId() === reportJobId ? "Model in use" : "Use this model";
}

function renderActiveModel() {
  const active = activeModelId();
  byId("training-active-model").textContent = active === "builtin" ? "Built-in model" : shortModel(active);
  setMessage("training-model-warning", workspace?.warning);
  renderControls();
}

function renderJob(job) {
  currentJob = job;
  byId("training-progress").hidden = !job;
  if (job) {
    const progress = byId("training-progress-bar");
    const inProgress = jobInProgress();
    const phase = job.status === "running" && phaseLabels[job.phase] ? phaseLabels[job.phase] : statusLabels[job.status] || "Training status unavailable";
    const hasCounts = inProgress && Number.isInteger(job.total) && job.total > 0 && Number.isInteger(job.completed);
    const unit = job.phase === "training" ? " iterations" : job.phase === "exporting" ? "" : " songs";
    const label = hasCounts ? `${phase} · ${job.completed} of ${job.total}${unit}` : phase;
    setMessage("training-stage", label);
    setMessage("training-run-issue", jobError(job));
    progress.hidden = !inProgress;
    if (hasCounts) {
      progress.max = job.total;
      progress.value = job.completed;
    } else {
      progress.removeAttribute("value");
    }
  }
  renderControls();
}

function renderHistory() {
  const history = workspace.jobs;
  byId("training-history-empty").hidden = history.length > 0;
  const rows = history.map((job) => {
    const row = document.createElement("li");
    row.className = "track-row";
    const info = document.createElement("div");
    info.className = "track-info";
    const name = document.createElement("strong");
    name.className = "track-name";
    name.textContent = job.status === "completed" ? shortModel(job.id) : statusLabels[job.status] || "Training run";
    const detail = document.createElement("span");
    detail.className = "track-detail";
    const timestamp = new Date(job.created_at);
    if (!Number.isNaN(timestamp.valueOf())) {
      detail.textContent = timestamp.toLocaleString();
      if (job.id === activeModelId()) detail.textContent += " · In use";
    }
    info.append(name, detail);
    const errorMessage = jobError(job);
    if (errorMessage) {
      const error = document.createElement("span");
      error.className = "track-error";
      error.textContent = errorMessage;
      info.append(error);
    }
    row.append(info);
    if (job.status === "completed") {
      const view = document.createElement("button");
      view.className = "small-button";
      view.type = "button";
      view.dataset.reportId = job.id;
      view.textContent = "View report";
      view.setAttribute("aria-label", `View report for ${shortModel(job.id)}`);
      view.setAttribute("aria-controls", "training-report");
      view.addEventListener("click", () => void loadReport(job.id, { reveal: true }));
      row.append(view);
    }
    return row;
  });
  byId("training-history-list").replaceChildren(...rows);
}

function addCell(row, text, { heading = false, count } = {}) {
  const cell = document.createElement(heading ? "th" : "td");
  if (heading) cell.scope = "row";
  cell.textContent = text;
  if (Number.isInteger(count) && count >= 0) {
    const samples = document.createElement("small");
    samples.textContent = `n = ${count}`;
    cell.append(samples);
  }
  row.append(cell);
}

function percentage(value) {
  return Number.isFinite(value) ? percent.format(value) : "N/A";
}

function difference(value) {
  if (!Number.isFinite(value)) return "N/A";
  const points = Math.round(value * 1000) / 10;
  const sign = points > 0 ? "+" : "";
  return `${sign}${points.toFixed(1)} pp`;
}

function aiComparisonRows(groups) {
  return groups.map(([name, group]) => {
    const row = document.createElement("tr");
    const counts = group.baseline?.metrics?.[metrics[0][2]];
    addCell(row, name, { heading: true });
    addCell(row, Number.isInteger(counts) ? String(counts) : "—");
    addCell(row, percentage(group.baseline?.metrics?.[aiRate]));
    addCell(row, percentage(group.candidate?.metrics?.[aiRate]));
    addCell(row, difference(group.delta?.[aiRate]));
    return row;
  });
}

function renderReport(report, id) {
  byId("training-report-model").textContent = shortModel(id);
  const baseline = report.baseline;
  const candidate = report.candidate;
  const total = baseline.total;
  const first = Number.isInteger(total) ? `${total} eligible test ${total === 1 ? "song" : "songs"}` : "Test dataset";
  const comparison = Number.isInteger(baseline.completed) && Number.isInteger(candidate.completed)
    ? ` · Analyzed by built-in ${baseline.completed} · Analyzed by trained ${candidate.completed}`
    : "";
  byId("training-report-summary").textContent = first + comparison;
  setMessage("training-report-warning", (report.warnings || []).filter((warning) => typeof warning === "string").join(" "));
  const { comparable, correct_gains: gains, correct_losses: losses } = report.paired_outcomes || {};
  const hasPairedOutcomes = [comparable, gains, losses].every(Number.isInteger);
  setMessage("training-paired-outcomes", hasPairedOutcomes
    ? `Across ${comparable} paired results, the trained model was newly correct on ${gains} and lost ${losses} previously correct decisions.`
    : "");

  const rows = metrics.map(([label, key, denominator]) => {
    const row = document.createElement("tr");
    addCell(row, label, { heading: true });
    for (const model of [baseline, candidate]) {
      addCell(row, percentage(model.metrics?.[key]), { count: model.metrics?.[denominator] ?? model[denominator] });
    }
    addCell(row, difference(report.delta?.[key]));
    return row;
  });
  byId("training-metrics").replaceChildren(...rows);
  const cohortLabels = { new: "New generators", known: "Known generators" };
  const cohorts = aiComparisonRows(
    Object.entries(report.by_cohort || {}).map(([key, group]) => [cohortLabels[key] || key, group]),
  );
  const generators = aiComparisonRows(Object.entries(report.by_generator || {}));
  byId("training-cohorts").replaceChildren(...cohorts);
  byId("training-generators").replaceChildren(...generators);
  byId("training-generator-section").hidden = cohorts.length + generators.length === 0;

  const notes = (report.limitations || []).filter((note) => typeof note === "string").map((note) => {
    const item = document.createElement("li");
    item.textContent = note;
    return item;
  });
  byId("training-limitations").replaceChildren(...notes);
  byId("training-limitations-section").hidden = notes.length === 0;
  for (const [anchor, file] of [
    ["comparison-json", "comparison.json"], ["comparison-csv", "comparison.csv"],
    ["candidate-onnx", "model.onnx"], ["candidate-metadata", "model.json"],
  ]) byId(anchor).href = artifactPath(id, file);
}

async function loadReport(id, { reveal = false } = {}) {
  const sequence = ++reportRequest;
  try {
    const report = await request(artifactPath(id, "comparison.json"));
    if (sequence !== reportRequest) return;
    if (!report.baseline || !report.candidate) throw new Error("The saved test report is incomplete.");
    renderReport(report, id);
    reportJobId = id;
    byId("training-report").hidden = false;
    setMessage("training-error");
    setMessage("training-selection-feedback");
    renderControls();
    if (reveal) byId("report-title").focus();
  } catch (error) {
    if (sequence === reportRequest) setMessage("training-error", `Could not open the test report. ${error.message}`);
  }
}

async function loadWorkspace() {
  if (refreshing) return;
  refreshing = true;
  byId("training-retry").disabled = true;
  try {
    const state = await request(api);
    if (!Array.isArray(state.jobs) || typeof state.dataset_path !== "string") {
      throw new Error("The training workspace data is incomplete.");
    }
    workspace = state;
    byId("dataset-path").textContent = state.dataset_path;
    byId("training-workspace").hidden = false;
    byId("training-connection").hidden = true;
    renderActiveModel();
    renderHistory();
    const latest = state.jobs.find((job) => pendingStatuses.has(job.status)) || state.jobs[0];
    renderJob(latest);
    const latestComplete = state.jobs.find((job) => job.status === "completed");
    if (latestComplete && !reportJobId) await loadReport(latestComplete.id);
  } catch (error) {
    const unavailable = error.status === 404 || error.status === 403;
    if (workspace && !unavailable) {
      setMessage("training-error", `Could not refresh the training workspace. ${error.message}`);
    } else {
      workspace = null;
      currentJob = null;
      byId("training-workspace").hidden = true;
      byId("training-connection").hidden = false;
      setMessage("training-connection-message", unavailable
        ? "Open AI Song Detection from its desktop launcher to use local training."
        : `Could not connect to the training workspace. ${error.message}`);
      byId("training-retry").hidden = unavailable;
    }
  } finally {
    refreshing = false;
    byId("training-retry").disabled = false;
  }
}

async function pollJob() {
  if (!jobInProgress() || polling || refreshing || commandPending) return;
  polling = true;
  const previous = currentJob;
  try {
    const job = await request(jobPath(previous.id));
    if (currentJob !== previous || commandPending) return;
    setMessage("training-error");
    renderJob(job);
    if (!jobInProgress()) {
      await loadWorkspace();
      if (job.status === "completed" && reportJobId !== job.id) await loadReport(job.id);
    }
  } catch (error) {
    if (currentJob === previous && !commandPending) {
      if (error.status === 404) {
        await loadWorkspace();
        setMessage("training-error", error.message);
      } else {
        setMessage("training-error", `Training status is unavailable. Reconnecting… ${error.message}`);
      }
    }
  } finally {
    polling = false;
  }
}

async function runAction(path, onSuccess, errorPrefix, feedback = "training-error") {
  if (!workspace || commandPending) return;
  commandPending = true;
  renderControls();
  setMessage("training-error");
  setMessage("training-feedback");
  setMessage("training-selection-feedback");
  try {
    await onSuccess(await request(path, { method: "POST", signal: AbortSignal.timeout(12000) }));
  } catch (error) {
    await loadWorkspace();
    setMessage(feedback, `${errorPrefix} ${error.message}`);
  } finally {
    commandPending = false;
    renderControls();
  }
}

function activateModel(id) {
  const feedback = id === "builtin" ? "training-feedback" : "training-selection-feedback";
  return runAction(`${api}/models/${encodeURIComponent(id)}/activate`, async () => {
    await loadWorkspace();
    if (activeModelId() === id) {
      setMessage(feedback, id === "builtin" ? "The built-in model is in use." : "New detection requests will use this model.");
    }
  }, "Could not switch models.", feedback);
}

byId("training-retry").addEventListener("click", loadWorkspace);
byId("open-dataset").addEventListener("click", () => void runAction(
  `${api}/open-dataset`,
  () => setMessage("training-feedback", "Dataset folder opened."),
  "Could not open the dataset folder.",
));
byId("start-training").addEventListener("click", () => void runAction(
  `${api}/jobs`,
  (job) => renderJob(job),
  "Could not start training.",
));
byId("cancel-training").addEventListener("click", () => {
  if (!jobInProgress()) return;
  void runAction(`${jobPath(currentJob.id)}/cancel`, async (job) => {
    renderJob(job);
    if (!jobInProgress()) await loadWorkspace();
  }, "Could not cancel training.");
});
byId("activate-model").addEventListener("click", () => {
  if (reportJobId) void activateModel(reportJobId);
});
byId("restore-builtin").addEventListener("click", () => void activateModel("builtin"));
window.addEventListener("focus", () => { if (workspace && !jobInProgress() && !commandPending) void loadWorkspace(); });
window.addEventListener("pageshow", (event) => { if (event.persisted && !commandPending) void loadWorkspace(); });
setInterval(() => void pollJob(), 1200);
void loadWorkspace();
