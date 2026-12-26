// Utilidades compartidas entre vistas (antes vivían en AppShell.jsx).

export const worktrayActions = ['enviar', 'revisar', 'portal', 'descartar'];

// Filtros por tab
const ENVIAR_FILTERS = ['hoy', 'en_cola', 'enviados'];
const REVISAR_FILTERS = ['todos', 'rebote_permanente', 'rebote_temporario', 'auto_respuesta', 'revisar_manual'];
const NO_FILTERS = ['todos'];

/**
 * En qué pestaña de Operaciones va un contacto. «Revisar manual» (lo deja,
 * por ejemplo, Cancelar un envío) se ve en Revisar, salvo los que están en
 * Sacar (ej. H&P). Solo cambia dónde se muestra: no programa ningún mail.
 */
export function worktrayActionOf(contact) {
  const action = String(contact?.next_action || '').toLowerCase();
  if (action === 'revisar_manual') {
    return String(contact?.status || '').toLowerCase() === 'sacar' ? null : 'revisar';
  }
  return action;
}

export function getTabFilters(action) {
  if (action === 'enviar') return ENVIAR_FILTERS;
  if (action === 'revisar') return REVISAR_FILTERS;
  return NO_FILTERS;
}

export function defaultTabFilter(action) {
  if (action === 'enviar') return 'en_cola';
  return 'todos';
}

const TAB_FILTER_LABELS = {
  hoy:               'Hoy',
  en_cola:           'Esperan 1er mail',
  enviados:          'Esperan recordatorio',
  todos:             'Todos',
  rebote_permanente: 'Rebote permanente',
  rebote_temporario: 'Rebote temporario',
  auto_respuesta:    'Auto-respuesta',
  revisar_manual:    'Revisar manual',
};

export function prettifyTabFilter(filter) {
  return TAB_FILTER_LABELS[filter] ?? filter;
}

// cycleStartedAt: ISO string del inicio del ciclo actual (de /cycle endpoint)
// "2026-12-24" en hora argentina (se puede comparar como texto).
const ART_DAY_KEY = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'America/Argentina/Buenos_Aires', year: 'numeric', month: '2-digit', day: '2-digit',
});
export function artDayKey(value) {
  return ART_DAY_KEY.format(value instanceof Date ? value : new Date(value));
}

export function matchesTabFilter(contact, action, filter, { cycleStartedAt } = {}) {
  if (action === 'enviar') {
    // "Ya recibió el 1er mail" = su próximo mail es el recordatorio (dato real
    // de la cola). Antes era last_sent_at >= inicio del ciclo y un mail que
    // salió minutos antes de empezar el ciclo figuraba como "no enviado".
    const isSentThisCycle = contact.next_job_is_reminder != null
      ? Boolean(contact.next_job_is_reminder)
      : Boolean(cycleStartedAt && contact.last_sent_at
        && new Date(contact.last_sent_at) >= new Date(cycleStartedAt));

    if (filter === 'enviados') return Boolean(isSentThisCycle);
    if (filter === 'en_cola') return !isSentThisCycle;
    if (filter === 'hoy') {
      // Lo que manda es cuándo sale el próximo mail (hora estimada real, o la
      // programada), en día argentino. Antes se miraba solo follow_up_date, que
      // los contactos nuevos no tienen: "Hoy (0)" con mails saliendo hoy.
      const nextSend = contact.next_job_estimated_at || contact.next_job_scheduled_at;
      const todayKey = artDayKey(new Date());
      if (nextSend) return artDayKey(nextSend) <= todayKey;
      if (isSentThisCycle) return false;
      if (!contact.follow_up_date) return false;
      return String(contact.follow_up_date).slice(0, 10) <= todayKey;
    }
    return true;
  }
  if (action === 'revisar') {
    if (filter === 'todos') return true;
    const hasBounce = Boolean(contact.bounced_at);
    const isTemp = contact.bounce_reason === 'rebote_temporario' || contact.bounce_reason === 'casilla_llena';
    if (filter === 'rebote_permanente') return hasBounce && !isTemp;
    if (filter === 'rebote_temporario') return hasBounce && isTemp;
    if (filter === 'auto_respuesta') return Boolean(contact.autoreply_reason) && !hasBounce;
    if (filter === 'revisar_manual') return String(contact.next_action || '').toLowerCase() === 'revisar_manual';
    return true;
  }
  return true;
}

export function capitalize(value) {
  return String(value).charAt(0).toUpperCase() + String(value).slice(1);
}

