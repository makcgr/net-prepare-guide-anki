<!-- src-sha256: fe6bf9247a23 -->
# 03. Глубокое погружение в async и await

## Почему эта глава важна

Почти на каждом собеседовании по .NET есть вопросы про async. Некоторые простые («что делает `await`?»). Многие —
нет: «почему этот код ловит deadlock?», «почему сервис перестал отвечать, когда CPU был на 10%?», «куда
пропал этот exception?». Ответы показывают, понимает ли кандидат runtime или только
синтаксис. В реальной работе ставки высоки: один `.Result` на hot path или один обработчик `async void`
могут завалить целый под под нагрузкой. Каждый сервис Smartcat — это хост ASP.NET Core, который общается с
MongoDB, Kafka и другими сервисами по сети, поэтому почти весь наш код — async.

## Что ты научишься делать

- Объяснять, что компилятор генерирует для `async` метода и что такое паттерн awaiter.
- Выбирать между `Task` и `ValueTask`, и перечислять правила, которые делают `ValueTask` безопасным.
- Объяснять `SynchronizationContext`, `ConfigureAwait(false)` и почему sync-over-async опасен даже
  в ASP.NET Core, где он не вызывает deadlock.
- Писать правильный код для cancellation, timeout, throttling и streaming, и тестировать его с fake clock.
- Диагностировать thread-pool starvation с помощью `dotnet-counters`, `dotnet-stack` и `dotnet-dump`.
- Ревьюить async код по правилам Smartcat (D6, D15, A7, A9, A20, T8).

## 1. Ментальная модель: async — это про thread'ы, которые ты не блокируешь

**Концепция.** Большинство серверного кода — I/O-bound: он ждет MongoDB, Kafka, HTTP или диск. Синхронный
вызов удерживает thread, пока сетевая карта и удаленный сервер делают свою работу. Асинхронный вызов
возвращает thread обратно в thread pool, пока I/O в состоянии pending. Когда I/O завершается,
runtime берет любой свободный thread из пула и продолжает выполнение метода с того места, где он остановился.

**Почему это важно.** Thread'ы дорогие (каждый резервирует stack от 1 МБ и больше, плюс затраты на scheduling),
а thread pool добавляет новые thread'ы медленно. Сервису с 200 запросами, ждущими Mongo, нужно 200
thread'ов в синхронной модели, и всего несколько — в асинхронной. Async не делает один запрос
быстрее. Он позволяет сервису обрабатывать больше запросов с теми же ресурсами.

| | Synchronous I/O | Asynchronous I/O |
|---|---|---|
| Thread во время ожидания | Заблокирован, не может делать другую работу | Возвращен в пул |
| Threads для 1000 одновременных ожиданий | ~1000 | Несколько |
| Latency одного вызова | Одинаковая | Одинаковая (небольшой overhead) |
| Сценарий отказа под нагрузкой | Thread-pool starvation | Перегрузка downstream, если нет throttling |

**Совет.** «There is no thread», пока выполняется настоящая async I/O операция. OS завершает I/O,
а runtime ставит в очередь continuation. Если кто-то скажет тебе, что «`await` выполняет код в background
thread», то это первое заблуждение, которое нужно исправить.

**Частая ошибка.** Думать, что `async` делает CPU-bound работу параллельной. Метод `async`, который только
вычисляет, выполняется полностью синхронно на caller thread. Про работу с CPU читай в главе 04
(Multithreading, concurrency и distributed locks).
## 2. Что генерирует компилятор

### 2.1 Конечный автомат (state machine)

**Концепция.** Компилятор C# переписывает каждый метод `async` в тип конечного автомата. Исходное тело метода перемещается в метод `MoveNext()`. Локальные переменные, которые живут между вызовами `await`, становятся полями конечного автомата («поднятые» локальные переменные). Поле `state` запоминает, на каком именно `await` метод сейчас ожидает.

Этот метод:

```csharp
public async Task<int> CountWordsAsync(string path, CancellationToken cancellationToken)
{
    var text = await File.ReadAllTextAsync(path, cancellationToken);
    return text.Split(' ').Length;
}
```

превращается в (в упрощенном виде):

```csharp
// Simplified. The real type is a struct in Release builds and a class in Debug builds.
private struct CountWordsStateMachine : IAsyncStateMachine
{
    public int State;                              // -1 = running, 0 = waiting at await #1, -2 = done
    public AsyncTaskMethodBuilder<int> Builder;    // creates and completes the returned Task<int>
    public string Path;                            // parameters become fields
    public CancellationToken CancellationToken;
    private TaskAwaiter<string> _awaiter;          // the awaiter of the pending operation

    public void MoveNext()
    {
        int result;
        try
        {
            if (State != 0)
            {
                _awaiter = File.ReadAllTextAsync(Path, CancellationToken).GetAwaiter();
                if (!_awaiter.IsCompleted)
                {
                    State = 0;
                    // Registers MoveNext as the continuation and returns the thread to the caller.
                    Builder.AwaitUnsafeOnCompleted(ref _awaiter, ref this);
                    return;
                }
            }

            State = -1;
            var text = _awaiter.GetResult();       // returns the value or throws the stored exception
            result = text.Split(' ').Length;
        }
        catch (Exception exception)
        {
            State = -2;
            Builder.SetException(exception);       // the exception goes INTO the task
            return;
        }

        State = -2;
        Builder.SetResult(result);
    }

    public void SetStateMachine(IAsyncStateMachine stateMachine) => Builder.SetStateMachine(stateMachine);
}
```

Публичный метод становится небольшой заглушкой: он создает конечный автомат, копирует аргументы, вызывает `Builder.Start(ref stateMachine)` (что приводит к первому вызову `MoveNext()` в вызывающем thread) и возвращает `Builder.Task`.

**Почему это важно.** Из этого кода прямо вытекают три факта, и все три проверяют на собеседованиях:

1. **Метод выполняется синхронно до первого `await` незавершенной операции.** Если каждая ожидаемая операция уже завершена, весь метод отработает синхронно, и ничего не попадет в очередь.
2. **Исключения не покидают вызов.** Они перехватываются и сохраняются в возвращаемом task. Вызывающий код увидит их только тогда, когда сделает `await` для этого task (или прочитает `.Result`).
3. **Конечный автомат остается на стеке, пока ему не придется ждать.** В Release сборках это struct. Он упаковывается (boxed) в кучу только при первой реальной приостановке. Поэтому «быстрый путь» (когда все уже завершено) обходится очень дешево.

```mermaid
flowchart TD
    A[Caller calls CountWordsAsync] --> B[Stub creates state machine, calls MoveNext]
    B --> C{Awaited operation complete?}
    C -- yes --> D[Continue synchronously, GetResult]
    C -- no --> E[Box state machine, register MoveNext as continuation]
    E --> F[Return incomplete Task to caller; thread is free]
    F --> G[I/O completes, continuation queued]
    G --> H[Pool thread runs MoveNext again]
    H --> D
    D --> I[SetResult or SetException on the Task]
```

### 2.2 Паттерн awaiter

**Концепция.** `await` не требует именно `Task`. Он работает с любым выражением, тип которого имеет доступный метод `GetAwaiter()` (экземпляра или метод расширения). Тип awaiter-а должен иметь:

- `bool IsCompleted { get; }`
- `void OnCompleted(Action continuation)` (из `INotifyCompletion`), и опционально `UnsafeOnCompleted` (из `ICriticalNotifyCompletion`, который не прокидывает `ExecutionContext`, потому что builder прокидывает его сам);
- `GetResult()`, который возвращает значение (или `void`) и бросает исключение, если операция завершилась ошибкой.

Это основано на паттерне («утиная типизация»), как `foreach` и `GetEnumerator()`. Именно поэтому можно делать `await` для `Task.Yield()`, `ValueTask`, `ConfiguredTaskAwaitable` и даже для кастомных типов.

**Взгляд собеседующего.** Вопрос «Можешь ли ты сделать `await` для чего-то, что не является `Task`?» отделяет тех, кто понимает паттерн, от тех, кто знает только синтаксис.

### 2.3 Валидация аргументов и «ранние» (eager) исключения

Поскольку исключения попадают в task, проверки аргументов внутри `async` метода не падают в месте вызова. Они падают в момент `await`, который может находиться где-то очень далеко.

```csharp
// BAD: the ArgumentException surfaces only when somebody awaits the task.
public async Task<Report> BuildReportAsync(Guid projectId, CancellationToken cancellationToken)
{
    if (projectId == Guid.Empty)
        throw new ArgumentException("Project id is empty.", nameof(projectId));

    var project = await _projects.GetAsync(projectId, cancellationToken);
    return Report.From(project);
}

// GOOD when eager validation matters (public library API): validate, then call a local async function.
public Task<Report> BuildReportAsync(Guid projectId, CancellationToken cancellationToken)
{
    ArgumentOutOfRangeException.ThrowIfEqual(projectId, Guid.Empty);
    return BuildCoreAsync();

    async Task<Report> BuildCoreAsync()
    {
        var project = await _projects.GetAsync(projectId, cancellationToken);
        return Report.From(project);
    }
}
```

