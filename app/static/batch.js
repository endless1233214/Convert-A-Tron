"use strict";

const get = id => document.getElementById(id);
const root = document.querySelector(".batch-app");
const limits = root.dataset;
const api = "/api/queue";
const MiB = 1024 * 1024;
const filesInput = get("batch-files");
const uploadForm = get("batch-upload");
const uploadProgress = get("upload-progress");
const summary = get("batch-summary");
const shared = get("shared-output");
const apply = get("apply-output");
const schedule = get("schedule-batch");
const cancelBatch = get("cancel-batch");
const history = get("batch-history");
const jobList = get("batch-jobs");
const states = {
  uploaded: "Waiting to identify", identifying: "Identifying", ready: "Choose an output",
  queued: "Queued", running: "Converting", completed: "Ready to download",
  failed: "Failed", cancelled: "Cancelled", interrupted: "Interrupted", expired: "Expired",
};
const failures = {
  unknown: "The file type could not be identified.",
  unsupported: "The file or its contents are unsupported.",
  malformed: "The file could not be read.",
  ambiguous: "The file matches more than one format.",
  encrypted: "Encrypted files need to be decrypted before uploading.",
  unavailable: "The identification engine is unavailable.",
  no_direct_edge: "There are no compatible outputs for this file.",
  capability_changed: "The selected conversion is no longer available.",
  timeout: "The job exceeded its processing time limit.",
  storage_exhausted: "There was insufficient workspace or result storage.",
  retained_input_integrity: "The retained input could not be verified.",
  conversion_retry_exhausted: "The authorized retry was interrupted.",
  probe_retry_exhausted: "Identification was interrupted again.",
};
const cancellable = new Set(["uploaded", "identifying", "ready", "queued", "running", "interrupted"]);
const active = new Set(["uploaded", "identifying", "queued", "running"]);
const reconnecting = "Status temporarily unavailable. Reconnecting automatically.";
const labels = new Map();
const selections = new Map();
const rows = new Map();
let selectedFiles = [];
let current = null;
let pendingUpload = null;
let unconfirmedIntake = null;
let uploading = false;
let mutating = false;
let previewing = false;
let historyRefresh = null;
let statusRequest = null;
let statusTimer = null;
let refreshAfterRequest = false;

function element(tag, content, className) {
  const node = document.createElement(tag);
  if (content) node.textContent = content;
  if (className) node.className = className;
  return node;
}

function announce(message) {
  const node = get("batch-feedback");
  node.hidden = !message;
  node.textContent = message;
}

class RequestError extends Error {
  constructor(status, body = {}, retryAfter = null) {
    super(body.detail || (status ? "Request failed (" + status + ")." : "The connection was interrupted."));
    this.status = status;
    this.jobs = body.jobs || {};
    this.retryAfter = Number(retryAfter) || 0;
  }
}

async function request(path, options) {
  const response = await fetch(path, {cache: "no-store", signal: AbortSignal.timeout(12000), ...options});
  let data;
  if (![204, 304].includes(response.status)) {
    try {
      data = await response.json();
    } catch {
      data = {};
    }
  }
  if (!response.ok && response.status !== 304) {
    throw new RequestError(response.status, data, response.headers.get("Retry-After"));
  }
  return {data, etag: response.headers.get("ETag")};
}

function ownerPath(owner) {
  return api + "/owners/" + owner;
}

function dateTime(seconds) {
  return new Date(seconds * 1000).toLocaleString([], {dateStyle: "medium", timeStyle: "short"});
}

async function loadOwners() {
  return (await request(api + "/sessions")).data.owners;
}

async function ensureOwner() {
  const establish = async () => {
    const authorized = await loadOwners();
    if (current && authorized.includes(current.owner)) return current.owner;
    if (authorized.length) return authorized[0];
    const {data} = await request(api + "/sessions", {method: "POST", headers: {"X-Queue-Request": "1"}});
    return data.owner;
  };
  return navigator.locks ? navigator.locks.request("convert-a-tron-session", establish) : establish();
}

