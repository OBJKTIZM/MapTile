"use strict";

const element = (id) => document.getElementById(id);
const canvas = element("viewer");
const ctx = canvas.getContext("2d");
const toolbar = document.querySelector(".zoom-toolbar");
const iconNamespace = "http://www.w3.org/2000/svg";
let preview;
const detail = { image: null, region: null, request: 0, timer: null, loading: false, pending: null };
const view = { x: 0, y: 0, scale: 1, fitScale: 1, width: 0, height: 0, pixels: 1 };
let state;
let dragging;
let selection;
let selecting = false;
let outlines = false;
let focusedJoin;
let cropRequest;
let cropObjectUrl;
let exportState = { status: "idle" };

function createIcon(name) {
  const svg = document.createElementNS(iconNamespace, "svg");
  const use = document.createElementNS(iconNamespace, "use");
  svg.setAttribute("aria-hidden", "true");
  use.setAttribute("href", "#" + name);
  svg.append(use);
  return svg;
}

function dimensions() {
  const [left, top, right, bottom] = state.bounds;
  return { left, top, width: right - left, height: bottom - top };
}

function sourceLabel(index) {
  return index < 26 ? String.fromCharCode(65 + index) : String(index + 1);
}

function joinKey(join, mosaic) {
  return JSON.stringify([mosaic.sources[join.a].id, mosaic.sources[join.b].id]);
}

function draw() {
  if (!state || !preview?.naturalWidth) return;
  const { width, height, pixels, x, y, scale } = view;
  const area = dimensions();
  ctx.setTransform(pixels, 0, 0, pixels, 0, 0);
  ctx.clearRect(0, 0, width, height);
  ctx.imageSmoothingEnabled = scale < 1;
  ctx.drawImage(preview, x, y, area.width * scale, area.height * scale);
  if (detail.image) {
    const box = detail.region;
    const left = view.x + box.x * scale;
    const top = view.y + box.y * scale;
    ctx.clearRect(left, top, box.width * scale, box.height * scale);
    ctx.drawImage(detail.image, left, top, box.width * scale, box.height * scale);
  }

  if (outlines || focusedJoin) {
    state.sources.forEach((source, index) => {
      if (!source.placed || (focusedJoin && !outlines && ![focusedJoin.a, focusedJoin.b].includes(index))) return;
      const polygon = source.corners.map(([px, py]) => [x + (px - area.left) * scale, y + (py - area.top) * scale]);
      ctx.beginPath();
      polygon.forEach(([px, py], i) => i === 0 ? ctx.moveTo(px, py) : ctx.lineTo(px, py));
      ctx.closePath();
      ctx.strokeStyle = focusedJoin && [focusedJoin.a, focusedJoin.b].includes(index) ? "#fff" : "#c2c2c2";
      ctx.lineWidth = 1.2;
      ctx.stroke();
      ctx.fillStyle = "#181818";
      ctx.fillRect(polygon[0][0] + 7, polygon[0][1] + 7, 31, 23);
      ctx.fillStyle = ctx.strokeStyle;
      ctx.font = "600 12px system-ui";
      ctx.fillText(sourceLabel(index), polygon[0][0] + 17, polygon[0][1] + 23);
    });
  }
  if (selection) {
    const left = x + selection.x * scale;
    const top = y + selection.y * scale;
    ctx.fillStyle = "#ededed22";
    ctx.fillRect(left, top, selection.width * scale, selection.height * scale);
    ctx.strokeStyle = "#101010";
    ctx.lineWidth = 3;
    ctx.strokeRect(left, top, selection.width * scale, selection.height * scale);
    ctx.strokeStyle = "#eee";
    ctx.lineWidth = 1.4;
    ctx.strokeRect(left, top, selection.width * scale, selection.height * scale);
  }
  element("scale-btn").textContent = Math.round(scale * 100) + "%";
}

function fit() {
  if (!state) return;
  const area = dimensions();
  view.fitScale = fittingScale(area);
  view.scale = view.fitScale;
  view.x = (view.width - area.width * view.scale) / 2;
  view.y = (view.height - area.height * view.scale) / 2;
  draw();
  queueDetail();
}

