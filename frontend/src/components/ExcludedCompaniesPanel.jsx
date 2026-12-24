import { useEffect, useState } from 'react';
import { addExcludedCompany, deleteExcludedCompany, fetchExcludedCompanies } from '../lib/api';

/**
 * Empresas excluidas: no se les manda ningún mail y sus ofertas no aparecen en
 * Búsquedas (ni de internet ni de Gmail). Caso: H&P (proceso avanzado).
 * Por nombre (palabras completas: "H&P" no choca con "HP Inc") o por dominio.
 */
export function ExcludedCompaniesPanel() {
  const [entries, setEntries] = useState([]);
  const [kind, setKind] = useState('nombre');
  const [value, setValue] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  useEffect(() => {
    fetchExcludedCompanies().then(setEntries).catch((e) => setError(e.message));
  }, []);

  async function run(fn, okText) {
    setBusy(true);
    setError('');
    setNotice('');
    try {
      setEntries(await fn());
      if (okText) setNotice(okText);
      return true;
    } catch (e) {
      setError(e.message || 'No se pudo guardar.');
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function add(e) {
    e.preventDefault();
    const ok = await run(
      () => addExcludedCompany(kind, value),
      'Guardado. En unos segundos se sacan de la cola sus contactos y de Resultados sus ofertas.',
    );
    if (ok) setValue('');
  }

  const byKind = (k) => entries.filter((x) => x.kind === k);

  return (
    <section aria-labelledby="excluded-companies-heading" className="card">
      <div className="section-head">
        <div>
          <span className="eyebrow">Reglas por empresa</span>
          <h3 id="excluded-companies-heading" className="m-0 font-bold" style={{ color: 'var(--text-primary)', fontSize: '1.05rem', marginTop: 4 }}>
            Empresas excluidas
          </h3>
          <p style={{ margin: '4px 0 0', color: 'var(--text-secondary)', fontSize: '0.87rem' }}>
            A estas empresas no se les manda ningún mail (sus contactos pasan a «Sacar») y sus ofertas no
            aparecen en Búsquedas. Sirve, por ejemplo, si ya estás en un proceso con ellas.
            Por <strong>nombre</strong> se buscan las palabras completas («H&amp;P» no choca con «HP Inc»);
            por <strong>dominio</strong>, el mail de los contactos y el link de las ofertas.
          </p>
        </div>
      </div>

      {entries.length > 0 ? (
        <div style={{ display: 'grid', gap: 8, margin: '0 0 16px' }}>
          {['nombre', 'dominio'].map((k) => byKind(k).length > 0 && (
            <div key={k} style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8 }}>
              <span style={{ fontSize: '0.8rem', color: 'var(--text-muted)', minWidth: 70 }}>
                {k === 'nombre' ? 'Nombres:' : 'Dominios:'}
              </span>
              {byKind(k).map((x) => (
                <span key={x.id} style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: '0.82rem', padding: '2px 4px 2px 10px', borderRadius: 999, background: 'var(--surface-subtle)', border: '1px solid var(--border-faint)', color: 'var(--text-secondary)' }}>
                  {x.label}
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => run(() => deleteExcludedCompany(x.id))}
                    aria-label={`Sacar ${x.label} de las excluidas`}
                    title="Sacar de la lista (no vuelve a poner en cola a los contactos: eso se hace a mano)"
                    style={{ border: 'none', background: 'transparent', color: 'var(--text-muted)', cursor: 'pointer', fontSize: '0.9rem', lineHeight: 1, padding: '0 6px' }}
                  >
                    ×
                  </button>
                </span>
              ))}
            </div>
          ))}
        </div>
      ) : (
        <p style={{ margin: '0 0 16px', color: 'var(--text-muted)', fontSize: '0.85rem' }}>Todavía no hay empresas excluidas.</p>
      )}

      <form onSubmit={add} style={{ display: 'grid', gridTemplateColumns: 'auto 1fr auto', gap: 12, alignItems: 'end' }}>
        <div className="detail-field">
          <span>Por</span>
          <select value={kind} onChange={(e) => setKind(e.target.value)} aria-label="Tipo de exclusión">
            <option value="nombre">Nombre</option>
            <option value="dominio">Dominio</option>
          </select>
        </div>
        <div className="detail-field">
          <span>{kind === 'nombre' ? 'Nombre de la empresa' : 'Dominio'}</span>
          <input
            value={value}
            onChange={(e) => setValue(e.target.value)}
            placeholder={kind === 'nombre' ? 'Helmerich & Payne' : 'hpidc.com'}
            aria-label={kind === 'nombre' ? 'Nombre de la empresa' : 'Dominio'}
          />
        </div>
        <button type="submit" className="primary-button" disabled={busy || value.trim().length < 2}>
          {busy ? 'Guardando…' : 'Excluir'}
        </button>
      </form>
      {notice && <p role="status" style={{ margin: '10px 0 0', color: 'var(--green-text)', fontSize: '0.85rem' }}>{notice}</p>}
      {error && <p role="alert" style={{ margin: '10px 0 0', color: 'var(--red-text)', fontSize: '0.85rem' }}>{error}</p>}
    </section>
  );
}