function updateUpload() {
  get("batch-submit").disabled = uploading || !selectedFiles.length;
  filesInput.disabled = uploading;
  get("upload-stop").hidden = !pendingUpload;
  const list = get("batch-staged");
  list.hidden = !selectedFiles.length;
  list.replaceChildren(...selectedFiles.map(file => element("li", file.name)));
}

function chooseFiles(files) {
  if (uploading) return;
  unconfirmedIntake = null;
  selectedFiles = [];
  const list = Array.from(files);
  if (list.length > Number(limits.maxFiles)) {
    announce("Choose up to " + limits.maxFiles + " files per upload.");
  } else if (list.some(file => file.size > Number(limits.maxFile) * MiB)) {
    announce("A selected file exceeds the " + limits.maxFile + " MiB per-file limit.");
  } else if (list.reduce((total, file) => total + file.size, 0) >= Number(limits.maxRequest) * MiB) {
    announce("The selected files leave insufficient room within the multipart upload limit.");
  } else {
    selectedFiles = list;
    announce("");
  }
  updateUpload();
}

function upload(target, key) {
  const data = new FormData();
  for (const file of selectedFiles) data.append("files", file);
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", target);
    xhr.timeout = (Number(limits.uploadTimeout) + 15) * 1000;
    xhr.setRequestHeader("X-Queue-Request", "1");
    xhr.setRequestHeader("Idempotency-Key", key);
    xhr.setRequestHeader("X-File-Count", String(selectedFiles.length));
    xhr.upload.onprogress = event => {
      if (event.lengthComputable && event.total > 0) {
        uploadProgress.max = event.total;
        uploadProgress.value = event.loaded;
      }
    };
    xhr.onload = () => {
      let body;
      try { body = JSON.parse(xhr.responseText); } catch { body = {}; }
      if (xhr.status === 202 && body.batch) resolve(body);
      else if (xhr.status === 409 && ["receiving", "failed"].includes(body.status)) {
        reject(new RequestError(0));
      } else reject(new RequestError(xhr.status, body));
    };
    xhr.onerror = xhr.ontimeout = xhr.onabort = () => reject(new RequestError(0));
    pendingUpload = xhr;
    updateUpload();
    xhr.send(data);
  });
}

async function checkOperation(owner, key, method, kind, target, retryMissing = false) {
  for (const delay of [0, 300, 900, 1800]) {
    if (delay) await new Promise(resolve => setTimeout(resolve, delay));
    try {
      const {data} = await request(ownerPath(owner) + "/operations", {headers: {
        "Idempotency-Key": key,
        "X-Operation-Method": method,
        "X-Operation-Kind": kind,
        "X-Operation-Target": target,
      }});
      if (data.status !== "receiving") return data;
    } catch (error) {
      if (error.status === 404 && !retryMissing) return null;
      if (error.status && error.status !== 404 && error.status < 500) throw error;
    }
  }
  return null;
}

async function submitUpload(event) {
  event.preventDefault();
  if (!selectedFiles.length || uploading) return;
  uploading = true;
  updateUpload();
  announce("Opening your upload session.");
  try {
    const owner = unconfirmedIntake?.owner || await ensureOwner();
    const target = ownerPath(owner) + "/batches";
    const key = unconfirmedIntake?.key || crypto.randomUUID();
    uploadProgress.removeAttribute("value");
    uploadProgress.hidden = false;
    announce("Uploading selected files.");
    let receipt;
    try {
      // Retrying the same selection keeps its original intake identity.
      if (unconfirmedIntake) receipt = await checkOperation(owner, key, "POST", "intake", target);
      if (!receipt) receipt = await upload(target, key);
    } catch (error) {
      if (error.status && error.status < 500) {
        unconfirmedIntake = null;
        throw error;
      }
      unconfirmedIntake = {owner, key};
      pendingUpload = null;
      updateUpload();
      announce("Checking whether the server received the upload.");
      receipt = await checkOperation(owner, key, "POST", "intake", target, true);
    }
    if (receipt?.status === "failed") {
      unconfirmedIntake = null;
      throw new Error("The upload was interrupted. Submit the selected files again to start a new upload.");
    }
    if (!receipt?.batch) {
      throw new Error("The upload could not be confirmed. Submit the same selection to retry safely.");
    }
    unconfirmedIntake = null;
    selectedFiles = [];
    filesInput.value = "";
    openBatch(owner, receipt.batch);
    announce("Files received. Identification runs in the background.");
    await refreshHistory();
  } catch (error) {
    announce(error.message);
  } finally {
    uploading = false;
    pendingUpload = null;
    uploadProgress.hidden = true;
    updateUpload();
  }
}