function fittingScale(area) {
  return Math.max(0.01, Math.min((view.width - 32) / area.width, (view.height - 64) / area.height, 1));
}

function sizeCanvas() {
  view.width = canvas.clientWidth;
  view.height = canvas.clientHeight;
  view.pixels = window.devicePixelRatio || 1;
  canvas.width = Math.round(view.width * view.pixels);
  canvas.height = Math.round(view.height * view.pixels);
  fit();
}
new ResizeObserver(sizeCanvas).observe(canvas);

function zoom(scale, x = view.width / 2, y = view.height / 2) {
  if (!state) return;
  const factor = Math.min(6, Math.max(view.fitScale * 0.7, scale)) / view.scale;
  view.scale *= factor;
  view.x = x - (x - view.x) * factor;
  view.y = y - (y - view.y) * factor;
  draw();
  queueDetail();
}

function pointer(event) {
  const rect = canvas.getBoundingClientRect();
  return [event.clientX - rect.left, event.clientY - rect.top];
}

function regionPoint(x, y) {
  const { width, height } = dimensions();
  return [Math.min(width, Math.max(0, Math.round((x - view.x) / view.scale))),
          Math.min(height, Math.max(0, Math.round((y - view.y) / view.scale)))];
}

function cropUrl(box, path = "/api/crop") {
  const { left, top } = dimensions();
  const params = new URLSearchParams({
    x: left + box.x, y: top + box.y, width: box.width, height: box.height,
    revision: state.revision,
  });
  return path + "?" + params;
}

async function loadDetail() {
  if (detail.loading || !detail.pending) return;
  const { request, box, url } = detail.pending;
  detail.pending = null;
  detail.loading = true;
  try {
    const image = new Image();
    image.src = url;
    await image.decode();
    if (request === detail.request) {
      detail.image = image;
      detail.region = box;
      draw();
    }
  } catch {
    // The current overview remains visible if this detail request fails.
  } finally {
    detail.loading = false;
    loadDetail();
  }
}

function queueDetail() {
  clearTimeout(detail.timer);
  detail.pending = null;
  const request = ++detail.request;
  if (!state || view.scale < 0.7) {
    detail.image = null;
    draw();
    return;
  }
  detail.timer = setTimeout(() => {
    const [x, y] = regionPoint(-4, -4);
    const [right, bottom] = regionPoint(view.width + 4, view.height + 4);
    const box = { x, y, width: right - x, height: bottom - y };
    if (box.width < 1 || box.height < 1 || Math.max(box.width, box.height) > 4096) return;
    detail.pending = { request, box, url: cropUrl(box, "/api/detail") };
    loadDetail();
  }, 160);
}

function updateSelection() {
  const valid = selection && selection.width >= 2 && selection.height >= 2 &&
    selection.width <= 4096 && selection.height <= 4096;
  element("inspect").disabled = !valid;
  const download = element("crop-download");
  download.hidden = !valid;
  if (valid) download.href = cropUrl(selection) + "&download=1";
  else download.removeAttribute("href");
  element("selection-text").textContent = selection ?
    selection.width + " × " + selection.height + " px" + (valid ? "" : " · 2–4096 px per side") : "";
}

canvas.addEventListener("wheel", (event) => {
  if (!state) return;
  event.preventDefault();
  const delta = event.deltaY * (event.deltaMode === 1 ? 14 : 1);
  zoom(view.scale * Math.exp(-delta * 0.0018), ...pointer(event));
}, { passive: false });

canvas.addEventListener("pointerdown", (event) => {
  if (!state || event.button !== 0) return;
  const [x, y] = pointer(event);
  dragging = { x, y, viewX: view.x, viewY: view.y, start: regionPoint(x, y) };
  canvas.setPointerCapture(event.pointerId);
});

canvas.addEventListener("pointermove", (event) => {
  if (!dragging) return;
  const [x, y] = pointer(event);
  if (selecting) {
    const [sx, sy] = dragging.start;
    const [ex, ey] = regionPoint(x, y);
    selection = { x: Math.min(sx, ex), y: Math.min(sy, ey), width: Math.abs(sx - ex), height: Math.abs(sy - ey) };
    updateSelection();
  } else {
    view.x = dragging.viewX + x - dragging.x;
    view.y = dragging.viewY + y - dragging.y;
  }
  draw();
});

