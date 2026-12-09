import { useEffect, useRef, useState, useCallback } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { useLocation, useNavigate } from 'react-router-dom';
import {
  apiFetch,
  createCareerSession,
  deleteCareerSession,
  fetchCareerSession,
  fetchCareerCvHtml,
  sendCareerMessage,
  sendCareerEmail,
  updateCareerEmail,
  createCareerResendSchedule,
  cancelCareerResendSchedule,
  generateCareerCv,
  getCareerCvPdfUrl,
  getCareerMessageImageUrl,
} from '../lib/api';
import { useCareerSessions, useCvFiles } from '../lib/queries';
import { suggestedCvFor } from '../lib/jobOffers';
import { formatDate } from '../lib/utils';

// ── Íconos ────────────────────────────────────────────────────────────────────

const PlusIcon = () => (
  <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" aria-hidden="true">
    <line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/>
  </svg>
);

const SendIcon = () => (
  <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <line x1="22" y1="2" x2="11" y2="13"/><polygon points="22 2 15 22 11 13 2 9 22 2"/>
  </svg>
);

const ImageIcon = () => (
  <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/>
    <polyline points="21 15 16 10 5 21"/>
  </svg>
);

const TrashIcon = () => (
  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true">
    <polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14H6L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/><path d="M9 6V4h6v2"/>
  </svg>
);

const BriefcaseIcon = () => (
  <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true">
    <rect x="2" y="7" width="20" height="14" rx="2"/><path d="M16 7V5a2 2 0 0 0-2-2h-4a2 2 0 0 0-2 2v2"/>
  </svg>
);

const BackIcon = () => (
  <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" aria-hidden="true">
    <line x1="19" y1="12" x2="5" y2="12"/><polyline points="12 19 5 12 12 5"/>
  </svg>
);

const EyeIcon = () => (
  <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/>
  </svg>
);

const DownloadIcon = () => (
  <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>
    <polyline points="7 10 12 15 17 10"/>
    <line x1="12" y1="15" x2="12" y2="3"/>
  </svg>
);

const RefreshIcon = () => (
  <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <polyline points="23 4 23 10 17 10"/>
    <polyline points="1 20 1 14 7 14"/>
    <path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15"/>
  </svg>
);

// ── Modal de previsualización del CV ───────────────────────────────────────────

function CvPreviewModal({ html, sessionId, onClose }) {
  const [downloading, setDownloading] = useState(false);

  useEffect(() => {
    const onKey = (e) => { if (e.key === 'Escape') onClose(); };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [onClose]);

  async function handleDownload() {
    setDownloading(true);
    try {
      const url = getCareerCvPdfUrl(sessionId);
      const res = await apiFetch(url);
      if (!res.ok) throw new Error('No se pudo descargar el PDF');
      const blob = await res.blob();
      const blobUrl = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = blobUrl;
      a.download = 'CV_Gabriel_Hidalgo.pdf';
      a.click();
      URL.revokeObjectURL(blobUrl);
    } catch {
      // silencioso — el usuario puede reintentar
    } finally {
      setDownloading(false);
    }
  }

  return (
    <div className="cv-modal-overlay" onClick={e => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="cv-modal">
        <div className="cv-modal-header">
          <span className="cv-modal-title">Vista previa del CV</span>
          <div className="cv-modal-actions">
            <button
              type="button"
              className="cv-modal-download-btn"
              onClick={handleDownload}
              disabled={downloading}
            >
              <DownloadIcon /> {downloading ? 'Descargando…' : 'Descargar PDF'}
            </button>
            <button type="button" className="cv-modal-close" onClick={onClose} aria-label="Cerrar">×</button>
          </div>
        </div>
        <div className="cv-modal-body">
          <iframe
            title="Vista previa del CV"
            srcDoc={html}
            className="cv-modal-iframe"
            sandbox="allow-same-origin"
          />
        </div>
      </div>
    </div>
  );
}

// ── Subcomponentes ─────────────────────────────────────────────────────────────

function InlineCopyButton({ text }) {
  const [copied, setCopied] = useState(false);
  const handleCopy = useCallback(() => {
    navigator.clipboard.writeText(text).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    });
  }, [text]);
  return (
    <button
      type="button"
      className="career-inline-copy-btn"
      onClick={handleCopy}
      aria-label="Copiar email"
    >
      {copied ? '✓ Copiado' : 'Copiar'}
    </button>
  );
}

function CopyBlock({ text }) {
  const [copied, setCopied] = useState(false);

  const handleCopy = useCallback(() => {
    navigator.clipboard.writeText(text).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    });
  }, [text]);

  return (
    <div className="career-copy-block">
      <pre className="career-copy-pre">{text}</pre>
      <button
        type="button"
        className="career-copy-btn"
        onClick={handleCopy}
        aria-label="Copiar al portapapeles"
      >
        {copied ? '✓ Copiado' : 'Copiar'}
      </button>
    </div>
  );
}

const GmailIcon = () => (
  <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M4 4h16c1.1 0 2 .9 2 2v12c0 1.1-.9 2-2 2H4c-1.1 0-2-.9-2-2V6c0-1.1.9-2 2-2z"/>
    <polyline points="22,6 12,13 2,6"/>
  </svg>
);

