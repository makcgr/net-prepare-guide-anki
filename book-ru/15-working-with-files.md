<!-- src-sha256: 7e5a61b77b8e -->
# 15. Работа с файлами и потоками

**Почему эта глава важна**

Почти каждый бэкенд-сервис читает или пишет файлы: загрузки, экспорты, отчеты, архивы, картинки, документы. На собеседовании вопросы про файлы кажутся простыми («прочитай файл и посчитай строки»), но дополнительные вопросы проверяют реальную глубину: «файл весит 5 ГБ», «поток не поддерживает seek», «кто делает dispose этому потоку?», «почему вывод начинается с трех странных байтов?». В реальной работе это те самые баги, которые проходят все тесты на маленьких фикстурах, а затем падают в продакшене на большом клиентском файле: падение по out-of-memory, обрезанный архив, disposed поток на уровне, который ты никогда не видишь, фоновый task, который запускается дважды. Эта глава посвящена общему .NET, и каждое правило подкреплено кодом и конвенциями из реального сервиса обработки файлов.

**Чему ты научишься**

- Объяснять модель `Stream` (возможности, позиция, длина) и правильно работать с потоками, которые не поддерживают seek.
- Осознанно выбирать `FileMode`, `FileAccess`, `FileShare`, `FileOptions` и размеры буферов, а не по привычке.
- Решать, кто владеет потоком и делает ему dispose, а также правильно использовать `leaveOpen` и `await using`.
- Ограничивать потребление памяти для большого контента: лимиты `MemoryStream`, LOH, `ArrayPool`, сброс на диск.
- Безопасно читать и писать ZIP-пакеты (DOCX, PPTX, e-learning пакеты), включая защиту от zip-slip.
- Правильно работать с кодировками, BOM и окончаниями строк, писать корректный асинхронный I/O и всё это тестировать.

---

## 15.1 О примерах: сервис разборки файлов

Примеры в этой главе взяты из сервиса в ACME, который мы называем **сервисом разборки файлов** (file disassembly service). Он берет документ (офисный файл, файл разметки, файл субтитров, ZIP-пакет e-learning курса), извлекает переводимый текст в виде абзацев («disassembly»), а позже собирает переведенный файл из того же исходника («assembly»). Он также рендерит превью. Всё это — работа с файлами и потоками, часто с большими файлами, внутри фоновых task.

Его неймспейсы в этой книге — `Acme.FileProcessing.*`. Код адаптирован и сокращен; идеи реальны. Когда правило — это конвенция компании, а не общая истина .NET, в тексте написано **«В ACME:»**.

Он работает с большими файлами, ZIP-пакетами и арендованными фоновыми task, и его вывод должен побайтово совпадать с исходником — поэтому каждая тема из этой главы встречается в его коде.

---

## 15.2 Модель Stream

**Концепция.** `System.IO.Stream` — это абстрактный класс для последовательности байтов. Всё остальное — это подкласс или обертка: `FileStream`, `MemoryStream`, `NetworkStream`, `GZipStream`, `CryptoStream`, `BufferedStream`, тело HTTP-запроса, поток записи в ZIP. Поток говорит тебе, что он умеет, через три свойства:

| Свойство | Значение | Если `false`, они бросают `NotSupportedException` |
|---|---|---|
| `CanRead` | Ты можешь вызвать `Read`/`ReadAsync` | `Read`, `ReadAsync`, `CopyTo` |
| `CanWrite` | Ты можешь вызвать `Write`/`WriteAsync` | `Write`, `WriteAsync`, `SetLength` |
| `CanSeek` | Возможен произвольный доступ (random access) | `Seek`, `Position` (set и часто get), `Length`, `SetLength` |

| Тип Stream | CanRead | CanWrite | CanSeek |
|---|---|---|---|
| `FileStream` (обычный файл) | зависит от `FileAccess` | зависит от `FileAccess` | да |
| `MemoryStream` | да | да (если не создан read-only) | да |
| `NetworkStream`, тело HTTP-ответа | да | — | **нет** |
| `Request.Body` в ASP.NET Core | да | — | **нет** (если не включена буферизация) |
| `GZipStream` / `DeflateStream` / `BrotliStream` | только в одном направлении | только в одном направлении | **нет** |
| Поток записи ZIP из `ZipArchiveEntry.Open()` (в режиме Read) | да | — | **нет** |

**Почему это важно.** Многим библиотекам нужен поток, который поддерживает seek: ZIP-ридер прыгает к central directory в конце файла, библиотека для документов читает заголовок и потом прыгает по файлу, детектор формата читает первые байты, а затем хочет начать заново. Код, который работает с `MemoryStream` в тесте, может упасть с `NotSupportedException`, когда этот же код получит network stream в продакшене.

### Position, Length и «прочитай это еще раз»

`Position` — это текущее смещение. После того как ты пишешь в поток или читаешь его до конца, `Position` находится в конце. Следующий читатель получит ноль байтов.

```csharp
// BAD — the buffer is written, then handed on at Position == Length
var buffer = new MemoryStream();
await source.CopyToAsync(buffer, cancellationToken);
await uploader.Upload(buffer, cancellationToken);   // uploads 0 bytes

// GOOD — reset before the next reader
await source.CopyToAsync(buffer, cancellationToken);
buffer.Position = 0;                                 // same as Seek(0, SeekOrigin.Begin)
await uploader.Upload(buffer, cancellationToken);
```

Частая ошибка: сброс `Position` на потоке, который не поддерживает seek. Это бросит исключение. Сначала проверяй `CanSeek` или буферизируй в копию, которая поддерживает seek (следующий раздел).

### Когда буферизировать поток, не поддерживающий seek

Если потребителю нужно делать seek, а исходник этого не умеет, скопируй исходник в seekable буфер один раз. Не копируй, если исходник уже поддерживает seek: это без причины удваивает использование памяти или диска.

```mermaid
flowchart TD
    S[Incoming stream] --> Q{"CanSeek?"}
    Q -- yes --> U["Use it directly, set Position to 0"]
    Q -- no --> B["Copy once into a seekable buffer (temp-file service)"]
    B --> R[Set Position to 0 on the buffer]
    U --> C[Consumer that needs to seek]
    R --> C
```

В ACME: preview sanitizer для ZIP-бандлов делает именно это. Буфер берется из temp-file сервиса (15.5), поэтому большой бандл идет на диск вместо памяти:

```csharp
public async Task Sanitize(
    Stream source,
    Stream destination,
    ITempFileService tempFileService,
    long sourceLength,
    IProgressUpdater progressUpdater,
    CancellationToken ct)
{
    await using var spooledSource = source.CanSeek ? null : tempFileService.GetStream(sourceLength);
    var seekableSource = spooledSource ?? source;
    if (spooledSource != null)
    {
        await source.CopyToAsync(spooledSource, ct);
    }
    seekableSource.Position = 0;

    using var input = ZipPackage.OpenRead(seekableSource, leaveOpen: true);
    using var output = ZipPackage.Create(destination, leaveOpen: true, progressUpdater);
    // ... copy or rewrite each entry
}
```

Обрати внимание на три детали. Вызов `await using` для значения `null` легален и ничего не делает. Передано `leaveOpen: true`, потому что метод не владеет `source` или `destination`. И метод всё равно делает `Position = 0`, когда напрямую использует seekable поток от вызывающего кода — он не полагается на то, что вызывающий код оставил его в начале.

### Read не заполняет твой буфер целиком

`Read(buffer, 0, 4096)` возвращает **до** 4096 байтов. Он может вернуть меньше, даже когда данные еще поступают (сеть, распаковка). Только `0` означает конец потока.

```csharp
// BAD — assumes one Read fills the header
var header = new byte[8];
await stream.ReadAsync(header, cancellationToken);

// GOOD (.NET 7+) — reads exactly 8 bytes or throws EndOfStreamException
await stream.ReadExactlyAsync(header, cancellationToken);
```

Совет: на старых таргетах пиши цикл сам: читай, пока не будет достигнуто нужное количество байтов или пока `Read` не вернет 0.

### Фабрика потоков вместо общего потока

У потока есть только одна позиция, поэтому два читателя не могут безопасно его шарить. Когда нескольким шагам нужно прочитать один и тот же файл с самого начала, передавай **фабрику**, которая каждый раз открывает свежий поток.

В ACME: исходный файл каждой операции описывается классом `SourceFile`, который содержит фабрику потоков, а не сам поток. `GetSourceStream()` возвращает новый поток на позиции 0, которым владеет вызывающий код.

Почему это хороший дизайн: preprocessing, disassembly и assembly заново открывают **один и тот же исходник** и проходят по нему еще раз. Свежий поток на каждый вызов устраняет целый класс багов в духе «кто-то это уже прочитал», и владение становится прозрачным: тот, кто вызывает `GetSourceStream()`, сам делает dispose тому, что получил.

