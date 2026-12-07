"use strict";

function mediaOptionValue(name, value) {
  if (name.endsWith("_track")) return "Track " + (value + 1);
  const names = {h264: "H.264", av1: "AV1", vp9: "VP9", aac: "AAC", alac: "ALAC",
    opus: "Opus", vorbis: "Vorbis", fit: "Fit with padding", stretch: "Stretch to fill"};
  return names[value] || String(value);
}

function typedSettings(edge, options) {
  return edge?.archive_settings || edge?.media_audio_settings?.[options.audio_codec] || edge?.media_settings;
}

function renderTypedSettings(fields, edge, values, {showTracks = true} = {}) {
  const controls = typedSettings(edge, values);
  for (const [name, spec] of Object.entries(controls)) {
    if (!showTracks && name.endsWith("_track")) continue;
    if (name.endsWith("_track") && spec.choices.length <= 1) continue;
    if (name === "aspect" && !values.resolution) continue;
    if (name === "compression_level" && values.compression_method === "store") continue;
    const label = document.createElement("label");
    const control = document.createElement(spec.choices ? "select" : "input");
    control.name = name;
    control.setAttribute("aria-label", spec.label);
    if (spec.choices) {
      control.add(new Option("Default", ""));
      for (const choice of spec.choices) {
        control.add(new Option(mediaOptionValue(name, choice), choice));
      }
    } else {
      Object.assign(control, {type: "number", min: spec.min, max: spec.max, step: 1, placeholder: "Default"});
    }
    control.value = values[name] ?? "";
    const dependent =
      name === "compression_method" || name === "audio_codec" || name === "resolution" || /(?:quality|kbps)$/.test(name);
    const update = () => {
      const raw = control.value;
      const value = spec.choices ? spec.choices.find(choice => String(choice) === raw) : control.valueAsNumber;
      if (raw && control.validity.valid) values[name] = value;
      else delete values[name];
    };
    control.addEventListener("input", update);
    if (dependent) control.addEventListener("change", () => {
      update();
      if (!control.validity.valid) return;
      if (name === "audio_codec") {
        for (const key of ["audio_quality", "audio_kbps", "sample_rate", "sample_depth"]) delete values[key];
      }
      if (name === "resolution" && !values.resolution) delete values.aspect;
      if (name === "compression_method" && values.compression_method === "store") delete values.compression_level;
      if (Object.hasOwn(values, name)) {
        if (name.endsWith("_quality")) delete values[name.replace("_quality", "_kbps")];
        if (name.endsWith("_kbps")) delete values[name.replace("_kbps", "_quality")];
      }
      for (const field of fields.querySelectorAll("label")) field.remove();
      renderTypedSettings(fields, edge, values, {showTracks});
      fields.querySelector('[name="' + name + '"]')?.focus();
    });
    label.append(spec.label, control);
    fields.append(label);
  }
}

