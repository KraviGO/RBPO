# Индекс свидетельств (Evidence Index)

Задача 6.5, M3. Карта переходов от приоритетных угроз и условий допуска к фактическим проверкам кандидата.

## Рассматриваемый кандидат

- Версия: коммит `main` с тегом `ek3`. Код, тесты, Dockerfile, Compose и workflow совпадают с [`8c2e5e8`](https://github.com/KraviGO/RBPO/commit/8c2e5e82923f89e5157b70a03133cd5413a09f6d) и [`e95dc5a`](https://github.com/KraviGO/RBPO/commit/e95dc5a450bd196df78b5ba25dd0674178a9c3a4); после них менялся только Markdown. Проверка: `git diff --stat 8c2e5e8 ek3 -- . ':(exclude)*.md' ':(exclude)docs/**'` пустой.
- Образы: API `sha256:edc090e46d0d6852734e4cc21119d1d2b2845ed52fd517daeb64d93489a021d6`, обработчик `sha256:46398ce7ed8d405751d15f2bfac72b9a6589898a2de57f0c7c788d4ff9a23b14` (digest конфигурации, `linux/amd64`, [артефакт S11 на `e95dc5a`](https://github.com/KraviGO/RBPO/actions/runs/49104626817/artifacts/16672676001)).
- Стенд: Compose из [`compose.yaml`](../../compose.yaml), PostgreSQL 16, заглушка распознавания, учебные данные. Порядок — [инструкция воспроизведения](reproduce.md).
- Реестр: [findings-register.md](../findings-register.md). Решение: [release-decision.md](release-decision.md).

## Ключевые цепочки

| ID | Свойство, связи | Свидетельство для кандидата | Вывод и ограничения |
| --- | --- | --- | --- |
| E-01 | Доступ только по роли в пространстве. [T-07](../threat-model.md#t-07), [T-08](../threat-model.md#t-08) → [SR-06](../security-requirements.md#sr-06)–[SR-08](../security-requirements.md#sr-08) → [D-01](../design-decisions.md#d-01); условие G-01 | [EC-01](../evidence/EC-01-workspace-access.md), [test_access.py](../../tests/test_access.py), [test_ec01_access.py](../../tests/test_ec01_access.py), [test_support.py](../../tests/test_support.py); [JUnit 130 тестов](https://github.com/KraviGO/RBPO/actions/runs/49104626830/artifacts/16672277474); MC-03 в [артефакте DAST](https://github.com/KraviGO/RBPO/actions/runs/49051732569/artifacts/16650310895) | G-01 выполнено. ZAP шёл от одной роли, остальные роли покрыты тестами |
| E-02 | Подлинное и однократное платёжное уведомление. [T-12](../threat-model.md#t-12)–[T-14](../threat-model.md#t-14) → [SR-09](../security-requirements.md#sr-09) → [D-03](../design-decisions.md#d-03); условие G-02 | [EC-03](../evidence/EC-03-payment-notification.md), [test_payment_notifications.py](../../tests/test_payment_notifications.py), [test_request_limits.py](../../tests/test_request_limits.py); MC-04–MC-06 в артефакте DAST | G-02 выполнено. Провайдер в DAST не сканировался |
| E-03 | Недоверенный файл и учёт минут. [T-01](../threat-model.md#t-01)–[T-03](../threat-model.md#t-03) → [SR-01](../security-requirements.md#sr-01)–[SR-03](../security-requirements.md#sr-03), [SR-10](../security-requirements.md#sr-10) → [D-02](../design-decisions.md#d-02), [D-03](../design-decisions.md#d-03); условие G-03 | [EC-02](../evidence/EC-02-upload-validation.md), [test_media_flow.py](../../tests/test_media_flow.py), [test_minutes.py](../../tests/test_minutes.py), [test_support_retry_minutes.py](../../tests/test_support_retry_minutes.py); `SMOKE OK` в [reproduce.md](reproduce.md#базовые-результаты-и-материалы-для-индекса) | G-03 выполнено в пределах приложения. Общесистемные лимиты и автоудаление по сроку не проверены |
| E-04 | SAST и секреты. [AVC-01](../evidence/AVC-01-sast-secrets.md); F-01–F-04 | [Semgrep](https://github.com/KraviGO/RBPO/actions/runs/49104626814) и [Gitleaks](https://github.com/KraviGO/RBPO/actions/runs/49104626849) на `e95dc5a` | Подтверждённых находок нет; F-03, F-04 неприменимы вне тестов |
| E-05 | SBOM, SCA, образы. [AVC-02](../evidence/AVC-02-supply-chain.md); F-05–F-07; условие G-04 | [Артефакт S11 на `e95dc5a`](https://github.com/KraviGO/RBPO/actions/runs/49104626817/artifacts/16672676001), [триаж M2](../findings-register.md#триаж-m2-перед-выпуском) | F-05, F-07 закрыты. F-06 открыт, не блокирует (см. решение) |
| E-06 | DAST и ручные проверки. [AVC-03](../evidence/AVC-03-dast.md), [область](../../dast/scope.md); F-08–F-10; SR-05, SR-09, SR-11 | Базовый прогон `2213bed`, повторный [на `e0820a2`](https://github.com/KraviGO/RBPO/actions/runs/49016316641), прогон после интеграции [на `8c2e5e8`](https://github.com/KraviGO/RBPO/actions/runs/49051732569/artifacts/16650310895) | F-08, F-09 закрыты с повторной проверкой. F-10 открыт, решение за M1 |

## Пробелы и воспроизводимость

- Пробелы: общесистемные ограничения памяти и диска (SR-02); автоудаление исходников по сроку (SR-03); TLS, обратный прокси, ограничение частоты входа и учебный провайдер вне области DAST; достижимость F-06 не установлена.
- Для `e95dc5a` и коммита `ek3` DAST в CI пропущен фильтром изменений Markdown; действует прогон на `8c2e5e8` с тем же кодом.
- Повторить ключевые проверки: [reproduce.md](reproduce.md) (сборка, `SMOKE OK`, тесты, SBOM и Trivy), DAST — [`scripts/dast/run_dast.sh`](../../scripts/dast/run_dast.sh) по [области](../../dast/scope.md).
- Вывод теряет силу при изменении кода, образов, Compose или workflow после `ek3`: нужны новые прогоны CI и DAST и новое решение.