---
## 15.3 FileStream и хелперы File

### FileMode, FileAccess, FileShare

| Enum | Value | Значение |
|---|---|---|
| `FileMode` | `CreateNew` | Создать; бросить исключение, если файл существует |
| | `Create` | Создать или перезаписать (обрезать) |
| | `Open` | Открыть; бросить исключение, если отсутствует |
| | `OpenOrCreate` | Открыть или создать; **не** обрезает |
| | `Truncate` | Открыть и установить длину в 0 |
| | `Append` | Открыть или создать, перейти в конец; только для записи |
| `FileAccess` | `Read` / `Write` / `ReadWrite` | Что может делать *этот* дескриптор |
| `FileShare` | `None` / `Read` / `Write` / `ReadWrite` / `Delete` | Что могут делать *другие* дескрипторы, пока открыт этот |

Частая ошибка: `FileMode.OpenOrCreate` для перезаписи файла. Если новый контент короче, старый
хвост остается в конце файла. Используй `FileMode.Create`.

Совет: на Windows `FileShare` обеспечивается на уровне ОС. На Linux и macOS .NET эмулирует его через advisory
locks, поэтому он защищает тебя только от других процессов, которые тоже их используют (на практике — от других .NET-
процессов). Не строй межпроцессный протокол только на одном `FileShare`.

В ACME: стрим для временного файла создается как
`new FileStream(filePath, FileMode.CreateNew, FileAccess.ReadWrite, FileShare.None)` с GUID-именем:
`CreateNew` потому что новое имя никогда не должно ничего перезаписывать, а `FileShare.None` потому что файл
приватен для одной операции.

### FileOptions и размер буфера

| `FileOptions` | Эффект | Когда использовать |
|---|---|---|
| `Asynchronous` | Открывает дескриптор для overlapped (истинно асинхронного) I/O | Windows-сервисы с интенсивным асинхронным файловым I/O; на Linux асинхронный файловый I/O всё равно работает на thread pool |
| `SequentialScan` | Подсказка кэшу ОС: ты читаешь от начала до конца | Большие файлы, читаемые один раз (хэширование, копирование, парсинг) |
| `RandomAccess` | Подсказка: ты прыгаешь по файлу | Индексные файлы, базы данных |
| `DeleteOnClose` | Файл удаляется при закрытии последнего дескриптора | Временные файлы, которые не должны пережить операцию |
| `WriteThrough` | Обходит кэш записи ОС | Редко; критичные к сохранности логи (медленно) |

```csharp
var options = new FileStreamOptions
{
    Mode = FileMode.Open,
    Access = FileAccess.Read,
    Share = FileShare.Read,
    Options = FileOptions.Asynchronous | FileOptions.SequentialScan,
    BufferSize = 81920
};
await using var stream = new FileStream(path, options);
```

`FileStreamOptions` (.NET 6+) читать проще, чем конструктор с шестью аргументами. Дефолтный буфер
составляет 4096 байт. Буфер побольше (например, 64–80 КБ) помогает при большом последовательном копировании. `BufferSize = 0`
или `1` отключает внутренний буфер — полезно, когда ты уже читаешь большими блоками.

В ACME: сегодня ни один production-код не использует `FileOptions`. Временные файлы чистит sweeper (15.6), а не
`DeleteOnClose`. Это осознанный tradeoff, но на собеседовании ты должен знать оба варианта.

### Хелперы File.*: удобно и опасно

| Хелпер | Память | Для чего использовать |
|---|---|---|
| `File.ReadAllBytes` / `ReadAllText` | Весь файл в памяти (падает, если больше 2 ГБ) | Небольшие конфиги, фикстуры |
| `File.ReadAllLines` | Весь файл как `string[]` | Небольшие файлы |
| `File.ReadLines` | Лениво, по одной строке за раз | Большие текстовые файлы, построчно |
| `File.OpenRead` / `File.Create` | Стрим; ты контролируешь память | Всё, что может быть большим |
| `File.WriteAllText(path, text)` | Текст в памяти; пишет UTF-8 **без** BOM | Небольшие результаты вывода |

```csharp
// BAD — a 3 GB upload: IOException (file too long), or an OOM long before that
var bytes = await File.ReadAllBytesAsync(path, cancellationToken);
var hash = SHA256.HashData(bytes);

// GOOD — constant memory, any size
await using var stream = File.OpenRead(path);
var hash = await SHA256.HashDataAsync(stream, cancellationToken);
```

Почему `ReadAllBytes` опасен даже для «средних» файлов: массив на 200 МБ попадает в Large Object Heap
(15.5), десять параллельных запросов удерживают 2 ГБ, и GC не может дешево его компактифицировать. Код выглядит отлично на
review и в тестах.

---
## 15.4 Освобождение ресурсов и владение

### using и await using

`Stream` реализует как `IDisposable`, так и `IAsyncDisposable` (начиная с .NET Core 3.0). Для потока `Dispose` может выполнять реальный ввод-вывод: он сбрасывает (flush) буферизованные данные. `await using` вызывает `DisposeAsync`, который делает сброс асинхронно.

```csharp
// BAD — synchronous flush on dispose; inside an ASP.NET Core response this can even throw,
// because synchronous I/O on the response body is disabled by default
using var writer = new StreamWriter(response.Body);
await writer.WriteAsync(json);

// GOOD
await using var writer = new StreamWriter(response.Body);
await writer.WriteAsync(json);
```

В ACME: правила C# гласят: когда объект реализует `IAsyncDisposable` (например, `Stream`), используй `await using`, а не обычный `using`. В сервисе больше тысячи строк с `await using`.

### Кто владеет потоком?

В системе типов нет понятия владения, поэтому команде нужно правило. Хороший вариант по умолчанию:

- **Кто создает поток, тот его и освобождает**, если владение не было передано.
- **Возвращенным потоком владеет вызывающий код.** Метод, который его возвращает, не должен его освобождать.
- **Поток, полученный в качестве параметра — не твой.** Не освобождай его и не закрывай через обертку (смотри `leaveOpen` ниже).
- Если метод передает владение неочевидным образом, укажи это в его имени или в `<summary>`.

В ACME: правила превью формулируют это как обязательство: «Не вызывай dispose для потока, который отдаешь вызывающему коду. Владение передается вместе с ним; если ты освободишь его в своем scope, это приведет к ошибке disposed-object на уровне, который ты даже не увидишь».

Безопасный шаблон для «создал, наполнил, вернул» звучит так: освобождай при ошибке, возвращай при успехе.

```csharp
public async Task<Stream> Download(string downloadUrl, long expectedLength, CancellationToken ct)
{
    var stream = _tempFileService.GetStream(expectedLength);
    try
    {
        await _httpResultLoader.WriteFileFromUrlAsStream(downloadUrl, stream);
        stream.Seek(0, SeekOrigin.Begin);

        return stream;              // the caller owns it now
    }
    catch
    {
        await stream.DisposeAsync(); // nobody else will
        throw;
    }
}
```

Частая ошибка: `await using var stream = ...; return stream;`. Вызывающий код получает уже закрытый поток. Компилятор об этом не предупредит.

### leaveOpen

Обертки освобождают поток, который они оборачивают, **по умолчанию**. Это самый частый баг с владением в коде работы с файлами на .NET.

| Обертка | Освобождает внутренний поток по умолчанию? | Как отключить |
|---|---|---|
| `StreamReader` / `StreamWriter` | да | `leaveOpen: true` |
| `BinaryReader` / `BinaryWriter` | да | `leaveOpen: true` |
| `ZipArchive` | да | `leaveOpen: true` |
| `GZipStream` / `DeflateStream` / `BrotliStream` | да | `leaveOpen: true` |
| `CryptoStream` | да | `leaveOpen: true` |

```csharp
// BAD — closes the caller's stream; the caller's next step throws ObjectDisposedException
public async Task<string> ReadText(Stream stream, Encoding encoding, CancellationToken ct)
{
    stream.Seek(0, SeekOrigin.Begin);
    using var reader = new StreamReader(stream, encoding);

    return await reader.ReadToEndAsync(ct);
}

// GOOD — the reader is ours, the stream is not
public async Task<string> ReadText(Stream stream, Encoding encoding, CancellationToken ct)
{
    stream.Seek(0, SeekOrigin.Begin);
    using var reader = new StreamReader(stream, encoding, detectEncodingFromByteOrderMarks: true, leaveOpen: true);

    return await reader.ReadToEndAsync(ct);
}
```

В ACME: версия BAD выше адаптирована из реального хелпера в интерфейсе сервиса временных файлов (`ConvertStreamToString`). Сейчас это работает, потому что вызывающий код больше не трогает этот поток после вызова. Но это всё равно ловушка для того, кто вызовет метод в следующий раз. Запись сделана правильно: общий целевой writer всегда создается с `leaveOpen: true`, потому что выходной поток принадлежит операции сборки:

```csharp
public static TextWriter GetTargetStreamWriter(Stream stream, Encoding encoding, string newLine = null)
{
    return new StreamWriter(stream, encoding, 1024, true)   // bufferSize, leaveOpen
    {
        NewLine = newLine ?? "\r\n"
    };
}
```

### Порядок Dispose, flush и use-after-dispose

Три классических бага:

1. **Чтение из буфера до того, как был сделан flush писателя.** `StreamWriter` и `ZipArchive` держат данные в памяти, пока не будет вызван flush или dispose. `ZipArchive` записывает свою центральную директорию только при вызове `Dispose`.

```csharp
// BAD — ToArray() runs before the archive writes its central directory: a corrupt ZIP
using var buffer = new MemoryStream();
using var archive = new ZipArchive(buffer, ZipArchiveMode.Create, leaveOpen: true);
archive.CreateEntry("a.txt");
return buffer.ToArray();

// GOOD — a block scope makes the archive dispose first
using var buffer = new MemoryStream();
using (var archive = new ZipArchive(buffer, ZipArchiveMode.Create, leaveOpen: true))
{
    archive.CreateEntry("a.txt");
}
return buffer.ToArray();
```

2. **Использование после dispose (use-after-dispose).** Любой вызов на освобожденном потоке бросает `ObjectDisposedException` — но только в момент вызова, что часто происходит далеко от реальной причины. Обычный корень проблемы — обертка без `leaveOpen` или `using` на возвращаемом потоке.
3. **Двойной dispose.** Вызов `Dispose` дважды подряд должен быть безопасным (этого требуют гайдлайны .NET), и встроенные потоки следуют этому правилу. Твой собственный наследник `Stream` тоже должен так делать. Если пишешь его, переопредели `Dispose(bool)` и сделай его идемпотентным.

В ACME: обертка над ZIP-пакетом возвращает кастомный поток записи для конкретного файла (entry) внутри архива (`CanSeek` и `CanRead` равны `false`). Его `Dispose(bool)` закрывает **сам entry**, а не пакет, и игнорирует повторный вызов для того же entry — это кастомный поток с узким, задокументированным и идемпотентным dispose.
## 15.5 Память: MemoryStream, LOH и pooling

### Лимиты MemoryStream

`MemoryStream` хранит все данные в одном `byte[]`. У этого есть жесткие последствия:

| Факт | Последствие |
|---|---|
| Capacity — это `int` | Максимум около 2 ГБ; если больше — `IOException: Stream was too long` |
| Массив растет за счет удвоения | При записи 1 ГБ может аллоцироваться 1 + 0.5 + 0.25 ... ГБ, и каждый раз происходит копирование |
| Массивы от 85 000 байт и больше попадают в Large Object Heap (LOH) | Собираются только в gen 2, по умолчанию не уплотняются: фрагментация и рост потребления памяти |
| Множество документов параллельно на одном поде | Мягкий лимит находится сильно ниже 2 ГБ |

`ToArray()` против `GetBuffer()`:

| Метод | Что возвращает | Стоимость | Риск |
|---|---|---|---|
| `ToArray()` | Новый массив ровно на `Length` байт | Полное копирование | На мгновение удваивает потребление памяти |
| `GetBuffer()` | Внутренний массив, включая неиспользуемый capacity | Бесплатно | Байты после `Length` — это мусор; кидает исключение, если стрим был создан поверх non-exposable массива |
| `TryGetBuffer(out ArraySegment<byte>)` | Внутренний массив в виде сегмента правильной длины | Бесплатно | Возвращает `false`, если массив не exposable |

Частая ошибка: `Convert.ToBase64String(stream.GetBuffer())` — этот код кодирует в том числе и неиспользуемый capacity.

Совет: если ты знаешь размер, создавай `new MemoryStream(capacity)`, чтобы избежать копирований при удвоении массива.

### ArrayPool

`ArrayPool<byte>.Shared.Rent(n)` выдает тебе массив **как минимум** на `n` байт из пула; `Return` возвращает его обратно. Это позволяет избежать новых аллокаций в LOH на каждый запрос.

В ACME: флоу сборки контента берет буфер в аренду для закодированного контента и возвращает его в `finally`:

```csharp
byte[] contentBuffer = null;
try
{
    var contentByteCount = encoding.GetByteCount(model.FileContent);
    contentBuffer = ArrayPool<byte>.Shared.Rent(contentByteCount);
    encoding.GetBytes(model.FileContent, 0, model.FileContent.Length, contentBuffer, 0);

    await using var inputStream = new MemoryStream(contentBuffer, 0, contentByteCount, writable: false);
    // ... assemble from inputStream
}
finally
{
    if (contentBuffer != null)
    {
        ArrayPool<byte>.Shared.Return(contentBuffer);
    }
}
```

Правила, которым следует этот код, и ты тоже должен:

- Используй **запрошенное количество байт** (`contentByteCount`), и никогда `contentBuffer.Length` — арендованный массив обычно больше.
- Арендованный массив не очищается. Внутри могут быть старые данные от другого запроса. Передавай `clearArray: true` в метод `Return`, если в массиве лежали секреты.
- Никогда не используй массив после `Return`. Здесь `MemoryStream` поверх него диспоузится в конце блока `try`, еще до того, как выполнится `finally`.

### RecyclableMemoryStream

`Microsoft.IO.RecyclableMemoryStream` — это NuGet-пакет с заменой для `MemoryStream`, которая хранит данные в пуле блоков вместо одного растущего массива. Это убирает почти весь churn в LOH в сервисах, которые создают много memory streams. Два предупреждения: методу `GetBuffer()` может потребоваться скопировать все блоки в один большой буфер (лучше используй `GetReadOnlySequence()`), а забытый `Dispose` приведет к тому, что блоки никогда не вернутся в пул. Данные все еще хранятся в памяти, поэтому от файла на 3 ГБ это не спасет.

### В ACME: никаких `new MemoryStream()` в продакшен-коде

У сервиса есть правило пожестче, чем pooling. Из его конвенций для C#:

> Аллоцируй буферные стримы через сервис временных файлов, и никогда через `new MemoryStream()`. Когда тебе нужен доступный для записи in-memory буфер для бинарного контента, вызывай `ITempFileService.GetStream(minStreamLength)`. Сервис сам выбирает между `MemoryStream` и swap-файлом на диске, отталкиваясь от лимита по размеру (threshold). Текущие места вызовов, где все еще используется `new MemoryStream()`, — это исторический техдолг; каждая новая аллокация буфера должна проходить через этот сервис.

Это правило появилось потому, что на офисном формате случился реальный сбой в продакшене из-за контента, который не влез в память. Интерфейс (сокращенно):

```csharp
namespace Acme.FileProcessing.Core.TempFiles;

public interface ITempFileService
{
    /// <summary>
    /// Returns a memory stream, or a temp-file stream when the expected length is above the threshold.
    /// </summary>
    Stream GetStream(long minStreamLength);

    Task<Stream> GetStream(string text, Encoding encoding);

    Task<(string filePath, FileStream fileStream)> SaveToFile(Stream content, string fileName);

    string CreateTempSubdirectory(string prefix);

    void Cleanup();
}
```

И само решение:

```csharp
public Stream GetStream(long minStreamLength)
{
    var threshold = _options?.MinFileSizeInBytesToWriteToDisk ?? 0;
    var shouldWriteToDisk = !string.IsNullOrWhiteSpace(_options?.TempFilePath)
        && minStreamLength > threshold;

    return shouldWriteToDisk ? createTempFileStream() : new MemoryStream();
}
```

Типичные места вызовов передают самую лучшую оценку размера, которая у них есть:

```csharp
await using var documentStream = _tempFileService.GetStream(previewContext.FileLength);
var buffer = _tempFileService.GetStream(sourceFile.Length ?? 0);
var stream = await _tempFileService.GetStream(text, _encoding);   // text overload
```

Чем хорош этот дизайн: код форматов зависит только от `Stream` и не решает, где живет буфер. Опсы могут настраивать threshold под каждое окружение без изменения кода.

Два сценария отказа, которые не отловить на ревью (оба прописаны в архитектурной документации сервиса):

- **`minStreamLength` — это декларация, а не точное измерение.** `GetStream(0)` всегда вернет `MemoryStream`, даже если потом ты запишешь туда 4 ГБ. Передавай реальную оценку (длину исходника, заголовок content-length, или множитель от входных данных).
- **Ненастроенный путь для временных файлов тихо отключает сброс на диск (spilling).** Все остается в памяти, и никакой ошибки не возникает.

Совет: на собеседовании это классный ответ на вопрос «спроектируй политику буферизации». Говори так: вызывающий код заявляет ожидаемый размер; единый сервис выбирает память или диск; threshold и путь берутся из конфигурации; есть флоу очистки; а старые места с `new MemoryStream()` трекаются как техдолг, а не переписываются одним большим изменением.

