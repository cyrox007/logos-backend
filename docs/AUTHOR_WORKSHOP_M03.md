# M03 — личные заметки и первоначальные записи

Стек поверх M02 backend #45, migration `logos_0023_research_registry`, новый head `logos_0024_author_notes`. Не включает связи с исследованиями/статьями (M04), публичную проекцию, AI или перенос реальных архивов. **Вложения не реализованы и намеренно запрещены** до отдельного полного scope/purpose/owner + ACL gate для медиа (M06): нельзя использовать существующие article images как приватные исследовательские вложения. Нет upload endpoint, source/paste guard запрещает любой img/внешний embed; исходные статьи сохранили прежние возможности.

## Модель

`author_notes`: отдельный owner UID, UUID и текущая версия; название может быть пустым, тело — plain text или canonical HTML, до 128 КиБ UTF-8. Формат зафиксирован при создании. Необязательное происхождение `author`, `dictation`, `quotation`, `paraphrase`, `editor_suggestion`, `ai_suggestion`, `unknown` или null; свободное приватное описание источника/обстоятельств до 8 тыс. символов; отдельное необязательное время наблюдения с часовым поясом (нормализуется в UTC). Это значения, введённые автором, не утверждение достоверности и не вызов AI. Сохраняются в каждой версии; первоначальный снимок v1 не переписывается при коррекции происхождения или расшифровки.

`author_note_revisions`: FK note UUID, version, actor UID, полный JSONB-снимок, вид операции create/revise/archive/trash/restore, timestamp. Нет удаления. Оригинал отдельно читается как v1; текущий текст может изменяться с CAS. Архив и корзина обратимы, с восстановлением предыдущего состояния; корзина не уничтожает запись. Не существует привязки к публикации или исследованию в этой задаче: заметка без исследования работает. M04 добавит связи без копирования.

## Контракт

Все запросы `/api/editor/notes` используют **тот же приватный actor-bound guard M02**, HTTPS same-origin, действующий cookie и заголовок `X-Logos-Research-Actor` с первоначальным UID редактора. Право read/write/create и owner predicate в каждой операции, даже для администратора; foreign/not-found 404, mismatch actor409 с кодом `research_actor_mismatch`, отсутствие актёра422, revoke401, role403. Транзакция с recheck session; no-store. Никаких внешних fetch или публичной выдачи. JSON-body 300 КиБ, текстовые лимиты отдельно.

- `GET /notes?status=active|archived|trashed&before=…` — краткие метаданные, 30 шт./keyset, default active. Без полного тела.
- `POST /notes` — `{uid,title,content,content_format,provenance_kind,provenance_detail,observed_at}`. `uid` v4, title/provenance_detail могут быть пустыми строками; `content_format=text|html`, provenance_kind/observed_at null или допустимое значение. 201 при создании, 200 для того же owner+UUID+SHA первоначального запроса. Изменённый replay 409, чужой UUID не раскрывается.
- `GET /notes/{uid}` — текущая запись. `PUT /notes/{uid}` — `{operation:'revise',expected_version,fields:{title,content,content_format,provenance_kind,provenance_detail,observed_at}}` либо `{operation:'archive'|'trash'|'restore',expected_version}`. Редактируется только active; no-op не делает новую версию. Update conflict не затирает ручные данные.
- `GET /notes/{uid}/history?before=…` и `/history/{version}` — метаданные истории по cursor и отдельный снимок.

HTML проверяется тем же строгим parser/safe citation contract, что и L07 import (без изображений, даже внутреннего media UUID, и без fetch). Plain text хранится буквально, безопасно отображается как текст. Исходная корректная разметка не переписывается. Форматирование использует существующий VisualArticleEditor с локальным no-image режимом, не второй WYSIWYG. История отображает safe fragment, без повторного экземпляра редактора и дублирующихся ID.

## Приёмка

После явного первичного сохранения frontend делает debounce 1.8 s для автосохранения; чистый/no-op не пишет новую версию, не автосохраняет invalid HTML или при конфликте, неопределённый ответ повторяет тот же UID/тело. Поздний ответ не заменяет последующий ввод; после подтверждения следующая редакция использует новую версию. При смене cookie старая форма закрывается до чужого изменения. Нет хранения приватного тела в browser storage, нет background sync при закрытии вкладки. Оригинал после явного сохранения доступен в списке даже при потерянном ACK. Откат DDL с данными отказывается; при заполненной мастерской сохранить таблицы и backup, не понижать миграцию.

Фактический localhost PG/HTTPS: новые тесты cross-account/роль/editor session/revoke, stale actor, пустое название, UTC, byte limits, media/script/unsafe URL rejection, exact source replay, concurrent CAS/no-op, original provenance v1, archive→trash→restore, pagination and public marker absence, refusal/empty downgrade+upgrade. Реальный совместный synthetic PG/HTTPS Chromium 360/390/1280 PASS: lost successful ACK then replay; поздний ответ autosave при новом вводе не теряет правку, соседняя сессия B не записывает A; rich source guard и отсутствие image fetch; история и восстановление. Отдельный CI Browser fixture сохраняет тот же frontend contract; не заменяет реальные PG тесты. Предыдущий M02 тест и все existing CI suites сохранены.
