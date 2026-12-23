// webapp/static/modules/nanny/nanny.js
// Mini App: раздел «🛡 Удаленный контроль» (StrictNanny) — устройства, пауза, снимок экрана,
// журнал событий, правила (мастер создания) и редактор расписания.

import { NannyApi } from './nanny_api.js';
import {
    SEVERITIES,
    RULE_TEMPLATES,
    SCHEDULE_PRESETS,
    DAYS_SHORT,
    escapeHtml,
    clipText,
    formatDuration,
    formatShortDateTime,
    formatTime,
    formatDateRu,
    mskToday,
    minutesUntilTomorrowMsk,
    deviceStatus,
    formatLastSeen,
    humanizeMatch,
    humanizeSchedule,
    humanizeActions,
    validateRuleName,
    parseProcessList,
    buildWindowMatch,
    parseWindowsInput,
    formatWindows,
    buildSchedulePayload,
    scheduleFromRule,
    buildRulePayload,
    eventTitle,
    eventIcon,
    eventDelivery
} from './nanny_helpers.js';

const PAGE_SIZE = 8;
const esc = escapeHtml;

const state = {
    deviceList: [],
    device: null,
    rules: [],
    rule: null,
    events: { items: [], total: 0, offset: 0, today: false },
    wizard: null,
    schedule: null,
    navToken: 0
};

let toastTimer = null;

// ---------- DOM и уведомления ----------

function setHeader(text) {
    const header = document.getElementById('content-header');
    if (header) header.textContent = text;
}

function mount(html) {
    const result = document.getElementById('result');
    if (!result) return;
    result.style.display = 'block';
    result.innerHTML = html;
}

function bindClick(id, handler) {
    const el = document.getElementById(id);
    if (el) el.onclick = () => handler(el);
    return el;
}

function goHome() {
    state.navToken += 1;
    state.wizard = null;
    state.schedule = null;
    if (typeof window.goToHomePage === 'function') {
        window.goToHomePage();
    }
}

function showToast(message, kind = 'ok') {
    let el = document.getElementById('nanny-toast');
    if (!el) {
        el = document.createElement('div');
        el.id = 'nanny-toast';
        document.body.appendChild(el);
    }
    const kindClass = kind === 'error' ? ' nanny-toast-error' : kind === 'info' ? ' nanny-toast-info' : '';
    el.className = `nanny-toast${kindClass}`;
    el.textContent = message;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
        if (el && el.parentNode) el.parentNode.removeChild(el);
    }, kind === 'error' ? 5000 : 3000);
}

async function runAction(button, busyText, action) {
    if (button && button.disabled) return undefined;
    const original = button ? button.innerHTML : '';
    if (button) {
        button.disabled = true;
        button.textContent = busyText;
    }
    try {
        return await action();
    } catch (error) {
        console.error('StrictNanny action error:', error);
        showToast(`❌ ${error.message || 'Не удалось выполнить действие'}`, 'error');
        return undefined;
    } finally {
        if (button && button.isConnected) {
            button.disabled = false;
            button.innerHTML = original;
        }
    }
}

async function copyText(text) {
    try {
        if (navigator.clipboard && window.isSecureContext) {
            await navigator.clipboard.writeText(text);
            return;
        }
    } catch (error) {
        // переходим к запасному способу
    }
    const area = document.createElement('textarea');
    area.value = text;
    area.setAttribute('readonly', '');
    area.style.position = 'fixed';
    area.style.opacity = '0';
    document.body.appendChild(area);
    area.select();
    let ok = false;
    try {
        ok = document.execCommand('copy');
    } finally {
        document.body.removeChild(area);
    }
    if (!ok) throw new Error('Не удалось скопировать код — выделите его вручную');
}

// ---------- Общие фрагменты ----------

function loadingCard(text) {
    return `
        <div class="nanny-wrap">
            <div class="nanny-card nanny-loading">
                <div class="nanny-spinner"></div>
                <div class="nanny-text">${esc(text)}</div>
            </div>
        </div>`;
}

function infoRow(label, valueHtml) {
    return `
        <div class="nanny-info-row">
            <span class="nanny-info-label">${esc(label)}</span>
            <span class="nanny-info-value">${valueHtml}</span>
        </div>`;
}

function syncDevice(device) {
    if (!device) return;
    if (state.device && state.device.id === device.id) state.device = device;
    const index = state.deviceList.findIndex((item) => item.id === device.id);
    if (index >= 0) state.deviceList[index] = device;
    else state.deviceList.push(device);
}

function upsertRule(rule) {
    if (!rule) return;
    const index = state.rules.findIndex((item) => item.id === rule.id);
    if (index >= 0) state.rules[index] = rule;
    else state.rules.push(rule);
}

function renderError(message, retry) {
    setHeader('🛡 Удаленный контроль');
    mount(`
        <div class="nanny-wrap">
            <div class="nanny-card">
                <div class="nanny-title">⚠️ Не удалось загрузить</div>
                <div class="nanny-text">${esc(message || 'Неизвестная ошибка')}</div>
            </div>
            <div class="nanny-buttons">
                <button id="nannyRetryBtn" class="nanny-btn nanny-btn-primary">🔄 Повторить</button>
                <button id="nannyHomeBtn" class="nanny-btn nanny-btn-secondary">⬅️ На главную</button>
            </div>
        </div>`);
    bindClick('nannyRetryBtn', () => retry && retry());
    bindClick('nannyHomeBtn', goHome);
}

// ---------- Устройства ----------

function renderEntry() {
    setHeader('🛡 Удаленный контроль');
    mount(`
        <div class="nanny-wrap">
            <div class="nanny-card nanny-empty">
                <div class="nanny-empty-icon">🛡</div>
                <div class="nanny-title">StrictNanny</div>
                <div class="nanny-text">
                    Пока ни один ПК не привязан. Нажмите «➕ Привязать ПК» — здесь будет
                    показан одноразовый ключ. Введите его в агенте StrictNanny на компьютере учащегося.
                </div>
            </div>
            <div class="nanny-buttons">
                <button id="nannyPairBtn" class="nanny-btn nanny-btn-primary">➕ Привязать ПК</button>
                <button id="nannyHomeBtn" class="nanny-btn nanny-btn-secondary">⬅️ Назад</button>
            </div>
        </div>`);
    bindClick('nannyPairBtn', () => Nanny.showPairing());
    bindClick('nannyHomeBtn', goHome);
}

function renderDevicesList() {
    setHeader('🛡 Удаленный контроль');
    const devices = state.deviceList;
    const items = devices.map((device) => {
        const status = deviceStatus(device);
        const subParts = [status.text];
        if (device.os) subParts.push(device.os);
        if (device.last_seen_at) subParts.push(formatLastSeen(device));
        return `
            <button class="nanny-device-item" data-device-id="${device.id}">
                <span class="nanny-device-item-icon">${status.icon}</span>
                <span class="nanny-device-item-body">
                    <span class="nanny-device-item-name">${esc(device.name)}</span>
                    <span class="nanny-device-item-sub">${esc(subParts.join(' · '))}</span>
                </span>
                <span class="nanny-chevron">›</span>
            </button>`;
    }).join('');

    mount(`
        <div class="nanny-wrap">
            <div class="nanny-section-title">📱 Устройства</div>
            ${devices.length
                ? `<div class="nanny-list">${items}</div><div class="nanny-hint">Выберите устройство или привяжите новое.</div>`
                : `<div class="nanny-card"><div class="nanny-text">Пока ни один ПК не привязан. Нажмите «➕ Привязать ПК» — здесь будет показан одноразовый ключ.</div></div>`}
            <div class="nanny-buttons">
                <button id="nannyPairBtn" class="nanny-btn nanny-btn-primary">➕ Привязать ПК</button>
                <button id="nannyDevicesRefresh" class="nanny-btn nanny-btn-secondary">🔄 Обновить</button>
                <button id="nannyHomeBtn" class="nanny-btn nanny-btn-secondary">⬅️ Назад</button>
            </div>
        </div>`);

    document.querySelectorAll('.nanny-device-item').forEach((btn) => {
        btn.onclick = () => {
            const id = Number(btn.dataset.deviceId);
            const device = state.deviceList.find((item) => item.id === id) || null;
            Nanny.showDevice(id, device);
        };
    });
    bindClick('nannyPairBtn', () => Nanny.showPairing());
    bindClick('nannyDevicesRefresh', () => Nanny.showDevicesList());
    bindClick('nannyHomeBtn', goHome);
}

