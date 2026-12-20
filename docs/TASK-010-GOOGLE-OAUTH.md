# TASK-010 · Вход через Google

## Архитектура

```mermaid
sequenceDiagram
    participant B as Браузер Melodia
    participant A as FastAPI + Authlib
    participant G as Google OIDC
    participant D as SQLite auth.db
    B->>A: POST /api/auth/google/login
    A->>D: Попытка входа на 10 минут, state, nonce, PKCE verifier
    A-->>B: Cookie попытки и URL Google с PKCE S256
    B->>G: Вход и согласие
    G-->>B: Перенаправление с code и state
    B->>A: GET /api/auth/google/callback + cookie попытки
    A->>D: Атомарно зарезервировать одноразовую попытку по cookie, state и сроку
    A->>G: Обмен кода с verifier, получение ключей для проверки ID-токена
    A->>A: Проверка подписи, iss, aud, срока действия и nonce
    A->>D: Проверка отзыва попытки, upsert Google sub и замена сессии
    A-->>B: Cookie сессии + 303 на главную
    B->>A: GET /api/auth/me
    A->>D: Поиск профиля по действующей сессии
    A-->>B: Имя и аватар либо гостевой ответ
    B->>A: POST /api/auth/logout
    A->>D: Удаление текущей сессии
    A-->>B: 204 и удаление cookie
```

Сессия истекает через 24 часа с момента входа. Для cookie используются случайные непрозрачные идентификаторы. SQLite хранит их SHA-256-хеши. Cookie имеют `HttpOnly`, `SameSite=Lax`, `Path=/` и привязываются к конкретному хосту. В HTTPS-режиме дополнительно используются `Secure` и префикс `__Host-`. `SameSite=Lax` позволяет браузеру отправить cookie попытки при возврате с Google через GET.

Вход и выход требуют браузерного заголовка `Origin`, в точности совпадающего с публичным origin Melodia. Интерфейс запускает вход через same-origin fetch, затем открывает URL Google из ответа. Каждая попытка получает отдельную cookie. Callback может зарезервировать попытку только один раз, а выход может отозвать её во время обмена. Адрес callback и адрес возврата определяются серверной настройкой. Ответы авторизации имеют `Cache-Control: no-store` и `Referrer-Policy: no-referrer`. [Поведение Origin при политиках Referrer-Policy](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Referrer-Policy).

Google применяется только для входа с разрешениями `openid email profile`. В SQLite записываются Google `sub`, имя для интерфейса и HTTPS-адрес аватара Google, если он выдан. Email и токены Google в SQLite и браузер не передаются. API профиля возвращает имя и аватар только для текущей сессии. Профиль отделён от каталога и данных агентов.

## Настройка Google Auth Platform