export function prettifyAction(value) {
  if (value === 'revisar_manual') return 'Revisar manual';
  return capitalize(value);
}

export function formatDelta(value) {
  if (!value) return '0';
  return value > 0 ? `+${value}` : `${value}`;
}

export function getDeltaClassName(value) {
  if (value > 0) return 'is-positive';
  if (value < 0) return 'is-negative';
  return 'is-neutral';
}

export function formatDate(value) {
  if (!value) return '-';
  return new Date(value).toLocaleString('es-AR');
}

// Fecha y hora siempre en hora argentina y en 24 h ("02/12 08:40 hs").
const ART_TZ = 'America/Argentina/Buenos_Aires';
const ART_TIME = new Intl.DateTimeFormat('es-AR', { timeZone: ART_TZ, hour: '2-digit', minute: '2-digit', hour12: false });
const ART_DATE = new Intl.DateTimeFormat('es-AR', { timeZone: ART_TZ, day: '2-digit', month: '2-digit' });
const ART_DAY = new Intl.DateTimeFormat('es-AR', { timeZone: ART_TZ, year: 'numeric', month: '2-digit', day: '2-digit' });

export function formatTimeART(iso) {
  return iso ? ART_TIME.format(new Date(iso)) : '—';
}

export function formatDateTimeART(iso) {
  return iso ? `${ART_DATE.format(new Date(iso))} ${ART_TIME.format(new Date(iso))} hs` : '—';
}

// "≈ hoy 10:40 hs", "≈ mañana 08:20 hs" o "≈ 05/12 08:00 hs": hora estimada real
// de envío (backend: estimate_send_times). Es aproximada: por eso el "≈".
export function formatEstimatedSend(iso) {
  if (!iso) return null;
  const d = new Date(iso);
  const today = ART_DAY.format(new Date());
  const tomorrow = ART_DAY.format(new Date(Date.now() + 86_400_000));
  const day = ART_DAY.format(d);
  const when = day === today ? 'hoy' : day === tomorrow ? 'mañana' : ART_DATE.format(d);
  return `≈ ${when} ${ART_TIME.format(d)} hs`;
}

export function formatFollowUpLabel(value, scheduledAtIso, estimatedIso, note) {
  // Una regla lo postergó (ej. «la empresa ya recibió 4 mails en 30 días»):
  // el motivo completo va en note (tooltip / línea de abajo).
  if (note && String(note).startsWith('En espera')) {
    return `En espera · ${formatEstimatedSend(estimatedIso || scheduledAtIso)}`;
  }
  // Ya pasó la hora programada y no salió: decirlo, no mostrar «ahora» cada vez.
  // (Si la estimación es más adelante, es el ritmo normal de 1 mail cada N
  // minutos: no está atrasado.)
  const now = Date.now();
  const late = scheduledAtIso && now - new Date(scheduledAtIso).getTime() > 5 * 60_000
    && (!estimatedIso || new Date(estimatedIso).getTime() - now < 2 * 60_000);
  if (late) {
    return `Atrasado (era ${formatEstimatedSend(scheduledAtIso).replace('≈ ', '')}) · sale en la próxima corrida`;
  }
  if (estimatedIso) return `Envío ${formatEstimatedSend(estimatedIso)}`;
  if (!value) return 'Sin fecha';
  const dateValue = new Date(`${value}T00:00:00`);
  const datePart = dateValue.toLocaleDateString('es-AR');
  if (scheduledAtIso) {
    const timePart = new Date(scheduledAtIso).toLocaleTimeString('es-AR', {
      hour: '2-digit',
      minute: '2-digit',
      hour12: false,
      timeZone: 'America/Argentina/Buenos_Aires',
    });
    return `Seguimiento ${datePart} · ${timePart} hs`;
  }
  return `Seguimiento ${datePart}`;
}

export function isFollowUpDue(value) {
  if (!value) return false;
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  const dueDate = new Date(`${value}T00:00:00`);
  return dueDate.getTime() <= today.getTime();
}

export function buildSparklinePoints(values) {
  const numericValues = values.filter((value) => Number.isFinite(value));
  if (numericValues.length < 2) return null;
  const min = Math.min(...numericValues);
  const max = Math.max(...numericValues);
  const range = max - min || 1;
  return numericValues
    .map((value, index) => {
      const x = (index / (numericValues.length - 1)) * 100;
      const y = 28 - ((value - min) / range) * 24;
      return `${x},${y}`;
    })
    .join(' ');
}