function extractContactEmail(text) {
  const match = text.match(/📨\s*ENVIAR\s*A[\s\S]*?```([\s\S]*?)```/i);
  if (match) {
    const candidate = match[1].trim();
    if (candidate.includes('@') && !candidate.toLowerCase().includes('no visible')) {
      return candidate;
    }
  }
  return null;
}

function CvPreviewButton({ sessionId, onCvGenerated, cvHtml, onOpenModal }) {
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  async function handleGenerate() {
    setLoading(true);
    setError('');
    try {
      const { html } = await generateCareerCv(sessionId);
      onCvGenerated(html);
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  }

  if (cvHtml) {
    return (
      <div className="cv-preview-bar">
        <span className="cv-preview-badge">✓ CV generado para este aviso</span>
        <button type="button" className="cv-preview-btn" onClick={onOpenModal}>
          <EyeIcon /> Vista previa
        </button>
        <button type="button" className="cv-preview-btn" onClick={handleGenerate} disabled={loading}>
          <RefreshIcon /> {loading ? 'Actualizando…' : 'Actualizar CV'}
        </button>
        {error && <p className="career-draft-error">{error}</p>}
      </div>
    );
  }

  return (
    <div className="cv-preview-bar">
      <button
        type="button"
        className="cv-generate-btn"
        onClick={handleGenerate}
        disabled={loading}
      >
        {loading ? 'Generando CV…' : '📄 Generar CV ATS'}
      </button>
      {error && <p className="career-draft-error">{error}</p>}
    </div>
  );
}

const MAX_CHAT_IMAGES = 5;
const RESEND_MAX_DAYS = 30;
const RESEND_MAX_HOURS = 4;

/** Formatea un ISO UTC como fecha/hora ART corta, ej. "vie 26/9 08:00". */
function formatArDateTime(iso) {
  if (!iso) return '';
  return new Date(iso).toLocaleString('es-AR', {
    timeZone: 'America/Argentina/Buenos_Aires',
    weekday: 'short', day: 'numeric', month: 'numeric', hour: '2-digit', minute: '2-digit',
  });
}

function GmailSendButton({ sessionId, messageContent, hasCv, emailSubject, emailBody, onEmailSaved, resendSchedule, onResendChanged }) {
  const cvFiles = useCvFiles();
  const cvs = cvFiles.data || [];
  const [selectedCvId, setSelectedCvId] = useState('');
  const [loading, setLoading] = useState(false);
  const [done, setDone] = useState(false);
  const [error, setError] = useState('');

  const detectedEmail = messageContent ? extractContactEmail(messageContent) : null;
  const [recipientEmail, setRecipientEmail] = useState(detectedEmail || '');

  // Edición manual de asunto/cuerpo del email antes de enviarlo
  const [editing, setEditing] = useState(false);
  const [draftSubject, setDraftSubject] = useState(emailSubject || '');
  const [draftBody, setDraftBody] = useState(emailBody || '');
  const [savingEmail, setSavingEmail] = useState(false);
  const [saveError, setSaveError] = useState('');

  // Reenvío automático programado (mismo email/CV, mismo destinatario, horarios elegidos)
  const [showResendForm, setShowResendForm] = useState(false);
  const [resendDays, setResendDays] = useState(5);
  const [resendHours, setResendHours] = useState(['08:00']);
  const [resendSaving, setResendSaving] = useState(false);
  const [resendError, setResendError] = useState('');

  useEffect(() => {
    if (detectedEmail && !recipientEmail) setRecipientEmail(detectedEmail);
  }, [detectedEmail]);

  useEffect(() => {
    if (!hasCv && cvs.length > 0 && !selectedCvId) {
      // Si el chat vino de Búsquedas, arranca con el CV que sugirió la búsqueda.
      const suggested = suggestedCvFor(sessionId);
      const match = suggested && cvs.find((c) => String(c.id) === suggested);
      setSelectedCvId(String(match ? match.id : cvs[0].id));
    }
  }, [cvs, selectedCvId, hasCv, sessionId]);

  // Si el chat regenera el análisis (nuevo asunto/cuerpo guardado), reflejarlo
  // acá salvo que el usuario esté editando en ese momento.
  useEffect(() => {
    if (!editing) {
      setDraftSubject(emailSubject || '');
      setDraftBody(emailBody || '');
    }
  }, [emailSubject, emailBody, editing]);

  const emailValid = recipientEmail.trim().includes('@');

  async function handleSend() {
    setLoading(true);
    setError('');
    try {
      await sendCareerEmail(
        sessionId,
        hasCv ? null : (selectedCvId ? Number(selectedCvId) : null),
        recipientEmail.trim(),
      );
      setDone(true);
    } catch (err) {
      const msg = err.message === 'Failed to fetch'
        ? 'No se pudo conectar al servidor. Esperá unos segundos y reintentá.'
        : err.message;
      setError(msg);
    } finally {
      setLoading(false);
    }
  }

  function openEditor() {
    setDraftSubject(emailSubject || '');
    setDraftBody(emailBody || '');
    setSaveError('');
    setEditing(true);
  }

  async function handleSaveEmail() {
    setSavingEmail(true);
    setSaveError('');
    try {
      await updateCareerEmail(sessionId, draftSubject.trim(), draftBody);
      onEmailSaved?.(draftSubject.trim(), draftBody);
      setEditing(false);
      setDone(false); // si ya se había enviado, un cambio nuevo habilita reenviar
    } catch (err) {
      setSaveError(err.message || 'No se pudo guardar el email');
    } finally {
      setSavingEmail(false);
    }
  }

  function updateResendHour(idx, value) {
    setResendHours(prev => prev.map((h, i) => (i === idx ? value : h)));
  }

  function addResendHour() {
    setResendHours(prev => (prev.length >= RESEND_MAX_HOURS ? prev : [...prev, '13:00']));
  }

  function removeResendHour(idx) {
    setResendHours(prev => prev.filter((_, i) => i !== idx));
  }

  async function handleActivateResend() {
    setResendError('');
    if (!emailValid) { setResendError('Poné primero el email del destinatario.'); return; }
    if (!resendHours.length) { setResendError('Agregá al menos un horario.'); return; }
    setResendSaving(true);
    try {
      const res = await createCareerResendSchedule(sessionId, recipientEmail.trim(), resendDays, resendHours);
      onResendChanged?.(res.status);
      setShowResendForm(false);
    } catch (err) {
      setResendError(err.message || 'No se pudo programar el reenvío.');
    } finally {
      setResendSaving(false);
    }
  }

  async function handleCancelResend() {
    setResendSaving(true);
    setResendError('');
    try {
      const res = await cancelCareerResendSchedule(sessionId);
      onResendChanged?.(res.status);
    } catch (err) {
      setResendError(err.message || 'No se pudo cancelar el reenvío.');
    } finally {
      setResendSaving(false);
    }
  }

  return (
    <div className="career-draft-box">
      <div className="career-draft-label-row">
        <p className="career-draft-label">Enviar email</p>
        {!editing && (
          <button type="button" className="career-draft-edit-btn" onClick={openEditor}>
            ✏️ Modificar
          </button>
        )}
      </div>
      {editing && (
        <div className="career-draft-edit-box">
          <label className="career-draft-edit-field-label" htmlFor="career-email-subject">Asunto</label>
          <input
            id="career-email-subject"
            type="text"
            className="career-draft-edit-input"
            value={draftSubject}
            onChange={e => setDraftSubject(e.target.value)}
            disabled={savingEmail}
          />
          <label className="career-draft-edit-field-label" htmlFor="career-email-body">Cuerpo</label>
          <textarea
            id="career-email-body"
            className="career-draft-edit-textarea"
            rows={8}
            value={draftBody}
            onChange={e => setDraftBody(e.target.value)}
            disabled={savingEmail}
          />
          {saveError && <p className="career-draft-error">{saveError}</p>}
          <div className="career-draft-edit-actions">
            <button
              type="button"
              className="career-draft-btn"
              onClick={handleSaveEmail}
              disabled={savingEmail || !draftSubject.trim()}
            >
              {savingEmail ? 'Guardando…' : 'Guardar'}
            </button>
            <button
              type="button"
              className="career-draft-retry-btn"
              onClick={() => { setEditing(false); setSaveError(''); }}
              disabled={savingEmail}
            >
              Cancelar
            </button>
          </div>
        </div>
      )}
      <div className="career-draft-to-row">
        <label className="career-draft-to-label">Para:</label>
        <input
          type="email"
          className="career-draft-to-input"
          placeholder="email@empresa.com"
          value={recipientEmail}
          onChange={e => { setRecipientEmail(e.target.value); setDone(false); setError(''); }}
          disabled={loading || done}
        />
      </div>
      <div className="career-draft-row">
        {hasCv ? (
          <span className="career-draft-cv-badge">📄 CV ATS adjunto automáticamente</span>
        ) : cvs.length > 0 ? (
          <select
            className="career-draft-select"
            value={selectedCvId}
            onChange={e => { setSelectedCvId(e.target.value); setDone(false); }}
            disabled={loading}
            aria-label="CV a adjuntar"
          >
            <option value="">Sin adjunto</option>
            {cvs.map(cv => (
              <option key={cv.id} value={String(cv.id)}>{cv.original_name || `CV #${cv.id}`}</option>
            ))}
          </select>
        ) : (
          <span className="career-draft-no-cvs">Generá el CV ATS o subí uno en Configuración</span>
        )}
        <button
          type="button"
          className={`career-draft-btn ${done ? 'is-done' : ''}`}
          onClick={handleSend}
          disabled={loading || done || !emailValid}
        >
          <GmailIcon />
          {loading ? 'Enviando…' : done ? '✓ Enviado' : 'Enviar'}
        </button>
      </div>
      {done && (
        <p className="career-draft-hint">Email enviado{hasCv ? ' con CV ATS adjunto' : ''}. Ya está en tu bandeja de Enviados.</p>
      )}
      {error && (
        <div className="career-draft-error-row">
          <p className="career-draft-error">{error}</p>
          <button type="button" className="career-draft-retry-btn" onClick={handleSend} disabled={loading}>
            Reintentar
          </button>
        </div>
      )}

      <div className="career-resend-box">
        <div className="career-draft-label-row">
          <p className="career-draft-label">🔁 Reenvío automático</p>
          {!resendSchedule?.active && !showResendForm && (
            <button type="button" className="career-draft-edit-btn" onClick={() => setShowResendForm(true)}>
              Programar
            </button>
          )}
        </div>

        {resendSchedule?.active ? (
          <>
            <p className="career-resend-status">
              Se mandó {resendSchedule.sent_count} de {resendSchedule.total_count} veces.
              {resendSchedule.next_at && <> Próximo: <strong>{formatArDateTime(resendSchedule.next_at)}</strong> (ART).</>}
            </p>
            <button type="button" className="career-draft-retry-btn" onClick={handleCancelResend} disabled={resendSaving}>
              {resendSaving ? 'Desactivando…' : 'Desactivar'}
            </button>
          </>
        ) : showResendForm ? (
          <div className="career-resend-form">
            <div className="career-resend-field-row">
              <label className="career-draft-edit-field-label" htmlFor="career-resend-days">Repetir por</label>
              <input
                id="career-resend-days"
                type="number"
                min={1}
                max={RESEND_MAX_DAYS}
                className="career-resend-days-input"
                value={resendDays}
                onChange={e => setResendDays(Math.min(RESEND_MAX_DAYS, Math.max(1, Number(e.target.value) || 1)))}
                disabled={resendSaving}
              />
              <span
                className="career-resend-days-suffix"
                title="Sin sábados, domingos ni feriados: si un día no es hábil, el envío pasa al siguiente día hábil"
              >
                día{resendDays === 1 ? '' : 's'} hábil{resendDays === 1 ? '' : 'es'}
              </span>
            </div>

            <label className="career-draft-edit-field-label">Horarios (hora ART)</label>
            {resendHours.map((h, idx) => (
              <div key={idx} className="career-resend-hour-row">
                <input
                  type="time"
                  className="career-resend-hour-input"
                  value={h}
                  onChange={e => updateResendHour(idx, e.target.value)}
                  disabled={resendSaving}
                />
                {resendHours.length > 1 && (
                  <button type="button" className="career-resend-hour-remove" onClick={() => removeResendHour(idx)} disabled={resendSaving} aria-label="Quitar horario">
                    ×
                  </button>
                )}
              </div>
            ))}
            {resendHours.length < RESEND_MAX_HOURS && (
              <button type="button" className="career-draft-edit-btn" onClick={addResendHour} disabled={resendSaving}>
                + agregar horario
              </button>
            )}

            {resendError && <p className="career-draft-error">{resendError}</p>}
            <div className="career-draft-edit-actions">
              <button type="button" className="career-draft-btn" onClick={handleActivateResend} disabled={resendSaving}>
                {resendSaving ? 'Programando…' : 'Activar reenvío automático'}
              </button>
              <button type="button" className="career-draft-retry-btn" onClick={() => { setShowResendForm(false); setResendError(''); }} disabled={resendSaving}>
                Cancelar
              </button>
            </div>
          </div>
        ) : (
          <p className="career-resend-hint">
            Mandá este mismo email al mismo destinatario varias veces, en los horarios que elijas, sin tener que hacerlo a mano.
          </p>
        )}
      </div>
    </div>
  );
}

const SEPARATOR_LINE_RE = /^\s*[─━—–-]{5,}\s*$/;

/** Si el usuario editó el asunto/cuerpo (guardado en la sesión), reemplaza esas
 *  dos secciones dentro del mensaje del asistente para que arriba se vea lo que
 *  realmente se va a enviar. No toca el mensaje guardado: es solo visual.
 *  Si el mensaje no tiene el formato esperado, lo devuelve sin cambios. */
function applyEmailEdits(content, subject, body) {
  if (!content || (!subject && !body)) return content;
  const lines = content.split('\n');
  const subjIdx = lines.findIndex(l => l.includes('ASUNTO DEL EMAIL'));
  const bodyIdx = lines.findIndex(l => l.includes('CUERPO DEL EMAIL'));
  if (subjIdx === -1 || bodyIdx === -1 || bodyIdx <= subjIdx) return content;
  let endIdx = lines.findIndex((l, i) => i > bodyIdx && SEPARATOR_LINE_RE.test(l));
  if (endIdx === -1) endIdx = lines.length;
  if (lines.slice(subjIdx, endIdx).join('\n').includes('```')) return content;

  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const origSubject = lines.slice(subjIdx + 1, bodyIdx).join('\n');
  const origBody = lines.slice(bodyIdx + 1, endIdx).join('\n');
  const subjectChanged = !!subject && norm(subject) !== norm(origSubject);
  const bodyChanged = !!body && norm(body) !== norm(origBody);
  if (!subjectChanged && !bodyChanged) return content;

  return [
    ...lines.slice(0, subjIdx),
    lines[subjIdx] + (subjectChanged ? '  ✏️ editado' : ''),
    ...(subjectChanged ? [subject.trim(), ''] : lines.slice(subjIdx + 1, bodyIdx)),
    lines[bodyIdx] + (bodyChanged ? '  ✏️ editado' : ''),
    ...(bodyChanged ? [body.trim(), ''] : lines.slice(bodyIdx + 1, endIdx)),
    ...lines.slice(endIdx),
  ].join('\n');
}

/** Miniatura de la imagen adjuntada en un mensaje del chat, con botón de
 *  descarga. La trae con apiFetch (no un <img src> directo) porque el
 *  backend exige la API key — un <img> del navegador no la mandaría. */
function ChatImageThumb({ sessionId, messageId, index = 0 }) {
  const [blobUrl, setBlobUrl] = useState(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let cancelled = false;
    let objectUrl = null;
    (async () => {
      try {
        const res = await apiFetch(getCareerMessageImageUrl(sessionId, messageId, index));
        if (!res.ok) throw new Error();
        const blob = await res.blob();
        if (cancelled) return;
        objectUrl = URL.createObjectURL(blob);
        setBlobUrl(objectUrl);
      } catch {
        if (!cancelled) setFailed(true);
      }
    })();
    return () => {
      cancelled = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [sessionId, messageId, index]);

  function handleDownload(e) {
    e.stopPropagation();
    if (!blobUrl) return;
    const a = document.createElement('a');
    a.href = blobUrl;
    a.download = `imagen_${messageId}_${index + 1}`;
    a.click();
  }

  if (failed) return null; // imagen vieja (de antes de este cambio) o falló al traerla — no rompe el chat
  return (
    <div className="career-bubble-image-wrap">
      {blobUrl ? (
        <>
          <img
            src={blobUrl}
            alt="Imagen adjunta"
            className="career-bubble-thumb"
            onClick={() => window.open(blobUrl, '_blank')}
          />
          <button type="button" className="career-bubble-image-download" onClick={handleDownload} title="Descargar imagen">
            <DownloadIcon /> Descargar
          </button>
        </>
      ) : (
        <span className="career-bubble-image-loading">Cargando imagen…</span>
      )}
    </div>
  );
}

function MessageBubble({ role, content, hasImage, sessionId, messageId, hasStoredImage, imageCount = 1, agent }) {
  const isUser = role === 'user';
  const isGroq = agent === 'groq';

  // Parsea bloques de código delimitados por ``` y los renderiza con botón copiar
  function renderContent(text) {
    const EMAIL_RE = /^[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}$/;
    const parts = text.split(/```/);
    return parts.map((part, i) => {
      if (i % 2 === 1) {
        // bloque de código → CopyBlock
        const trimmed = part.replace(/^\n/, '').replace(/\n$/, '');
        return <CopyBlock key={i} text={trimmed} />;
      }
      // texto normal — si la línea es solo un email, agrega botón copiar inline
      return (
        <span key={i}>
          {part.split('\n').map((line, j, arr) => {
            const trimmedLine = line.trim();
            const isEmail = EMAIL_RE.test(trimmedLine);
            return (
              <span key={j}>
                {isEmail ? (
                  <span className="career-inline-email-row">
                    <span className="career-inline-email">{line}</span>
                    <InlineCopyButton text={trimmedLine} />
                  </span>
                ) : line}
                {j < arr.length - 1 && <br />}
              </span>
            );
          })}
        </span>
      );
    });
  }

  return (
    <div className={`career-bubble ${isUser ? 'career-bubble-user' : 'career-bubble-assistant'} ${isGroq && !isUser ? 'career-bubble-groq' : ''}`}>
      {isGroq && !isUser && <span className="career-bubble-agent-label">Groq · CV</span>}
      {hasImage && isUser && (
        hasStoredImage ? (
          <div className="career-bubble-images">
            {Array.from({ length: Math.max(1, imageCount) }, (_, i) => (
              <ChatImageThumb key={i} sessionId={sessionId} messageId={messageId} index={i} />
            ))}
          </div>
        ) : (
          <span className="career-bubble-img-badge">
            📎 {imageCount > 1 ? `${imageCount} imágenes adjuntas` : 'imagen adjunta'}
          </span>
        )
      )}
      <div className="career-bubble-text">
        {isUser ? (
          content.split('\n').map((line, i, arr) => (
            <span key={i}>
              {line}
              {i < arr.length - 1 && <br />}
            </span>
          ))
        ) : (
          renderContent(content)
        )}
      </div>
    </div>
  );
}

function SessionItem({ session, isActive, onClick, onDelete }) {
  return (
    <div
      className={`career-session-item ${isActive ? 'is-active' : ''}`}
      onClick={onClick}
      role="button"
      tabIndex={0}
      onKeyDown={e => e.key === 'Enter' && onClick()}
    >
      <div className="career-session-item-body">
        <span className="career-session-title">{session.title}</span>
        {session.company && (
          <span className="career-session-meta">{session.company}</span>
        )}
        {session.summary && (
          <span className="career-session-summary">{session.summary.slice(0, 80)}{session.summary.length > 80 ? '…' : ''}</span>
        )}
        <span className="career-session-date">{formatDate(session.updated_at)}</span>
      </div>
      <button
        type="button"
        className="career-session-delete"
        onClick={e => { e.stopPropagation(); onDelete(session.id); }}
        aria-label="Eliminar"
        title="Eliminar sesión"
      >
        <TrashIcon />
      </button>
    </div>
  );
}

function EmptyState({ onNew, loading }) {
  return (
    <div className="career-empty">
      <BriefcaseIcon />
      <p>Todavía no analizaste ninguna búsqueda.</p>
      <button
        type="button"
        className="primary-button"
        onClick={onNew}
        disabled={loading}
      >
        {loading ? 'Creando…' : 'Empezar nueva búsqueda'}
      </button>
    </div>
  );
}

// ── Vista principal ────────────────────────────────────────────────────────────

export function CareerView() {
  const qc = useQueryClient();
  const sessionsQuery = useCareerSessions();
  const sessions = sessionsQuery.data || [];

  const [activeSessionId, setActiveSessionId] = useState(null);
  const [messages, setMessages] = useState([]);
  const [loadingSession, setLoadingSession] = useState(false);
  const [sending, setSending] = useState(false);
  const [text, setText] = useState('');
  // Imágenes adjuntas al próximo mensaje: [{ file, preview }] (hasta MAX_CHAT_IMAGES)
  const [attachments, setAttachments] = useState([]);
  const [attachError, setAttachError] = useState('');
  const [creatingNew, setCreatingNew] = useState(false);
  const [showHistory, setShowHistory] = useState(true); // mobile: alternar panel

  // Estado del CV generado para esta sesión
  const [cvHtml, setCvHtml] = useState(null);
  const [showCvModal, setShowCvModal] = useState(false);

  // Asunto/cuerpo del email de esta sesión (lo que realmente se manda al enviar)
  const [emailSubject, setEmailSubject] = useState('');
  const [emailBody, setEmailBody] = useState('');

  // Tanda de reenvíos automáticos de esta sesión (null = todavía no se cargó)
  const [resendSchedule, setResendSchedule] = useState(null);

  const messagesEndRef = useRef(null);
  const fileInputRef = useRef(null);
  const textareaRef = useRef(null);

  // Auto-scroll al fondo cuando llegan mensajes nuevos
  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages]);

  // Viene de "Búsquedas → Analizar en Asistente": abre ese chat y, si es nuevo,
  // manda solo el mensaje con los datos de la oferta. Se limpia el state de la
  // navegación para que recargar la página no lo vuelva a mandar.
  const location = useLocation();
  const navigate = useNavigate();
  const handledNavKeyRef = useRef(null);
  useEffect(() => {
    const { openSessionId, autoMessage } = location.state || {};
    if (!openSessionId || handledNavKeyRef.current === location.key) return;
    handledNavKeyRef.current = location.key;
    navigate(location.pathname, { replace: true, state: null });
    (async () => {
      await qc.invalidateQueries({ queryKey: ['careerSessions'] });
      await openSession(openSessionId);
      if (autoMessage) await sendMessage(openSessionId, autoMessage);
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [location.key]);

  // Al seleccionar una sesión, carga mensajes + CV guardado
  async function openSession(sessionId) {
    if (sessionId === activeSessionId) return;
    setActiveSessionId(sessionId);
    setLoadingSession(true);
    setMessages([]);
    setCvHtml(null);
    setShowCvModal(false);
    setShowHistory(false);
    setEmailSubject('');
    setEmailBody('');
    setResendSchedule(null);
    try {
      const [sessionData, cvData] = await Promise.all([
        fetchCareerSession(sessionId),
        fetchCareerCvHtml(sessionId),
      ]);
      setMessages(sessionData.messages || []);
      if (cvData.html) setCvHtml(cvData.html);
      setEmailSubject(sessionData.email_subject || '');
      setEmailBody(sessionData.email_body || '');
      setResendSchedule(sessionData.resend_schedule || null);
    } catch {
      setMessages([]);
    } finally {
      setLoadingSession(false);
    }
  }

  async function handleNewSession() {
    setCreatingNew(true);
    try {
      const { id } = await createCareerSession();
      await qc.invalidateQueries({ queryKey: ['careerSessions'] });
      setActiveSessionId(id);
      setMessages([]);
      setEmailSubject('');
      setEmailBody('');
      setResendSchedule(null);
      setShowHistory(false);
    } finally {
      setCreatingNew(false);
    }
  }

  async function handleDelete(sessionId) {
    await deleteCareerSession(sessionId);
    await qc.invalidateQueries({ queryKey: ['careerSessions'] });
    if (sessionId === activeSessionId) {
      setActiveSessionId(null);
      setMessages([]);
      setShowHistory(true);
    }
  }

  function handleImageChange(e) {
    const files = Array.from(e.target.files || []);
    if (fileInputRef.current) fileInputRef.current.value = ''; // permite volver a elegir la misma foto
    if (!files.length) return;
    const room = MAX_CHAT_IMAGES - attachments.length;
    setAttachError(files.length > room
      ? `Podés adjuntar hasta ${MAX_CHAT_IMAGES} imágenes por mensaje.`
      : '');
    files.slice(0, Math.max(0, room)).forEach(file => {
      const isImage = file.type.startsWith('image/');
      const item = { file, preview: null, id: `${file.name}-${file.size}-${Math.random()}` };
      setAttachments(prev => [...prev, item]);
      if (isImage) {
        const reader = new FileReader();
        reader.onload = ev => setAttachments(prev =>
          prev.map(a => (a.id === item.id ? { ...a, preview: ev.target.result } : a)));
        reader.readAsDataURL(file);
      }
    });
  }

  function removeAttachment(id) {
    setAttachments(prev => prev.filter(a => a.id !== id));
    setAttachError('');
  }

  function clearAttachments() {
    setAttachments([]);
    setAttachError('');
    if (fileInputRef.current) fileInputRef.current.value = '';
  }

  async function handleSend() {
    if ((!text.trim() && !attachments.length) || sending || !activeSessionId) return;

    const userText = text.trim();
    const userFiles = attachments.map(a => a.file);
    setText('');
    clearAttachments();
    await sendMessage(activeSessionId, userText, userFiles);
  }

  // Envía un mensaje a una sesión (lo usa el input y el "Analizar en Asistente"
  // de la pestaña Búsquedas, que llega con el mensaje ya armado).
  async function sendMessage(sessionId, userText, userFiles = []) {
    const isGroq = /^\s*\/groq\b/i.test(userText);
    const n = userFiles.length;

    // Optimistic UI
    const tempUserMsg = {
      id: Date.now(),
      role: 'user',
      content: n && !isGroq
        ? (userText ? `${n > 1 ? `[${n} imágenes]` : '[imagen]'} ${userText}` : (n > 1 ? `[${n} imágenes adjuntas]` : '[imagen adjunta]'))
        : userText,
      has_image: n > 0 && !isGroq,
      image_count: n,
      agent: isGroq ? 'groq' : null,
    };
    setMessages(prev => [...prev, tempUserMsg]);
    setSending(true);

    try {
      const res = await sendCareerMessage(sessionId, userText, userFiles);
      const assistantMsg = { id: Date.now() + 1, role: 'assistant', content: res.reply, has_image: false, agent: res.agent };
      setMessages(prev => [...prev, assistantMsg]);
      // /groq corrigió el CV → actualizar la vista previa y mostrarla
      if (res.cv_updated && res.cv_html) {
        setCvHtml(res.cv_html);
        setShowCvModal(true);
      }
      await qc.invalidateQueries({ queryKey: ['careerSessions'] });
      // El chat pudo haber guardado un asunto/cuerpo nuevo (guardar_resumen) —
      // refrescar para que el editor de email no muestre datos viejos.
      try {
        const fresh = await fetchCareerSession(sessionId);
        setEmailSubject(fresh.email_subject || '');
        setEmailBody(fresh.email_body || '');
        // Si se mandaron imágenes, el mensaje optimista de arriba tiene un id
        // falso (Date.now()) — sin los datos reales no se puede traer la
        // imagen guardada. Se reemplaza por la lista real del servidor.
        if (n && !isGroq) setMessages(fresh.messages || []);
      } catch {
        // no bloquea el chat si esto falla
      }
    } catch (err) {
      const errMsg = { id: Date.now() + 2, role: 'assistant', content: `Error: ${err.message}`, has_image: false };
      setMessages(prev => [...prev, errMsg]);
    } finally {
      setSending(false);
      textareaRef.current?.focus();
    }
  }

  function handleKeyDown(e) {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      handleSend();
    }
  }

  // ── Render ──────────────────────────────────────────────────────────────────

  const hasActiveSession = activeSessionId !== null;

  return (
    <section className="page career-page">

      {/* ── Panel de historial ── */}
      <aside className={`career-history ${showHistory || !hasActiveSession ? 'is-visible' : 'is-hidden-mobile'}`}>
        <div className="career-history-head">
          <div>
            <h2>Asistente de búsqueda</h2>
            <p>Historial de búsquedas analizadas</p>
          </div>
          <button
            type="button"
            className="primary-button career-new-btn"
            onClick={handleNewSession}
            disabled={creatingNew}
            aria-label="Nueva búsqueda"
          >
            <PlusIcon />
            <span>Nueva</span>
          </button>
        </div>

        <div className="career-session-list">
          {sessionsQuery.isLoading && (
            <p className="career-loading-text">Cargando historial…</p>
          )}
          {!sessionsQuery.isLoading && sessions.length === 0 && (
            <EmptyState onNew={handleNewSession} loading={creatingNew} />
          )}
          {sessions.map(s => (
            <SessionItem
              key={s.id}
              session={s}
              isActive={s.id === activeSessionId}
              onClick={() => openSession(s.id)}
              onDelete={handleDelete}
            />
          ))}
        </div>
      </aside>

      {/* ── Panel de chat ── */}
      <div className={`career-chat ${hasActiveSession ? 'is-active' : ''} ${!showHistory && hasActiveSession ? 'is-visible-mobile' : ''}`}>

        {!hasActiveSession ? (
          <div className="career-chat-placeholder">
            <BriefcaseIcon />
            <p>Seleccioná una búsqueda del historial<br />o creá una nueva para empezar.</p>
            <button
              type="button"
              className="primary-button"
              onClick={handleNewSession}
              disabled={creatingNew}
            >
              <PlusIcon /> Nueva búsqueda
            </button>
          </div>
        ) : (
          <>
            {/* Header del chat con botón back en mobile */}
            <div className="career-chat-header">
              <button
                type="button"
                className="career-back-btn"
                onClick={() => setShowHistory(true)}
                aria-label="Volver al historial"
              >
                <BackIcon />
              </button>
              <div>
                <strong>
                  {sessions.find(s => s.id === activeSessionId)?.title || 'Nueva búsqueda'}
                </strong>
                {sessions.find(s => s.id === activeSessionId)?.company && (
                  <span className="career-chat-subtitle">
                    {sessions.find(s => s.id === activeSessionId).company}
                  </span>
                )}
              </div>
            </div>

            {/* Mensajes */}
            <div className="career-messages">
              {loadingSession && (
                <p className="career-loading-text">Cargando mensajes…</p>
              )}

              {!loadingSession && messages.length === 0 && (
                <div className="career-chat-welcome">
                  <p><strong>Pegá o subí un aviso de trabajo</strong> y automáticamente te genero:</p>
                  <ul>
                    <li>🎯 Análisis de encaje (Alto / Medio / Bajo)</li>
                    <li>📋 Cuál CV usar y qué destacar</li>
                    <li>🔑 Palabras clave ATS del aviso para pasar los filtros</li>
                    <li>📧 Asunto del email listo para copiar</li>
                    <li>✉️ Cuerpo del email personalizado listo para copiar</li>
                  </ul>
                  <p style={{ fontSize: '0.85rem', color: 'var(--text-muted)', marginTop: 8 }}>
                    📎 Adjuntá una o varias capturas (hasta {MAX_CHAT_IMAGES}) · 🔗 Pegá un enlace de portal de empleo · ✍️ O escribí el texto del aviso
                  </p>
                </div>
              )}

              {messages.map((msg, idx) => {
                // Detecta el último mensaje del asistente que tiene análisis de aviso
                // (con ``` bloques o con los emojis de sección del agente)
                // Los mensajes de /groq (corrección del CV) nunca cuentan como análisis.
                const hasAnalysis = (m) => m.agent !== 'groq' && (c =>
                  c.includes('```') ||
                  c.includes('📧') ||
                  c.includes('✉️') ||
                  c.includes('ASUNTO') ||
                  c.includes('CUERPO DEL EMAIL'))(m.content);
                const isLastAssistant =
                  msg.role === 'assistant' &&
                  hasAnalysis(msg) &&
                  messages.slice(idx + 1).every(m => m.role !== 'assistant' || !hasAnalysis(m));
                return (
                  <div key={msg.id}>
                    <MessageBubble
                      role={msg.role}
                      content={isLastAssistant ? applyEmailEdits(msg.content, emailSubject, emailBody) : msg.content}
                      hasImage={msg.has_image}
                      hasStoredImage={msg.has_stored_image}
                      imageCount={msg.image_count || 1}
                      agent={msg.agent}
                      sessionId={activeSessionId}
                      messageId={msg.id}
                    />
                    {isLastAssistant && activeSessionId && (
                      <>
                        <CvPreviewButton
                          sessionId={activeSessionId}
                          cvHtml={cvHtml}
                          onCvGenerated={(html) => { setCvHtml(html); setShowCvModal(true); }}
                          onOpenModal={() => setShowCvModal(true)}
                        />
                        <GmailSendButton
                          sessionId={activeSessionId}
                          messageContent={msg.content}
                          hasCv={!!cvHtml}
                          emailSubject={emailSubject}
                          emailBody={emailBody}
                          onEmailSaved={(subject, body) => { setEmailSubject(subject); setEmailBody(body); }}
                          resendSchedule={resendSchedule}
                          onResendChanged={setResendSchedule}
                        />
                      </>
                    )}
                  </div>
                );
              })}

              {sending && (
                <div className="career-bubble career-bubble-assistant career-typing">
                  <span /><span /><span />
                </div>
              )}

              <div ref={messagesEndRef} />
            </div>

            {/* Input */}
            <div className="career-input-area">
              {attachments.length > 0 && (
                <div className="career-image-previews">
                  {attachments.map(a => (
                    <div key={a.id} className="career-image-preview">
                      {a.preview
                        ? <img src={a.preview} alt="imagen adjunta" />
                        : <span className="career-image-preview-file">📄 {a.file.name}</span>}
                      <button type="button" onClick={() => removeAttachment(a.id)} aria-label="Quitar imagen">×</button>
                    </div>
                  ))}
                </div>
              )}
              {attachError && <p className="career-attach-error">{attachError}</p>}
              <div className="career-input-row">
                <button
                  type="button"
                  className="career-img-btn"
                  onClick={() => fileInputRef.current?.click()}
                  title={`Adjuntar imágenes (hasta ${MAX_CHAT_IMAGES})`}
                  aria-label="Adjuntar imágenes"
                  disabled={attachments.length >= MAX_CHAT_IMAGES}
                >
                  <ImageIcon />
                </button>
                <input
                  type="file"
                  ref={fileInputRef}
                  multiple
                  accept="image/*,.pdf"
                  onChange={handleImageChange}
                  hidden
                />
                <textarea
                  ref={textareaRef}
                  className="career-textarea"
                  placeholder="Escribí tu mensaje o pegá el aviso de trabajo…"
                  value={text}
                  onChange={e => setText(e.target.value)}
                  onKeyDown={handleKeyDown}
                  rows={1}
                  disabled={sending}
                />
                <button
                  type="button"
                  className={`career-send-btn ${(!text.trim() && !attachments.length) || sending ? 'is-disabled' : ''}`}
                  onClick={handleSend}
                  disabled={(!text.trim() && !attachments.length) || sending}
                  aria-label="Enviar"
                >
                  <SendIcon />
                </button>
              </div>
              <p className="career-input-hint">
                Enter para enviar · Shift+Enter para nueva línea · <strong>/groq</strong> + tu pedido para corregir el CV (<strong>/groq deshacer</strong> para volver atrás)
              </p>
            </div>
          </>
        )}
      </div>

      {showCvModal && cvHtml && (
        <CvPreviewModal
          html={cvHtml}
          sessionId={activeSessionId}
          onClose={() => setShowCvModal(false)}
        />
      )}
    </section>
  );
}