function refreshHistory() {
  if (!historyRefresh) {
    historyRefresh = loadHistory().catch(error => announce(error.message))
      .finally(() => { historyRefresh = null; });
  }
  return historyRefresh;
}

async function loadHistory() {
  const authorized = await loadOwners();
  if (current && !authorized.includes(current.owner)) {
    closeBatch();
    announce("This browser session has expired. Upload new files to start again.");
  }
  const batches = [];
  for (const owner of authorized) {
    try {
      const {data} = await request(ownerPath(owner) + "/batches");
      batches.push(...data.batches.filter(batch => batch.count).map(batch => ({...batch, owner})));
    } catch (error) {
      if (error.status !== 404) throw error;
    }
  }
  batches.sort((a, b) => b.created - a.created);
  history.replaceChildren(...batches.map(batch => {
    const entry = element("li");
    const button = element("button", batch.name || "Batch", "batch-secondary");
    button.type = "button";
    button.dataset.batch = batch.id;
    button.append(element("small", dateTime(batch.created) + " · " + batch.count + (batch.count === 1 ? " file" : " files")));
    button.addEventListener("click", () => {
      openBatch(batch.owner, batch.id);
      get("batch-title").focus();
    });
    entry.append(button);
    return entry;
  }));
  get("history-empty").hidden = Boolean(batches.length);
  if (!current && batches.length) openBatch(batches[0].owner, batches[0].id);
  markHistory();
}

function markHistory() {
  for (const button of history.querySelectorAll("button")) {
    if (button.dataset.batch === current?.id) button.setAttribute("aria-current", "true");
    else button.removeAttribute("aria-current");
  }
}

function closeBatch() {
  current = null;
  statusRequest?.abort();
  clearTimeout(statusTimer);
  selections.clear();
  rows.clear();
  jobList.replaceChildren();
  get("batch-empty").hidden = false;
  get("batch-controls").hidden = true;
  for (const control of jobList.querySelectorAll(".batch-options, select[id^=output-]")) {
    control.disabled = mutating;
  }
  get("batch-choices").hidden = true;
  markHistory();
}

function openBatch(owner, id) {
  if (current?.id === id) return;
  closeBatch();
  current = {owner, id, target: ownerPath(owner) + "/batches/" + id, etag: null, interval: 2000, jobs: []};
  get("batch-empty").hidden = true;
  get("batch-controls").hidden = false;
  shared.value = "";
  cancelBatch.disabled = true;
  summary.textContent = "Loading batch.";
  markHistory();
  queuePoll(true);
}

function queuePoll(now = false) {
  clearTimeout(statusTimer);
  if (!current) return;
  if (statusRequest) {
    refreshAfterRequest ||= now;
    return;
  }
  const interval = document.hidden ? Math.max(30000, current.interval) : current.interval;
  statusTimer = setTimeout(pollStatus, now ? 0 : interval + Math.random() * 300);
}

