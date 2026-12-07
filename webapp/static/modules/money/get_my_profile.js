// webapp/static/modules/money/get_my_profile.js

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

function showFormError(message) {
    const errorDiv = document.getElementById('error-message');
    if (errorDiv) {
        errorDiv.textContent = `❌ ${message}`;
        errorDiv.style.display = 'block';
    }
}

function hideFormError() {
    const errorDiv = document.getElementById('error-message');
    if (errorDiv) {
        errorDiv.textContent = '';
        errorDiv.style.display = 'none';
    }
}

export const Profile = {
    // Просмотр своего бонусного профиля (доступно сотрудникам)
    async getMyProfile() {
        const resultDiv = document.getElementById('result');
        const contentHeader = document.getElementById('content-header');
        const profileButton = document.getElementById('myProfile');

        contentHeader.textContent = 'Мой профиль';

        // Сразу превращаем кнопку меню в «Назад», чтобы можно было
        // вернуться на главную даже при ошибке загрузки
        if (profileButton) {
            profileButton.textContent = 'Назад';
            profileButton.onclick = window.goToHomePage;
        }

        resultDiv.style.display = 'block';
        resultDiv.textContent = '⏳ Загрузка...';

        try {
            const data = await apiRequest('/api/money/me');
            const profile = data.profile;
            const canRequestPayout = Number(profile.balance) > 0;

            resultDiv.innerHTML = `
                <div class="profile-card">
                    <h3 class="profile-title">👤 Профиль</h3>
                    <div class="profile-row">
                        <span class="profile-label">Имя:</span>
                        <span class="profile-value">${escapeHtml(profile.username) || 'Не указано'}</span>
                    </div>
                    <div class="profile-row">
                        <span class="profile-label">⭐️ Score:</span>
                        <span class="profile-value">${escapeHtml(profile.scores)}</span>
                    </div>
                    <div class="profile-row">
                        <span class="profile-label">💰 Баланс:</span>
                        <span class="profile-value">${escapeHtml(profile.balance)} руб.</span>
                    </div>
                    <hr class="profile-divider">
                    <div class="profile-row">
                        <span class="profile-label">Ежедневный бонус:</span>
                        <span class="profile-value">${escapeHtml(profile.daily_reward)} руб.</span>
                    </div>
                </div>
                ${canRequestPayout ? `
                    <button id="requestPayoutButton" class="main-button payout-request-button">
                        💸 Запросить выплату
                    </button>
                ` : ''}
            `;

            if (canRequestPayout) {
                document.getElementById('requestPayoutButton').onclick =
                    this.showPayoutRequestForm.bind(this, profile);
            }

        } catch (error) {
            console.error('Ошибка:', error);
            resultDiv.textContent = `❌ ${error.message || 'Ошибка загрузки профиля'}`;
        }
    },

    // Форма запроса выплаты у выбранного босса
    async showPayoutRequestForm(profile) {
        const resultDiv = document.getElementById('result');
        const contentHeader = document.getElementById('content-header');
        const profileButton = document.getElementById('myProfile');

        contentHeader.textContent = 'Запрос на выплату';

        if (profileButton) {
            profileButton.textContent = 'Назад';
            profileButton.onclick = this.getMyProfile.bind(this);
        }

        resultDiv.style.display = 'block';
        resultDiv.textContent = '⏳ Загрузка...';

        try {
            const data = await apiRequest('/api/money/bosses');
            const bosses = data.bosses || [];

            if (!bosses.length) {
                resultDiv.innerHTML = '📭 Нет доступных боссов для отправки запроса';
                return;
            }

            const bossOptions = bosses
                .map((boss) => `
                    <option value="${boss.id}">${escapeHtml(boss.username || boss.id)}</option>
                `)
                .join('');

            resultDiv.innerHTML = `
                <div class="change-balance-form">
                    <span class="current-balance-title">Доступно к выплате: ${escapeHtml(profile.balance)} руб.</span>

                    <label for="payoutBossSelect">Выберите босса</label>
                    <select id="payoutBossSelect" class="payout-select">
                        ${bossOptions}
                    </select>

                    <label style="margin-top: 10px;">Тип запроса</label>
                    <div class="payout-options">
                        <label class="payout-option">
                            <input type="radio" id="payoutTypeFull" name="payoutType" value="full" checked>
                            Списать все бонусы (${escapeHtml(profile.balance)} руб.)
                        </label>
                        <label class="payout-option">
                            <input type="radio" id="payoutTypePartial" name="payoutType" value="partial">
                            Указать сумму
                        </label>
                    </div>

                    <div id="partialAmountBlock" style="display: none;">
                        <label for="payoutAmountInput">Сумма (не больше ${escapeHtml(profile.balance)} руб.)</label>
                        <input class="change-balance-input" id="payoutAmountInput" name="amount" type="number"
                               min="1" max="${escapeHtml(profile.balance)}" step="1" placeholder="Сумма">
                    </div>

                    <div id="error-message" style="color: red; font-size: 14px; margin: 5px 0; display: none;"></div>

                    <div class="confirm-cancel-buttons">
                        <button id="submitPayoutRequest" class="confirm-button">Отправить запрос</button>
                        <button id="cancelPayoutRequest" class="cancel-button">Отмена</button>
                    </div>
                </div>
            `;

            const fullRadio = document.getElementById('payoutTypeFull');
            const partialRadio = document.getElementById('payoutTypePartial');
            const partialBlock = document.getElementById('partialAmountBlock');
            const amountInput = document.getElementById('payoutAmountInput');
            const submitButton = document.getElementById('submitPayoutRequest');

            // По умолчанию выбрано полное списание
            fullRadio.checked = true;
            partialRadio.checked = false;

            const validateAmount = (showEmptyError = false) => {
                const raw = amountInput.value.trim();

                if (!raw) {
                    if (showEmptyError) {
                        showFormError('Введите сумму выплаты');
                    }
                    return null;
                }

                const amount = Number(raw);

                if (!/^\d+$/.test(raw) || !Number.isInteger(amount) || amount <= 0) {
                    showFormError('Введите целое положительное число');
                    return null;
                }

                if (amount > profile.balance) {
                    showFormError(
                        `Сумма не может быть больше баланса (${profile.balance} руб.)`
                    );
                    return null;
                }

                hideFormError();
                return amount;
            };

            // Кнопка отправки активна для полного списания и только для
            // корректной суммы в пределах баланса при частичном списании
            const updateSubmitState = (showEmptyError = false) => {
                if (fullRadio.checked) {
                    hideFormError();
                    submitButton.disabled = false;
                    return;
                }

                if (!amountInput.value.trim()) {
                    hideFormError();
                    submitButton.disabled = true;
                    return;
                }

                submitButton.disabled = validateAmount(showEmptyError) === null;
            };

            const updateType = () => {
                const isPartial = partialRadio.checked;
                partialBlock.style.display = isPartial ? 'block' : 'none';
                updateSubmitState();
            };

            fullRadio.onchange = updateType;
            partialRadio.onchange = updateType;

            // Сразу проверяем сумму при вводе и блокируем отправку при ошибке
            amountInput.oninput = () => updateSubmitState();

            // Начальное состояние: полное списание, поле суммы скрыто
            updateType();

            document.getElementById('cancelPayoutRequest').onclick =
                this.getMyProfile.bind(this);

            submitButton.onclick = async () => {
                const isFull = fullRadio.checked;
                const bossId = Number(document.getElementById('payoutBossSelect').value);
                let amount = null;

                if (!bossId) {
                    showFormError('Выберите босса');
                    return;
                }

                if (!isFull) {
                    amount = validateAmount(true);
                    if (amount === null) return;
                }

                try {
                    await apiRequest('/api/money/payout-requests', {
                        method: 'POST',
                        body: JSON.stringify({
                            boss_id: bossId,
                            full: isFull,
                            amount: isFull ? null : amount
                        })
                    });

                    notify('✅ Запрос на выплату отправлен боссу');
                    await this.getMyProfile();
                } catch (error) {
                    console.error('Ошибка:', error);
                    showFormError(error.message);
                }
            };

        } catch (error) {
            console.error('Ошибка:', error);
            resultDiv.textContent = `❌ ${error.message || 'Ошибка загрузки боссов'}`;
        }
    }
};
