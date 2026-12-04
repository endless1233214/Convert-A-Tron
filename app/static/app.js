const filenameFromDisposition = (value) => {
  const unicode = /filename\*=UTF-8''([^;]+)/i.exec(value || "");
  if (unicode) {
    try { return decodeURIComponent(unicode[1]); } catch (_) {}
  }
  const match = /filename="?([^";]+)"?/i.exec(value || "");
  return match ? match[1] : "converted-file";
};

document.querySelectorAll("form[data-endpoint]").forEach((form) => {
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = form.querySelector("button");
    const status = form.querySelector(".status");
    button.disabled = true;
    status.textContent = "Processing locally…";
    try {
      const response = await fetch(form.dataset.endpoint, { method: "POST", body: new FormData(form) });
      if (!response.ok) {
        let message = `Conversion failed (${response.status})`;
        try { message = (await response.json()).detail || message; } catch (_) {}
        throw new Error(message);
      }
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = filenameFromDisposition(response.headers.get("content-disposition"));
      link.click();
      URL.revokeObjectURL(url);
      const warning = response.headers.get("x-convert-a-tron-warning");
      status.textContent = warning ? `Done. ${warning}` : "Done — temporary server files deleted.";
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
  convertButton.addEventListener("click", async () => {
    if (busy || !lease) return;
    setBusy(true);
    try {
      status.textContent = "Converting staged file locally…";
      const response = await fetch("/api/staged/convert", {
        method: "POST", headers: {...headers(), "X-Conversion-Output": select.value},
      });
      if (!response.ok) throw new Error(await errorFrom(response));
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = filenameFromDisposition(response.headers.get("content-disposition"));
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      clear();
      status.textContent = "Done — temporary server files deleted.";
    } catch (error) {
      try { await cancel(); } catch (_) {}
      status.textContent = error.message;
    } finally {
      setBusy(false);
    }
  });
}
