// Capa de acceso a la API del backend.
import { authEnabled, supabase } from './supabaseClient';

export const API_BASE = import.meta.env.VITE_API_BASE || 'http://127.0.0.1:8000';

// Token de sesión de Supabase (si el login está activo). Se mantiene
// actualizado vía onAuthStateChange en AppShell.
let _accessToken = '';
export function setAccessToken(token) {
  _accessToken = token || '';
}

/** Drop-in fetch que inyecta la sesión en todas las llamadas al backend.
 *  La web NUNCA manda la clave de la API (X-API-Key): todo lo que se compila
 *  acá queda público en el navegador. Esa clave es solo para pg_cron. */
export async function apiFetch(url, options = {}) {
  const headers = new Headers(options.headers || {});
  if (authEnabled && _accessToken) {
    headers.set('Authorization', `Bearer ${_accessToken}`);
  }
  const request = () => fetch(url, { ...options, headers });
  try {
    return await request();
  } catch (err) {
    // "Failed to fetch": casi siempre Render despertando (o un corte de red).
    // Se reintenta UNA vez, salvo los POST (buscar, mandar un mail…): repetirlos
    // podría hacer la acción dos veces.
    if (err?.name === 'AbortError') throw err;
    const method = (options.method || 'GET').toUpperCase();
    if (method !== 'POST') {
      await new Promise((resolve) => setTimeout(resolve, RETRY_DELAY_MS));
      try {
        return await request();
      } catch { /* sigue abajo con el mensaje claro */ }
    }
    throw new Error(SERVER_WAKING_MESSAGE);
  }
}

const RETRY_DELAY_MS = 3000;
export const SERVER_WAKING_MESSAGE =
  'El servidor está arrancando (o se cortó la conexión). Probá de nuevo en unos segundos.';

export async function getJson(path) {
  const res = await apiFetch(`${API_BASE}${path}`);
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(body.detail || `Error ${res.status} en ${path}`);
  }
  return res.json();
}

const PAGE_SIZE = 500;

/**
 * Trae TODOS los contactos paginando de a 500 hasta agotar.
 * El backend limita cada página a 500; sin este loop, el contacto 501+
 * sería invisible en la UI.
 */
export async function fetchAllContacts() {
  const all = [];
  for (let offset = 0; ; offset += PAGE_SIZE) {
    const page = await getJson(`/contacts?limit=${PAGE_SIZE}&offset=${offset}`);
    all.push(...page);
    if (page.length < PAGE_SIZE) break;
  }
  return all;
}

export const fetchers = {
  health: () => getJson('/health'),
  contacts: fetchAllContacts,
  summary: () => getJson('/summary'),
  metrics: () => getJson('/metrics'),
  imports: () => getJson('/imports'),
  capabilities: () => getJson('/capabilities'),
  reporting: () => getJson('/reporting/overview'),
  cycle: () => getJson('/cycle'),
  templates: () => getJson('/templates'),
  cvFiles: () => getJson('/cv-files'),
  schedules: () => getJson('/schedules'),
  emailJobs: () => getJson('/email-jobs'),
  gmailStatus: () => getJson('/gmail/status'),
  templateStats: () => getJson('/engagement/template-stats'),
  sectorDefaults: () => getJson('/sector-defaults'),
};

// ── Career / Agente de RRHH ──────────────────────────────────────────────────

export async function fetchCareerSessions() {
  return getJson('/career/sessions');
}

export async function createCareerSession() {
  const res = await apiFetch(`${API_BASE}/career/sessions`, { method: 'POST' });
  if (!res.ok) throw new Error('No se pudo crear la sesión');
  return res.json();
}

export async function deleteCareerSession(sessionId) {
  const res = await apiFetch(`${API_BASE}/career/sessions/${sessionId}`, { method: 'DELETE' });
  if (!res.ok) throw new Error('No se pudo eliminar la sesión');
  return res.json();
}

export async function fetchCareerSession(sessionId) {
  return getJson(`/career/sessions/${sessionId}`);
}

export async function sendCareerMessage(sessionId, message, imageFiles = []) {
  let body, headers;
  if (imageFiles.length) {
    const fd = new FormData();
    fd.append('message', message);
    imageFiles.forEach(f => fd.append('images', f));
    body = fd;
  } else {
    headers = { 'Content-Type': 'application/json' };
    body = JSON.stringify({ message });
  }
  const res = await apiFetch(`${API_BASE}/career/sessions/${sessionId}/chat`, {
    method: 'POST',
    headers,
    body,
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || 'Error del agente');
  }
  return res.json();
}

export async function sendCareerEmail(sessionId, cvId = null, to = null) {
  const res = await apiFetch(`${API_BASE}/career/sessions/${sessionId}/send`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ cv_id: cvId, to }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || 'No se pudo enviar el email');
  }
  return res.json();
}

export async function updateCareerEmail(sessionId, subject, body) {
  const res = await apiFetch(`${API_BASE}/career/sessions/${sessionId}/email`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ subject, body }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || 'No se pudo guardar el email');
  }
  return res.json();
}

