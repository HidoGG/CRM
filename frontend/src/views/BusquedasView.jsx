import { useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { API_BASE, apiFetch, applyJobOfferReevaluation, reevaluateJobOffer, saveGmailAlertLabels, searchJobOffers, updateJobOffer } from '../lib/api';

// Descarga autenticada del CV sugerido (un <a href> no manda la API key → 401).
async function downloadCv(cvId, fileName) {
  const res = await apiFetch(`${API_BASE}/cv-files/${cvId}/download`);
  if (!res.ok) throw new Error(`Error ${res.status}`);
  const blobUrl = URL.createObjectURL(await res.blob());
  const a = document.createElement('a');
  a.href = blobUrl;
  a.download = fileName || 'CV.pdf';
  a.click();
  URL.revokeObjectURL(blobUrl);
}
import { useGmailAlerts, useJobOffers, useLastJobSearch } from '../lib/queries';
import { LoadState, isReady } from '../components/LoadState';
import {
  APPLICATION_STATUS,
  APPLICATION_STATUS_LABEL,
  SCORE_STYLE,
  canUseAssistant,
  daysSinceContact,
  gmailSealText,
  googleSearchUrl,
  prepareAssistantSession,
  splitLines,
} from '../lib/jobOffers';

const TABS = [
  { id: 'result',    label: 'Resultados' },
  { id: 'saved',     label: 'Mis postulaciones' },
  { id: 'dismissed', label: 'Descartadas' },
];

const UNDO_SECONDS = 10;
// Igual que job_search.CONFIRM_PREFIX: requisito del aviso que el perfil no menciona.
const CONFIRM_PREFIX = 'A confirmar: ';

/** A dónde vuelve una descartada al restaurarla: si tenía postulación (o nota D/F,
 *  que Resultados no muestra) va a "Mis postulaciones"; si no, a "Resultados". */
const restoreTarget = (o) => (o.application_status || ['D', 'F'].includes(o.score) ? 'saved' : 'result');

const SCORE_FILTERS = ['Todas', 'A', 'B', 'C', 'Gmail'];
const isGmailOnly = (o) => o.ai_evaluated === false;
const matchesScoreFilter = (o, f) => (f === 'Todas' ? true : f === 'Gmail' ? isGmailOnly(o) : o.score === f);

const SAVED_FILTERS = [
  { id: 'todas',      label: 'Todas',      match: () => true },
  { id: 'seguir',     label: 'Para seguir', match: (o) => o.follow_up_due },
  { id: 'pendiente',  label: 'Pendientes', match: (o) => o.application_status === 'pendiente' },
  { id: 'activas',    label: 'Postulado / En proceso', match: (o) => ['postulado', 'en_proceso', 'entrevista'].includes(o.application_status) },
  { id: 'cerradas',   label: 'Cerradas',   match: (o) => ['rechazado', 'cerrado'].includes(o.application_status) },
];

// ── Íconos ────────────────────────────────────────────────────────────────────
const SearchIcon = () => (
  <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <circle cx="11" cy="11" r="7"/><line x1="21" y1="21" x2="16.65" y2="16.65"/>
  </svg>
);
const ExternalIcon = () => (
  <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/>
  </svg>
);

function fmtDateTime(iso) {
  if (!iso) return null;
  const d = new Date(iso);
  return `${d.toLocaleDateString('es-AR', { day: '2-digit', month: '2-digit' })} ${d.toLocaleTimeString('es-AR', { hour: '2-digit', minute: '2-digit' })}`;
}

function fmtDate(iso) {
  if (!iso) return null;
  return new Date(iso).toLocaleDateString('es-AR', { day: '2-digit', month: '2-digit', year: 'numeric' });
}

// ── Vista principal ───────────────────────────────────────────────────────────

export function BusquedasView() {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const [tab, setTab] = useState('result');
  const resultsQuery = useJobOffers('result');
  const savedQuery = useJobOffers('saved');
  const dismissedQuery = useJobOffers('dismissed');
  const results = resultsQuery.data || [];
  const saved = savedQuery.data || [];
  const dismissed = dismissedQuery.data || [];
  // Mientras no llegan, nada de ceros ni «no hay resultados»: Cargando… / No se pudo conectar
  const tabQuery = { result: resultsQuery, saved: savedQuery, dismissed: dismissedQuery };
  const [busyId, setBusyId] = useState(null);
  const [actionError, setActionError] = useState('');
  const [undo, setUndo] = useState(null); // { offer, prevStatus, text }
  const undoTimerRef = useRef(null);

  useEffect(() => () => clearTimeout(undoTimerRef.current), []);

  const followUpCount = saved.filter((o) => o.follow_up_due).length;

  async function refreshOffers() {
    await qc.invalidateQueries({ queryKey: ['jobOffers'] });
  }

  async function patchOffer(offer, patch) {
    setBusyId(offer.id);
    setActionError('');
    try {
      await updateJobOffer(offer.id, patch);
      await refreshOffers();
      return true;
    } catch (err) {
      setActionError(err.message);
      return false;
    } finally {
      setBusyId(null);
    }
  }

  /** Descartar (o Quitar) con "Deshacer" durante unos segundos. */
  async function dismissOffer(offer, text) {
    const ok = await patchOffer(offer, { status: 'dismissed' });
    if (!ok) return;
    clearTimeout(undoTimerRef.current);
    setUndo({ offer, prevStatus: offer.status, text });
    undoTimerRef.current = setTimeout(() => setUndo(null), UNDO_SECONDS * 1000);
  }

  async function undoDismiss() {
    if (!undo) return;
    clearTimeout(undoTimerRef.current);
    const { offer, prevStatus } = undo;
    setUndo(null);
    await patchOffer(offer, { status: prevStatus });
  }

  function removeSaved(offer) {
    const ok = window.confirm(
      `¿Quitar «${offer.title}» de Mis postulaciones?\n\nVa a "Descartadas" y la podés restaurar cuando quieras.`,
    );
    if (ok) dismissOffer(offer, `Quitaste «${offer.title}» de tus postulaciones.`);
  }

  async function openInAssistant(offer) {
    setBusyId(offer.id);
    setActionError('');
    try {
      const state = await prepareAssistantSession(offer);
      await refreshOffers();
      navigate('/asistente', { state });
    } catch (err) {
      setActionError(err.message);
      setBusyId(null);
    }
  }

  const countOf = (id, list) => (isReady(tabQuery[id]) ? list.length : '…');
  const tabCounts = { result: countOf('result', results), saved: countOf('saved', saved), dismissed: countOf('dismissed', dismissed) };

  return (
    <div className="flex flex-col gap-5">
      {/* Selector de sub-pestaña */}
      <div
        role="tablist"
        aria-label="Secciones de búsquedas"
        style={{
          display: 'flex', gap: 4, background: 'var(--surface-subtle)', borderRadius: 14,
          padding: 6, width: 'fit-content', maxWidth: '100%', border: '1px solid var(--border-faint)', flexWrap: 'wrap',
        }}
      >
        {TABS.map((t) => {
          const active = tab === t.id;
          return (
            <button
              key={t.id}
              type="button"
              role="tab"
              aria-selected={active}
              onClick={() => setTab(t.id)}
              style={{
                display: 'inline-flex', alignItems: 'center', gap: 8,
                borderRadius: 10, padding: '7px 18px', fontSize: '0.87rem', fontWeight: 600, cursor: 'pointer',
                border: active ? '1px solid var(--border)' : '1px solid transparent',
                background: active ? 'var(--surface-raised)' : 'transparent',
                color: active ? 'var(--text-primary)' : 'var(--text-secondary)',
                boxShadow: active ? '0 1px 4px rgba(0,0,0,0.18)' : 'none',
                transition: 'all 0.15s ease',
              }}
            >
              {t.label}
              <span style={{ fontSize: '0.75rem', color: 'var(--text-muted)', fontVariantNumeric: 'tabular-nums' }}>
                {tabCounts[t.id]}
              </span>
              {t.id === 'saved' && followUpCount > 0 && (
                <span
                  title={`${followUpCount} para hacer seguimiento`}
                  style={{
                    minWidth: 20, height: 20, borderRadius: 999, padding: '0 6px', fontSize: '0.72rem', fontWeight: 700,
                    display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
                    background: 'var(--red-text)', color: '#fff',
                  }}
                >
                  {followUpCount}
                </span>
              )}
            </button>
          );
        })}
      </div>

      {actionError && (
        <div role="alert" style={{ padding: '10px 14px', borderRadius: 10, background: 'var(--red-bg)', color: 'var(--red-text)', fontSize: '0.86rem' }}>
          {actionError}
        </div>
      )}

      {undo && (
        <div
          role="status"
          style={{
            display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap', padding: '10px 14px', borderRadius: 10,
            background: 'var(--surface-subtle)', color: 'var(--text-primary)', fontSize: '0.86rem',
            border: '1px solid var(--border)',
          }}
        >
          <span style={{ flex: 1, minWidth: 200 }}>{undo.text} Está en «Descartadas».</span>
          <SmallButton variant="primary" onClick={undoDismiss} disabled={busyId === undo.offer.id}>
            Deshacer
          </SmallButton>
        </div>
      )}

      {!isReady(tabQuery[tab]) && <LoadState query={tabQuery[tab]} what="las ofertas" />}
      {tab === 'result' && isReady(resultsQuery) && (
        <ResultsTab
          offers={results}
          busyId={busyId}
          onSave={(o) => patchOffer(o, { status: 'saved' })}
          onDismiss={(o) => dismissOffer(o, `Descartaste «${o.title}».`)}
          onAnalyze={openInAssistant}
          onSearched={refreshOffers}
        />
      )}
      {tab === 'saved' && isReady(savedQuery) && (
        <SavedTab
          offers={saved}
          busyId={busyId}
          onPatch={patchOffer}
          onRemove={removeSaved}
          onAnalyze={openInAssistant}
        />
      )}
      {tab === 'dismissed' && isReady(dismissedQuery) && (
        <DismissedTab
          offers={dismissed}
          busyId={busyId}
          onRestore={(o) => patchOffer(o, { status: restoreTarget(o) })}
        />
      )}
    </div>
  );
}

// ── Resultados ────────────────────────────────────────────────────────────────

function ResultsTab({ offers, busyId, onSave, onDismiss, onAnalyze, onSearched }) {
  const [searching, setSearching] = useState(false);
  const [elapsed, setElapsed] = useState(0);
  const [freshSummary, setFreshSummary] = useState(null);
  // Si no buscaste en esta visita, se muestra el resumen guardado de la última búsqueda.
  const savedSummary = useLastJobSearch().data?.summary || null;
  const summary = freshSummary || savedSummary;
  const setSummary = setFreshSummary;
  const [error, setError] = useState('');
  const [scoreFilter, setScoreFilter] = useState('Todas');
  const timerRef = useRef(null);

  useEffect(() => () => clearInterval(timerRef.current), []);

  const lastRunAt = useMemo(() => {
    const times = offers.map((o) => o.search_run_at).filter(Boolean).sort();
    return times.length ? times[times.length - 1] : null;
  }, [offers]);

  const [showGmailPanel, setShowGmailPanel] = useState(false);
  const [showNoHits, setShowNoHits] = useState(false);
  // Filtros extra (solo en pantalla): nuevas de la última búsqueda, empresa y texto.
  const [onlyNew, setOnlyNew] = useState(false);
  const [companyFilter, setCompanyFilter] = useState('');
  const [textFilter, setTextFilter] = useState('');
  // Agrupadas por company_key (del servidor): SLB y Schlumberger, YPF e YPF S.A.,
  // las variantes de Adecco… quedan juntas. Se muestra el nombre más usado.
  const companyKeyOf = (o) => o.company_key || (o.company || 'Confidencial').trim().toLowerCase();
  const companyOptions = useMemo(() => {
    const groups = new Map();
    for (const o of offers) {
      const key = companyKeyOf(o);
      const g = groups.get(key) || { count: 0, names: new Map() };
      const name = (o.company || 'Confidencial').trim();
      g.count += 1;
      g.names.set(name, (g.names.get(name) || 0) + 1);
      groups.set(key, g);
    }
    return [...groups.entries()]
      .map(([key, g]) => {
        const label = [...g.names.entries()].sort((a, b) => b[1] - a[1] || a[0].length - b[0].length)[0][0];
        return [key, label, g.count, g.names.size];
      })
      .sort((a, b) => b[2] - a[2] || a[1].localeCompare(b[1], 'es'));
  }, [offers]);
  const newCount = lastRunAt ? offers.filter((o) => o.search_run_at === lastRunAt).length : 0;
  const plainText = (v) => String(v || '').toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '');
  const filtered = offers.filter((o) => matchesScoreFilter(o, scoreFilter)
    && (!onlyNew || (lastRunAt && o.search_run_at === lastRunAt))
    && (!companyFilter || companyKeyOf(o) === companyFilter)
    && (!textFilter.trim() || plainText(`${o.title} ${o.company} ${o.location}`).includes(plainText(textFilter.trim()))));
  const extraFilters = onlyNew || companyFilter || textFilter.trim();
  // Ofertas de Gmail que no tienen ninguna palabra clave del perfil: van al final,
  // plegadas, para que no tapen las que sí tienen que ver.
  const noHits = filtered.filter((o) => isGmailOnly(o) && !(o.keyword_hits || []).length);
  const withHits = filtered.filter((o) => !noHits.includes(o));
  const visible = showNoHits ? [...withHits, ...noHits] : withHits;
  const scoreCounts = useMemo(() => {
    const c = { Todas: offers.length };
    for (const o of offers) {
      const key = isGmailOnly(o) ? 'Gmail' : o.score;
      c[key] = (c[key] || 0) + 1;
    }
    return c;
  }, [offers]);

  async function handleSearch() {
    if (searching) return;
    setSearching(true);
    setError('');
    setSummary(null);
    setElapsed(0);
    const started = Date.now();
    timerRef.current = setInterval(() => setElapsed(Math.floor((Date.now() - started) / 1000)), 1000);
    try {
      const res = await searchJobOffers();
      setSummary(res);
      await onSearched();
    } catch (err) {
      setError(err.message);
    } finally {
      clearInterval(timerRef.current);
      setSearching(false);
    }
  }

  return (
    <div className="flex flex-col gap-4">
      {/* Barra de búsqueda */}
      <section className="card" style={{ display: 'flex', alignItems: 'center', gap: 14, flexWrap: 'wrap' }}>
        <button
          type="button"
          className="primary-button"
          onClick={handleSearch}
          disabled={searching}
          style={{ display: 'inline-flex', alignItems: 'center', gap: 8, padding: '10px 20px', fontSize: '0.95rem' }}
        >
          <SearchIcon />
          {searching ? 'Buscando…' : 'Buscar'}
        </button>
        <div style={{ display: 'grid', gap: 2, minWidth: 0, flex: 1 }}>
          {searching ? (
            <>
              <span style={{ fontWeight: 600, color: 'var(--text-primary)', fontSize: '0.9rem' }} aria-live="polite">
                Buscando ofertas en Google y en tus alertas de Gmail… {elapsed} s
              </span>
              <span style={{ fontSize: '0.8rem', color: 'var(--text-muted)' }}>
                Suele tardar entre 1 y 2 minutos. Podés quedarte en esta pantalla.
              </span>
            </>
          ) : (
            <>
              <span style={{ fontWeight: 600, color: 'var(--text-primary)', fontSize: '0.9rem' }}>
                Ofertas para tu perfil en Neuquén y Río Negro
              </span>
              <span style={{ fontSize: '0.8rem', color: 'var(--text-muted)' }}>
                {lastRunAt ? `Última búsqueda: ${fmtDateTime(lastRunAt)}` : 'Todavía no buscaste. Tocá "Buscar".'}
                {' · '}De internet solo muestra notas A, B y C. Las que ya guardaste o descartaste no se repiten.
              </span>
            </>
          )}
        </div>
        <button
          type="button"
          onClick={() => setShowGmailPanel((v) => !v)}
          aria-expanded={showGmailPanel}
          style={{
            fontSize: '0.84rem', fontWeight: 600, padding: '8px 14px', borderRadius: 9, cursor: 'pointer',
            background: showGmailPanel ? 'var(--accent-subtle)' : 'var(--surface-raised)',
            color: showGmailPanel ? 'var(--accent)' : 'var(--text-primary)', border: '1px solid var(--border)',
          }}
        >
          ✉️ Etiquetas de Gmail
        </button>
      </section>

      {showGmailPanel && <GmailLabelsPanel onClose={() => setShowGmailPanel(false)} />}

      {error && (
        <div role="alert" style={{ padding: '12px 16px', borderRadius: 10, background: 'var(--amber-bg)', color: 'var(--amber-text)', fontSize: '0.88rem', lineHeight: 1.5 }}>
          {error}
        </div>
      )}

      {summary && !searching && <SearchSummary summary={summary} saved={!freshSummary} />}

      {/* Filtro por nota */}
      {offers.length > 0 && (
        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }} role="group" aria-label="Filtrar por nota">
          {SCORE_FILTERS.map((f) => (
            <FilterChip
              key={f}
              label={f === 'Todas' ? 'Todas' : f === 'Gmail' ? 'Gmail (sin IA)' : `Nota ${f}`}
              count={scoreCounts[f] || 0}
              active={scoreFilter === f}
              onClick={() => setScoreFilter(f)}
            />
          ))}
          <span aria-hidden="true" style={{ width: 1, background: 'var(--border-faint)', margin: '0 4px' }} />
          <FilterChip
            label="Solo nuevas (última búsqueda)"
            count={newCount}
            active={onlyNew}
            onClick={() => setOnlyNew((v) => !v)}
          />
          <select
            aria-label="Filtrar por empresa"
            value={companyFilter}
            onChange={(e) => setCompanyFilter(e.target.value)}
            style={{ borderRadius: 999, border: '1px solid var(--border)', background: 'var(--surface-raised)', color: 'var(--text-primary)', padding: '5px 10px', fontSize: '0.82rem' }}
          >
            <option value="">Todas las empresas</option>
            {companyOptions.map(([key, label, n, variants]) => (
              <option key={key} value={key}>{label}{variants > 1 ? ' (y otros nombres)' : ''} ({n})</option>
            ))}
          </select>
          <input
            type="search"
            aria-label="Buscar en los resultados"
            placeholder="Buscar puesto, empresa o lugar…"
            value={textFilter}
            onChange={(e) => setTextFilter(e.target.value)}
            style={{ borderRadius: 999, border: '1px solid var(--border)', background: 'var(--surface-input)', color: 'var(--text-primary)', padding: '5px 12px', fontSize: '0.82rem', minWidth: 200 }}
          />
          {extraFilters && (
            <button type="button" className="ghost-button" style={{ fontSize: '0.8rem', padding: '4px 10px' }}
              onClick={() => { setOnlyNew(false); setCompanyFilter(''); setTextFilter(''); }}>
              Limpiar filtros
            </button>
          )}
        </div>
      )}

      {filtered.length === 0 && !searching && (
        <EmptyState
          text={offers.length === 0
            ? 'No hay resultados pendientes. Tocá "Buscar" para traer ofertas nuevas.'
            : extraFilters ? 'No hay ofertas con esos filtros.' : 'No hay ofertas con esa nota.'}
        />
      )}

      <div style={{ display: 'grid', gap: 10 }}>
        {visible.map((offer) => (
          <OfferCard key={offer.id} offer={offer} isNew={offer.search_run_at === lastRunAt && Boolean(freshSummary)}>
            <ActionLinkButtons offer={offer} />
            {canUseAssistant(offer) && (
              <SmallButton onClick={() => onAnalyze(offer)} disabled={busyId === offer.id}>
                Analizar en Asistente
              </SmallButton>
            )}
            <ReevaluateButton offer={offer} />
            <SmallButton variant="primary" onClick={() => onSave(offer)} disabled={busyId === offer.id}>
              Guardar
            </SmallButton>
            <SmallButton variant="danger" onClick={() => onDismiss(offer)} disabled={busyId === offer.id}>
              Descartar
            </SmallButton>
          </OfferCard>
        ))}
      </div>

      {noHits.length > 0 && (
        <button
          type="button"
          onClick={() => setShowNoHits((v) => !v)}
          aria-expanded={showNoHits}
          style={{
            alignSelf: 'flex-start', fontSize: '0.84rem', fontWeight: 600, padding: '8px 14px',
            borderRadius: 9, cursor: 'pointer', background: 'var(--surface-raised)',
            color: 'var(--text-secondary)', border: '1px dashed var(--border)',
          }}
        >
          {showNoHits
            ? 'Ocultar las de Gmail sin coincidencias'
            : `Mostrar ${plural(noHits.length, 'oferta de Gmail sin coincidencias', 'ofertas de Gmail sin coincidencias')} con tu perfil`}
        </button>
      )}
    </div>
  );
}