canvas.addEventListener("lostpointercapture", () => {
  dragging = null;
  queueDetail();
});

element("minus-btn").onclick = () => zoom(view.scale / 1.35);
element("plus-btn").onclick = () => zoom(view.scale * 1.35);
element("scale-btn").onclick = () => zoom(1);
element("fit-btn").onclick = () => fit();
element("outline-btn").onclick = () => {
  outlines = !outlines;
  element("outline-btn").setAttribute("aria-pressed", String(outlines));
  draw();
};
element("crop-toggle").onclick = () => {
  selecting = !selecting;
  canvas.classList.toggle("cropping", selecting);
  element("crop-toggle").setAttribute("aria-pressed", String(selecting));
  element("cropbar").hidden = !selecting;
  if (selecting) {
    const area = dimensions();
    const [centerX, centerY] = regionPoint(view.width / 2, view.height / 2);
    const width = Math.min(640, area.width);
    const height = Math.min(640, area.height);
    selection = {
      x: Math.min(area.width - width, Math.max(0, centerX - Math.round(width / 2))),
      y: Math.min(area.height - height, Math.max(0, centerY - Math.round(height / 2))),
      width,
      height,
    };
  } else {
    selection = null;
  }
  updateSelection();
  draw();
};

const openButton = element("open-button");
const newButton = element("new-button");
const newDialog = element("new-dialog");
const newName = element("new-name");
const newSubmit = element("new-submit");
const newError = element("new-error");
const projectNotice = element("project-notice");
const finderButton = element("finder-button");
const stage = element("stage");
const dropOverlay = element("drop-overlay");
const importDialog = element("import-dialog");
const importStatus = element("import-status");
const importProgress = element("import-progress");
let projectId = null;
let nextProjectId = null;
let pendingDrop;
let fileDragDepth = 0;
let imports = Promise.resolve();

function screenshotCount(count) {
  return count + (count === 1 ? " screenshot" : " screenshots");
}

function showImportStatus(message) {
  importStatus.textContent = message;
  importStatus.hidden = !message;
}

function sendScreenshots(files, target) {
  const manifest = { project: target, files: files.map(({ name, size }) => ({ name, size })) };
  const body = new Blob([JSON.stringify(manifest) + "\n", ...files], { type: "application/octet-stream" });
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open("POST", "/api/import");
    request.responseType = "json";
    request.upload.onprogress = (event) => {
      if (event.lengthComputable) {
        importProgress.max = event.total;
        importProgress.value = event.loaded;
      }
    };
    request.onload = () => {
      if (request.status === 201) resolve(request.response);
      else reject(new Error(request.response?.message || "Could not import the screenshots."));
    };
    request.onerror = () => reject(new Error("Could not reach MapTile. Drop the screenshots again to retry."));
    request.send(body);
  });
}

function queueImport(batch, target) {
  imports = imports.then(async () => {
    const { files, skipped } = batch;
    if (target !== projectId) {
      showImportStatus("The project changed before these screenshots were imported. Drop them again.");
      return;
    }
    showImportStatus("Importing " + screenshotCount(files.length) + "…");
    importProgress.removeAttribute("value");
    importProgress.hidden = false;
    try {
      const result = await sendScreenshots(files, target);
      const totalSkipped = skipped + result.skipped;
      const message = result.imported ? "Imported " + screenshotCount(result.imported) : "No screenshots imported";
      showImportStatus(message + (totalSkipped ? " · " + totalSkipped + " skipped" : ""));
    } catch (error) {
      showImportStatus(error.message);
    } finally {
      importProgress.hidden = true;
    }
  });
}

function importWhenReady() {
  if (!pendingDrop?.target || pendingDrop.target !== projectId) return;
  const batch = pendingDrop;
  pendingDrop = null;
  queueImport(batch, projectId);
}

function resetFileDrag() {
  fileDragDepth = 0;
  dropOverlay.hidden = true;
}

function hasDraggedFiles(event) {
  return event.dataTransfer?.types.includes("Files");
}

