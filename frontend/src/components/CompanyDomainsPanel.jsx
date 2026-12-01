import { useEffect, useState } from 'react';
import { addCompanyDomain, deleteCompanyDomain, fetchCompanyDomains } from '../lib/api';

/**
 * Empresas con varios dominios (tetratec.com + onetetra.com = TETRA).
 * Las reglas "por empresa" (1 mail por día, empresa que ya rebotó, empresa que
 * ya respondió) cuentan todos los dominios del grupo como una sola empresa.
 */
export function CompanyDomainsPanel() {
  const [groups, setGroups] = useState([]);
  const [domain, setDomain] = useState('');
  const [company, setCompany] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    fetchCompanyDomains().then(setGroups).catch((e) => setError(e.message));
  }, []);

  async function run(fn) {
    setBusy(true);
    setError('');
    try {
      setGroups(await fn());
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
    if (await run(() => addCompanyDomain(domain, company))) setDomain('');
  }

  return (
    <section aria-labelledby="company-domains-heading" className="card">
      <div className="section-head">
        <div>
          <span className="eyebrow">Reglas por empresa</span>
          <h3 id="company-domains-heading" className="m-0 font-bold" style={{ color: 'var(--text-primary)', fontSize: '1.05rem', marginTop: 4 }}>
            Empresas con varios dominios
          </h3>
          <p style={{ margin: '4px 0 0', color: 'var(--text-secondary)', fontSize: '0.87rem' }}>
            Si una empresa usa más de un dominio (por ejemplo tetratec.com y onetetra.com), agrupalos acá.
            Así cuenta como una sola empresa: si una casilla rebota o responde, se frenan las demás, y no recibe
            más de un mail por día.
          </p>
        </div>
      </div>

      {groups.length > 0 ? (
        <ul style={{ listStyle: 'none', margin: '0 0 16px', padding: 0, display: 'grid', gap: 8 }}>
          {groups.map((g) => (
            <li key={g.company_key} style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8, padding: '8px 12px', borderRadius: 10, background: 'var(--surface-subtle)', border: '1px solid var(--border-faint)' }}>
              <strong style={{ color: 'var(--text-primary)', fontSize: '0.9rem', marginRight: 4 }}>{g.company_name}</strong>
              {g.domains.map((d) => (
                <span key={d} style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: '0.82rem', padding: '2px 4px 2px 10px', borderRadius: 999, background: 'var(--surface-raised)', border: '1px solid var(--border-faint)', color: 'var(--text-secondary)' }}>
                  {d}
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => run(() => deleteCompanyDomain(d))}
                    aria-label={`Sacar ${d} de ${g.company_name}`}
                    title={`Sacar ${d} del grupo`}
                    style={{ border: 'none', background: 'transparent', color: 'var(--text-muted)', cursor: 'pointer', fontSize: '0.9rem', lineHeight: 1, padding: '0 6px' }}
                  >
                    ×
                  </button>
                </span>
              ))}
            </li>
          ))}
        </ul>
      ) : (
        <p style={{ margin: '0 0 16px', color: 'var(--text-muted)', fontSize: '0.85rem' }}>Todavía no hay grupos.</p>
      )}

      <form onSubmit={add} style={{ display: 'grid', gridTemplateColumns: '1fr 1fr auto', gap: 12, alignItems: 'end' }}>
        <div className="detail-field">
          <span>Dominio</span>
          <input value={domain} onChange={(e) => setDomain(e.target.value)} placeholder="onetetra.com" aria-label="Dominio" />
        </div>
        <div className="detail-field">
          <span>Empresa</span>
          <input
            value={company}
            onChange={(e) => setCompany(e.target.value)}
            placeholder="TETRA"
            list="company-domain-names"
            aria-label="Nombre de la empresa"
          />
          <datalist id="company-domain-names">
            {groups.map((g) => <option key={g.company_key} value={g.company_name} />)}
          </datalist>
        </div>
        <button type="submit" className="primary-button" disabled={busy || !domain.trim() || !company.trim()}>
          {busy ? 'Guardando…' : 'Agregar'}
        </button>
      </form>
      {error && <p role="alert" style={{ margin: '10px 0 0', color: 'var(--red-text)', fontSize: '0.85rem' }}>{error}</p>}
    </section>
  );
}