async function pollStatus() {
  const batch = current;
  if (!batch || statusRequest) return;
  const controller = new AbortController();
  statusRequest = controller;
  try {
    const headers = batch.etag ? {"If-None-Match": batch.etag} : {};
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(12000)]);
    const {data, etag} = await request(batch.target, {headers, signal});
    if (batch !== current) return;
    if (data) {
      batch.etag = etag;
      batch.jobs = data.jobs;
      renderBatch();
    }
    if (get("batch-feedback").textContent === reconnecting) announce("");
    batch.interval = batch.jobs.some(job => active.has(job.state)) ? 2000 : Math.min(batch.interval * 2, 30000);
  } catch (error) {
    if (batch !== current) return;
    if (error.status === 404) {
      const authorized = await loadOwners().catch(() => null);
      if (batch !== current) return;
      closeBatch();
      await refreshHistory();
      announce(authorized && !authorized.includes(batch.owner)
        ? "This browser session has expired. Upload new files to start again."
        : "This batch is unavailable. It may have expired.");
    } else {
      batch.interval = Math.min(60000, Math.max(batch.interval * 2, error.retryAfter * 1000 || 0));
      announce(reconnecting);
    }
  } finally {
    statusRequest = null;
    const immediate = refreshAfterRequest;
    refreshAfterRequest = false;
    queuePoll(immediate);
  }
}

function outputLabel(output) {
  return labels.get(output) || output.toUpperCase();
}

function renderBatch() {
  const jobs = current.jobs;
  const visible = new Set(jobs.map(job => job.id));
  for (const [id, row] of rows) {
    if (!visible.has(id)) {
      row.node.remove();
      rows.delete(id);
      selections.delete(id);
    }
  }
  for (const job of jobs) {
    const options = job.identification?.options || [];
    if (job.state !== "ready" || !options.some(edge => edge.id === selections.get(job.id)?.edge)) {
      selections.delete(job.id);
    }
    const signature = JSON.stringify(job);
    if (rows.get(job.id)?.signature === signature) continue;
    const node = createRow(job, options);
    if (rows.has(job.id)) rows.get(job.id).node.replaceWith(node);
    else jobList.append(node);
    rows.set(job.id, {node, signature});
  }
  const counts = new Map();
  for (const job of jobs) {
    const state = job.cancellation_pending ? "Cancelling" : states[job.state];
    counts.set(state, (counts.get(state) || 0) + 1);
  }
  const countsText = jobs.length ? [...counts].map(([state, count]) => count + " " + state.toLowerCase()).join(" · ") : "This batch has no retained jobs.";
  if (summary.textContent !== countsText) summary.textContent = countsText;
  renderControls();
}

function renderControls() {
  if (!current) return;
  const outputs = new Map();
  for (const job of current.jobs.filter(job => job.state === "ready")) {
    for (const {destination} of job.identification.options) {
      outputs.set(destination, (outputs.get(destination) || 0) + 1);
    }
  }
  const previous = shared.value;
  const signature = JSON.stringify([...outputs]);
  if (shared.dataset.outputs !== signature) {
    shared.dataset.outputs = signature;
    shared.replaceChildren(new Option("Choose a shared output", ""), ...[...outputs].sort().map(([id, count]) =>
      new Option(outputLabel(id) + " (" + count + " compatible)", id)));
    if (outputs.has(previous)) shared.value = previous;
  }
  get("batch-choices").hidden = outputs.size === 0;
  apply.disabled = mutating || previewing || !shared.value;
  schedule.disabled = mutating || previewing || selections.size === 0;
  cancelBatch.disabled = mutating || !current.jobs.some(job => cancellable.has(job.state) && !job.cancellation_pending);
  const applicable = outputs.get(shared.value) || 0;
  const ready = current.jobs.filter(job => job.state === "ready").length;
  get("shared-note").textContent = shared.value
    ? applicable + " of " + ready + " ready files can use this output."
    : "Choose individually below, or apply one output to its compatible files.";
}

function renderDetails(job) {
  const found = job.identification;
  if (!found) return "";
  const detail = found.characteristics;
  const values = [outputLabel(found.format)];
  if (detail.width && detail.height) values.push(detail.width + " × " + detail.height);
  if (detail.pages) values.push(detail.pages + (detail.pages === 1 ? " page" : " pages"));
  if (detail.frames > 1) values.push(detail.frames + (found.format === "tiff" ? " pages" : " frames"));
  if (detail.audio_codecs?.length) values.push("Audio " + detail.audio_codecs.join(", "));
  if (detail.video_codecs?.length) values.push("Video " + detail.video_codecs.join(", "));
  return values.join(" · ");
}

