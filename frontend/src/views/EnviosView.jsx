import { useState } from 'react';
import { EmailJobsView } from './EmailJobsView';
import { TemplatesView } from './TemplatesView';
import { SchedulesView } from './SchedulesView';
import { CompanyDomainsPanel } from '../components/CompanyDomainsPanel';
import { ExcludedCompaniesPanel } from '../components/ExcludedCompaniesPanel';
import { useCvFiles, useGmailStatus, useSchedules, useTemplateStats, useTemplates } from '../lib/queries';
import { API_BASE, apiFetch } from '../lib/api';
import { describeWeekdays } from '../lib/weekdays';

// "1 mail cada 20 min · 8–17 h · Lun–Sáb · hasta 27/día", leído del cronograma
// por defecto (antes era un texto fijo que no coincidía con la realidad).
function describeDefaultSchedule(schedules) {
  const s = schedules.find((x) => Number(x.is_default) === 1);
  if (!s) return 'Sin cronograma por defecto';
  const interval = Number(s.interval_minutes) || 0;
  const auto = interval > 0 ? Math.floor(Math.max(0, (s.end_hour_art - s.start_hour_art) * 60) / interval) : 0;
  const limit = s.daily_limit ? Number(s.daily_limit) : auto;
  return `Automático · 1 mail cada ${interval} min · ${s.start_hour_art}–${s.end_hour_art} h · `
    + `${describeWeekdays(s.send_weekdays)} · hasta ${limit}/día`;
}

const TABS = [
  { id: 'cola',         label: 'Conexión y CVs'   },
  { id: 'plantillas',   label: 'Plantillas'        },
  { id: 'cronogramas',  label: 'Cronogramas'       },
  { id: 'estadisticas', label: 'Estadísticas'},
];

export function EnviosView({ onRefresh }) {
  const [activeTab, setActiveTab] = useState('cola');
  const templates = useTemplates().data || [];
  const cvFiles = useCvFiles().data || [];
  const schedules = useSchedules().data || [];
  const gmailStatus = useGmailStatus().data ?? { authorized: false, has_readonly: false };
  const { data: templateStats } = useTemplateStats();

  return (
    <div className="flex flex-col gap-5">
      {/* Gmail status chip — visible en todos los tabs */}
      <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
        <div
          style={{
            display: 'inline-flex',
            alignItems: 'center',
            gap: 8,
            borderRadius: 999,
            padding: '6px 16px',
            fontSize: '0.87rem',
            fontWeight: 600,
            border: `1px solid ${gmailStatus.authorized ? 'var(--green-text)' : 'var(--amber-text)'}`,
            background: gmailStatus.authorized ? 'var(--green-bg)' : 'var(--amber-bg)',
            color: gmailStatus.authorized ? 'var(--green-text)' : 'var(--amber-text)',
          }}
          role="status"
          aria-live="polite"
        >
          <span
            style={{
              width: 8,
              height: 8,
              borderRadius: '50%',
              flexShrink: 0,
              background: gmailStatus.authorized ? 'var(--green-text)' : 'var(--amber-text)',
            }}
            aria-hidden="true"
          />
          Gmail: {gmailStatus.authorized ? 'Conectado · listo para enviar' : 'Sin autorizar — abrí "Cola" para conectar'}
        </div>
        {gmailStatus.authorized && (
          <span style={{ fontSize: '0.82rem', color: 'var(--text-muted)' }}>
            {describeDefaultSchedule(schedules)}
          </span>
        )}
      </div>

      {/* Tab switcher */}
      <div
        style={{
          display: 'flex',
          gap: 4,
          background: 'var(--surface-subtle)',
          borderRadius: 14,
          padding: 6,
          width: 'fit-content',
          border: '1px solid var(--border-faint)',
        }}
        role="tablist"
        aria-label="Secciones de envíos"
      >
        {TABS.map((tab) => (
          <button
            key={tab.id}
            type="button"
            role="tab"
            aria-selected={activeTab === tab.id}
            onClick={() => setActiveTab(tab.id)}
            style={{
              borderRadius: 10,
              padding: '7px 18px',
              fontSize: '0.87rem',
              fontWeight: 600,
              cursor: 'pointer',
              border: activeTab === tab.id ? '1px solid var(--border)' : '1px solid transparent',
              background: activeTab === tab.id ? 'var(--surface-raised)' : 'transparent',
              color: activeTab === tab.id ? 'var(--text-primary)' : 'var(--text-secondary)',
              transition: 'all 0.15s ease',
              boxShadow: activeTab === tab.id ? '0 1px 4px rgba(0,0,0,0.18)' : 'none',
            }}
          >
            {tab.label}
          </button>
        ))}
      </div>

      {/* Contenido de cada tab */}
      {activeTab === 'cola' && (
        <EmailJobsView
          cvFiles={cvFiles}
          gmailStatus={gmailStatus}
          onRefresh={onRefresh}
        />
      )}
      {activeTab === 'plantillas' && (
        <TemplatesView templates={templates} onRefresh={onRefresh} />
      )}
      {activeTab === 'cronogramas' && (
        <>
          <SchedulesView schedules={schedules} onRefresh={onRefresh} />
          <CompanyDomainsPanel />
          <ExcludedCompaniesPanel />
        </>
      )}
      {activeTab === 'estadisticas' && (
        <TemplateStatsPanel
          stats={templateStats}
          onSync={async () => {
            const res = await apiFetch(`${API_BASE}/engagement/sync`, { method: 'POST' });
            const data = await res.json();
            await Promise.all([onRefresh('jobs'), onRefresh('contacts')]);
            return data;
          }}
        />
      )}
    </div>
  );
}