stage.addEventListener("dragenter", (event) => {
  if (!hasDraggedFiles(event)) return;
  event.preventDefault();
  fileDragDepth++;
  dropOverlay.hidden = false;
});
stage.addEventListener("dragleave", () => {
  if (fileDragDepth > 0 && --fileDragDepth === 0) resetFileDrag();
});
stage.addEventListener("dragover", (event) => {
  if (!hasDraggedFiles(event)) return;
  event.preventDefault();
  event.dataTransfer.dropEffect = "copy";
  dropOverlay.hidden = false;
});
stage.addEventListener("drop", (event) => {
  if (!hasDraggedFiles(event)) return;
  event.preventDefault();
  resetFileDrag();
  const dropped = Array.from(event.dataTransfer.files);
  const files = dropped.filter((file) => file.size > 0 && !file.name.startsWith(".") && /\.(png|jpe?g)$/i.test(file.name));
  if (!files.length) {
    showImportStatus("Drop PNG or JPEG screenshots to import.");
    return;
  }
  const skipped = dropped.length - files.length;
  if (projectId && !nextProjectId) {
    queueImport({ files, skipped }, projectId);
    return;
  }
  pendingDrop ??= { files: [], skipped: 0, target: nextProjectId };
  pendingDrop.files.push(...files);
  pendingDrop.skipped += skipped;
  if (pendingDrop.target) {
    showImportStatus(screenshotCount(pendingDrop.files.length) + " ready to import…");
  } else {
    element("import-hint").textContent = "Choose a project for " + screenshotCount(pendingDrop.files.length) + ".";
    importDialog.returnValue = "";
    importDialog.showModal();
  }
});
document.addEventListener("dragover", (event) => {
  if (hasDraggedFiles(event)) event.preventDefault();
});
document.addEventListener("drop", (event) => {
  if (hasDraggedFiles(event)) event.preventDefault();
  resetFileDrag();
});

finderButton.onclick = async () => {
  projectNotice.hidden = true;
  try {
    const response = await fetch("/api/finder", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ project: projectId }),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.message);
  } catch (error) {
    projectNotice.textContent = error.message;
    projectNotice.hidden = false;
  }
};

async function chooseProject(path, body, notice) {
  openButton.disabled = newButton.disabled = newSubmit.disabled = true;
  notice.textContent = "Waiting for the macOS folder picker…";
  notice.hidden = false;
  try {
    const response = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (response.status === 404) {
      throw new Error("This MapTile server needs to be restarted before you can choose a project.");
    }
    const result = await response.json();
    if (!response.ok) throw new Error(result.message);
    notice.hidden = true;
    if (result.status === "opening") {
      nextProjectId = result.project_id === projectId ? null : result.project_id;
      finderButton.disabled = Boolean(nextProjectId);
      if (pendingDrop) {
        pendingDrop.target = result.project_id;
        showImportStatus(screenshotCount(pendingDrop.files.length) + " ready to import…");
        importWhenReady();
      }
    }
    return result.status === "opening";
  } catch (error) {
    notice.textContent = error.message;
    return false;
  } finally {
    openButton.disabled = newButton.disabled = newSubmit.disabled = false;
  }
}

openButton.onclick = () => chooseProject("/api/open", {}, projectNotice);
newButton.onclick = () => {
  newName.value = "";
  newError.hidden = projectNotice.hidden = true;
  newDialog.showModal();
};
element("new-form").onsubmit = async (event) => {
  event.preventDefault();
  if (await chooseProject("/api/new", { name: newName.value }, newError)) newDialog.close();
};

element("import-open").onclick = () => {
  importDialog.close("choose");
  openButton.click();
};
element("import-new").onclick = () => {
  importDialog.close("choose");
  newButton.click();
};
importDialog.addEventListener("close", () => {
  if (importDialog.returnValue === "choose") {
    if (pendingDrop && !pendingDrop.target) {
      showImportStatus(screenshotCount(pendingDrop.files.length) + " ready. Open or create a project to import.");
    }
  } else {
    pendingDrop = null;
    showImportStatus("");
  }
});

const cropDialog = element("crop-dialog");
const cropImage = element("crop-image");
const downloadLink = element("download-link");