function renderDevice(device) {
    setHeader('🛡 Удаленный контроль');
    const status = deviceStatus(device);
    const paused = Boolean(device.paused) || !device.monitoring_enabled;
    const rows = [];
    if (device.os) rows.push(infoRow('ОС', esc(device.os)));
    if (device.agent_version) rows.push(infoRow('Агент', esc(device.agent_version)));
    rows.push(infoRow('Последняя активность', esc(formatLastSeen(device))));
    if (device.last_process) {
        rows.push(infoRow('Процесс', `<code>${esc(device.last_process)}</code>`));
    }
    if (device.last_window) {
        rows.push(infoRow('Окно', `«${esc(device.last_window)}»`));
    }
    rows.push(infoRow('Версия конфига', esc(String(device.config_version ?? '—'))));
    if (device.paired_at) {
        rows.push(infoRow('Привязан', esc(formatDateRu(String(device.paired_at).slice(0, 10)))));
    }

    mount(`
        <div class="nanny-wrap">
            <div class="nanny-card">
                <div class="nanny-card-head">
                    <div>
                        <div class="nanny-title">💻 ${esc(device.name)}</div>
                        ${device.hostname && device.hostname !== device.name
                            ? `<div class="nanny-subtitle">${esc(device.hostname)}</div>`
                            : ''}
                    </div>
                    <span class="nanny-badge nanny-badge-${status.kind}">${status.icon} ${esc(status.text)}</span>
                </div>
                <div class="nanny-divider"></div>
                ${rows.join('')}
            </div>
            <div class="nanny-buttons">
                ${paused
                    ? `<button id="nannyResumeBtn" class="nanny-btn nanny-btn-primary">▶️ Возобновить наблюдение</button>`
                    : `<button id="nannyPauseBtn" class="nanny-btn nanny-btn-primary">⏸ Пауза</button>`}
                <button id="nannyScreenshotBtn" class="nanny-btn nanny-btn-secondary">📸 Снять экран сейчас</button>
            </div>
            <div class="nanny-grid-2">
                <button id="nannyEventsBtn" class="nanny-btn nanny-btn-secondary">📜 События</button>
                <button id="nannyRulesBtn" class="nanny-btn nanny-btn-secondary">⚙️ Правила</button>
                <button id="nannyScheduleBtn" class="nanny-btn nanny-btn-secondary">🗓 Расписание</button>
                <button id="nannyReportBtn" class="nanny-btn nanny-btn-secondary">📊 Отчёт за день</button>
                <button id="nannySettingsBtn" class="nanny-btn nanny-btn-secondary">⚙️ Настройки</button>
                <button id="nannyRefreshBtn" class="nanny-btn nanny-btn-secondary">🔄 Обновить</button>
            </div>
            <div class="nanny-buttons">
                <button id="nannyRestartBtn" class="nanny-btn nanny-btn-secondary">🔄 Перезапустить агента</button>
                <button id="nannyDevicesBtn" class="nanny-btn nanny-btn-secondary">📱 Все устройства</button>
                <button id="nannyDeleteDeviceBtn" class="nanny-btn nanny-btn-danger">🗑 Отвязать ПК</button>
                <button id="nannyHomeBtn" class="nanny-btn nanny-btn-secondary">⬅️ На главную</button>
            </div>
        </div>`);

    bindClick('nannyPauseBtn', () => Nanny.showPauseMenu());
    bindClick('nannyResumeBtn', (btn) => resumeDevice(btn));
    bindClick('nannyScreenshotBtn', (btn) => requestScreenshot(btn, device));
    bindClick('nannyEventsBtn', () => Nanny.showEvents(0, false));
    bindClick('nannyRulesBtn', () => Nanny.showRules());
    bindClick('nannyScheduleBtn', () => Nanny.showScheduleList());
    bindClick('nannyReportBtn', () => Nanny.showReport());
    bindClick('nannySettingsBtn', () => Nanny.showSettings());
    bindClick('nannyRefreshBtn', () => Nanny.showDevice(device.id, device));
    bindClick('nannyRestartBtn', (btn) => restartAgent(btn, device));
    bindClick('nannyDevicesBtn', () => Nanny.showDevicesList());
    bindClick('nannyDeleteDeviceBtn', () => Nanny.showDeleteDeviceConfirm());
    bindClick('nannyHomeBtn', goHome);
}

async function resumeDevice(btn) {
    const device = state.device;
    if (!device) return;
    await runAction(btn, '⏳ Возобновление...', async () => {
        const data = await NannyApi.resumeDevice(device.id);
        state.navToken += 1;
        state.device = data.device;
        syncDevice(data.device);
        renderDevice(data.device);
        showToast('▶️ Наблюдение возобновлено');
    });
}

async function requestScreenshot(btn, device) {
    const current = (state.device && state.device.id === device.id) ? state.device : device;
    if (!current) return;
    await runAction(btn, '⏳ Отправка команды...', async () => {
        await NannyApi.requestScreenshot(current.id);
        if (current.online) {
            showToast('📸 Команда отправлена — снимок придёт в чат через несколько секунд');
        } else {
            showToast('📸 ПК не на связи — команда в очереди, снимок придёт при выходе на связь');
        }
    });
}

async function restartAgent(btn, device) {
    const current = (state.device && state.device.id === device.id) ? state.device : device;
    if (!current) return;
    if (!window.confirm(`Перезапустить агента StrictNanny на «${current.name}»?`)) return;
    await runAction(btn, '⏳ Перезапуск...', async () => {
        await NannyApi.restartAgent(current.id);
        if (current.online) {
            showToast('🔄 Команда перезапуска отправлена');
        } else {
            showToast('🔄 ПК не на связи — команда в очереди');
        }
    });
}

function renderPairing(data) {
    setHeader('🛡 Удаленный контроль');
    const hasDevices = state.deviceList.length > 0;
    const ttl = data.ttl_minutes ?? 15;
    const pairingKey = data.key || data.code;
    const serverLine = data.server_url
        ? `<div class="nanny-hint">🌐 Сервер: <code>${esc(data.server_url)}</code></div>`
        : '';
    mount(`
        <div class="nanny-wrap">
            <div class="nanny-card">
                <div class="nanny-title">🔐 Ключ привязки ПК</div>
                <div class="nanny-code-box">
                    <span class="nanny-code nanny-key">${esc(pairingKey)}</span>
                </div>
                ${serverLine}
                <div class="nanny-text">
                </div>
                <div class="nanny-hint">
                    Ключ одноразовый и действует до ${esc(formatTime(data.expires_at))} (${esc(String(ttl))} мин).
                    ${hasDevices ? ' Новый ключ отменяет предыдущий неиспользованный ключ.' : ''}
                </div>
            </div>
            <div class="nanny-buttons">
                <button id="nannyCopyCode" class="nanny-btn nanny-btn-primary">📋 Скопировать ключ</button>
                <button id="nannyNewCodeBtn" class="nanny-btn nanny-btn-secondary">🔄 Новый ключ</button>
                <button id="nannyPairBack" class="nanny-btn nanny-btn-secondary">⬅️ Назад</button>
            </div>
        </div>`);
    bindClick('nannyCopyCode', (btn) => runAction(btn, '⏳ Копирование...', async () => {
        await copyText(pairingKey);
        showToast('📋 Ключ скопирован');
    }));
    bindClick('nannyNewCodeBtn', (btn) => runAction(btn, '⏳ Новый ключ...', async () => {
        const fresh = await NannyApi.createPairingCode();
        state.navToken += 1;
        renderPairing(fresh);
        showToast('🔐 Создан новый ключ');
    }));
    bindClick('nannyPairBack', () => {
        if (hasDevices) Nanny.showDevicesList();
        else goHome();
    });
}

// ---------- Пауза ----------

function renderPauseMenu() {
    setHeader('🛡 Удаленный контроль');
    const device = state.device;
    if (!device) return Nanny.open();
    const status = deviceStatus(device);
    const paused = Boolean(device.paused) || !device.monitoring_enabled;
    mount(`
        <div class="nanny-wrap">
            <div class="nanny-card">
                <div class="nanny-title">⏸ Пауза · ${esc(device.name)}</div>
                <div class="nanny-subtitle">Сейчас: ${status.icon} ${esc(status.text)}</div>
                <div class="nanny-text">
                    На сколько приостановить наблюдение? Агент получит команду сразу
                    (или при следующем выходе на связь).
                </div>
            </div>
            <div class="nanny-grid-3">
                <button class="nanny-btn nanny-btn-secondary" data-pause="15">15 мин</button>
                <button class="nanny-btn nanny-btn-secondary" data-pause="30">30 мин</button>
                <button class="nanny-btn nanny-btn-secondary" data-pause="60">60 мин</button>
            </div>
            <div class="nanny-buttons">
                <button id="nannyPauseTomorrow" class="nanny-btn nanny-btn-secondary">🗓 До завтра (07:00)</button>
                <button id="nannyPauseOff" class="nanny-btn nanny-btn-danger">⏹ Выключить наблюдение</button>
                ${paused ? `<button id="nannyPauseResume" class="nanny-btn nanny-btn-primary">▶️ Возобновить сейчас</button>` : ''}
                <button id="nannyPauseBack" class="nanny-btn nanny-btn-secondary">⬅️ Назад</button>
            </div>
        </div>`);

    document.querySelectorAll('[data-pause]').forEach((btn) => {
        btn.onclick = () => {
            const minutes = Number(btn.dataset.pause);
            applyPause(btn, minutes, `⏸ Пауза на ${minutes} мин`);
        };
    });
    bindClick('nannyPauseTomorrow', (btn) => {
        applyPause(btn, minutesUntilTomorrowMsk(), '⏸ Пауза до завтра 07:00');
    });
    bindClick('nannyPauseOff', (btn) => {
        if (!window.confirm('Выключить наблюдение до ручного включения?')) return;
        applyPause(btn, null, '⏹ Наблюдение выключено до ручного включения');
    });
    bindClick('nannyPauseResume', (btn) => resumeDevice(btn));
    bindClick('nannyPauseBack', () => {
        if (state.device) Nanny.showDevice(state.device.id, state.device);
        else Nanny.open();
    });
}

async function applyPause(btn, minutes, notice) {
    const device = state.device;
    if (!device) return;
    await runAction(btn, '⏳ Применение...', async () => {
        const data = await NannyApi.pauseDevice(device.id, minutes);
        state.navToken += 1;
        state.device = data.device;
        syncDevice(data.device);
        renderDevice(data.device);
        showToast(notice);
    });
}

// ---------- События ----------