**Совет.** В прикладном коде первая версия обычно вполне подходит, потому что вызывающий код делает `await` сразу же. Разделение имеет значение для библиотек и итераторов.

### 2.4 Опускание (eliding) async и await

Ты можешь вернуть task напрямую, вместо того чтобы делать для него `await`:

```csharp
public Task<Project?> GetAsync(Guid id, CancellationToken cancellationToken) =>
    _repository.FindAsync(id, cancellationToken);   // no state machine
```

Это экономит создание конечного автомата, но меняет поведение:

| | `return task;` (опущено) | `return await task;` |
|---|---|---|
| Аллокации | Нет конечного автомата | Конечный автомат при первой приостановке |
| `using` / `try` вокруг вызова | **Disposed до завершения task** | Работает как ожидается |
| Исключения, брошенные синхронно вызываемым кодом | Бросаются в месте вызова | Сохраняются в task |
| Стек-трейс | Метод отсутствует в трейсе | Метод присутствует |
| Изменения `AsyncLocal` внутри метода | Видны вызывающему коду | Не видны вызывающему коду |

```csharp
// BAD: the client is disposed while the request is still running.
public Task<string> DownloadAsync(Uri uri)
{
    using var client = new HttpClient();
    return client.GetStringAsync(uri);
}
```

**Рекомендация.** Опускай `async`/`await` только в однострочных транзитных (pass-through) методах без `using`, `try` или дополнительной логики. Если сомневаешься, пиши `async`/`await`. Затраты на них невелики, в отличие от цены багов.
## 3. `Task`, `Task<T>`, `ValueTask` и `ValueTask<T>`

### 3.1 Task

**Концепция.** `Task` — это ссылочный тип, представляющий будущий результат: promise. Многие вызывающие методы могут делать ему `await`, одновременно и много раз. Ты можешь сохранить его, передать в `Task.WhenAll` и прочитать результат после завершения. Рантайм кэширует некоторые завершенные task'и (`Task.CompletedTask`).

### 3.2 ValueTask

**Концепция.** `ValueTask<T>` — это структура, которая хранит либо результат (синхронное завершение, без аллокаций), либо `Task<T>`, либо `IValueTaskSource<T>` (переиспользуемый объект из пула). Она существует для hot path'ей, где результат обычно доступен синхронно, например, при попадании в кэш или чтении буферизованного потока. По этой причине `IAsyncEnumerator<T>.MoveNextAsync()` возвращает `ValueTask<bool>`.

**Почему существуют правила.** Когда `ValueTask` оборачивает `IValueTaskSource` из пула, этот источник переиспользуется после того, как ты вызываешь `GetResult()`. Второй `await` может прочитать результат уже **другой** операции.

**Правила ValueTask** (запомни их, это классический вопрос на интервью):

1. Делай ему `await` **один раз**. Никогда не делай `await` одному и тому же `ValueTask` дважды.
2. Никогда не делай ему `await` **конкурентно** из двух мест.
3. Никогда не вызывай `.Result` или `.GetAwaiter().GetResult()` до его завершения.
4. Если тебе нужно что-то из вышеперечисленного, один раз вызови `.AsTask()` и используй полученный `Task`.

```csharp
// BAD: stored, awaited twice, and passed to WhenAll.
ValueTask<int> pending = _cache.GetCountAsync(key);
var first = await pending;
var second = await pending;                    // undefined behavior with pooled sources

// GOOD: consume it directly, or convert once.
var count = await _cache.GetCountAsync(key);

Task<int> asTask = _cache.GetCountAsync(key).AsTask();
await Task.WhenAll(asTask, otherTask);
```

| | `Task<T>` | `ValueTask<T>` |
|---|---|---|
| Тип | Класс | Структура |
| Аллокация при синхронном завершении | Да (если не закэшировано) | Нет |
| Await много раз / конкурентно | Да | Нет |
| Сохранение в поле, `WhenAll` | Да | Только после `.AsTask()` |
| Выбор по умолчанию | **Да** | Только для измеренных hot path'ей |

**Частая ошибка.** Менять каждый `Task` на `ValueTask` "ради производительности". Если метод почти всегда завершается асинхронно, `ValueTask` только добавляет размер и правила без какой-либо выгоды. Сначала измеряй.

## 4. SynchronizationContext и ConfigureAwait

### 4.1 Что значит "захват контекста"

**Концепция.** Когда ты делаешь `await` незавершенному task'у, awaiter проверяет `SynchronizationContext.Current`. Если он есть, продолжение **отправляется** в него. Если нет, проверяется `TaskScheduler.Current`; если это не планировщик по умолчанию, продолжение планируется там. В противном случае продолжение выполняется в thread pool'е.

`SynchronizationContext` — это абстракция «где должен выполняться код»:

| Хост | SynchronizationContext | Значение |
|---|---|---|
| WPF / WinForms / MAUI | Да, один UI thread | Продолжения возвращаются в UI thread |
| Legacy ASP.NET (System.Web) | Да, один запрос за раз | Продолжения заново входят в контекст запроса |
| **ASP.NET Core** | **Нет** | Продолжения выполняются в любом thread'е пула |
| Консольное приложение, worker-сервис | Нет | Thread pool |
| Тестовые фреймворки | Зависит от фреймворка (xUnit v2 устанавливает свой собственный) | Проверяй, прежде чем полагаться на него |

### 4.2 ConfigureAwait(false)

**Концепция.** `await task.ConfigureAwait(false)` говорит awaiter'у: не захватывай контекст, продолжай выполнение в thread pool'е.

**Зачем.** Две причины: (1) это позволяет избежать классического deadlock'а, когда кто-то блокируется на твоем коде из контекстного thread'а (раздел 5); (2) это позволяет избежать лишнего прыжка обратно в контекст, что дает небольшой прирост производительности.

**В коде приложения ASP.NET Core** контекста нет, поэтому `ConfigureAwait(false)` на практике ничего не меняет. **В коде библиотек** (NuGet-пакеты, API-клиенты, общая инфраструктура) продолжай его использовать, потому что ты не контролируешь хост. Твою библиотеку может вызвать WPF-утилита или legacy-сервис.

```csharp
// Library code: every await uses ConfigureAwait(false).
public async Task<ProjectDto> GetProjectAsync(Guid id, CancellationToken cancellationToken)
{
    using var response = await _http.GetAsync($"api/projects/{id}", cancellationToken).ConfigureAwait(false);
    response.EnsureSuccessStatusCode();
    return (await response.Content.ReadFromJsonAsync<ProjectDto>(cancellationToken).ConfigureAwait(false))!;
}
```

**Частая ошибка.** Ставить `ConfigureAwait(false)` только на первый `await` и предполагать, что остальная часть метода "вне контекста". Если первый task, которому сделали `await`, уже завершен, приостановки не происходит, и на втором `await` метод все еще находится в исходном контексте.

**Частая ошибка 2.** Верить, что `ConfigureAwait(false)` делает использование `HttpContext` небезопасным в ASP.NET Core. `HttpContext` не привязан к thread'у, поэтому ты можешь использовать его после `ConfigureAwait(false)`. Но он **не thread-safe**: никогда не используй его из двух параллельных task'ов одновременно.

### 4.3 ConfigureAwaitOptions (.NET 8)

В .NET 8 добавили `ConfigureAwait(ConfigureAwaitOptions)` для `Task`. `SuppressThrowing` ждет без выбрасывания исключений (полезно для очистки в режиме best-effort; это не разрешено для `Task<T>`), а `ForceYielding` всегда продолжает выполнение асинхронно, даже если task уже завершен.

### 4.4 В Smartcat

В Smartcat: `smartcat-ai-agents/src/Smartcat.Maf.Workflow/` — это принадлежащая Smartcat копия библиотеки Microsoft agent-framework, и она использует `ConfigureAwait(false)` почти при каждом `await`, как и должен делать код библиотеки. Модули приложения (`src/Module`, `src/API`) используют его в одних файлах и не используют в других. Рекомендация: в коде приложения следуй соглашениям файла, который ты редактируешь; в пакете, который потребляют другие команды (например, в проекте `*.ApiClient`), используй `ConfigureAwait(false)` везде.
## 5. Sync over async: deadlock и starvation

### 5.1 Классический deadlock

**Концепция.** "Sync over async" означает блокировку thread, пока не завершится async-операция:
`task.Result`, `task.Wait()`, `task.GetAwaiter().GetResult()`.

В однопоточном контексте (UI, старый ASP.NET) это приводит к deadlock:

```csharp
// Runs on the UI thread (or in a legacy ASP.NET request).
public string LoadTitle()
{
    return LoadTitleAsync().Result;            // 1. blocks the context thread
}

private async Task<string> LoadTitleAsync()
{
    var json = await _http.GetStringAsync(_url); // 2. continuation is posted to the context...
    return Parse(json);                          // 3. ...which is blocked by step 1. Deadlock.
}
```

```mermaid
sequenceDiagram
    participant UI as Context thread
    participant IO as HTTP I/O
    UI->>UI: LoadTitle() calls LoadTitleAsync()
    UI->>IO: start GetStringAsync, capture context
    UI->>UI: .Result blocks the context thread
    IO-->>UI: response ready, post continuation to context
    Note over UI: context thread is blocked waiting for the task,<br/>task waits for the context thread. Deadlock.
```