function TemplateStatsPanel({ stats, onSync }) {
  const [syncing, setSyncing] = useState(false);
  const [syncMsg, setSyncMsg] = useState('');

  async function handleSync() {
    setSyncing(true);
    setSyncMsg('');
    try {
      const result = await onSync();
      if (!result?.ok) {
        setSyncMsg(`Sin acceso: ${result?.reason || 'Gmail no autorizado.'}`);
        return;
      }
      if (result.skipped) {
        setSyncMsg(`No se sincronizó todavía: ${result?.reason || 'ya hay una sincronización reciente en curso.'} Probá de nuevo en un minuto.`);
        return;
      }
      const replies = result.replies_found ?? 0;
      const bounces = result.bounces_found ?? 0;
      if (replies === 0 && bounces === 0) {
        setSyncMsg('Todo al día — no hay novedades desde la última sincronización.');
      } else {
        const parts = [];
        if (replies > 0) parts.push(`${replies} respuesta${replies !== 1 ? 's' : ''} nueva${replies !== 1 ? 's' : ''}`);
        if (bounces > 0) parts.push(`${bounces} rebote${bounces !== 1 ? 's' : ''} detectado${bounces !== 1 ? 's' : ''}`);
        setSyncMsg(`✓ ${parts.join(' · ')}`);
      }
    } catch {
      setSyncMsg('Error al sincronizar — revisá la conexión.');
    } finally {
      setSyncing(false);
    }
  }

  const rows = stats?.templates ?? [];
  const totals = stats?.totals ?? { sent: 0, replied: 0, response_rate: 0 };

  return (
    <section className="card" aria-labelledby="stats-heading">
      <div className="section-head">
        <div>
          <span className="eyebrow">Engagement</span>
          <h3 id="stats-heading" className="m-0 font-bold" style={{ color: 'var(--text-primary)', fontSize: '1.05rem', marginTop: 4 }}>
            Estadísticas por plantilla
          </h3>
          <p style={{ margin: '4px 0 0', color: 'var(--text-secondary)', fontSize: '0.87rem' }}>
            Se cuentan personas, no mails, y solo respuestas reales (las automáticas van aparte).
            Total: {totals.sent} personas contactadas · {totals.replied} respondieron · <strong>{totals.response_rate}%</strong>
            {totals.autoreplies ? ` · ${totals.autoreplies} respuestas automáticas` : ''}
          </p>
        </div>
        <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'flex-end', gap: 6 }}>
          <button
            type="button"
            className="primary-button"
            onClick={handleSync}
            disabled={syncing}
            aria-label="Sincronizar respuestas y rebotes desde Gmail"
          >
            {syncing ? 'Sincronizando…' : '↺ Sincronizar Gmail'}
          </button>
          {syncMsg && <span style={{ fontSize: '0.82rem', color: 'var(--text-muted)' }}>{syncMsg}</span>}
        </div>
      </div>

      {rows.length === 0 ? (
        <p style={{ color: 'var(--text-secondary)', fontSize: '0.9rem' }}>
          Sin datos aún — asegurate de haber enviado emails con plantillas y de tener Gmail autorizado con permiso de lectura.
        </p>
      ) : (
        <div style={{ overflowX: 'auto', borderRadius: 16, border: '1px solid var(--border-faint)' }}>
          <table className="w-full border-collapse" style={{ minWidth: 420 }}>
            <thead>
              <tr>
                {['Plantilla', 'Personas contactadas', 'Respondieron', 'Tasa'].map(col => (
                  <th
                    key={col}
                    scope="col"
                    style={{ background: 'var(--surface-subtle)', color: 'var(--text-muted)', fontSize: '0.75rem', textTransform: 'uppercase', letterSpacing: '0.07em', padding: '10px 16px', textAlign: 'left', borderBottom: '1px solid var(--border-faint)', fontFamily: "'Barlow Condensed', sans-serif", fontWeight: 600 }}
                  >
                    {col}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map(row => (
                <tr key={row.template_id} style={{ borderBottom: '1px solid var(--border-faint)' }}>
                  <td style={{ padding: '12px 16px', fontWeight: 600, color: 'var(--text-primary)', fontSize: '0.9rem' }}>
                    {row.name}
                  </td>
                  <td style={{ padding: '12px 16px', color: 'var(--text-secondary)', fontSize: '0.9rem' }}>{row.sent}</td>
                  <td style={{ padding: '12px 16px', color: 'var(--text-secondary)', fontSize: '0.9rem' }}>{row.replied}</td>
                  <td style={{ padding: '12px 16px' }}>
                    <span style={{
                      fontSize: '0.82rem',
                      fontWeight: 700,
                      padding: '3px 10px',
                      borderRadius: 999,
                      background: row.response_rate >= 20 ? 'var(--green-bg)' : row.response_rate >= 5 ? 'var(--amber-bg)' : 'var(--gray-bg)',
                      color: row.response_rate >= 20 ? 'var(--green-text)' : row.response_rate >= 5 ? 'var(--amber-text)' : 'var(--gray-text)',
                    }}>
                      {row.response_rate}%
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