function renderEventCard(event) {
    const severityKey = SEVERITIES[event.severity] ? event.severity : 'info';
    const icon = eventIcon(event);
    const delivery = eventDelivery(event);
    const details = [];
    if (event.process || event.window_title) {
        const bits = [];
        if (event.process) bits.push(`<code>${esc(event.process)}</code>`);
        if (event.window_title) bits.push(`«${esc(event.window_title)}»`);
        details.push(`<div class="nanny-event-detail">🖥 ${bits.join(' — ')}</div>`);
    }
    const meta = [];
    if (event.video_title) meta.push(`🎬 ${esc(event.video_title)}`);
    if (event.domain || event.url) meta.push(`🔗 ${esc(event.domain || event.url)}`);
    if (event.duration_s) meta.push(`⏱ ${esc(formatDuration(event.duration_s))}`);
    if (meta.length) details.push(`<div class="nanny-event-detail">${meta.join(' · ')}</div>`);

    return `
        <div class="nanny-card nanny-event nanny-event-${event.kind === 'tamper' ? 'tamper' : severityKey}">
            <div class="nanny-event-head">
                <div class="nanny-event-title">${icon} ${esc(eventTitle(event))}</div>
                <div class="nanny-event-time">${esc(formatShortDateTime(event.ts))}</div>
            </div>
            ${details.join('')}
            <div class="nanny-event-foot">
                <span class="nanny-event-sev">${esc(SEVERITIES[severityKey].label)}</span>
                <span class="nanny-delivery nanny-delivery-${delivery.cls}">${esc(delivery.text)}</span>
            </div>
        </div>`;
}

function renderEvents() {
    setHeader('🛡 Удаленный контроль');
    const device = state.device;
    if (!device) return Nanny.open();
    const { items, total, offset, today } = state.events;
    const title = `📜 События · ${esc(device.name)}${today ? ' · за сегодня' : ''}`;
    const hasPrev = offset > 0;
    const hasNext = offset + PAGE_SIZE < total;

    let listHtml;
    if (!items.length) {
        const emptyText = total === 0
            ? (today ? 'Событий за сегодня нет.' : 'Событий нет.')
            : 'На этой странице событий нет.';
        listHtml = `<div class="nanny-card"><div class="nanny-text">${emptyText}</div></div>`;
    } else {
        listHtml = `
            <div class="nanny-hint">Показано ${offset + 1}–${offset + items.length} из ${total}</div>
            ${items.map(renderEventCard).join('')}`;
    }

    mount(`
        <div class="nanny-wrap">
            <div class="nanny-section-title">${title}</div>
            <div class="nanny-grid-2">
                <button id="nannyEventsFilter" class="nanny-btn nanny-btn-secondary">
                    ${today ? '📅 Все последние' : '📅 За сегодня'}
                </button>
                <button id="nannyEventsRefresh" class="nanny-btn nanny-btn-secondary">🔄 Обновить</button>
            </div>
            <div class="nanny-list">${listHtml}</div>
            ${hasPrev || hasNext
                ? `<div class="nanny-grid-2">
                    ${hasPrev ? `<button id="nannyEventsPrev" class="nanny-btn nanny-btn-secondary">⬅️ Новее</button>` : '<span></span>'}
                    ${hasNext ? `<button id="nannyEventsNext" class="nanny-btn nanny-btn-secondary">Ещё ➡️</button>` : ''}
                </div>`
                : ''}
            <div class="nanny-buttons">
                <button id="nannyEventsBack" class="nanny-btn nanny-btn-secondary">⬅️ К устройству</button>
            </div>
        </div>`);

    bindClick('nannyEventsFilter', () => Nanny.showEvents(0, !today));
    bindClick('nannyEventsRefresh', () => Nanny.showEvents(offset, today));
    bindClick('nannyEventsPrev', () => Nanny.showEvents(Math.max(0, offset - PAGE_SIZE), today));
    bindClick('nannyEventsNext', () => Nanny.showEvents(offset + PAGE_SIZE, today));
    bindClick('nannyEventsBack', () => Nanny.showDevice(device.id, device));
}

// ---------- Правила: список и карточка ----------

function renderRules() {
    setHeader('🛡 Удаленный контроль');
    const device = state.device;
    if (!device) return Nanny.open();
    const rules = state.rules;

    const items = rules.map((rule) => {
        const severity = SEVERITIES[rule.severity] || SEVERITIES.info;
        return `
            <button class="nanny-rule-item${rule.enabled ? '' : ' nanny-dim'}" data-rule-id="${rule.id}">
                <span class="nanny-rule-item-head">
                    <span class="nanny-rule-item-name">${rule.enabled ? '✅' : '⏸'} ${severity.icon} ${esc(rule.name)}</span>
                    <span class="nanny-chevron">›</span>
                </span>
                <span class="nanny-rule-item-line">${rule.enabled ? 'включено' : 'выключено'} · ${esc(humanizeMatch(rule.match))}</span>
                <span class="nanny-rule-item-line">🗓 ${esc(humanizeSchedule(rule.schedule))}</span>
            </button>`;
    }).join('');

    mount(`
        <div class="nanny-wrap">
            <div class="nanny-section-title">⚙️ Правила · ${esc(device.name)}</div>
            ${rules.length
                ? `<div class="nanny-list">${items}</div>`
                : `<div class="nanny-card"><div class="nanny-text">Правил пока нет. Создайте первое — например, «YouTube — видео».</div></div>`}
            <div class="nanny-buttons">
                <button id="nannyNewRuleBtn" class="nanny-btn nanny-btn-primary">➕ Новое правило</button>
                <button id="nannyRulesRefresh" class="nanny-btn nanny-btn-secondary">🔄 Обновить</button>
                <button id="nannyRulesBack" class="nanny-btn nanny-btn-secondary">⬅️ К устройству</button>
            </div>
        </div>`);

    document.querySelectorAll('.nanny-rule-item').forEach((btn) => {
        btn.onclick = () => Nanny.showRule(Number(btn.dataset.ruleId));
    });
    bindClick('nannyNewRuleBtn', () => Nanny.startWizard());
    bindClick('nannyRulesRefresh', () => Nanny.showRules());
    bindClick('nannyRulesBack', () => Nanny.showDevice(device.id, device));
}

function renderRule() {
    setHeader('🛡 Удаленный контроль');
    const device = state.device;
    const rule = state.rule;
    if (!device) return Nanny.open();
    if (!rule) return Nanny.showRules();
    const severity = SEVERITIES[rule.severity] || SEVERITIES.info;

    const rows = [
        infoRow('Устройство', esc(device.name)),
        infoRow('Статус', rule.enabled ? '✅ включено' : '⏸ выключено'),
        infoRow('Важность', `${severity.icon} ${esc(severity.label)}`),
        infoRow('Приоритет', esc(String(rule.priority ?? 0))),
        infoRow('Условие', esc(humanizeMatch(rule.match))),
        infoRow('Когда', esc(humanizeSchedule(rule.schedule))),
        infoRow('Действия', esc(humanizeActions(rule.actions)))
    ].join('');

    mount(`
        <div class="nanny-wrap">
            <div class="nanny-card">
                <div class="nanny-title">${severity.icon} ${esc(rule.name)}</div>
                <div class="nanny-divider"></div>
                ${rows}
            </div>
            <div class="nanny-buttons">
                <button id="nannyRuleToggle" class="nanny-btn nanny-btn-primary">
                    ${rule.enabled ? '⏸ Выключить' : '▶️ Включить'}
                </button>
                <button id="nannyRuleEdit" class="nanny-btn nanny-btn-secondary">✏️ Редактировать</button>
                <button id="nannyRuleSchedule" class="nanny-btn nanny-btn-secondary">🗓 Расписание</button>
                <button id="nannyRuleDelete" class="nanny-btn nanny-btn-danger">🗑 Удалить</button>
            </div>
            <div class="nanny-buttons">
                <button id="nannyRuleRefresh" class="nanny-btn nanny-btn-secondary">🔄 Обновить</button>
                <button id="nannyRuleBack" class="nanny-btn nanny-btn-secondary">⬅️ К правилам</button>
            </div>
        </div>`);

    bindClick('nannyRuleToggle', (btn) => runAction(btn, '⏳...', async () => {
        const data = await NannyApi.updateRule(device.id, rule.id, { enabled: !rule.enabled });
        state.navToken += 1;
        state.rule = data.rule;
        upsertRule(data.rule);
        renderRule();
        showToast(data.rule.enabled ? '▶️ Правило включено' : '⏸ Правило выключено');
    }));
    bindClick('nannyRuleEdit', () => Nanny.showRuleEditor(rule.id));
    bindClick('nannyRuleSchedule', () => Nanny.showScheduleEditor(rule.id));
    bindClick('nannyRuleDelete', () => Nanny.showDeleteConfirm(rule.id));
    bindClick('nannyRuleRefresh', () => Nanny.showRule(rule.id));
    bindClick('nannyRuleBack', () => Nanny.showRules());
}

function renderDeleteConfirm(rule) {
    setHeader('🛡 Удаленный контроль');
    mount(`
        <div class="nanny-wrap">
            <div class="nanny-card">
                <div class="nanny-title">🗑 Удалить правило?</div>
                <div class="nanny-text">«${esc(rule.name)}»</div>
                <div class="nanny-hint">Агент перестанет его отслеживать. Действие нельзя отменить.</div>
            </div>
            <div class="nanny-buttons">
                <button id="nannyDeleteYes" class="nanny-btn nanny-btn-danger">✅ Да, удалить</button>
                <button id="nannyDeleteNo" class="nanny-btn nanny-btn-secondary">⬅️ Отмена</button>
            </div>
        </div>`);
    bindClick('nannyDeleteNo', () => Nanny.showRule(rule.id));
    bindClick('nannyDeleteYes', (btn) => runAction(btn, '⏳ Удаление...', async () => {
        await NannyApi.deleteRule(state.device.id, rule.id);
        state.navToken += 1;
        state.rule = null;
        state.rules = state.rules.filter((item) => item.id !== rule.id);
        await Nanny.showRules();
        showToast('🗑 Правило удалено');
    }));
}

