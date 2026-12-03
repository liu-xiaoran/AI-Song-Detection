"use strict";

const byId = (id) => document.getElementById(id);
const api = "/api/v1/training";
const pendingStatuses = new Set(["queued", "running", "cancelling"]);
const datasetFolders = [["train", "human"], ["train", "ai"], ["test", "human"], ["test", "ai"]];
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
const humanFalsePositiveRate = metrics[1][1];
const percent = new Intl.NumberFormat("en", { style: "percent", maximumFractionDigits: 1 });
const perSongPageSize = 20;
const expectedAssessment = { ai: "likely_ai_generated", human: "likely_human_created" };
const assessmentLabels = {
  likely_ai_generated: "Likely AI-generated",
  likely_human_created: "Likely human-created",
  uncertain: "Uncertain",
};
const knownCohortWarning = /\bknown[- ]generator cohort\b/i;
let workspace = null;
let currentJob = null;
let reportJobId = null;
let reportRequest = 0;
let refreshing = false;
let polling = false;
let commandPending = false;
let loadingDatasetCounts = false;
let reportSongs = [];
let filteredSongs = [];
let songPage = 0;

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

function fileIssueRows(job) {
  const issues = job?.error?.issues;
  if (job?.status !== "failed" || !Array.isArray(issues)) return [];
  return issues
    .filter((issue) => typeof issue?.path === "string" && typeof issue.message === "string")
    .map((issue) => {
      const row = document.createElement("li");
      const path = document.createElement("code");
      path.textContent = issue.path;
      const message = document.createElement("span");
      message.textContent = issue.message;
      row.append(path, message);
      return row;
    });
}

