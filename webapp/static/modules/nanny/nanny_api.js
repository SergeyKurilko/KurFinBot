// webapp/static/modules/nanny/nanny_api.js
// HTTP-клиент родительского API StrictNanny (Mini App, авторизация через initData).

const API_BASE = '/api/nanny/admin';

function getErrorMessage(response, data) {
    if (data && Array.isArray(data.detail)) {
        return data.detail
            .map((error) => {
                const field = Array.isArray(error.loc)
                    ? error.loc.slice(1).join('.')
                    : '';
                const msg = error.msg || String(error);
                return field ? `${field}: ${msg}` : msg;
            })
            .join('; ');
    }
    return data?.detail || data?.message || `Ошибка ${response.status}`;
}

async function apiRequest(url, options = {}) {
    const headers = {
        'X-Telegram-Init-Data': window.initData || '',
        ...(options.body ? { 'Content-Type': 'application/json' } : {}),
        ...(options.headers || {})
    };

    const response = await fetch(url, { ...options, headers });
    let data = {};
    try {
        data = await response.json();
    } catch (error) {
        data = {};
    }

    if (!response.ok) {
        const error = new Error(getErrorMessage(response, data));
        error.status = response.status;
        throw error;
    }
    return data;
}

export const NannyApi = {
    listDevices() {
        return apiRequest(`${API_BASE}/devices`);
    },

    getDevice(deviceId) {
        return apiRequest(`${API_BASE}/devices/${deviceId}`);
    },

    createPairingCode() {
        return apiRequest(`${API_BASE}/pairing-code`, { method: 'POST' });
    },

    pauseDevice(deviceId, minutes) {
        return apiRequest(`${API_BASE}/devices/${deviceId}/pause`, {
            method: 'POST',
            body: JSON.stringify({ minutes })
        });
    },

    resumeDevice(deviceId) {
        return apiRequest(`${API_BASE}/devices/${deviceId}/resume`, {
            method: 'POST'
        });
    },

    requestScreenshot(deviceId) {
        return apiRequest(`${API_BASE}/devices/${deviceId}/screenshot`, {
            method: 'POST'
        });
    },

    restartAgent(deviceId) {
        return apiRequest(`${API_BASE}/devices/${deviceId}/restart-agent`, {
            method: 'POST'
        });
    },

    deleteDevice(deviceId) {
        return apiRequest(`${API_BASE}/devices/${deviceId}`, {
            method: 'DELETE'
        });
    },

    getSettings(deviceId) {
        return apiRequest(`${API_BASE}/devices/${deviceId}/settings`);
    },

    updateSettings(deviceId, settings) {
        return apiRequest(`${API_BASE}/devices/${deviceId}/settings`, {
            method: 'PUT',
            body: JSON.stringify(settings)
        });
    },

    getReport(deviceId, date = null) {
        const query = date ? `?date=${encodeURIComponent(date)}` : '';
        return apiRequest(`${API_BASE}/devices/${deviceId}/report${query}`);
    },

    listRules(deviceId) {
        return apiRequest(`${API_BASE}/devices/${deviceId}/rules`);
    },

    createRule(deviceId, rule) {
        return apiRequest(`${API_BASE}/devices/${deviceId}/rules`, {
            method: 'POST',
            body: JSON.stringify(rule)
        });
    },

    updateRule(deviceId, ruleId, patch) {
        return apiRequest(`${API_BASE}/devices/${deviceId}/rules/${ruleId}`, {
            method: 'PUT',
            body: JSON.stringify(patch)
        });
    },

    deleteRule(deviceId, ruleId) {
        return apiRequest(`${API_BASE}/devices/${deviceId}/rules/${ruleId}`, {
            method: 'DELETE'
        });
    },

    listEvents(deviceId, { date = null, limit = 8, offset = 0 } = {}) {
        const params = new URLSearchParams({
            limit: String(limit),
            offset: String(offset)
        });
        if (date) params.set('date', date);
        return apiRequest(
            `${API_BASE}/devices/${deviceId}/events?${params.toString()}`
        );
    }
};