export async function createCareerResendSchedule(sessionId, to, days, hours) {
  const res = await apiFetch(`${API_BASE}/career/sessions/${sessionId}/resend-schedule`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ to, days, hours }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || 'No se pudo programar el reenvío');
  }
  return res.json();
}

export async function cancelCareerResendSchedule(sessionId) {
  const res = await apiFetch(`${API_BASE}/career/sessions/${sessionId}/resend-schedule`, {
    method: 'DELETE',
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || 'No se pudo cancelar el reenvío');
  }
  return res.json();
}

export async function generateCareerCv(sessionId) {
  const res = await apiFetch(`${API_BASE}/career/sessions/${sessionId}/cv`, { method: 'POST' });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || 'No se pudo generar el CV');
  }
  return res.json();
}

export async function fetchCareerCvHtml(sessionId) {
  const res = await apiFetch(`${API_BASE}/career/sessions/${sessionId}/cv`);
  if (!res.ok) return { html: null };
  return res.json();
}

export function getCareerCvPdfUrl(sessionId) {
  return `${API_BASE}/career/sessions/${sessionId}/cv.pdf`;
}

export function getCareerMessageImageUrl(sessionId, messageId, index = 0) {
  return `${API_BASE}/career/sessions/${sessionId}/messages/${messageId}/image?index=${index}`;
}

export async function patchSectorDefault(sector, templateId, cvFileId) {
  const res = await apiFetch(`${API_BASE}/sector-defaults/${sector}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ template_id: templateId ?? null, cv_file_id: cvFileId ?? null }),
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(body.detail || `Error ${res.status}`);
  }
  return res.json();
}

// ── Búsquedas — ofertas laborales y postulaciones ───────────────────────────

export async function fetchJobOffers(status = 'result') {
  return getJson(`/job-offers?status=${encodeURIComponent(status)}`);
}

/** Resumen guardado de la última búsqueda ({ summary } o { summary: null }). */
export async function fetchLastJobSearch() {
  return getJson('/job-offers/last-search');
}

/** Busca ofertas nuevas en Google (tarda 1–2 minutos). */
export async function searchJobOffers() {
  const res = await apiFetch(`${API_BASE}/job-offers/search`, { method: 'POST' });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    if (res.status === 429) throw new Error('Hiciste muchas búsquedas seguidas. Esperá un rato y probá de nuevo.');
    throw new Error(err.detail || err.error || 'No se pudo completar la búsqueda');
  }
  return res.json();
}

/** «Volver a evaluar»: busca de nuevo el aviso y devuelve { before, after } (no guarda). */
export async function reevaluateJobOffer(id, pastedText = '') {
  const res = await apiFetch(`${API_BASE}/job-offers/${id}/reevaluate`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(pastedText ? { text: pastedText } : {}),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    if (res.status === 429) throw new Error('Volviste a evaluar muchas ofertas seguidas. Esperá un rato.');
    throw new Error(err.detail || 'No se pudo volver a evaluar el aviso.');
  }
  return res.json();
}

export async function applyJobOfferReevaluation(id) {
  const res = await apiFetch(`${API_BASE}/job-offers/${id}/reevaluate/apply`, { method: 'POST' });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || 'No se pudo aplicar la nueva evaluación.');
  }
  return res.json();
}

/** Panel "Etiquetas de Gmail": disponibles, elegidas y última alerta por portal. */
export async function fetchGmailAlerts() {
  return getJson('/gmail-alerts');
}

export async function saveGmailAlertLabels(labelIds) {
  const res = await apiFetch(`${API_BASE}/gmail-alerts/labels`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ label_ids: labelIds }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || 'No se pudieron guardar las etiquetas');
  }
  return res.json();
}

export async function updateJobOffer(offerId, patch) {
  const res = await apiFetch(`${API_BASE}/job-offers/${offerId}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(patch),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || 'No se pudo actualizar la oferta');
  }
  return res.json();
}

// ── Derivaciones ("postulate en el portal" / "mandá el CV a otra casilla") ────

async function _sendJson(path, method, body) {
  const res = await apiFetch(`${API_BASE}${path}`, {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || `Error ${res.status}`);
  }
  return res.json();
}

/** action: 'hecha' | 'descartada' | 'usar_mail' */
export async function derivationAction(contactId, action) {
  return _sendJson(`/contacts/${contactId}/derivation`, 'POST', { action });
}

// ── Empresas con varios dominios ─────────────────────────────────────────────

export async function fetchCompanyDomains() {
  return getJson('/company-domains');
}

export async function addCompanyDomain(domain, companyName) {
  return _sendJson('/company-domains', 'POST', { domain, company_name: companyName });
}

export async function deleteCompanyDomain(domain) {
  return _sendJson(`/company-domains/${encodeURIComponent(domain)}`, 'DELETE');
}

// ── Empresas excluidas (no se les manda nada y sus ofertas no se muestran) ──

export async function fetchExcludedCompanies() {
  return getJson('/excluded-companies');
}

export async function addExcludedCompany(kind, value) {
  return _sendJson('/excluded-companies', 'POST', { kind, value });
}

export async function deleteExcludedCompany(id) {
  return _sendJson(`/excluded-companies/${id}`, 'DELETE');
}
