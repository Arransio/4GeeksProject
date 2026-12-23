/* RFP Intake — HealthCore Operations Backoffice */

const API_BASE = '/rfp';

// ─── DOM refs ───
const uploadForm = document.getElementById('uploadForm');
const fileInput = document.getElementById('fileInput');
const uploadBtn = document.getElementById('uploadBtn');
const uploadStatus = document.getElementById('uploadStatus');
const statusFilter = document.getElementById('statusFilter');
const refreshBtn = document.getElementById('refreshBtn');
const ticketsContainer = document.getElementById('ticketsContainer');
const ticketModal = document.getElementById('ticketModal');
const ticketDetail = document.getElementById('ticketDetail');
const closeModal = document.getElementById('closeModal');

// ─── State ───
let pollIntervals = {};

// ─── Init ───
document.addEventListener('DOMContentLoaded', () => {
    loadTickets();
});

// ─── Upload ───
uploadForm.addEventListener('submit', async (e) => {
    e.preventDefault();

    const file = fileInput.files[0];
    if (!file) {
        showUploadStatus('Por favor selecciona un archivo PDF.', 'error');
        return;
    }

    const formData = new FormData();
    formData.append('file', file);

    uploadBtn.disabled = true;
    uploadBtn.textContent = '⏳ Subiendo...';
    showUploadStatus('Subiendo y analizando...', false);

    try {
        const res = await fetch(`${API_BASE}/upload`, {
            method: 'POST',
            body: formData
        });

        if (!res.ok) {
            const err = await res.json().catch(() => ({}));
            throw new Error(err.detail || `Error ${res.status}`);
        }

        const data = await res.json();
        const ticketId = data.ticket_id;

        showUploadStatus(
            `✅ RFP subida exitosamente. Ticket: <code>${ticketId}</code>. Analizando...`,
            'success'
        );

        fileInput.value = '';
        loadTickets();

        // Poll this ticket until it completes
        startPolling(ticketId);

    } catch (err) {
        showUploadStatus(`❌ Error: ${err.message}`, 'error');
    } finally {
        uploadBtn.disabled = false;
        uploadBtn.textContent = '⬆ Subir y analizar';
    }
});

// ─── List Tickets ───
async function loadTickets() {
    const filter = statusFilter.value;
    const url = filter ? `${API_BASE}/tickets?status=${filter}` : `${API_BASE}/tickets`;

    try {
        const res = await fetch(url);
        if (!res.ok) throw new Error(`Error ${res.status}`);

        const data = await res.json();
        const tickets = data.tickets || data || [];

        if (!Array.isArray(tickets) || tickets.length === 0) {
            ticketsContainer.innerHTML = `
                <div class="empty-state">
                    <div class="icon">📂</div>
                    <p>No hay tickets de RFP aún.</p>
                    <p style="font-size:0.85rem;color:var(--muted)">
                        Sube un PDF para comenzar el análisis.
                    </p>
                </div>
            `;
            return;
        }

        renderTicketTable(tickets);
    } catch (err) {
        ticketsContainer.innerHTML = `
            <div class="empty-state">
                <div class="icon">⚠️</div>
                <p>Error al cargar tickets: ${err.message}</p>
            </div>
        `;
    }
}

function renderTicketTable(tickets) {
    let html = `
        <div class="table-wrap">
        <table>
            <thead>
                <tr>
                    <th>Ticket ID</th>
                    <th>Cliente</th>
                    <th>Estado</th>
                    <th>Clasificación</th>
                    <th>Fecha</th>
                </tr>
            </thead>
            <tbody>
    `;

    for (const t of tickets) {
        const clientName = t.metadata?.client_name
            ? t.metadata.client_name.replace(/^.*\n/, '')  // strip prefix like "Organization Overview\n"
            : (t.ticket_id || '').slice(0, 8) + '...';
        const valid = isRfpValid(t);
            const classification = valid !== undefined
                ? (valid ? '✅ Válida' : '❌ Inválida')
                : t.rejection_reason || '—';
        const createdAt = t.created_at ? new Date(t.created_at).toLocaleString() : '—';

        html += `
            <tr onclick="openTicketDetail('${t.ticket_id}')">
                <td><code>${t.ticket_id}</code></td>
                <td>${escapeHtml(clientName)}</td>
                <td><span class="badge ${t.status}">${statusLabel(t.status)}</span></td>
                <td>${escapeHtml(classification)}</td>
                <td>${createdAt}</td>
            </tr>
        `;
    }

    html += '</tbody></table></div>';
    ticketsContainer.innerHTML = html;
}