1. Создайте или выберите проект в [Google Auth Platform](https://console.cloud.google.com/auth/overview). В разделе **Branding** укажите название Melodia, адрес поддержки и контактный email. Для публичного проекта заполните запрашиваемые поля сайта и доменов. [Руководство Google по настройке приложения](https://support.google.com/cloud/answer/15544987).
2. В разделе **Audience** выберите **External** и оставьте статус **Testing** для локальной приёмки. В **Test users** добавьте свои тестовые аккаунты. Для приложения Workspace можно выбрать **Internal** и использовать аккаунты организации. В документации Google указано, что базовые OIDC scopes входят в исключение из ограничения по списку тестовых пользователей. [Правила Audience](https://support.google.com/cloud/answer/15549945).
3. В разделе **Data Access** выберите только `openid`, `https://www.googleapis.com/auth/userinfo.email` и `https://www.googleapis.com/auth/userinfo.profile`, если консоль предлагает настроить эти scopes. В запросах Melodia использует эквивалентные `openid email profile`. [Справочник Google OpenID Connect](https://developers.google.com/identity/openid-connect/reference).
4. В **Clients** нажмите **Create client**, выберите **Web application**, укажите имя и добавьте в **Authorized redirect URIs** ровно `http://127.0.0.1:5173/api/auth/google/callback`. Без завершающего слеша. Для серверного OAuth поле **Authorized JavaScript origins** можно оставить пустым. Если выбираете `localhost` вместо `127.0.0.1`, зарегистрируйте `http://localhost:5173/api/auth/google/callback`, выставьте `MELODIA_PUBLIC_ORIGIN=http://localhost:5173` и открывайте приложение по этому адресу. Google требует точного совпадения схемы, хоста, порта и пути. [Инструкция Google для веб-серверов](https://developers.google.com/identity/protocols/oauth2/web-server).
5. Сохраните Client ID и Client Secret в существующем корневом `.env` по [примеру](../.env.example). Добавьте строки вручную, чтобы сохранить настройки других сервисов. Используйте `MELODIA_ENV=development` и `MELODIA_PUBLIC_ORIGIN=http://127.0.0.1:5173` для основного сценария. `MELODIA_AUTH_DB` по умолчанию указывает на `data/auth.db`.

## Локальный запуск и ручная приёмка

1. Из корня репозитория запустите FastAPI в отдельном терминале.

   ```powershell
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   .\.venv\Scripts\python.exe -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --no-access-log
   ```

2. Во втором терминале запустите Vite с фиксированным портом.

   ```powershell
   cd frontend
   npm ci
   npm run dev -- --port 5173 --strictPort
   ```

3. В приватном окне откройте [Melodia](http://127.0.0.1:5173). Убедитесь, что доступны карта и каталог, а в шапке видна кнопка «Войти». Нажмите её, выберите тестовый аккаунт Google и завершите вход. После возврата откройте профиль и проверьте имя, аватар и кнопку «Выйти». Обновите страницу и убедитесь, что профиль остаётся доступен.
4. Проверьте playback и переход в AI Lab. Выберите другую эпоху, выйдите через меню профиля и убедитесь, что снова видна кнопка «Войти» и выбранная эпоха остаётся открытой. Обновите страницу, чтобы убедиться, что выход сохранился. Войдите ещё раз тем же аккаунтом. Выход завершает сессию Melodia, поэтому Google может предложить уже выбранный аккаунт.
5. Повторите вход со вторым тестовым аккаунтом в отдельном профиле браузера. В каждом окне должен отображаться профиль своего аккаунта. Выход из одного окна не должен завершать сессию другого. Для проверки отказа прервите согласие на странице Google, когда она предложит отмену. После возврата должен сохраниться гостевой доступ и появиться сообщение об отмене.
6. Локально при необходимости проверьте атрибуты cookie и статус `204` у выхода через DevTools. Передавайте в отчёте только итог проверки и коды ошибок. Исключайте значения cookie, запросы и ответы OAuth, скриншоты профилей и сетевые дампы.
7. Для TASK-010.1 повторите вход и выход пять раз. В одном цикле нажмите «Войти» сразу после запуска исследования, а после возврата выйдите из профиля во время нового исследования. Убедитесь, что переход на Google закрыл предыдущий поток, а выход сохранил ход текущего исследования. Один раз перезагрузите страницу при работающем AI Lab. Если слот ещё занят, AI Lab должен показать ожидание и восстановиться после освобождения слота либо предложить повтор. При проблеме передайте фиксированный код из [памятки](TROUBLESHOOTING.md#task-0101--google-oauth-и-sse).

## Повторный вход и проверка времени

В приложении один экземпляр Google OIDC на процесс FastAPI. Authlib создаёт HTTP-клиент для каждого обмена и кэширует discovery и JWKS в метаданных. Когда идентификатор ключа неизвестен, Authlib обновляет JWKS и проверяет тот же токен. Каждый вход использует отдельные `state`, `nonce` и PKCE verifier. Обмен кода выполняется один раз.

Authlib 1.9.12 проверяет ID-токен через `parse_id_token` с допуском в 30 секунд. Библиотека получает текущее время при проверке каждого токена и сравнивает его с `iat`, `exp` и `nbf`, если это поле присутствует. При целочисленных секундах `iat` и `nbf` могут опережать часы backend ровно на 30 секунд. Для `exp` граница исключительная, поэтому токен отклоняется ровно через 30 секунд после истечения срока. При отказе подробный код доступен в журнале backend и в заголовке `X-Melodia-OAuth-Diagnostic`. [Поля ID-токена Google](https://developers.google.com/identity/openid-connect/openid-connect#obtainuserinfo) · [Диагностика](TROUBLESHOOTING.md#task-0102--диагностика-id-токена).

## Production

Для отдельного production-клиента Google используйте адрес вида `https://<ваш-домен>/api/auth/google/callback` с фактическим публичным доменом. Для `MELODIA_PUBLIC_ORIGIN` укажите тот же origin без пути и без завершающего слеша, а для `MELODIA_ENV` установите `production`. Сервер отклоняет HTTP-конфигурацию в этом режиме.

Отдавайте собранный интерфейс и `/api/*` с одного HTTPS-origin. При терминации TLS передавайте исходный `Host` и `X-Forwarded-Proto: https`. Настройте Uvicorn доверять forwarded-заголовкам только от адреса своего прокси. В production FastAPI отклоняет запросы, которые видит как HTTP. Прокси должен исключать query string callback из access-логов, а также исключать заголовки авторизации, cookie и тела запросов и ответов OAuth из диагностических записей. Запускайте Uvicorn с `--no-access-log`. Храните `.env` и каталог SQLite вне публичного web-root.
