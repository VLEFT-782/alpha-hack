# Сценарии проверки

По этим сценариям эксперт убеждается, что решение работает (REQ-DOC-007, REQ-QLT-001, REQ-QLT-002). Каждый можно пройти руками в браузере по [путеводителю](../product/demo-guide.md#сценарий-проверки-на-5-минут) или через API по [коллекции](postman_collection.json). Колонка «Автотест» называет тест, который проверяет то же самое машиной; файлы в `backend/tests/`.

Учётные записи и тестовые ИНН: [путеводитель](../product/demo-guide.md#учётные-записи). Данные синтетические.

> **Режим процесса.** Сценарии 10–13, 15 и 18 (автоматические решения, другие условия, договор, выдача) идут в расширенном режиме (`PROCESS_EXTENDED=1`, включён по умолчанию, [ADR-0017](../decisions/0017-bank-side-and-lifecycle.md)). Режим [спецификации](../features/bank-workplace/spec.md) (`PROCESS_EXTENDED=0`): все заявки идут специалисту, процента нет, специалист только одобряет или отказывает; его проверяют `test_manual_mode.py` и блок «Режим из спецификации» в README.

## Путь клиента

| № | Сценарий | Шаги | Ожидаемый результат | Автотест |
|---|---|---|---|---|
| 1 | Регистрация и вход | `/register`, заполнить, войти | Кабинет открыт; неверный пароль даёт общее сообщение, после пяти неудач вход закрыт на 15 минут | `test_web.py::test_login_locks_after_failures` |
| 2 | Компания по ИНН | ИНН `7701000019` | Карточка реестра появляется без перезагрузки, ввод названия и адреса не нужен | `test_web.py::test_company_page_shows_loading_then_registry_card` |
| 3 | Неверный или неизвестный ИНН | `1234567890`, затем любой верный не из списка | «Проверьте ИНН» без обращения к реестру; «не найдена в реестре» | `test_web.py::test_invalid_inn_is_explained_without_calling_registry`, `test_live.py::test_unknown_company_is_not_found` |
| 4 | Ликвидированная компания | ИНН `7701000026` | Путь останавливается с объяснением | `test_live.py::test_liquidated_company_stops_the_path` |
| 5 | Реестр недоступен | ИНН `7701000040` | «Реестр временно недоступен», запрос повторяется сам, подача закрыта | `test_web.py::test_registry_outage_is_explained_and_retried` |
| 6 | Подбор продукта | Анкеты, «Подобрать продукт», двигать ползунки | Вердикт и платёж по каждому продукту пересчитываются сразу, у неподходящих причины | `test_web.py::test_sliders_recalculate_offers_without_reloading` |
| 7 | Подача закрыта, пока данные не готовы | Открыть подбор до согласия на БКИ | Варианты ориентировочные, кнопка подачи недоступна, список «что нужно» | `test_web.py::test_submit_button_is_disabled_until_dossier_is_complete` |
| 8 | Повторная отправка | Дважды отправить одну форму или один `Idempotency-Key` | Одна заявка | `test_web.py::test_double_submit_returns_the_same_application`, `test_api.py::test_repeated_submission_returns_same_application` |
| 9 | Отзыв согласия на БКИ | «Отозвать согласие» | Данные БКИ уходят из досье и из расчёта | `test_web.py::test_consent_can_be_revoked_and_bureau_data_leaves_the_page` |

## Решение и рассмотрение

| № | Сценарий | Шаги | Ожидаемый результат | Автотест |
|---|---|---|---|---|
| 10 | Автоматическое одобрение | `7701000019`, оборотный кредит 1 000 000 ₽ на 24 месяца | «В обработке» без процента, через 3 секунды «Одобрена» и «Перейти к оформлению» | `test_lifecycle.py::test_clear_case_is_approved_automatically_and_recorded` |
| 11 | Передача специалисту | `7701000058` (нет истории) | Клиент видит «В обработке» и вероятность в процентах; заявка в очереди специалиста с причиной «Нет кредитной истории» | `test_bank_web.py::test_officer_counter_offer_reaches_client_who_accepts` |
| 12 | Автоматический отказ | `7701000065`, овердрафт 500 000 ₽ на 12 месяцев | «Отказ» с причиной про просрочки и предложением подобрать другой продукт | `test_lifecycle.py::test_three_delinquencies_are_rejected_with_plain_reason` |
| 13 | Одна оценка, разные исходы | 4 000 000 ₽ по оборотному и по инвестиционному | Оборотный к специалисту (выше лимита автоодобрения), инвестиционный одобрен сам | `test_decision.py::test_same_score_differs_by_product` |
| 14 | Очередь и взятие | Специалист берёт заявку; второй специалист пытается взять её же | Второй получает «уже взял другой специалист» | `test_lifecycle.py::test_officer_takes_and_second_officer_is_refused` |
| 15 | Другие условия | Специалист предлагает 500 000 ₽; клиент принимает | У клиента без перезагрузки появляется предложение; после принятия «Одобрена» с новой суммой; в истории «Клиент принял условия» | `test_bank_web.py::test_officer_counter_offer_reaches_client_who_accepts`, `test_api.py::test_officer_counter_offer_and_client_sees_same_status` |
| 16 | Отказ специалиста без пояснения | «Отказать» с пустым пояснением | Решение не сохраняется: нужно объяснение для клиента | `test_bank_web.py::test_officer_rejection_without_note_is_explained` |
| 17 | Повтор решения | Отправить решение дважды | Второе отклонено, в истории одна запись | `test_lifecycle.py::test_officer_approval_is_recorded_once_with_actor` |
| 18 | Подписание и выдача | «Перейти к оформлению», отметить ознакомление, подписать | «Договор подписан», через 5 секунд «Кредит выдан»; у банка «Выдан» | `test_bank_web.py::test_full_path_to_disbursement`, `test_live.py::test_extended_path_ends_with_disbursement` |
| 19 | Отзыв заявки | «Отозвать заявку» до решения | «Заявка отозвана», фоновое решение её не трогает | `test_lifecycle.py::test_client_withdraws_while_processing` |

## Роли, поддержка, аудит

| № | Сценарий | Шаги | Ожидаемый результат | Автотест |
|---|---|---|---|---|
| 20 | Разделы по ролям | Клиент открывает `/bank/applications`; сотрудник открывает `/cabinet` | Клиенту 403; сотрудник попадает на своё рабочее место | `test_bank_web.py::test_staff_login_opens_workplace_and_client_pages_are_closed` |
| 21 | Поддержка не решает по кредиту | Сотрудник поддержки отправляет решение по заявке | 403, статус не меняется | `test_lifecycle.py::test_support_and_client_cannot_decide`, `test_bank_web.py::test_support_cannot_open_officer_pages` |
| 22 | Чат с файлом | Клиент открывает обращение с PDF; поддержка берёт и отвечает | Ответ появляется у клиента без перезагрузки; файл скачивается; чужой клиент получает 404 | `test_bank_web.py::test_chat_with_file_and_reply` |
| 23 | Неподходящий файл | Приложить файл не PDF, PNG или JPEG (проверка по содержимому) | «Подходят только PDF, PNG и JPEG», обращение не создано | `test_bank_web.py::test_wrong_file_type_is_rejected_on_page` |
| 24 | Исправление ФИО | Зарегистрироваться с прежней фамилией (например, Петрова Анна Сергеевна), ИНН `7701000019`, роль «Руководитель»: подача закрыта «ФИО не совпало». На странице компании «Написать в поддержку», приложить документ; поддержка берёт обращение и исправляет ФИО на «Иванова Анна Сергеевна» | Новое ФИО видно сразу, блокировка подачи снимается, в журнале прежнее и новое ФИО, основание, сотрудник | `test_support.py::test_name_correction_unblocks_submission_and_is_audited` |
| 25 | Очередь поддержки | Два обращения, взять первое, вернуть | Свободные от старых к новым; возвращённое снова первое | `test_support.py::test_queue_is_oldest_first_and_return_keeps_order` |
| 26 | Доступ к чужой компании | Второй пользователь вводит ИНН чужой компании, запрашивает доступ; владелец открывает | Компания появляется у второго; он участник и не может подать заявку | `test_bank_web.py::test_access_request_through_pages`, `test_support.py::test_member_sees_dossier_but_cannot_submit` |
| 27 | Журнал аудита | Сотрудник открывает «Журнал» | Подача, автоматическое решение с основанием, действия людей с исполнителем и временем | `test_bank_web.py::test_audit_lists_decisions_for_staff` |

## Надёжность и контракт

| № | Сценарий | Шаги | Ожидаемый результат | Автотест |
|---|---|---|---|---|
| 28 | Состояние переживает перезапуск | Подать заявку, `docker compose restart server` | Заявка и её статус на месте, фоновое решение продолжается | `test_postgres.py` (хранилище); перезапуск контейнера вручную |
| 29 | Контракт API | Сравнить `openapi.json` с приложением | Совпадает; каждый запрос коллекции есть в контракте | `test_health.py::test_openapi_matches_saved_contract`, `test_api.py::test_request_collection_matches_contract` |
| 30 | Коллекция проходит целиком | Collection Runner по коллекции на запущенном сервере | Все проверки зелёные | `test_live.py::test_request_collection_passes_against_server` |

## Проводник

[Фича](../features/guided-experience/spec.md). Сценарии 34, 36 и 37 идут в расширенном режиме; остальные в обоих.

| № | Сценарий | Шаги | Ожидаемый результат | Автотест |
|---|---|---|---|---|
| 31 | Что это значит для бизнеса | `7701000019`, выручка 24 000 000 ₽, подбор 1 000 000 ₽ на 24 мес. | У подходящих продуктов блок: платёж в рублях и долях выручки, остаток после платежей, переплата, срок на 12 мес. дольше, вывод из закрытого списка | `test_guided_web.py::test_offers_show_what_conditions_mean_for_the_business`, `test_guidance.py::test_conclusion_comes_from_the_closed_list_by_share_band` |
| 32 | План у неподходящего продукта | Выручка 6 000 000 ₽, подбор 5 000 000 ₽ на 24 мес. | «Снизьте сумму до X» и «Увеличьте срок до N» со ссылкой на подбор с подставленными значениями | `test_guided_web.py::test_unsuitable_product_gets_a_step_with_the_largest_fitting_amount` |
| 33 | План при отказе | Отказ по оценке риска; отказ из-за трёх просрочек (`7701000065`) | В первом случае сумма по критериям подбора и совет по факторам оценки; во втором только «подайте позже» и чат | `test_guided_web.py::test_rejection_by_risk_offers_amount_step_and_factor_advice`, `test_guided_web.py::test_rejection_by_delinquencies_advises_to_wait_without_amount_step` |
| 34 | Ожидание без лишнего | Заявка «В обработке» и у специалиста | Нет плана, есть «Ожидайте решения» и чат; в странице нет 30% и лимита автоодобрения | `test_guided_web.py::test_application_with_specialist_has_no_plan_and_no_hidden_thresholds` |
| 35 | Живой статус | Две заявки у специалиста; специалист берёт первую | «Перед вашей заявкой в очереди: 1», затем «Заявку рассматривает специалист банка»; время изменения и сверки | `test_guided_web.py::test_waiting_client_sees_how_many_are_ahead_and_when_taken_the_specialist` |
| 36 | Кто решил | Автоматическое одобрение; решение специалиста | «Решено системой» у клиента и специалиста; «Решено специалистом банка» у клиента и «Решено: ФИО» у специалиста | `test_guided_web.py::test_decision_label_tells_who_decided`, `test_specialist_guidance.py::test_officer_decision_shows_the_officer_name_on_the_card` |
| 37 | Как получено решение и воспроизведение | Специалист открывает карточку с автоматическим решением, «Воспроизвести решение» | Версия правил и шесть правил со значением, порогом и итогом; «Пересчёт совпал»; при смене правил «отличается» и «Версия правил изменилась» | `test_specialist_guidance.py::test_card_explains_the_automatic_decision_rule_by_rule`, `test_specialist_guidance.py::test_replay_shows_a_difference_and_a_changed_rules_version` |
| 38 | Есть обновления | Открыть заявку, дождаться решения, не открывая её | Колокольчик в шапке есть всегда; после решения на нём отметка «1», число во вкладке; после открытия заявки отметки нет; взятие в работу отметку не даёт | `test_guided_web.py::test_updates_mark_counts_changed_applications_and_clears_on_open`, `test_guided_web.py::test_updated_application_is_marked_in_the_list_until_opened`, `test_guided_web.py::test_taking_into_work_does_not_raise_the_updates_mark` |
| 39 | История для клиента | Специалист открывает карточку дважды за 5 минут и снова через 20 | Одна запись «Сотрудник банка открыл заявку», потом вторая; без имени, без «взял в работу» и внутренних причин | `test_guided_web.py::test_officer_opening_the_card_is_in_client_history_once_per_fifteen_minutes`, `test_guided_web.py::test_client_history_shows_only_the_closed_list_of_actions` |
| 40 | Подтверждение и уведомление | Подать заявку; отозвать; подписать договор | После подачи уведомление «Заявка подана» один раз; отзыв, отказ от условий и подписание спрашивают в диалоге, что произойдёт | `test_guided_web.py::test_toast_after_an_action_is_shown_once_from_the_closed_list`, `test_guided_web.py::test_irreversible_actions_are_marked_for_a_confirmation_dialog` |
| 41 | Ни одного тупика | Каждое состояние заявки в обоих режимах; страницы ошибок | «Что дальше» и хотя бы одна кнопка или ссылка; у ошибки путь на главную | `test_no_dead_ends.py` |
| 42 | Очередь и норма | Две заявки ждут дольше 30 минут | Выделены, счётчик «Дольше нормы рассмотрения: 2» | `test_specialist_guidance.py::test_queue_shows_waiting_time_and_counts_applications_over_the_norm` |
| 43 | Без пометок для жюри | `DEMO_TOOLS=1`, страницы плана, смысла условий, истории, правил решения, пути заявки | Оранжевых рамок и ярлычков нет ни в режиме показа, ни без него | `test_guided_web.py::test_demo_mode_draws_no_hint_frames`, `test_guided_web.py::test_no_page_carries_hint_marks` |

## Система насквозь

[Фича](../features/system-observability/spec.md), устройство: [наблюдаемость](observability.md).

| № | Сценарий | Шаги | Ожидаемый результат | Автотест |
|---|---|---|---|---|
| 44 | Номер запроса | Любой запрос; ошибка на странице | Заголовок `X-Request-Id`, тот же номер в журнале и в аудите; страница ошибки показывает номер и ведёт в поддержку с ним | `test_system_web.py::test_audit_written_by_a_request_gets_the_request_id_from_the_header`, `test_system_web.py::test_error_page_links_to_support_with_the_number_prefilled` |
| 45 | Деградация и починка | Специалист на «Системе» выключает реестр; клиент добавляет компанию; реестр включают | Реестр «недоступен», клиент видит честное сообщение, после включения карточка появляется сама | `test_system.py::test_source_goes_down_degrades_and_recovers`, `test_system_web.py::test_system_page_shows_a_down_registry_after_a_demo_fault` |
| 46 | Зависшая заявка | Фон не принял решение дольше 5 минут | Сторож передаёт заявку специалисту и пишет это в аудит | `test_system.py::test_watchdog_hands_a_long_stuck_application_to_a_specialist` |
| 47 | Целостность журнала | «Проверить журнал»; изменить запись в базе | «Цепочка цела»; после правки названа первая испорченная запись | `test_system_web.py::test_chain_check_names_the_first_broken_record`, `test_postgres.py::test_audit_chain_is_intact_on_postgres_and_detects_tampering` |
| 48 | Путь заявки и поиск | Специалист открывает «Путь заявки»; поддержка ищет номер запроса | Переходы, обращения к источникам и номера запросов; поиск находит события запроса | `test_system_web.py::test_officer_sees_the_application_trace_with_transitions_and_sources`, `test_system_web.py::test_lookup_page_is_for_support_and_validates_the_number` |
| 49 | Ограничение частоты | Больше 10 подач за минуту | 429 с `Retry-After`, понятное сообщение | `test_system_web.py::test_submissions_are_limited_with_retry_after` |

## Подбор кредитов, банки и безопасность

Фичи: [карточка кредита](../features/offer-card/spec.md), [кредитный лимит](../features/credit-limits/spec.md), [ограничение запросов](../features/rate-limits/spec.md).

| № | Сценарий | Шаги | Ожидаемый результат | Автотест |
|---|---|---|---|---|
| 50 | Кредиты банков в одной ленте | Открыть подбор | Подходящие карточки своих и других банков идут одной лентой, дешёвые платежи первыми, неподходящие ниже с причинами; ленту подгружает прокрутка | `test_market_offers.py::test_all_banks_are_in_one_basket_without_a_separate_section`, `test_offer_filters.py::test_feed_comes_in_portions_and_continues_on_scroll` |
| 51 | Диапазон суммы и срока | Задать сумму «от — до» | У каждого кредита отдельные карточки на разные суммы, у каждой свой платёж и кнопка заявки | `test_range_offers.py::test_range_gives_several_separate_offers_for_one_product`, `test_range_offers.py::test_range_page_has_separate_cards_for_different_amounts_of_one_loan` |
| 52 | Фильтры и порядок | «Решение сразу», банк, ставка не выше, порядок по сумме | Лента сужается и упорядочивается | `test_offer_filters.py` |
| 53 | Заявка в другой банк | Выбрать кредит другого банка и подать заявку | Проходит тот же смоделированный путь (решение, договор, подписание), в списках название «Банк: программа» | `test_market_offers.py::test_application_to_another_bank_goes_through_the_same_simulated_pipeline` |
| 54 | Кредитный лимит | Подать заявки на тяжёлые продукты | Продукт, не помещающийся в свободный лимит, не подходит с причиной | `test_credit_limits.py::test_submission_is_refused_when_the_limit_is_used_up` |
| 55 | Вероятности и красные флаги | Специалист открывает карточку заявки | Две вероятности модели и красные флаги с цифрами и порогами; решение не меняется | `test_risk_model.py` |
| 56 | Живой сбор банков и сбой | Источник недоступен или шлёт редирект | Остаётся снимок, редиректы не выполняются | `test_market_live.py` |
| 57 | Доступ и чужие данные | Войти другим клиентом, без входа, клиентом в раздел сотрудников | 403 или 404, данные не видны | `test_security.py` |
| 58 | Мусорные данные | Случайные значения во всех параметрах и формах | Ни одной ошибки 500 | `test_fuzz.py` |
| 59 | Нагрузка | 60 и 400 одновременных пользователей | Ошибок сервера нет, после перегрузки сервер отвечает сразу | `backend/scripts/load_test.py`, README раздел «Нагрузка» |
| 60 | Работа с телефона | Открыть подбор на экране 390 px | Нет горизонтальной прокрутки страницы, «Фильтры» и «Что если» свёрнуты, «от» и «до» рядом, цифры карточки в одной строке, поля не приближаются при вводе | `test_mobile_layout.py`, [спецификация](../features/mobile-layout/spec.md) |

## Дополнительные фичи и их совместная работа

| № | Сценарий | Шаги | Ожидаемый результат | Автотест |
|---|---|---|---|---|
| 61 | Анкета из выписки | Загрузить выписку 1С, проверить расчёт, сохранить анкету | График и суммы посчитаны из подходящих операций; до подтверждения факты компании не меняются | `test_bank_statement.py` |
| 62 | Что если | Изменить выручку, платежи или налоговый долг в симуляторе | Показано сравнение условий и мгновенного решения, заявки и факты не меняются | `test_what_if.py` |
| 63 | Второе мнение | Открыть заявку у специалиста при наличии похожих решённых заявок | Похожие исходы, противоречия и совет доступны только специалисту; решение остаётся за ним | `test_second_opinion.py` |
| 64 | Черновик поддержки | Открыть взятое обращение клиента с одобренной заявкой | В расширенном режиме предложено подписание; в ручном режиме показано одобрение без недоступного договора; сообщения не отправляются сами | `test_support_draft.py`, `test_support_draft_modes.py` |
| 65 | Кредитная политика | Открыть `/bank/policy` специалистом (только просмотр: форм и кнопок изменения нет, `POST` даёт 405); на прикладном уровне создать черновик, проверить прошлые заявки, включить другим специалистом, воспроизвести прежнее решение | Страница показывает действующую версию, черновик и историю; действует одна версия; два ключа и аудит соблюдены; старое решение считается по своей версии | `test_credit_policy.py`, `test_credit_policy_postgres.py` |
| 66 | Объединённый интерфейс | Фильтровать продукты, пользоваться симулятором, загрузить выписку через HTMX | Фильтр сохраняет мгновенное решение, симулятор доступен даже при пустом результате, выписка требует подтверждения финансов | `test_visual_integration.py`, `test_no_reload.py` |
