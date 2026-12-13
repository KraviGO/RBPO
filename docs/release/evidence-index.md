# Индекс свидетельств выпуска

## 6.7 (M1). Отзыв доступа к экспорту расшифровки

Рабочий снимок продукта — [`3cfdd1f8f4d2db247d30e8b2a3d939ffdd647b1c`](https://github.com/KraviGO/RBPO/commit/3cfdd1f8f4d2db247d30e8b2a3d939ffdd647b1c), ветка PR #40. В этом checkout локально изменён только `tests/test_stage3_integration.py` (Git blob `be0180824046f0de61342263dd9583fffcd6d107`). Тот же тест прошёл на базе PR #39, [`8f83f4045a45dad80ed520ee67b6c154dc340c54`](https://github.com/KraviGO/RBPO/commit/8f83f4045a45dad80ed520ee67b6c154dc340c54).

Стенд — Python 3.12, PostgreSQL 16.2, FastAPI TestClient и синтетическая аудиозапись с локальным обработчиком в режиме `stub`. Образ не использован: тест выполняет маршруты и транзакции непосредственно из проверяемого checkout. Итоговый SHA выпуска и идентификатор условия `G-*` для этого сценария на момент проверки не зафиксированы. [Сводный триаж и контрпример](../findings-register.md#67-m1-экспорт-после-отзыва-членства)

<a id="e-m1-01"></a>

| ID | Свойство и связи | Фактическое свидетельство | Вывод и граница |
| --- | --- | --- | --- |
| E-M1-01 | После исключения из пространства текущая сессия не даёт повторно выгрузить TXT/SRT. [T-06](../threat-model.md#t-06), [T-07](../threat-model.md#t-07), [SR-06 / AC-06.13](../security-requirements.md#ac-06.13), [AC-06.15](../security-requirements.md#ac-06.15), [D-01](../design-decisions.md#d-01). | [Расширенный сквозной тест](../../tests/test_stage3_integration.py) и [EC-01](../evidence/EC-01-workspace-access.md) выполнены на обоих SHA — по 2 теста прошли, пропусков нет, код выхода 0. Для бывшего наблюдателя сессия действительна, TXT/SRT недоступны. У владельца содержимое совпадает с исходным. | Пробел по TXT/SRT закрыт на проверенном снимке. Вывод для итогового критерия допуска зависит от повторения на итоговом SHA. Проверка ограничена экспортом расшифровки через API. |

### Воспроизведение

На проверяемом checkout с тестом из этого коммита установите зависимости `.[test]` и направьте `TRANSCRIBO_TEST_DATABASE_URL` на отдельную учебную PostgreSQL 16. Для сквозного сценария нужны `ffmpeg` и `ffprobe` по [инструкции воспроизведения](reproduce.md). Из корня репозитория выполните:

```bash
python -m pytest -q -rs \
  tests/test_ec01_access.py::test_ec01_foreign_transcript_isolation \
  tests/test_stage3_integration.py::test_shared_invitation_assigns_media_role_and_revocation_removes_access
```

Ожидаемый результат — `2 passed` без пропусков. Повторить на итоговом SHA и при изменении проверки членства, сессий или маршрута экспорта.