function createRow(job, options) {
  const node = element("li", "", "batch-job");
  const heading = element("div", "", "batch-heading");
  const name = job.name || "File";
  const phase = job.cancellation_pending ? "Cancelling"
    : job.phase === "finalizing" ? "Finalizing"
      : job.failure === "result_deleted" ? "Result deleted" : states[job.state];
  heading.append(element("h3", name), element("span", phase, "batch-state"));
  node.append(heading);
  const detail = renderDetails(job);
  if (detail) node.append(element("p", detail));
  if (job.identification?.warning) node.append(element("p", job.identification.warning, "batch-warning"));
  if (job.failure && !["interrupted", "expired"].includes(job.state)) {
    node.append(element("p", failures[job.failure] || "The job could not finish.", "batch-warning"));
  }
  if (job.state === "ready") {
    const input = element("select");
    input.id = "output-" + job.id;
    input.setAttribute("aria-describedby", "fidelity-" + job.id);
    input.append(new Option("Choose an output", ""), ...options.map(edge => new Option(edge.operation === "pdf-to-images" ? "PNG pages (ZIP)" : outputLabel(edge.destination), edge.id)));
    const label = element("label", "Output for " + name);
    label.htmlFor = input.id;
    const fidelity = element("p", "", "batch-warning");
    fidelity.id = "fidelity-" + job.id;
    const fields = element("fieldset", "", "batch-options");
    const showSelection = () => {
      const selection = selections.get(job.id);
      const edge = options.find(edge => edge.id === selection?.edge);
      input.value = edge?.id || "";
      fidelity.hidden = !edge;
      const showFidelity = () => {
        fidelity.textContent = (selection?.options.preserve_sequence ? edge.sequence_fidelity : edge?.fidelity) || "";
      };
      showFidelity();
      if (typedSettings(edge, selection?.options || {})) {
        fields.replaceChildren(element("legend", "Conversion settings"));
        renderTypedSettings(fields, edge, selection.options);
        fields.hidden = fields.children.length <= 1;
        showFidelity();
      } else {
        renderImageOptions(fields, job, edge, selection?.options, showFidelity);
      }
    };
    input.addEventListener("change", () => {
      if (input.value) selections.set(job.id, {edge: input.value, options: {}});
      else selections.delete(job.id);
      showSelection();
      renderControls();
    });
    input.addEventListener("apply-output", showSelection);
    showSelection();
    node.append(label, input, fields, fidelity);
  } else if (job.output) {
    const edge = options.find(edge => edge.id === job.edge);
    const accepted = job.accepted_options || {};
    const fidelity = accepted.preserve_sequence ? edge?.sequence_fidelity : edge?.fidelity;
    const labels = describeOptions(job, accepted, edge);
    node.append(element("p", "Output · " + outputLabel(job.output) + (fidelity ? " · " + fidelity : "")));
    if (labels.length) node.append(element("p", "Accepted settings · " + labels.join(" · ")));
  }
  if (job.state === "identifying" || job.state === "running") {
    const indicator = element("progress");
    indicator.setAttribute("aria-label", phase + " " + name);
    node.append(indicator);
    if (job.media_time_ms && !job.cancellation_pending) {
      const measured = new Intl.NumberFormat(undefined, {maximumFractionDigits: 1}).format(job.media_time_ms / 1000);
      node.append(element("p", measured + " s of output media processed"));
    }
  }
  if (["ready", "queued", "interrupted", "completed"].includes(job.state)) {
    const text = job.state === "completed" ? "Download available until " : job.state === "interrupted" ? "Retry available until " : "Input retained until ";
    node.append(element("p", text + dateTime(job.expires)));
  }
  const actions = element("div", "", "batch-actions");
  const batch = current;
  const path = ownerPath(batch.owner) + "/jobs/" + job.id;
  if (job.state === "completed") {
    const link = element("a", "Download", "batch-link");
    link.href = path + "/result";
    link.setAttribute("aria-label", "Download result for " + name);
    actions.append(link, action("Delete result", name, () => mutate(batch, path, "DELETE", "result")));
  } else if (cancellable.has(job.state) && !job.cancellation_pending) {
    if (job.state === "interrupted" && job.edge && !job.retry_used) {
      actions.append(action("Retry once", name, () => mutate(batch, path, "POST", "retry")));
    }
    actions.append(action("Cancel file", name, () => mutate(batch, path, "POST", "cancel")));
  }
  if (actions.childElementCount) node.append(actions);
  return node;
}