`ConfigureAwait(false)` внутри `LoadTitleAsync` разрывает этот цикл, но **каждый** await во всей цепочке вызовов, включая сторонний код, должен его использовать. Настоящее решение — "async all the way": сделай `LoadTitle` тоже async.

### 5.2 ASP.NET Core: нет deadlock, но есть starvation

В ASP.NET Core нет `SynchronizationContext`, поэтому приведенный выше код там не вызывает deadlock. Но он все равно вреден. Каждый заблокированный запрос удерживает pool thread **и** требует второй pool thread для выполнения continuation. Под нагрузкой:

1. Все pool thread заблокированы в `.Result`.
2. Continuation, которые могли бы их разблокировать, ждут в очереди pool.
3. Pool добавляет thread медленно (он внедряет новые thread постепенно после исчерпания минимума, а не все сразу), поэтому очередь растет.
4. Latency резко возрастает, health check падают по timeout, pod перезапускается, и следующий pod повторяет то же самое.

Это и есть **thread-pool starvation**. Диагностику смотри в разделе 16.

### 5.3 Сравнение трех способов блокировки

| Call | Блокирует? | Тип получаемого Exception |
|---|---|---|
| `task.Wait()` | Да | `AggregateException`, оборачивающий настоящий |
| `task.Result` | Да | `AggregateException`, оборачивающий настоящий |
| `task.GetAwaiter().GetResult()` | Да | Оригинальный exception |

`GetAwaiter().GetResult()` не "безопаснее" от deadlock. Он лишь выдает более читаемый exception.

**Когда блокировки сложно избежать.** Синхронный интерфейс, который ты не можешь изменить (некоторые legacy framework callback, `IDisposable.Dispose`, пара configuration hook). Варианты по приоритету:

1. Сделай вызывающий код async (`async Task Main`, `IAsyncDisposable`, `IHostedService.StartAsync`).
2. Используй sync API зависимости, если он у нее реально есть (например, sync методы драйвера Mongo).
3. Блокируй через `GetAwaiter().GetResult()`, в одном месте, с комментарием о причине, на не самом горячем пути.

**Частая ошибка: async over sync.** Обратный антипаттерн: библиотечный метод
`Task<T> ReadAsync() => Task.Run(() => Read())`. Он выглядит как async, но использует pool thread для блокировки на sync I/O. Выставь наружу sync метод и позволь вызывающему коду решать самому.

## 6. `async void`, fire-and-forget и потерянные exception

### 6.1 async void

**Концепция.** Метод `async void` не возвращает ничего awaitable. Вызывающий код не может его подождать, не может поймать его exception и не может узнать, когда он завершится. Exception в нем пробрасывается заново в `SynchronizationContext`, который был текущим на момент старта; если контекста нет (ASP.NET Core, worker-ы), он выбрасывается в thread pool и **крашит процесс**.

`async void` существует только для event handler-ов (`button.Click += async (s, e) => ...`).

**Скрытый async void.** Лямбда async, переданная в параметр типа `Action` или `Action<T>`, является `async void`:

```csharp
// BAD: each lambda is async void. ForEach returns before the work is done; an exception kills the process.
projects.ForEach(async project => await _indexer.IndexAsync(project, cancellationToken));

// BAD for the same reason: Parallel.ForEach takes Action<T>, not Func<T, Task>.
Parallel.ForEach(projects, async project => await _indexer.IndexAsync(project, cancellationToken));

// GOOD
foreach (var project in projects)
    await _indexer.IndexAsync(project, cancellationToken);

// GOOD (bounded parallel)
await Parallel.ForEachAsync(projects, cancellationToken,
    async (project, ct) => await _indexer.IndexAsync(project, ct));
```

Другие частые места: callback-и `System.Threading.Timer`, `List<T>.ForEach`, кастомные event API, которые принимают `Action`.

### 6.2 Fire-and-forget

**Концепция.** "Fire-and-forget" означает запуск task без его ожидания (await):

```csharp
// BAD in a controller
[HttpPost("{id}/reindex")]
public IActionResult Reindex(Guid id)
{
    _ = _indexer.ReindexAsync(id);   // the request returns at once
    return Accepted();
}
```

Что идет не так:

1. **Exception теряются.** Никто не делает await для task. Его exception становится "unobserved". Начиная с .NET 4.5, unobserved exception не крашит процесс; он вызывает `TaskScheduler.UnobservedTaskException`, когда task собирается garbage collector-ом, что происходит поздно и обычно не логируется.
2. **Умирает DI scope.** Request scope диспозится при отправке ответа. Если `ReindexAsync` использует scoped-сервис (репозиторий, unit of work вроде `DbContext`), он упадет с `ObjectDisposedException` в случайный момент.
3. **Работа теряется при рестарте.** Deploy или вытеснение pod-а убивает in-memory task. Никаких retry.
4. **Никакого cancellation, никакого backpressure.** Тысяча запросов запускает тысячу background task.

**Правильные варианты**, от самого легкого к самому надежному:

| Потребность | Используй |
|---|---|
| Вызывающий код может подождать | Просто делай `await` |
| In-process background работа, потеря при рестарте допустима | `Channel<T>` + `BackgroundService` (глава 04), создавай новый DI scope на каждый элемент |
| Работа должна переживать рестарты и делать retry | Сохраненный (persisted) task (В Smartcat: фреймворк task processing, глава 08) |
| Работа — это реакция на изменение состояния | Доменное событие через outbox (глава 07) |

Если тебе действительно необходимо сделать fire-and-forget (например, best-effort метрика), прикрепи continuation, который залогирует ошибку (`task.ContinueWith(..., TaskContinuationOptions.OnlyOnFaulted)`), чтобы exception был хотя бы виден.

**В Smartcat.** Важная background-работа — это persisted task (Ordinary, Singleton или Sticky task в `Smartcat.TaskProcessing`), а не `Task.Run` из контроллера. Такой task захватывается только одним pod-ом одновременно, перезапускается (retry) с лимитом на повторный захват и переживает deploy. Смотри главу 08 (Background task processing).
## 7. Исключения в асинхронном коде

### 7.1 Что выбрасывает await

**Концепция.** Упавший `Task` хранит `AggregateException` в `task.Exception`, потому что у задачи может быть несколько ошибок (например, после `Task.WhenAll`). `await` распаковывает его и выбрасывает **первое** внутреннее исключение, сохраняя его оригинальный stack trace (через `ExceptionDispatchInfo`).

Поэтому `catch` после `await Task.WhenAll(a, b)` видит только первую ошибку, даже если упали обе задачи.

### 7.2 Как получить все исключения из Task.WhenAll

```csharp
var all = Task.WhenAll(LoadUsersAsync(), LoadProjectsAsync());
try
{
    await all;
}
catch
{
    // all.Exception is an AggregateException with every failure.
    foreach (var inner in all.Exception!.InnerExceptions)
        _logger.LogError(inner, "Load step failed.");
    throw;
}
```

**Важно.** Когда одна задача в `WhenAll` падает, остальные **продолжают выполняться**. `WhenAll` завершается только тогда, когда завершатся все задачи. Если ты хочешь, чтобы остальные остановились, передай им общий `CancellationTokenSource` и вызови cancel при первой ошибке.

### 7.3 Canceled — это не failed

Задача, которая завершается с `OperationCanceledException`, находится в состоянии `Canceled`, а не `Faulted`. `await` выбрасывает `OperationCanceledException` (часто его подтип `TaskCanceledException`). Всегда перехватывай базовый тип `OperationCanceledException` и не логируй его как ошибку, если вызывающий код сам запросил отмену (раздел 8).

### 7.4 Фильтры исключений

Конструкция `catch ... when (...)` не разматывает стек, если фильтр возвращает false, и сохраняет код читаемым:

```csharp
catch (MongoWriteException exception) when (exception.WriteError.Category == ServerErrorCategory.DuplicateKey)
{
    throw new GlossaryNameTakenException(name);
}
```

**Частая ошибка.** Использовать `catch (Exception) { return false; }` вокруг вызова с `await`. Это скрывает отмену (запрос продолжается после того, как клиент отключился) и превращает баги в тихие неправильные результаты. В Smartcat правило ревью D8 помечает исключения, используемые как индикатор успеха.

## 8. Отмена (Cancellation)

### 8.1 Кооперативная модель

**Концепция.** Отмена в .NET работает по кооперативной модели. `CancellationTokenSource` (CTS) владеет правом на отмену. `CancellationToken` — это read-only представление, которое ты передаешь дальше. Код, который получает токен, должен его проверять (или передавать в API, которые его проверяют). Никто не может принудительно остановить выполняющийся метод.

```csharp
public async Task<int> ExportAsync(IReadOnlyList<Segment> segments, Stream output, CancellationToken cancellationToken)
{
    var written = 0;
    foreach (var segment in segments)
    {
        cancellationToken.ThrowIfCancellationRequested();     // CPU loop: check explicitly
        await WriteSegmentAsync(segment, output, cancellationToken); // I/O: pass it down
        written++;
    }
    return written;
}
```

**Базовые правила**