const VERIFY_OUTCOME_TEXT = {
  guardada: () => 'quedó en Resultados',
  descartada: () => 'fue a Descartadas (se puede restaurar)',
  vencida: () => 'el aviso está vencido: fue a Descartadas',
  ya_estaba: (v) => `era la misma que ya tenías guardada${v.existing_title ? ` («${v.existing_title}»)` : ''}: no se agregó otra tarjeta`,
};

const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;

function SearchSummary({ summary, saved = false }) {
  const internet = summary.internet;
  const gmail = summary.gmail && !summary.gmail.skipped ? summary.gmail : null;
  const totalNew = (internet?.new || 0) + (gmail?.new || 0);

  const internetParts = [];
  if (internet?.already_known) internetParts.push(`${plural(internet.already_known, 'repetida', 'repetidas')} (ya estaban en tu lista, guardadas o descartadas)`);
  if (internet?.merged) internetParts.push(`${internet.merged} ya estaban por Gmail`);
  if (internet?.low_score) internetParts.push(`${internet.low_score} descartadas por nota baja (D/F)`);
  if (internet?.other_zone) internetParts.push(`${internet.other_zone} de otra zona`);
  if (internet?.excluded) internetParts.push(`${internet.excluded} de empresas excluidas`);
  if (internet?.expired) internetParts.push(`${plural(internet.expired, 'vencida', 'vencidas')} (fueron directo a Descartadas)`);
  const verify = internet?.verify;
  const verifyParts = [];
  if (verify?.checked) verifyParts.push(`${plural(verify.checked, 'nota A/B verificada', 'notas A/B verificadas')} con el aviso completo`);
  if (verify?.lowered) verifyParts.push(`${verify.lowered} bajaron al verificarlas`);
  if (verify?.dismissed) verifyParts.push(`${verify.dismissed} quedaron en D/F y fueron a Descartadas (con el motivo, se pueden restaurar)`);
  if (verify?.unverified && !verify?.quota_hit) verifyParts.push(`${plural(verify.unverified, 'quedó', 'quedaron')} como «Nota sin verificar»`);

  const gmailParts = [];
  if (gmail?.already_known) gmailParts.push(`${plural(gmail.already_known, 'repetida', 'repetidas')} (ya estaban en tu lista, guardadas o descartadas)`);
  if (gmail?.merged) gmailParts.push(`${gmail.merged} ya estaban por internet (quedó una sola tarjeta)`);
  if (gmail?.other_zone) gmailParts.push(`${gmail.other_zone} de otra zona`);
  if (gmail?.excluded) gmailParts.push(`${gmail.excluded} de empresas excluidas`);
  if (gmail?.unreadable) gmailParts.push(`${plural(gmail.unreadable, 'mail no se pudo leer', 'mails no se pudieron leer')} (quedan con «Ver mail»)`);

  const apps = summary.applications;
  const appParts = [];
  if (apps?.confirmed) appParts.push(`${plural(apps.confirmed, 'oferta marcada', 'ofertas marcadas')} como Postulado`);
  if (apps?.rejected) appParts.push(`${plural(apps.rejected, 'oferta marcada', 'ofertas marcadas')} como Rechazado`);
  const clean = summary.auto_clean;
  const cleanParts = [];
  if (clean?.expired) cleanParts.push(`${plural(clean.expired, 'oferta vencida', 'ofertas vencidas')}`);
  if (clean?.excluded) cleanParts.push(`${clean.excluded} de empresas excluidas`);
  const warnings = [summary.internet_error, summary.gmail_error].filter(Boolean);
  if (verify?.quota_hit) {
    warnings.push(`Se llegó al límite de uso de Gemini: ${plural(verify.unverified, 'oferta quedó', 'ofertas quedaron')} como «Nota sin verificar». Podés verificarlas después con «Volver a evaluar».`);
  }
  if (summary.gmail?.skipped === 'no_labels') {
    warnings.push('Gmail: todavía no elegiste etiquetas. Tocá «✉️ Etiquetas de Gmail».');
  }
  if (gmail?.truncated) {
    const left = gmail.pending_after ? ` (quedan ${gmail.pending_after})` : '';
    warnings.push(`Gmail: había muchos mails sin leer${left}. Volvé a tocar «Buscar» para leer los que faltan.`);
  }
  if (gmail?.ignored) {
    const senders = (gmail.ignored_senders || [])
      .map((s) => `${s.sender}${s.count > 1 ? ` (${s.count})` : ''}: «${s.subject}»`)
      .join(' · ');
    warnings.push(
      `Gmail: ${plural(gmail.ignored, 'mail etiquetado no se leyó', 'mails etiquetados no se leyeron')} ` +
      `porque no ${gmail.ignored === 1 ? 'es una alerta' : 'son alertas'} de un portal conocido` +
      (senders ? ` — ${senders}` : '') + '.' +
      (gmail.ignored_before ? ` (Además hay ${gmail.ignored_before} que ya te avisé antes.)` : ''),
    );
  }

  return (
    <div className="flex flex-col gap-2">
      <div
        role="status"
        style={{
          padding: '12px 16px', borderRadius: 10, fontSize: '0.88rem', lineHeight: 1.55,
          background: totalNew > 0 ? 'var(--green-bg)' : 'var(--surface-subtle)',
          color: totalNew > 0 ? 'var(--green-text)' : 'var(--text-secondary)',
          border: '1px solid var(--border-faint)', display: 'grid', gap: 4,
        }}
      >
        <strong>
          {saved && summary.run_at ? `Última búsqueda (${fmtDateTime(summary.run_at)}): ` : ''}
          {totalNew > 0 ? plural(totalNew, 'oferta nueva', 'ofertas nuevas') : 'No aparecieron ofertas nuevas'}
        </strong>
        {internet && (
          <span>
            🌐 Internet: {plural(internet.new, 'nueva', 'nuevas')} — se revisaron {internet.found}.
            {internetParts.length > 0 && ` (${internetParts.join(' · ')})`}
          </span>
        )}
        {gmail && (
          <span>
            ✉️ Gmail: {plural(gmail.new, 'nueva', 'nuevas')} — {plural(gmail.mails_read, 'mail leído', 'mails leídos')}.
            {gmailParts.length > 0 && ` (${gmailParts.join(' · ')})`}
          </span>
        )}
        {verifyParts.length > 0 && (
          <span>🔎 Verificación: {verifyParts.join(' · ')}.</span>
        )}
        {(verify?.items || []).filter((v) => v.score !== v.score_before || v.outcome === 'ya_estaba').map((v, i) => (
          <span key={i} style={{ paddingLeft: 18 }}>
            {v.score > v.score_before ? '⬇' : v.score < v.score_before ? '⬆' : '='} «{v.title}» ({v.company}):
            {' '}{v.score_before} → {v.score}
            {v.title_before && v.title_before !== v.title ? ` (antes se llamaba «${v.title_before}»)` : ''}
            {' — '}{VERIFY_OUTCOME_TEXT[v.outcome] ? VERIFY_OUTCOME_TEXT[v.outcome](v) : v.outcome}
          </span>
        ))}
        {appParts.length > 0 && (
          <span>📬 Avisos de postulación: {appParts.join(' · ')}.</span>
        )}
        {cleanParts.length > 0 && (
          <span>🤖 Se pasaron a Descartadas: {cleanParts.join(' · ')}.</span>
        )}
      </div>
      {warnings.map((w) => (
        <div key={w} role="alert" style={{ padding: '10px 14px', borderRadius: 10, background: 'var(--amber-bg)', color: 'var(--amber-text)', fontSize: '0.86rem', lineHeight: 1.5 }}>
          {w}
        </div>
      ))}
    </div>
  );
}