function frameWords(job) {
  return job.identification?.format === "tiff" ? ["Page", "pages"] : ["Frame", "frames"];
}

function describeOptions(job, options, edge) {
  const controls = typedSettings(edge, options);
  if (controls) {
    return Object.entries(options).map(([name, value]) =>
      (controls[name]?.label || name) + " " + mediaOptionValue(name, value));
  }
  const [unit, plural] = frameWords(job);
  const descriptions = {
    quality: value => "Quality " + value,
    lossless: value => value ? "Lossless" : "Lossy",
    strip_metadata: value => value ? "Remove metadata" : "Keep supported metadata",
    background: value => "Background " + value,
    frame: value => unit + " " + (value + 1),
    preserve_sequence: value => value ? "Preserve " + plural : "Single " + unit.toLowerCase(),
  };
  return Object.entries(options).map(([key, value]) => descriptions[key]?.(value)).filter(Boolean);
}

function renderImageOptions(fields, job, edge, values, updateFidelity) {
  const count = job.identification.characteristics.frames || 1;
  const [unit, plural] = frameWords(job);
  const available = (edge?.options || []).filter(key => key !== "frame" || count > 1);
  fields.replaceChildren();
  fields.hidden = available.length === 0;
  if (!available.length) return;
  fields.append(element("legend", "Conversion settings"));
  const controls = new Map();
  const names = {
    preserve_sequence: "Preserve all " + plural,
    frame: unit,
    lossless: "Lossless encoding",
    quality: "Quality (1–100)",
    strip_metadata: "Remove metadata",
    background: "Background color (hex)",
  };

  function updateVisibility() {
    for (const [key, hidden] of [["frame", values.preserve_sequence], ["quality", values.lossless]]) {
      const control = controls.get(key);
      if (!control) continue;
      control.parentElement.hidden = Boolean(hidden);
      control.disabled = Boolean(hidden);
      if (hidden) {
        delete values[key];
        control.value = "";
      }
    }
    updateFidelity();
  }

  for (const key of Object.keys(names).filter(key => available.includes(key))) {
    const field = element("div");
    const label = element("label", names[key]);
    const control = key === "frame" ? element("select") : element("input");
    control.id = "option-" + key + "-" + job.id;
    label.htmlFor = control.id;
    if (key === "frame") {
      control.append(new Option("First " + unit.toLowerCase() + " (default)", ""));
      for (let index = 0; index < count; index++) control.append(new Option(unit + " " + (index + 1), index));
    } else if (key === "quality") {
      Object.assign(control, {type: "number", min: "1", max: "100", step: "1", placeholder: "Default"});
    } else if (key === "background") {
      Object.assign(control, {type: "text", pattern: "#[0-9a-fA-F]{6}", maxLength: 7, placeholder: "#FFFFFF"});
    } else {
      control.type = "checkbox";
      control.checked = values[key] === true;
      field.classList.add("batch-checkbox");
    }

    if (control.type !== "checkbox") control.value = values[key] ?? "";
    const update = () => {
      if (control.type === "checkbox") {
        if (control.checked) values[key] = true;
        else delete values[key];
      } else if (control.value !== "" && control.validity.valid) {
        values[key] = key === "background" ? control.value : Number(control.value);
      } else {
        delete values[key];
      }
      updateVisibility();
    };
    control.addEventListener("input", update);
    if (key === "frame") control.addEventListener("change", update);
    field.append(label, control);
    controls.set(key, control);
    fields.append(field);
  }
  updateVisibility();
}