- Каждый async метод, который выполняет I/O, принимает `CancellationToken cancellationToken` в качестве **последнего** параметра. Публичные API часто задают ему значение `= default`.
- Передавай токен в **каждый** вызов, который его принимает. Токен, который принят, но не передан дальше — это баг.
- В ASP.NET Core добавляй параметр `CancellationToken` в action. Фреймворк привязывает его к `HttpContext.RequestAborted`, который срабатывает, когда клиент отключается.

### 8.2 Связанные токены и timeout

```csharp
public async Task<Page> FetchPageAsync(Uri uri, CancellationToken cancellationToken)
{
    // Cancels when EITHER the caller cancels OR 10 seconds pass.
    using var timeout = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
    timeout.CancelAfter(_fetchTimeout);

    try
    {
        return await _client.GetPageAsync(uri, timeout.Token);
    }
    catch (OperationCanceledException) when (!cancellationToken.IsCancellationRequested)
    {
        // The caller did not cancel, so it was our timeout.
        throw new TimeoutException($"Fetching {uri} took longer than {_fetchTimeout}.");
    }
}
```

**Зачем здесь using.** Связанный CTS регистрирует callback на родительском токене. Если ты не вызовешь dispose, эта регистрация будет жить так же долго, как и родительский токен, что для долгоживущих токенов означает утечку памяти. CTS с `CancelAfter` также удерживает таймер.

### 8.3 Как отличить, кто отменил операцию

Фильтр `when (!cancellationToken.IsCancellationRequested)` — это стандартный способ отличить timeout от отмены вызывающим кодом. Реальный пример из Project Tasks Service (`project-tasks-service/src/ProjectTasks.Module/Services/VolumeScopeManager.cs`):

```csharp
// a lock timeout must not fail the merge: Smartcat has already saved the merged document and cannot replay this call
private async Task<IAsyncDisposable> tryAcquireForProjectTask(ProjectTask projectTask, CancellationToken ct)
{
    try
    {
        return await _lockService.AcquireForProjectTask(projectTask, ct);
    }
    catch (OperationCanceledException) when (!ct.IsCancellationRequested)
    {
        return null;   // the lock wait timed out; the caller was not cancelled
    }
}
```

Если отменил вызывающий код, исключение пробрасывается дальше. Если же просто истекло время ожидания lock, метод возвращает `null`, и вызывающий код идет по другому пути.

В Smartcat правило ревью A7 задает тот же вопрос на уровень выше: логика компенсации в фоновых запусках должна отличать **user cancel** от **инфраструктурного сбоя** (потерянный воркер, выключение пода), например, с помощью разных типов исключений или `CancellationReason` в записи о запуске. Один общий обработчик `OnCancellation` для обоих случаев — это MAJOR замечание.

### 8.4 Какой токен передавать: не всегда от вызывающего кода

Иногда отмена со стороны одного вызывающего кода не должна отменять общую работу. Реальный пример из `smartcat-ai-agents/src/Module.UsageLimits/Packages/SubscriptionPackageResolver.cs` (в сокращении):

```csharp
private readonly ConcurrentDictionary<string, Lazy<Task<SubscriptionLookup>>> _pendingLookups = new();

private async Task<SubscriptionLookup> getSubscriptionAsync(string cacheKey, Guid workspaceId, CancellationToken cancellationToken)
{
    if (cache.TryGetValue(cacheKey, out SubscriptionLookup? cached) && cached is not null)
        return cached;

    var pending = _pendingLookups.GetOrAdd(
        cacheKey,
        _ => new Lazy<Task<SubscriptionLookup>>(
            () => readAndCacheSubscriptionAsync(cacheKey, workspaceId),   // uses CancellationToken.None inside
            LazyThreadSafetyMode.ExecutionAndPublication));

    return await pending.Value.WaitAsync(cancellationToken);           // each waiter can stop waiting alone
}
```

Несколько конкурентных запросов делят одно чтение ("single-flight"). Общее чтение выполняется с `CancellationToken.None`, поэтому прерванный запрос не роняет чтение для остальных. Каждый вызывающий код использует `WaitAsync(cancellationToken)`, чтобы перестать **ждать** при своей отмене.

### 8.5 Частые ошибки

- Принять токен и не передать его в вызов Mongo или HTTP.
- Использовать `catch (Exception)`, который также перехватывает `OperationCanceledException`, и логировать его как ошибку или делать retry.
- Возвращать HTTP 500, когда клиент отключился. Клиента уже нет; пиши лог на уровне Debug/Information.
- Передавать токен запроса в работу, которая должна завершиться после ответа (запись в outbox после commit, освобождение lock). Используй там `CancellationToken.None` намеренно, оставляя комментарий.
- `CancellationTokenSource.Cancel()` выполняет зарегистрированные callback-и **синхронно** на вызывающем потоке (thread). Медленный или падающий callback влияет на код, который вызывает `Cancel()`.
## 9. Таймауты и тестируемое время

### 9.1 WaitAsync

**Концепция.** `Task.WaitAsync(TimeSpan timeout)` / `WaitAsync(CancellationToken)` (начиная с .NET 6) возвращает task, который завершается, когда завершается исходная операция **или** когда срабатывает таймаут/отмена, в зависимости от того, что произойдет раньше.

**Важно.** `WaitAsync` **не отменяет исходную операцию**. Он только прекращает её ожидание. Исходный task продолжает работать и всё ещё может писать в базу. Если операция поддерживает токен, отменяй её через него, а `WaitAsync` используй только для операций, которые отменить нельзя.

### 9.2 TimeProvider

В .NET 8 добавили `TimeProvider`, абстракцию над часами и таймерами. Многие API его принимают:

```csharp
await task.WaitAsync(timeout, _timeProvider, cancellationToken);
await Task.Delay(retryDelay, _timeProvider, cancellationToken);
using var cts = new CancellationTokenSource(timeout, _timeProvider);
var now = _timeProvider.GetUtcNow();
```

В проде ты регистрируешь `TimeProvider.System`. В тестах используешь `FakeTimeProvider` из пакета `Microsoft.Extensions.TimeProvider.Testing` и переводишь время вперед вручную:

```csharp
[Test]
public async Task Should_throw_timeout_when_probe_is_slower_than_limit()
{
    // Arrange
    var time = new FakeTimeProvider();
    var neverCompletes = new TaskCompletionSource<Verdict>(TaskCreationOptions.RunContinuationsAsynchronously);
    var probe = A.Fake<IProbe>();
    A.CallTo(() => probe.RunAsync(A<CancellationToken>._)).Returns(neverCompletes.Task);
    var sut = new ProbeRunner(probe, time, timeout: TimeSpan.FromSeconds(30));

    // Act
    Func<Task> act = async () =>
    {
        var run = sut.RunAsync(CancellationToken.None);
        time.Advance(TimeSpan.FromSeconds(31));
        await run;
    };

    // Assert
    Assert.ThrowsAsync<TimeoutException>(() => act());
}
```

Такой тест выполняется миллисекунды и никогда не бывает flaky, потому что реальное время не идет.

**В Smartcat.** Правило ревью T8 ругается на `DateTime.UtcNow` или `Guid.NewGuid()` внутри не-тестового класса без инжектированных часов, а также на проверки, связанные со временем, без замороженных часов. `TimeProvider` широко инжектируется в новых сервисах. Тесты в monolith часто используют перегрузку `WaitAsync(timeout, TimeProvider, ct)` с фейковыми часами. Реальный пример `smartcat-ai-agents/src/ToolDiscoveryEvals/Datasets/LangfuseDatasetClient.cs` ждет между retry с помощью `Task.Delay(_retryDelays[attempt], _timeProvider, cancellationToken)`.

**Частая ошибка.** Тест, который использует `Task.Delay(100)`, чтобы «дать фоновой работе завершиться». Он медленный и flaky на загруженном CI-агенте. Используй фейковые часы или `TaskCompletionSource`, в который фейк посылает сигнал.

## 10. Комбинирование task: WhenAll, WhenAny, WhenEach

### 10.1 Task.WhenAll

Сначала запускай независимые операции, а затем делай await для них вместе. Общее время — это время самой медленной операции, а не их сумма.

```csharp
// BAD: sequential, total = users + projects + quotas
var users = await _users.GetAsync(workspaceId, ct);
var projects = await _projects.GetAsync(workspaceId, ct);
var quotas = await _quotas.GetAsync(workspaceId, ct);

// GOOD: concurrent, total = max(...)
var usersTask = _users.GetAsync(workspaceId, ct);
var projectsTask = _projects.GetAsync(workspaceId, ct);
var quotasTask = _quotas.GetAsync(workspaceId, ct);
await Task.WhenAll(usersTask, projectsTask, quotasTask);
var (users, projects, quotas) = (usersTask.Result, projectsTask.Result, quotasTask.Result); // safe: completed
```

**Осторожно.** Конкурентные вызовы на одном объекте, который не является thread-safe (один `HttpContext`, одна Mongo-сессия `IClientSessionHandle`, один не-thread-safe репозиторий) — это баг. Каждой конкурентной ветке нужен свой собственный инстанс или thread-safe реализация.