// ── Panel "Etiquetas de Gmail" ────────────────────────────────────────────────

function daysText(days) {
  if (days === 0) return 'hoy';
  if (days === 1) return 'hace 1 día';
  return `hace ${days} días`;
}

function GmailLabelsPanel({ onClose }) {
  const qc = useQueryClient();
  const { data, isLoading, error } = useGmailAlerts(true);
  const [chosen, setChosen] = useState(null); // null = todavía igual a lo guardado
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState('');

  const savedIds = useMemo(() => (data?.selected || []).map((l) => l.id), [data]);
  const current = chosen ?? savedIds;
  const dirty = chosen !== null && (chosen.length !== savedIds.length || chosen.some((id) => !savedIds.includes(id)));

  function toggle(id) {
    setChosen((prev) => {
      const base = prev ?? savedIds;
      return base.includes(id) ? base.filter((x) => x !== id) : [...base, id];
    });
  }

  async function handleSave() {
    setSaving(true);
    setSaveError('');
    try {
      await saveGmailAlertLabels(current);
      setChosen(null);
      await qc.invalidateQueries({ queryKey: ['gmailAlerts'] });
    } catch (err) {
      setSaveError(err.message);
    } finally {
      setSaving(false);
    }
  }

  return (
    <section className="card" aria-label="Etiquetas de Gmail" style={{ display: 'grid', gap: 14, padding: '16px 18px' }}>
      <div style={{ display: 'flex', alignItems: 'flex-start', gap: 12 }}>
        <div style={{ flex: 1, display: 'grid', gap: 4 }}>
          <h3 style={{ margin: 0, fontSize: '0.98rem', fontWeight: 700, color: 'var(--text-primary)' }}>
            Etiquetas de Gmail que se leen al tocar «Buscar»
          </h3>
          <span style={{ fontSize: '0.8rem', color: 'var(--text-muted)', lineHeight: 1.5 }}>
            Solo se leen estas etiquetas y solo las alertas de portales conocidos. El contenido de los mails
            no se manda a ninguna IA y no se guarda: solo puesto, empresa, lugar y link. No se marca nada como leído.
          </span>
        </div>
        <SmallButton onClick={onClose}>Cerrar</SmallButton>
      </div>

      {isLoading && <span style={{ fontSize: '0.86rem', color: 'var(--text-muted)' }}>Consultando Gmail…</span>}
      {error && <span role="alert" style={{ fontSize: '0.86rem', color: 'var(--red-text)' }}>{error.message}</span>}
      {data && !data.connected && (
        <span role="alert" style={{ fontSize: '0.86rem', color: 'var(--red-text)' }}>
          Gmail no está conectado. Reconectalo en Configuración → Conexión y CVs.
        </span>
      )}

      {data?.connected && (
        <>
          <div style={{ display: 'grid', gap: 6 }}>
            {data.available.length === 0 && (
              <span style={{ fontSize: '0.86rem', color: 'var(--text-muted)' }}>
                No hay etiquetas que empiecen con «Búsqueda laboral/Alertas».
              </span>
            )}
            {data.available.map((label) => (
              <label key={label.id} style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: '0.88rem', color: 'var(--text-primary)', cursor: 'pointer' }}>
                <input type="checkbox" checked={current.includes(label.id)} onChange={() => toggle(label.id)} />
                {label.name}
              </label>
            ))}
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            <SmallButton variant="primary" onClick={handleSave} disabled={!dirty || saving}>
              {saving ? 'Guardando…' : 'Guardar etiquetas'}
            </SmallButton>
            {saveError && <span role="alert" style={{ fontSize: '0.82rem', color: 'var(--red-text)' }}>{saveError}</span>}
          </div>

          {data.selected.length > 0 && (
            <div style={{ display: 'grid', gap: 4 }}>
              <span style={{ fontSize: '0.82rem', fontWeight: 700, color: 'var(--text-secondary)' }}>
                Última alerta por portal (en las etiquetas elegidas)
              </span>
              {data.portals.map((p) => (
                <span key={p.id} style={{ fontSize: '0.84rem', color: p.stale ? 'var(--amber-text)' : 'var(--text-secondary)' }}>
                  {p.stale ? '⚠ ' : '✓ '}
                  <strong>{p.name}:</strong>{' '}
                  {p.days_since === null
                    ? 'sin alertas todavía'
                    : `${daysText(p.days_since)}${p.stale ? ` — más de ${data.stale_days} días sin alertas: fijate si la alerta sigue activa` : ''}`}
                </span>
              ))}
            </div>
          )}
        </>
      )}
    </section>
  );
}