element("inspect").onclick = async () => {
  const box = selection;
  const url = cropUrl(box);
  const area = dimensions();
  const x = area.left + box.x, y = area.top + box.y;
  const description = box.width + " × " + box.height + " px · x " + x + " · y " + y;
  element("crop-details").textContent = "Rendering crop…";
  cropRequest = new AbortController();
  cropDialog.showModal();
  try {
    const response = await fetch(url, { signal: cropRequest.signal });
    if (!response.ok) throw new Error("Crop unavailable. Close this panel to try again.");
    const blob = await response.blob();
    cropObjectUrl = URL.createObjectURL(blob);
    cropImage.src = cropObjectUrl;
    downloadLink.href = cropObjectUrl;
    downloadLink.download = "maptile-" + x + "-" + y + "-" + box.width + "x" + box.height + ".png";
    element("crop-details").textContent = description;
  } catch (error) {
    if (error.name !== "AbortError") element("crop-details").textContent = error.message;
  }
};

cropDialog.addEventListener("close", () => {
  cropRequest?.abort();
  cropImage.removeAttribute("src");
  downloadLink.removeAttribute("href");
  if (cropObjectUrl) URL.revokeObjectURL(cropObjectUrl);
  cropObjectUrl = null;
});

const exportButton = element("export-button");
const exportDialog = element("export-dialog");
const exportModes = element("export-modes");
const exportSubmit = element("export-submit");
const exportOverview = element("export-overview");
const cleanMode = "clean-rectangle";
const pixelCount = new Intl.NumberFormat();
let rectangleState = { status: "idle" };
let rectangleRequest;
let rectangleError;
let submittingExport = false;

function selectedExportMode() {
  return exportModes.querySelector("input:checked").value;
}

function drawExportOverview(selection, area) {
  const key = JSON.stringify([preview.src, selection?.bounds]);
  if (exportOverview.dataset.layout === key) return;
  exportOverview.dataset.layout = key;
  const scale = Math.min(1, 860 / Math.max(preview.naturalWidth, preview.naturalHeight));
  const width = Math.max(1, Math.round(preview.naturalWidth * scale));
  const height = Math.max(1, Math.round(preview.naturalHeight * scale));
  exportOverview.width = width;
  exportOverview.height = height;
  const context = exportOverview.getContext("2d");
  context.drawImage(preview, 0, 0, width, height);
  if (selection) {
    const [left, top, right, bottom] = selection.bounds;
    const x = (left - area.left) * width / area.width;
    const y = (top - area.top) * height / area.height;
    const selectedWidth = (right - left) * width / area.width;
    const selectedHeight = (bottom - top) * height / area.height;
    context.beginPath();
    context.rect(0, 0, width, height);
    context.rect(x, y, selectedWidth, selectedHeight);
    context.fillStyle = "#08080899";
    context.fill("evenodd");
    context.strokeStyle = "#fff";
    context.lineWidth = 2;
    context.strokeRect(x, y, selectedWidth, selectedHeight);
  }
}