**В Smartcat.** Правило ревью A20 (N+1 чтений на hot path) ругается на `foreach (var x in xs) await repo.GetAsync(x.Id)`, а также на `xs.Select(async x => await GetAsync(x.Id))`. Исправлением обычно служит не `WhenAll`, а **один** запрос: собираешь id, вызываешь `FindByIdsAsync(ids)` и джоинишь результаты в памяти. `WhenAll` поверх 500 одиночных чтений — это всё равно 500 round trip'ов.

### 10.2 Task.WhenAny

Возвращает **первый** завершившийся task (успешно, с ошибкой или отмененный). Сам по себе он никогда не бросает исключений.

```csharp
using var cts = CancellationTokenSource.CreateLinkedTokenSource(ct);
var primary = _primary.GetAsync(key, cts.Token);
var mirror = _mirror.GetAsync(key, cts.Token);

var winner = await Task.WhenAny(primary, mirror);
cts.Cancel();                    // stop the loser
return await winner;             // await the winner to get its result or exception
```

**Частые ошибки:** не сделать await возвращенного task'а (исключения теряются); не отменить проигравших (они продолжают работать и потреблять ресурсы); использование `WhenAny(work, Task.Delay(timeout))` без отмены таймера задержки. Для простых таймаутов предпочитай `WaitAsync` или CTS с таймаутом.

### 10.3 Task.WhenEach (.NET 9)

Обрабатывает task'и **в порядке завершения** как `IAsyncEnumerable<Task<T>>`. Это заменяет старый паттерн «цикл с `WhenAny` и `Remove`», который работал за O(n²).

```csharp
var downloads = files.Select(file => _storage.DownloadAsync(file, ct)).ToList();

await foreach (var finished in Task.WhenEach(downloads))
{
    var content = await finished;     // completed; await to get result or throw
    await _indexer.IndexAsync(content, ct);
}
```

| API | Completes when | Throws on await | Use for |
|---|---|---|---|
| `WhenAll` | Завершаются все | Первое исключение (все лежат в `.Exception`) | Независимая работа, нужны все результаты |
| `WhenAny` | Завершается первый | Никогда (возвращает task) | Победит первый, hedging, ручной таймаут |
| `WhenEach` (.NET 9) | Отдает каждый в порядке завершения | На каждый элемент, когда делаешь await для него | Обработка результатов по мере поступления |
## 11. Throttling: SemaphoreSlim и Parallel.ForEachAsync

**Концепция.** Асинхронность позволяет легко запустить 10 000 операций разом. Твоя база данных, downstream сервис и пул сокетов к такому не готовы. Throttling ограничивает, сколько из них выполняется одновременно.

### 11.1 SemaphoreSlim как throttle

```csharp
private readonly SemaphoreSlim _throttle = new(initialCount: 8, maxCount: 8);

public async Task TranslateAllAsync(IEnumerable<Document> documents, CancellationToken ct)
{
    var tasks = documents.Select(async document =>
    {
        await _throttle.WaitAsync(ct);
        try
        {
            await _translator.TranslateAsync(document, ct);
        }
        finally
        {
            _throttle.Release();      // always in finally, or a failure leaks a slot forever
        }
    });

    await Task.WhenAll(tasks);
}
```

Это всё ещё создаёт по одному объекту task на каждый документ. Для больших объемов входных данных отдавай предпочтение `Parallel.ForEachAsync`.

### 11.2 Parallel.ForEachAsync (.NET 6)

```csharp
var options = new ParallelOptions { MaxDegreeOfParallelism = 8, CancellationToken = ct };
await Parallel.ForEachAsync(documents, options, async (document, token) =>
{
    await _translator.TranslateAsync(document, token);
});
```

Он забирает элементы из источника лениво, выполняет не более N тел одновременно, прекращает брать новые элементы после первого исключения и прокидывает token, который отменяется при ошибке. По умолчанию `MaxDegreeOfParallelism` равен `Environment.ProcessorCount`, то есть количеству процессоров; для I/O-задач задавай его явно, исходя из того, какую нагрузку может выдержать downstream система.

**В Smartcat.** Реальный пример в Project Tasks Service
(`project-tasks-service/src/ProjectTasks.Module/TaskProcessing/VendorAssignments/VendorAssignmentFixTaskProcessor.cs`):

```csharp
var logEntries = new ConcurrentBag<VendorAssignmentFixLogEntry>();

var parallelOptions = new ParallelOptions { MaxDegreeOfParallelism = _maxParallelRequestsToSmartcat };
await Parallel.ForEachAsync(taskScopes, parallelOptions, applyAssignment);
```

Две детали, которые стоит перенять: лимит — это именованное, конфигурируемое значение (а не магическое число, правила D1 и A38), а результаты из параллельных выполнений складываются в `ConcurrentBag`, а не в `List<T>`. Обычный `List<T>.Add` из параллельных тел повредит список (глава 04).

**Частая ошибка.** `Parallel.ForEach` (синхронный) с асинхронной лямбдой. Код компилируется, потому что лямбда становится `async void`, и он возвращает управление до того, как завершится хоть какая-то работа (раздел 6.1).

## 12. Асинхронные стримы: IAsyncEnumerable и `await foreach`

### 12.1 Генерация и потребление

**Концепция.** `IAsyncEnumerable<T>` — это последовательность, элементы которой поступают асинхронно. Итератор `async` объединяет `await` и `yield return`. Consumer использует `await foreach`.

```csharp
public async IAsyncEnumerable<Segment> ReadSegmentsAsync(
    Guid documentId,
    [EnumeratorCancellation] CancellationToken cancellationToken = default)
{
    using var cursor = await _segments.FindAsync(s => s.DocumentId == documentId, cancellationToken: cancellationToken);
    while (await cursor.MoveNextAsync(cancellationToken))
    {
        foreach (var segment in cursor.Current)
            yield return segment;
    }
}

await foreach (var segment in ReadSegmentsAsync(documentId, ct))
    await _writer.WriteAsync(segment, ct);
```

Потребление памяти остаётся ровным: элементы обрабатываются по мере их поступления, а не собираются заранее в коллекцию.

### 12.2 `[EnumeratorCancellation]`

Consumer может передать token двумя способами: как аргумент или с помощью `.WithCancellation(token)` для enumerable, полученного откуда-то ещё. `WithCancellation` передаёт token в `GetAsyncEnumerator(token)`. Компилятор прокидывает этот token в итератор **только** в тот параметр, который помечен атрибутом `[EnumeratorCancellation]`. Без этого атрибута token из `WithCancellation` молча игнорируется (компилятор выдаёт предупреждение CS8425).

```csharp
IAsyncEnumerable<Segment> segments = _source.ReadSegmentsAsync(documentId);
await foreach (var segment in segments.WithCancellation(ct).ConfigureAwait(false))
{
    // ...
}
```

**В Smartcat.** Агенты в `smartcat-ai-agents` стримят свои ответы как `IAsyncEnumerable<AgentResponseUpdate>`, и `[EnumeratorCancellation]` встречается в десятках файлов. Например, `smartcat-ai-agents/src/Module/Narration/NarrationAgent.cs` объединяет внутренний стрим агента с обновлениями narration через bounded channel внутри асинхронного итератора. Channels рассматриваются в главе 04.

### 12.3 Стриминг и частые ошибки

Метод контроллера может возвращать `IAsyncEnumerable<T>`; `System.Text.Json` записывает JSON-массив по мере поступления элементов. Частые ошибки: вызов `ToListAsync()` на большом стриме (преимущество стриминга теряется) и забывание о том, что тело итератора запускается только при первом `MoveNextAsync`, поэтому валидация внутри него срабатывает с опозданием. Досрочный выход из `await foreach` безопасен: компилятор вызывает `DisposeAsync`, который выполняет блоки `finally` итератора и диспоузит курсор.

## 13. TaskCompletionSource

**Концепция.** `TaskCompletionSource<T>` (TCS) создаёт task, который **ты** завершаешь вручную. Он служит мостом между API на основе callback'ов или событий и `await`.

```csharp
public Task<Message> WaitForReplyAsync(string correlationId, CancellationToken cancellationToken)
{
    var tcs = new TaskCompletionSource<Message>(TaskCreationOptions.RunContinuationsAsynchronously);
    _pending[correlationId] = tcs;

    var registration = cancellationToken.Register(() => tcs.TrySetCanceled(cancellationToken));
    tcs.Task.ContinueWith(_ => registration.Dispose(), TaskScheduler.Default);

    return tcs.Task;
}

private void OnReply(Message message)
{
    if (_pending.TryRemove(message.CorrelationId, out var tcs))
        tcs.TrySetResult(message);
}
```

### Почему `RunContinuationsAsynchronously`

По умолчанию `SetResult` выполняет ожидающие continuations **inline**, на том же thread, который вызывает `SetResult`. В примере выше это thread consumer'а сообщений. Continuation может выполнять много работы, захватывать lock, который уже удерживается consumer'ом (deadlock), или снова вызывать consumer'а (re-entrancy). `RunContinuationsAsynchronously` отправляет continuations в очередь thread pool, поэтому `SetResult` возвращает управление немедленно.

**Рекомендация.** Всегда создавай TCS с `TaskCreationOptions.RunContinuationsAsynchronously`, если только у тебя нет подтверждённых замерами причин не делать этого.

**Другие правила:**

