// Días de envío del cronograma (campo send_weekdays).
//
// OJO: se guardan con la convención de Python/backend → 0 = lunes … 6 = domingo.
// JavaScript cuenta distinto (Date.getDay(): 0 = domingo). Nunca usar getDay()
// para este campo: usar siempre esta tabla. Si alguna vez hace falta convertir
// desde un Date, usar jsDayToBackend().
export const WEEKDAYS = [
  { value: 0, short: 'Lun', long: 'lunes' },
  { value: 1, short: 'Mar', long: 'martes' },
  { value: 2, short: 'Mié', long: 'miércoles' },
  { value: 3, short: 'Jue', long: 'jueves' },
  { value: 4, short: 'Vie', long: 'viernes' },
  { value: 5, short: 'Sáb', long: 'sábado' },
  { value: 6, short: 'Dom', long: 'domingo' },
];

export const DEFAULT_WEEKDAYS = '0,1,2,3,4,5';

export function parseWeekdays(value) {
  const days = String(value ?? '')
    .split(',')
    .map((x) => x.trim())
    .filter((x) => /^[0-6]$/.test(x))
    .map(Number);
  return days.length ? [...new Set(days)].sort((a, b) => a - b) : parseWeekdays(DEFAULT_WEEKDAYS);
}

export function serializeWeekdays(days) {
  return [...new Set(days)].filter((d) => d >= 0 && d <= 6).sort((a, b) => a - b).join(',');
}

// Date.getDay() de JS (0 = domingo) → convención del backend (0 = lunes).
export const jsDayToBackend = (jsDay) => (jsDay + 6) % 7;

// "Lun–Sáb", "Lun, Mié, Vie", "Todos los días"
export function describeWeekdays(value) {
  const days = parseWeekdays(value);
  if (days.length === 7) return 'Todos los días';
  const consecutive = days.every((d, i) => i === 0 || d === days[i - 1] + 1);
  if (consecutive && days.length >= 3) {
    return `${WEEKDAYS[days[0]].short}–${WEEKDAYS[days[days.length - 1]].short}`;
  }
  return days.map((d) => WEEKDAYS[d].short).join(', ');
}
