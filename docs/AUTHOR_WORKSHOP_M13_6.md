# M13.6 — привязка отдельно экспортированных вкладок Google Docs

Локальная подготовка, без OAuth, сетевых запросов, поиска по Drive, загрузки в Logos, изменения документов или публикации. Реальные документы здесь не использовались. Обычный DOCX не считается экспортом всех вкладок, а имя файла — доказательством его принадлежности к вкладке.

## Вход и ручное назначение

Требуется полученная **отдельным разрешённым способом** приватная metadata-only проекция одного документа: `documentId`, `revisionId`, `title`, `tabs` с вложенными `childTabs`; каждая запись содержит только `tabProperties` (`tabId`, `title`, `index`, `nestingLevel`; нулевые значения могут быть опущены). Это ограниченный формат входа, а не утверждение, что произвольный полный API response уже соответствует ему. Не передавать `documentTab`, body/footnotes, permissions, токены или URL. Нужны все видимые владельцу вкладки, включая родительские вкладки с собственным материалом, упорядоченные по sibling index. При отсутствии revision/tab ID или несовпадении дерева importer не угадывает данные. Проверяемый формат opaque IDs согласован с действующим origin storage (ASCII letters/digits/`_.:-`, до 160 символов); unsupported input требует ручной проверки, не подмены ключа.

```bash
python -m tools.prepare_private_native_tabs inventory metadata.json inventory-private
```

В новой закрытой папке будут точные `metadata.original.json`, `inventory.json` (дерево, parent ID, index, level, title) и `selection.todo.json`. У каждой вкладки `decision: "unassigned"`: никакого автоматического выбора. В отдельной копии заполните **все** решения по каждой вкладке из этой metadata revision. Включение подтверждает, что сам владелец выбрал отдельный файл именно для этой вкладки. Неизвестная сверка, отсутствующий самостоятельный экспорт, не переносимая разметка и уже существующая публикация должны быть явно исключены или отложены.

Пример одного решения (полностью синтетические значения):

```json
{
  "tab_id": "t.example",
  "decision": "include",
  "key": "notes-one",
  "logical_role": "observation",
  "target": "note",
  "format": "txt",
  "title": "Наблюдение",
  "source": {"path": "texts/note.txt", "size": 3, "sha256": "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"},
  "images": [],
  "source_assurance": "user_supplied_per_tab_export"
}
```

`note` и `publication-draft` — текущие явно поддерживаемые цели; будущие typed research/method/source не трактуются как заметка без явного решения. Форматы `txt`, `html`, `markdown`, `docx`; для HTML статьи можно объявить отдельные изображения `{"key":"i1","file":{"path":"media/one.png","size":…, "sha256":…}}`. Идентичность `google_docs_export/documentId/tabId/logical_role` и source_revision берутся только из проверенной проекции и конкретного выбора. Исключение задаётся только как `{"tab_id":"t.example","decision":"exclude","reason":"unsupported_layout"}`; возможные reasons `not_needed`, `already_imported`, `no_separate_export`, `unsupported_layout`, `pending_author_review`. Отчёт сохраняет все excluded; код не делает никакой связи с уже существующей записью, не исправляет оригинал и не загружает его.

## Проверка и результат

```bash
python -m tools.prepare_private_native_tabs prepare metadata.json selection.json exports-private prepared-private
```

Корневая папка экспорта должна содержать только объявленные файлы в безопасных относительных подкаталогах (не метаданные или сам output). Каждый файл имеет известный размер и SHA; исходник уникален на выбранную вкладку, повторное изображение возможно только с точно тем же manifest. Не допускаются лишние/пропущенные файлы и пустые лишние папки, symlink, FIFO, пути вне корня, неправильные/повторные ID, неподтверждённая selection или смена revision. Доступ через descriptor-relative `O_NOFOLLOW` на каждом компоненте; ограниченный read каждого заявленного размера, сверка SHA. ≤32 native tabs, depth≤8, metadata и selection ≤256 КиБ каждая, ≤255 файлов, стандартный M13.4 архив ≤24 МиБ, DOCX ≤8 МиБ, note canonical ≤128 КиБ, article ≤512 КиБ, image ≤4 МиБ. Существующий M13.4 parser дополнительно проверяет всю структуру источника/таблиц/сносок/ссылок/медиа и прочие собственные лимиты, не подавляя диагностику. Один безопасный declared OOXML уровень, без внешнего fetch. Ошибка одной единицы блокирует создание комплекта.

В выходной закрытой папке 0700 доступны exact metadata и selection originals, стандартный детерминированный `source.zip`, отчёт `report.json` и непосредственно проверенная M13.4 `kit/`. Файлы 0600; не перезаписываем существующую папку. Повтор точных входов даёт тот же архив и SHA. CLI выводит лишь счётчики/хеши или фиксированную диагностику, без title, raw source, native IDs, путей и URL. Report содержит приватное дерево/selection и точные hashes, не предназначен для Git/публичного размещения. `native_content_equivalence: not_independently_verified`: метаданные и хеш экспортного файла не доказывают, что представление содержимого совпадает с текущей native вкладкой, включая сложную разметку/комментарии, и не подтверждают право публикации. Проверка автором fidelity и редакции обязательна. Подготовленный комплект можно по одной единице явно проверить и импортировать существующими private flows M13.5.1–M13.5.7; старая исходная папка не меняется.

Тесты на синтетических nested native metadata, explicit exclusions, реальном M13.4 parser на TXT/Markdown и native DOCX с таблицей, сносками и двумя refs изображения, повторе exact archive, ACL локальных файлов, неразрешённых путях/типах/пустом/altered manifest, no partial output. Здесь никаких миграций, изменения runtime/API, фактического Drive read и реального переносимого source. M14 — отдельное подтверждаемое решение.