В ACME: сервис также объясняет, *почему это важнее, чем кажется*. Сборка офисных форматов загружает всю модель документа, меняет ее in-place, и сохраняет только в самом конце. Формат, который еще и буферизует свой вход и выход в памяти, держит сразу три копии большого документа на поде, который делит ресурсы с другими задачами.

---
## 15.6 Временные файлы

### Встроенные API и их ловушки

| API | Что делает | Ловушка |
|---|---|---|
| `Path.GetTempPath()` | Возвращает системную временную папку (`TMPDIR` / `TEMP`) | Общая для всех процессов; в контейнере это обычно небольшое эфемерное хранилище |
| `Path.GetTempFileName()` | **Создает** файл нулевого размера с уникальным именем | Оставляет после себя файлы, если забудешь удалить; на Windows ломается после 65535 файлов в папке |
| `Path.GetRandomFileName()` | Возвращает случайное имя; ничего не создает | Тебе придется создать файл самостоятельно (используй `FileMode.CreateNew`) |
| `Directory.CreateTempSubdirectory(prefix)` (.NET 7+) | Создает уникальную папку во временной директории | Удалять ее все равно тебе |

Частые ошибки с временными файлами:

- **Нет очистки при ошибках.** `File.Delete` только в успешном сценарии. Используй `try/finally` или
  `FileOptions.DeleteOnClose`.
- **Предсказуемые имена.** `Path.Combine(Path.GetTempPath(), fileName)` с именем файла от пользователя: два
  запроса столкнутся, а имя вроде `../x` — это path traversal (смотри главу 13, Secure .NET code).
- **Надеяться, что диск большой.** В Kubernetes доступный для записи слой контейнера и тома `emptyDir`
  расходуют лимит ephemeral-storage пода. Если его превысить, kubelet выселит pod — каждая
  операция на нем упадет, а не только эта большая.
- **Считать, что файл исчез, потому что stream закрыт.** Это не так, пока ты сам его не удалишь.

`FileOptions.DeleteOnClose` — это самый простой и правильный вариант для временного файла, который используется одним stream:

```csharp
var path = Path.Combine(_tempRoot, Path.GetRandomFileName());
var stream = new FileStream(
    path,
    FileMode.CreateNew,
    FileAccess.ReadWrite,
    FileShare.None,
    bufferSize: 81920,
    FileOptions.DeleteOnClose | FileOptions.Asynchronous);
```

Совет: на Windows ОС удаляет файл, когда закрывается последний handle, даже при падении процесса. На
Linux .NET удаляет его при вызове dispose у stream, поэтому убитый процесс может его оставить. Тебе все равно
понадобится sweeper для остатков после падений.

### В ACME: отдельная временная папка плюс sweeper

Сервис не пишет в системную временную папку в продакшене. Он использует сконфигурированную папку, уникальные
имена и периодическую очистку:

- Каждый временный файл получает имя в виде GUID и `FileMode.CreateNew`.
- Операция, которой нужно несколько файлов, получает собственную папку:
  `CreateTempSubdirectory(prefix)` возвращает `<tempPath>/<prefix><guid>`, поэтому параллельные операции никогда
  не пересекаются, а читабельный префикс помогает искать забытые папки.
- `Cleanup()` обходит временную папку, **пропускает файлы, которые еще используются** (пытается открыть каждый файл
  с `FileShare.None` и считает `IOException` признаком "в использовании"), удаляет файлы, к которым не обращались дольше
  grace period, а затем удаляет пустые папки. Каждая ошибка логируется как warning, и цикл продолжается.

Компромиссы, о которых стоит упомянуть на собеседовании:

| Подход | Сильная сторона | Слабая сторона |
|---|---|---|
| `DeleteOnClose` | Удаляется ровно по завершении; не нужна логика sweeper | Только для одного stream; остатки после падения на Linux |
| Удаление в `try/finally` | Работает для путей, переданных во внешние тулзы (конвертеру нужен путь к файлу) | Легко забыть какой-нибудь путь |
| Sweeper с grace period | Подчищает любые остатки, включая падения | Файлы живут дольше нужного; проверка "в использовании" — это эвристика на Linux (advisory locks); `LastAccessTime` может не обновляться на файловых системах, примонтированных с `noatime` |

Рекомендация: используй первые два подхода для корректности, а sweeper — как подстраховку. Сервис полагается
в основном на sweeper; более строгий дизайн добавил бы `DeleteOnClose` для stream файла подкачки.

---
## 15.7 Архивы и пакеты

### Режимы ZipArchive

| Режим | Требования к стриму | Поведение в памяти | Для чего использовать |
|---|---|---|---|
| `Read` | Readable; желательно seekable | Не-seekable ввод **сначала копируется в `MemoryStream`** | Чтение пакетов |
| `Create` | Writable; seek не требуется | Пишет записи в стрим на лету | Сборка нового архива |
| `Update` | Read + write + seek | Открытые записи загружаются в память; весь архив перезаписывается при `Dispose` | Только для маленьких архивов (тесты, крошечные конфиги) |

Почему `Update` опасен для больших файлов: он работает по принципу «открыть всё, изменить, записать всё заново». Для пакета размером 1 ГБ это может означать гигабайты в памяти и полную перезапись. Паттерн для продакшена — **читать исходник в режиме `Read`, писать новый архив в режиме `Create`**, копируя записи (entries), которые ты не меняешь.

В ACME: `ZipArchiveMode.Update` встречается только в тестовых хелперах, которые патчат небольшой архив-фикстуру. В продакшен-коде он не используется.

### Стримы записей

- `entry.Open()` в режиме `Read` возвращает forward-only, не-seekable стрим декомпрессии. При обращении к `Length` вылетает исключение. Если библиотеке нужен seek внутри одной entry, скопируй эту запись в seekable буфер.
- В режиме `Create` **только одна entry может быть открыта на запись** одновременно. Делай Dispose стриму записи, прежде чем создавать следующую entry.
- `entry.Length` — это размер в распакованном виде из заголовка: так написано в архиве, но никто этого не проверял.

### Zip-slip и zip-бомбы

**Zip-slip** — это path traversal через имя записи: entry с именем `../../app/config.json`, записанная через `Path.Combine(target, entry.FullName)`, приземлится за пределами целевой папки.

```csharp
// BAD
foreach (var entry in archive.Entries)
{
    entry.ExtractToFile(Path.Combine(targetDir, entry.FullName), overwrite: true);
}

// GOOD
var root = Path.GetFullPath(targetDir) + Path.DirectorySeparatorChar;
foreach (var entry in archive.Entries)
{
    var destination = Path.GetFullPath(Path.Combine(root, entry.FullName));
    if (!destination.StartsWith(root, StringComparison.Ordinal))
    {
        throw new InvalidDataException($"Entry '{entry.FullName}' is outside the target folder.");
    }

    // create the folder, then extract
}
```

Совет: `ZipFile.ExtractToDirectory` в современном .NET уже проверяет это и кидает `IOException`. Риск кроется в самописных циклах распаковки. Глава 13 (Безопасный код на .NET) покрывает общий подход с `GetFullPath` + проверкой префикса.

**Zip-бомба** — это маленький архив, который распаковывается в огромный размер (высокая степень сжатия, множество записей или вложенные архивы). Защита: ограничь количество записей, ограничь общий объем байтов, которые ты реально распаковываешь (считай в процессе чтения; не доверяй `entry.Length`), ограничь глубину вложенности.

В ACME: сервис по большей части вообще не распаковывает пакеты на диск. Он читает записи как стримы и пишет новый пакет, так что в продакшене просто не существует пути извлечения (extraction path). Имена пакетов — это все еще пользовательские данные: защита должна быть в любом будущем коде, который пишет записи на диск.

### Пакеты: ZIP как контейнер

Многие «файлы» — это ZIP-архивы с известной структурой. DOCX, XLSX и PPTX — это OPC (Open Packaging Conventions) пакеты из XML-частей, связей (relationships) и медиа. Пакеты e-learning курсов (SCORM-подобные) содержат манифест, HTML/JS/CSS и медиа. EPUB содержит XHTML-главы и манифест.

В ACME правила работы с пакетами — это хороший общий дизайн:

1. **Сначала определись с продуктовой моделью.** Либо архив ведет себя как папка (пользователь выбирает элемент, и экспорт возвращает ту же структуру с замененными переведенными элементами), либо архив — это один скрытый документ. Эти два варианта взаимоисключающие, и выбор диктуется продуктовыми требованиями.
2. **Ридер классифицирует, и ничего больше.** Для каждой записи он решает: «интересно для перевода или нет» и какой алгоритм должен ее обработать. Фильтрация валидности должна быть здесь, а не в ассемблере.
3. **Ассемблер проходит по исходнику один раз: заменяет или копирует.**