function action(text, name, activate) {
  const button = element("button", text, "batch-secondary");
  button.type = "button";
  button.setAttribute("aria-label", text + " " + name);
  button.addEventListener("click", async () => {
    button.disabled = true;
    try { await activate(); } finally { button.disabled = false; }
  });
  return button;
}

async function applySharedOutput() {
  const batch = current;
  const destination = shared.value;
  if (!batch || !destination || previewing) return;
  previewing = true;
  renderControls();
  try {
    const {data} = await request(batch.target + "/preview");
    if (current !== batch || destination !== shared.value) return;
    const compatible = data.outputs.find(choice => choice.output === destination)?.jobs || {};
    for (const job of batch.jobs) {
      const edge = compatible[job.id];
      if (edge && job.state === "ready" && job.identification.options.some(option => option.id === edge.id)) {
        if (selections.get(job.id)?.edge !== edge.id) selections.set(job.id, {edge: edge.id, options: {}});
        get("output-" + job.id)?.dispatchEvent(new Event("apply-output"));
      }
    }
    announce(Object.keys(compatible).length + " compatible files selected. Review the output notes before converting.");
  } catch (error) {
    announce(error.message);
  } finally {
    previewing = false;
    renderControls();
  }
}

async function mutate(batch, target, method, kind, payload) {
  if (mutating || batch !== current) return;
  mutating = true;
  renderControls();
  const key = crypto.randomUUID();
  const headers = {"X-Queue-Request": "1", "Idempotency-Key": key};
  if (payload) headers["Content-Type"] = "application/json";
  const body = payload && JSON.stringify(payload);
  const send = () => request(target + "/" + kind, {method, headers, body});
  try {
    try {
      await send();
    } catch (error) {
      if (error.status && error.status < 500) throw error;
      const receipt = await checkOperation(batch.owner, key, method, kind, target);
      if (!receipt) await send();
    }
    if (kind === "schedule") {
      for (const [job, edge] of Object.entries(payload)) {
        if (selections.get(job) === edge) selections.delete(job);
        get("output-" + job)?.dispatchEvent(new Event("apply-output"));
      }
    }
    announce(({schedule: "Selected files queued.", retry: "Retry queued.", cancel: "Cancellation requested.",
      result: "Result deleted."})[kind]);
  } catch (error) {
    const messages = Object.entries(error.jobs || {}).map(([id, reason]) =>
      (batch.jobs.find(job => job.id === id)?.name || "File") + " — " + reason);
    announce([error.message, ...messages].join(" "));
  } finally {
    mutating = false;
    renderControls();
    queuePoll(true);
  }
}

filesInput.addEventListener("change", () => chooseFiles(filesInput.files));
uploadForm.addEventListener("submit", submitUpload);
uploadForm.addEventListener("dragover", event => {
  event.preventDefault();
  if (!uploading) uploadForm.classList.add("is-dragging");
});
uploadForm.addEventListener("dragleave", event => {
  if (!uploadForm.contains(event.relatedTarget)) uploadForm.classList.remove("is-dragging");
});
uploadForm.addEventListener("drop", event => {
  event.preventDefault();
  uploadForm.classList.remove("is-dragging");
  filesInput.value = "";
  chooseFiles(event.dataTransfer.files);
});
get("upload-stop").addEventListener("click", () => pendingUpload?.abort());
get("history-refresh").addEventListener("click", refreshHistory);
shared.addEventListener("change", renderControls);
apply.addEventListener("click", applySharedOutput);
schedule.addEventListener("click", () => {
  for (const control of jobList.querySelectorAll(".batch-options input:invalid")) {
    if (!control.reportValidity()) return;
  }
  mutate(current, current.target, "POST", "schedule", Object.fromEntries(selections));
});
cancelBatch.addEventListener("click", () => mutate(current, current.target, "POST", "cancel"));
document.addEventListener("visibilitychange", () => queuePoll(!document.hidden));
window.addEventListener("focus", () => queuePoll(true));

request("/api/capabilities").then(({data}) => {
  for (const [id, format] of Object.entries(data.formats)) labels.set(id, format.label);
}).catch(() => {}).finally(refreshHistory);