function updateExportDialog() {
  const report = exportState;
  const { status, message, total, completed } = report;
  const saved = status === "saved";
  const running = status === "running";
  exportButton.disabled = !state && !saved && !running;
  exportButton.title = running ? "Show export progress" : "Export a full-resolution TIFF";
  if (!exportDialog.open) return;

  const mode = selectedExportMode();
  const clean = mode === cleanMode;
  const current = rectangleState.revision === state?.revision ? rectangleState : null;
  const selection = clean && current?.status === "ready" ? current : null;
  const exportMatches = report.revision === state?.revision && (report.mode || "full") === mode;
  const analysisError = clean && (current?.status === "failed" ? current.message : rectangleError);
  const text = element("export-status");
  const summary = element("export-summary");
  const progress = element("export-progress");
  const folder = element("export-folder");
  const files = element("export-files");
  const analyzing = clean && state && !selection && !analysisError;

  exportModes.hidden = !state;
  exportModes.disabled = running || submittingExport;
  exportSubmit.hidden = !state;
  exportSubmit.disabled = !state || running || submittingExport || (clean && !selection) || (saved && exportMatches);
  exportSubmit.querySelector("span").textContent = saved && exportMatches ? "Exported" : "Export TIFF";
  exportOverview.hidden = !state || !clean;
  summary.hidden = !state;
  if (state) {
    const area = dimensions();
    const size = (width, height) => pixelCount.format(width) + " × " + pixelCount.format(height) + " px";
    summary.textContent = clean ? (analysisError || "Finding the largest gap-free rectangle…") :
      size(area.width, area.height) + " · All covered pixels";
    if (clean) drawExportOverview(selection, area);
    if (selection) {
      const [left, top, right, bottom] = selection.bounds;
      summary.textContent = size(right - left, bottom - top) + " · " +
        (100 * selection.pixels / selection.covered_pixels).toFixed(1) + "% of covered imagery";
    }
  }
  text.textContent = saved ? (report.mode === cleanMode ? "Clean rectangle saved" : "Full mosaic saved") :
    (message || "") + (total ? " " + completed + "/" + total : "");
  progress.hidden = !running && !analyzing;
  const activeProgress = running ? report : (analyzing ? current : null);
  if (activeProgress?.total) {
    progress.max = activeProgress.total;
    progress.value = activeProgress.completed;
  } else {
    progress.removeAttribute("value");
  }
  folder.hidden = files.hidden = !saved;
  if (saved && files.dataset.exportId !== report.id) {
    folder.textContent = report.folder;
    files.replaceChildren();
    files.dataset.exportId = report.id;
    for (const file of report.files) {
      const row = document.createElement("li");
      const link = document.createElement("a");
      const size = document.createElement("span");
      link.href = "/api/export/" + encodeURIComponent(report.id) + "/" + encodeURIComponent(file.name);
      link.download = file.name;
      size.textContent = file.bytes >= 1000000 ? (file.bytes / 1000000).toFixed(1) + " MB" :
        Math.max(1, Math.round(file.bytes / 1000)) + " KB";
      link.append(createIcon("download"), document.createTextNode(file.name), size);
      row.append(link);
      files.append(row);
    }
  }
}

async function requestRectangle() {
  if (!exportDialog.open || !state || selectedExportMode() !== cleanMode || rectangleRequest || rectangleError ||
      exportState.status === "running" || rectangleState.status === "running" || rectangleState.revision === state.revision) return;
  rectangleRequest = state.revision;
  try {
    const reply = await fetch("/api/export/rectangle", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ revision: rectangleRequest }),
    });
    const result = await reply.json();
    if (reply.ok) rectangleState = result;
    else if (reply.status !== 409) rectangleError = result.message;
  } catch {
    rectangleError = "Could not calculate the clean rectangle.";
  } finally {
    rectangleRequest = null;
    updateExportDialog();
  }
}

function showExport(report, rectangle = rectangleState) {
  exportState = report;
  rectangleState = rectangle;
  updateExportDialog();
  requestRectangle();
}

exportButton.onclick = () => {
  exportModes.querySelector('input[value="full"]').checked = true;
  rectangleError = null;
  exportDialog.showModal();
  updateExportDialog();
};

exportModes.onchange = () => {
  rectangleError = null;
  if (rectangleState.status === "failed") rectangleState = { status: "idle" };
  updateExportDialog();
  requestRectangle();
};

exportSubmit.onclick = async () => {
  if (!state || exportSubmit.disabled) return;
  const revision = state.revision;
  const mode = selectedExportMode();
  submittingExport = true;
  showExport({ status: "running", message: "Starting export", revision, mode });
  try {
    const reply = await fetch("/api/export", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ revision, mode }),
    });
    const status = await reply.json();
    showExport(reply.ok ? status : { status: "failed", message: status.message });
  } catch {
    showExport({ status: "failed", message: "Could not reach MapTile." });
  } finally {
    submittingExport = false;
    updateExportDialog();
  }
};