// ---------- Мастер создания правила ----------

function renderWizard() {
    setHeader('🛡 Удаленный контроль');
    const wizard = state.wizard;
    if (!wizard) return Nanny.showRules();
    const draft = wizard.draft;
    const errorHtml = `<div id="nannyWizardError" class="nanny-error">${esc(wizard.error || '')}</div>`;

    const titles = {
        name: 'Как назвать правило?',
        template: 'Что отслеживать?',
        process: 'Что отслеживать?',
        window: 'Что отслеживать?',
        severity: 'Насколько важное событие?',
        schedule: 'Когда правило должно срабатывать?'
    };
    const stepNumber =
        wizard.step === 'name' ? 1
            : ['template', 'process', 'window'].includes(wizard.step) ? 2
                : wizard.step === 'severity' ? 3 : 4;

    let content = '';
    let buttons = '';
    const backAndCancel =
        `<button id="nannyWizardBack" class="nanny-btn nanny-btn-secondary">⬅️ Назад</button>
         <button id="nannyWizardCancel" class="nanny-btn nanny-btn-secondary">✖️ Отмена</button>`;

    if (wizard.step === 'name') {
        content = `
            <form id="nannyWizardForm" class="nanny-form" novalidate>
                <label class="nanny-label" for="nannyWizardName">Название правила</label>
                <input id="nannyWizardName" class="nanny-input" type="text" maxlength="100"
                       autocomplete="off" placeholder="YouTube — видео" value="${esc(draft.name)}">
                <div class="nanny-hint">Например: «YouTube — видео» или «Steam — игры».</div>
                ${errorHtml}
                <button type="submit" class="nanny-btn nanny-btn-primary">Далее →</button>
            </form>`;
        buttons = `<button id="nannyWizardCancel" class="nanny-btn nanny-btn-secondary">✖️ Отмена</button>`;
    } else if (wizard.step === 'template') {
        content = `
            <div class="nanny-tiles">
                ${Object.entries(RULE_TEMPLATES).map(([key, tpl]) => `
                    <button type="button" class="nanny-tile" data-template="${key}">
                        <span class="nanny-tile-title">${tpl.icon} ${esc(tpl.label)}</span>
                        <span class="nanny-tile-desc">${esc(tpl.description)}</span>
                    </button>`).join('')}
            </div>`;
        buttons = backAndCancel;
    } else if (wizard.step === 'process') {
        content = `
            <form id="nannyWizardForm" class="nanny-form" novalidate>
                <label class="nanny-label" for="nannyWizardProcess">Имена процессов через запятую</label>
                <input id="nannyWizardProcess" class="nanny-input" type="text" autocomplete="off"
                       placeholder="steam.exe, game.exe" value="${esc(draft.processText)}">
                <div class="nanny-hint">Пример: <code>steam.exe, game.exe</code>. До 50 процессов.</div>
                ${errorHtml}
                <button type="submit" class="nanny-btn nanny-btn-primary">Далее →</button>
            </form>`;
        buttons = backAndCancel;
    } else if (wizard.step === 'window') {
        content = `
            <form id="nannyWizardForm" class="nanny-form" novalidate>
                <label class="nanny-label" for="nannyWizardWindow">Фрагмент заголовка окна</label>
                <input id="nannyWizardWindow" class="nanny-input" type="text" maxlength="200"
                       autocomplete="off" placeholder="YouTube" value="${esc(draft.windowText)}">
                <div class="nanny-hint">Например: <code>YouTube</code> или <code>Steam</code>. Спецсимволы экранируются автоматически.</div>
                ${errorHtml}
                <button type="submit" class="nanny-btn nanny-btn-primary">Далее →</button>
            </form>`;
        buttons = backAndCancel;
    } else if (wizard.step === 'severity') {
        content = `
            <div class="nanny-tiles">
                ${Object.entries(SEVERITIES).map(([key, severity]) => `
                    <button type="button" class="nanny-tile" data-severity="${key}">
                        <span class="nanny-tile-title">${severity.icon} ${esc(severity.label)}</span>
                        <span class="nanny-tile-desc">${esc(severity.description)}</span>
                    </button>`).join('')}
            </div>`;
        buttons = backAndCancel;
    } else {
        content = `
            <div class="nanny-tiles">
                ${Object.entries(SCHEDULE_PRESETS).map(([key, preset]) => `
                    <button type="button" class="nanny-tile" data-preset="${key}">
                        <span class="nanny-tile-title">${esc(preset.label)}</span>
                        <span class="nanny-tile-desc">${esc(humanizeSchedule(preset.schedule))}</span>
                    </button>`).join('')}
            </div>
            ${errorHtml}`;
        buttons = backAndCancel;
    }

    const extra = [];
    if (wizard.step === 'template' && draft.name) {
        extra.push(`<div class="nanny-subtitle">${esc(draft.name)}</div>`);
    }
    if (wizard.step === 'severity') {
        extra.push(`<div class="nanny-hint">Условие: ${esc(humanizeMatch(draft.match))}</div>`);
    }
    if (wizard.step === 'schedule') {
        const severity = SEVERITIES[draft.severity] || SEVERITIES.info;
        extra.push(`
            <div class="nanny-hint">
                Условие: ${esc(humanizeMatch(draft.match))}<br>
                Важность: ${severity.icon} ${esc(severity.label)}
            </div>`);
    }

    mount(`
        <div class="nanny-wrap">
            <div class="nanny-card">
                <div class="nanny-steps">➕ Новое правило · шаг ${stepNumber}/4</div>
                <div class="nanny-progress"><div class="nanny-progress-bar" style="width: ${stepNumber * 25}%"></div></div>
                <div class="nanny-title">${esc(titles[wizard.step])}</div>
                ${extra.join('')}
                ${content}
            </div>
            <div class="nanny-buttons">${buttons}</div>
        </div>`);

    bindClick('nannyWizardCancel', () => cancelWizard());
    bindClick('nannyWizardBack', () => wizardBack());

    const form = document.getElementById('nannyWizardForm');
    if (form) form.onsubmit = (event) => handleWizardSubmit(event);

    document.querySelectorAll('[data-template]').forEach((btn) => {
        btn.onclick = () => {
            const key = btn.dataset.template;
            const tpl = RULE_TEMPLATES[key];
            if (!tpl || !state.wizard) return;
            state.wizard.error = '';
            state.wizard.draft.template = key;
            if (key === 'process') {
                state.wizard.step = 'process';
                renderWizard();
                return;
            }
            if (key === 'window') {
                state.wizard.step = 'window';
                renderWizard();
                return;
            }
            state.wizard.draft.match = JSON.parse(JSON.stringify(tpl.match));
            state.wizard.step = 'severity';
            renderWizard();
        };
    });

    document.querySelectorAll('[data-severity]').forEach((btn) => {
        btn.onclick = () => {
            const key = btn.dataset.severity;
            if (!state.wizard || !SEVERITIES[key]) return;
            state.wizard.error = '';
            state.wizard.draft.severity = key;
            state.wizard.step = 'schedule';
            renderWizard();
        };
    });

    document.querySelectorAll('[data-preset]').forEach((btn) => {
        btn.onclick = () => submitWizard(btn.dataset.preset, btn);
    });
}

function focusWizardInput() {
    const input = document.querySelector('#nannyWizardForm .nanny-input');
    if (input) input.focus();
}

function handleWizardSubmit(event) {
    event.preventDefault();
    const wizard = state.wizard;
    if (!wizard) return;
    const draft = wizard.draft;

    if (wizard.step === 'name') {
        const value = document.getElementById('nannyWizardName')?.value ?? '';
        try {
            draft.name = validateRuleName(value);
        } catch (error) {
            wizard.error = error.message;
            const errEl = document.getElementById('nannyWizardError');
            if (errEl) errEl.textContent = wizard.error;
            focusWizardInput();
            return;
        }
        wizard.error = '';
        wizard.step = 'template';
        renderWizard();
        return;
    }

    if (wizard.step === 'process') {
        const value = document.getElementById('nannyWizardProcess')?.value ?? '';
        draft.processText = value;
        try {
            draft.match = { process: parseProcessList(value) };
        } catch (error) {
            wizard.error = error.message;
            const errEl = document.getElementById('nannyWizardError');
            if (errEl) errEl.textContent = wizard.error;
            focusWizardInput();
            return;
        }
        wizard.error = '';
        wizard.draft.template = 'process';
        wizard.step = 'severity';
        renderWizard();
        return;
    }

    if (wizard.step === 'window') {
        const value = document.getElementById('nannyWizardWindow')?.value ?? '';
        draft.windowText = value;
        try {
            draft.match = buildWindowMatch(value);
        } catch (error) {
            wizard.error = error.message;
            const errEl = document.getElementById('nannyWizardError');
            if (errEl) errEl.textContent = wizard.error;
            focusWizardInput();
            return;
        }
        wizard.error = '';
        wizard.draft.template = 'window';
        wizard.step = 'severity';
        renderWizard();
    }
}

