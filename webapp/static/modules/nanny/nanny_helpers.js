// webapp/static/modules/nanny/nanny_helpers.js
// Чистые функции UI StrictNanny: форматирование, перевод правил/расписаний,
// валидация ввода и подготовка данных для API.

export function escapeHtml(value) {
    return String(value ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

export function clipText(value, limit = 50) {
    const text = String(value ?? '').replace(/\s+/g, ' ').trim();
    if (text.length <= limit) return text;
    return text.slice(0, Math.max(0, limit - 1)).trimEnd() + '…';
}

export const SEVERITIES = {
    info: { icon: 'ℹ️', label: 'Инфо', description: 'Просто запись в журнал' },
    warn: { icon: '⚠️', label: 'Предупреждение', description: 'Заметное событие — придёт уведомление' },
    alert: { icon: '🚨', label: 'Тревога', description: 'Важное нарушение — громкий алерт' }
};

export const STATUS_LABELS = {
    watching: 'наблюдение',
    paused: 'пауза',
    idle: 'учащийся не за ПК',
    error: 'ошибка агента'
};

export const DAYS_SHORT = { 1: 'Пн', 2: 'Вт', 3: 'Ср', 4: 'Чт', 5: 'Пт', 6: 'Сб', 7: 'Вс' };

export const KIND_LABELS = {
    tamper: 'Проверка защиты',
    screenshot: 'Снимок экрана по запросу'
};

export const RULE_TEMPLATES = {
    youtube: {
        icon: '🎬',
        label: 'YouTube (видео)',
        description: 'Сайты youtube.com / youtu.be или заголовок окна с «YouTube»',
        match: {
            any_of: [
                { url_host: ['youtube.com', 'www.youtube.com', 'm.youtube.com', 'youtu.be'] },
                { window_title_re: 'YouTube' }
            ]
        }
    },
    steam: {
        icon: '🎮',
        label: 'Steam / игры',
        description: 'Запущен процесс steam.exe или steamwebhelper.exe',
        match: { process: ['steam.exe', 'steamwebhelper.exe'] }
    },
    browser: {
        icon: '🌐',
        label: 'Браузер',
        description: 'Chrome, Edge, Firefox, Opera, Brave или Яндекс.Браузер',
        match: {
            process: ['chrome.exe', 'msedge.exe', 'firefox.exe', 'opera.exe', 'brave.exe', 'yandex.exe']
        }
    },
    process: {
        icon: '✍️',
        label: 'Свой процесс',
        description: 'Список имён процессов через запятую',
        match: null
    },
    window: {
        icon: '✍️',
        label: 'Своё окно',
        description: 'Фрагмент заголовка окна',
        match: null
    }
};

export const SCHEDULE_PRESETS = {
    always: { label: 'Всегда', schedule: {} },
    weekdays_8_14: {
        label: 'Будни 08:00–14:00',
        schedule: { days: [1, 2, 3, 4, 5], windows: [{ start: '08:00', end: '14:00' }] }
    },
    weekdays_8_22: {
        label: 'Будни 08:00–22:00',
        schedule: { days: [1, 2, 3, 4, 5], windows: [{ start: '08:00', end: '22:00' }] }
    },
    everyday_8_22: {
        label: 'Каждый день 08:00–22:00',
        schedule: { days: [1, 2, 3, 4, 5, 6, 7], windows: [{ start: '08:00', end: '22:00' }] }
    }
};

export const DEFAULT_RULE_ACTIONS = {
    notify: ['telegram'],
    screenshot: { max_width: 1280, quality: 70 },
    cooldown_s: 60,
    aggregate_s: 30
};

const HHMM_RE = /^([01]\d|2[0-3]):([0-5]\d)$/;
const MAX_WINDOWS = 8;

// ---------- Время и длительности ----------

export function formatDuration(seconds) {
    const total = Math.max(0, Math.round(Number(seconds) || 0));
    if (total < 60) return `${total} с`;
    const minutes = Math.floor(total / 60);
    const sec = total % 60;
    if (minutes < 60) return sec ? `${minutes} мин ${sec} с` : `${minutes} мин`;
    const hours = Math.floor(minutes / 60);
    const rem = minutes % 60;
    return `${hours} ч ${String(rem).padStart(2, '0')} мин`;
}

export function formatShortDateTime(iso, withYear = false) {
    if (!iso) return '—';
    const [datePart, timePart = ''] = String(iso).split('T');
    const [year, month, day] = datePart.split('-');
    if (!year || !month || !day) return String(iso);
    const hm = timePart.slice(0, 5);
    return withYear ? `${day}.${month}.${year} ${hm}`.trim() : `${day}.${month} ${hm}`.trim();
}

export function formatTime(iso) {
    if (!iso) return '—';
    const timePart = String(iso).split('T')[1] || '';
    return timePart.slice(0, 5) || String(iso);
}

export function formatDateRu(isoDate) {
    const [year, month, day] = String(isoDate || '').split('-');
    return year && month && day ? `${day}.${month}.${year}` : String(isoDate || '');
}

export function formatAgo(seconds) {
    const sec = Math.max(0, Number(seconds) || 0);
    if (sec < 60) return 'только что';
    if (sec < 3600) return `${Math.floor(sec / 60)} мин назад`;
    if (sec < 86400) return `${Math.floor(sec / 3600)} ч назад`;
    return `${Math.floor(sec / 86400)} дн назад`;
}

/** Сегодняшняя дата по Москве в формате YYYY-MM-DD. */
export function mskToday(date = new Date()) {
    try {
        return new Intl.DateTimeFormat('en-CA', {
            timeZone: 'Europe/Moscow',
            year: 'numeric',
            month: '2-digit',
            day: '2-digit'
        }).format(date);
    } catch (error) {
        const msk = new Date(date.getTime() + 3 * 3600 * 1000);
        const pad = (n) => String(n).padStart(2, '0');
        return `${msk.getUTCFullYear()}-${pad(msk.getUTCMonth() + 1)}-${pad(msk.getUTCDate())}`;
    }
}

/** Минут до завтрашних 07:00 по Москве (пауза «до завтра»). */
export function minutesUntilTomorrowMsk(nowMs = Date.now()) {
    const msk = new Date(nowMs + 3 * 3600 * 1000);
    const targetUtc =
        Date.UTC(msk.getUTCFullYear(), msk.getUTCMonth(), msk.getUTCDate() + 1, 7, 0, 0) -
        3 * 3600 * 1000;
    return Math.max(1, Math.ceil((targetUtc - nowMs) / 60000));
}

// ---------- Устройство ----------

export function deviceStatus(device) {
    if (!device) return { icon: '🔴', text: 'нет данных', kind: 'offline' };
    if (device.paused) {
        if (!device.monitoring_enabled) {
            return { icon: '⏸', text: 'наблюдение выключено', kind: 'paused' };
        }
        const until = device.paused_until ? formatTime(device.paused_until) : null;
        return {
            icon: '⏸',
            text: until ? `пауза до ${until}` : 'пауза',
            kind: 'paused'
        };
    }
    if (device.online) {
        const label = STATUS_LABELS[device.status] || device.status || 'на связи';
        return { icon: '🟢', text: `на связи · ${label}`, kind: 'online' };
    }
    if (!device.last_seen_at) {
        return { icon: '🔴', text: 'ещё не подключался', kind: 'offline' };
    }
    const sec = Number(device.last_seen_seconds_ago);
    if (Number.isFinite(sec)) {
        return { icon: '🔴', text: `не на связи ${formatAgo(sec)}`, kind: 'offline' };
    }
    return { icon: '🔴', text: 'не на связи', kind: 'offline' };
}

export function formatLastSeen(device) {
    if (!device || !device.last_seen_at) return 'никогда';
    const sec = Number(device.last_seen_seconds_ago);
    if (Number.isFinite(sec)) {
        if (sec < 60) return `только что (${formatTime(device.last_seen_at)})`;
        if (sec < 3600) return `${formatAgo(sec)} (${formatTime(device.last_seen_at)})`;
        return `${formatAgo(sec)} (${formatShortDateTime(device.last_seen_at, true)})`;
    }
    return formatShortDateTime(device.last_seen_at, true);
}

// ---------- Правила и расписания ----------

function conditionText(cond) {
    const parts = [];
    if (Array.isArray(cond.process) && cond.process.length) {
        parts.push(`процесс: ${cond.process.join(', ')}`);
    }
    if (cond.exe_path_re) parts.push(`путь ~ /${cond.exe_path_re}/`);
    if (cond.window_title_re) parts.push(`заголовок ~ /${cond.window_title_re}/`);
    if (Array.isArray(cond.url_host) && cond.url_host.length) {
        parts.push(`сайт: ${cond.url_host.join(', ')}`);
    }
    if (cond.url_path_re) parts.push(`URL-путь ~ /${cond.url_path_re}/`);
    if (Object.prototype.hasOwnProperty.call(cond, 'video_playing')) {
        parts.push(cond.video_playing ? 'видео играет' : 'видео не играет');
    }
    if (cond.min_duration_s !== undefined && cond.min_duration_s !== null) {
        parts.push(`дольше ${formatDuration(cond.min_duration_s)}`);
    }
    return parts.join('; ') || '—';
}

export function humanizeMatch(match) {
    if (!match || typeof match !== 'object') return '—';
    if (Array.isArray(match.any_of)) {
        const items = match.any_of.map((cond) => conditionText(cond || {}));
        return items.join(' ИЛИ ') || '—';
    }
    return conditionText(match);
}

export function humanizeSchedule(schedule) {
    const value = schedule || {};
    const days = Array.isArray(value.days)
        ? [...new Set(value.days.map(Number).filter((d) => d >= 1 && d <= 7))].sort((a, b) => a - b)
        : [];
    const windows = Array.isArray(value.windows) ? value.windows : [];
    if (!days.length && !windows.length) return 'всегда';

    let daysText;
    if (!days.length || days.length === 7) {
        daysText = 'ежедневно';
    } else {
        daysText = days.map((d) => DAYS_SHORT[d]).join(', ');
    }
    if (!windows.length) return `${daysText} · весь день`;
    const windowsText = windows.map((w) => `${w.start}–${w.end}`).join(', ');
    return `${daysText} · ${windowsText}`;
}

export function humanizeActions(actions) {
    const value = actions || {};
    const parts = [];
    const notify = Array.isArray(value.notify) ? value.notify : [];
    if (notify.length) parts.push(`🔔 ${notify.join(', ')}`);
    else parts.push('🔕 без уведомлений');
    if (value.screenshot && typeof value.screenshot === 'object') {
        const maxWidth = value.screenshot.max_width ?? 1280;
        const quality = value.screenshot.quality ?? 70;
        parts.push(`📸 скриншот ≤${maxWidth}px, q${quality}`);
    } else {
        parts.push('без скриншота');
    }
    if (value.cooldown_s) parts.push(`не чаще раза в ${formatDuration(value.cooldown_s)}`);
    if (value.aggregate_s) parts.push(`серия за ${formatDuration(value.aggregate_s)}`);
    return parts.join(' · ');
}

export function validateRuleName(text) {
    const name = String(text ?? '').trim();
    if (!name || name.length > 100) {
        throw new Error('Название должно быть от 1 до 100 символов');
    }
    return name;
}

export function parseProcessList(text) {
    const raw = String(text ?? '').replace(/\n/g, ',');
    const names = [];
    const seen = new Set();
    for (const part of raw.split(',')) {
        const name = part.trim();
        if (!name) continue;
        const key = name.toLowerCase();
        if (seen.has(key)) continue;
        seen.add(key);
        names.push(name);
    }
    if (!names.length || names.length > 50) {
        throw new Error('Нужно от 1 до 50 имён процессов через запятую');
    }
    if (names.some((n) => n.length > 100)) {
        throw new Error('Имя процесса не должно быть длиннее 100 символов');
    }
    return names;
}

export function escapeRegex(text) {
    return String(text ?? '').replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

/** Фрагмент заголовка окна → match с экранированной регуляркой. */
export function buildWindowMatch(text) {
    const value = String(text ?? '').trim();
    if (!value || value.length > 200) {
        throw new Error('Напишите фрагмент заголовка окна длиной от 1 до 200 символов');
    }
    const pattern = escapeRegex(value);
    if (pattern.length > 300) {
        throw new Error('Слишком много служебных символов — сократите заголовок');
    }
    return { window_title_re: pattern };
}

/** Парсит окна «08:00-14:00, 15:00-21:00»; пустая строка → []. Бросает Error. */
export function parseWindowsInput(text) {
    const raw = String(text ?? '').trim();
    if (!raw) return [];
    const parts = raw
        .replace(/\n/g, ',')
        .split(',')
        .map((p) => p.trim())
        .filter(Boolean);
    if (!parts.length) return [];
    if (parts.length > MAX_WINDOWS) {
        throw new Error(`Слишком много интервалов (максимум ${MAX_WINDOWS})`);
    }
    const windows = [];
    for (const part of parts) {
        const pieces = part.split(/\s*[-–—]\s*/);
        if (
            pieces.length !== 2 ||
            !HHMM_RE.test(pieces[0]) ||
            !HHMM_RE.test(pieces[1])
        ) {
            throw new Error(`Неверный интервал «${part}». Формат: ЧЧ:ММ-ЧЧ:ММ`);
        }
        const [start, end] = pieces;
        if (start >= end) {
            throw new Error(`Интервал «${start}–${end}»: конец должен быть позже начала`);
        }
        windows.push({ start, end });
    }
    windows.sort((a, b) => (a.start < b.start ? -1 : a.start > b.start ? 1 : 0));
    return windows;
}

export function formatWindows(windows) {
    if (!Array.isArray(windows) || !windows.length) return '';
    return windows.map((w) => `${w.start}-${w.end}`).join(', ');
}

/** Собирает объект schedule для API; пустой объект = «всегда». */
export function buildSchedulePayload(days, windows) {
    const cleanDays = [...new Set(
        (Array.isArray(days) ? days : [])
            .map(Number)
            .filter((d) => Number.isInteger(d) && d >= 1 && d <= 7)
    )].sort((a, b) => a - b);
    const cleanWindows = (Array.isArray(windows) ? windows : [])
        .filter((w) => w && w.start && w.end)
        .map((w) => ({ start: String(w.start), end: String(w.end) }));

    if (!cleanDays.length && !cleanWindows.length) return {};
    const result = {};
    if (cleanWindows.length && !cleanDays.length) {
        result.days = [1, 2, 3, 4, 5, 6, 7];
    } else if (cleanDays.length) {
        result.days = cleanDays;
    }
    if (cleanWindows.length) result.windows = cleanWindows;
    return result;
}

/** Достаёт дни и окна из правила для редактора расписания. */
export function scheduleFromRule(rule) {
    const schedule = rule && typeof rule.schedule === 'object' && rule.schedule ? rule.schedule : {};
    const days = Array.isArray(schedule.days)
        ? [...new Set(
            schedule.days
                .map(Number)
                .filter((d) => Number.isInteger(d) && d >= 1 && d <= 7)
        )].sort((a, b) => a - b)
        : [];
    const windows = Array.isArray(schedule.windows)
        ? schedule.windows
            .filter((w) => w && typeof w === 'object' && w.start && w.end)
            .map((w) => ({ start: String(w.start), end: String(w.end) }))
        : [];
    return { days, windows };
}

/** Полное тело RuleIn для создания правила из мастера. */
export function buildRulePayload({ name, match, severity, schedule }) {
    const cleanName = validateRuleName(name);
    if (!(severity in SEVERITIES)) {
        throw new Error('Выберите важность правила');
    }
    if (!match || typeof match !== 'object' || !Object.keys(match).length) {
        throw new Error('Не задано условие правила');
    }
    if (!schedule || typeof schedule !== 'object' || Array.isArray(schedule)) {
        throw new Error('Неверное расписание правила');
    }
    return {
        name: cleanName,
        enabled: true,
        priority: 100,
        severity,
        match,
        schedule,
        actions: {
            notify: [...DEFAULT_RULE_ACTIONS.notify],
            screenshot: { ...DEFAULT_RULE_ACTIONS.screenshot },
            cooldown_s: DEFAULT_RULE_ACTIONS.cooldown_s,
            aggregate_s: DEFAULT_RULE_ACTIONS.aggregate_s
        }
    };
}

// ---------- События ----------

export function eventTitle(event) {
    if (event.rule_name) return event.rule_name;
    return KIND_LABELS[event.kind] || 'StrictNanny';
}

export function eventIcon(event) {
    if (event.kind === 'tamper') return '🛡';
    return (SEVERITIES[event.severity] || SEVERITIES.info).icon;
}

export function eventDelivery(event) {
    if (!event.notify) return { text: 'только журнал', cls: 'muted' };
    if (event.notified) {
        return { text: event.photo_sent ? '📷 фото в чате' : '✅ в чате', cls: 'ok' };
    }
    return { text: '⏳ не доставлено', cls: 'pending' };
}
