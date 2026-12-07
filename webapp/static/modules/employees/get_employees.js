// webapp/static/modules/employees/get_employees.js

function escapeHtml(value) {
    return String(value ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

function removeElement(id) {
    const element = document.getElementById(id);
    if (element) element.remove();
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

export const Employees = {
    // Скрывает кнопки других разделов, чтобы оставить только «Назад»
    prepareMenu(backHandler) {
        removeElement('cashAccountsList');
        removeElement('TotalBalance');

        const employeesListButton = document.getElementById('employeesList');
        if (employeesListButton) {
            employeesListButton.textContent = 'Назад';
            employeesListButton.onclick = backHandler;
        }
    },

    async getAllEmployees() {
        const resultDiv = document.getElementById('result');
        const contentHeader = document.getElementById('content-header');

        this.prepareMenu(window.goToHomePage);

        contentHeader.textContent = 'Получатели';
        resultDiv.style.display = 'block';
        resultDiv.textContent = '⏳ Загрузка...';

        try {
            const data = await apiRequest('/api/employees');
            const employees = data.employees || [];

            if (!employees.length) {
                resultDiv.innerHTML = '📭 Нет получателей';
                return;
            }

            let cardsHTML = '<div style="display: flex; flex-direction: column; gap: 8px;">';

            employees.forEach((employee) => {
                cardsHTML += `
                    <div class="cash-account-card">
                        <div class="cash-account-row">
                            <span style="font-weight: 500; overflow: hidden; text-overflow: ellipsis;">${escapeHtml(employee.username || '-')}</span>
                            <span style="color: #666; font-size: 14px;">⭐️ ${escapeHtml(employee.scores)} · 💰 ${escapeHtml(employee.balance)} руб.</span>
                        </div>
                        <button onclick="window.Employees.getEmployeeById(${employee.id})" class="account-detail-button">Открыть</button>
                    </div>
                `;
            });

            cardsHTML += '</div>';
            resultDiv.innerHTML = cardsHTML;

        } catch (error) {
            console.error('Ошибка:', error);
            resultDiv.textContent = `❌ ${error.message || 'Ошибка загрузки получателей'}`;
        }
    },

    async getEmployeeById(employeeId) {
        const resultDiv = document.getElementById('result');
        const contentHeader = document.getElementById('content-header');

        this.prepareMenu(this.getAllEmployees.bind(this));

        resultDiv.style.display = 'block';
        resultDiv.textContent = '⏳ Загрузка...';

        try {
            const data = await apiRequest(`/api/employees/${employeeId}`);
            const employee = data.employee;

            contentHeader.textContent = `Получатель: ${employee.username || '-'}`;

            resultDiv.innerHTML = `
                <div class="profile-card">
                    <h3 class="profile-title">👤 Профиль</h3>
                    <div class="profile-row">
                        <span class="profile-label">Имя:</span>
                        <span class="profile-value">${escapeHtml(employee.username) || 'Не указано'}</span>
                    </div>
                    <div class="profile-row">
                        <span class="profile-label">⭐️ Score:</span>
                        <span class="profile-value">${escapeHtml(employee.scores)}</span>
                    </div>
                    <div class="profile-row">
                        <span class="profile-label">💰 Баланс:</span>
                        <span class="profile-value">${escapeHtml(employee.balance)} руб.</span>
                    </div>
                    <hr class="profile-divider">
                    <div class="profile-row">
                        <span class="profile-label">Ежедневный бонус:</span>
                        <span class="profile-value">${escapeHtml(employee.daily_reward)} руб.</span>
                    </div>
                </div>
                <div class="change-account-buttons">
                    <span class="change-account-header">Действия:</span>
                    <button id="addScoreButton" class="change-account-button">➕ Добавить score</button>
                    <button id="removeScoreButton" class="change-account-button">➖ Списать score</button>
                    <button id="changeDailyRewardButton" class="change-account-button">⚙️ Изменить ежедневный бонус</button>
                    <button id="payOutButton" class="change-account-button">💰 Выплатить полностью</button>
                    <button id="payOutPartialButton" class="change-account-button">💸 Выплатить частично</button>
                </div>
            `;

            document.getElementById('addScoreButton').onclick =
                this.showAddScoreForm.bind(this, employee);
            document.getElementById('removeScoreButton').onclick =
                this.showRemoveScoreForm.bind(this, employee);
            document.getElementById('changeDailyRewardButton').onclick =
                this.showDailyRewardForm.bind(this, employee);
            document.getElementById('payOutButton').onclick =
                this.showFullPayoutConfirm.bind(this, employee);
            document.getElementById('payOutPartialButton').onclick =
                this.showPartialPayoutForm.bind(this, employee);

        } catch (error) {
            console.error('Ошибка:', error);
            resultDiv.textContent = `❌ ${error.message || 'Ошибка загрузки получателя'}`;
        }
    },

    showAddScoreForm(employee) {
        this.showScoreForm(employee, 'add');
    },

    showRemoveScoreForm(employee) {
        this.showScoreForm(employee, 'remove');
    },

    showScoreForm(employee, action) {
        const resultDiv = document.getElementById('result');
        const contentHeader = document.getElementById('content-header');

        this.prepareMenu(this.getEmployeeById.bind(this, employee.id));

        const isAdd = action === 'add';
        contentHeader.textContent = isAdd
            ? `Добавить score: ${employee.username}`
            : `Списать score: ${employee.username}`;

        resultDiv.innerHTML = `
            <div class="change-balance-form">
                <span class="current-balance-title">Текущий score: ${escapeHtml(employee.scores)}</span>
                <span style="font-size: 14px; color: #666; margin-bottom: 8px;">
                    ${isAdd ? 'Баланс увеличится на score × ежедневный бонус.' : 'Баланс уменьшится на score × ежедневный бонус. Баланс может уйти в минус.'}
                </span>
                <label for="scoreInput">${isAdd ? 'Сколько score добавить?' : 'Сколько score списать?'}</label>
                <input class="change-balance-input" id="scoreInput" name="scores" type="number" min="1" step="1" placeholder="Количество score">
                <div id="error-message" style="color: red; font-size: 14px; margin: 5px 0; display: none;"></div>
                <div class="confirm-cancel-buttons">
                    <button id="confirmScoreChange" class="confirm-button">${isAdd ? 'Добавить' : 'Списать'}</button>
                    <button id="cancelScoreChange" class="cancel-button">Отмена</button>
                </div>
            </div>
        `;

        document.getElementById('cancelScoreChange').onclick =
            this.getEmployeeById.bind(this, employee.id);
        document.getElementById('confirmScoreChange').onclick = async () => {
            const input = document.getElementById('scoreInput');
            const value = input.value.trim();
            const scores = Number(value);

            if (!/^\d+$/.test(value) || !Number.isInteger(scores) || scores <= 0) {
                showFormError('Введите целое положительное число score');
                return;
            }

            try {
                const data = await apiRequest(
                    `/api/employees/${employee.id}/scores/${action}`,
                    {
                        method: 'POST',
                        body: JSON.stringify({ scores })
                    }
                );
                const updated = data.employee;
                notify(
                    `${isAdd ? 'Добавлено' : 'Списано'} score: ${scores}\n\n` +
                    `⭐️ Score: ${updated.scores}\n` +
                    `💰 Баланс: ${updated.balance} руб.`
                );
                await this.getEmployeeById(employee.id);
            } catch (error) {
                console.error('Ошибка:', error);
                showFormError(error.message);
            }
        };
    },

    showDailyRewardForm(employee) {
        const resultDiv = document.getElementById('result');
        const contentHeader = document.getElementById('content-header');

        this.prepareMenu(this.getEmployeeById.bind(this, employee.id));

        contentHeader.textContent = `Ежедневный бонус: ${employee.username}`;

        resultDiv.innerHTML = `
            <div class="change-balance-form">
                <span class="current-balance-title">Текущий ежедневный бонус: ${escapeHtml(employee.daily_reward)} руб.</span>
                <span style="font-size: 14px; color: #666; margin-bottom: 8px;">
                    Новый размер будет применяться ко всем новым начислениям и списаниям.
                </span>
                <label for="dailyRewardInput">Новый ежедневный бонус (1–1000 руб.)</label>
                <input class="change-balance-input" id="dailyRewardInput" name="dailyReward" type="number" min="1" max="1000" step="1" placeholder="Новый бонус">
                <div id="error-message" style="color: red; font-size: 14px; margin: 5px 0; display: none;"></div>
                <div class="confirm-cancel-buttons">
                    <button id="confirmDailyReward" class="confirm-button">Сохранить</button>
                    <button id="cancelDailyReward" class="cancel-button">Отмена</button>
                </div>
            </div>
        `;

        document.getElementById('cancelDailyReward').onclick =
            this.getEmployeeById.bind(this, employee.id);
        document.getElementById('confirmDailyReward').onclick = async () => {
            const input = document.getElementById('dailyRewardInput');
            const value = input.value.trim();
            const dailyReward = Number(value);

            if (!/^\d+$/.test(value) || !Number.isInteger(dailyReward) || dailyReward <= 0) {
                showFormError('Введите целое положительное число');
                return;
            }
            if (dailyReward > 1000) {
                showFormError('Максимальный ежедневный бонус — 1000 руб.');
                return;
            }

            try {
                await apiRequest(`/api/employees/${employee.id}/daily-reward`, {
                    method: 'PATCH',
                    body: JSON.stringify({ daily_reward: dailyReward })
                });
                notify(`✅ Ежедневный бонус изменён: ${dailyReward} руб.`);
                await this.getEmployeeById(employee.id);
            } catch (error) {
                console.error('Ошибка:', error);
                showFormError(error.message);
            }
        };
    },

    showFullPayoutConfirm(employee) {
        const resultDiv = document.getElementById('result');
        const contentHeader = document.getElementById('content-header');

        this.prepareMenu(this.getEmployeeById.bind(this, employee.id));

        contentHeader.textContent = `Выплата: ${employee.username}`;

        if (employee.balance <= 0) {
            resultDiv.innerHTML = `
                <div class="change-balance-form">
                    <h2 style="color: red; margin-bottom: 7px;">Выплата недоступна</h2>
                    <span>Баланс должен быть положительным. Текущий баланс: ${escapeHtml(employee.balance)} руб.</span>
                    <div class="confirm-cancel-buttons" style="margin-top: 15px;">
                        <button id="cancelPayout" class="cancel-button">Назад</button>
                    </div>
                </div>
            `;
            document.getElementById('cancelPayout').onclick =
                this.getEmployeeById.bind(this, employee.id);
            return;
        }

        resultDiv.innerHTML = `
            <div class="change-balance-form">
                <h2 style="color: red; margin-bottom: 7px;">ВНИМАНИЕ!</h2>
                <span>После подтверждения <b>баланс</b> и <b>score</b> будут сброшены в <b>0</b>.</span>
                <span style="margin-top: 8px;">К выплате: <b>${escapeHtml(employee.balance)} руб.</b>, score: <b>${escapeHtml(employee.scores)}</b>.</span>
                <div id="error-message" style="color: red; font-size: 14px; margin: 5px 0; display: none;"></div>
                <div class="confirm-cancel-buttons" style="margin-top: 15px;">
                    <button id="confirmPayout" class="confirm-button-danger">Выплатить</button>
                    <button id="cancelPayout" class="cancel-button">Отмена</button>
                </div>
            </div>
        `;

        document.getElementById('cancelPayout').onclick =
            this.getEmployeeById.bind(this, employee.id);
        document.getElementById('confirmPayout').onclick = async () => {
            try {
                const data = await apiRequest(`/api/employees/${employee.id}/payout`, {
                    method: 'POST'
                });
                notify(
                    `✅ Выплата выполнена!\n\n` +
                    `💰 Выплачено: ${data.paid_balance} руб.\n` +
                    `⭐️ Списано score: ${data.paid_scores}`
                );
                await this.getEmployeeById(employee.id);
            } catch (error) {
                console.error('Ошибка:', error);
                showFormError(error.message);
            }
        };
    },

    showPartialPayoutForm(employee) {
        const resultDiv = document.getElementById('result');
        const contentHeader = document.getElementById('content-header');

        this.prepareMenu(this.getEmployeeById.bind(this, employee.id));

        contentHeader.textContent = `Частичная выплата: ${employee.username}`;

        if (employee.balance <= 0) {
            resultDiv.innerHTML = `
                <div class="change-balance-form">
                    <h2 style="color: red; margin-bottom: 7px;">Выплата недоступна</h2>
                    <span>Баланс должен быть положительным. Текущий баланс: ${escapeHtml(employee.balance)} руб.</span>
                    <div class="confirm-cancel-buttons" style="margin-top: 15px;">
                        <button id="cancelPayout" class="cancel-button">Назад</button>
                    </div>
                </div>
            `;
            document.getElementById('cancelPayout').onclick =
                this.getEmployeeById.bind(this, employee.id);
            return;
        }

        resultDiv.innerHTML = `
            <div class="change-balance-form">
                <span class="current-balance-title">Текущий баланс: ${escapeHtml(employee.balance)} руб.</span>
                <label for="payoutAmountInput">Сумма выплаты</label>
                <input class="change-balance-input" id="payoutAmountInput" name="amount" type="number" min="1" max="${employee.balance}" step="1" placeholder="Сумма">
                <div id="error-message" style="color: red; font-size: 14px; margin: 5px 0; display: none;"></div>
                <div class="confirm-cancel-buttons">
                    <button id="confirmPartialPayout" class="confirm-button">Выплатить</button>
                    <button id="cancelPartialPayout" class="cancel-button">Отмена</button>
                </div>
            </div>
        `;

        document.getElementById('cancelPartialPayout').onclick =
            this.getEmployeeById.bind(this, employee.id);
        document.getElementById('confirmPartialPayout').onclick = async () => {
            const input = document.getElementById('payoutAmountInput');
            const value = input.value.trim();
            const amount = Number(value);

            if (!/^\d+$/.test(value) || !Number.isInteger(amount) || amount <= 0) {
                showFormError('Введите целое положительное число');
                return;
            }
            if (amount > employee.balance) {
                showFormError(`Сумма не может быть больше баланса (${employee.balance} руб.)`);
                return;
            }

            try {
                await apiRequest(`/api/employees/${employee.id}/payout/partial`, {
                    method: 'POST',
                    body: JSON.stringify({ amount })
                });
                notify(`✅ Выплачено: ${amount} руб.`);
                await this.getEmployeeById(employee.id);
            } catch (error) {
                console.error('Ошибка:', error);
                showFormError(error.message);
            }
        };
    }
};