function isRfpValid(ticket) {
    // classification_summary puede tener es_valida en top level o dentro de classification
    const cs = ticket.classification_summary;
    if (!cs) return ticket.is_valid;
    if (typeof cs === 'object') {
        if (cs.es_valida !== undefined) return cs.es_valida;
        if (cs.classification && cs.classification.es_valida !== undefined) return cs.classification.es_valida;
    }
    return ticket.is_valid;
}

function statusLabel(status) {
    const labels = {
        'analizando': '🔍 Analizando',
        'analisis_completo': '✅ Completo',
        'descartado': '❌ Descartado'
    };
    return labels[status] || status;
}

// ─── Ticket Detail ───
async function openTicketDetail(ticketId) {
    ticketModal.classList.remove('hidden');
    ticketDetail.innerHTML = '<p class="loading">Cargando detalle...</p>';

    try {
        const res = await fetch(`${API_BASE}/tickets/${ticketId}`);
        if (!res.ok) throw new Error(`Error ${res.status}`);

        const data = await res.json();
        renderTicketDetail(data);
    } catch (err) {
        ticketDetail.innerHTML = `<p class="empty-state">⚠️ Error: ${err.message}</p>`;
    }
}

function renderTicketDetail(data) {
    const t = data.ticket || data;
    const metadata = t.metadata || {};
    const sections = data.department_sections || [];
    const flags = data.compliance_flags || [];

    const isProcessing = t.status === 'analizando' || t.status === 'pending';

    let html = `
        <div class="detail-section">
            <h4>🎫 Ticket <code>${t.ticket_id}</code></h4>
            <table>
                <tr><td>Estado</td><td><span class="badge ${t.status}">${statusLabel(t.status)}</span></td></tr>
                <tr><td>Clasificación</td><td>${escapeHtml(t.classification_summary || '—')}</td></tr>
                <tr><td>Válida</td><td>${t.is_valid ? '✅ Sí' : '❌ No'}</td></tr>
                ${t.rejection_reason ? `<tr><td>Motivo rechazo</td><td>${escapeHtml(t.rejection_reason)}</td></tr>` : ''}
                <tr><td>Creación</td><td>${t.created_at ? new Date(t.created_at).toLocaleString() : '—'}</td></tr>
            </table>
        </div>
    `;

    // Metadata
    if (t.status === 'analisis_completo' && metadata.client_name) {
        html += `
            <div class="detail-section">
                <h4>📋 Metadatos</h4>
                <table>
                    <tr><td>Cliente</td><td>${escapeHtml(metadata.client_name)}</td></tr>
                    <tr><td>País</td><td>${escapeHtml(metadata.client_country || '—')}</td></tr>
                    <tr><td>Moneda</td><td>${escapeHtml(metadata.currency || '—')}</td></tr>
                    <tr><td>Presupuesto</td><td>${metadata.budget_range_low ? `$${metadata.budget_range_low.toLocaleString()} — $${metadata.budget_range_high.toLocaleString()}` : '—'}</td></tr>
                    <tr><td>Legibilidad (Flesch)</td><td>${metadata.readability_flesch != null ? metadata.readability_flesch.toFixed(1) : '—'}</td></tr>
                    <tr><td>Legibilidad (Dale-Chall)</td><td>${metadata.readability_dalechall != null ? metadata.readability_dalechall.toFixed(1) : '—'}</td></tr>
                    <tr><td>Palabras</td><td>${metadata.word_count ? metadata.word_count.toLocaleString() : '—'}</td></tr>
                    <tr><td>Resumen ejecutivo</td><td>${escapeHtml(metadata.executive_summary || '—')}</td></tr>
                    <tr><td>Recomendación</td><td>${escapeHtml(metadata.recommendation || '—')}</td></tr>
                </table>
            </div>
        `;
    }

    // Department sections
    if (sections.length > 0) {
        html += `
            <div class="detail-section">
                <h4>🏢 Análisis por Departamento</h4>
        `;
        for (const s of sections) {
            const deptNames = { revenue: 'Revenue Cycle', clinical: 'Clinical Operations', compliance: 'Compliance' };
            html += `
                <div class="dept-card" style="margin-bottom:12px;padding:12px;background:var(--bg);border-radius:6px;">
                    <strong>${deptNames[s.department_id] || s.department_id}</strong>
                    ${s.contains_phi ? '<span class="flag-critical" style="display:inline-block;margin-left:8px;padding:1px 6px;font-size:0.8rem">⚠️ PHI detectada</span>' : ''}
                    <span style="margin-left:8px;font-size:0.85rem;color:var(--muted)">confianza: ${(s.confidence * 100).toFixed(0)}%</span>
                    <p style="margin:6px 0 4px;font-size:0.9rem">${escapeHtml(s.summary || '')}</p>
                    ${s.key_aspects && s.key_aspects.length > 0 ? `
                        <ul style="margin:4px 0 0;padding-left:20px;font-size:0.85rem">
                            ${s.key_aspects.map(a => `<li>${escapeHtml(a)}</li>`).join('')}
                        </ul>
                    ` : ''}
                </div>
            `;
        }
        html += `</div>`;
    }

    // Compliance flags
    if (flags.length > 0) {
        html += `
            <div class="detail-section">
                <h4>🚩 Compliance Flags</h4>
        `;
        for (const f of flags) {
            const severityClass = f.severity === 'critical' ? 'flag-critical' : f.severity === 'warning' ? 'flag-warning' : 'flag-info';
            html += `
                <div class="${severityClass}">
                    <strong>${f.flag_type}</strong> (${f.severity})
                    ${f.detail ? `<br><span style="font-size:0.85rem">${escapeHtml(f.detail)}</span>` : ''}
                </div>
            `;
        }
        html += `</div>`;
    }

    // Reprocess button for descartado tickets
    if (t.status === 'descartado') {
        html += `
            <div class="detail-section" style="text-align:right">
                <button class="text-button" onclick="reprocessTicket('${t.ticket_id}')">
                    🔄 Reprocesar
                </button>
            </div>
        `;
    }

    ticketDetail.innerHTML = html;
}