- Используй `TrySetResult` / `TrySetException` / `TrySetCanceled`, когда TCS может быть завершён более чем одним путём (ответ, timeout, отмена). `SetResult` бросает исключение, если task уже завершён.
- Убедись, что каждый TCS завершается при любом варианте развития событий. TCS, который никогда не завершается, — это `await`, который никогда не вернёт управление, и утечка памяти.
- Недженериковый `TaskCompletionSource` (.NET 5+) существует для задач без результата.
## 14. Асинхронность и время жизни объектов: конструкторы, Dispose, IAsyncDisposable

### 14.1 Никаких async конструкторов

Конструктор не может быть `async`. Вызывать в нём `.Result` тоже нельзя. Варианты:

```csharp
// Option 1: static factory
public sealed class TermIndex
{
    private readonly FrozenDictionary<string, Term> _terms;
    private TermIndex(FrozenDictionary<string, Term> terms) => _terms = terms;

    public static async Task<TermIndex> LoadAsync(ITermSource source, CancellationToken ct)
    {
        var terms = await source.ReadAllAsync(ct);
        return new TermIndex(terms.ToFrozenDictionary(t => t.Text, StringComparer.OrdinalIgnoreCase));
    }
}
```

- **Вариант 2: ленивая инициализация** при первом использовании, под защитой `SemaphoreSlim` или `Lazy<Task<T>>` (в главе 04 показаны оба способа на реальном примере из Smartcat).
- **Вариант 3: инициализация при старте** в `IHostedService.StartAsync` (или на шаге прогрева Module), при этом сам конструктор остаётся лёгким. Конструкторы DI должны работать быстро и не делать I/O.

### 14.2 IAsyncDisposable

```csharp
public sealed class ExportSession : IAsyncDisposable
{
    private readonly Stream _output;
    public ExportSession(Stream output) => _output = output;

    public async ValueTask DisposeAsync()
    {
        await _output.FlushAsync();
        await _output.DisposeAsync();
    }
}

await using var session = new ExportSession(stream);
```

**DI и асинхронное освобождение ресурсов.** DI-контейнер вызывает `DisposeAsync` у scoped- и singleton-сервисов, когда scope или host очищаются через `DisposeAsync` (в ASP.NET Core scope запроса очищается именно так). Если сервис реализует **только** `IAsyncDisposable`, а его scope очищается **синхронно** (`using var scope = factory.CreateScope();`), контейнер бросит `InvalidOperationException`. В фоновом коде используй `await using var scope = scopeFactory.CreateAsyncScope();`.

**В Smartcat.** Распределённые lock освобождаются через `IAsyncDisposable`. Реальный пример из `VendorAssignmentFixTaskProcessor.cs`:

```csharp
await using var _ = await _lockService.AcquireForProjectTask(projectTask, Token);
```

Этот lock будет освобождён при любом выходе из метода, включая исключения. В главе 04 этот lock разбирается подробнее.

**Частая ошибка.** `public void Dispose() => FlushAsync().GetAwaiter().GetResult();` — sync over async внутри `Dispose`. Вместо этого реализуй `IAsyncDisposable`, а `Dispose` оставь для синхронного пути.

## 15. Task.Run в ASP.NET Core

**Концепция.** `Task.Run` ставит делегат в очередь thread pool. В обработчике запроса текущий thread уже взят из пула. Перенос работы в другой thread из пула и ожидание результата не дают никаких преимуществ, а только добавляют context switch.

| Ситуация | Использовать Task.Run? |
|---|---|
| "Сделать этот синхронный I/O вызов асинхронным" | **Нет.** Используй настоящее async API |
| Запустить фоновую задачу из контроллера | **Нет.** Смотри раздел 6.2 |
| Тяжёлая для CPU работа внутри запроса | Редко. Она всё равно займёт thread из пула; лучше рассмотри фоновую очередь |
| UI-приложение: оставить UI thread свободным во время вычислений | Да, это классический случай использования |
| Запустить несколько CPU-bound вычислений параллельно в воркере | Да, или `Parallel.For` (глава 04) |
| Долгий блокирующий цикл, который работает всё время жизни процесса | `new Thread` или `TaskCreationOptions.LongRunning` |

**Ловушка: LongRunning с async делегатами.** `Task.Factory.StartNew(async () => ..., LongRunning)` создаёт выделенный thread, но этот thread завершается на первом же `await`. Остальное выполняется в пуле. `StartNew` с async лямбдой также возвращает `Task<Task>`; тебе придётся вызвать `.Unwrap()`. Отдавай предпочтение `Task.Run`, который делает unwrap автоматически, или `BackgroundService`.

## 16. Thread-pool starvation: симптомы и диагностика

### 16.1 Симптомы

- Latency резко растёт, при этом потребление CPU остаётся **низким**.
- Health и readiness пробы падают по timeout; Kubernetes рестартует поды; проблема перекидывается на следующий под.
- Consumer lag в Kafka растёт; таймеры срабатывают с опозданием.
- Количество thread в процессе медленно и верно растёт (пул добавляет thread постепенно).
- Длина очереди thread pool держится выше нуля.

### 16.2 Инструменты

```bash
# Live counters: look at thread count, queue length, completed work items per second.
dotnet-counters monitor --process-id <pid> --counters System.Runtime
# .NET 9+ also publishes the System.Runtime meter with names such as dotnet.thread_pool.queue.length.

# Stack of every managed thread right now: many threads in Task.Wait / .Result = sync over async.
dotnet-stack report --process-id <pid>

# A dump for offline analysis.
dotnet-dump collect --process-id <pid>
dotnet-dump analyze <dump-file>
> clrstack -all        # all thread stacks
> dumpasync            # pending async state machines and what they wait for
> threadpool           # pool state: workers, queue

# A trace for a time window (CPU samples, contention, waits).
dotnet-trace collect --process-id <pid>
```

В Kubernetes ты запускаешь эти инструменты внутри пода (или в debug sidecar) и забираешь файлы наружу.

### 16.3 Что ты ищешь

В `dotnet-stack` или `clrstack -all` starvation выглядит как десятки thread с одинаковыми верхними фреймами: `Monitor.Wait` / `ManualResetEventSlim.Wait` / `Task.InternalWaitCore`, которые вызываются из `.Result` или `GetAwaiter().GetResult()` в твоём коде. Найди фрейм со своим кодом, и ты найдёшь причину.

### 16.4 Исправление

1. Убери блокирующий вызов (async all the way).
2. Если синхронную зависимость убрать нельзя, вынеси её из hot path или ограничь количество запросов, которые могут вызывать её одновременно.
3. `ThreadPool.SetMinThreads` заставляет пул запускать больше thread без задержки. Это **временное** смягчение, которое прячет причину, а не исправляет её.

**Взгляд интервьюера.** «CPU 10%, latency 30 секунд, что будешь проверять?» — это отличный открытый вопрос. Senior в ответе упомянет starvation и `dotnet-counters`. Staff дополнительно объяснит, почему пул растёт медленно, как доказать причину с помощью дампа и почему увеличение минимального числа thread — это не решение.
## 17. Асинхронность на границах: состояние и контекст

### 17.1 Изменяемые объекты через `await` (правило Smartcat D6)

**Концепция.** После `await` твой метод может продолжить работу в другом thread, и в это время мог выполниться другой код. Если объект, который ты держишь, общий и изменяемый, кто-то мог его поменять.

```csharp
// BAD: общий изменяемый объект request модифицируется после await, пока другие ветки его читают.
public async Task EnrichAsync(RunRequest request, CancellationToken ct)
{
    var glossaryTask = AttachGlossaryAsync(request, ct);   // читает request.Options
    request.Options.Language = await DetectLanguageAsync(request.Text, ct);   // пишет в него в то же самое время
    await glossaryTask;
}

// GOOD: неизменяемый record, новое значение на каждом шаге.
public sealed record RunRequest(string Text, RunOptions Options)
{
    public RunRequest WithLanguage(string language) => this with { Options = Options with { Language = language } };
}
```

В Smartcat правило ревью D6 имеет уровень MAJOR: классы с публичными сеттерами переиспользуются после `await`, а списки или словари мутируются в асинхронных методах в разделяемом состоянии. Лечится это через `sealed record` с методами `With*` или передачей значений (а не общих ссылок) через каждый `await`.

### 17.2 HttpContext не переносится в background (правило Smartcat A9)

`HttpContext` живет только пока жив запрос. При фоновой работе (background) `IHttpContextAccessor.HttpContext` равен `null`. Заманчивый "фикс" — скопировать состояние запроса в record фоновой задачи:

```csharp
// BAD: снапшот состояния запроса в сохраненный фоновый run.
var run = new AgentRun
{
    RunId = Guid.NewGuid(),
    IsAiPdfProcessingEnabled = (bool)HttpContext.Items["IsAiPdfProcessingEnabled"]!,
    UserCulture = CultureInfo.CurrentUICulture.Name,
};

// GOOD: сохраняем только идентификаторы; резолвим флаги заново там, где они используются.
var run = new AgentRun { RunId = Guid.NewGuid(), AccountId = user.AccountId, WorkspaceId = user.WorkspaceId };

// Позже, в воркере:
var enabled = await _features.IsEnabledAsync(run.AccountId, FeatureKeys.AiPdfProcessing, ct);
```

