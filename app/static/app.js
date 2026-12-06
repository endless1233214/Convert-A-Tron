const downloads = new WeakMap();

const imageOptions = {
  quality: {label: "Quality (1–100)", type: "number", min: 1, max: 100},
  preserve_sequence: {label: "Preserve all frames or pages", type: "checkbox"},
  frame: {label: "Frame or page index (0 is first)", type: "number", min: 0, max: 63},
  background: {label: "Background color (#RRGGBB)", type: "text", pattern: "#[0-9a-fA-F]{6}", placeholder: "White"},
  lossless: {label: "Lossless WebP", type: "checkbox"},
  strip_metadata: {label: "Strip metadata and color profile", type: "checkbox"},
};

function showSettings(form, edge, frames, showTracks = false) {
  const details = form.querySelector("[data-image-settings]");
  if (!details) return;
  const fields = details.querySelector("div");
  fields.replaceChildren();
  if (edge?.media_settings) {
    renderMediaSettings(fields, edge, {}, {showTracks});
    details.hidden = !fields.children.length;
    return;
  }
  for (const name of edge?.options ?? []) {
    if (!imageOptions[name] || (name === "frame" && frames === 1)) continue;
    const {label, ...attributes} = imageOptions[name];
    const container = document.createElement("label");
    const input = document.createElement("input");
    Object.assign(input, attributes, {name});
    if (name === "frame" && frames) input.max = frames - 1;
    container.append(label, input);
    fields.append(container);
  }
  details.hidden = !fields.children.length;
  const fidelity = form.querySelector("[data-fidelity], #output-fidelity");
  const preserve = fields.querySelector("[name=preserve_sequence]");
  const lossless = fields.querySelector("[name=lossless]");
  const frame = fields.querySelector("[name=frame]");
  const quality = fields.querySelector("[name=quality]");
  const toggle = (input, disabled) => {
    if (!input) return;
    input.disabled = disabled;
    input.parentElement.hidden = disabled;
    if (disabled) input.value = "";
  };
  preserve?.addEventListener("change", () => {
    toggle(frame, preserve.checked);
    if (fidelity) fidelity.textContent = preserve.checked ? edge.sequence_fidelity : edge.fidelity;
  });
  lossless?.addEventListener("change", () => toggle(quality, lossless.checked));
}

function settingsFor(form, edge) {
  const options = {};
  for (const input of form.querySelectorAll("[data-image-settings] input, [data-image-settings] select")) {
    if (input.disabled) continue;
    if (!edge.options.includes(input.name)) {
      if (input.name === "preserve_sequence" && input.checked) {
        throw new Error("Sequence preservation is unavailable for this file.");
      }
      continue;
    }
    if (!input.reportValidity()) throw new Error("Check the selected conversion options.");
    if (input.type === "checkbox") {
      if (input.checked) options[input.name] = true;
    } else if (input.value) {
      const controls = edge.media_audio_settings?.[options.audio_codec] || edge.media_settings;
      const entries = controls?.[input.name]?.choices;
      options[input.name] = entries ? entries.find(value => String(value) === input.value) :
        input.type === "number" ? input.valueAsNumber : input.value;
    }
  }
  return Object.keys(options).length ? {options: JSON.stringify(options)} : {};
}

function nativeDownload(form, endpoint, status, fields = null) {
  downloads.get(form)?.remove();
  const frame = document.createElement("iframe");
  frame.hidden = true;
  frame.title = "File download";
  frame.name = "download-" + globalThis.crypto.getRandomValues(new Uint32Array(4)).join("-");
  document.body.append(frame);
  downloads.set(form, frame);
  frame.addEventListener("load", () => {
    try {
      const message = JSON.parse(frame.contentDocument.body.textContent).detail;
      if (message) status.textContent = message;
    } catch (_) {}
  });
  const submission = fields ? document.createElement("form") : form;
  if (fields) {
    submission.hidden = true;
    for (const [key, value] of Object.entries(fields)) {
      const item = document.createElement("input");
      item.type = "hidden";
      item.name = key;
      item.value = value;
      submission.append(item);
    }
    document.body.append(submission);
  }
  submission.method = "POST";
  submission.action = endpoint;
  submission.enctype = fields ? "application/x-www-form-urlencoded" : "multipart/form-data";
  submission.target = frame.name;
  HTMLFormElement.prototype.submit.call(submission);
  if (fields) submission.remove();
}