// ── Mis postulaciones ─────────────────────────────────────────────────────────

function SavedTab({ offers, busyId, onPatch, onRemove, onAnalyze }) {
  const [filter, setFilter] = useState('todas');
  const active = SAVED_FILTERS.find((f) => f.id === filter) || SAVED_FILTERS[0];
  const visible = offers.filter(active.match);

  return (
    <div className="flex flex-col gap-4">
      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }} role="group" aria-label="Filtrar postulaciones">
        {SAVED_FILTERS.map((f) => (
          <FilterChip
            key={f.id}
            label={f.label}
            count={offers.filter(f.match).length}
            active={filter === f.id}
            alert={f.id === 'seguir'}
            onClick={() => setFilter(f.id)}
          />
        ))}
      </div>

      {visible.length === 0 && (
        <EmptyState
          text={offers.length === 0
            ? 'Todavía no guardaste ofertas. En "Resultados" tocá "Guardar" en las que te interesen.'
            : 'No hay postulaciones en este filtro.'}
        />
      )}

      <div style={{ display: 'grid', gap: 10 }}>
        {visible.map((offer) => (
          <SavedOfferCard
            key={offer.id}
            offer={offer}
            busy={busyId === offer.id}
            onPatch={(patch) => onPatch(offer, patch)}
            onRemove={() => onRemove(offer)}
            onAnalyze={() => onAnalyze(offer)}
          />
        ))}
      </div>
    </div>
  );
}

