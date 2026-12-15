<!-- src-sha256: 29b88a90983b -->
# .NET Staff Engineer Guide Book — подготовка к собеседованиям с карточками Anki

Практическое руководство для .NET-инженеров, которые готовятся к собеседованиям — **как кандидат и как
интервьюер**. Оно собрано из инженерных навыков Smartcat AI Toolkit (стиль кода, тестирование,
code review, diff coverage, безопасность) и расширено темами async, многопоточности, ASP.NET Core и
архитектурными паттернами, которые использует Smartcat.

Написано на простом английском для читателей, для которых английский не является родным: короткие предложения,
никаких идиом, к каждому «что» прилагается свое «почему».

## Chapters

| # | Глава | Колода Anki |
|---|---|---|
| 00 | [Как пользоваться этой книгой (и как проходят .NET-собеседования)](book/00-introduction.md) | [00](anki/00-introduction.txt) |
| 01 | [C# и .NET runtime](book/01-csharp-and-runtime.md) | [01](anki/01-csharp-and-runtime.txt) |
| 02 | [Стиль кода и нейминг](book/02-code-style.md) | [02](anki/02-code-style.txt) |
| 03 | [Глубокий разбор async и await](book/03-async-await.md) | [03](anki/03-async-await.txt) |
| 04 | [Многопоточность, конкурентность и распределенные локи](book/04-multithreading.md) | [04](anki/04-multithreading.txt) |
| 05 | [ASP.NET Core](book/05-aspnet-core.md) | [05](anki/05-aspnet-core.txt) |
| 06 | [Архитектурные паттерны в Smartcat](book/06-smartcat-architecture.md) | [06](anki/06-smartcat-architecture.txt) |
| 07 | [Доменные события, паттерн Outbox и Kafka](book/07-events-outbox-kafka.md) | [07](anki/07-events-outbox-kafka.txt) |
| 08 | [Фоновая обработка задач](book/08-background-tasks.md) | [08](anki/08-background-tasks.txt) |
| 09 | [Модели MongoDB, индексы и безопасные миграции](book/09-mongodb-and-migrations.md) | [09](anki/09-mongodb-and-migrations.txt) |
| 10 | [Юнит- и интеграционное тестирование](book/10-testing.md) | [10](anki/10-testing.txt) |
| 11 | [Diff coverage](book/11-diff-coverage.md) | [11](anki/11-diff-coverage.txt) |
| 12 | [Code review с обеих сторон MR](book/12-code-review.md) | [12](anki/12-code-review.txt) |
| 13 | [Безопасный .NET-код: OWASP на практике](book/13-security.md) | [13](anki/13-security.txt) |
| 14 | [Плейбук для собеседований](book/14-interview-playbook.md) | [14](anki/14-interview-playbook.txt) |
| 15 | [Работа с файлами и потоками](book/15-working-with-files.md) | [15](anki/15-working-with-files.txt) |

## Anki cards

У каждой главы есть свой файл с колодой в `anki/`. `anki/all-chapters.txt` содержит все карточки, по одной
подколоде на каждую главу (`DotNet Interview Guide::NN Title`).

**Импорт (Anki desktop 2.1.55 или новее):** File → Import → выбери файл `.txt` → Import. Заголовочные
строки в начале каждого файла задают разделитель (tab), HTML, тип заметки (Basic), колоду и теги, поэтому ручной
маппинг полей не требуется. Повторный импорт того же файла обновляет существующие карточки вместо того, чтобы
дублировать их (Anki ищет совпадения по первому полю).

**Другие инструменты** (Mochi, RemNote, Obsidian Spaced Repetition, AnkiDroid/AnkiMobile через синхронизацию с десктопом):
эти файлы содержат значения, разделенные табуляцией — 1-я колонка Front, 2-я Back (HTML), 3-я теги, плюс
4-я колонка с колодой в `all-chapters.txt`. Строки, начинающиеся с `#`, — это заголовки.

**Полезные теги:** `chNN` (глава), `smartcat` (специфичные для компании конвенции), `interviewer` (карточки,
которые тренируют сторону интервьюера). Пример поиска для фильтрованной колоды: `tag:interviewer tag:ch06`.

## Maintenance

```bash
python3 scripts/validate_anki.py anki/*.txt   # проверка формата: 3 поля, экранированный HTML, теги
python3 scripts/build_all.py                  # пересборка anki/all-chapters.txt
```

Правила написания новых глав и карточек: [STYLE.md](STYLE.md). План глав: [OUTLINE.md](OUTLINE.md).