```mermaid
flowchart LR
    Src["Source archive (Read mode)"] --> Loop{"For each entry: translated version exists?"}
    Loop -- yes --> Rep[Write the translated stream under the same path]
    Loop -- no --> Copy[Copy the original entry unchanged]
    Rep --> Out["Target archive (Create mode)"]
    Copy --> Out
```

Ветка копирования — это то, что сохраняет стили, медиа и служебные файлы, которые ридер проигнорировал. Не делай «проверить и тихо пропустить» для плохих элементов в ассемблере; это скрывает дефект, который пользователь уже увидел.

В ACME: обертка над пакетом копирует неизмененную запись **без декомпрессии и повторной компрессии**, когда формат это позволяет. Она пишет сжатые байты с оригинальным CRC и размерами (запись в режиме passthrough), и репортит прогресс каждые 64 МБ скопированных данных:

```csharp
var buffer = new byte[_copyBufferLength];   // 1 MB
var left = source.CompressedSize;
while (left > 0)
{
    var length = (int)Math.Min(buffer.Length, left);
    var read = await content.ReadAsync(buffer, 0, length, cancellationToken);
    if (read <= 0)
    {
        throw new InvalidDataException($"Entry {source.FullName} ends before its compressed size");
    }

    await _output.WriteAsync(buffer, 0, read, cancellationToken);
    left -= read;
    await reportCopied(read);   // renews the task lease every N MB (15.10)
}
```

Почему: для пакета с большими видео повторная компрессия тратит минуты CPU и ничего не меняет. Проверка «заканчивается до достижения сжатого размера» превращает обрезанный ввод в четкую ошибку, а не в битый вывод.

Частая ошибка: прогонять элементы разметки туда-обратно (round-trip) через обобщенную HTML/XML библиотеку и предполагать, что вывод будет таким же. Библиотека может изменить регистр элементов или форму пустых элементов. Проверяй **собранный элемент** (assembled member), а не только извлеченный текст.

---
## 15.8 Текст и кодировки

### Байты и текст

Файл — это байты. Текст появляется только тогда, когда ты декодируешь байты с помощью `Encoding`. Два частых факта:

- `StreamReader` без указания кодировки предполагает UTF-8.
- Невалидные байты **молча** заменяются на `U+FFFD` (символ замены). Никаких исключений, просто сломанный текст в дальнейшем.

### BOM

BOM (byte order mark) — это необязательный префикс, который указывает кодировку:

| Кодировка | Байты BOM |
|---|---|
| UTF-8 | `EF BB BF` |
| UTF-16 LE | `FF FE` |
| UTF-16 BE | `FE FF` |
| UTF-32 LE | `FF FE 00 00` |

Дефолтные настройки в .NET непоследовательны, и на собеседованиях любят спрашивать такое:

| Код | Пишет BOM? |
|---|---|
| `new StreamWriter(stream)` | Нет (UTF-8 без BOM) |
| `new StreamWriter(stream, Encoding.UTF8)` | **Да**, если поток находится на позиции 0 или не поддерживает seek |
| `new StreamWriter(stream, new UTF8Encoding(false))` | Нет |
| `File.WriteAllText(path, text)` | Нет |
| `File.WriteAllText(path, text, Encoding.UTF8)` | **Да** |
| `Encoding.UTF8.GetBytes(text)` | Нет (`GetPreamble()` — это отдельная история) |

```csharp
private static readonly Encoding _utf8WithoutBom = new UTF8Encoding(encoderShouldEmitUTF8Identifier: false);
```

Почему BOM всё ломает: парсер JSON, shell-скрипт, импортер CSV или побайтовое сравнение в тесте увидят три лишних байта. `Encoding.UTF8.GetString` для файла с BOM возвращает строку, которая начинается с `﻿`, что невидимо в отладчике и ломает `StartsWith("<?xml")`.

В ACME: три связанных правила:

- Дефолтная кодировка исходного файла — `new UTF8Encoding(false)`, то есть UTF-8 **без** BOM.
- Целевая кодировка — это исходная кодировка, нормализованная до одной из Unicode-кодировок, чтобы выходной файл мог вместить любой переведенный текст, даже если исходник был в legacy-кодировке.
- C#-файлы самого сервиса должны сохраняться в UTF-8 без BOM; за этим следят `.editorconfig` и скрипт валидации.

### Чтение с определением кодировки

```csharp
using var reader = new StreamReader(stream, fallbackEncoding, detectEncodingFromByteOrderMarks: true);
```

`detectEncodingFromByteOrderMarks` (по дефолту `true`) смотрит только на BOM. Если BOM есть, он побеждает `fallbackEncoding`. Если его нет, используется `fallbackEncoding`. Он **не** угадывает старые кодовые страницы, такие как windows-1251.

Для файлов без BOM у тебя есть три варианта:

1. Формат сам объявляет ее (`<?xml encoding="...">`, HTML `<meta charset>`, поле в манифесте). Прочитай ее оттуда.
2. **Строгая валидация UTF-8**: декодируй через `new UTF8Encoding(false, throwOnInvalidBytes: true)` и считай `DecoderFallbackException` признаком того, что это "не UTF-8".
3. Библиотека эвристического определения кодировки, как крайняя мера, с показом результата пользователю.

В ACME: детектор форматов строго валидирует UTF-8 перед парсингом встроенного JSON:

```csharp
private static readonly Encoding _strictUtf8 = new UTF8Encoding(false, true);

try
{
    _strictUtf8.GetCharCount(json, 0, length);
    return JsonDocument.Parse(new ReadOnlyMemory<byte>(json, 0, length));
}
catch (DecoderFallbackException)
{
    return null;   // not this format
}
```

Совет: старые кодовые страницы (`windows-1251`, `shift_jis`) по дефолту недоступны в .NET Core. Вызови `Encoding.RegisterProvider(CodePagesEncodingProvider.Instance)` один раз при старте приложения.

### Окончания строк

- `Environment.NewLine` — это `\r\n` на Windows и `\n` на Linux. Код, который пишет `Environment.NewLine`, выдает разные файлы на ноутбуке разработчика и в контейнере.
- `StreamReader.ReadLine` принимает `\n`, `\r` и `\r\n`, и отбрасывает их. Если ты собираешь файл заново из строк, ты теряешь исходный формат окончаний.
- `StreamWriter.NewLine` управляет тем, что пишет `WriteLine`. Задавай его явно.

В ACME: общий writer целевых файлов по дефолту явно задает `NewLine` как `"\r\n"`, а форматы, чьи файлы используют `\n` (YAML, Apple `.strings`, XML-экспортеры для Android), передают `"\n"`. Выходной файл никогда не зависит от ОС пода.

Частая ошибка: тестовые фикстуры, которые меняют окончания строк из-за `git config core.autocrlf`. Побайтовая проверка проходит на Linux CI и падает на Windows-ноутбуке. Помечай фикстуры как бинарные или `-text` в `.gitattributes`.

---

## 15.9 Асинхронный I/O

### Правила

- Используй асинхронные перегрузки с `CancellationToken`: `ReadAsync(Memory<byte>, ct)`, `WriteAsync(ReadOnlyMemory<byte>, ct)`, `CopyToAsync(destination, ct)`, `FlushAsync(ct)`.
- Отдавай предпочтение перегрузкам с `Memory<byte>`; они возвращают `ValueTask` и позволяют избежать аллокаций.
- `CopyToAsync` по дефолту использует буфер из пула на 81 920 байт — размер выбран так, чтобы оставаться ниже порога LOH.
- Никакого sync-over-async (`.Result`, `.Wait()`) — смотри главу 03 (Async и await в деталях).
- Никакого синхронного I/O внутри асинхронных методов для файловых или сетевых потоков. Синхронный `Read` на `FileStream` блокирует поток из thread pool на всё время ожидания диска.

В ACME: сервис временных файлов содержит синхронный хелпер stream-to-Base64 с циклом `Read`. Его буфер специально равен 3072 байтам: это кратно 3, поэтому в середине вывода не появляется паддинг Base64. Обрати внимание на честное ограничение: комментарий гласит «we cannot use `MemoryStream` because the stream can be too big», но результат — это всё ещё одна большая `string` (а Base64 занимает 4/3 от входа). Для действительно большого контента пиши Base64 в поток с помощью `ToBase64Transform` и `CryptoStream` или вообще избегай Base64.

### Отмена: передавай скомпонованный токен

В ACME, из правил C#: прокидывай `CancellationToken` через всю цепочку асинхронных вызовов; когда метод создает linked token (токен вызывающего кода + таймаут), передавай в каждый `await` **именно linked token**, а не исходный параметр.

