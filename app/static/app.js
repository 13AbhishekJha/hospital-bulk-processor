// Hospital Bulk Processor UI — vanilla JS, no build step.
(() => {
  const $ = (id) => document.getElementById(id);
  const state = { file: null, job: null, ws: null, pollTimer: null };
  const TERMINAL = new Set(["completed", "partially_failed", "failed", "rolled_back"]);

  // ---------- helpers ----------
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const label = (s) => String(s).replace(/_/g, " ");
  function toast(msg, isError = false) {
    const t = $("toast");
    t.textContent = msg;
    t.className = "toast" + (isError ? " error" : "");
    clearTimeout(t._h);
    t._h = setTimeout(() => t.classList.add("hidden"), 4000);
  }
  async function api(path, opts = {}) {
    const res = await fetch(path, opts);
    let body = null;
    try { body = await res.json(); } catch (_) { /* empty */ }
    if (!res.ok) {
      const err = new Error((body && (typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail))) || res.statusText);
      err.status = res.status; err.body = body;
      throw err;
    }
    return body;
  }
  function formData() { const fd = new FormData(); fd.append("file", state.file); return fd; }

  // ---------- health ----------
  async function checkHealth() {
    try {
      const h = await api("/health");
      $("max-rows").textContent = h.max_rows;
      $("health").className = "health " + (h.upstream_reachable ? "up" : "down");
      $("health-text").textContent = h.upstream_reachable ? "Upstream API reachable" : "Upstream API unreachable";
    } catch (_) {
      $("health").className = "health down";
      $("health-text").textContent = "Service unreachable";
    }
  }

  // ---------- file selection ----------
  function setFile(f) {
    state.file = f;
    $("dz-text").innerHTML = f ? `<strong>${esc(f.name)}</strong> · ${(f.size / 1024).toFixed(1)} KB` : "<strong>Drop a CSV here</strong> or click to browse";
    $("dropzone").classList.toggle("has-file", !!f);
    $("btn-validate").disabled = $("btn-process").disabled = !f;
    $("validation-card").classList.add("hidden");
  }
  $("file-input").addEventListener("change", (e) => setFile(e.target.files[0] || null));
  const dz = $("dropzone");
  ["dragenter", "dragover"].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.add("drag"); }));
  ["dragleave", "drop"].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.remove("drag"); }));
  dz.addEventListener("drop", (e) => { const f = e.dataTransfer.files[0]; if (f) setFile(f); });

  // ---------- validation ----------
  function renderValidation(v) {
    $("validation-card").classList.remove("hidden");
    $("validation-summary").innerHTML = `
      <span class="pill ${v.valid ? "ok" : "bad"}">${v.valid ? "Valid" : "Invalid"}</span>
      <span class="pill">${v.total_rows} / ${v.max_rows} rows</span>
      <span class="pill bad">${v.errors.length} errors</span>
      <span class="pill warn">${v.warnings.length} warnings</span>`;
    const issue = (i, cls) => `<li class="${cls}">${i.row ? `Row ${i.row}${i.field ? ` · ${esc(i.field)}` : ""}: ` : ""}${esc(i.message)}</li>`;
    $("validation-issues").innerHTML = v.errors.map((i) => issue(i, "error")).join("") + v.warnings.map((i) => issue(i, "warning")).join("");
    $("preview-table").querySelector("tbody").innerHTML = v.preview.length
      ? v.preview.map((h) => `<tr><td>${h.row}</td><td>${esc(h.name)}</td><td>${esc(h.address)}</td><td>${esc(h.phone || "—")}</td></tr>`).join("")
      : `<tr><td colspan="4" class="muted">No valid rows</td></tr>`;
  }
  $("btn-validate").addEventListener("click", async () => {
    try { renderValidation(await api("/hospitals/bulk/validate", { method: "POST", body: formData() })); }
    catch (e) { toast(e.message, true); }
  });

  // ---------- processing ----------
  $("btn-process").addEventListener("click", async () => {
    $("btn-process").disabled = true;
    try {
      const job = await api("/hospitals/bulk?async=true", { method: "POST", body: formData() });
      toast("Batch started: " + job.batch_id);
      trackJob(job);
      loadHistory();
    } catch (e) {
      if (e.status === 422 && e.body && e.body.validation) { renderValidation(e.body.validation); toast("CSV validation failed", true); }
      else toast(e.message, true);
    } finally { $("btn-process").disabled = !state.file; }
  });

  function trackJob(job) {
    stopTracking();
    renderJob(job);
    connectWS(job.batch_id);
  }
  function stopTracking() {
    if (state.ws) { state.ws.onclose = null; state.ws.close(); state.ws = null; }
    clearInterval(state.pollTimer); state.pollTimer = null;
  }
  function setConn(text, live) { $("conn").textContent = text; $("conn").className = "conn" + (live ? " live" : ""); }

  // Real-time updates over WebSocket; falls back to HTTP polling if WS unavailable.
  function connectWS(batchId) {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    let ws;
    try { ws = new WebSocket(`${proto}://${location.host}/ws/bulk/${batchId}`); }
    catch (_) { return startPolling(batchId); }
    state.ws = ws;
    ws.onopen = () => setConn("● live (WebSocket)", true);
    ws.onmessage = (m) => {
      const msg = JSON.parse(m.data);
      if (msg.job && msg.job.batch_id === (state.job && state.job.batch_id)) renderJob(msg.job);
      if (msg.event === "finished" || msg.event === "rolled_back") loadHistory();
    };
    ws.onerror = () => {};
    ws.onclose = () => { if (state.ws === ws) { state.ws = null; startPolling(batchId); } };
  }
  function startPolling(batchId) {
    setConn("polling", false);
    clearInterval(state.pollTimer);
    state.pollTimer = setInterval(async () => {
      try {
        const job = await api(`/hospitals/bulk/${batchId}`);
        renderJob(job);
        if (TERMINAL.has(job.status)) { clearInterval(state.pollTimer); setConn("idle", false); }
      } catch (_) { /* keep polling */ }
    }, 1000);
  }

  function renderJob(job) {
    const prev = state.job && state.job.batch_id === job.batch_id ? state.job : null;
    state.job = job;
    $("job-empty").classList.add("hidden");
    $("job-body").classList.remove("hidden");
    $("job-batch").textContent = job.batch_id;
    const st = $("job-status"); st.textContent = label(job.status); st.className = "badge s-" + job.status;
    const bar = $("bar");
    bar.style.width = job.progress.percent + "%";
    bar.className = "bar" + (job.status === "completed" ? " done" : TERMINAL.has(job.status) ? " warn" : "");
    $("st-total").textContent = job.total_hospitals;
    $("st-ok").textContent = job.processed_hospitals;
    $("st-fail").textContent = job.failed_hospitals;
    $("st-time").textContent = job.processing_time_seconds.toFixed(1) + "s";
    $("st-active").textContent = job.batch_activated ? "Yes" : "No";
    const err = $("job-error"); err.textContent = job.error || ""; err.classList.toggle("hidden", !job.error);
    $("btn-resume").classList.toggle("hidden", !job.resumable);
    $("btn-rollback").classList.toggle("hidden", !TERMINAL.has(job.status) || job.status === "rolled_back" || job.processed_hospitals === 0);

    const prevRows = prev ? Object.fromEntries(prev.hospitals.map((h) => [h.row, h.status])) : {};
    $("rows-table").querySelector("tbody").innerHTML = job.hospitals.map((h) => `
      <tr class="${prevRows[h.row] && prevRows[h.row] !== h.status ? "flash" : ""}">
        <td>${h.row}</td><td>${esc(h.name)}</td><td>${h.hospital_id ?? "—"}</td>
        <td><span class="badge s-${h.status}">${label(h.status)}</span></td>
        <td>${h.attempts}</td><td class="err">${esc(h.error || "")}</td>
      </tr>`).join("");
    if (!$("json").classList.contains("hidden")) $("json").textContent = JSON.stringify(job, null, 2);
  }

  $("btn-resume").addEventListener("click", async () => {
    const id = state.job.batch_id;
    try {
      const job = await api(`/hospitals/bulk/${id}/resume?async=true`, { method: "POST" });
      toast("Resuming batch…");
      renderJob(job);
      if (!state.ws) connectWS(id);
    } catch (e) { toast(e.message, true); }
  });
  $("btn-rollback").addEventListener("click", async () => {
    if (!confirm("Delete every hospital in this batch from the Hospital Directory?")) return;
    try { renderJob(await api(`/hospitals/bulk/${state.job.batch_id}`, { method: "DELETE" })); toast("Batch rolled back"); loadHistory(); }
    catch (e) { toast(e.message, true); }
  });
  $("btn-upstream").addEventListener("click", async () => {
    try {
      const list = await api(`/hospitals/bulk/${state.job.batch_id}/upstream`);
      const active = list.filter((h) => h.active).length;
      toast(`Upstream has ${list.length} hospital(s) for this batch · ${active} active`);
      const pre = $("json"); pre.classList.remove("hidden"); pre.textContent = JSON.stringify(list, null, 2);
    } catch (e) { toast(e.message, true); }
  });
  $("btn-json").addEventListener("click", () => {
    const pre = $("json"); pre.classList.toggle("hidden");
    pre.textContent = JSON.stringify(state.job, null, 2);
  });

  // ---------- history ----------
  async function loadHistory() {
    try {
      const jobs = await api("/hospitals/bulk");
      $("history").innerHTML = jobs.length ? jobs.map((j) => `
        <li class="item" data-id="${j.batch_id}">
          <div><div class="bid">${j.batch_id.slice(0, 8)}… ${esc(j.file_name || "")}</div>
          <div class="meta">${new Date(j.created_at).toLocaleTimeString()} · ${j.processed_hospitals}/${j.total_hospitals} created${j.failed_hospitals ? ` · ${j.failed_hospitals} failed` : ""}</div></div>
          <span class="badge s-${j.status}">${label(j.status)}</span>
        </li>`).join("") : `<li class="muted">No batches yet</li>`;
    } catch (_) { /* ignore */ }
  }
  $("history").addEventListener("click", async (e) => {
    const li = e.target.closest("li.item"); if (!li) return;
    try { trackJob(await api(`/hospitals/bulk/${li.dataset.id}`)); } catch (err) { toast(err.message, true); }
  });
  $("btn-refresh").addEventListener("click", loadHistory);

  checkHealth(); loadHistory();
})();
