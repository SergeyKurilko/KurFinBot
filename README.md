# KurFinBot

Семейный Telegram-бот и Mini App для учёта бонусов получателей и сбережений.

## Возможности

### Бот

- **Роли:** босс и получатель (сотрудник). Доступ только у пользователей из allowlist (`START_USERS`).
- **Бонусы получателей** (управление боссом):
  - профиль: score, баланс, ежедневный бонус;
  - ручное начисление / списание score (баланс меняется как `± score × daily_reward`);
  - изменение ежедневного бонуса;
  - полная и частичная выплата.
- **Сбережения** (босс): счета в RUB/USD, правка названия/баланса/валюты, удаление, сводный отчёт с пересчётом USD по курсу ЦБ РФ.
- **Автоначисление:** планировщик в процессе бота (06:00 и 19:00) начисляет пропущенные дни: +1 score/день и `+daily_reward` к балансу (не более 30 дней за раз). Стартовый `daily_reward` для новых получателей — **175**.

Получатель через бота видит только свой профиль.

### Mini App

Веб-панель открывается кнопкой «Открыть панель» в меню босса и сотрудника (`WEBAPP_URL`).

- **Босс:**
  - получатели: список, профиль (score, баланс, ежедневный бонус);
  - добавление и списание score;
  - изменение ежедневного бонуса;
  - полная и частичная выплата;
  - счета: список, создание, редактирование, удаление, сводный отчёт;
  - **«Удаленный контроль»** (StrictNanny): привязка ПК по ключу `SN1.…`, статус и пауза наблюдения, снимок экрана по запросу, перезапуск агента, журнал событий, отчёт за день, настройки устройства (хоткей, интервалы, параметры скриншотов), правила (создание, полный редактор, расписание) и отвязка ПК. В Telegram-боте отдельного раздела нет — только в Mini App; уведомления и вечерний дайджест приходят в чат.
- **Сотрудник:** просмотр своего бонусного профиля (имя, score, баланс, ежедневный бонус). Если баланс положительный, можно отправить выбранному боссу запрос на полную или частичную выплату — бот пришлёт боссу сообщение в Telegram. Счета и управление получателями недоступны.

## Стек