async function loadDatasetCounts() {
  if (!workspace || loadingDatasetCounts) return;
  loadingDatasetCounts = true;
  const refresh = byId("refresh-dataset");
  refresh.disabled = true;
  byId("dataset-counts").setAttribute("aria-busy", "true");
  setMessage("dataset-counts-status", "Checking folder counts…");
  let counts;
  try {
    const data = await request(`${api}/dataset`);
    const values = datasetFolders.map(([split, label]) => data.counts?.[split]?.[label]);
    if (values.every((count) => Number.isSafeInteger(count) && count >= 0)) counts = values;
  } catch {
    // Counts are advisory. The training request validates the dataset independently.
  } finally {
    datasetFolders.forEach(([split, label], index) => {
      const count = counts?.[index];
      byId(`count-${split}-${label}`).textContent =
        count === undefined ? "—" : `${count} ${count === 1 ? "file" : "files"}`;
    });
    setMessage("dataset-counts-status", counts ? "" : "Folder counts are unavailable. Try refreshing them.");
    byId("dataset-counts").setAttribute("aria-busy", "false");
    refresh.disabled = !workspace;
    loadingDatasetCounts = false;
  }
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
  const issues = fileIssueRows(job);
  byId("training-file-issues").hidden = issues.length === 0;
  byId("training-file-issue-list").replaceChildren(...issues);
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
    const issues = fileIssueRows(job);
    if (issues.length) {
      const details = document.createElement("details");
      details.className = "training-file-issues";
      const summary = document.createElement("summary");
      summary.textContent = "Files to check";
      const list = document.createElement("ul");
      list.append(...issues);
      details.append(summary, list);
      info.append(details);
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

function addCell(row, text, { heading = false, count, detail } = {}) {
  const cell = document.createElement(heading ? "th" : "td");
  if (heading) cell.scope = "row";
  cell.textContent = text;
  const note = Number.isInteger(count) && count >= 0 ? `n = ${count}` : detail;
  if (note) {
    const extra = document.createElement("small");
    extra.textContent = note;
    cell.append(extra);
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

function songRegressed(song) {
  const expected = expectedAssessment[song.label];
  const baseline = song.baseline;
  const candidate = song.candidate;
  return !song.excluded
    && !baseline?.error && baseline?.assessment === expected
    && !candidate?.error && Object.hasOwn(assessmentLabels, candidate?.assessment)
    && candidate.assessment !== expected;
}

function songAnalysisFailed(song) {
  return !song.excluded && Boolean(song.baseline?.error || song.candidate?.error);
}

function addSongOutcome(row, outcome, excluded) {
  let result = assessmentLabels[outcome?.assessment] || "Unavailable";
  if (excluded) result = "Excluded";
  else if (outcome?.error) result = "Failed";
  addCell(row, result, { detail: outcome?.error });
}

function renderSongPage() {
  const start = songPage * perSongPageSize;
  const end = Math.min(start + perSongPageSize, filteredSongs.length);
  const rows = filteredSongs.slice(start, end).map((song) => {
    const row = document.createElement("tr");
    const parts = song.path.split("/");
    const filename = parts.pop();
    addCell(row, filename, { heading: true, detail: parts.join("/") });
    addCell(row, song.label === "human" ? "Human-created" : "AI-generated");
    addSongOutcome(row, song.baseline, song.excluded);
    addSongOutcome(row, song.candidate, song.excluded);
    return row;
  });
  byId("training-song-rows").replaceChildren(...rows);
  byId("training-song-table").hidden = rows.length === 0;
  byId("training-song-pages").hidden = filteredSongs.length <= perSongPageSize;
  byId("training-song-prev").disabled = start === 0;
  byId("training-song-next").disabled = end === filteredSongs.length;
  setMessage("training-song-status", rows.length
    ? `Showing ${start + 1}–${end} of ${filteredSongs.length} records.`
    : "No test songs match this filter.");
}

function updateSongFilter() {
  const filter = byId("training-song-filter").value;
  const predicate = { regressions: songRegressed, failed: songAnalysisFailed }[filter];
  filteredSongs = predicate ? reportSongs.filter(predicate) : reportSongs;
  songPage = 0;
  renderSongPage();
}

function summaryCount(summary, metric) {
  const counts = summary[metric];
  const values = [counts?.human, counts?.ai];
  return values.every((count) => Number.isSafeInteger(count) && count >= 0)
    ? String(values[0] + values[1])
    : "N/A";
}

function renderActivationSummary(report, coverageWarning) {
  const { baseline, candidate, by_cohort: cohorts } = report;
  const builtInRate = percentage(baseline.metrics?.[humanFalsePositiveRate]);
  const trainedRate = percentage(candidate.metrics?.[humanFalsePositiveRate]);
  byId("training-activation-fpr").textContent = `${builtInRate} → ${trainedRate}`;
  for (const metric of ["uncertain", "failed"]) {
    byId(`training-activation-${metric}`).textContent =
      `${summaryCount(baseline, metric)} → ${summaryCount(candidate, metric)}`;
  }
  if (!coverageWarning) {
    if (!cohorts) coverageWarning = "Known-generator coverage is unavailable in this report.";
    else if (!(cohorts.known?.baseline?.completed > 0)) {
      coverageWarning = "The test split has no usable songs labeled as a known generator cohort.";
    }
  }
  setMessage("training-activation-known", coverageWarning);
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
  const warnings = (report.warnings || []).filter((warning) => typeof warning === "string");
  const coverageWarning = warnings.find((warning) => knownCohortWarning.test(warning));
  setMessage("training-report-warning", warnings.filter((warning) => warning !== coverageWarning).join(" "));
  renderActivationSummary(report, coverageWarning);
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
  reportSongs = (Array.isArray(report.records) ? report.records : [])
    .filter((song) => typeof song?.path === "string" && Object.hasOwn(expectedAssessment, song?.label));
  byId("training-songs").hidden = reportSongs.length === 0;
  byId("training-song-filter").value = "regressions";
  updateSongFilter();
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
    void loadDatasetCounts();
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
byId("refresh-dataset").addEventListener("click", loadDatasetCounts);
byId("training-song-filter").addEventListener("change", updateSongFilter);
for (const [button, offset] of [["training-song-prev", -1], ["training-song-next", 1]]) {
  byId(button).addEventListener("click", () => {
    if (byId(button).disabled) return;
    songPage += offset;
    renderSongPage();
  });
}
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