export function buildMultiSparklineSeries(snapshots) {
  const series = {
    contacts: snapshots.map((s) => s.total_contacts).reverse(),
    active: snapshots.map((s) => s.active_total).reverse(),
    overdue: snapshots.map((s) => s.overdue_count).reverse(),
    withoutDate: snapshots.map((s) => s.without_date_count).reverse(),
  };
  const entries = Object.entries(series).map(([key, values]) => [key, buildSparklinePointsForDomain(values, 64)]);
  const validEntries = entries.filter(([, points]) => Boolean(points));
  if (!validEntries.length) return null;
  return Object.fromEntries(validEntries);
}

function buildSparklinePointsForDomain(values, height) {
  const numericValues = values.filter((value) => Number.isFinite(value));
  if (numericValues.length < 2) return null;
  const min = Math.min(...numericValues);
  const max = Math.max(...numericValues);
  const range = max - min || 1;
  return numericValues
    .map((value, index) => {
      const x = (index / (numericValues.length - 1)) * 100;
      const y = height - 8 - ((value - min) / range) * (height - 16);
      return `${x},${y}`;
    })
    .join(' ');
}

export function getRelativeBarWidth(value, reference) {
  const base = Math.max(value, reference, 1);
  return (value / base) * 100;
}

export function buildTodayInbox(contacts) {
  const actionable = contacts.filter((contact) =>
    worktrayActions.includes(String(contact.next_action || '').toLowerCase()),
  );
  const overdue = [];
  const today = [];
  const withoutDate = [];

  actionable.forEach((contact) => {
    const followUpDate = contact.follow_up_date ? new Date(`${contact.follow_up_date}T00:00:00`) : null;
    const timing = getFollowUpTimingBucket(followUpDate);
    if (timing === 'overdue') overdue.push(contact);
    if (timing === 'today') today.push(contact);
    if (timing === 'without_date') withoutDate.push(contact);
  });

  return {
    overdue: overdue.slice(0, 5),
    today: today.slice(0, 5),
    withoutDate: withoutDate.slice(0, 5),
    total: overdue.length + today.length + withoutDate.length,
  };
}

function getFollowUpTimingBucket(followUpDate) {
  if (!followUpDate || Number.isNaN(followUpDate.getTime())) return 'without_date';
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  if (followUpDate.getTime() < today.getTime()) return 'overdue';
  if (followUpDate.getTime() === today.getTime()) return 'today';
  return 'future';
}

const EVENT_LABELS = {
  'email.sent':               'Correo enviado',
  'email.replied':            'Respuesta recibida',
  'email.bounced':            'Email rebotado',
  'email.autoreply':          'Auto-respuesta recibida',
  'contact.created':          'Contacto creado',
  'contact.updated':          'Contacto actualizado',
  'contact.imported':         'Contacto importado',
  'contact.action_executed':  'Acción ejecutada',
  'contact.deleted':          'Contacto eliminado',
  'import.confirmed':         'Importación confirmada',
  'import.preview_created':   'Vista previa creada',
  'import.mock_created':      'Importación de prueba',
  'reminder.sent':            'Recordatorio enviado',
};

export function prettifyEvent(value) {
  return EVENT_LABELS[value] ?? capitalize(String(value || '').replaceAll('.', ' '));
}

export function createEmptyReporting() {
  return {
    generated_at: null,
    queue: { overdue: 0, due_today: 0, due_this_week: 0, without_date: 0, active_total: 0 },
    outcomes: {
      portal: { aplicado: 0, pendiente: 0, revisar: 0, total: 0 },
      discard: { total: 0, reasons: [] },
    },
    pipeline: { by_status: [], by_action: [] },
    activity: {
      last_24h: { enviar: 0, seguir: 0, portal: 0, descartar: 0 },
      last_7d: { enviar: 0, seguir: 0, portal: 0, descartar: 0 },
      previous_7d: { enviar: 0, seguir: 0, portal: 0, descartar: 0 },
      deltas_7d: { enviar: 0, seguir: 0, portal: 0, descartar: 0 },
    },
    stock_comparison: {
      previous_snapshot_date: null,
      current: { total_contacts: 0, active_total: 0, overdue_count: 0, without_date_count: 0 },
      deltas: { total_contacts: 0, active_total: 0, overdue_count: 0, without_date_count: 0 },
    },
    recent_snapshots: [],
  };
}
