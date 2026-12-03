const dropZone = document.getElementById("dropZone");
const fileInput = document.getElementById("fileInput");
const selectedFileLabel = document.getElementById("selectedFileLabel");
const layoutGrid = document.getElementById("layoutGrid");
const autoCropToggle = document.getElementById("autoCropToggle");
const bitrateSelect = document.getElementById("bitrateSelect");
const convertBtn = document.getElementById("convertBtn");
const progressCard = document.getElementById("progressCard");
const stageLabel = document.getElementById("stageLabel");
const progressMeta = document.getElementById("progressMeta");
const progressBar = document.getElementById("progressBar");
const errorBanner = document.getElementById("errorBanner");

const emptyResult = document.getElementById("emptyResult");
const activeResult = document.getElementById("activeResult");
const previewVideo = document.getElementById("previewVideo");
const downloadBtn = document.getElementById("downloadBtn");
const pushBtn = document.getElementById("pushBtn");
const adbResultBox = document.getElementById("adbResultBox");
const verdictBadge = document.getElementById("verdictBadge");
const fileMetaSummary = document.getElementById("fileMetaSummary");
const cropInfoLine = document.getElementById("cropInfoLine");
const checksList = document.getElementById("checksList");

const ffmpegPill = document.getElementById("ffmpegPill");
const adbPill = document.getElementById("adbPill");
const historyList = document.getElementById("historyList");
const refreshBtn = document.getElementById("refreshBtn");

let selectedFile = null;
let activeJobId = null;
let pollTimer = null;
let adbConnectedDevices = [];
let adbAvailable = false;

