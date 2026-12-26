import { useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { API_BASE, apiFetch, derivationAction, updateJobOffer } from '../lib/api';
import { useContacts, useEmailJobs, useJobOffers, useMetrics } from '../lib/queries';
import { APPLICATION_STATUS_LABEL, daysSinceContact } from '../lib/jobOffers';
import { formatEstimatedSend } from '../lib/utils';

// ── Iconos inline (sin dependencias externas) ──────────────────────────────────
const IconSend    = () => <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round"><line x1="22" y1="2" x2="11" y2="13"/><polygon points="22 2 15 22 11 13 2 9 22 2"/></svg>;
const IconCheck   = () => <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round"><polyline points="20 6 9 17 4 12"/></svg>;
const IconX       = () => <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>;
const IconReply   = () => <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round"><polyline points="9 17 4 12 9 7"/><path d="M20 18v-2a4 4 0 0 0-4-4H4"/></svg>;
const IconClock   = () => <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg>;
const IconWarning = () => <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round"><path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>;
const IconGmail   = () => <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round"><path d="M4 4h16c1.1 0 2 .9 2 2v12c0 1.1-.9 2-2 2H4c-1.1 0-2-.9-2-2V6c0-1.1.9-2 2-2z"/><polyline points="22,6 12,13 2,6"/></svg>;

// ── Clasificación de motivos de rebote ────────────────────────────────────────
const BOUNCE_REASON_LABEL = {
  usuario_inexistente: 'Usuario inexistente',
  casilla_llena:       'Casilla llena',
  dominio_invalido:    'Dominio inválido',
  casilla_desactivada: 'Casilla desactivada',
  rechazado_politica:  'Rechazado por spam',
  persona_no_trabaja:  'Persona no trabaja',
  rebote_temporario:   'Rebote temporario',
  direccion_invalida:  'Dirección inválida',
  tamano_excedido:     'Tamaño excedido',
  rebote_email:        'Permanente',
};

function bounceLabel(contact) {
  return BOUNCE_REASON_LABEL[contact.bounce_reason] || 'Permanente';
}

// ── Helpers ────────────────────────────────────────────────────────────────────
function fmtDate(iso) {
  if (!iso) return '—';
  return new Date(iso).toLocaleDateString('es-AR', { day: '2-digit', month: '2-digit' });
}

function fmtDateTime(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  return d.toLocaleDateString('es-AR', { day: '2-digit', month: '2-digit' }) + ' ' +
    d.toLocaleTimeString('es-AR', {
      hour: '2-digit', minute: '2-digit', hour12: false, timeZone: 'America/Argentina/Buenos_Aires',
    }) + ' hs';
}

// ── Componente principal ───────────────────────────────────────────────────────
export function HoyView({ summary, contacts, emailJobs, onRefresh }) {
  const [processing, setProcessing] = useState(new Set());
  const [viewMode, setViewMode] = useState('total'); // 'total' | 'hoy'

  const todayStr = useMemo(() => new Date().toISOString().split('T')[0], []);

  const activeJobs = useMemo(() => {
    if (viewMode === 'total') return emailJobs;
    // Jobs que salen hoy (por hora estimada, en hora argentina) + los que ya salieron hoy.
    const artDay = (iso) => (iso ? new Date(iso).toLocaleDateString('en-CA', { timeZone: 'America/Argentina/Buenos_Aires' }) : '');
    const todayArt = artDay(new Date().toISOString());
    return emailJobs.filter(j => artDay(j.estimated_at || j.sent_at || j.scheduled_at) === todayArt);
  }, [emailJobs, viewMode, todayStr]);

  const activeContacts = useMemo(() => {
    if (viewMode === 'total') return contacts;
    return contacts.map(c => ({
      ...c,
      bounced_at: c.bounced_at?.startsWith(todayStr) ? c.bounced_at : null,
      replied_at: c.replied_at?.startsWith(todayStr) ? c.replied_at : null,
    }));
  }, [contacts, viewMode, todayStr]);

  // Números del backend (calcular_metricas): los mismos que Estadísticas y el menú.
  const metricsQuery = useMetrics();
  const metricsData = metricsQuery.data;
  // Mientras llega la primera respuesta hay datos provisorios en 0: no mostrarlos como reales.
  const metricsLoading = metricsQuery.isPlaceholderData;
  // Las listas de abajo salen de los contactos y la cola (misma caché que AppShell).
  const contactsLoading = useContacts().isPlaceholderData;
  const jobsLoading = useEmailJobs().isPlaceholderData;
  const listsLoading = metricsLoading || contactsLoading || jobsLoading;
  const stats = useMemo(() => {
    const m = metricsData?.[viewMode] || {};
    return {
      total: m.enviados ?? 0,
      delivered: m.entregados ?? 0,
      bounced: m.rebotados ?? 0,
      bouncedContacts: m.contactos_rebotados ?? 0,
      failed: m.fallidos ?? 0,
      pending: m.en_cola ?? 0,
      replied: m.respuestas ?? 0,
      autoreplies: m.autorespuestas ?? 0,
      derivations: m.derivaciones ?? 0,
      deliveryRate: m.tasa_entrega ?? null,
      bounceRate: m.tasa_rebote ?? null,
      replyRate: m.tasa_respuesta ?? null,
    };
  }, [metricsData, viewMode]);

  const recentBounced = useMemo(() =>
    activeContacts
      .filter(c => c.bounced_at)
      .sort((a, b) => new Date(b.bounced_at) - new Date(a.bounced_at))
      .slice(0, 50),
    [activeContacts]
  );

  // Solo respuestas SIN revisar: el botón "Visto" las saca de la lista
  const recentReplied = useMemo(() =>
    activeContacts
      .filter(c => c.replied_at && !c.reply_seen_at && c.reply_kind !== 'auto' && c.reply_kind !== 'derivacion')
      .sort((a, b) => new Date(b.replied_at) - new Date(a.replied_at))
      .slice(0, 50),
    [activeContacts]
  );

  const upcomingJobs = useMemo(() =>
    activeJobs
      .filter(j => j.status === 'pending')
      .sort((a, b) => new Date(a.estimated_at || a.scheduled_at) - new Date(b.estimated_at || b.scheduled_at))
      .slice(0, 50),
    [activeJobs]
  );

  // Índice contact_id → thread_id del job que efectivamente tiene la respuesta.
  // Ojo: no alcanza con "el último enviado" — la cola circular manda un
  // seguimiento nuevo aunque ya haya respuesta, así que hay que filtrar por
  // replied_at (jobs ordenados por scheduled_at asc → el último con
  // replied_at es la respuesta más reciente).
  const threadByContact = useMemo(() => {
    const map = {};
    for (const j of emailJobs) {
      if (j.thread_id && j.replied_at) {
        map[j.contact_id] = j.thread_id;
      }
    }
    return map;
  }, [emailJobs]);

  function isProcessing(key) { return processing.has(key); }
  function startProcessing(key) { setProcessing(prev => new Set(prev).add(key)); }
  function stopProcessing(key)  { setProcessing(prev => { const s = new Set(prev); s.delete(key); return s; }); }

  async function handleSacar(contact) {
    const key = `sacar-${contact.id}`;
    if (isProcessing(key)) return;
    startProcessing(key);
    try {
      // Cancelar todos los jobs pendientes de este contacto
      const pendingJobs = emailJobs.filter(j => j.contact_id === contact.id && j.status === 'pending');
      await Promise.all(pendingJobs.map(j =>
        apiFetch(`${API_BASE}/email-jobs/${j.id}`, { method: 'DELETE' })
      ));
      // Marcar contacto como "sacar" (queda en DB como registro histórico)
      await apiFetch(`${API_BASE}/contacts/${contact.id}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ status: 'sacar', next_action: 'revisar_manual' }),
      });
      await onRefresh?.('contacts');
      await onRefresh?.('jobs');
    } catch (e) {
      console.error('[sacar]', e);
    } finally {
      stopProcessing(key);
    }
  }

  async function handleCancelJob(jobId) {
    const key = `job-${jobId}`;
    if (isProcessing(key)) return;
    startProcessing(key);
    try {
      const res = await apiFetch(`${API_BASE}/email-jobs/${jobId}`, { method: 'DELETE' });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        window.alert(err.detail || 'No se pudo cancelar el envío.');
      }
      await onRefresh?.('jobs');
      await onRefresh?.('contacts');
    } catch (e) {
      console.error('[cancel-job]', e);
    } finally {
      stopProcessing(key);
    }
  }

  async function handleReplySeen(contact) {
    const key = `visto-${contact.id}`;
    if (isProcessing(key)) return;
    startProcessing(key);
    try {
      await apiFetch(`${API_BASE}/contacts/${contact.id}/reply-seen`, { method: 'POST' });
      await onRefresh?.('contacts');
    } catch (e) {
      console.error('[reply-seen]', e);
    } finally {
      stopProcessing(key);
    }
  }

  return (
    <section className="page">

      {/* ── Toggle Hoy / Total ── */}
      <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginBottom: 4 }}>
        <button
          type="button"
          onClick={() => setViewMode('hoy')}
          style={{
            fontSize: '0.8rem', fontWeight: 600, padding: '5px 14px', borderRadius: 99, cursor: 'pointer', transition: 'all 0.15s',
            background: viewMode === 'hoy' ? 'var(--accent)' : 'var(--surface-subtle)',
            color: viewMode === 'hoy' ? '#fff' : 'var(--text-secondary)',
            border: viewMode === 'hoy' ? '1px solid var(--accent)' : '1px solid var(--border-faint)',
          }}
        >
          Solo hoy
        </button>
        <button
          type="button"
          onClick={() => setViewMode('total')}
          style={{
            fontSize: '0.8rem', fontWeight: 600, padding: '5px 14px', borderRadius: 99, cursor: 'pointer', transition: 'all 0.15s',
            background: viewMode === 'total' ? 'var(--accent)' : 'var(--surface-subtle)',
            color: viewMode === 'total' ? '#fff' : 'var(--text-secondary)',
            border: viewMode === 'total' ? '1px solid var(--accent)' : '1px solid var(--border-faint)',
          }}
        >
          Total histórico
        </button>
        {viewMode === 'hoy' && (
          <span style={{ fontSize: '0.75rem', color: 'var(--text-muted)', marginLeft: 4 }}>
            {new Date().toLocaleDateString('es-AR', { weekday: 'long', day: '2-digit', month: 'long' })}
          </span>
        )}
      </div>

      {/* ── Postulaciones para hacer seguimiento (pestaña Búsquedas) ── */}
      <JobFollowUps />

      {/* ── Empresas que nos mandaron a un portal o a otra casilla ── */}
      <DerivationTasks contacts={contacts} onRefresh={onRefresh} />

      {/* ── KPIs ── */}
      <div className="hoy-kpi-grid" style={{ display: 'grid', gridTemplateColumns: 'repeat(5, 1fr)', gap: 8 }}>
        <KpiCard
          icon={<IconSend />}
          label="Enviados"
          loading={metricsLoading}
          value={stats.total}
          sub={stats.failed > 0
            ? `${stats.failed} no ${stats.failed === 1 ? 'salió' : 'salieron'} (error)`
            : viewMode === 'hoy' ? 'enviados hoy' : 'Total histórico'}
          subColor={stats.failed > 0 ? 'red' : undefined}
          iconBg="var(--blue-subtle)"
          iconColor="var(--blue)"
        />
        <KpiCard
          icon={<IconCheck />}
          label="Entregados"
          loading={metricsLoading}
          value={stats.delivered}
          sub={stats.deliveryRate !== null ? `${stats.deliveryRate}% del total` : '—'}
          subColor={stats.deliveryRate >= 80 ? 'green' : stats.deliveryRate >= 60 ? 'amber' : 'red'}
          iconBg="var(--green-bg)"
          iconColor="var(--green-text)"
        />
        <KpiCard
          icon={<IconX />}
          label="Rebotes"
          loading={metricsLoading}
          value={stats.bounced}
          sub={stats.bounceRate !== null ? `mails rebotados · ${stats.bounceRate}% de los enviados` : 'mails rebotados'}
          subColor={stats.bounceRate > 15 ? 'red' : stats.bounceRate > 5 ? 'amber' : 'green'}
          iconBg="var(--red-bg)"
          iconColor="var(--red-text)"
          highlight={stats.bounceRate > 15}
        />
        <KpiCard
          icon={<IconReply />}
          label="Respuestas"
          loading={metricsLoading}
          value={stats.replied}
          sub={[
            stats.replyRate !== null ? `${stats.replyRate}% de los contactados` : null,
            stats.autoreplies ? `${stats.autoreplies} automáticas aparte` : null,
            stats.derivations ? `${stats.derivations} derivaciones aparte` : null,
          ].filter(Boolean).join(' · ') || '—'}
          subColor={stats.replyRate > 5 ? 'green' : 'neutral'}
          iconBg="var(--accent-subtle)"
          iconColor="var(--accent)"
        />
        <KpiCard
          icon={<IconClock />}
          label="Programados"
          loading={metricsLoading}
          value={stats.pending}
          sub="mails programados para salir"
          subColor={stats.pending > 0 ? 'amber' : 'neutral'}
          iconBg="var(--amber-bg)"
          iconColor="var(--amber-text)"
        />
      </div>

      {/* ── Barra de composición ── */}
      {!metricsLoading && stats.total > 0 && <DeliveryBar stats={stats} />}

      {/* ── Tres columnas de detalle ── */}
      <div className="hoy-detail-grid" style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 14 }}>

        {/* Columna 1 — Rebotes */}
        <DetailPanel
          title="Casillas que rebotaron"
          loading={listsLoading}
          count={stats.bouncedContacts}
          emptyMsg="Sin rebotes detectados. Presioná Sincronizar Gmail en Configuración para verificar."
          countColor="var(--red-text)"
          countBg="var(--red-bg)"
        >
          {recentBounced.map(c => (
            <ContactRow
              key={c.id}
              icon={<IconX />}
              iconColor="var(--red-text)"
              iconBg="var(--red-bg)"
              name={c.name || 'Sin nombre'}
              company={c.company || '—'}
              detail={c.email}
              date={fmtDate(c.bounced_at)}
              badge={bounceLabel(c)}
              badgeBg="var(--red-bg)"
              badgeColor="var(--red-text)"
            >
              <ActionButton
                label="Sacar de cola"
                loading={isProcessing(`sacar-${c.id}`)}
                variant="danger"
                onClick={() => handleSacar(c)}
                title="Cancela todos los emails pendientes y marca el contacto como descartado. El contacto queda en la base de datos como registro."
              />
            </ContactRow>
          ))}
        </DetailPanel>

        {/* Columna 2 — Cola de envíos */}
        <DetailPanel
          title="Cola de envíos"
          loading={listsLoading}
          count={stats.pending}
          emptyMsg="No hay emails en cola. Los envíos programados aparecerán aquí."
          countColor="var(--amber-text)"
          countBg="var(--amber-bg)"
        >
          {upcomingJobs.map(j => (
            <ContactRow
              key={j.id}
              icon={<IconClock />}
              iconColor="var(--amber-text)"
              iconBg="var(--amber-bg)"
              name={j.contact_name || 'Sin nombre'}
              company={j.contact_company || '—'}
              detail={j.contact_email}
              date={j.estimated_at ? formatEstimatedSend(j.estimated_at) : fmtDateTime(j.scheduled_at)}
              badge={j.template_name || null}
              badgeBg="var(--surface-subtle)"
              badgeColor="var(--text-muted)"
            >
              <ActionButton
                label="Cancelar envío"
                loading={isProcessing(`job-${j.id}`)}
                variant="neutral"
                onClick={() => handleCancelJob(j.id)}
                title="Cancela este email. El contacto pasa a «Revisar manual» y no se vuelve a programar solo (se reactiva con «Volver a cola»)."
              />
            </ContactRow>
          ))}
        </DetailPanel>

        {/* Columna 3 — Respuestas sin revisar */}
        <DetailPanel
          title="Respuestas recibidas"
          loading={listsLoading}
          count={recentReplied.length}
          emptyMsg="Sin respuestas pendientes de revisar. Aparecerán aquí cuando alguien conteste."
          countColor="var(--green-text)"
          countBg="var(--green-bg)"
        >
          {recentReplied.map(c => {
            const threadId = threadByContact[c.id];
            // #all funciona aunque el mail esté archivado (a diferencia de #inbox)
            const gmailUrl = threadId
              ? `https://mail.google.com/mail/u/0/#all/${threadId}`
              : null;
            return (
              <ContactRow
                key={c.id}
                icon={<IconReply />}
                iconColor="var(--green-text)"
                iconBg="var(--green-bg)"
                name={c.name || 'Sin nombre'}
                company={c.company || '—'}
                detail={c.email}
                date={fmtDate(c.replied_at)}
              >
                {gmailUrl && (
                  <a
                    href={gmailUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    style={{
                      display: 'inline-flex',
                      alignItems: 'center',
                      gap: 4,
                      fontSize: '0.72rem',
                      fontWeight: 600,
                      padding: '3px 8px',
                      borderRadius: 5,
                      background: 'var(--green-bg)',
                      color: 'var(--green-text)',
                      border: '1px solid var(--green-text)',
                      textDecoration: 'none',
                      cursor: 'pointer',
                    }}
                  >
                    <IconGmail /> Abrir en Gmail
                  </a>
                )}
                <ActionButton
                  label={isProcessing(`visto-${c.id}`) ? '…' : 'Visto ✓'}
                  loading={isProcessing(`visto-${c.id}`)}
                  variant="neutral"
                  onClick={() => handleReplySeen(c)}
                  title="Marca la respuesta como revisada y la saca de esta lista."
                />
              </ContactRow>
            );
          })}
        </DetailPanel>
      </div>

      {/* ── Alerta bounce rate ── */}
      {stats.bounceRate > 15 && (
        <BounceAlert bounceRate={stats.bounceRate} bounced={stats.bounced} />
      )}

    </section>
  );
}

// ── Sub-componentes ────────────────────────────────────────────────────────────

/** Postulaciones de "Búsquedas" con 7+ días sin respuesta. Solo aparece si hay alguna. */
function JobFollowUps() {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const saved = useJobOffers('saved').data || [];
  const [busyId, setBusyId] = useState(null);
  const due = saved.filter(o => o.follow_up_due);
  if (due.length === 0) return null;

  async function patch(offer, body) {
    setBusyId(offer.id);
    try {
      await updateJobOffer(offer.id, body);
      await qc.invalidateQueries({ queryKey: ['jobOffers'] });
    } catch (e) {
      console.error('[seguimiento]', e);
    } finally {
      setBusyId(null);
    }
  }

  return (
    <DetailPanel
      title="Postulaciones: mandá seguimiento"
      count={due.length}
      emptyMsg=""
      countColor="var(--amber-text)"
      countBg="var(--amber-bg)"
    >
      {due.map(o => (
        <ContactRow
          key={o.id}
          icon={<IconClock />}
          iconColor="var(--amber-text)"
          iconBg="var(--amber-bg)"
          name={o.title}
          company={o.company || '—'}
          detail={`Pasaron ${daysSinceContact(o)} días sin respuesta`}
          date={APPLICATION_STATUS_LABEL[o.application_status] || ''}
        >
          <ActionButton
            label="Ya hice seguimiento"
            loading={busyId === o.id}
            variant="neutral"
            onClick={() => patch(o, { follow_up_done: true })}
            title="Reinicia el contador: te vuelve a avisar en 7 días si no hay respuesta."
          />
          <ActionButton
            label="Cerrar"
            loading={busyId === o.id}
            variant="neutral"
            onClick={() => patch(o, { application_status: 'cerrado' })}
            title="Marca la postulación como cerrada (no te avisa más)."
          />
          <ActionButton
            label="Ver en Búsquedas"
            loading={false}
            variant="neutral"
            onClick={() => navigate('/busquedas')}
            title="Abre la pestaña Búsquedas → Mis postulaciones."
          />
        </ContactRow>
      ))}
    </DetailPanel>
  );
}

/** Empresas que contestaron "postulate en el portal" o "mandá el CV a otra
 *  casilla". No son respuestas reales: son tareas. Solo aparece si hay alguna. */
// Mismo destino = una sola tarea (p. ej. CIAR y Trace Group mandan al mismo portal).
function derivationKey(target) {
  return (target || '').trim().toLowerCase().replace(/^https?:\/\//, '').replace(/^www\./, '').replace(/\/+$/, '');
}

function DerivationTasks({ contacts, onRefresh }) {
  const [busyKey, setBusyKey] = useState(null);
  const [error, setError] = useState('');
  const groups = useMemo(() => {
    const byTarget = new Map();
    contacts
      .filter(c => c.derivation_status === 'pendiente')
      .sort((a, b) => new Date(b.derivation_at || 0) - new Date(a.derivation_at || 0))
      .forEach(c => {
        const k = `${c.derivation_kind}|${derivationKey(c.derivation_target)}`;
        if (!byTarget.has(k)) byTarget.set(k, []);
        byTarget.get(k).push(c);
      });
    return [...byTarget.entries()].map(([key, items]) => ({ key, items, first: items[0] }));
  }, [contacts]);
  if (groups.length === 0) return null;

  async function act(group, action) {
    const { first, items } = group;
    if (action === 'usar_mail' && !window.confirm(
      `Se va a escribir a ${first.derivation_target} en lugar de ${first.email}. `
      + 'El contacto vuelve a la cola desde cero (cuando los envíos estén activos).',
    )) return;
    setBusyKey(`${group.key}-${action}`);
    setError('');
    try {
      for (const c of items) await derivationAction(c.id, action);
      await onRefresh?.('contacts');
      if (action === 'usar_mail') await onRefresh?.('jobs');
    } catch (e) {
      setError(e.message || 'No se pudo guardar.');
    } finally {
      setBusyKey(null);
    }
  }

  return (
    <DetailPanel
      title="Te derivaron: tareas pendientes"
      count={groups.length}
      emptyMsg=""
      countColor="var(--accent)"
      countBg="var(--accent-subtle)"
    >
      {error && <div role="alert" style={{ color: 'var(--red-text)', fontSize: '0.8rem' }}>{error}</div>}
      {groups.map(group => {
        const { first: c, items } = group;
        const isPortal = c.derivation_kind === 'portal';
        const safeUrl = isPortal && /^https?:\/\//i.test(c.derivation_target || '') ? c.derivation_target : null;
        const companies = [...new Set(items.map(x => x.company || x.name || x.email))].join(' / ');
        const busy = (action) => busyKey === `${group.key}-${action}`;
        return (
          <ContactRow
            key={group.key}
            icon={<IconReply />}
            iconColor="var(--accent)"
            iconBg="var(--accent-subtle)"
            name={companies}
            company={isPortal
              ? `Postularse en ${(c.derivation_target || '').replace(/^https?:\/\//i, '')}`
              : `Te pidieron escribir a ${c.derivation_target}`}
            detail={`Respondió ${items.map(x => x.email).join(', ')}`}
            date={fmtDate(c.derivation_at)}
            badge={isPortal ? 'Portal' : 'Otra casilla'}
            badgeBg="var(--accent-subtle)"
            badgeColor="var(--accent)"
          >
            {safeUrl && (
              <a
                href={safeUrl}
                target="_blank"
                rel="noopener noreferrer"
                style={{ display: 'inline-flex', alignItems: 'center', fontSize: '0.72rem', fontWeight: 600, padding: '3px 8px', borderRadius: 5, background: 'var(--accent-subtle)', color: 'var(--accent)', border: '1px solid var(--accent)', textDecoration: 'none' }}
              >
                Abrir portal
              </a>
            )}
            {!isPortal && items.length === 1 && (
              <ActionButton
                label="Usar este mail"
                loading={busy('usar_mail')}
                variant="neutral"
                onClick={() => act(group, 'usar_mail')}
                title="El contacto pasa a esa dirección y vuelve a la cola desde cero."
              />
            )}
            <ActionButton
              label={isPortal ? 'Ya me postulé' : 'Ya le escribí'}
              loading={busy('hecha')}
              variant="neutral"
              onClick={() => act(group, 'hecha')}
              title="Marca la tarea como hecha y la saca de esta lista."
            />
            <ActionButton
              label="Descartar"
              loading={busy('descartada')}
              variant="neutral"
              onClick={() => act(group, 'descartada')}
              title="No te interesa: saca la tarea de la lista."
            />
          </ContactRow>
        );
      })}
    </DetailPanel>
  );
}

function KpiCard({ icon, label, value, sub, subColor = 'neutral', iconBg, iconColor, highlight = false, loading = false }) {
  if (loading) { value = '…'; sub = 'Cargando…'; subColor = 'neutral'; highlight = false; }
  const subColors = { green: 'var(--green-text)', red: 'var(--red-text)', amber: 'var(--amber-text)', neutral: 'var(--text-secondary)' };
  return (
    <article style={{
      borderRadius: 8,
      padding: '10px',
      border: highlight ? '1px solid var(--red-text)' : '1px solid var(--border-faint)',
      background: highlight ? 'var(--red-bg)' : 'var(--surface-raised)',
      display: 'grid',
      gap: 5,
    }}>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
        <span style={{ color: 'var(--text-muted)', fontSize: '0.62rem', fontWeight: 600, textTransform: 'uppercase', letterSpacing: '0.08em', fontFamily: "'Barlow Condensed', sans-serif" }}>
          {label}
        </span>
        <span style={{ display: 'inline-flex', alignItems: 'center', justifyContent: 'center', width: 18, height: 18, borderRadius: 5, background: iconBg, color: iconColor }}>
          {icon}
        </span>
      </div>
      <strong style={{ fontSize: '1.3rem', lineHeight: 1, fontWeight: 700, color: 'var(--text-primary)', letterSpacing: '-0.02em' }}>
        {value ?? '—'}
      </strong>
      {sub && (
        <span style={{ fontSize: '0.62rem', fontWeight: 500, color: subColors[subColor] }}>
          {sub}
        </span>
      )}
    </article>
  );
}

function DeliveryBar({ stats }) {
  const total = stats.total + stats.pending;
  const pDelivered = total > 0 ? (stats.delivered / total) * 100 : 0;
  const pBounced   = total > 0 ? (stats.bounced   / total) * 100 : 0;
  const pPending   = total > 0 ? (stats.pending   / total) * 100 : 0;

  return (
    <div className="card" style={{ padding: '12px 16px' }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
        <span style={{ fontSize: '0.78rem', fontWeight: 600, color: 'var(--text-muted)', textTransform: 'uppercase', letterSpacing: '0.08em', fontFamily: "'Barlow Condensed', sans-serif" }}>
          Composición de envíos
        </span>
        <span style={{ fontSize: '0.8rem', color: 'var(--text-secondary)' }}>
          {stats.total + stats.pending} total
        </span>
      </div>
      <div style={{ display: 'flex', height: 8, borderRadius: 99, overflow: 'hidden', background: 'var(--surface-subtle)', gap: 1 }}>
        {pDelivered > 0 && <div style={{ width: `${pDelivered}%`, background: 'var(--green-text)', borderRadius: pBounced === 0 && pPending === 0 ? 99 : '99px 0 0 99px' }} />}
        {pBounced   > 0 && <div style={{ width: `${pBounced}%`,   background: 'var(--red-text)' }} />}
        {pPending   > 0 && <div style={{ width: `${pPending}%`,   background: 'var(--amber-text)', borderRadius: '0 99px 99px 0' }} />}
      </div>
      <div style={{ display: 'flex', gap: 20, marginTop: 8 }}>
        <LegendItem color="var(--green-text)" label="Entregados" value={stats.delivered} pct={stats.deliveryRate} />
        <LegendItem color="var(--red-text)"   label="Rebotes"    value={stats.bounced}   pct={stats.bounceRate} />
        {stats.pending > 0 && <LegendItem color="var(--amber-text)" label="Programados" value={stats.pending} pct={Math.round(pPending)} />}
      </div>
    </div>
  );
}

function LegendItem({ color, label, value, pct }) {
  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
      <span style={{ width: 8, height: 8, borderRadius: 99, background: color, flexShrink: 0 }} />
      <span style={{ fontSize: '0.8rem', color: 'var(--text-secondary)' }}>
        {label}: <strong style={{ color: 'var(--text-primary)' }}>{value}</strong>
        {pct !== null && <span style={{ color: 'var(--text-muted)' }}> ({pct}%)</span>}
      </span>
    </div>
  );
}

function DetailPanel({ title, count, emptyMsg, countColor, countBg, children, loading = false }) {
  const hasContent = !loading && (Array.isArray(children) ? children.some(Boolean) : Boolean(children));
  if (loading) { count = '…'; emptyMsg = 'Cargando…'; }
  return (
    <section className="card" style={{ display: 'grid', gap: 10, alignContent: 'start' }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
        <span style={{ fontSize: '0.78rem', fontWeight: 600, color: 'var(--text-muted)', textTransform: 'uppercase', letterSpacing: '0.08em', fontFamily: "'Barlow Condensed', sans-serif" }}>
          {title}
        </span>
        <span style={{ display: 'inline-flex', alignItems: 'center', borderRadius: 999, padding: '2px 9px', background: countBg, color: countColor, fontSize: '0.78rem', fontWeight: 700 }}>
          {count}
        </span>
      </div>
      <div style={{ display: 'grid', gap: 6, maxHeight: 272, overflowY: 'auto', paddingRight: 2 }}>
        {hasContent ? children : (
          <div style={{ color: 'var(--text-muted)', fontSize: '0.84rem', padding: '16px 0', lineHeight: 1.5 }}>
            {emptyMsg}
          </div>
        )}
      </div>
    </section>
  );
}

function ContactRow({ icon, iconColor, iconBg, name, company, detail, date, badge, badgeBg, badgeColor, children }) {
  return (
    <div style={{
      display: 'grid',
      gap: 6,
      padding: '8px 10px',
      borderRadius: 8,
      background: 'var(--surface-subtle)',
      border: '1px solid var(--border-faint)',
    }}>
      <div style={{ display: 'grid', gridTemplateColumns: '24px 1fr auto', gap: 8, alignItems: 'start' }}>
        <span style={{ display: 'inline-flex', alignItems: 'center', justifyContent: 'center', width: 24, height: 24, borderRadius: 6, background: iconBg, color: iconColor, flexShrink: 0, marginTop: 1 }}>
          {icon}
        </span>
        <div style={{ minWidth: 0 }}>
          <div style={{ fontWeight: 600, fontSize: '0.84rem', color: 'var(--text-primary)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
            {name}
          </div>
          <div style={{ fontSize: '0.78rem', color: 'var(--text-secondary)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
            {company}
          </div>
          <div style={{ fontSize: '0.74rem', color: 'var(--text-muted)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
            {detail}
          </div>
        </div>
        <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'flex-end', gap: 4, flexShrink: 0 }}>
          <span style={{ fontSize: '0.72rem', color: 'var(--text-muted)', whiteSpace: 'nowrap' }}>{date}</span>
          {badge && (
            <span style={{ fontSize: '0.68rem', fontWeight: 700, padding: '1px 6px', borderRadius: 4, background: badgeBg, color: badgeColor, whiteSpace: 'nowrap', fontFamily: "'Barlow Condensed', sans-serif", textTransform: 'uppercase', letterSpacing: '0.04em' }}>
              {badge}
            </span>
          )}
        </div>
      </div>
      {children && (
        <div style={{ display: 'flex', gap: 6, paddingLeft: 32 }}>
          {children}
        </div>
      )}
    </div>
  );
}

function ActionButton({ label, loading, variant, onClick, title }) {
  const styles = {
    danger:  { background: 'var(--red-bg)',    color: 'var(--red-text)',    border: '1px solid var(--red-text)'    },
    neutral: { background: 'var(--surface-raised)', color: 'var(--text-secondary)', border: '1px solid var(--border-faint)' },
  };
  const s = styles[variant] || styles.neutral;
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={loading}
      title={title}
      style={{
        ...s,
        display: 'inline-flex',
        alignItems: 'center',
        gap: 4,
        fontSize: '0.72rem',
        fontWeight: 600,
        padding: '3px 8px',
        borderRadius: 5,
        cursor: loading ? 'not-allowed' : 'pointer',
        opacity: loading ? 0.6 : 1,
        transition: 'opacity 0.15s',
      }}
    >
      {loading ? '…' : label}
    </button>
  );
}

function BounceAlert({ bounceRate, bounced }) {
  return (
    <div style={{
      display: 'flex',
      alignItems: 'flex-start',
      gap: 12,
      padding: '12px 16px',
      borderRadius: 10,
      background: 'var(--red-bg)',
      border: '1px solid var(--red-text)',
    }}>
      <span style={{ color: 'var(--red-text)', flexShrink: 0, marginTop: 1 }}><IconWarning /></span>
      <div>
        <strong style={{ fontSize: '0.9rem', color: 'var(--red-text)' }}>
          Bounce rate alto: {bounceRate}%
        </strong>
        <p style={{ margin: '4px 0 0', fontSize: '0.83rem', color: 'var(--text-secondary)', lineHeight: 1.5 }}>
          {bounced} emails rebotaron. Un bounce rate mayor a 15% puede afectar la reputación del remitente en Gmail.
          Revisá los rebotes y usá el botón <strong>Sacar de cola</strong> para removerlos de futuros envíos.
          Presioná <strong>Sincronizar Gmail</strong> en la sección de Configuración para actualizar la detección.
        </p>
      </div>
    </div>
  );
}