// ── Descartadas ───────────────────────────────────────────────────────────────

// Por qué la sacó / movió el sistema (job_offers.auto_reason)
const AUTO_REASON_TEXT = {
  vencida: 'La sacó el sistema: el aviso venció o el link ya no existe.',
  empresa_excluida: 'La sacó el sistema: la empresa está en «Empresas excluidas».',
  ya_postulado: 'Movida por el sistema: llegó un mail que confirma esta postulación.',
  rechazado: 'Movida por el sistema: llegó un mail de rechazo de esta postulación.',
  otra_zona: 'La sacó el sistema: al verificar el aviso, el puesto es de otra zona (fuera de Neuquén y Río Negro).',
  verificada_df: 'La sacó el sistema: al verificar el aviso completo la nota bajó a D o F (el motivo copiado del aviso está arriba).',
};

function DismissedTab({ offers, busyId, onRestore }) {
  return (
    <div className="flex flex-col gap-4">
      <span style={{ fontSize: '0.84rem', color: 'var(--text-muted)', lineHeight: 1.5 }}>
        Las que descartaste o quitaste vos, y las que el sistema sacó solo (por ejemplo, aviso vencido).
        No vuelven a aparecer en las búsquedas; con «Restaurar» vuelven a Resultados (o a Mis
        postulaciones si ya tenían un estado de postulación).
      </span>
      {offers.length === 0 && <EmptyState text="No descartaste ninguna oferta." />}
      <div style={{ display: 'grid', gap: 10 }}>
        {offers.map((offer) => (
          <OfferCard key={offer.id} offer={offer} compact>
            {AUTO_REASON_TEXT[offer.auto_reason] && (
              <span style={{ width: '100%', fontSize: '0.8rem', color: 'var(--amber-text)' }}>
                🤖 {AUTO_REASON_TEXT[offer.auto_reason]}
              </span>
            )}
            <ActionLinkButtons offer={offer} />
            <SmallButton variant="primary" onClick={() => onRestore(offer)} disabled={busyId === offer.id}>
              Restaurar {restoreTarget(offer) === 'saved' ? 'a Mis postulaciones' : 'a Resultados'}
            </SmallButton>
          </OfferCard>
        ))}
      </div>
    </div>
  );
}

