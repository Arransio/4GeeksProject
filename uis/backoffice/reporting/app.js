/* =========================================================================
   HealthCore — KPIs Ejecutivos Dashboard (app.js)
   Consume GET /reporting/kpis/summary desde services/reporting/api.py
   y renderiza cada KPI de company-BRIEFING.md §KPIs a Medir.

   KPIs mostrados:
   1. Volumen de incidencias por severidad
   2. Volumen de incidencias por país
   3. Tiempo medio de resolución (MTTR)
   4. Tasa de reincidencia (reopened/total)
   5. Incidencias críticas abiertas
   6. Distribución por área responsable
   7. Tasa de cumplimiento de SLA

   Stakeholders: Dra. Okonkwo, Claire Whitfield, James Osei, Diane Foster
   ========================================================================= */

(function () {
  "use strict";

  const REPORTING_API = "http://127.0.0.1:8767/reporting";

  // ── DOM refs ──
  const $ = (id) => document.getElementById(id);
  const periodDisplay = $("period-display");
  const refreshBtn = $("refresh-button");
  const detailRows = $("detail-rows");

  // ── Load and render ──
  async function loadKPIs() {
    try {
      const resp = await fetch(`${REPORTING_API}/kpis/summary`);
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      renderAll(data);
    } catch (err) {
      showError(`No se pudieron cargar los KPIs: ${err.message}`);
    }
  }

  function renderAll(periods) {
    if (!periods || periods.length === 0) {
      showEmpty();
      return;
    }

    // Use the most recent period as primary display
    const current = periods[0];
    const periodLabel = current.period_date.slice(0, 7); // YYYY-MM
    periodDisplay.textContent = `Período: ${periodLabel}`;

    renderSeverityVolume(current);
    renderCountryVolume(current);
    renderMTTR(current);
    renderReopenRate(current);
    renderCriticalOpen(current);
    renderAreaDistribution(current);
    renderSLA(current);
    renderDetailTable(current, periodLabel);
  }

  // ── 1. Volumen por severidad ──
  function renderSeverityVolume(data) {
    const container = $("chart-severity");
    const sev = data.by_severity || {};
    const total = Object.values(sev).reduce((a, b) => a + b, 0);
    if (total === 0) {
      container.innerHTML = '<div class="kpi-loading">Sin datos</div>';
      return;
    }
    const order = ["Crítica", "Alta", "Media", "Baja"];
    let html = '<div class="bar-chart">';
    order.forEach((s) => {
      const count = sev[s] || 0;
      const pct = total > 0 ? (count / total) * 100 : 0;
      const cls = "severity-" + s.toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "");
      html += `
        <div class="bar-row">
          <span class="bar-label">${s}</span>
          <div class="bar-track"><div class="bar-fill ${cls}" style="width:${pct}%"></div></div>
          <span class="bar-value">${count}</span>
        </div>`;
    });
    html += '</div>';
    container.innerHTML = html;
  }

  // ── 2. Volumen por país ──
  function renderCountryVolume(data) {
    const container = $("chart-country");
    const countries = data.by_country || {};
    const entries = Object.entries(countries);
    if (entries.length === 0) {
      container.innerHTML = '<div class="kpi-loading">Sin datos</div>';
      return;
    }
    const total = entries.reduce((s, [, v]) => s + v, 0);
    let html = '<div class="bar-chart">';
    entries.forEach(([country, count]) => {
      const pct = total > 0 ? (count / total) * 100 : 0;
      const cls = country.toLowerCase().includes("reino") ? "country-uk" : "country-us";
      html += `
        <div class="bar-row">
          <span class="bar-label">${country}</span>
          <div class="bar-track"><div class="bar-fill ${cls}" style="width:${pct}%"></div></div>
          <span class="bar-value">${count}</span>
        </div>`;
    });
    html += '</div>';
    container.innerHTML = html;
  }

  // ── 3. MTTR ──
  function renderMTTR(data) {
    const container = $("chart-mttr");
    const mttr = data.mttr_hours;
    if (mttr == null) {
      container.innerHTML = '<div class="kpi-loading">Sin datos de resolución</div>';
      return;
    }
    container.innerHTML = `
      <div class="metric-row">
        <div class="metric-card">
          <span class="metric-value">${mttr.toFixed(1)}</span>
          <span class="metric-label">horas (promedio)</span>
        </div>
        <div class="metric-card">
          <span class="metric-value">${(mttr / 24).toFixed(1)}</span>
          <span class="metric-label">días (promedio)</span>
        </div>
      </div>`;
  }

  // ── 4. Tasa de reincidencia ──
  function renderReopenRate(data) {
    const container = $("chart-reopen");
    const rate = data.reopened_rate;
    if (rate == null) {
      container.innerHTML = '<div class="kpi-loading">Sin datos</div>';
      return;
    }
    const pct = (rate * 100).toFixed(1);
    const cls = rate > 0.2 ? "metric-critical" : rate > 0.1 ? "metric-warning" : "metric-good";
    let note = "";
    if (rate <= 0.1) note = "Tasa saludable";
    else if (rate <= 0.2) note = "Requiere atención";
    else note = "Alerta: tasa elevada";
    container.innerHTML = `
      <div class="metric-row">
        <div class="metric-card ${cls}">
          <span class="metric-value">${pct}%</span>
          <span class="metric-label">reabiertas / total</span>
        </div>
        <div class="metric-card">
          <span class="metric-value" style="font-size:14px;font-weight:400;">${note}</span>
        </div>
      </div>`;
  }

  // ── 5. Incidencias críticas abiertas ──
  function renderCriticalOpen(data) {
    const container = $("chart-critical");
    const count = data.critical_open || 0;
    const cls = count > 0 ? "metric-critical" : "metric-good";
    const note = count > 0 ? `${count} crítica(s) sin resolver — requiere acción inmediata` : "No hay críticas abiertas";
    container.innerHTML = `
      <div class="metric-row">
        <div class="metric-card ${cls}">
          <span class="metric-value">${count}</span>
          <span class="metric-label">críticas abiertas</span>
        </div>
        <div class="metric-card">
          <span class="metric-value" style="font-size:14px;font-weight:400;">${note}</span>
        </div>
      </div>`;
  }

  // ── 6. Distribución por área responsable ──
  function renderAreaDistribution(data) {
    const container = $("chart-area");
    const areas = data.by_area || {};
    const entries = Object.entries(areas);
    if (entries.length === 0) {
      container.innerHTML = '<div class="kpi-loading">Sin datos</div>';
      return;
    }
    const total = entries.reduce((s, [, v]) => s + v, 0);
    let html = '<div class="bar-chart">';
    entries.forEach(([area, count]) => {
      const pct = total > 0 ? (count / total) * 100 : 0;
      html += `
        <div class="bar-row">
          <span class="bar-label" style="width:180px;text-align:left;">${area}</span>
          <div class="bar-track"><div class="bar-fill area-default" style="width:${pct}%"></div></div>
          <span class="bar-value">${count}</span>
        </div>`;
    });
    html += '</div>';
    container.innerHTML = html;
  }

  // ── 7. Tasa de cumplimiento SLA ──
  function renderSLA(data) {
    const container = $("chart-sla");
    const rate = data.sla_compliance_rate;
    const eligible = data.sla_eligible_count || 0;
    if (rate == null || eligible === 0) {
      container.innerHTML = '<div class="kpi-loading">Sin incidencias elegibles para SLA</div>';
      return;
    }
    const pct = (rate * 100).toFixed(0);
    const cls = rate >= 0.95 ? "metric-good" : rate >= 0.8 ? "metric-warning" : "metric-critical";
    let note = rate >= 0.95 ? "Cumplimiento excelente" : rate >= 0.8 ? "Dentro del objetivo" : "Por debajo del objetivo";
    container.innerHTML = `
      <div class="metric-row">
        <div class="metric-card ${cls}">
          <span class="metric-value">${pct}%</span>
          <span class="metric-label">cumplimiento SLA</span>
        </div>
        <div class="metric-card">
          <span class="metric-value" style="font-size:20px;">${eligible}</span>
          <span class="metric-label">incidencias evaluadas</span>
        </div>
        <div class="metric-card">
          <span class="metric-value" style="font-size:14px;font-weight:400;">${note}</span>
        </div>
      </div>`;
  }

  // ── Detail table ──
  function renderDetailTable(data, period) {
    const total = data.total_incidents || 0;
    const critical = data.critical_open || 0;
    const mttr = data.mttr_hours != null ? `${data.mttr_hours.toFixed(1)} h` : "—";
    const reopen = data.reopened_rate != null ? `${(data.reopened_rate * 100).toFixed(1)}%` : "—";
    const sla = data.sla_compliance_rate != null ? `${(data.sla_compliance_rate * 100).toFixed(0)}%` : "—";
    const slaEligible = data.sla_eligible_count || 0;

    detailRows.innerHTML = `
      <tr><td><strong>Volumen total</strong></td><td>${total}</td><td>${period}</td><td>Incidencias registradas en el período</td></tr>
      <tr><td><strong>Volumen por severidad</strong></td><td>${formatDict(data.by_severity)}</td><td>${period}</td><td>Crítica / Alta / Media / Baja</td></tr>
      <tr><td><strong>Volumen por país</strong></td><td>${formatDict(data.by_country)}</td><td>${period}</td><td>US / UK</td></tr>
      <tr><td><strong>MTTR</strong></td><td>${mttr}</td><td>${period}</td><td>Tiempo medio de resolución</td></tr>
      <tr><td><strong>Tasa de reincidencia</strong></td><td>${reopen}</td><td>${period}</td><td>Reabiertas / total</td></tr>
      <tr><td><strong>Críticas abiertas</strong></td><td class="${critical > 0 ? 'status-critical' : 'status-ok'}">${critical}</td><td>${period}</td><td>${critical > 0 ? 'Requiere acción' : 'Sin alertas'}</td></tr>
      <tr><td><strong>Distribución por área</strong></td><td>${formatDict(data.by_area)}</td><td>${period}</td><td>Áreas responsables</td></tr>
      <tr><td><strong>Cumplimiento SLA</strong></td><td class="${slaEligible > 0 ? 'status-ok' : ''}">${sla} (${slaEligible} elegibles)</td><td>${period}</td><td>${slaEligible > 0 ? `Umbrales: Crítica<72h, Alta<7d, Media<14d, Baja<30d` : 'Sin datos'}</td></tr>
    `;
  }

  // ── Helpers ──
  function formatDict(d) {
    if (!d || Object.keys(d).length === 0) return "—";
    return Object.entries(d).map(([k, v]) => `${k}: ${v}`).join(" | ");
  }

  function showError(msg) {
    document.querySelectorAll(".kpi-chart").forEach((el) => {
      el.innerHTML = `<div class="kpi-loading" style="color:var(--red,#a33e36)">${msg}</div>`;
    });
    detailRows.innerHTML = `<tr><td colspan="4" class="empty-state">${msg}</td></tr>`;
  }

  function showEmpty() {
    document.querySelectorAll(".kpi-chart").forEach((el) => {
      el.innerHTML = '<div class="kpi-loading">No hay datos de KPIs disponibles. Ejecute el pipeline primero.</div>';
    });
    detailRows.innerHTML = '<tr><td colspan="4" class="empty-state">Ejecute el pipeline de reporting para ver datos.</td></tr>';
  }

  // ── Init ──
  refreshBtn.addEventListener("click", loadKPIs);
  loadKPIs();
})();