```csharp
using var timeoutCts = new CancellationTokenSource(_timeout);
using var linkedCts = CancellationTokenSource.CreateLinkedTokenSource(ct, timeoutCts.Token);
var token = linkedCts.Token;

// BAD — skips the timeout
return await reader.ReadToEndAsync(ct);

// GOOD — respects both the caller and the timeout
return await reader.ReadToEndAsync(token);
```

### Multi-targeting и недостающие перегрузки

`TextReader.ReadToEndAsync(CancellationToken)` существует только начиная с .NET 7. Библиотека, которая также собирается под старый рантайм, не может его вызвать. В ACME сервис собирается под текущий и старый рантаймы, поэтому в нем есть небольшое расширение (`ReadToEndWithBackwardCompatibility`), которое вызывает новую перегрузку под `#if`, а иначе — старую. Общий урок: в multi-targeted коде прячь разницу версий в один хелпер, вместо того чтобы рассыпать `#if` повсюду.

### Суффикс `Async`: две конвенции

| | Рекомендации Microsoft (TAP) | В ACME |
|---|---|---|
| Правило | Методы, возвращающие `Task`/`ValueTask`, заканчиваются на `Async` | Никакого суффикса `Async`: `Load`, `Save`, `Extract` |
| Сильная сторона | Всё понятно в месте вызова; допускает пары синхронных и асинхронных методов (`Read` / `ReadAsync`) | Более короткие имена; почти всё асинхронно, поэтому суффикс не несет полезной информации |
| Слабая сторона | Шум в коде, где каждый метод асинхронный | Вызывает путаницу рядом с методами BCL (`CopyToAsync`) и в коде, где есть и синхронные, и асинхронные версии |
| Старый код | — | Уже существующие `...Async` методы остаются; у всех **новых** методов суффикса нет |

На собеседовании знай обе, скажи, какую использует твоя команда, и отметь, что консистентность внутри одной кодовой базы важнее самого выбора. API фреймворков и библиотек (включая твои собственные публичные NuGet-пакеты) должны следовать рекомендациям Microsoft, потому что потребители ожидают именно этого.

---
## 15.10 Долгие операции над большими файлами

### Проблема lease

Работа с большими файлами часто идет в фоновой задаче, которую воркер **захватывает** на ограниченное время — берет lease. Если lease истекает, пока работа еще идет, другой воркер решает, что задача потерялась, и запускает её заново. Глава 08 (Background task processing) объясняет модель задач; вот что это означает для циклов обработки файлов.

```mermaid
sequenceDiagram
    participant W as Task worker
    participant L as Format loop
    participant P as IProgressUpdater
    participant T as Task store

    W->>T: capture the task for a short lease
    W->>L: process the file with the progress updater
    loop every N pages or entries or rows
        L->>P: UpdateIfNeed with count and batch size
        P->>T: renew the lease and save progress
    end
    L-->>W: result
    W->>T: complete the task
```

Что происходит, когда цикл молчит дольше, чем длится lease:

- второй воркер захватывает задачу и выполняет её **параллельно с первым** — загрузки и вызовы платных сервисов происходят дважды;
- каждый повторный захват увеличивает счетчик; после нескольких попыток задача отправляется на ручной разбор;
- stage, который не может возобновить работу с сохраненного состояния, фейлит всю операцию.

Почему бы просто не сделать lease длинным? Потому что тогда под, который умирает сразу после захвата задачи, оставит её висеть без дела на весь срок lease. Короткие lease плюс репорты прогресса от живой задачи дают и быстрое восстановление, и безопасность.

### В ACME: репортим прогресс из каждого цикла

Из правил C#: репорти прогресс из каждого цикла в disassembly, assembly, превью и препроцессинге, один раз на батч естественных для цикла единиц (страниц, картинок, файлов, сегментов, записей). Перед единичным долгим вызовом внутри цикла (большое сохранение, рендер, скачивание или загрузка) сначала вызови `Update`, чтобы вызов начался со свежим lease.

Хелпер небольшой:

```csharp
public static async Task UpdateIfNeed(
    this IProgressUpdater progressUpdater,
    int count,
    string message,
    int batchSize,
    object payload = null)
{
    if (count % batchSize == 0)
    {
        await progressUpdater.Update(message, payload);
    }
}

public static Task UpdateIfNeedByEntries(this IProgressUpdater progressUpdater, int count) =>
    progressUpdater.UpdateIfNeed(count, $"Processed {count} entries", DefaultEntriesBatchSize);
```

И цикл, который его использует:

```csharp
var processed = 0;
foreach (var sourceElement in sourceElements)
{
    await tryTranslateElement(sourceElement, translations, settings, targetLanguageId);
    await elementWriter.Write(sourceElement);

    processed++;
    await progressUpdater.UpdateIfNeedByEntries(processed);
}
```

Правила вокруг этого:

- **Принимай апдейтер параметром и прокидывай дальше.** Никогда не создавай "null" апдейтер внутри сервиса; его могут передавать только точки входа, которые действительно работают без задачи. Сервис, который создает собственный null-апдейтер, заставляет молчать все циклы под ним.
- **Не оборачивай операцию во внешний таймер хартбитов.** Таймер репортит "alive", даже если внутренняя логика зависла — а это ровно противоположное тому, для чего нужен этот сигнал.
- **Выбирай размер батча по времени, а не по привычке.** Время между двумя апдейтами должно оставаться намного меньше, чем lease на самом большом реальном файле, а не на тестовой фикстуре.
- **Считай байты при копировании.** Для копирования стрима естественная единица — байты (ZIP-обертка репортит каждые 64 МБ).
- Апдейт прогресса может нести payload (объем уже выполненной работы), так что потерянная попытка сможет возобновиться, а не начинать всё сначала.

Частая ошибка: `count % batchSize == 0` со счетчиком, который растет больше чем на 1 за шаг (например, `count += page.Paragraphs.Count`). Счетчик может перепрыгнуть все значения, кратные размеру батча, и так ничего и не зарепортить. Делай инкремент по единице на штуку или отслеживай «последний зарепорченный», как это делает ZIP-обертка:

```csharp
_copied += length;
if (_copied - _reported < ProgressBytesInterval)
{
    return;
}

_reported = _copied;
await _progressUpdater.Update($"Copied {_copied / _megabyte} MB of the package");
```

---

## 15.11 Тестирование кода для файлов

Общие правила тестирования (AAA, нейминг, FakeItEasy) описаны в главе 10 (Unit and integration testing). Код для файлов добавляет пару специфичных моментов.

**Стримы в тестах.** `MemoryStream` отлично подходит для тестов: правило "никаких `new MemoryStream()`" касается продакшен-буферов. Собирай инпуты в памяти, когда можешь — это быстро и не требует очистки.

```csharp
private static byte[] zipWithEntry(string entryName, byte[] content, CompressionLevel level)
{
    using var buffer = new MemoryStream();
    using (var archive = new ZipArchive(buffer, ZipArchiveMode.Create, leaveOpen: true))
    {
        var entry = archive.CreateEntry(entryName, level);
        using var entryStream = entry.Open();
        entryStream.Write(content, 0, content.Length);
    }

    return buffer.ToArray();
}
```

**Фикстуры.** Открывай файлы фикстур относительно папки с аутпутом тестовой сборки, и никогда — относительно текущей рабочей директории (она отличается в разных раннерах).

В ACME: тесты используют `TestContext.CurrentContext.OpenReadByRelativePath("Resources/fixture.json")`; правила запрещают `File.ReadAllText(Path.Combine("Resources", ...))`.

**Временные папки.** Одна уникальная папка на тест (`Path.Combine(Path.GetTempPath(), "<Fixture>-" + Guid.NewGuid().ToString("N"))`), которая создается в `[SetUp]` и удаляется с `recursive: true` в `[TearDown]`. Тесты могут использовать временную папку ОС; продакшен-код не должен.

**Тестируй граничные случаи, с которыми сталкивается продакшен.**

| Scenario | How to test it |
|---|---|
| Инпут без поддержки seek | Оберни инпут в небольшой тестовый стрим, у которого `CanSeek` равен `false` |
| Стрим вызывающего кода остается открытым | После вызова проверь ассертом, что `stream.CanRead` всё еще `true` |
| Выбор между памятью и диском | `[TestCase]` с перебором (путь задан, длина, порог) → ожидаемый тип стрима |
| Прогресс в долгих циклах | Записывающий апдейтер прогресса; уменьши размер батча; проверь ассертом, что репортов больше одного |
| Кодировка | Проверяй ассертом первые байты (без `EF BB BF`), а не только раскодированный текст |
| Бинарный payload | Проверяй ассертом сигнатуру файла, например PNG `89 50 4E 47` |

В ACME: два урока из тестов на превью. Пиши ассерты на тот payload, который ты реально производишь (PNG-превью проверяется по его сигнатуре, а не по HTML-строкам). И выбирай границу размера, которая отделяет успех от сценария с ошибкой: один тест требует больше 10 000 байт, потому что страница с ошибкой, которую он не должен принимать, весит около 4 000 байт.