function SavedOfferCard({ offer, busy, onPatch, onRemove, onAnalyze }) {
  const [notes, setNotes] = useState(offer.notes || '');
  useEffect(() => { setNotes(offer.notes || ''); }, [offer.notes]);
  const days = daysSinceContact(offer);
  const closed = ['rechazado', 'cerrado'].includes(offer.application_status);

  return (
    <OfferCard offer={offer} compact>
      <div style={{ display: 'grid', gap: 10, width: '100%' }}>
        {/* Estado + fechas */}
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          <label style={{ display: 'inline-flex', alignItems: 'center', gap: 8, fontSize: '0.82rem', color: 'var(--text-secondary)' }}>
            Estado
            <select
              value={offer.application_status || 'pendiente'}
              disabled={busy}
              onChange={(e) => onPatch({ application_status: e.target.value })}
              style={{
                padding: '5px 8px', borderRadius: 7, fontSize: '0.84rem', fontWeight: 600,
                background: 'var(--surface-input)', color: 'var(--text-primary)', border: '1px solid var(--border)',
              }}
            >
              {APPLICATION_STATUS.map((s) => <option key={s.id} value={s.id}>{s.label}</option>)}
            </select>
          </label>
          {offer.applied_at && (
            <span style={{ fontSize: '0.8rem', color: 'var(--text-muted)' }}>{offer.applied_before ? 'Postulado antes del' : 'Postulado:'} {fmtDate(offer.applied_at)}</span>
          )}
          {offer.last_contact_at && (
            <span style={{ fontSize: '0.8rem', color: 'var(--text-muted)' }}>Último seguimiento: {fmtDate(offer.last_contact_at)}</span>
          )}
        </div>

        {/* Aviso de seguimiento */}
        {offer.follow_up_due && !closed && (
          <div
            role="status"
            style={{
              display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap', padding: '9px 12px', borderRadius: 9,
              background: 'var(--amber-bg)', color: 'var(--amber-text)', fontSize: '0.85rem',
            }}
          >
            <span style={{ flex: 1, minWidth: 200 }}>
              <strong>Pasaron {days} días sin respuesta</strong> — mandá un mensaje o email de seguimiento.
            </span>
            <SmallButton onClick={() => onPatch({ follow_up_done: true })} disabled={busy}>
              Ya hice seguimiento
            </SmallButton>
            <SmallButton onClick={() => onPatch({ application_status: 'cerrado' })} disabled={busy}>
              Cerrar
            </SmallButton>
          </div>
        )}

        {/* Notas */}
        <textarea
          value={notes}
          onChange={(e) => setNotes(e.target.value)}
          onBlur={() => { if (notes !== (offer.notes || '')) onPatch({ notes }); }}
          placeholder="Notas (con quién hablaste, qué te dijeron, etc.) — se guardan solas"
          rows={2}
          aria-label={`Notas de ${offer.title}`}
          style={{
            width: '100%', resize: 'vertical', padding: '8px 10px', borderRadius: 8, fontSize: '0.85rem',
            fontFamily: 'inherit', background: 'var(--surface-input)', color: 'var(--text-primary)', border: '1px solid var(--border-faint)',
          }}
        />

        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
          <ActionLinkButtons offer={offer} />
          {canUseAssistant(offer) && (
            <SmallButton onClick={onAnalyze} disabled={busy}>
              {offer.career_session_id ? 'Abrir en Asistente' : 'Analizar en Asistente'}
            </SmallButton>
          )}
          <ReevaluateButton offer={offer} />
          <SmallButton variant="danger" onClick={onRemove} disabled={busy}>
            Quitar
          </SmallButton>
        </div>
      </div>
    </OfferCard>
  );
}

// ── Piezas comunes ────────────────────────────────────────────────────────────

// Nota A/B de la IA que todavía no se comprobó buscando el aviso puntual
// (job_offers.verified_at). «Buscar» verifica solo las A/B nuevas; el resto se
// verifica con «Volver a evaluar» → Aplicar.
const VERIFY_NOTE_TEXT = {
  tope: 'en esa búsqueda había más A/B nuevas que las que se verifican por vez',
  limite_gemini: 'se llegó al límite de uso de Gemini',
  no_encontrado: 'Google no encontró el aviso puntual',
  error: 'falló la verificación',
};
const isUnverified = (offer) =>
  !isGmailOnly(offer) && ['A', 'B'].includes(offer.score) && !offer.verified_at;
const unverifiedHint = (offer) => {
  const why = VERIFY_NOTE_TEXT[offer.verify_note];
  return `La nota salió del resumen corto de Google, sin leer el aviso completo${why ? ` (${why})` : ''}. ` +
    'Tocá «🔄 Volver a evaluar» para verificarla.';
};

