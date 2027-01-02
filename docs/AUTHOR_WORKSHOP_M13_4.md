# M13.4: офлайн-подготовка исследовательского пакета

Статус: ограниченный подготовительный этап M13, после M13.1 (TXT/HTML), M13.2 (Markdown), M13.3 (DOCX). Не импортирует в БД, не отправляет HTTP-запросы, не публикует и не изменяет исходные файлы. Реальные архивы пользователя не использовались.

## Формат

Обязательный UTF-8 `manifest.json` в корне ZIP, без неизвестных полей, повторных ключей и неявной подстановки источников. Пример синтетического манифеста (длину и SHA-256 необходимо вычислить по конкретным байтам):

```json
{
  "format": "logos-research-package-v1",
  "units": [
    {
      "key": "observations",
      "identity": {
        "provider": "local",
        "document_key": "example-document",
        "tab_key": "tab-observations",
        "logical_role": "observation",
        "source_revision": "r1"
      },
      "target": "note",
      "title": "Синтетическое наблюдение",
      "format": "txt",
      "source": {"path": "texts/observations.txt", "size": 1, "sha256": "<64 lowercase hex characters>"},
      "images": []
    }
  ]
}
```

Каждая логическая единица получает собственные документ/вкладку/роль/ревизию, без угадывания по имени файла. Повторный ключ единицы, тот же origin даже с другой ревизией в одном пакете, повторное назначение одного source path, неопознанный файл и расхождение размера/хеша — отказ всего пакета. `provider`: local или google_docs_export; это заявленная метка происхождения, а не доказанная удалённая ревизия. Привязка категории, авторских прав, вида доказательства/происхождения заметки и выбор импорта остаются явным действием автора в будущей UI операции.

Поддерживаются target `note` / `publication-draft`, форматы txt/html/markdown/docx. В заметке TXT остаётся текстом, в статье сохраняются переносы в HTML; канонический HTML проходит существующий строгий parser, Markdown и DOCX — ровно существующие M13.2/M13.3 policies, без новой permissive реализации. Внутренние якоря/сноски и явно помеченные безопасные HTTPS-ссылки не запрашиваются и не переписываются. Специальные неподдержанные элементы дают диагностику, а не исчезают. Для DOCX разрешён ровно один объявленный слой OOXML; произвольные вложенные ZIP запрещены.

Изображения в HTML статьи связываются только по точному существующему L07 placeholder `/api/editor/import-media/<key>` и манифесту `images: [{ "key": "...", "file": { "path": "media/a.png", "size": 123, "sha256": "..." } }]`. Каждое вхождение получает уникальный ключ; одни и те же байты могут быть названы несколькими ключами. Порядок/alt/хеш сохраняются, изображения проверяются по фактическому формату и размерам, вывод хранит исходные байты, не утверждает что будущая серверная нормализация уже выполнена. Для DOCX media извлекает исключительно объявленный parser, note с media отвергается (private scoped upload пока отдельный gate). Необъявленное изображение, пропущенная ссылка, чужой URL/скрипт — отказ. Междокументные ссылки остаются дословными; автоматическая замена на ещё не существующие public URLs не производится.

## Запуск и пределы

`python -m pip install -r tools/requirements-docx-offline.txt` отдельно от runtime requirements. Затем локально, в приватном каталоге:

```sh
python -m tools.prepare_private_package source.zip new-private-output
```

Не открывать произвольный source raw HTML на публичном сайте. ZIP не распаковывается по входным путям, выходные имена генерируются только после валидации. Не перезаписывает существующий результат, каталог0700/файлы0600, новая папка публикуется локально атомарно только после успешной проверки всех единиц. Не логирует текст, URL, закрытые идентификаторы; вывод — количество единиц и SHA исходного ZIP.

Пределы: 24MiB ZIP, 32MiB распакованных внешних файлов, ещё не более 32MiB суммарных declared DOCX contents, 64MiB набора per-unit output плюс точная копия исходного ZIP и манифеста, 256 файлов, 32 единицы, manifest256KiB, файл текста512KiB (для заметки 128KiB согласно действующему API), DOCX16MiB, изображения4MiB/48 per article, ratio≤100 (small exception≤128 bytes). Ни symlink, traversal, encrypted/special file, нестандартный compression, SFX/trailing comments, recursive archives. Строгий ASCII local path (не название текста); исходные Unicode заголовки и содержимое сохраняются. Ресурсоёмкость офлайн на рабочей машине, не 2GB VPS.

Выход: original.zip + source-manifest.json точные байты, manifest.json с исходным SHA/размером и хешами manifest/canonical/original каждой единицы. В units/<key>: original файл, canonical.html или canonical.txt, отдельный manifest с явным target, origin, conversion metadata/links/footnotes, image_refs/media и точными контрольными суммами. Политика `not_uploaded=true` в каждом отчёте. Две независимые подготовки тех же байтов дают равные manifests/canonical/original/media; никакой DB commit или publication.

## Приёмка и следующие этапы

Синтетический mixed ZIP: TXT CRLF, Markdown footnote+citation, HTML article с двумя refs на одни image bytes, native DOCX с headings/table/footnotes/bookmark/media. Реальный CLI и повторная подготовка, exact SHA всех originals/canonical/manifests, сохранение alt/order, совместимость с L07 placeholder mapping. Негативные fixtures: hash/size/invalid UTF-8, duplicate origin/source/key/JSON, missing/extra media, unknown contents, unsafe citation/HTML/Markdown, nested archive, traversal/casefold duplicate/symlink/SFX/comments/ratio, late damaged unit leaves no output. Никаких внешних запросов.

M13.5 ещё предстоит: защищённое пользовательское участие через существующие приватные note/article services, dry preview и явное подтверждение каждой единицы, durable receipt и текущая версия CAS, restart/retry/conflict, media upload only through L07. В ZIP-подготовке нет скрытой роли, новых моделей владения, автоматической загрузки или общей серверной распаковки. Native Docs tabs selection, дополнительные форматы, mapping исследований/методологии/источников/публикаций и реальные архивы остаются следующими отдельными этапами; M13 полностью не закрыт, M14 не начат.