function wizardBack() {
    const wizard = state.wizard;
    if (!wizard) return;
    wizard.error = '';
    if (wizard.step === 'name') {
        cancelWizard();
        return;
    }
    if (wizard.step === 'template') {
        wizard.step = 'name';
    } else if (wizard.step === 'process' || wizard.step === 'window') {
        wizard.step = 'template';
    } else if (wizard.step === 'severity') {
        const template = wizard.draft.template;
        wizard.step = template === 'process' ? 'process' : template === 'window' ? 'window' : 'template';
    } else if (wizard.step === 'schedule') {
        wizard.step = 'severity';
    }
    renderWizard();
}

function cancelWizard() {
    state.wizard = null;
    Nanny.showRules();
}

function submitWizard(presetKey, btn) {
    const wizard = state.wizard;
    const device = state.device;
    const preset = SCHEDULE_PRESETS[presetKey];
    if (!wizard || !device || !preset || btn.disabled) return;

    let payload;
    try {
        payload = buildRulePayload({
            name: wizard.draft.name,
            match: wizard.draft.match,
            severity: wizard.draft.severity,
            schedule: preset.schedule
        });
    } catch (error) {
        wizard.error = error.message || 'Проверьте параметры правила';
        renderWizard();
        return;
    }

    btn.disabled = true;
    btn.textContent = '⏳ Создание правила...';
    (async () => {
        try {
            const data = await NannyApi.createRule(device.id, payload);
            state.navToken += 1;
            state.rule = data.rule;
            upsertRule(data.rule);
            state.wizard = null;
            renderRule();
            showToast(`✅ Правило «${clipText(data.rule.name, 40)}» создано`);
        } catch (error) {
            console.error('StrictNanny create rule error:', error);
            if (state.wizard === wizard) {
                wizard.error = error.message || 'Не удалось создать правило';
                renderWizard();
            }
            showToast(`❌ ${error.message || 'Не удалось создать правило'}`, 'error');
        }
    })();
}

// ---------- Расписание ----------

function renderScheduleList() {
    setHeader('🛡 Удаленный контроль');
    const device = state.device;
    if (!device) return Nanny.open();
    const rules = state.rules;

    const items = rules.map((rule) => {
        const severity = SEVERITIES[rule.severity] || SEVERITIES.info;
        return `
            <button class="nanny-rule-item" data-sched-rule="${rule.id}">
                <span class="nanny-rule-item-head">
                    <span class="nanny-rule-item-name">🗓 ${severity.icon} ${esc(rule.name)}</span>
                    <span class="nanny-chevron">›</span>
                </span>
                <span class="nanny-rule-item-line">${esc(humanizeSchedule(rule.schedule))}</span>
            </button>`;
    }).join('');

    mount(`
        <div class="nanny-wrap">
            <div class="nanny-section-title">🗓 Расписание · ${esc(device.name)}</div>
            ${rules.length
                ? `<div class="nanny-list">${items}</div><div class="nanny-hint">Выберите правило, чтобы настроить дни и время.</div>`
                : `<div class="nanny-card"><div class="nanny-text">Правил пока нет — сначала создайте правило.</div></div>`}
            <div class="nanny-buttons">
                ${rules.length ? '' : `<button id="nannySchedNew" class="nanny-btn nanny-btn-primary">➕ Новое правило</button>`}
                <button id="nannySchedRefresh" class="nanny-btn nanny-btn-secondary">🔄 Обновить</button>
                <button id="nannySchedBack" class="nanny-btn nanny-btn-secondary">⬅️ К устройству</button>
            </div>
        </div>`);

    document.querySelectorAll('[data-sched-rule]').forEach((btn) => {
        btn.onclick = () => Nanny.showScheduleEditor(Number(btn.dataset.schedRule));
    });
    bindClick('nannySchedNew', () => Nanny.startWizard());
    bindClick('nannySchedRefresh', () => Nanny.showScheduleList());
    bindClick('nannySchedBack', () => Nanny.showDevice(device.id, device));
}

function renderScheduleEditor() {
    setHeader('🛡 Удаленный контроль');
    const schedule = state.schedule;
    const device = state.device;
    if (!schedule || !device) return Nanny.open();
    const rule = state.rules.find((item) => item.id === schedule.ruleId)
        || (state.rule && state.rule.id === schedule.ruleId ? state.rule : null);
    if (!rule) return Nanny.showScheduleList();

    const payload = buildSchedulePayload(schedule.days, schedule.windows);
    const selected = new Set(schedule.days);
    const dayButtons = [1, 2, 3, 4, 5, 6, 7].map((day) => {
        const active = selected.has(day);
        return `
            <button type="button" class="nanny-day-btn${active ? ' nanny-day-selected' : ''}"
                    data-day="${day}" aria-pressed="${active ? 'true' : 'false'}">
                ${active ? '✓ ' : ''}${DAYS_SHORT[day]}
            </button>`;
    }).join('');

    mount(`
        <div class="nanny-wrap">
            <div class="nanny-card">
                <div class="nanny-title">🗓 ${esc(rule.name)}</div>
                <div class="nanny-preview">
                    <span class="nanny-info-label">Итог</span>
                    <span class="nanny-preview-value" id="nannySchedPreview">${esc(humanizeSchedule(payload))}</span>
                </div>
                <div class="nanny-hint">
                    Нажимайте на дни, чтобы переключить. Если дни не выбраны, правило
                    работает ежедневно (или всегда, если нет окон).
                </div>
            </div>
            <div class="nanny-card">
                <div class="nanny-label">Дни недели</div>
                <div class="nanny-days-grid">${dayButtons}</div>
                <div class="nanny-grid-2 nanny-sched-presets">
                    <button type="button" id="nannySchedAlways" class="nanny-btn nanny-btn-secondary">♾ Всегда</button>
                    <button type="button" id="nannySchedAllday" class="nanny-btn nanny-btn-secondary">🕐 Весь день</button>
                </div>
            </div>
            <div class="nanny-card">
                <label class="nanny-label" for="nannySchedWindows">Окна времени</label>
                <input id="nannySchedWindows" class="nanny-input" type="text" autocomplete="off"
                       placeholder="08:00-14:00, 15:00-21:00" value="${esc(schedule.windowsText)}">
                <div class="nanny-hint">Формат ЧЧ:ММ-ЧЧ:ММ через запятую, до 8 интервалов. Пусто — весь день.</div>
                <div id="nannySchedError" class="nanny-error">${esc(schedule.error || '')}</div>
                <button type="button" id="nannySchedApply" class="nanny-btn nanny-btn-secondary">✏️ Применить окна</button>
            </div>
            <div class="nanny-buttons">
                <button type="button" id="nannySchedSave" class="nanny-btn nanny-btn-primary">✅ Сохранить</button>
                <button type="button" id="nannySchedCancel" class="nanny-btn nanny-btn-secondary">⬅️ Назад</button>
            </div>
        </div>`);

    const input = document.getElementById('nannySchedWindows');
    if (input) {
        input.oninput = () => {
            const current = state.schedule;
            if (!current) return;
            current.windowsText = input.value;
            try {
                const windows = parseWindowsInput(input.value);
                current.windows = windows;
                current.error = '';
                const errEl = document.getElementById('nannySchedError');
                if (errEl) errEl.textContent = '';
                const preview = document.getElementById('nannySchedPreview');
                if (preview) {
                    preview.textContent = humanizeSchedule(
                        buildSchedulePayload(current.days, windows)
                    );
                }
            } catch (error) {
                // промежуточный ввод — проверим при «Применить окна» / «Сохранить»
            }
        };
    }

    const applyWindowsInput = ({ format = false, notify = false } = {}) => {
        const current = state.schedule;
        if (!current) return false;
        const field = document.getElementById('nannySchedWindows');
        const raw = field ? field.value : current.windowsText;
        current.windowsText = raw;
        try {
            const windows = parseWindowsInput(raw);
            current.windows = windows;
            current.error = '';
            if (format) current.windowsText = formatWindows(windows);
            if (notify) {
                showToast(
                    windows.length ? '🕐 Окна применены' : '🕐 Весь день (без окон)',
                    'info'
                );
            }
            return true;
        } catch (error) {
            current.error = error.message || 'Неверный формат окон';
            return false;
        }
    };

    document.querySelectorAll('[data-day]').forEach((btn) => {
        btn.onclick = () => {
            const current = state.schedule;
            if (!current) return;
            applyWindowsInput();
            const day = Number(btn.dataset.day);
            const days = new Set(current.days);
            if (days.has(day)) days.delete(day);
            else days.add(day);
            current.days = [...days].sort((a, b) => a - b);
            renderScheduleEditor();
        };
    });

    bindClick('nannySchedAlways', () => {
        if (!state.schedule) return;
        state.schedule.days = [];
        state.schedule.windows = [];
        state.schedule.windowsText = '';
        state.schedule.error = '';
        renderScheduleEditor();
    });

    bindClick('nannySchedAllday', () => {
        if (!state.schedule) return;
        state.schedule.windows = [];
        state.schedule.windowsText = '';
        state.schedule.error = '';
        renderScheduleEditor();
    });

    bindClick('nannySchedApply', () => {
        if (!state.schedule) return;
        if (applyWindowsInput({ format: true, notify: true })) {
            renderScheduleEditor();
            return;
        }
        const errEl = document.getElementById('nannySchedError');
        if (errEl) errEl.textContent = state.schedule.error;
        const field = document.getElementById('nannySchedWindows');
        if (field) field.focus();
        showToast(`❌ ${state.schedule.error}`, 'error');
    });

    bindClick('nannySchedSave', (btn) => runAction(btn, '⏳ Сохранение...', async () => {
        if (!state.schedule) return;
        if (!applyWindowsInput({ format: true })) {
            renderScheduleEditor();
            const field = document.getElementById('nannySchedWindows');
            if (field) field.focus();
            showToast(`❌ ${state.schedule.error}`, 'error');
            return;
        }
        const schedulePayload = buildSchedulePayload(state.schedule.days, state.schedule.windows);
        const data = await NannyApi.updateRule(device.id, state.schedule.ruleId, { schedule: schedulePayload });
        state.navToken += 1;
        state.rule = data.rule;
        upsertRule(data.rule);
        state.schedule = null;
        renderRule();
        showToast('✅ Расписание сохранено');
    }));

    bindClick('nannySchedCancel', () => {
        const schedule = state.schedule;
        if (!schedule) return;
        const currentPayload = buildSchedulePayload(schedule.days, schedule.windows);
        const dirty = JSON.stringify(currentPayload) !== JSON.stringify(schedule.originalPayload)
            || schedule.windowsText.trim() !== formatWindows(schedule.windows);
        if (dirty && !window.confirm('Есть несохранённые изменения расписания. Выйти без сохранения?')) {
            return;
        }
        const ruleId = schedule.ruleId;
        state.schedule = null;
        Nanny.showRule(ruleId);
    });
}