function OfferCard({ offer, isNew = false, compact = false, children }) {
  const gmailOnly = isGmailOnly(offer);
  const score = gmailOnly
    ? { bg: 'var(--surface-subtle)', color: 'var(--text-secondary)' }
    : SCORE_STYLE[offer.score] || SCORE_STYLE.C;
  const meets = splitLines(offer.meets);
  const gaps = splitLines(offer.gaps);
  // La fecha es la que muestra el portal: en los sitios que copian avisos de
  // otros (Jobeka, Jooble…) es cuándo lo copiaron, no cuándo se publicó.
  const postedText = offer.posted_text
    ? `fecha del portal: ${offer.posted_text}`
    : '';
  const meta = [offer.location, offer.source, postedText].filter(Boolean).join(' · ');
  const fromInternet = offer.origin !== 'gmail';
  const fromGmail = offer.origin === 'gmail' || offer.origin === 'both';
  const hits = offer.keyword_hits || [];

  return (
    <article
      className="card"
      style={{ display: 'grid', gridTemplateColumns: '44px 1fr', gap: 14, alignItems: 'start', padding: '14px 16px' }}
    >
      <span
        aria-label={gmailOnly ? `Sin nota de IA: ${hits.length} coincidencias con tu perfil` : `Nota ${offer.score || '—'}`}
        title={gmailOnly ? 'Sin evaluar por IA: el número es cuántas palabras clave de tu perfil coinciden' : undefined}
        style={{
          width: 44, height: 44, borderRadius: 10, display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
          fontSize: gmailOnly ? '1.05rem' : '1.35rem', fontWeight: 800, background: score.bg, color: score.color,
          fontFamily: "'Barlow Condensed', sans-serif", border: gmailOnly ? '1px dashed var(--border)' : 'none',
        }}
      >
        {gmailOnly ? `✉${hits.length}` : offer.score || '—'}
      </span>

      <div style={{ display: 'grid', gap: 8, minWidth: 0 }}>
        <div style={{ display: 'grid', gap: 2 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <h3 style={{ margin: 0, fontSize: '1rem', fontWeight: 700, color: 'var(--text-primary)' }}>{offer.title}</h3>
            {isNew && <Tag bg="var(--accent-subtle)" color="var(--accent)">Nueva</Tag>}
            {offer.old_posting && (
              <span title={`Según el portal se publicó el ${offer.posted_date ? fmtDate(`${offer.posted_date}T12:00:00`) : offer.posted_text}: más de 6 meses. Puede estar cerrado aunque el link ande.`} style={{ display: 'inline-flex' }}>
                <Tag bg="var(--red-bg)" color="var(--red-text)">Aviso viejo</Tag>
              </span>
            )}
            {isUnverified(offer) && (
              <span title={unverifiedHint(offer)} style={{ display: 'inline-flex' }}>
                <Tag bg="var(--amber-bg)" color="var(--amber-text)">Nota sin verificar</Tag>
              </span>
            )}
            {fromInternet && <Tag bg="var(--blue-subtle)" color="var(--blue)">🌐 Internet</Tag>}
            {fromGmail && <Tag bg="var(--surface-subtle)" color="var(--text-secondary)">✉️ {gmailSealText(offer)}</Tag>}
            {gmailOnly && <Tag bg="var(--amber-bg)" color="var(--amber-text)">Sin evaluar por IA</Tag>}
            {compact && offer.application_status && (
              <Tag bg="var(--surface-subtle)" color="var(--text-secondary)">
                {APPLICATION_STATUS_LABEL[offer.application_status]}
              </Tag>
            )}
          </div>
          <span style={{ fontSize: '0.9rem', fontWeight: 600, color: 'var(--text-secondary)' }}>{offer.company}</span>
          {meta && <span style={{ fontSize: '0.8rem', color: 'var(--text-muted)' }}>📍 {meta}</span>}
        </div>

        {gmailOnly && !compact && (
          <span style={{ fontSize: '0.82rem', color: 'var(--text-secondary)' }}>
            🔑 {hits.length > 0 ? `Coincide con tu perfil: ${hits.join(', ')}` : 'Ninguna palabra clave de tu perfil en el puesto'}
          </span>
        )}

        {!compact && (meets.length > 0 || gaps.length > 0) && (
          <div style={{ display: 'grid', gap: 3, fontSize: '0.85rem', lineHeight: 1.45 }}>
            {meets.map((m, i) => (
              <span key={`m${i}`} style={{ color: 'var(--text-primary)' }}>✅ {m}</span>
            ))}
            {gaps.map((g, i) => (
              g.startsWith(CONFIRM_PREFIX) ? (
                <span
                  key={`g${i}`}
                  title="El aviso lo pide y tu perfil no lo menciona: fijate si lo tenés"
                  style={{ color: 'var(--text-muted)' }}
                >
                  ❓ {g.slice(CONFIRM_PREFIX.length)} <em style={{ fontSize: '0.78rem' }}>(a confirmar)</em>
                </span>
              ) : (
                <span key={`g${i}`} style={{ color: 'var(--text-secondary)' }}>❌ {g}</span>
              )
            ))}
          </div>
        )}

        {offer.application_mail_at && offer.application_status !== 'postulado' && (
          <div style={{ fontSize: '0.82rem', color: 'var(--amber-text)' }}>
            📬 Ya te postulaste a un puesto con este título el {fmtDate(offer.application_mail_at)}
            {' '}(según el mail de la empresa; puede ser otro aviso con el mismo nombre).
          </div>
        )}

        {(offer.reason || offer.cv_recommended) && (
          <div style={{ display: 'grid', gap: 2, fontSize: '0.82rem', color: 'var(--text-secondary)' }}>
            {offer.reason && <span>📌 {offer.reason}</span>}
            {offer.cv_recommended && (
              <span>
                📋 CV sugerido:{' '}
                {offer.cv_file_id ? (
                  <button
                    type="button"
                    onClick={() => downloadCv(offer.cv_file_id, offer.cv_recommended).catch(() => {
                      window.alert('No se pudo descargar el CV. Fijate que siga subido en Configuración → Conexión y CVs.');
                    })}
                    title="Descargar este CV"
                    style={{ background: 'none', border: 'none', padding: 0, cursor: 'pointer', color: 'var(--accent)', fontWeight: 700, textDecoration: 'underline', fontSize: 'inherit' }}
                  >
                    {offer.cv_recommended} ⬇
                  </button>
                ) : (
                  <strong>{offer.cv_recommended}</strong>
                )}
              </span>
            )}
          </div>
        )}

        {compact && offer.aviso_summary && (
          <span style={{ fontSize: '0.8rem', color: 'var(--text-muted)' }}>{offer.aviso_summary}</span>
        )}

        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
          {children}
        </div>
      </div>
    </article>
  );
}

/** "Ver aviso" (+ aviso si el link no se pudo confirmar) o "Buscar en Google" si no hay link.
 *  Las de Gmail: el link vino del propio portal (no hace falta confirmarlo) y se
 *  agrega "Ver mail". No se ofrece "Buscar en Google" con datos sacados de un mail. */
// «Volver a evaluar»: busca de nuevo el aviso en Google y propone nota y
// requisitos nuevos; no cambia nada hasta que se toca «Aplicar».
function ReevaluateButton({ offer }) {
  const queryClient = useQueryClient();
  const [state, setState] = useState('idle'); // idle | loading | proposal | applying
  const [proposal, setProposal] = useState(null);
  const [message, setMessage] = useState('');
  const [showPaste, setShowPaste] = useState(false);
  const [pasted, setPasted] = useState('');
  if (!canUseAssistant(offer)) return null; // lo que vino solo de Gmail no va a la IA

  async function run(text = '') {
    setState('loading'); setMessage('');
    try {
      setProposal(await reevaluateJobOffer(offer.id, text));
      setState('proposal');
      setShowPaste(false);
    } catch (err) {
      setMessage(err.message); setState('idle');
    }
  }
  async function apply() {
    setState('applying');
    try {
      await applyJobOfferReevaluation(offer.id);
      await queryClient.invalidateQueries({ queryKey: ['jobOffers'] });
      setProposal(null); setState('idle'); setMessage('Listo: se aplicó la nueva evaluación.');
    } catch (err) {
      setMessage(err.message); setState('proposal');
    }
  }

  const before = proposal?.before || {};
  const after = proposal?.after || {};
  const newGaps = splitLines(after.gaps);
  return (
    <>
      <SmallButton onClick={() => run()} disabled={state === 'loading' || state === 'applying'}>
        {state === 'loading' ? 'Evaluando… (~30 s)' : '🔄 Volver a evaluar'}
      </SmallButton>
      <SmallButton onClick={() => setShowPaste((v) => !v)} disabled={state === 'loading' || state === 'applying'}>
        📋 Pegar texto del aviso
      </SmallButton>
      {message && <span style={{ width: '100%', fontSize: '0.8rem', color: 'var(--text-secondary)' }}>{message}</span>}
      {showPaste && (
        <div style={{ width: '100%', display: 'grid', gap: 6 }}>
          <textarea
            value={pasted}
            onChange={(e) => setPasted(e.target.value)}
            rows={6}
            placeholder="Copiá el texto del aviso desde la página del portal o de la empresa (tareas y requisitos) y pegalo acá. No pegues mails."
            style={{ width: '100%', borderRadius: 8, border: '1px solid var(--border)', background: 'var(--surface-input)', color: 'var(--text-primary)', padding: 8, fontSize: '0.84rem' }}
          />
          <div style={{ display: 'flex', gap: 6 }}>
            <SmallButton variant="primary" onClick={() => run(pasted)} disabled={state === 'loading' || pasted.trim().length < 80}>
              Evaluar este texto
            </SmallButton>
            <SmallButton onClick={() => setShowPaste(false)}>Cerrar</SmallButton>
          </div>
        </div>
      )}
      {proposal && (state === 'proposal' || state === 'applying') && (
        <div style={{ width: '100%', display: 'grid', gap: 6, padding: '10px 12px', borderRadius: 8, border: '1px solid var(--border)', background: 'var(--surface-subtle)', fontSize: '0.84rem' }}>
          <strong>
            Nueva evaluación: nota {before.score || '—'} → {after.score || '—'}
            {before.score === after.score ? ' (igual)' : ''}
          </strong>
          {after.title && after.title !== before.title && (
            <span>Título del aviso: «{after.title}» (antes: «{before.title}»)</span>
          )}
          {after.reason && <span>📌 {after.reason}</span>}
          {newGaps.length > 0 && (
            <div style={{ display: 'grid', gap: 2 }}>
              {newGaps.map((g, i) => (
                <span key={i}>{g.startsWith(CONFIRM_PREFIX) ? `❓ ${g.slice(CONFIRM_PREFIX.length)}` : `❌ ${g}`}</span>
              ))}
            </div>
          )}
          {after.aviso_summary && <span style={{ color: 'var(--text-muted)' }}>Lo que pide el aviso: {after.aviso_summary}</span>}
          {proposal.pasted ? (
            <span style={{ color: 'var(--text-muted)' }}>Fuente: el texto que pegaste.</span>
          ) : proposal.sources?.length > 0 && (
            <span style={{ color: 'var(--text-muted)', overflowWrap: 'anywhere' }}>
              Fuentes que usó Google:{' '}
              {proposal.sources.map((u, i) => (
                <span key={u}>{i > 0 && ' · '}<a href={u} target="_blank" rel="noopener noreferrer">{(() => { try { return new URL(u).hostname.replace(/^www\./, ''); } catch { return u; } })()}</a></span>
              ))}
            </span>
          )}
          {after.out_of_zone && (
            <span style={{ color: 'var(--amber-text)' }}>📍 Según el aviso, el puesto es de otra zona.</span>
          )}
          {(['D', 'F'].includes(after.score) || after.out_of_zone) && offer.status === 'result'
            && (offer.application_status || 'pendiente') === 'pendiente' && (
            <span style={{ color: 'var(--amber-text)' }}>
              Si aplicás, pasa a Descartadas con este motivo (se puede restaurar).
            </span>
          )}
          {(['D', 'F'].includes(after.score) || after.out_of_zone)
            && (offer.application_status || 'pendiente') !== 'pendiente' && (
            <span style={{ color: 'var(--text-muted)' }}>
              Ya te postulaste: la nota se guarda como dato, pero la oferta no sale de Mis postulaciones.
            </span>
          )}
          <div style={{ display: 'flex', gap: 6 }}>
            <SmallButton variant="primary" onClick={apply} disabled={state === 'applying'}>
              {state === 'applying' ? 'Aplicando…' : 'Aplicar'}
            </SmallButton>
            <SmallButton onClick={() => { setProposal(null); setState('idle'); }} disabled={state === 'applying'}>
              Dejar como está
            </SmallButton>
          </div>
        </div>
      )}
    </>
  );
}

function ActionLinkButtons({ offer }) {
  const viewMail = offer.gmail_url
    ? <LinkButton href={offer.gmail_url} title="Abrir el mail original en Gmail">Ver mail</LinkButton>
    : null;
  if (isGmailOnly(offer)) {
    return (
      <>
        {offer.url && <LinkButton href={offer.url} title="Link del aviso tal como vino en el mail">Ver aviso</LinkButton>}
        {viewMail}
      </>
    );
  }
  const confirmed = offer.url && (offer.link_status
    ? offer.link_status === 'confirmado'
    : offer.url_verified);
  if (confirmed) {
    return (
      <>
        <LinkButton href={offer.url} title={offer.link_note || 'Link confirmado'}>Ver aviso</LinkButton>
        {viewMail}
      </>
    );
  }
  // Sin link confirmado: primero el link que vino en el mail (lo mandó el propio
  // portal), si hay; después Google; el link dudoso de internet queda como opción secundaria.
  const expired = offer.link_status === 'vencido';
  const warning = expired ? '⚠ aviso vencido' : '⚠ link sin confirmar';
  const why = offer.link_note
    || 'No se pudo confirmar que el link lleve al aviso: puede estar vencido o mal copiado.';
  return (
    <>
      {offer.mail_link && (
        <LinkButton href={offer.mail_link} title="Link del aviso tal como vino en el mail del portal">
          Ver aviso (del mail)
        </LinkButton>
      )}
      <LinkButton href={googleSearchUrl(offer)} title="Busca el aviso en Google con el puesto, la empresa y el lugar">
        Buscar en Google
      </LinkButton>
      {offer.url && (
        <LinkButton href={offer.url} secondary title={why}>Ver aviso</LinkButton>
      )}
      {viewMail}
      <span title={why} style={{ fontSize: '0.74rem', color: 'var(--amber-text)', fontWeight: 600 }}>
        {warning}
      </span>
    </>
  );
}

function LinkButton({ href, title, secondary = false, children }) {
  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      title={title}
      style={{
        display: 'inline-flex', alignItems: 'center', gap: 5, fontSize: '0.8rem',
        fontWeight: secondary ? 500 : 600,
        padding: '5px 10px', borderRadius: 7, textDecoration: 'none',
        background: secondary ? 'transparent' : 'var(--surface-raised)',
        color: secondary ? 'var(--text-secondary)' : 'var(--text-primary)',
        border: secondary ? '1px dashed var(--border)' : '1px solid var(--border)',
      }}
    >
      {children} <ExternalIcon />
    </a>
  );
}

function SmallButton({ variant = 'neutral', disabled, onClick, children }) {
  const styles = {
    neutral: { background: 'var(--surface-raised)', color: 'var(--text-primary)', border: '1px solid var(--border)' },
    primary: { background: 'var(--accent)', color: 'var(--accent-text)', border: '1px solid var(--accent)' },
    danger:  { background: 'transparent', color: 'var(--red-text)', border: '1px solid var(--border)' },
  };
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      style={{
        ...styles[variant], fontSize: '0.8rem', fontWeight: 600, padding: '5px 11px', borderRadius: 7,
        cursor: disabled ? 'wait' : 'pointer', opacity: disabled ? 0.55 : 1,
      }}
    >
      {children}
    </button>
  );
}