Почему: снапшот замораживает флаг на момент запроса. Если флаг выключат из-за инцидента, запуски, которые уже стоят в очереди, все равно увидят его включенным. Кроме того, это размазывает логику принятия решения по разным местам. Правило ревью A9 (MAJOR) и его security-близнец S4 (фича-флаг сохраненный в BSON) как раз на это ругаются.

### 17.3 ExecutionContext и AsyncLocal

`await` прокидывает `ExecutionContext`, поэтому `AsyncLocal<T>`, трейсинг `Activity` и культура следуют за логическим потоком выполнения через thread-ы. Почему изменяемый `AsyncLocal` опасен (правило S5), описано в главе 04.

## 18. Нейминг и сигнатуры

- **Суффикс `Async`** для методов, которые возвращают `Task`, `Task<T>`, `ValueTask`, `ValueTask<T>`. Не добавляй его к методам, которые не возвращают то, что можно заэвейтить. Методы, возвращающие `IAsyncEnumerable<T>`, обычно тоже получают этот суффикс (`ReadSegmentsAsync`).
- **`CancellationToken cancellationToken` последним параметром.** Использовать опциональный параметр (`= default`) в публичных API — обычное дело.
- **Возвращай `Task`, а не `void`,** из каждого асинхронного метода, который не является обработчиком событий.
- **Не предлагай одновременно синхронную и асинхронную версии** одного и того же метода, если только обе не нужны по-настоящему.

В Smartcat правило D15 (NIT) ругается на возвращающие `Task` методы без суффикса `Async` и на методы с суффиксом `Async`, которые не возвращают `Task`; исключение составляют методы интерфейсов из внешних библиотек. Некоторые старые API внутренних фреймворков появились до этого правила, например `ToSleep`, `ToComplete` и `Capture` во фреймворке TaskProcessing, или `AcquireForProjectTask` в PTS. Следуй D15 в новом коде; не переименовывай старые API в рамках не связанного с этим MR.

## В Smartcat

| Правило | Уровень | Что отлавливает | Раздел |
|---|---|---|---|
| D6 | MAJOR | Изменяемые объекты, расшаренные через `await` | 17.1 |
| D8 | MAJOR | Исключение как индикатор успеха (часто скрывает отмену) | 7.4 |
| D15 | NIT | Пропущенный или ошибочный суффикс `Async` | 18 |
| A7 | MAJOR | Один обработчик для отмены пользователем и падения инфраструктуры | 8.3 |
| A9 | MAJOR | Состояние HttpContext, сохраненное в background запуски | 17.2 |
| A20 | MAJOR | N+1 awaited-чтений в цикле | 10.1 |
| A38 | MINOR | Timeout-ы и длительность lease как магические числа | 11.2 |
| T3 | MAJOR | `SemaphoreSlim` / `lock` без concurrency-теста | глава 04 |
| T8 | MINOR | Настоящие часы в логике или тестах; используй `TimeProvider` | 9.2 |
| S5 | MAJOR | Изменяемый `AsyncLocal` для per-request состояния | глава 04 |

Реальный код, который стоит почитать (read-only), помимо файлов, процитированных выше:

- `smartcat-ai-agents/src/Module.UsageLimits/Pricing/Sources/CachedModelPriceProvider.cs` — асинхронное обновление под защитой `SemaphoreSlim(1, 1)` с double check (глава 04).
- `project-tasks-service/src/ProjectTasks.Module/TaskProcessing/VendorAssignments/VendorAssignmentFixTaskProcessor.cs` — `Parallel.ForEachAsync` с настроенным лимитом и `await using` для распределенного lock.
- `filedisassembling/src/Module/DistributedLock/DistributedSemaphore.cs` — токен lease, который объединяет таймер времени жизни с токеном вызывающей стороны, и цикл обновления, который никогда не выбрасывает исключения наружу (глава 04).

**В Smartcat: тесты.** В backend-тестах используются NUnit и FakeItEasy с маркерами Arrange/Act/Assert и именами `Should_..._when_...` (глава 10). Для асинхронного кода это означает: `Func<Task> act = () => sut.RunAsync(...)` на шаге Act, `FakeTimeProvider` для всего, что связано со временем, и `TaskCompletionSource` для контроля того, когда завершается фейковая зависимость.
## Уголок интервью

### В роли кандидата

**1. Что на самом деле делает `await`?**
Сильный ответ покрывает:
- Вызывает `GetAwaiter()`, проверяет `IsCompleted`; если завершено, продолжает синхронно.
- Если нет, регистрирует оставшуюся часть метода как продолжение и возвращает управление вызывающему коду.
- Продолжение выполняется в захваченном контексте или в пуле, если его нет.
- Сам по себе `await` не создает новый thread.

**2. Что генерирует компилятор для async-метода?**
Сильный ответ покрывает:
- Конечный автомат (struct в Release) с `MoveNext`, полем состояния и поднятыми локальными переменными.
- Построитель метода, который создает и завершает возвращаемый `Task`.
- Упаковка (boxing) происходит только при первой реальной приостановке; синхронный fast path дешев.
- Исключения сохраняются в `Task`, а не выбрасываются вызывающему коду.

**3. Task vs ValueTask: когда применять и какие правила?**
Сильный ответ покрывает:
- `ValueTask` позволяет избежать аллокаций, когда результаты часто возвращаются синхронно; может оборачивать источник из пула.
- Делай `await` один раз, никогда не делай это конкурентно, не вызывай `.Result` до завершения, в остальных случаях используй `.AsTask()`.
- `Task` — это вариант по умолчанию; переходи на `ValueTask` только для измеренных горячих путей.

**4. Почему `.Result` может вызвать deadlock, и случается ли он в ASP.NET Core?**
Сильный ответ покрывает:
- Однопоточный контекст + заблокированный thread + продолжение, отправленное в этот контекст = deadlock.
- В ASP.NET Core нет контекста, поэтому deadlock-ов нет, но под нагрузкой возникает голодание thread pool-а (thread-pool starvation).
- Решение: async от начала до конца; `ConfigureAwait(false)` в библиотеках.

**5. Что не так с `async void`?**
Сильный ответ покрывает:
- Его нельзя ожидать (`await`); исключения уходят в контекст или крашат процесс.
- Подходит только для обработчиков событий.
- Скрытый `async void` бывает в лямбдах, переданных как `Action` (`List.ForEach`, `Parallel.ForEach`, таймеры).

**6. Контроллер делает `_ = DoWorkAsync();` и возвращает 202. Что может пойти не так?**
Сильный ответ покрывает:
- Потерянные исключения (unobserved), уничтоженный scope DI, потерянная работа при рестарте пода, отсутствие backpressure.
- Альтернативы: `await`, `Channel` + `BackgroundService` с новым scope, персистентная задача, outbox.

**7. Как работают исключения с `Task.WhenAll`?**
Сильный ответ покрывает:
- `await` выбрасывает первое из них; `task.Exception.InnerExceptions` хранит все.
- Остальные задачи продолжают работать после ошибки; отменяй их общим CTS, если нужно.

**8. Как правильно реализовать timeout?**
Сильный ответ покрывает:
- Связанный CTS + `CancelAfter`, освобожденный через `using`.
- `catch (OperationCanceledException) when (!callerToken.IsCancellationRequested)` чтобы отличить timeout от отмены.
- `WaitAsync` не останавливает исходную операцию.
- Используй `TimeProvider`, чтобы тесты могли управлять временем.

**9. Как нужно обрабатывать отмену в Web API?**
Сильный ответ покрывает:
- Параметр метода, привязанный к `RequestAborted`; передавай его везде.
- Не логируй отмену клиентом как ошибку и не возвращай 500.
- Намеренно используй `CancellationToken.None` для работы, которая обязана завершиться (очистка, шаги после commit-а).

**10. Тебе нужно вызвать API для 5000 элементов. Как это сделать?**
Сильный ответ покрывает:
- Не последовательно, не неограниченный `WhenAll`.
- `Parallel.ForEachAsync` с явным лимитом или `SemaphoreSlim`.
- Еще лучше: batch-эндпоинт, если он есть в API.
- Потокобезопасный сбор результатов.

**11. Зачем нужен `RunContinuationsAsynchronously` в TaskCompletionSource?**
Сильный ответ покрывает:
- Иначе продолжения выполняются inline в том thread-е, который вызывает `SetResult`.
- Риск deadlock-а, реентерабельности и медленных продюсеров.

**12. CPU не загружен, latency высокая, поды рестартуют. Твой план действий?**
Сильный ответ покрывает:
- Заподозрить голодание thread pool-а; проверить длину очереди и количество thread-ов с помощью `dotnet-counters`.
- Взять `dotnet-stack` / дамп памяти с `clrstack -all`, чтобы найти блокирующие фреймы.
- Убрать sync-over-async; `SetMinThreads` только как временное смягчение.

**13. Как ты тестируешь код, который ждет 30 секунд?**
Сильный ответ покрывает:
- Внедрить `TimeProvider`; использовать `FakeTimeProvider.Advance` в тесте.
- Контролировать завершение зависимости с помощью `TaskCompletionSource`.
- Никаких `Task.Delay` в тестах.