// ---------- Отвязка устройства ----------

function renderDeleteDeviceConfirm() {
    setHeader('🛡 Удаленный контроль');
    const device = state.device;
    if (!device) return Nanny.open();
    mount(`
        <div class="nanny-wrap">
            <div class="nanny-card">
                <div class="nanny-title">🗑 Отвязать ПК?</div>
                <div class="nanny-text">«${esc(device.name)}»</div>
                <div class="nanny-hint">
                    Будут удалены правила, события и команды этого ПК, а также неиспользованные
                    ключи привязки. Агент на компьютере перестанет подключаться к серверу.
                    Действие нельзя отменить — для возврата понадобится новый ключ привязки.
                </div>
            </div>
            <div class="nanny-buttons">
                <button id="nannyDeviceDeleteYes" class="nanny-btn nanny-btn-danger">✅ Да, отвязать</button>
                <button id="nannyDeviceDeleteNo" class="nanny-btn nanny-btn-secondary">⬅️ Отмена</button>
            </div>
        </div>`);
    bindClick('nannyDeviceDeleteNo', () => Nanny.showDevice(device.id, device));
    bindClick('nannyDeviceDeleteYes', (btn) => runAction(btn, '⏳ Отвязка...', async () => {
        await NannyApi.deleteDevice(device.id);
        state.navToken += 1;
        state.device = null;
        state.rule = null;
        state.rules = [];
        state.deviceList = state.deviceList.filter((item) => item.id !== device.id);
        if (state.deviceList.length) renderDevicesList();
        else renderEntry();
        showToast('🗑 Устройство отвязано');
    }));
}

// ---------- Отчёт за день ----------

function renderReport() {
    setHeader('🛡 Удаленный контроль');
    const device = state.device;
    const report = state.report;
    if (!device) return Nanny.open();
    if (!report) return Nanny.showReport();

    const sev = report.severity_counts || {};
    const rules = Array.isArray(report.rules) ? report.rules : [];
    const processes = Array.isArray(report.processes) ? report.processes : [];
    const domains = Array.isArray(report.domains) ? report.domains : [];
    const videos = Array.isArray(report.videos) ? report.videos : [];

    const rulesHtml = rules.length
        ? `<div class="nanny-list">${rules.map((rule) => `
            <div class="nanny-card">
                <div class="nanny-event-head">
                    <div class="nanny-event-title">${esc(rule.name || 'StrictNanny')}</div>
                    <div class="nanny-event-time">${esc(String(rule.count ?? 0))} соб.</div>
                </div>
                <div class="nanny-event-detail">⏱ ${esc(formatDuration(rule.duration_s || 0))}</div>
            </div>`).join('')}</div>`
        : '<div class="nanny-hint">За этот день событий нет.</div>';

    const topList = (items, icon) => items.length
        ? `<div class="nanny-list">${items.map((item) => `
            <div class="nanny-info-row">
                <span class="nanny-info-value">${icon} ${esc(item.name)}</span>
                <span class="nanny-info-label">${esc(String(item.count))}</span>
            </div>`).join('')}</div>`
        : '<div class="nanny-hint">Нет данных.</div>';

    mount(`
        <div class="nanny-wrap">
            <div class="nanny-section-title">📊 Отчёт за день · ${esc(device.name)}</div>
            <div class="nanny-card">
                <label class="nanny-label" for="nannyReportDate">День (МСК)</label>
                <div class="nanny-grid-2">
                    <input id="nannyReportDate" class="nanny-input" type="date" value="${esc(report.date || mskToday())}">
                    <button id="nannyReportApply" class="nanny-btn nanny-btn-secondary">Показать</button>
                </div>
            </div>
            <div class="nanny-card">
                <div class="nanny-title">Итого</div>
                ${infoRow('Всего событий', esc(String(report.total_events ?? 0)))}
                ${infoRow('Тревога', esc(String(sev.alert ?? 0)))}
                ${infoRow('Предупреждение', esc(String(sev.warn ?? 0)))}
                ${infoRow('Инфо', esc(String(sev.info ?? 0)))}
                ${infoRow('Проверка защиты', esc(String(report.tamper_count ?? 0)))}
                ${Number(report.total_events) > Number(report.aggregated_events)
                    ? `<div class="nanny-hint">Агрегаты учитывают последние ${esc(String(report.aggregated_events))} событий за день.</div>`
                    : ''}
            </div>
            <div class="nanny-card">
                <div class="nanny-title">По правилам</div>
                ${rulesHtml}
            </div>
            <div class="nanny-card">
                <div class="nanny-title">🖥 Программы</div>
                ${topList(processes, '🖥')}
            </div>
            <div class="nanny-card">
                <div class="nanny-title">🔗 Сайты</div>
                ${topList(domains, '🔗')}
            </div>
            <div class="nanny-card">
                <div class="nanny-title">🎬 Видео</div>
                ${topList(videos, '🎬')}
            </div>
            <div class="nanny-buttons">
                <button id="nannyReportRefresh" class="nanny-btn nanny-btn-secondary">🔄 Обновить</button>
                <button id="nannyReportBack" class="nanny-btn nanny-btn-secondary">⬅️ К устройству</button>
            </div>
        </div>`);

    bindClick('nannyReportApply', () => {
        const value = document.getElementById('nannyReportDate')?.value;
        if (!value) {
            showToast('Выберите дату', 'error');
            return;
        }
        Nanny.showReport(value);
    });
    bindClick('nannyReportRefresh', () => Nanny.showReport(report.date));
    bindClick('nannyReportBack', () => Nanny.showDevice(device.id, device));
}

// ---------- Настройки устройства ----------

function readNumberField(id, label, min, max, integer = false) {
    const raw = document.getElementById(id)?.value ?? '';
    const value = Number(String(raw).trim().replace(',', '.'));
    if (!Number.isFinite(value) || value < min || value > max || (integer && !Number.isInteger(value))) {
        const range = integer ? `целое от ${min} до ${max}` : `от ${min} до ${max}`;
        throw new Error(`${label}: нужно ${range}`);
    }
    return value;
}

