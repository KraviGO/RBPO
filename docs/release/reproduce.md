# Воспроизведение проверок перед выпуском

Инструкция M2 по задаче 6.4. Проверенная база — [`e95dc5a450bd196df78b5ba25dd0674178a9c3a4`](https://github.com/KraviGO/RBPO/commit/e95dc5a450bd196df78b5ba25dd0674178a9c3a4). Для итоговой проверки используйте полный SHA кандидата из решения о выпуске и приложите результаты именно этого запуска. Идентификаторы образов и отчёты базовой проверки приведены ниже.

## Окружение и данные

- Docker с Linux-контейнерами и Compose v2 или новее, Git, Bash, `curl` и `openssl`. Скрипт проверки стенда использует стандартную библиотеку Python 3.12 или новее. Для тестов приложения используйте Python 3.12, PostgreSQL 16, `ffmpeg` и `ffprobe`.
- Сборка загружает зависимости и модель Whisper `tiny`. Для сквозного теста ниже настройка `stub` даёт фиксированный результат на синтетическом WAV. Для проверки реального распознавания используйте `whisper` и запись с синтезированной речью. Учебная оплата проходит через локальный `payment_stub`.
- Для SBOM и анализа установленных пакетов скрипт использует закреплённые образы Syft 1.57.2 и Trivy 0.77.0. Снимок базы Trivy, платформу и ID фактических образов сохраняет каждый прогон. [Скрипт S11](../../scripts/s11-scan.sh)

## 1. Проверка версии и сборка

В отдельной чистой копии репозитория переключитесь на полный SHA, выбранный для проверки. Из корня этой копии запишите SHA и версии инструментов.

```bash
test -z "$(git status --porcelain)"
git rev-parse HEAD
docker version
docker compose version
python3 --version
```

Следующий блок запускается в Bash из корня копии. Имя Compose-проекта и файл настроек создаются для одного прогона. Проверьте, что локальные порты 18000 и 18081 свободны. При необходимости измените оба значения. В конце команда `down --volumes` удаляет тома только этого временного стенда.

```bash
(
  set -euo pipefail
  scratch=$(mktemp -d)
  project="transcribai-ek3-check-$$"
  export TRANSCRIBO_API_PORT=18000 TRANSCRIBO_PAYMENT_PORT=18081
  umask 077
  {
    printf 'TRANSCRIBO_DB_PASSWORD=%s\n' "$(openssl rand -hex 32)"
    printf 'TRANSCRIBO_PAYMENT_WEBHOOK_SECRET=%s\n' "$(openssl rand -hex 32)"
    printf 'TRANSCRIBO_RECOGNIZER=stub\n'
  } > "$scratch/compose.env"
  compose() { docker compose --env-file "$scratch/compose.env" -p "$project" "$@"; }
  cleanup() {
    compose down --volumes
    rm -f -- "$scratch/compose.env"
    rmdir -- "$scratch"
  }
  trap cleanup EXIT

  compose build api worker
  compose --parallel 1 up --no-build --wait --wait-timeout 90
  compose ps
  curl -fsS "http://127.0.0.1:$TRANSCRIBO_API_PORT/health"
  printf '\n'
  python3 -I scripts/smoke_stack.py --expect-stub

  for role in api worker; do
    compose exec -T "$role" sh -ec '
      test "$(id -u)" -eq 10001
      python --version
      ffprobe -version | head -1
    '
  done
)
```

Сервисы создаются последовательно, чтобы первый запуск не заполнял общий медиа-том одновременно из двух образов. Ожидается завершение миграций, готовность сервисов и `{"status":"ok"}`. Скрипт заканчивается строкой `SMOKE OK`: создана учебная учётная запись, загружен WAV, задача дошла до `ready`, TXT содержит текст заглушки, учебная оплата активировала Pro. Проверка UID подтверждает запуск API и обработчика под пользователем 10001. [Сценарий проверки](../../scripts/smoke_stack.py)

## 2. Тесты PostgreSQL

Создайте отдельную учебную PostgreSQL 16 и установите зависимости по [разделу запуска без Compose](../../PROJECT.md#запуск-без-compose). В активном окружении Python 3.12 проверьте, что `TRANSCRIBO_TEST_DATABASE_URL` указывает на эту БД. Для пароля при необходимости задайте `PGPASSWORD` локально. Из корня кандидата выполните:

```bash
: "${TRANSCRIBO_TEST_DATABASE_URL:?Укажите адрес отдельной PostgreSQL 16}"
mkdir -p reports/ek3
python -m pip check
python -m pytest -q -rs --junitxml=reports/ek3/junit.xml
```

Ожидается успешное завершение тестов без пропусков. Базовый CI-прогон дал 130 успешных тестов и одно предупреждение. Полный набор включает проверки формата медиа, лимитов, доступа, обработки задач, подписки и ошибок. CI сохраняет `junit.xml`, список образов и `checked_commit.txt` в артефакте `stage-4-<SHA>`. [Workflow](../../.github/workflows/ci.yml) · [Базовый JUnit](https://github.com/KraviGO/RBPO/actions/runs/49104626830/artifacts/16672277474)

## 3. Состав и анализ образов

Из той же чистой копии запустите S11. Первый запуск загружает базу Trivy. Для сравнения двух сборок на одном снимке базы укажите `S11_REUSE_TRIVY_DB=1` при втором запуске.

```bash
bash scripts/s11-scan.sh "reports/ek3/s11-$(git rev-parse --short HEAD)"
```

Ожидаются два файла CycloneDX `*.sbom.cdx.json`, два `*.sca.json`, два `*.image.json`, а также `checked_commit.txt`, `build-inputs.sha256`, `image-ids.tsv`, `image-config-digests.tsv` и `trivy-version.json`. Проверьте совпадение SHA с кандидатом и запишите платформу, идентификаторы образов, версию базы и статус [F-06](../findings-register.md#триаж-m2-перед-выпуском). Завершение сканера с кодом 0 подтверждает получение отчётов. Для вывода о находках нужно прочитать JSON. Для сравнения платформ и сборок используйте манифесты нужного прогона. [Workflow S11](../../.github/workflows/supply-chain.yml) · [Базовый артефакт S11](https://github.com/KraviGO/RBPO/actions/runs/49104626817/artifacts/16672676001)

## Базовые результаты и материалы для индекса

Локальный прогон 13.12.2026 на коде `e95dc5a` прошёл по блоку из раздела 1. Окружение: Docker 29.7.2, Compose 5.4.0, Python хоста 3.14.7. Оба образа запустились с Python 3.12.16 и FFprobe 7.1.6, проверки UID прошли, скрипт вернул `SMOKE OK`. При первом, параллельном создании сервисов Docker вернул ошибку на общем томе. Повтор с `--parallel 1` завершился успешно.

| Проверка | Результат на указанной базе | Первичный материал |
| --- | --- | --- |
| Сборка и тесты | 130 тестов прошли на PostgreSQL | [JUnit и SHA](https://github.com/KraviGO/RBPO/actions/runs/49104626830/artifacts/16672277474) |
| SBOM и Trivy | API и обработчик, `linux/amd64`, база Trivy от `2026-12-13T07:11:10Z`. По Python ноль сигналов. Системные находки остаются в реестре. | [S11 и манифесты](https://github.com/KraviGO/RBPO/actions/runs/49104626817/artifacts/16672676001) · [Триаж F-06](../findings-register.md#триаж-m2-перед-выпуском) |
| SAST и секреты | Оба workflow завершились успешно | [Semgrep](https://github.com/KraviGO/RBPO/actions/runs/49104626814) · [Gitleaks](https://github.com/KraviGO/RBPO/actions/runs/49104626849) |
| DAST | Для выбранной базы автоматический запуск пропущен фильтром изменений Markdown. Сохранён результат предыдущего интеграционного прогона. | [AVC-03](../evidence/AVC-03-dast.md) · [Артефакт на `8c2e5e8`](https://github.com/KraviGO/RBPO/actions/runs/49051732569/artifacts/16650310895) |

В артефакте S11 на `e95dc5a` digest конфигурации образа API — `sha256:edc090e46d0d6852734e4cc21119d1d2b2845ed52fd517daeb64d93489a021d6`, обработчика — `sha256:46398ce7ed8d405751d15f2bfac72b9a6589898a2de57f0c7c788d4ff9a23b14`. Для решения о выпуске свяжите отчёты с полным SHA, платформой и фактическими digest образов выбранного кандидата. Ссылки на проверки приёма медиа и разбор цепочки поставки приведены в [EC-02](../evidence/EC-02-upload-validation.md) и [AVC-02](../evidence/AVC-02-supply-chain.md).