document.querySelectorAll("form[data-endpoint]").forEach((form) => {
  if (form.dataset.source) {
    fetch("/api/capabilities").then(response => response.json()).then(({edges}) => {
      const output = form.elements.output_format;
      const fidelity = form.querySelector("[data-fidelity]");
      const update = () => {
        const edge = edges.find(item => item.source === form.dataset.source && item.destination === output.value);
        fidelity.textContent = edge?.fidelity || "";
        fidelity.hidden = !edge;
        showSettings(form, edge);
      };
      output.addEventListener("change", update);
      update();
    }).catch(() => {});
  }
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = form.querySelector("button");
    const status = form.querySelector(".status");
    const target = form.dataset.endpoint;
    button.disabled = true;
    try {
      if (target !== "/api/convert") {
        status.textContent = "Processing locally. The browser will handle the download.";
        nativeDownload(form, target, status);
        return;
      }
      const upload = new FormData();
      upload.set("file", form.elements.file.files[0]);
      status.textContent = "Identifying the file locally…";
      const response = await fetch("/api/identify", {method: "POST", body: upload});
      const data = await response.json();
      if (!response.ok || !data.upload_token) throw new Error(data.detail || "Could not identify file.");
      const output = form.elements.output_format.value;
      const edge = data.options.find(item => item.destination === output);
      if (!edge) {
        await fetch("/api/staged", {method:"DELETE", headers:{Authorization:"Bearer " + data.upload_token}});
        throw new Error("That output is unavailable for detected " + data.format.toUpperCase() + " content.");
      }
      let options;
      try {
        options = settingsFor(form, edge);
      } catch (error) {
        await fetch("/api/staged", {method:"DELETE", headers:{Authorization:"Bearer " + data.upload_token}});
        throw error;
      }
      nativeDownload(form, "/api/staged/convert", status, {upload_token: data.upload_token, output, ...options});
      status.textContent = [data.warning, "Processing locally. The browser will handle the download."].filter(Boolean).join(" ");
    } catch (error) {
      status.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });
});
fetch("/api/capabilities").then(r => r.json()).then(data => {
  const limit = document.getElementById("limit");
  if (limit) limit.textContent = `${data.max_upload_mb} MiB`;
}).catch(() => {});

const universal = document.getElementById("universal");
if (universal) {
  const file = document.getElementById("universal-file");
  const identifyButton = document.getElementById("identify-file");
  const convertButton = document.getElementById("convert-staged");
  const cancelButton = document.getElementById("cancel-staged");
  const status = document.getElementById("identification-status");
  const choices = document.getElementById("identified-options");
  const select = document.getElementById("universal-output");
  const fidelity = document.getElementById("output-fidelity");
  let lease = null;
  let expiry = null;
  let busy = false;

  const headers = () => ({Authorization: `Bearer ${lease.upload_token}`});
  const clear = () => {
    clearTimeout(expiry);
    lease = null;
    choices.hidden = true;
    select.replaceChildren();
  };
  const setBusy = (value) => {
    busy = value;
    for (const element of [file, identifyButton, convertButton, cancelButton, select]) {
      element.disabled = value;
    }
  };
  const errorFrom = async (response) => {
    try { return (await response.json()).detail || `Request failed (${response.status})`; }
    catch (_) { return `Request failed (${response.status})`; }
  };
  const showFidelity = () => {
    const edge = lease?.options[select.selectedIndex];
    fidelity.textContent = edge?.fidelity || "";
    showSettings(universal, edge, lease?.characteristics.frames, true);
  };
  const cancel = async () => {
    downloads.get(universal)?.remove();
    downloads.delete(universal);
    if (!lease) return;
    const response = await fetch("/api/staged", {method: "DELETE", headers: headers()});
    if (!response.ok && response.status !== 404) throw new Error(await errorFrom(response));
    clear();
  };
  select.addEventListener("change", showFidelity);

  const identify = async (selected) => {
    if (!selected || busy) return;
    setBusy(true);
    try {
      await cancel();
      status.textContent = "Identifying file locally…";
      const input = new FormData();
      input.append("file", selected);
      const response = await fetch("/api/identify", {method: "POST", body: input});
      if (!response.ok) throw new Error(await errorFrom(response));
      const info = await response.json();
      const details = [];
      const meta = info.characteristics;
      if (meta.width && meta.height) details.push(`${meta.width} × ${meta.height}`);
      if (meta.pages) details.push(`${meta.pages} page(s)`);
      if (meta.container) details.push(`Container: ${meta.container}`);
      if (meta.audio_codecs) details.push(`Audio: ${meta.audio_codecs.join(", ") || "none"}`);
      if (meta.video_codecs) details.push(`Video: ${meta.video_codecs.join(", ") || "none"}`);
      status.textContent = [info.format && `Detected: ${info.format.toUpperCase()}`,
        ...details, info.warning, info.detail].filter(Boolean).join(" · ");
      if (!info.upload_token) return;
      lease = info;
      for (const edge of lease.options) select.add(new Option(edge.label, edge.destination));
      showFidelity();
      choices.hidden = false;
      expiry = setTimeout(() => {
        clear();
        if (!busy) status.textContent = "The staged upload expired. Identify the file again.";
      }, info.expires_in * 1000);
    } catch (error) {
      status.textContent = error.message;
    } finally {
      setBusy(false);
    }
  };
  universal.addEventListener("submit", (event) => {
    event.preventDefault();
    identify(file.files[0]);
  });
  universal.addEventListener("dragover", (event) => event.preventDefault());
  universal.addEventListener("drop", (event) => {
    event.preventDefault();
    if (event.dataTransfer.files.length === 1) identify(event.dataTransfer.files[0]);
  });
  cancelButton.addEventListener("click", async () => {
    setBusy(true);
    try {
      await cancel();
      status.textContent = "Upload removed.";
    } catch (error) {
      status.textContent = error.message;
    } finally {
      setBusy(false);
    }
  });
  convertButton.addEventListener("click", () => {
    if (busy || !lease) return;
    status.textContent = "Converting locally. The browser will handle the download.";
    try {
      nativeDownload(universal, "/api/staged/convert", status, {upload_token: lease.upload_token,
        output: select.value, ...settingsFor(universal, lease.options[select.selectedIndex])});
    } catch (error) {
      status.textContent = error.message;
    }
  });
}