function renderSettings(settings, configVersion) {
    setHeader('🛡 Удаленный контроль');
    const device = state.device;
    if (!device || !settings) return Nanny.open();
    const screenshot = settings.screenshot || {};
    const mode = screenshot.mode || 'window_monitor';

    mount(`
        <div class="nanny-wrap">
            <div class="nanny-form-wrap">
                <div class="nanny-section-title">⚙️ Настройки · ${esc(device.name)}</div>
                <div class="nanny-hint">Версия конфига: ${esc(String(configVersion ?? device.config_version ?? '—'))}. Изменения применятся на ПК при следующем подключении.</div>
            </div>
            <form id="nannySettingsForm" class="nanny-card nanny-form" novalidate>
                <label class="nanny-label" for="nannySetHotkey">Хоткей вызова агента</label>
                <input id="nannySetHotkey" class="nanny-input" type="text" maxlength="64"
                       autocomplete="off" value="${esc(settings.hotkey || '')}">
                <div class="nanny-hint">Например: <code>ctrl+alt+shift+y</code></div>

                <div class="nanny-divider"></div>
                <label class="nanny-label" for="nannySetHeartbeat">Интервал heartbeat, сек (5–300)</label>
                <input id="nannySetHeartbeat" class="nanny-input" type="number" min="5" max="300" step="1"
                       value="${esc(String(settings.heartbeat_s ?? 30))}">

                <label class="nanny-label" for="nannySetCommandPoll">Опрос команд, сек (1–25)</label>
                <input id="nannySetCommandPoll" class="nanny-input" type="number" min="1" max="25" step="1"
                       value="${esc(String(settings.command_poll_s ?? 25))}">

                <label class="nanny-label" for="nannySetConfigPoll">Опрос конфига, сек (5–300)</label>
                <input id="nannySetConfigPoll" class="nanny-input" type="number" min="5" max="300" step="1"
                       value="${esc(String(settings.config_poll_s ?? 20))}">

                <label class="nanny-label" for="nannySetIdle">Простой без активности, сек (30–86400)</label>
                <input id="nannySetIdle" class="nanny-input" type="number" min="30" max="86400" step="1"
                       value="${esc(String(settings.idle_s ?? 300))}">

                <label class="nanny-label" for="nannySetObserve">Интервал наблюдения, сек (0.25–5)</label>
                <input id="nannySetObserve" class="nanny-input" type="number" min="0.25" max="5" step="0.05"
                       value="${esc(String(settings.observe_interval_s ?? 1))}">

                <div class="nanny-divider"></div>
                <label class="nanny-label" for="nannySetShotMode">Режим скриншотов</label>
                <select id="nannySetShotMode" class="nanny-input">
                    <option value="window_monitor"${mode === 'window_monitor' ? ' selected' : ''}>Окно активного приложения</option>
                    <option value="primary_monitor"${mode === 'primary_monitor' ? ' selected' : ''}>Основной монитор</option>
                </select>

                <label class="nanny-label" for="nannySetShotWidth">Максимальная ширина снимка, px (100–4000)</label>
                <input id="nannySetShotWidth" class="nanny-input" type="number" min="100" max="4000" step="1"
                       value="${esc(String(screenshot.max_width ?? 1280))}">

                <label class="nanny-label" for="nannySetShotQuality">Качество JPEG (20–95)</label>
                <input id="nannySetShotQuality" class="nanny-input" type="number" min="20" max="95" step="1"
                       value="${esc(String(screenshot.quality ?? 70))}">

                <div class="nanny-divider"></div>
                <button id="nannySettingsSave" type="submit" class="nanny-btn nanny-btn-primary">✅ Сохранить настройки</button>
            </form>
            <div class="nanny-buttons">
                <button id="nannySettingsBack" class="nanny-btn nanny-btn-secondary">⬅️ К устройству</button>
            </div>
        </div>`);

    const form = document.getElementById('nannySettingsForm');
    if (form) {
        form.onsubmit = async (event) => {
            event.preventDefault();
            const btn = document.getElementById('nannySettingsSave');
            await runAction(btn, '⏳ Сохранение...', async () => {
                const hotkey = (document.getElementById('nannySetHotkey')?.value ?? '').trim();
                if (!hotkey) throw new Error('Хоткей не должен быть пустым');
                const payload = {
                    hotkey,
                    heartbeat_s: readNumberField('nannySetHeartbeat', 'Heartbeat', 5, 300),
                    command_poll_s: readNumberField('nannySetCommandPoll', 'Опрос команд', 1, 25),
                    config_poll_s: readNumberField('nannySetConfigPoll', 'Опрос конфига', 5, 300),
                    idle_s: readNumberField('nannySetIdle', 'Простой', 30, 86400, true),
                    observe_interval_s: readNumberField('nannySetObserve', 'Интервал наблюдения', 0.25, 5),
                    screenshot: {
                        mode: document.getElementById('nannySetShotMode')?.value || 'window_monitor',
                        max_width: readNumberField('nannySetShotWidth', 'Ширина снимка', 100, 4000, true),
                        quality: readNumberField('nannySetShotQuality', 'Качество', 20, 95, true)
                    }
                };
                const data = await NannyApi.updateSettings(device.id, payload);
                state.navToken += 1;
                state.settings = data.settings;
                if (data.device) {
                    state.device = data.device;
                    syncDevice(data.device);
                }
                renderSettings(data.settings, data.config_version);
                showToast('✅ Настройки сохранены');
            });
        };
    }
    bindClick('nannySettingsBack', () => Nanny.showDevice(device.id, device));
}

// ---------- Полный редактор правила ----------

function parseJsonObject(text, label) {
    let value;
    try {
        value = JSON.parse(text);
    } catch (error) {
        throw new Error(`${label}: некорректный JSON (${error.message})`);
    }
    if (!value || typeof value !== 'object' || Array.isArray(value)) {
        throw new Error(`${label}: нужен JSON-объект`);
    }
    return value;
}

function renderRuleEditor(rule) {
    setHeader('🛡 Удаленный контроль');
    const device = state.device;
    if (!device) return Nanny.open();
    if (!rule) return Nanny.showRules();
    const severity = SEVERITIES[rule.severity] ? rule.severity : 'info';
    const matchText = JSON.stringify(rule.match || {}, null, 2);
    const actionsText = JSON.stringify(rule.actions || {}, null, 2);
    const sevOptions = Object.entries(SEVERITIES).map(([key, item]) =>
        `<option value="${key}"${severity === key ? ' selected' : ''}>${item.icon} ${esc(item.label)}</option>`
    ).join('');

    mount(`
        <div class="nanny-wrap">
            <div class="nanny-section-title">✏️ Правило · ${esc(rule.name)}</div>
            <form id="nannyRuleEditorForm" class="nanny-card nanny-form" novalidate>
                <label class="nanny-label" for="nannyRuleEditName">Название</label>
                <input id="nannyRuleEditName" class="nanny-input" type="text" maxlength="100"
                       autocomplete="off" value="${esc(rule.name || '')}">

                <label class="nanny-checkbox">
                    <input id="nannyRuleEditEnabled" type="checkbox"${rule.enabled ? ' checked' : ''}>
                    <span>Правило включено</span>
                </label>

                <label class="nanny-label" for="nannyRuleEditPriority">Приоритет (0–10000)</label>
                <input id="nannyRuleEditPriority" class="nanny-input" type="number" min="0" max="10000" step="1"
                       value="${esc(String(rule.priority ?? 0))}">

                <label class="nanny-label" for="nannyRuleEditSeverity">Важность</label>
                <select id="nannyRuleEditSeverity" class="nanny-input">${sevOptions}</select>

                <label class="nanny-label" for="nannyRuleEditMatch">Условие match (JSON)</label>
                <textarea id="nannyRuleEditMatch" class="nanny-input nanny-textarea" rows="7"
                          spellcheck="false">${esc(matchText)}</textarea>
                <div class="nanny-hint">Например: <code>{"process":["chrome.exe"]}</code> или
                    <code>{"any_of":[{"url_host":["youtube.com"]},{"window_title_re":"YouTube"}]}</code></div>

                <label class="nanny-label" for="nannyRuleEditActions">Действия actions (JSON)</label>
                <textarea id="nannyRuleEditActions" class="nanny-input nanny-textarea" rows="7"
                          spellcheck="false">${esc(actionsText)}</textarea>
                <div class="nanny-hint">Поля: <code>notify</code>, <code>screenshot</code>,
                    <code>cooldown_s</code>, <code>aggregate_s</code>.</div>

                <div class="nanny-divider"></div>
                <button id="nannyRuleEditSave" type="submit" class="nanny-btn nanny-btn-primary">✅ Сохранить правило</button>
            </form>
            <div class="nanny-buttons">
                <button id="nannyRuleEditSchedule" class="nanny-btn nanny-btn-secondary">🗓 Расписание</button>
                <button id="nannyRuleEditBack" class="nanny-btn nanny-btn-secondary">⬅️ К правилу</button>
            </div>
        </div>`);

    const form = document.getElementById('nannyRuleEditorForm');
    if (form) {
        form.onsubmit = async (event) => {
            event.preventDefault();
            const btn = document.getElementById('nannyRuleEditSave');
            await runAction(btn, '⏳ Сохранение...', async () => {
                const name = validateRuleName(document.getElementById('nannyRuleEditName')?.value ?? '');
                const priority = readNumberField('nannyRuleEditPriority', 'Приоритет', 0, 10000, true);
                const enabled = Boolean(document.getElementById('nannyRuleEditEnabled')?.checked);
                const sev = document.getElementById('nannyRuleEditSeverity')?.value || 'info';
                if (!SEVERITIES[sev]) throw new Error('Выберите важность правила');
                const match = parseJsonObject(
                    document.getElementById('nannyRuleEditMatch')?.value ?? '',
                    'Условие match'
                );
                if (!Object.keys(match).length) throw new Error('Условие match не должно быть пустым');
                const actions = parseJsonObject(
                    document.getElementById('nannyRuleEditActions')?.value ?? '',
                    'Действия actions'
                );
                const data = await NannyApi.updateRule(device.id, rule.id, {
                    name,
                    enabled,
                    priority,
                    severity: sev,
                    match,
                    actions
                });
                state.navToken += 1;
                state.rule = data.rule;
                upsertRule(data.rule);
                renderRule();
                showToast('✅ Правило сохранено');
            });
        };
    }
    bindClick('nannyRuleEditSchedule', () => Nanny.showScheduleEditor(rule.id));
    bindClick('nannyRuleEditBack', () => Nanny.showRule(rule.id));
}

// ---------- Публичные методы ----------