| Слой | Технологии |
|------|------------|
| Бот | Python, [aiogram](https://docs.aiogram.dev/) 3 |
| WebApp | FastAPI, uvicorn, vanilla JS + Telegram WebApp SDK |
| БД | SQLite (`kurfinbot.db`), SQLAlchemy 2 async + aiosqlite |
| Прочее | APScheduler, python-dotenv, httpx (курс ЦБ), Redis (FSM в production) |

## Структура

```
bot/           # запуск бота, конфиг, middleware, планировщик
handlers/      # команды и callback/FSM-хэндлеры
keyboards/     # inline-клавиатуры
services/      # бизнес-логика
repository/    # доступ к данным
database/      # модели и инициализация БД
utils/         # курс ЦБ РФ
webapp/        # FastAPI + static Mini App
run_webapp.py  # запуск WebApp на :8000
```

Архитектура: handlers → services → repositories → models. Бот и WebApp используют общую БД.

## Быстрый старт

### 1. Окружение

```bash
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

### 2. Переменные окружения

Создайте `.env` в корне проекта:

```env
BOT_TOKEN=123456:ABC...
START_USERS=111111111|BossName|true,222222222|EmployeeName|false
WEBAPP_URL=http://localhost:8000
ENVIRONMENT=development
LOG_LEVEL=INFO
```

| Переменная | Обязательно | Описание |
|------------|-------------|----------|
| `BOT_TOKEN` | да | токен бота от [@BotFather](https://t.me/BotFather) |
| `START_USERS` | да | начальные пользователи при `init_db` |
| `WEBAPP_URL` | нет | URL Mini App (по умолчанию `http://localhost:8000`) |
| `ENVIRONMENT` | нет | `development` или `production` |
| `LOG_LEVEL` | нет | уровень логирования бота, по умолчанию `INFO`; `DEBUG` — только для отладки |

Формат `START_USERS`:

```text
<telegram_id>|<имя>|<is_boss>,...
```

- `is_boss=true` — босс (кошелёк `Money` не создаётся);
- `is_boss=false` — получатель с `balance=0`, `scores=0`, `daily_reward=175`.

В production при `ENVIRONMENT=production` FSM хранится в Redis на `localhost:6379`.

Уровень логирования бота задаётся `LOG_LEVEL` (по умолчанию `INFO`) и не зависит от `ENVIRONMENT`. Логгеры `aiosqlite`, `sqlalchemy.engine` и `apscheduler` принудительно переведены на `WARNING`, чтобы технические DEBUG/INFO-сообщения не засоряли syslog и journal.

### 3. Запуск

Нужны **два процесса**:

```bash
# терминал 1 — бот (поллинг + планировщик + init_db)
python bot/main.py

# терминал 2 — Mini App
python run_webapp.py
```

WebApp слушает `0.0.0.0:8000`, health-check: `GET /health`.

Для Telegram Mini App в реальном использовании нужен **HTTPS**-URL в `WEBAPP_URL` (локально — туннель вроде ngrok/cloudflared).

## API Mini App (кратко)

Авторизация: заголовок `X-Telegram-Init-Data` (Telegram WebApp `initData`).

| Метод | Путь | Назначение |
|-------|------|------------|
| `POST` | `/api/auth/verify` | проверка initData, пользователь и роль |
| `GET` | `/api/money/me` | бонусный профиль сотрудника (свой) |
| `GET` | `/api/money/bosses` | список боссов для запроса выплаты (сотрудник) |
| `POST` | `/api/money/payout-requests` | запрос выплаты боссу (сотрудник) |
| `GET` | `/api/employees` | список получателей (босс) |
| `GET` | `/api/employees/{id}` | профиль получателя (босс) |
| `POST` | `/api/employees/{id}/scores/add` | начислить score (босс) |
| `POST` | `/api/employees/{id}/scores/remove` | списать score (босс) |
| `PATCH` | `/api/employees/{id}/daily-reward` | изменить ежедневный бонус (босс) |
| `POST` | `/api/employees/{id}/payout` | полная выплата (босс) |
| `POST` | `/api/employees/{id}/payout/partial` | частичная выплата (босс) |
| `GET` | `/api/cash/cash-accounts` | список счетов (босс) |
| `GET` | `/api/cash/cash-accounts/{id}` | счёт |
| `POST` | `/api/cash/cash-accounts` | создать |
| `PATCH` | `/api/cash/cash-accounts/{id}` | обновить одно поле |
| `DELETE` | `/api/cash/cash-accounts/{id}` | удалить |
| `POST` | `/api/nanny/admin/pairing-code` | одноразовый ключ привязки ПК (`SN1.…`) |
| `GET` | `/api/nanny/admin/devices` | список привязанных ПК |
| `GET` | `/api/nanny/admin/devices/{id}` | карточка ПК |
| `DELETE` | `/api/nanny/admin/devices/{id}` | отвязать ПК (каскадно удалить правила/события/команды) |
| `POST` | `/api/nanny/admin/devices/{id}/pause` | пауза наблюдения |
| `POST` | `/api/nanny/admin/devices/{id}/resume` | возобновить наблюдение |
| `POST` | `/api/nanny/admin/devices/{id}/screenshot` | снять экран сейчас |
| `POST` | `/api/nanny/admin/devices/{id}/restart-agent` | перезапустить агента |
| `GET` | `/api/nanny/admin/devices/{id}/settings` | настройки устройства |
| `PUT` | `/api/nanny/admin/devices/{id}/settings` | изменить настройки (хоткей, интервалы, скриншоты) |
| `GET` | `/api/nanny/admin/devices/{id}/report` | отчёт-агрегаты за день (`?date=YYYY-MM-DD`) |
| `GET/POST` | `/api/nanny/admin/devices/{id}/rules` | список / создание правил |
| `PUT/DELETE` | `/api/nanny/admin/devices/{id}/rules/{rule_id}` | изменить / удалить правило |
| `GET` | `/api/nanny/admin/devices/{id}/events` | журнал событий (фильтры, пагинация) |

## База данных

Файл: `kurfinbot.db` в корне (в git не попадает). Таблицы создаются при старте бота (`create_all`), миграций нет.

- **user** — `id` (Telegram ID), `username`, `is_boss`
- **money** — баланс, scores, `daily_reward`, `last_reward` (у получателей)
- **cash_account** — название, баланс, валюта (`RUB` / `USD`)

## Замечания

- Незнакомые Telegram-пользователи ботом не регистрируются — только запись в `START_USERS` / БД.
- Курс USD берётся с XML ЦБ РФ: `https://www.cbr.ru/scripts/XML_daily.asp`.
- Режим webhook в коде намечен (`USE_WEBHOOK` / `WEBHOOK_URL`), основной путь — long polling.