function fillSidebar(mosaic = state) {
  const review = element("review-list");
  const sources = element("source-list");
  review.replaceChildren();
  sources.replaceChildren();
  const pending = mosaic.sources.filter((source) => !source.placed).length;
  const reviewCount = element("review-count");
  reviewCount.textContent = mosaic.review.length + (pending ? " + " + pending : "");
  reviewCount.title = mosaic.review.length + " flagged joins" + (pending ? " · " + pending + " unplaced sources" : "");
  element("source-count").textContent = mosaic.sources.length;
  if (!mosaic.review.length && !pending) {
    const note = document.createElement("p");
    note.className = "quiet";
    note.textContent = mosaic.sources.length > 1 ? "All joins passed validation." : "Join checks will appear here.";
    review.append(note);
  }
  for (const join of mosaic.review) {
    const item = document.createElement("button");
    const row = document.createElement("span");
    const name = document.createElement("span");
    const rms = document.createElement("span");
    const text = document.createElement("small");
    item.className = "review-item";
    item.classList.toggle("selected", join === focusedJoin);
    item.setAttribute("aria-expanded", String(join === focusedJoin));
    row.className = "review-row";
    name.textContent = sourceLabel(join.a) + " ↔ " + sourceLabel(join.b);
    rms.className = "review-rms";
    rms.textContent = join.rms == null ? "" : join.rms.toFixed(2) + " px RMS";
    text.className = "review-reason";
    text.textContent = join.reason;
    text.hidden = join !== focusedJoin;
    row.append(name, rms);
    item.append(row, text);
    review.append(item);
    item.onclick = () => {
      const active = focusedJoin === join;
      focusedJoin = active ? null : join;
      for (const button of review.querySelectorAll("button")) {
        const expanded = button === item && !active;
        button.classList.toggle("selected", expanded);
        button.setAttribute("aria-expanded", String(expanded));
        button.querySelector("small").hidden = !expanded;
      }
      if (!active && join.focus) {
        const area = dimensions();
        const scale = Math.max(view.scale, view.fitScale * 1.6);
        view.scale = scale;
        view.x = view.width / 2 - (join.focus[0] - area.left) * scale;
        view.y = view.height / 2 - (join.focus[1] - area.top) * scale;
      }
      draw();
      queueDetail();
    };
  }
  if (pending) {
    const note = document.createElement("p");
    note.className = "quiet";
    note.textContent = pending + (pending === 1 ? " source awaits" : " sources await") + " a verified join.";
    review.append(note);
  }
  mosaic.sources.forEach((source, index) => {
    const item = document.createElement("div");
    const id = document.createElement("span");
    const name = document.createElement("span");
    item.className = "source" + (source.placed ? "" : " pending");
    id.className = "source-id";
    id.textContent = sourceLabel(index);
    name.className = "source-name";
    name.textContent = /\bat (.*?)(?:\.\w+)?$/.exec(source.name)?.[1] ?? source.name;
    item.title = source.name + (source.placed ? " · placed" : " · awaiting verified join");
    item.append(id, name, createIcon(source.placed ? "check" : "clock"));
    sources.append(item);
  });
  for (const skipped of mosaic.skipped) {
    const note = document.createElement("p");
    note.className = "quiet";
    note.textContent = skipped;
    sources.append(note);
  }
}

const reviewSection = document.querySelector(".review-section");
reviewSection.addEventListener("toggle", () => {
  if (reviewSection.open || !focusedJoin || !state) return;
  focusedJoin = null;
  fillSidebar();
  draw();
});

function showStatus(result) {
  const process = element("process");
  const progress = element("processing-progress");
  process.dataset.live = Boolean(result.watching && !result.message);
  process.dataset.busy = Boolean(result.busy);
  const project = result.project;
  if (result.status !== "error") {
    const name = element("project-name");
    const label = result.watching || (result.status === "empty" ? "No project" : "Project");
    if (name.textContent !== label) name.textContent = label;
    name.title = project?.path || label;
  }
  process.dataset.saveError = project?.status === "error";
  const sameLayout = result.revision === state?.revision && result.project_id === state?.project_id;
  const joins = result.joins ?? (sameLayout ? state?.joins : undefined);
  const corrected = joins?.some((join) => join.used && join.model !== "Shift");
  process.title = [result.watching && "Watching " + result.watching, project?.message || project?.path,
    corrected && "Some placements use resampling"]
    .filter(Boolean).join(" · ");
  let label = result.message;
  progress.hidden = !result.busy;
  if (result.busy) {
    const activity = result.progress;
    const files = activity?.files;
    const phase = activity?.phase || result.message;
    label = phase || "Processing screenshots";
    if (activity?.total) {
      progress.max = activity.total;
      progress.value = activity.completed;
      label += " " + activity.completed + "/" + activity.total;
    } else {
      progress.removeAttribute("value");
      if (files) label += " · " + files + " screenshots";
    }
  } else if (!label && result.status === "ready" && sameLayout) {
    const area = dimensions();
    const placed = state.sources.filter((source) => source.placed).length;
    label = placed + " placed · " + area.width + " × " + area.height + " px";
    if (project?.status === "saved") label += project.restored ? " · Restored" : " · Saved";
    if (project?.status === "error") label += " · Project save unavailable";
  } else if (!label && result.status === "empty" && project?.status === "saved") {
    label = project.restored ? "Restored · Watching folder" : "Saved · Watching folder";
  }
  label ||= result.watching ? "Watching " + result.watching : "No project open";
  if (process.textContent !== label) process.textContent = label;
}

