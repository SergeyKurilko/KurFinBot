// webapp/static/modules/money/get_my_profile.js

function escapeHtml(value) {
    return String(value ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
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
            const response = await fetch('/api/money/me', {
                headers: {
                    'X-Telegram-Init-Data': window.initData
                }
            });
            const data = await response.json();

            if (!response.ok) {
                throw new Error(data.detail || 'Ошибка загрузки профиля');
            }

            const profile = data.profile;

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
            `;

        } catch (error) {
            console.error('Ошибка:', error);
            resultDiv.textContent = `❌ ${error.message || 'Ошибка загрузки профиля'}`;
        }
    }
};