export const Nanny = {
    async open() {
        setHeader('🛡 Удаленный контроль');
        state.wizard = null;
        state.schedule = null;
        if (window.currentUser && !window.currentUser.is_boss) {
            mount(`
                <div class="nanny-wrap">
                    <div class="nanny-card">
                        <div class="nanny-title">⛔ Доступ только для боссов</div>
                        <div class="nanny-text">Раздел «Удаленный контроль» доступен только родителям-боссам.</div>
                    </div>
                    <div class="nanny-buttons">
                        <button id="nannyHomeBtn" class="nanny-btn nanny-btn-secondary">⬅️ На главную</button>
                    </div>
                </div>`);
            bindClick('nannyHomeBtn', goHome);
            return;
        }

        const token = ++state.navToken;
        mount(loadingCard('Загрузка...'));
        try {
            const data = await NannyApi.listDevices();
            if (token !== state.navToken) return;
            state.deviceList = data.devices || [];
            if (!state.deviceList.length) {
                state.device = null;
                renderEntry();
            } else if (state.deviceList.length === 1) {
                state.device = state.deviceList[0];
                renderDevice(state.device);
            } else {
                renderDevicesList();
            }
        } catch (error) {
            if (token !== state.navToken) return;
            renderError(error.message, () => Nanny.open());
        }
    },

    async showDevicesList() {
        setHeader('🛡 Удаленный контроль');
        const token = ++state.navToken;
        if (!state.deviceList.length) mount(loadingCard('Загрузка устройств...'));
        else renderDevicesList();
        try {
            const data = await NannyApi.listDevices();
            if (token !== state.navToken) return;
            state.deviceList = data.devices || [];
            renderDevicesList();
        } catch (error) {
            if (token !== state.navToken) return;
            renderError(error.message, () => Nanny.showDevicesList());
        }
    },

    async showDevice(deviceId, cached = null) {
        setHeader('🛡 Удаленный контроль');
        const token = ++state.navToken;
        const initial = cached
            || (state.device && state.device.id === deviceId ? state.device : null)
            || state.deviceList.find((item) => item.id === deviceId)
            || null;
        if (initial) {
            state.device = initial;
            renderDevice(initial);
        } else {
            mount(loadingCard('Загрузка устройства...'));
        }
        try {
            const data = await NannyApi.getDevice(deviceId);
            if (token !== state.navToken) return;
            state.device = data.device;
            syncDevice(data.device);
            renderDevice(data.device);
        } catch (error) {
            if (token !== state.navToken) return;
            if (initial) showToast(`❌ ${error.message || 'Не удалось обновить устройство'}`, 'error');
            else renderError(error.message, () => Nanny.showDevice(deviceId));
        }
    },

    async showPairing() {
        setHeader('🛡 Удаленный контроль');
        const token = ++state.navToken;
        mount(loadingCard('Генерация кода...'));
        try {
            const data = await NannyApi.createPairingCode();
            if (token !== state.navToken) return;
            renderPairing(data);
        } catch (error) {
            if (token !== state.navToken) return;
            renderError(error.message, () => Nanny.showPairing());
        }
    },

    async showDeleteDeviceConfirm() {
        if (!state.device) return Nanny.open();
        state.navToken += 1;
        renderDeleteDeviceConfirm();
    },

    async showReport(date = null) {
        setHeader('🛡 Удаленный контроль');
        const device = state.device;
        if (!device) return Nanny.open();
        const token = ++state.navToken;
        mount(loadingCard('Загрузка отчёта...'));
        try {
            const data = await NannyApi.getReport(device.id, date || mskToday());
            if (token !== state.navToken) return;
            state.report = data.report;
            renderReport();
        } catch (error) {
            if (token !== state.navToken) return;
            renderError(error.message, () => Nanny.showReport(date));
        }
    },

    async showSettings() {
        setHeader('🛡 Удаленный контроль');
        const device = state.device;
        if (!device) return Nanny.open();
        const token = ++state.navToken;
        mount(loadingCard('Загрузка настроек...'));
        try {
            const data = await NannyApi.getSettings(device.id);
            if (token !== state.navToken) return;
            state.settings = data.settings;
            renderSettings(data.settings, data.config_version);
        } catch (error) {
            if (token !== state.navToken) return;
            renderError(error.message, () => Nanny.showSettings());
        }
    },

    async showRuleEditor(ruleId) {
        setHeader('🛡 Удаленный контроль');
        const device = state.device;
        if (!device) return Nanny.open();
        const token = ++state.navToken;
        const cached = state.rules.find((item) => item.id === ruleId)
            || (state.rule && state.rule.id === ruleId ? state.rule : null);
        if (cached) {
            state.rule = cached;
            renderRuleEditor(cached);
        } else {
            mount(loadingCard('Загрузка правила...'));
        }
        try {
            const data = await NannyApi.listRules(device.id);
            if (token !== state.navToken) return;
            state.rules = data.rules || [];
            const fresh = state.rules.find((item) => item.id === ruleId);
            if (!fresh) {
                showToast('Правило не найдено', 'error');
                Nanny.showRules();
                return;
            }
            state.rule = fresh;
            renderRuleEditor(fresh);
        } catch (error) {
            if (token !== state.navToken) return;
            if (cached) showToast(`❌ ${error.message || 'Не удалось обновить правило'}`, 'error');
            else renderError(error.message, () => Nanny.showRuleEditor(ruleId));
        }
    },

    showPauseMenu() {
        state.navToken += 1;
        renderPauseMenu();
    },

    async showEvents(offset = 0, today = false) {
        setHeader('🛡 Удаленный контроль');
        const device = state.device;
        if (!device) return Nanny.open();
        const token = ++state.navToken;
        mount(loadingCard('Загрузка событий...'));
        try {
            let currentOffset = Math.max(0, Number(offset) || 0);
            const params = { limit: PAGE_SIZE, offset: currentOffset };
            if (today) params.date = mskToday();
            let data = await NannyApi.listEvents(device.id, params);
            if (token !== state.navToken) return;
            let items = data.events || [];
            const total = Number(data.total) || 0;
            if (currentOffset > 0 && !items.length && total > 0) {
                currentOffset = 0;
                params.offset = 0;
                data = await NannyApi.listEvents(device.id, params);
                if (token !== state.navToken) return;
                items = data.events || [];
            }
            state.events = {
                items,
                total: Number(data.total) || 0,
                offset: currentOffset,
                today: Boolean(today)
            };
            renderEvents();
        } catch (error) {
            if (token !== state.navToken) return;
            renderError(error.message, () => Nanny.showEvents(offset, today));
        }
    },

    async showRules() {
        setHeader('🛡 Удаленный контроль');
        const device = state.device;
        if (!device) return Nanny.open();
        const token = ++state.navToken;
        mount(loadingCard('Загрузка правил...'));
        try {
            const data = await NannyApi.listRules(device.id);
            if (token !== state.navToken) return;
            state.rules = data.rules || [];
            renderRules();
        } catch (error) {
            if (token !== state.navToken) return;
            renderError(error.message, () => Nanny.showRules());
        }
    },

    async showRule(ruleId) {
        setHeader('🛡 Удаленный контроль');
        const device = state.device;
        if (!device) return Nanny.open();
        const token = ++state.navToken;
        const cached = state.rules.find((item) => item.id === ruleId)
            || (state.rule && state.rule.id === ruleId ? state.rule : null);
        if (cached) {
            state.rule = cached;
            renderRule();
        } else {
            mount(loadingCard('Загрузка правила...'));
        }
        try {
            const data = await NannyApi.listRules(device.id);
            if (token !== state.navToken) return;
            state.rules = data.rules || [];
            const fresh = state.rules.find((item) => item.id === ruleId);
            if (!fresh) {
                showToast('Правило не найдено', 'error');
                Nanny.showRules();
                return;
            }
            state.rule = fresh;
            renderRule();
        } catch (error) {
            if (token !== state.navToken) return;
            if (cached) showToast(`❌ ${error.message || 'Не удалось обновить правило'}`, 'error');
            else renderError(error.message, () => Nanny.showRule(ruleId));
        }
    },

    async showDeleteConfirm(ruleId) {
        setHeader('🛡 Удаленный контроль');
        const token = ++state.navToken;
        let rule = state.rules.find((item) => item.id === ruleId)
            || (state.rule && state.rule.id === ruleId ? state.rule : null);
        if (!rule) {
            if (!state.device) return Nanny.open();
            mount(loadingCard('Загрузка правила...'));
            try {
                const data = await NannyApi.listRules(state.device.id);
                if (token !== state.navToken) return;
                state.rules = data.rules || [];
                rule = state.rules.find((item) => item.id === ruleId) || null;
            } catch (error) {
                if (token !== state.navToken) return;
                showToast(`❌ ${error.message || 'Не удалось загрузить правило'}`, 'error');
                return;
            }
        }
        if (!rule) {
            showToast('Правило не найдено', 'error');
            return;
        }
        state.rule = rule;
        renderDeleteConfirm(rule);
    },

    startWizard() {
        if (!state.device) return Nanny.open();
        state.navToken += 1;
        state.schedule = null;
        state.wizard = {
            deviceId: state.device.id,
            step: 'name',
            draft: {
                name: '',
                template: null,
                match: null,
                severity: null,
                processText: '',
                windowText: ''
            },
            error: ''
        };
        renderWizard();
    },

    async showScheduleList() {
        setHeader('🛡 Удаленный контроль');
        const device = state.device;
        if (!device) return Nanny.open();
        const token = ++state.navToken;
        mount(loadingCard('Загрузка расписаний...'));
        try {
            const data = await NannyApi.listRules(device.id);
            if (token !== state.navToken) return;
            state.rules = data.rules || [];
            renderScheduleList();
        } catch (error) {
            if (token !== state.navToken) return;
            renderError(error.message, () => Nanny.showScheduleList());
        }
    },

    async showScheduleEditor(ruleId) {
        setHeader('🛡 Удаленный контроль');
        const device = state.device;
        if (!device) return Nanny.open();
        const token = ++state.navToken;
        let rule = state.rules.find((item) => item.id === ruleId)
            || (state.rule && state.rule.id === ruleId ? state.rule : null);
        if (!rule) mount(loadingCard('Загрузка расписания...'));
        try {
            if (!rule) {
                const data = await NannyApi.listRules(device.id);
                if (token !== state.navToken) return;
                state.rules = data.rules || [];
                rule = state.rules.find((item) => item.id === ruleId) || null;
            }
            if (!rule) {
                if (token !== state.navToken) return;
                showToast('Правило не найдено', 'error');
                Nanny.showRules();
                return;
            }
            if (token !== state.navToken) return;
            state.rule = rule;
            state.wizard = null;
            const { days, windows } = scheduleFromRule(rule);
            state.schedule = {
                ruleId: rule.id,
                days,
                windows,
                windowsText: formatWindows(windows),
                originalPayload: buildSchedulePayload(days, windows),
                error: ''
            };
            renderScheduleEditor();
        } catch (error) {
            if (token !== state.navToken) return;
            renderError(error.message, () => Nanny.showScheduleEditor(ruleId));
        }
    }
};