function formatBytes(bytes) {
  if (!bytes) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  let i = 0;
  let val = bytes;
  while (val >= 1024 && i < units.length - 1) {
    val /= 1024;
    i += 1;
  }
  return `${val.toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
}

function setFile(file) {
  if (!file) return;
  selectedFile = file;
  selectedFileLabel.textContent = `${file.name} (${formatBytes(file.size)})`;
  convertBtn.disabled = false;
}

dropZone.addEventListener("click", () => fileInput.click());
dropZone.addEventListener("keydown", (e) => {
  if (e.key === "Enter" || e.key === " ") {
    e.preventDefault();
    fileInput.click();
  }
});

fileInput.addEventListener("change", () => {
  if (fileInput.files && fileInput.files[0]) {
    setFile(fileInput.files[0]);
  }
});

dropZone.addEventListener("dragover", (e) => {
  e.preventDefault();
  dropZone.classList.add("dragover");
});
dropZone.addEventListener("dragleave", () => dropZone.classList.remove("dragover"));
dropZone.addEventListener("drop", (e) => {
  e.preventDefault();
  dropZone.classList.remove("dragover");
  if (e.dataTransfer.files && e.dataTransfer.files[0]) {
    setFile(e.dataTransfer.files[0]);
  }
});

layoutGrid.addEventListener("change", () => {
  document.querySelectorAll(".layout-card").forEach((card) => {
    const input = card.querySelector("input");
    card.classList.toggle("active", Boolean(input && input.checked));
  });
});

async function refreshHealth() {
  try {
    const res = await fetch("/api/health");
    const data = await res.json();
    ffmpegPill.textContent = data.ffmpeg && data.ffprobe ? "FFmpeg Ready" : "FFmpeg Missing";
    ffmpegPill.className = `pill ${data.ffmpeg && data.ffprobe ? "pill-ok" : "pill-warn"}`;

    adbAvailable = Boolean(data.adb);
    adbConnectedDevices = data.adb_devices || [];
    if (!adbAvailable) {
      adbPill.textContent = "Cloud Mode · Download Ready";
      adbPill.className = "pill pill-muted";
      pushBtn.classList.add("hidden");
    } else {
      pushBtn.classList.remove("hidden");
      if (adbConnectedDevices.length > 0) {
        const dev = adbConnectedDevices[0];
        adbPill.textContent = `Phone: ${dev.model} (${dev.serial})`;
        adbPill.className = "pill pill-ok";
      } else {
        adbPill.textContent = "No ADB Phone Connected";
        adbPill.className = "pill pill-warn";
      }
      pushBtn.disabled = adbConnectedDevices.length === 0 || !activeJobId;
    }
  } catch {
    ffmpegPill.textContent = "Server Offline";
    ffmpegPill.className = "pill pill-warn";
  }
}

function renderJobResult(job) {
  activeJobId = job.id;
  emptyResult.classList.add("hidden");
  activeResult.classList.remove("hidden");

  previewVideo.src = `/api/jobs/${job.id}/preview?t=${Date.now()}`;
  downloadBtn.href = `/api/jobs/${job.id}/download`;
  downloadBtn.setAttribute("download", job.output_filename);

  const v = job.verification || { passed: false, checks: [] };
  verdictBadge.textContent = v.passed ? "EXACT LIVE-READY MATCH" : "VERIFICATION WARNING";
  verdictBadge.className = `verdict-badge ${v.passed ? "verdict-pass" : "verdict-fail"}`;
  fileMetaSummary.textContent = `${job.output_filename} (${formatBytes(job.output_size_bytes)})`;

  if (job.crop_detected) {
    const [w, h, x, y] = job.crop_detected;
    cropInfoLine.textContent = `Auto-cropped built-in black bars -> ${w}x${h} (offset ${x},${y})`;
    cropInfoLine.classList.remove("hidden");
  } else {
    cropInfoLine.classList.add("hidden");
  }

  checksList.innerHTML = "";
  for (const c of v.checks || []) {
    const li = document.createElement("li");
    li.innerHTML = `
      <span class="check-name"><span class="${c.ok ? "check-ok" : "check-bad"}">${c.ok ? "&#10003;" : "&#10007;"}</span>${c.name}</span>
      <span class="check-val">${c.actual}</span>
    `;
    checksList.appendChild(li);
  }

  if (job.adb_push) {
    showAdbSuccess(job.adb_push);
  } else {
    adbResultBox.classList.add("hidden");
  }
  pushBtn.classList.toggle("hidden", !adbAvailable);
  pushBtn.disabled = !adbAvailable || adbConnectedDevices.length === 0;
}

function showAdbSuccess(info) {
  adbResultBox.className = "adb-result";
  let msg = `Pushed to ${info.remote_path} on ${info.serial}`;
  if (info.extractor_check) {
    msg += `\n${info.extractor_check}`;
  }
  adbResultBox.textContent = msg;
  adbResultBox.classList.remove("hidden");
}

async function refreshHistory() {
  try {
    const res = await fetch("/api/jobs");
    const data = await res.json();
    historyList.innerHTML = "";
    for (const job of data.jobs || []) {
      const card = document.createElement("div");
      card.className = "history-item";
      const badge = job.stage === "done" ? (job.verification?.passed ? "Ready" : "Check") : job.stage;
      card.innerHTML = `
        <div class="history-title" title="${job.original_filename}">${job.original_filename}</div>
        <div class="history-sub">
          <span>${job.layout_mode}</span>
          <span>${badge} &middot; ${formatBytes(job.output_size_bytes || 0)}</span>
        </div>
      `;
      if (job.stage === "done") {
        card.addEventListener("click", () => renderJobResult(job));
      }
      historyList.appendChild(card);
    }
  } catch {
    // ignore transient poll errors
  }
}

function updateProgressUI(stage, pct, extra = "") {
  progressCard.classList.remove("hidden");
  errorBanner.classList.add("hidden");
  stageLabel.textContent = stage;
  progressBar.style.width = `${pct}%`;
  progressMeta.textContent = extra ? `${pct}% · ${extra}` : `${pct}%`;
}

function pollJob(jobId) {
  clearInterval(pollTimer);
  pollTimer = setInterval(async () => {
    try {
      const res = await fetch(`/api/jobs/${jobId}`);
      if (!res.ok) return;
      const { job } = await res.json();
      if (job.stage === "done") {
        clearInterval(pollTimer);
        updateProgressUI(`Complete in ${job.elapsed_s}s`, 100, job.speed || "");
        convertBtn.disabled = false;
        renderJobResult(job);
        refreshHistory();
      } else if (job.stage === "error") {
        clearInterval(pollTimer);
        convertBtn.disabled = false;
        updateProgressUI("Failed", job.progress || 0);
        errorBanner.textContent = job.error || "Conversion failed.";
        errorBanner.classList.remove("hidden");
      } else {
        const labelMap = {
          queued: "Queued...",
          analyzing: "Probing & detecting black bars...",
          encoding: "Encoding 720x1280 H.264 High...",
          verifying: "Verifying MP4 & NAL structure...",
        };
        updateProgressUI(labelMap[job.stage] || job.stage, job.progress || 0, job.speed || "");
      }
    } catch {
      // retry next tick
    }
  }, 600);
}

convertBtn.addEventListener("click", () => {
  if (!selectedFile) return;
  convertBtn.disabled = true;
  errorBanner.classList.add("hidden");
  updateProgressUI("Uploading video...", 0);

  const form = new FormData();
  form.append("file", selectedFile);
  form.append("layout_mode", document.querySelector('input[name="layout_mode"]:checked').value);
  form.append("auto_crop", String(autoCropToggle.checked));
  form.append("video_bitrate_kbps", bitrateSelect.value);

  const xhr = new XMLHttpRequest();
  xhr.open("POST", "/api/jobs", true);
  xhr.upload.onprogress = (e) => {
    if (e.lengthComputable) {
      const pct = Math.round((e.loaded / e.total) * 100);
      updateProgressUI("Uploading video...", pct);
    }
  };
  xhr.onload = () => {
    if (xhr.status >= 200 && xhr.status < 300) {
      const data = JSON.parse(xhr.responseText);
      activeJobId = data.job.id;
      updateProgressUI("Analyzing video...", 2);
      pollJob(activeJobId);
    } else {
      convertBtn.disabled = false;
      errorBanner.textContent = `Upload error (${xhr.status}): ${xhr.responseText}`;
      errorBanner.classList.remove("hidden");
    }
  };
  xhr.onerror = () => {
    convertBtn.disabled = false;
    errorBanner.textContent = "Network error uploading video to local server.";
    errorBanner.classList.remove("hidden");
  };
  xhr.send(form);
});

pushBtn.addEventListener("click", async () => {
  if (!activeJobId) return;
  pushBtn.disabled = true;
  pushBtn.textContent = "Pushing via ADB...";
  try {
    const res = await fetch(`/api/jobs/${activeJobId}/push`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.detail || "Push failed");
    }
    showAdbSuccess(data.push);
  } catch (err) {
    adbResultBox.className = "adb-result adb-error";
    adbResultBox.textContent = `ADB Push Failed: ${err.message}`;
    adbResultBox.classList.remove("hidden");
  } finally {
    pushBtn.textContent = "Push to Phone (ADB)";
    refreshHealth();
  }
});

refreshBtn.addEventListener("click", () => {
  refreshHealth();
  refreshHistory();
});

refreshHealth();
refreshHistory();
setInterval(refreshHealth, 8000);
