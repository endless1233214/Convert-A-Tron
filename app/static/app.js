const downloads = new WeakMap();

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
      if (!data.options.some(edge => edge.destination === output)) {
        await fetch("/api/staged", {method:"DELETE", headers:{Authorization:"Bearer " + data.upload_token}});
        throw new Error("That output is unavailable for detected " + data.format.toUpperCase() + " content.");
      }
      nativeDownload(form, "/api/staged/convert", status, {upload_token: data.upload_token, output});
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
    fidelity.textContent = lease?.options[select.selectedIndex]?.fidelity || "";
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
    nativeDownload(universal, "/api/staged/convert", status,
      {upload_token: lease.upload_token, output: select.value});
  });
}