async function reprocessTicket(ticketId) {
    ticketDetail.innerHTML = '<p class="loading">Reprocesando...</p>';

    try {
        const res = await fetch(`${API_BASE}/tickets/${ticketId}/reprocess`, {
            method: 'POST'
        });

        if (!res.ok) {
            const err = await res.json().catch(() => ({}));
            throw new Error(err.detail || `Error ${res.status}`);
        }

        const data = await res.json();
        ticketDetail.innerHTML = `
            <p class="status-message success">✅ Reprocesando ticket <code>${ticketId}</code></p>
            <p class="loading">El análisis se está ejecutando...</p>
        `;

        loadTickets();
        startPolling(ticketId);
    } catch (err) {
        ticketDetail.innerHTML = `<p class="status-message error">❌ Error: ${err.message}</p>`;
    }
}

// ─── Polling ───
function startPolling(ticketId) {
    // Clear existing poll for this ID
    if (pollIntervals[ticketId]) {
        clearInterval(pollIntervals[ticketId]);
    }

    pollIntervals[ticketId] = setInterval(async () => {
        try {
            const res = await fetch(`${API_BASE}/tickets/${ticketId}`);
            if (!res.ok) {
                clearInterval(pollIntervals[ticketId]);
                delete pollIntervals[ticketId];
                return;
            }

            const data = await res.json();
            const t = data.ticket || data;

            // If no longer processing, stop polling and refresh
            if (t.status === 'analisis_completo' || t.status === 'descartado') {
                clearInterval(pollIntervals[ticketId]);
                delete pollIntervals[ticketId];
                loadTickets();

                // If modal is open for this ticket, update it
                if (!ticketModal.classList.contains('hidden')) {
                    renderTicketDetail(data);
                }
            }
        } catch {
            clearInterval(pollIntervals[ticketId]);
            delete pollIntervals[ticketId];
        }
    }, 2000);
}

// ─── Events ───
statusFilter.addEventListener('change', loadTickets);
refreshBtn.addEventListener('click', loadTickets);

closeModal.addEventListener('click', () => {
    ticketModal.classList.add('hidden');
});

ticketModal.addEventListener('click', (e) => {
    if (e.target === ticketModal) {
        ticketModal.classList.add('hidden');
    }
});

// Close modal on Escape
document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
        ticketModal.classList.add('hidden');
    }
});

// ─── Helpers ───
function showUploadStatus(msg, type) {
    uploadStatus.innerHTML = msg;
    uploadStatus.className = 'status-message';
    if (type === 'success') uploadStatus.classList.add('success');
    else if (type === 'error') uploadStatus.classList.add('error');
    else uploadStatus.classList.add('hidden');
}

function escapeHtml(str) {
    if (!str) return '';
    const div = document.createElement('div');
    div.textContent = str;
    return div.innerHTML;
}