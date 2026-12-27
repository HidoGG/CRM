import React, { useEffect, useState } from 'react';

/**
 * Mientras los datos no llegaron, NO se muestran ceros ni «no hay nada»:
 * «Cargando…» (y a los 7 s, que el servidor puede estar despertando) o, si
 * falló, «No se pudo conectar» con un botón para reintentar.
 *
 * Uso: if (!isReady(query)) return <LoadState query={query} />;
 */
/** ¿Llegaron datos de verdad? (no el [] de relleno de placeholderData). */
export const isReady = (query) => Boolean(query) && query.data !== undefined && !query.isPlaceholderData;

export function LoadState({ query, loading, error, onRetry, what = 'los datos' }) {
  const isError = error ?? (query ? query.isError && !isReady(query) : false);
  const isLoading = loading ?? (query ? !isReady(query) && !query.isError : false);
  const retry = onRetry ?? (() => query?.refetch?.());
  const [slow, setSlow] = useState(false);
  const [retrying, setRetrying] = useState(false);
  useEffect(() => { if (!isError) setRetrying(false); }, [isError]);

  useEffect(() => {
    if (!isLoading) { setSlow(false); return undefined; }
    const t = setTimeout(() => setSlow(true), 7000);
    return () => clearTimeout(t);
  }, [isLoading]);

  const box = {
    padding: '28px 20px', borderRadius: 12, border: '1px solid var(--border-faint)',
    background: 'var(--surface-raised)', textAlign: 'center', display: 'grid', gap: 10, justifyItems: 'center',
  };

  if (isError) {
    return (
      <div role="alert" style={box}>
        <strong style={{ color: 'var(--text-primary)' }}>No se pudo conectar con el servidor</strong>
        <span style={{ fontSize: '0.86rem', color: 'var(--text-secondary)', maxWidth: 460 }}>
          No llegaron {what}. Puede que el servidor esté despertando (tarda hasta 1 minuto) o que no haya conexión.
        </span>
        <button type="button" className="ghost-button" disabled={retrying || query?.isFetching}
          onClick={() => { setRetrying(true); Promise.resolve(retry()).finally(() => setRetrying(false)); }}>
          {retrying || query?.isFetching ? 'Reintentando…' : 'Reintentar'}
        </button>
      </div>
    );
  }
  if (isLoading) {
    return (
      <div role="status" aria-live="polite" style={box}>
        <strong style={{ color: 'var(--text-secondary)' }}>Cargando…</strong>
        {slow && (
          <span style={{ fontSize: '0.86rem', color: 'var(--text-muted)', maxWidth: 460 }}>
            El servidor está despertando: puede tardar hasta 1 minuto la primera vez del día.
          </span>
        )}
      </div>
    );
  }
  return null;
}