function FilterChip({ label, count, active, alert = false, onClick }) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={active}
      style={{
        display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: '0.8rem', fontWeight: 600,
        padding: '5px 12px', borderRadius: 99, cursor: 'pointer', transition: 'all 0.15s',
        background: active ? 'var(--accent)' : 'var(--surface-subtle)',
        color: active ? 'var(--accent-text)' : 'var(--text-secondary)',
        border: active ? '1px solid var(--accent)' : '1px solid var(--border-faint)',
      }}
    >
      {label}
      <span style={{ fontVariantNumeric: 'tabular-nums', color: alert && count > 0 && !active ? 'var(--red-text)' : 'inherit' }}>
        {count}
      </span>
    </button>
  );
}

function Tag({ bg, color, children }) {
  return (
    <span
      style={{
        fontSize: '0.68rem', fontWeight: 700, padding: '2px 7px', borderRadius: 5, background: bg, color,
        textTransform: 'uppercase', letterSpacing: '0.05em', fontFamily: "'Barlow Condensed', sans-serif",
      }}
    >
      {children}
    </span>
  );
}

function EmptyState({ text }) {
  return (
    <div className="card" style={{ color: 'var(--text-muted)', fontSize: '0.9rem', padding: '28px 18px', textAlign: 'center' }}>
      {text}
    </div>
  );
}