В ACME: апдейтер прогресса, который передается в тестируемый код — это записывающий `TestProgressUpdater`, лежащий в локальной переменной в секции `// Arrange`, и никогда не инлайновый null-апдейтер — тест должен иметь возможность прочитать, что зарепортил код. В тестах есть только комментарии `// Arrange`, `// Act`, `// Assert`, и никаких строк с сообщениями в `Assert.That`.

Частая ошибка: тест меняет глобальную статическую настройку (например, интервал прогресса) и не возвращает её обратно. Восстанавливай её в блоке `finally` и держи такие тесты подальше от параллельных прогонов.

---

## В ACME — сводка специфичных для компании правил

- Буферы для контента, который может быть размером с документ, берутся из `ITempFileService.GetStream(expectedLength)`, и никогда через `new MemoryStream()`. Старые места с `new MemoryStream()` отслеживаются как техдолг.
- Передавай реальную ожидаемую длину; `GetStream(0)` — это всегда память. Несконфигурированный путь для временных файлов тихо отключает использование диска.
- Временные файлы: сконфигурированная папка, GUID в именах, `FileMode.CreateNew`, подпапки на каждую операцию и sweeper (чистильщик), который пропускает используемые файлы.
- `await using` для каждого `IAsyncDisposable`; возвращаемый стрим принадлежит вызывающему коду; обертки над стримом, которым ты не владеешь, используют `leaveOpen: true`.
- Сборка пакетов (package assembly): читай исходник один раз, заменяй переведенные записи, остальное копируй (по возможности сжатыми байтами).
- Исходный текст по умолчанию в UTF-8 без BOM; кодировка на выходе — Unicode; `NewLine` задается явно.
- Никакого суффикса `Async` у новых методов; везде передавай собранный cancellation token.
- Каждый цикл в долгой работе с файлами репортит прогресс через апдейтер, который он получил.
## Чек-лист для ревью кода работы с файлами и потоками

| Что проверяем | На что смотреть |
|---|---|
| Размер | `ReadAllBytes`, `ReadAllText`, `ToArray()`, `new MemoryStream()` на контенте, который может быть большим |
| Поддержка seek | `Position`, `Seek`, `Length` на потоке из сети, запроса или декомпрессора |
| Позиция | Буфер записали и передали дальше без `Position = 0` |
| Владение | `using` на возвращаемом потоке; dispose параметра; обертка без `leaveOpen` |
| Асинхронность | `using` вместо `await using`; синхронные `Read`/`Write` в асинхронном коде; пропущенный или сырой токен |
| Порядок сброса (flush) | Чтение буфера до того, как вызван dispose у writer'а или `ZipArchive` |
| Архивы | `ZipArchiveMode.Update` на больших входных данных; `Path.Combine(target, entry.FullName)` без проверки префикса |
| Кодировка | `Encoding.UTF8` во writer'е (пишет BOM); декодирование без знания кодировки; `Environment.NewLine` в выводе |
| Временные файлы | Нет очистки при ошибке; имена контролируются пользователем; системная папка temp в контейнере |
| Долгие циклы | Нет репорта прогресса; null-updater создается внутри сервиса; счетчик, который может пропустить батч |
| Тесты | Только крошечные фикстуры; нет кейсов с потоком без поддержки seek; нет проверок на лидирующие байты (BOM) |

---

## Уголок интервью

### Если собеседуют тебя

**1. Что означают `CanSeek`, `Position` и `Length`, и какие потоки не поддерживают seek?**
Хороший ответ включает:
- Возможности зависят от инстанса; неподдерживаемые вызовы бросают `NotSupportedException`.
- Сетевые потоки и HTTP-тела, потоки сжатия, потоки элементов ZIP-архива, `Request.Body` не поддерживают seek.
- Проверяй `CanSeek`; буферизуй один раз в копию с поддержкой seek только тогда, когда это нужно консьюмеру.

**2. Как ты будешь хешировать или загружать файл на 5 ГБ?**
Хороший ответ включает:
- Буду стримить: `File.OpenRead` / `FileStream` с увеличенным буфером и `SequentialScan`, `HashDataAsync(stream)` или `CopyToAsync`.
- Почему не `ReadAllBytes`: лимит в 2 ГБ, LOH, множество одновременных запросов.
- Cancellation token, прогресс для долгой работы, таймауты на стороне сети.

**3. Кто должен вызывать dispose у потока, переданного в метод?**
Хороший ответ включает:
- Создатель или явный владелец; параметр — не твой.
- Обертки по умолчанию закрывают внутренний поток — используй `leaveOpen: true`.
- Возвращаемым потоком владеет вызывающий код; делай dispose только при ошибке до возврата из метода.

**4. `using` против `await using` для потоков — есть ли разница?**
Хороший ответ включает:
- `Dispose` может делать flush, а это настоящий I/O; `DisposeAsync` делает это без блокировки thread'а.
- ASP.NET Core по умолчанию запрещает синхронный I/O на теле ответа.

**5. Какие есть ограничения у `MemoryStream`, и что ты используешь вместо него?**
Хороший ответ включает:
- Один массив, capacity типа `int` (около 2 ГБ), удвоение размера с копированием, LOH при размере больше 85 000 байт.
- Задавай размер заранее, если он известен; `ArrayPool` для временных массивов; `RecyclableMemoryStream` для множества средних буферов; временный файл (сброс на диск) при превышении порога.
- `ToArray` копирует, `GetBuffer` выдает массив с неиспользуемой capacity.

**6. Как безопасно создавать и удалять временные файлы в контейнере?**
Хороший ответ включает:
- Уникальные имена (`GetRandomFileName`, GUID), `CreateNew`, выделенная папка.
- `DeleteOnClose` или `try/finally`, плюс sweeper для остатков после крашей.
- Лимиты ephemeral-storage и выселение pod'ов; никогда не использовать имена от пользователя.

**7. Когда стоит использовать `ZipArchiveMode.Update`?**
Хороший ответ включает:
- Редко: он загружает открытые элементы в память и перезаписывает архив при dispose.
- Для больших архивов: открываешь исходный через `Read`, делаешь новый через `Create`, копируешь неизмененные элементы.
- Режим `Read` сначала копирует входной поток без поддержки seek в память.

**8. Что такое zip-slip и как его предотвратить?**
Хороший ответ включает:
- Имена элементов с `../` или абсолютными путями выходят за пределы целевой папки.
- `GetFullPath` + `ordinal` проверка префикса относительно корня с замыкающим разделителем.
- Современный `ExtractToDirectory` это проверяет; самописные циклы тоже должны. А еще zip-бомбы: считай реальные байты.

**9. Почему мой выходной файл начинается с `EF BB BF`, и как этого избежать?**
Хороший ответ включает:
- У `Encoding.UTF8` есть преамбула; `StreamWriter` и `File.WriteAllText(..., Encoding.UTF8)` ее пишут.
- Используй `new UTF8Encoding(false)` или дефолтную кодировку `StreamWriter`.
- Упомяни, где BOM все ломает (JSON, скрипты, побайтовое сравнение, `﻿` в строках).

**10. Как ты будешь читать текстовый файл, если не знаешь его кодировку?**
Хороший ответ включает:
- Детект по BOM (`detectEncodingFromByteOrderMarks`) покрывает только BOM.
- Сначала — кодировка, объявленная в формате; строгая валидация UTF-8 с `throwOnInvalidBytes`; кодовые страницы через `CodePagesEncodingProvider`; эвристический детектор в качестве последнего шага.
- Дефолтное декодирование молча заменяет невалидные байты.

**11. Фоновая джоба обрабатывает большие файлы и иногда запускается дважды. Что ты проверишь?**
Хороший ответ включает:
- Таймаут на lease или visibility, который короче "тихой" части работы.
- Репортить прогресс (обновлять lease) изнутри цикла, на каждый батч и перед долгими одиночными вызовами.
- Идемпотентные сайд-эффекты (загрузки, платные вызовы) как вторая линия защиты; возобновление работы с сохраненного прогресса.

**12. Что такое конвенция суффикса `Async`, и стал бы ты ей следовать?**
Хороший ответ включает:
- Гайдлайны Microsoft TAP: да, особенно для публичных API библиотек и пар sync/async.
- Некоторые команды отказываются от него в полностью асинхронном прикладном коде; консистентность в рамках одной кодовой базы важнее.

**13. Как ты тестируешь код, который должен работать с потоками без поддержки seek?**
Хороший ответ включает:
- Тестовую обертку над потоком с `CanSeek = false` (и бросающим ошибку `Length`).
- Проверяй поведение и то, что поток вызывающего кода все еще открыт; тестируй с реалистичным порядком размера.

