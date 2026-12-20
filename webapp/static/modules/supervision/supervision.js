// webapp/static/modules/supervision/supervision.js

function escapeHtml(value) {
    return String(value ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

function notify(message) {
    if (window.Telegram?.WebApp) {
        window.Telegram.WebApp.showAlert(message);
    } else {
        window.alert(message);
    }
}

function getErrorMessage(response, data) {
    if (data && Array.isArray(data.detail)) {
        return data.detail
            .map((error) => error.msg || String(error))
            .join('; ');
    }
    return data?.detail || data?.message || `Ошибка ${response.status}`;
}

async function apiRequest(url, options = {}) {
    const headers = {
        'X-Telegram-Init-Data': window.initData,
        ...(options.body ? { 'Content-Type': 'application/json' } : {}),
        ...(options.headers || {})
    };

    const response = await fetch(url, { ...options, headers });
    const data = await response.json().catch(() => ({}));

    if (!response.ok) {
        throw new Error(getErrorMessage(response, data));
    }
    return data;
}

function formatDateTime(iso) {
    if (!iso) return '—';
    const [datePart, timePart = ''] = String(iso).split('T');
    const [year, month, day] = datePart.split('-');
    if (!year || !month || !day) return String(iso);
    return `${day}.${month}.${year} ${timePart.slice(0, 5)}`;
}

function showError(message) {
    const errorDiv = document.getElementById('supervision-error-message');
    if (errorDiv) {
        errorDiv.textContent = `❌ ${message}`;
        errorDiv.style.display = 'block';
    }
}

function hideError() {
    const errorDiv = document.getElementById('supervision-error-message');
    if (errorDiv) {
        errorDiv.textContent = '';
        errorDiv.style.display = 'none';
    }
}

function getTelegramLocation() {
    return new Promise((resolve) => {
        const lm = window.Telegram?.WebApp?.LocationManager;
        if (!lm) {
            resolve(null);
            return;
        }

        let settled = false;
        let timer = null;
        const finish = (value) => {
            if (settled) return;
            settled = true;
            if (timer) clearTimeout(timer);
            resolve(value);
        };

        timer = setTimeout(() => finish(null), 6000);

        try {
            lm.init(() => {
                try {
                    if (!lm.isLocationAvailable) {
                        finish(null);
                        return;
                    }
                    lm.getLocation((location) => {
                        if (location) {
                            finish({
                                latitude: location.latitude,
                                longitude: location.longitude
                            });
                        } else {
                            finish(null);
                        }
                    });
                } catch (error) {
                    finish(null);
                }
            });
        } catch (error) {
            finish(null);
        }
    });
}

function getBrowserLocation() {
    return new Promise((resolve) => {
        if (!navigator.geolocation) {
            resolve(null);
            return;
        }
        navigator.geolocation.getCurrentPosition(
            (position) => resolve({
                latitude: position.coords.latitude,
                longitude: position.coords.longitude
            }),
            () => resolve(null),
            { enableHighAccuracy: false, timeout: 6000, maximumAge: 60000 }
        );
    });
}

async function getCoordinates() {
    try {
        const telegramLocation = await getTelegramLocation();
        if (telegramLocation) return telegramLocation;
    } catch (error) {
        console.warn('Telegram location error:', error);
    }
    try {
        return await getBrowserLocation();
    } catch (error) {
        console.warn('Browser location error:', error);
        return null;
    }
}

export const Supervision = {
    async open() {
        const resultDiv = document.getElementById('result');
        const contentHeader = document.getElementById('content-header');

        contentHeader.textContent = 'Нужен присмотр';
        resultDiv.style.display = 'block';
        resultDiv.textContent = '⏳ Загрузка...';

        try {
            const [currentData, supervisorsData] = await Promise.all([
                apiRequest('/api/supervision/current'),
                apiRequest('/api/supervision/supervisors')
            ]);

            if (currentData.active) {
                this.renderActive(currentData.supervision);
            } else {
                this.renderForm(supervisorsData.supervisors || []);
            }
        } catch (error) {
            console.error('Ошибка:', error);
            resultDiv.textContent = `❌ ${error.message || 'Ошибка загрузки'}`;
        }
    },

    renderActive(supervision) {
        const resultDiv = document.getElementById('result');
        const supervisorName =
            supervision.supervisor_username || supervision.supervisor_id;

        resultDiv.innerHTML = `
            <div class="profile-card">
                <h3 class="profile-title">🆘 Присмотр активен</h3>
                <div class="profile-row">
                    <span class="profile-label">Присматривающий:</span>
                    <span class="profile-value">${escapeHtml(supervisorName)}</span>
                </div>
                <div class="profile-row">
                    <span class="profile-label">Причина:</span>
                    <span class="profile-value">${escapeHtml(supervision.reason)}</span>
                </div>
                <div class="profile-row">
                    <span class="profile-label">Интервал проверки:</span>
                    <span class="profile-value">${escapeHtml(supervision.interval_minutes)} мин.</span>
                </div>
                <div class="profile-row">
                    <span class="profile-label">Пропущено проверок:</span>
                    <span class="profile-value">${escapeHtml(supervision.missed_checks)} / 3</span>
                </div>
                <div class="profile-row">
                    <span class="profile-label">Геопозиция:</span>
                    <span class="profile-value">${supervision.has_location ? 'передана' : 'недоступна'}</span>
                </div>
                <div class="profile-row">
                    <span class="profile-label">Следующая проверка:</span>
                    <span class="profile-value">${escapeHtml(formatDateTime(supervision.next_check_at))}</span>
                </div>
            </div>

            <p class="supervision-hint">
                Бот будет присылать проверки в этот чат. Нажимайте «Всё в порядке»,
                чтобы подтвердить, что с вами всё хорошо.
            </p>

            <button id="stopSupervisionButton" class="main-button supervision-stop-button">
                Завершить присмотр
            </button>
            <button id="supervisionBackButton" class="cancel-button supervision-back-button">
                ⬅️ Назад
            </button>
        `;

        document.getElementById('supervisionBackButton').onclick =
            window.goToHomePage;

        document.getElementById('stopSupervisionButton').onclick = async () => {
            const confirmed = window.confirm('Завершить присмотр?');
            if (!confirmed) return;

            const button = document.getElementById('stopSupervisionButton');
            button.disabled = true;
            button.textContent = 'Завершение...';

            try {
                await apiRequest('/api/supervision/stop', { method: 'POST' });
                notify('✅ Присмотр завершён');
                await this.open();
            } catch (error) {
                console.error('Ошибка:', error);
                notify(`❌ ${error.message || 'Не удалось завершить присмотр'}`);
                button.disabled = false;
                button.textContent = 'Завершить присмотр';
            }
        };
    },

    renderForm(supervisors) {
        const resultDiv = document.getElementById('result');

        if (!supervisors.length) {
            resultDiv.innerHTML = `
                <p>📭 Нет других пользователей, которых можно выбрать присматривающим.</p>
                <button id="supervisionBackButton" class="cancel-button supervision-back-button">
                    ⬅️ Назад
                </button>
            `;
            document.getElementById('supervisionBackButton').onclick =
                window.goToHomePage;
            return;
        }

        const supervisorOptions = supervisors
            .map((item) => `
                <option value="${item.id}">${escapeHtml(item.username || item.id)}</option>
            `)
            .join('');

        resultDiv.innerHTML = `
            <div class="change-balance-form supervision-form">
                <label for="supervisionSupervisor">Кто будет присматривать</label>
                <select id="supervisionSupervisor" class="payout-select">
                    ${supervisorOptions}
                </select>

                <label for="supervisionReason">Причина присмотра</label>
                <textarea id="supervisionReason" class="supervision-textarea"
                          maxlength="500" rows="3"
                          placeholder="Опишите причину своими словами"></textarea>

                <label for="supervisionInterval">Интервал проверки</label>
                <select id="supervisionIntervalSelect" class="payout-select">
                    <option value="3">3 минуты</option>
                    <option value="5" selected>5 минут</option>
                    <option value="10">10 минут</option>
                    <option value="custom">Своё значение</option>
                </select>

                <div id="supervisionCustomIntervalBlock" style="display: none;">
                    <label for="supervisionCustomInterval">Свой интервал (минуты)</label>
                    <input id="supervisionCustomInterval" class="change-balance-input"
                           type="number" min="1" max="1440" step="1"
                           placeholder="Например, 15">
                </div>

                <p class="supervision-hint">
                    При начале присмотра будет запрошена геопозиция. Если доступ
                    к ней запрещён или недоступен, присмотр начнётся без геопозиции.
                </p>

                <div id="supervision-error-message"
                     style="color: red; font-size: 14px; margin: 5px 0; display: none;"></div>

                <div class="confirm-cancel-buttons">
                    <button id="startSupervisionButton" class="confirm-button">
                        Начать
                    </button>
                    <button id="supervisionBackButton" class="cancel-button">
                        Отмена
                    </button>
                </div>
            </div>
        `;

        const intervalSelect =
            document.getElementById('supervisionIntervalSelect');
        const customBlock =
            document.getElementById('supervisionCustomIntervalBlock');
        const customInput =
            document.getElementById('supervisionCustomInterval');
        const startButton =
            document.getElementById('startSupervisionButton');

        intervalSelect.onchange = () => {
            const isCustom = intervalSelect.value === 'custom';
            customBlock.style.display = isCustom ? 'block' : 'none';
            hideError();
        };

        document.getElementById('supervisionBackButton').onclick =
            window.goToHomePage;

        let submitting = false;

        startButton.onclick = async () => {
            if (submitting) return;
            hideError();

            const supervisorId = Number(
                document.getElementById('supervisionSupervisor').value
            );
            const reason =
                document.getElementById('supervisionReason').value.trim();

            if (!supervisorId) {
                showError('Выберите присматривающего');
                return;
            }
            if (!reason) {
                showError('Укажите причину присмотра');
                return;
            }

            let intervalMinutes;
            if (intervalSelect.value === 'custom') {
                const raw = customInput.value.trim();
                intervalMinutes = Number(raw);
                if (
                    !raw ||
                    !/^\d+$/.test(raw) ||
                    !Number.isInteger(intervalMinutes) ||
                    intervalMinutes < 1 ||
                    intervalMinutes > 1440
                ) {
                    showError('Введите целое число минут от 1 до 1440');
                    return;
                }
            } else {
                intervalMinutes = Number(intervalSelect.value);
            }

            submitting = true;
            startButton.disabled = true;
            startButton.textContent = 'Получение геопозиции...';

            const coordinates = await getCoordinates();

            startButton.textContent = 'Запуск...';

            try {
                await apiRequest('/api/supervision/start', {
                    method: 'POST',
                    body: JSON.stringify({
                        supervisor_id: supervisorId,
                        reason,
                        interval_minutes: intervalMinutes,
                        latitude: coordinates?.latitude ?? null,
                        longitude: coordinates?.longitude ?? null
                    })
                });
                notify('✅ Присмотр начат. Присматривающий получил уведомление.');
                await this.open();
            } catch (error) {
                console.error('Ошибка:', error);
                showError(error.message || 'Не удалось начать присмотр');
                startButton.disabled = false;
                startButton.textContent = 'Начать';
                submitting = false;
            }
        };
    }
};
