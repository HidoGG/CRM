import { useState } from 'react';
import { API_BASE, apiFetch } from '../../lib/api';

// Franja roja fija, visible en todas las pantallas mientras Gmail esté
// desconectado. Con Gmail caído la cola queda EN PAUSA (no se pierde nada ni
// se acumulan fallidos): al reconectar, los envíos siguen solos.
export function GmailBanner({ status, loading }) {
  const [opening, setOpening] = useState(false);
  const [error, setError] = useState('');

  if (loading || !status || status.authorized !== false) return null;

  async function reconnect() {
    setOpening(true);
    setError('');
    try {
      const res = await apiFetch(`${API_BASE}/gmail/auth-url`);
      if (!res.ok) throw new Error(`el servidor respondió ${res.status}`);
      const { url } = await res.json();
      window.location.href = url;
    } catch (e) {
      setError(`No se pudo abrir Google: ${e.message}`);
      setOpening(false);
    }
  }

  const waiting = Number(status.paused_jobs || 0);

  return (
    <div
      role="alert"
      style={{
        display: 'flex',
        alignItems: 'center',
        gap: 14,
        flexWrap: 'wrap',
        padding: '12px 16px',
        borderRadius: 12,
        background: 'var(--red-bg)',
        border: '1px solid var(--red-text)',
        color: 'var(--text-primary)',
      }}
    >
      <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="var(--red-text)" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" style={{ flexShrink: 0 }} aria-hidden="true">
        <path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z" />
        <line x1="12" y1="9" x2="12" y2="13" /><line x1="12" y1="17" x2="12.01" y2="17" />
      </svg>
      <div style={{ flex: '1 1 260px', fontSize: '0.9rem', lineHeight: 1.5 }}>
        <strong style={{ color: 'var(--red-text)' }}>Gmail desconectado: los envíos están en pausa.</strong>{' '}
        {waiting > 0 ? `${waiting} ${waiting === 1 ? 'mail espera' : 'mails esperan'} para salir. ` : ''}
        No se pierde nada: cuando reconectes, la cola sigue sola.
        {error && <div style={{ color: 'var(--red-text)', marginTop: 4 }}>{error}</div>}
      </div>
      <button
        type="button"
        onClick={reconnect}
        disabled={opening}
        style={{
          padding: '8px 16px',
          borderRadius: 8,
          fontSize: '0.87rem',
          fontWeight: 700,
          background: 'var(--red-text)',
          border: '1px solid var(--red-text)',
          color: 'var(--surface)',
          cursor: opening ? 'wait' : 'pointer',
          whiteSpace: 'nowrap',
        }}
      >
        {opening ? 'Abriendo Google…' : 'Reconectar Gmail'}
      </button>
    </div>
  );
}