### Если собеседуешь ты

**Что спрашивать.** Начни с небольшой задачи: "Напиши метод, который принимает `Stream` с ZIP-архивом и возвращает новый архив, где каждый `.html` элемент прогоняется через `Func<string, string>`." Затем добавляй ограничения одно за другим: на входе — тело HTTP-ответа; размер архива — 3 ГБ; метод бежит в фоновой таске с lease на 3 минуты; HTML-файлы могут быть в windows-1252 или в UTF-8 с BOM.

**Проверки на глубину:**

- "Твой метод вызывает dispose у входного потока. Это правильно? Кто его создал?"
- "У входного потока нет поддержки seek. Что делает `ZipArchive` в режиме `Read`? Что бы ты сделал вместо этого?"
- "Куда идет вывод — в память или на диск? Кто это решает и на основе какой цифры?"
- "Ты использовал `ZipArchiveMode.Update`. Что произойдет с памятью на файле в 2 ГБ?"
- "Элемент называется `../../etc/passwd`. Твой код его куда-нибудь запишет?"
- "Переведенный HTML теперь начинается с `﻿`. Откуда это взялось?"
- "Джоба запускается дважды только на больших файлах. Объясни мне, почему."
- "Как бы ты это протестировал без фикстуры на 3 ГБ?"

**Зеленые флаги:**

- Спрашивает про размер и поддержку seek перед тем, как писать код.
- Называет правило владения и использует `leaveOpen` без подсказок.
- Использует режимы `Read` + `Create` и копирует неизмененные элементы вместо `Update`.
- Знает про поведение BOM у `Encoding.UTF8` в сравнении с `new UTF8Encoding(false)`.
- Связывает долгие циклы с lease и дублированием сайд-эффектов, и предлагает репортить прогресс на каждый батч.
- Предлагает тесты на краевые случаи: входной поток без seek, оставленный открытым поток, лидирующие байты.

**Красные флаги:**

- `File.ReadAllBytes` или `ToArray()` как первое действие для любого файла.
- `using` на потоке, который он возвращает, или dispose параметра.
- "Просто сделай lease на 2 часа."
- Считает, что кодировка — "всегда UTF-8" без плана на BOM или легаси-файлы.
- Распаковывает элементы через `Path.Combine(target, entry.FullName)` без проверки.

**Рубрикатор оценки:**

| Уровень | Сигналы |
|---|---|
| Junior | Читает и пишет файлы хелперами `File.*`; знает про `using`; сбрасывает `Position`, когда подскажут |
| Senior | Стримит большие данные; знает `CanSeek`, `leaveOpen`, `await using`, режимы ZIP, дефолты BOM, zip-slip; прокидывает cancellation; тестирует входной поток без seek |
| Staff | Все из Senior, плюс: политика буферизации (память или диск, заявленный размер, конфигурация, очистка); рассуждения о lease и идемпотентности; дизайн замены или копирования пакета; стратегия выбора кодировки для неизвестных входных данных; чек-лист для ревью и тесты, которые падают при новых нарушениях |
## Упражнения

1. **Найди четыре бага.**

   ```csharp
   public async Task<Stream> Normalize(Stream input, CancellationToken ct)
   {
       using var reader = new StreamReader(input);
       var text = await reader.ReadToEndAsync();
       var output = new MemoryStream();
       using var writer = new StreamWriter(output, Encoding.UTF8);
       await writer.WriteAsync(text.Replace("\r\n", "\n"));
       return output;
   }
   ```

2. **Seekable или нет.** Напиши метод `EnsureSeekable(Stream source, long expectedLength, ITempFileService tempFileService, CancellationToken ct)`, который возвращает seekable-поток на позиции 0 и делает очевидным, кто владеет результатом.
3. **Replace-or-copy.** Напиши основной цикл сборщика пакетов с помощью `System.IO.Compression`: на вход дается исходный архив и словарь `path → translated stream`, на выходе нужно записать целевой архив. Не используй режим `Update`.
4. **Progress, который никогда не срабатывает.** В цикле выполняется `count += page.Paragraphs.Count; await progressUpdater.UpdateIfNeed(count, "...", 50);`. Объясни, в каком случае он никогда не отправит отчет, и исправь это.
5. **Ревью дизайна temp-файлов.** Коллега предлагает: «Использовать `Path.GetTempFileName()` для каждой загрузки, удалять файл в конце запроса». Перечисли риски в контейнеризованном сервисе и предложи дизайн получше.

<details>
<summary>Ответы</summary>

1. (a) `StreamReader` без `leaveOpen` вызывает dispose для `input`, которым метод не владеет. (b) `ReadToEndAsync()` игнорирует `ct` (используй `ReadToEndAsync(ct)` на .NET 7+). (c) `using var writer` диспоузит writer — а вместе с ним и `output` — при возврате из метода: вызывающий код получит закрытый поток. Используй `leaveOpen: true`, делай flush и задавай `output.Position = 0`. (d) `Encoding.UTF8` пишет BOM; используй `new UTF8Encoding(false)`, если BOM не требуется обязательно. Бонус: весь текст находится в памяти дважды; большие входные данные лучше обрабатывать построчно, а буфер брать из temp-file service.
2. Если `source.CanSeek`, задай `Position = 0` и верни его (вызывающий код сохраняет владение тем же объектом). Иначе `var buffer = tempFileService.GetStream(expectedLength);`, `CopyToAsync(buffer, ct)`, `buffer.Position = 0`, сделай dispose для `buffer` при ошибке, верни его. Поскольку результатом будет либо поток вызывающего кода, либо новый, возвращай небольшой тип-результат с флагом `OwnsStream` или всегда возвращай новый поток — сделай это правило очевидным в сигнатуре.
3. Открой исходный архив с `new ZipArchive(source, ZipArchiveMode.Read, leaveOpen: true)`, а целевой с `ZipArchiveMode.Create, leaveOpen: true`. Для каждого entry из исходника: нормализуй путь; создай target entry с таким же именем; если он есть в словаре, скопируй переведенный поток, иначе скопируй `entry.Open()`; делай dispose потока entry перед переходом к следующему. Сохраняй directory entries. Отправляй progress для каждого entry. Делай dispose целевого архива до того, как кто-то начнет читать результат.
4. Если на одной странице 30 параграфов, `count` будет 30, 60, 90, 120... — он попадает на кратное 50 лишь иногда, а при некоторых размерах страниц (например, 7, потом 7, ...) он может очень долго не совпадать. Исправление: отслеживай `lastReported` и отправляй отчет, когда `count - lastReported >= batchSize`, или вызывай хелпер один раз на страницу со счетчиком страниц.
5. Риски: общая temp-папка ОС; брошенные файлы при исключениях и падениях; лимит ephemeral-storage и вытеснение (eviction) пода; лимит в 65535 файлов на Windows; temp-файлы хранят клиентские данные дольше, чем нужно. Лучше: сконфигурированная temp-папка (отдельный volume с лимитом размера), GUID-имена с `CreateNew`, `DeleteOnClose` или `try/finally`, подпапка на каждую операцию для тулзов, которым нужны пути, sweeper с grace period для остатков и метрики размера папки.

</details>

---

## Итоги

- У потока есть возможности (capabilities): проверяй `CanSeek` перед использованием `Position`, `Seek` или `Length`; буферизируй non-seekable поток один раз и только тогда, когда консьюмеру нужно делать seek.
- После записи в буфер задавай `Position = 0` перед следующим читателем; `Read` может вернуть меньше байтов, чем запрошено.
- Стрими большие файлы; `File.ReadAllBytes` и `ToArray()` подходят только для небольших данных.
- Владение (ownership): создатель вызывает dispose, возвращенный поток принадлежит вызывающему коду, врапперам нужен `leaveOpen: true` для потоков, которыми ты не владеешь, а `await using` — это дефолт для потоков.
- `MemoryStream` — это один массив: максимум около 2 ГБ, LOH, копируется при росте. Используй политику буферизации, которая пишет на диск при превышении порога, с объявленным ожидаемым размером.
- Temp-файлам нужны уникальные имена, отдельная папка, очистка при ошибках и sweeper на случай падений.
- Архивы: читай в режиме `Read`, пиши в режиме `Create`, копируй неизмененные entries; избегай `Update` на больших входных данных; защищайся от zip-slip и zip-бомб.
- Кодировки: `Encoding.UTF8` пишет BOM, `new UTF8Encoding(false)` — нет; распознавание BOM не определяет legacy-кодировки (code pages); задавай `NewLine` явно.
- Долгие файловые циклы должны репортить progress батчами, чтобы task lease не протух и работа не выполнилась дважды.
- Тестируй production-крайности: non-seekable входные данные, брошенный открытым поток, leading-байты, больше одного отчета о прогрессе.

Anki-колода: anki/15-working-with-files.txt
