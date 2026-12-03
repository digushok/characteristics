# Характеристики Ozon на сервере

Тот же код, что и в .exe, в Docker-образе `ghcr.io/digushok/characteristics`.

## Установка (OpenMediaVault 8, плагин Compose)

1. Services → Compose → Files → **Add**, имя `characteristics`, вставить содержимое [compose.yml](compose.yml) → Save.
2. Кнопка **Up**.
3. Доступ через Tailscale — отдельный порт, чтобы не задеть другие программы (Ozon rFBS на 8766, Поставки на 8443):

       docker exec tailscale tailscale serve --bg --https=8444 http://127.0.0.1:8768

   Открывать: `https://kucha.tailc40790.ts.net:8444/`. **`tailscale serve reset` не делать** — сотрёт правила других программ.

## Перенос с Windows

Скопируйте содержимое `%APPDATA%\Характеристики Ozon\data` в папку данных из `compose.yml`
(или: Настройки → «Сохранить копию настроек» на компьютере и «Загрузить из файла» на сервере).

## Обновление

OMV → Compose → Files → `characteristics` → **Pull**, затем **Up**.