### В роли интервьюера

**Что спрашивать.** Начинай с кода, а не с определений. Покажи метод строк на 15 с одним из этих багов и спроси «что это сделает под нагрузкой?»:

- `.Result` внутри метода сервиса, вызванного из контроллера.
- `list.ForEach(async x => ...)`.
- `_ = SendEmailAsync(...)` в контроллере, который использует scoped репозиторий.
- `using var client = ...; return client.GetAsync(...);` (пропущенный `await` при `using`).
- Timeout с `CancellationTokenSource`, который никогда не диспозится и ловит `Exception`.

**Вопросы на глубину.**

- «Где именно выполняется код после `await` в ASP.NET Core? А в WPF?»
- «Почему thread pool просто не создает сразу 500 thread-ов?»
- «Что делает `WaitAsync` с исходной операцией?»
- «Твой общий поиск отменяется одним запросом. Как ты защитишь остальных ожидающих?»
- «Как бы ты сделал так, чтобы эта фоновая работа пережила рестарт пода?»
- «Как выглядит конечный автомат, когда ожидаемая задача уже завершена?»

**Зеленые флаги.**

- Говорит об освобождении thread-ов, а не о том, что они «работают в фоне».
- Отличает deadlock (в контексте) от голодания (в пуле).
- Передает токены везде без напоминаний; отделяет timeout от отмены.
- Упоминает throttling без подсказок, когда есть цикл по множеству элементов.
- Знает, как доказать теорию с помощью инструмента (`dotnet-counters`, дамп), а не только гадает.

**Красные флаги.**

- «Async делает код быстрее» или «await запускает новый thread».
- Использует `Task.Run`, чтобы «сделать это async».
- Исправляет deadlock добавлением `ConfigureAwait(false)` в одном месте и считает работу выполненной.
- Ловит `Exception` вокруг всего, включая отмену.
- Думает, что `GetAwaiter().GetResult()` — это неблокирующая альтернатива `.Result`.

**Критерии оценки.**

| Уровень | Сигналы |
|---|---|
| Junior | Пишет `async`/`await` правильно в простых случаях; знает, что нельзя использовать `.Result`, но не знает почему |
| Senior | Объясняет захват контекста, deadlock против голодания пула, правила `ValueTask`, отмену и throttling; избегает `async void` и fire-and-forget |
| Staff | Объясняет конечный автомат и паттерн awaiter; диагностирует голодание thread pool-а с помощью инструментов; проектирует single-flight, timeout-ы и фоновую работу для multi-pod систем; ревьюит код по конкретным правилам и объясняет влияние на продакшен |
## Упражнения

1. **Найди баги.** Перечисли все проблемы в этом коде и перепиши его:

   ```csharp
   public class ReportController : ControllerBase
   {
       private readonly IReportService _reports;
       public ReportController(IReportService reports) => _reports = reports;

       [HttpPost("reports")]
       public IActionResult Create(ReportRequest request)
       {
           var data = _reports.LoadDataAsync(request.ProjectId).Result;
           request.Rows.ForEach(async row => await _reports.ValidateAsync(row));
           _ = _reports.SendByEmailAsync(data);
           return Ok();
       }
   }
   ```

2. **Timeout с фейковыми часами.** Напиши `Task<T> WithTimeoutAsync<T>(Func<CancellationToken, Task<T>> operation, TimeSpan timeout, TimeProvider time, CancellationToken ct)`, который отменяет операцию после `timeout` и бросает `TimeoutException` (но пробрасывает `OperationCanceledException`, если был отменен `ct`). Напиши два теста на NUnit с `FakeTimeProvider`.

3. **Лимитированный fan-out.** Тебе нужно вызвать `ITranslationClient.TranslateAsync(segment, ct)` для 20 000 сегментов. Нижестоящий сервис принимает максимум 16 одновременных вызовов. Напиши код, собери все ошибки (не останавливайся на первой) и верни сводку `(int Succeeded, IReadOnlyList<Exception> Failures)`.

4. **Single-flight кэш.** Напиши `GetOrLoadAsync(string key, Func<CancellationToken, Task<T>> load, CancellationToken ct)` так, чтобы одновременные вызывающие методы для одного и того же ключа делили один вызов `load`, отмененный вызывающий метод не отменял остальные, а упавший `load` не кэшировался.

5. **Объясни инцидент.** Во время всплеска трафика p99 latency сервиса выросла с 80 мс до 25 с. Загрузка CPU оставалась ниже 20%. Поды рестартовали из-за liveness проб. Опиши наиболее вероятную причину, точные команды, которые ты бы выполнил для ее подтверждения, и как это исправить.

<details>
<summary>Ответы</summary>

1. Проблемы: `.Result` блокирует thread из пула (starvation под нагрузкой); нет `CancellationToken`; `ForEach` с асинхронной лямбдой — это `async void` (возвращает управление до завершения валидации, исключение крашит процесс); `_ = SendByEmailAsync` — это fire-and-forget (потерянные исключения, уничтоженный scope, потеряется при рестарте); `request.Rows` мутирует/используется между асинхронными вызовами (риск D6). Как переписать: `async Task<IActionResult> Create(ReportRequest request, CancellationToken ct)`, `await LoadDataAsync(..., ct)`, использовать `foreach` с `await` (или `Parallel.ForEachAsync` с лимитом), а отправку email поставить в очередь как персистентную задачу или событие в outbox, затем `return Accepted()`.

2. Использовать `using var cts = CancellationTokenSource.CreateLinkedTokenSource(ct); cts.CancelAfter(timeout)` — но `CancelAfter` использует системные часы. С `TimeProvider` нужно создать `using var timeoutCts = new CancellationTokenSource(timeout, time);` и связать его с `ct` через `CreateLinkedTokenSource(ct, timeoutCts.Token)`. Поймать `OperationCanceledException when (!ct.IsCancellationRequested)` и бросить `TimeoutException`. Тесты: (a) operation — это TCS, который никогда не завершается и следит за токеном; `time.Advance(timeout + 1s)`; проверяем `TimeoutException`. (b) сначала отменяем `ct`; проверяем `OperationCanceledException`, а не `TimeoutException`.

3. `Parallel.ForEachAsync` с `MaxDegreeOfParallelism = 16`; внутри тела оборачиваем каждый вызов в `try/catch` и добавляем ошибки в `ConcurrentQueue<Exception>`; считаем успешные через `Interlocked.Increment`. Не даем одной ошибке остановить цикл (catch внутри тела), но позволяем отмене сделать это (пробрасываем `OperationCanceledException`, когда отменен `ct`).

4. `ConcurrentDictionary<string, Lazy<Task<T>>>` с `LazyThreadSafetyMode.ExecutionAndPublication`; запускаем `load(CancellationToken.None)` внутри lazy; каждый вызывающий метод делает await `lazy.Value.WaitAsync(ct)`. Удаляем запись в `finally`/continuation загрузки (всегда или только при ошибке, если результаты тоже кэшируются там). Сравни с `SubscriptionPackageResolver.cs` в `smartcat-ai-agents`.

5. Starvation thread-пула из-за sync-over-async (или другой блокировки) на горячем пути. Как подтвердить: `dotnet-counters monitor -p <pid> --counters System.Runtime` (длина очереди > 0, количество thread-ов растет), `dotnet-stack report -p <pid>` или дамп с `clrstack -all`, показывающий множество thread-ов, заблокированных в `Task.Wait`/`.Result` под одним и тем же фреймом твоего кода. Исправление — убрать блокирующий вызов (сделать везде async). `SetMinThreads` — только как краткосрочное смягчение, пока исправление доезжает до прода.

</details>

## Итоги

- Методы `async` выполняются синхронно до первого незавершенного `await`; `await` освобождает thread, а не создает новый.
- Компилятор генерирует конечный автомат; исключения попадают в возвращаемый task; любой тип с правильным `GetAwaiter()` можно эвейтить.
- `Task` используется по умолчанию. `ValueTask`: делай await только один раз, никогда не делай это конкурентно, никакого раннего вызова `.Result`, иначе используй `.AsTask()`.
- В ASP.NET Core нет `SynchronizationContext`: sync-over-async там не вызывает deadlock, он приводит к starvation thread-пула. Библиотеки все равно используют `ConfigureAwait(false)` на каждый await.
- `async void` — только для обработчиков событий; следи за асинхронными лямбдами, передаваемыми как `Action`.
- Fire-and-forget теряет исключения, scope и саму работу. Используй channel worker, персистентную задачу или outbox.
- Передавай `CancellationToken` везде; диспоузь связанные CTS; используй `when (!ct.IsCancellationRequested)`, чтобы отличить timeout от отмены; `WaitAsync` не останавливает исходную работу.
- Инжекти `TimeProvider` и тестируй с `FakeTimeProvider`; никогда не используй `Task.Delay` в тестах.
- Лимитируй fan-out с помощью `Parallel.ForEachAsync` или `SemaphoreSlim`; предпочитай один batch-запрос вместо N чтений.
- Никогда не прокидывай мутабельные объекты или состояние `HttpContext` через границы асинхронности и фоновых задач (D6, A9).

Колода Anki: anki/03-async-await.txt