function applyMosaic(result, nextPreview) {
  const sameFrame = state?.frame === result.frame && state?.project?.path === result.project?.path;
  const oldArea = state && dimensions();
  const focusKey = sameFrame && focusedJoin ? joinKey(focusedJoin, state) : null;
  preview = nextPreview;
  state = result;
  focusedJoin = focusKey ? result.review.find((join) => joinKey(join, state) === focusKey) : null;
  detail.image = null;
  fillSidebar();
  element("empty").hidden = true;
  toolbar.hidden = false;
  element("crop-toggle").disabled = false;
  element("outline-btn").disabled = false;
  if (sameFrame) {
    const area = dimensions();
    const dx = area.left - oldArea.left;
    const dy = area.top - oldArea.top;
    view.x += dx * view.scale;
    view.y += dy * view.scale;
    view.fitScale = fittingScale(area);
    if (selection) {
      selection.x -= dx;
      selection.y -= dy;
      if (selection.x < 0 || selection.y < 0 ||
          selection.x + selection.width > area.width || selection.y + selection.height > area.height) {
        selection = null;
      }
      updateSelection();
    }
    draw();
    queueDetail();
  } else {
    if (selecting) element("crop-toggle").click();
    updateSelection();
    sizeCanvas();
  }
}

function showEmpty(result) {
  if (state) {
    state = null;
    preview = null;
    selection = null;
    focusedJoin = null;
    detail.image = null;
    clearTimeout(detail.timer);
    detail.pending = null;
    detail.request++;
    if (selecting) element("crop-toggle").click();
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, canvas.width, canvas.height);
  }
  fillSidebar(result.sources ? result : { sources: [], review: [], skipped: [] });
  element("empty").hidden = false;
  toolbar.hidden = true;
  element("crop-toggle").disabled = true;
  element("outline-btn").disabled = true;
  document.querySelector(".spinner").hidden = !result.busy;
  element("empty-text").textContent = result.message ||
    (result.watching ? "Drop screenshots here or into " + result.watching : "Drop screenshots here or open a project");
}

async function poll() {
  try {
    const query = new URLSearchParams();
    if (state) {
      query.set("revision", state.revision);
      if (state.project_id) query.set("project_id", state.project_id);
    }
    const response = await fetch(query.size ? "/api/state?" + query : "/api/state");
    if (!response.ok) throw new Error("Could not reach the MapTile server.");
    const result = await response.json();
    projectId = result.project_id;
    if (projectId === nextProjectId) nextProjectId = null;
    finderButton.disabled = !projectId || Boolean(nextProjectId);
    importWhenReady();
    if (result.status === "ready") {
      if ((result.revision !== state?.revision || result.project_id !== state?.project_id) && !dragging) {
        const nextPreview = new Image();
        nextPreview.src = "/api/preview?" + new URLSearchParams({ revision: result.revision });
        await nextPreview.decode();
        if (!dragging) applyMosaic(result, nextPreview);
      }
    } else if (!state || result.status === "empty" || result.project_id !== state.project_id) {
      // A different project is opening: clear the old mosaic so it cannot be cropped, exported, or dropped onto.
      showEmpty(result);
    }
    showStatus(result);
    if (result.export) showExport(result.export, result.rectangle);
  } catch {
    const result = { status: "error", message: "Reconnecting to MapTile…" };
    if (!state) showEmpty(result);
    showStatus(result);
  } finally {
    setTimeout(poll, 900);
  }
}
poll();
