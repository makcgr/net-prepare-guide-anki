<!-- src-sha256: cfda061cf52e -->
# 04. Многопоточность, конкурентность и распределенные lock-и

## Почему эта глава важна

Баги конкурентности — самые дорогие в поиске: они не воспроизводятся на ноутбуке, проходят CI и всплывают в проде как «иногда счетчик врет» или «дважды в неделю задача выполняется дважды». На собеседованиях эту область проверяют, чтобы понять, может ли кандидат рассуждать о разделяемом состоянии (shared state), а не просто использовать lock. В Smartcat вопрос шире, чем просто thread-ы: каждый сервис запущен в несколько подов, поэтому две копии одного и того же кода выполняются одновременно на разных машинах. Конструкция `lock` там ничего не защитит. Тебе понадобятся атомарные обновления базы данных, проверки версий, уникальные индексы, leases и идемпотентность.

## Что ты сможешь делать

- Объяснять thread-ы, thread pool и задачи (tasks), а также основы модели памяти .NET (reordering, visibility, `volatile`, и почему double-checked locking — это сложная штука).
- Выбирать правильный примитив: `lock` / `System.Threading.Lock`, `SemaphoreSlim`, `Interlocked`, `ReaderWriterLockSlim`, конкурентные коллекции, `Channel<T>`, иммутабельные снапшоты.
- Замечать race conditions, deadlocks и ловушку `ConcurrentDictionary.GetOrAdd`, когда «фабрика вызывается дважды».
- Объяснять разницу между `ThreadStatic` и `AsyncLocal`, и почему мутабельный `AsyncLocal` — это угроза безопасности.
- Проектировать для множества подов: атомарные обновления в Mongo, оптимистичная конкурентность (optimistic concurrency), уникальные индексы, leases с продлением, ключи идемпотентности и ограничения кэшей на уровне пода.
- Писать детерминированные тесты для конкурентного кода.

## Часть 1. Конкурентность внутри одного процесса

## 1. Thread-ы, thread pool и задачи (tasks)

**Концепция.**

| | `Thread` | Thread pool | `Task` |
|---|---|---|---|
| Что это | OS thread, который ты создаешь и контролируешь | Разделяемый набор переиспользуемых worker-thread-ов | Единица работы (или promise), обычно выполняемая в пуле |
| Стоимость запуска | Высокая (стек, объект ОС) | Низкая (переиспользование) | Низкая |
| Для чего подходит | Цикл, который крутится всё время жизни процесса, специальный приоритет или apartment state | Короткие куски работы | Почти для всего: композиция, результаты, исключения, отмена |
| Результат и исключения | Реализуешь сам | Реализуешь сам | Встроено |

`Task` — это не thread. `Task.Run` ставит делегат в очередь пула. I/O-задача (`ReadAsync`) не использует thread, пока ждет (глава 03, Async и await в деталях).

**Почему это важно.** Пул общий для всего в процессе: запросов ASP.NET Core, consumer-ов Kafka, таймеров, `Task.Run`. Если твой код блокирует thread-ы пула, всё остальное тормозит. Вот почему долгие блокирующие циклы получают свой собственный `Thread` (или `BackgroundService`, который полностью асинхронный), а не thread пула.
## 2. Модель памяти на практике

### 2.1 Три проблемы: атомарность, видимость, упорядочивание

1. **Атомарность.** Чтение и запись ссылок и примитивных типов размером до машинного слова (`int`, `bool`, `double` на 64-битных системах, ссылки) атомарны: ты никогда не увидишь половину значения. `struct` большего размера (`Guid`, `decimal`, твоя собственная структура) может быть **разорвана** (torn): другой thread увидит половину старого и половину нового значения. `count++` **не** атомарен: это чтение, сложение, запись.
2. **Видимость.** Запись на одном ядре может не сразу стать видимой для другого ядра. JIT также может держать поле в регистре и больше никогда не читать память внутри цикла.
3. **Упорядочивание.** Компилятор, JIT и процессор могут менять порядок чтения и записи, если результат остается тем же **для одного thread**. Другой thread может увидеть эти записи в другом порядке.

```csharp
// BAD: on a weak memory model (ARM64), the reader can see _ready == true and still read old _data.
private int _data;
private bool _ready;

public void Publish() { _data = 42; _ready = true; }
public int? TryRead() => _ready ? _data : null;
```

**Почему это важно сейчас.** У x86 строгая модель памяти, которая скрывает многие из этих багов. У ARM64 (ноутбуки на Apple Silicon, ноды AWS Graviton) она слабее. Код, который «всегда работал» на x86, может упасть на ARM.

### 2.2 volatile и Volatile.Read/Write

Ключевое слово `volatile` на поле (или `Volatile.Read` / `Volatile.Write` на обычном поле) дает следующее:

- **volatile-чтение** имеет семантику *acquire*: последующие чтения и записи не могут переместиться до него;
- **volatile-запись** имеет семантику *release*: предыдущие чтения и записи не могут переместиться после нее;
- JIT действительно должен каждый раз читать память (никакого кеширования в регистре).

```csharp
private int _data;
private volatile bool _ready;

public void Publish() { _data = 42; _ready = true; }      // release: _data is written before _ready
public int? TryRead() => _ready ? _data : null;            // acquire: if _ready is seen, _data is seen
```

`volatile` **не** делает `count++` атомарным, и не предотвращает изменение порядка записи с последующим чтением. Для всего, что сложнее, чем «один писатель публикует флаг или ссылку», используй lock или `Interlocked`.

### 2.3 Double-checked locking и Lazy&lt;T&gt;

```csharp
// Tricky: correct today on CoreCLR, but easy to break.
private static Settings? _instance;
private static readonly object _gate = new();

public static Settings Instance
{
    get
    {
        if (_instance is null)                 // check 1, no lock
        {
            lock (_gate)
            {
                if (_instance is null)         // check 2, inside lock
                    _instance = Settings.Load();
            }
        }
        return _instance;
    }
}
```

Почему это коварно:

- Без второй проверки два thread создадут инстанс одновременно.
- В модели памяти ECMA другой thread мог бы увидеть ссылку **до** того, как отработают записи в конструкторе. CoreCLR дает более строгие гарантии (сохранение ссылки — это release), поэтому там это работает, но это зависит от деталей рантайма, которые не знает большинство ревьюеров.
- Популярный вариант вообще сломан: `_instance = new Settings(); _instance.Init();` публикует объект, который еще не готов.

**Рекомендация.** Используй `Lazy<T>`:

```csharp
private static readonly Lazy<Settings> _instance = new(Settings.Load, LazyThreadSafetyMode.ExecutionAndPublication);
public static Settings Instance => _instance.Value;
```

| `LazyThreadSafetyMode` | Запуск фабрики | Когда использовать |
|---|---|---|
| `ExecutionAndPublication` (по умолчанию) | Ровно один раз | Фабрика тяжелая или имеет сайд-эффекты |
| `PublicationOnly` | Возможно много раз, побеждает первый результат | Фабрика легкая и чистая; позволяет избежать lock |
| `None` | Один раз, не потокобезопасно | Только для использования в одном thread |

**Ловушка.** В режиме `ExecutionAndPublication`, если фабрика падает с ошибкой, `Lazy<T>` **кеширует исключение**: каждый последующий вызов `.Value` будет кидать то же самое исключение. Для временных сбоев (база лежит на старте) это неправильно. `PublicationOnly` исключения не кеширует. Для асинхронной инициализации используй `Lazy<Task<T>>` и удаляй запись при ошибке (смотри раздел 7.2).

### 2.4 В Smartcat: подмена снапшота с помощью Volatile

Реальный пример из `smartcat-ai-agents/src/Module.UsageLimits/Pricing/Sources/CachedModelPriceProvider.cs` (сокращенно):

```csharp
private readonly SemaphoreSlim _gate = new(1, 1);
private Dictionary<string, ModelPrice> _prices = new(StringComparer.OrdinalIgnoreCase);

public async Task<ModelPrice?> PriceForAsync(string model, CancellationToken cancellationToken)
{
    await loadIfNeededAsync(cancellationToken);
    return Volatile.Read(ref _prices).GetValueOrDefault(model);
}

private async Task loadIfNeededAsync(CancellationToken cancellationToken)
{
    if (!needsSnapshot)
        return;

    await _gate.WaitAsync(cancellationToken);
    try
    {
        if (!needsSnapshot)                         // double check inside the gate
            return;

        var snapshot = await readSnapshotAsync(cancellationToken);
        Volatile.Write(ref _prices, snapshot);      // publish a complete new dictionary
        _loadedAtUtc = DateTime.UtcNow;             // mark fresh only AFTER the snapshot is in place
    }
    finally
    {
        _gate.Release();
    }
}
```

Три отличные идеи в одном месте: читатели никогда не используют lock (они читают неизменяемый на практике снапшот), писатель собирает **новый** словарь и подменяет ссылку, а таймстемп «загружено» пишется **после** подмены. Комментарий в реальном файле объясняет почему: если пометить кеш свежим до чтения, это позволит конкурентным запросам проскочить gate, получить пустой словарь и списать дефолтную цену.

## 3. lock, Monitor и System.Threading.Lock

### 3.1 Во что компилируется lock

```csharp
lock (_sync)
{
    _balance += amount;
}

// is compiled to (for an object):
bool lockTaken = false;
try
{
    Monitor.Enter(_sync, ref lockTaken);
    _balance += amount;
}
finally
{
    if (lockTaken) Monitor.Exit(_sync);
}
```

`Monitor` дает взаимное исключение (mutual exclusion) **и** полный барьер памяти на входе и выходе, поэтому все записи, сделанные внутри lock, видны следующему thread, который его возьмет. Он **реентерабелен** (re-entrant): один и тот же thread может войти в него дважды. Он **привязан к потоку** (thread-affine): только тот thread, который вошел, может из него выйти.

**Правила.**

- Делай lock на `private readonly` объекте, который видит только этот класс. Никогда не лочься на `this`, на `Type` (`typeof(X)`) или на `string` (интернированные строки шарятся на весь процесс).
- Держи критическую секцию маленькой. Никакого I/O, никаких вызовов неизвестного кода (колбеки, ивенты, виртуальные методы) внутри lock: они могут взять другие lock и вызвать deadlock.
- Каждый доступ к разделяемому состоянию, включая чтение, должен брать тот же самый lock.

### 3.2 System.Threading.Lock (.NET 9, C# 13)

В .NET 9 добавили отдельный тип для блокировок:

```csharp
private readonly Lock _sync = new();

public void Deposit(decimal amount)
{
    lock (_sync)               // compiler uses _sync.EnterScope(), a ref struct disposed at the end
    {
        _balance += amount;
    }
}
```

Он быстрее, чем `Monitor` на объекте, и делает намерения явными. Компилятор выдаст предупреждение, если ты приведешь `Lock` к `object` (потому что lock на таком объекте молча скатится к `Monitor`).

**Рекомендация.** В новом коде на .NET 9+ используй `Lock` для синхронных критических секций. В коде, который также должен работать на .NET 8, оставляй `private readonly object _sync = new();`.
## 4. Почему нельзя использовать await внутри lock, и SemaphoreSlim как асинхронный lock

**Концепция.** `await` внутри тела `lock` — это ошибка компиляции (CS1996).

**Почему.**

1. `Monitor` привязан к thread'у (thread-affine). После `await` продолжение (continuation) может выполниться на другом thread'е, который затем вызовет `Monitor.Exit` для lock'а, которым он не владеет (`SynchronizationLockException`).
2. Даже если бы это было разрешено, удержание lock'а во время ввода-вывода (I/O) блокирует каждый другой thread, которому он нужен, на время всего сетевого запроса.

Трюки, скрывающие `await` от компилятора (вызов `.Result` внутри lock'а или ручной вызов `Monitor.Enter` / `Monitor.Exit` вокруг `await`), еще хуже: они компилируются, но падают в рантайме.

**Асинхронный lock: `SemaphoreSlim(1, 1)`.**

```csharp
private readonly SemaphoreSlim _mutex = new(1, 1);

public async Task RefreshAsync(CancellationToken cancellationToken)
{
    await _mutex.WaitAsync(cancellationToken);
    try
    {
        await ReloadFromStoreAsync(cancellationToken);
    }
    finally
    {
        _mutex.Release();
    }
}
```

| | `lock` / `Lock` | `SemaphoreSlim(1, 1)` |
|---|---|---|
| `await` внутри | Нет | Да |
| Реентерабельность (Re-entrant) | Да | **Нет**: второй `WaitAsync` из того же flow будет ждать вечно |
| Привязка к thread'у | Да | Нет (любой thread может отпустить) |
| Cancellation / timeout при ожидании | Только `Monitor.TryEnter(timeout)` | `WaitAsync(timeout, ct)` |
| Скорость для коротких секций синхронизации | Быстрее | Медленнее |

**Частые ошибки.**

- `Release()` не в `finally`: одно исключение оставляет семафор на нуле, и каждый следующий вызывающий код будет ждать вечно.
- `WaitAsync` внутри `try`: если происходит cancellation, `finally` освобождает слот, который ты никогда не брал, и счетчик становится больше 1. Жди **до** `try`.
- Реентерабельность: метод A берет семафор и вызывает метод B, который тоже его берет. Deadlock.
- Вызов `Dispose` у `SemaphoreSlim`, пока есть ожидающие. В синглтоне его обычно вообще не диспоузят.

**В Smartcat.** `SemaphoreSlim(1, 1)` — это стандартный асинхронный гейт в `smartcat-ai-agents`, например, в `CachedModelPriceProvider` (выше), `Module.Mcp/Services/CachedContextProvider/CachingMcpToolsProvider.cs` и `Module.Mcp/Services/DatabricksMcpToolProvider.cs`. Правило ревью T3 (MAJOR) требует тест с намеренной конкуренцией (contention) для каждого нового `lock`, `SemaphoreSlim` или `Monitor` (раздел 25).

## 5. Interlocked

**Концепция.** `Interlocked` дает атомарные операции над одной переменной, с полным барьером памяти (memory barrier), без lock'а.

```csharp
private long _processed;
public void OnProcessed() => Interlocked.Increment(ref _processed);
public long Processed => Interlocked.Read(ref _processed);   // atomic 64-bit read, also on 32-bit
```

`CompareExchange` (CAS: compare-and-swap) — это основа lock-free кода: «запиши новое значение, только если текущее значение все еще равно тому, что я прочитал».

```csharp
// Lock-free "keep the maximum".
public static void UpdateMax(ref int target, int candidate)
{
    int current;
    do
    {
        current = Volatile.Read(ref target);
        if (candidate <= current)
            return;
    }
    while (Interlocked.CompareExchange(ref target, candidate, current) != current);
}
```

| Метод | Что делает |
|---|---|
| `Increment` / `Decrement` / `Add` | Атомарная арифметика, возвращает новое значение |
| `Exchange` | Устанавливает и возвращает старое значение (замена ссылки на снапшот) |
| `CompareExchange` | Устанавливает, только если равно comparand'у; возвращает исходное значение |
| `Read` | Атомарное 64-битное чтение |

**Совет.** `Interlocked` защищает **одну** переменную. Если инвариант связывает два поля («количество равно числу элементов в списке»), тебе нужен lock или один иммутабельный объект, который хранит оба значения и подменяется через `Interlocked.Exchange`.

## 6. ReaderWriterLockSlim

**Концепция.** Много читателей одновременно, либо только один писатель. Полезно, когда чтения происходят гораздо чаще, чем записи, **и** секция чтения не крошечная.

Ограничения: он привязан к thread'у (внутри нельзя использовать `await`), у него больше оверхеда, чем у `lock`, для коротких секций, а upgradeable lock'и легко использовать неправильно. На практике обычно выигрывают два более простых варианта:

- **Иммутабельный снапшот + замена ссылки** (раздел 2.4): читатели никогда не ждут.
- **`ConcurrentDictionary`**, когда данные — это key-value мапа с независимыми записями.

## 7. Конкурентные коллекции

### 7.1 Обзор

| Тип | Для чего использовать | Примечания |
|---|---|---|
| `ConcurrentDictionary<K,V>` | Общая мапа, кэши, in-flight работа по ключу | Гранулярные lock'и (fine-grained locks); делегаты выполняются **вне** lock'а |
| `ConcurrentQueue<T>` | FIFO, много producer'ов и consumer'ов | Lock-free; нет ожидания, когда пуста |
| `ConcurrentStack<T>` | LIFO | Lock-free |
| `ConcurrentBag<T>` | Неупорядоченная коллекция результатов | Списки на каждый thread; лучше всего, когда одни и те же thread'ы добавляют и забирают элементы |
| `BlockingCollection<T>` | Синхронный producer/consumer с блокирующим `Take` и лимитом | Блокирует thread'ы; в асинхронном коде используй `Channel<T>` |
| `ImmutableArray<T>`, `ImmutableDictionary<K,V>` | Общие данные, которые меняются редко | Каждое изменение создает новый инстанс |
| `FrozenDictionary<K,V>` (.NET 8) | Данные собираются один раз, читаются очень часто | Самые быстрые чтения; дорого собирать |

### 7.2 Ловушка GetOrAdd: фабрика может выполниться дважды

**Концепция.** `GetOrAdd(key, valueFactory)` **не** выполняет фабрику под lock'ом. Два thread'а, которые одновременно не нашли один и тот же ключ, могут оба запустить фабрику. Только один результат сохраняется и возвращается обоим; другой отбрасывается. `AddOrUpdate` имеет то же свойство для своего update-делегата, который может выполниться больше одного раза.

Это безобидно для чистой, дешевой фабрики. Но это баг, если у фабрики есть сайд-эффекты: запуск HTTP-вызова, открытие соединения, старт фоновой пробы, инкремент счетчика.

```csharp
// BAD: two concurrent callers can start two expensive loads (one result is thrown away, but the work ran).
private readonly ConcurrentDictionary<string, Task<Report>> _inFlight = new();
public Task<Report> GetAsync(string key) => _inFlight.GetOrAdd(key, k => LoadReportAsync(k));

// GOOD: the factory only creates a Lazy (cheap, no side effects). Only the stored Lazy is ever started.
private readonly ConcurrentDictionary<string, Lazy<Task<Report>>> _inFlight = new();

public Task<Report> GetAsync(string key) =>
    _inFlight.GetOrAdd(key, k => new Lazy<Task<Report>>(
        () => LoadReportAsync(k),
        LazyThreadSafetyMode.ExecutionAndPublication)).Value;
```

**В Smartcat.** Тот же репозиторий показывает обе стороны. `smartcat-ai-agents/src/Module.UsageLimits/Packages/SubscriptionPackageResolver.cs` использует `ConcurrentDictionary<string, Lazy<Task<SubscriptionLookup>>>` и удаляет запись в `finally`, что является правильным паттерном. `smartcat-ai-agents/src/Module/Agents/PackageIntake/Detection/PackageIntakeInFlight.cs` вызывает `GetOrAdd(fileDriveId, id => { started = true; return run(id, start); })`, где фабрика сама запускает пробу. При состоянии гонки (race) это, скорее всего, запустит две пробы для одного файла и сообщит "started" обоим вызывающим. Относись к этому как к гипотезе для проверки, а не как к подтвержденному багу (смотри упражнения).

### 7.3 Другие ловушки

- **Check-then-act (проверь, затем действуй) на конкурентной коллекции — это все еще race.** `if (!dict.ContainsKey(k)) dict[k] = v;` — это две операции. Используй `TryAdd`, `GetOrAdd`, `AddOrUpdate` или `TryUpdate(key, newValue, comparisonValue)`.
- **Мутабельные значения.** `ConcurrentDictionary<string, List<int>>` делает безопасным сам словарь, а не списки внутри него. Два thread'а, вызывающие `dict[k].Add(...)`, повредят список.
- **`Count`, `Keys`, `Values`, `ToArray()`** берут все внутренние lock'и. Не вызывай их на hot path (в критичных по скорости участках кода).
- **Итерация (enumeration)** безопасна, пока другие пишут, но это не снапшот конкретного момента времени.
## 8. System.Threading.Channels

**Концепция.** `Channel<T>` — это асинхронная очередь producer/consumer: писатели вызывают `WriteAsync`, читатели — `ReadAsync` или `ReadAllAsync`. Это асинхронная замена для `BlockingCollection<T>`.

**Bounded против unbounded.** Unbounded канал принимает всё: если consumer работает медленнее, чем producer, память растет до тех пор, пока под не убьют. **Bounded** канал обеспечивает **backpressure**: когда он заполнен, producer ждет (или элементы отбрасываются, на твой выбор).

| `BoundedChannelFullMode` | Когда канал заполнен |
|---|---|
| `Wait` (default) | `WriteAsync` ждет места: backpressure |
| `DropNewest` | Удаляет самый новый элемент в канале, чтобы освободить место |
| `DropOldest` | Удаляет самый старый элемент, чтобы освободить место |
| `DropWrite` | Отбрасывает элемент, который сейчас пишется |

**Producer/consumer в сервисе.**

```csharp
public sealed class IndexingQueue
{
    private readonly Channel<Guid> _channel = Channel.CreateBounded<Guid>(new BoundedChannelOptions(1_000)
    {
        FullMode = BoundedChannelFullMode.Wait,
        SingleReader = true,
    });

    public ValueTask EnqueueAsync(Guid documentId, CancellationToken ct) => _channel.Writer.WriteAsync(documentId, ct);
    public IAsyncEnumerable<Guid> ReadAllAsync(CancellationToken ct) => _channel.Reader.ReadAllAsync(ct);
}

public sealed class IndexingWorker(IndexingQueue queue, IServiceScopeFactory scopes, ILogger<IndexingWorker> logger)
    : BackgroundService
{
    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        await foreach (var documentId in queue.ReadAllAsync(stoppingToken))
        {
            try
            {
                await using var scope = scopes.CreateAsyncScope();          // свежий scope на каждый элемент
                var indexer = scope.ServiceProvider.GetRequiredService<IDocumentIndexer>();
                await indexer.IndexAsync(documentId, stoppingToken);
            }
            catch (Exception exception) when (exception is not OperationCanceledException)
            {
                logger.LogError(exception, "Indexing of document {DocumentId} failed.", documentId);
            }
        }
    }
}
```

Почему важна каждая деталь:

- **Bounded + Wait**: всплеск трафика замедляет producer-ов вместо того, чтобы забивать память.
- **`SingleReader = true`**: позволяет каналу использовать более быструю реализацию; это обещание, которое ты должен сдержать.
- **Новый DI scope на каждый элемент**: воркер — это синглтон; scoped-сервисы не должны захватываться (правило A1, глава 05).
- **Catch на каждый элемент**: один кривой элемент не должен останавливать цикл. Исключение, вылетевшее из `ExecuteAsync`, останавливает hosted-сервис (и, по умолчанию начиная с .NET 6, стопает весь хост).
- **Очередь находится в памяти**: элементы теряются при рестарте. Если это неприемлемо, используй persisted task (глава 08) или Kafka.

**`AllowSynchronousContinuations`.** По умолчанию `false`. Если `true`, запись может выполнить continuation читателя инлайн прямо на thread писателя. Так быстрее, но несет те же риски, что и `TaskCompletionSource` без `RunContinuationsAsynchronously` (глава 03).

**В Smartcat.** `smartcat-ai-agents/src/Module/Narration/NarrationAgent.cs` сливает поток внутреннего агента с обновлениями наррации через bounded канал:

```csharp
var channel = Channel.CreateBounded<AgentResponseUpdate>(
    new BoundedChannelOptions(config.Value.ChannelCapacity)
    {
        SingleWriter = false,
        SingleReader = true,
        AllowSynchronousContinuations = false,
        FullMode = BoundedChannelFullMode.Wait
    });
```

Вместимость (capacity) берется из конфигурации (никаких магических чисел), есть несколько писателей (внутренний поток и эмиттер наррации) и один читатель (асинхронный итератор, который возвращает данные клиенту). Другие streaming-агенты в этом же репозитории используют unbounded каналы; это допустимо только тогда, когда producer не может сильно обогнать consumer, например, когда обе стороны — это один запрос пользователя.

## 9. Parallel и PLINQ: только для CPU-bound задач

**Концепция.** `Parallel.For`, `Parallel.ForEach` и PLINQ (`AsParallel()`) раскидывают CPU-нагрузку по ядрам. Они **блокируют** вызывающий thread до завершения и используют thread из пула.

```csharp
// CPU-bound: хеширование множества in-memory сегментов.
var hashes = new string[segments.Length];
Parallel.For(0, segments.Length, new ParallelOptions { MaxDegreeOfParallelism = 4 }, i =>
{
    hashes[i] = ComputeHash(segments[i]);        // каждый индекс пишется только одной итерацией: это безопасно
});

var totalWords = segments.AsParallel().WithDegreeOfParallelism(4).Sum(s => CountWords(s.Text));
```

**Когда их не стоит использовать.**

- **I/O операции.** Во время ожидания они блокируют thread. Используй `Parallel.ForEachAsync` или `Task.WhenAll` с троттлингом (глава 03).
- **Обычно внутри ASP.NET Core запроса**. Один запрос, занявший все ядра, замедлит все остальные запросы на поде. Ограничивай степень параллелизма (degree) или выноси тяжелую CPU-нагрузку в фоновый worker.
- **Мелкие задачи.** Накладные расходы на планирование (scheduling overhead) превысят выигрыш. Измеряй.

**Частая ошибка.** Запись в общий `List<T>` или общий счетчик из тела цикла. Пиши в свой собственный индекс (как показано выше), используй thread-local состояние (перегрузка `Parallel.For` с `localInit` / `localFinally`) или агрегируй данные с помощью PLINQ.

## 10. Race conditions

**Концепция.** Race condition — это баг, результат которого зависит от таймингов выполнения thread-ов. Почти все реальные кейсы сводятся к трем паттернам:

| Паттерн | Пример | Решение |
|---|---|---|
| Read-modify-write | `_count++`, `balance = balance - amount` | `Interlocked`, lock или атомарный апдейт в БД |
| Check-then-act | `if (!exists) create();` | Атомарная операция (`TryAdd`, уникальный индекс, `FindOneAndUpdate` с фильтром) |
| Unsafe publication / lazy init | Публикация объекта до того, как он полностью готов | `Lazy<T>`, иммутабельность, `Volatile.Write` после полной инициализации |

```csharp
// BAD: lost updates. Два thread читают 10, оба пишут 11.
public void Increment() => _count++;

// GOOD
public void Increment() => Interlocked.Increment(ref _count);
```

**Совет.** На ревью первым делом ищи **shared mutable state** (общее изменяемое состояние): статические поля, поля синглтонов, захваченные переменные в лямбдах, которые выполняются параллельно, объекты, переданные в `Task.Run`, а затем измененные. Если нет shared mutable state, то нет и race condition.
## 11. Deadlock, livelock и starvation

### 11.1 Deadlock

**Концепция.** Два (или более) thread удерживают по одному lock и ждут lock, занятый другим. Для этого нужны четыре условия одновременно: взаимное исключение, удержание и ожидание, отсутствие вытеснения, круговое ожидание. Нарушь любое из них — и deadlock не случится. На практике ты разрываешь **круговое ожидание** (circular wait) с помощью фиксированного порядка взятия lock.

```csharp
// BAD: Transfer(a, b) и Transfer(b, a) в одно и то же время могут вызвать deadlock.
public static void Transfer(Account from, Account to, decimal amount)
{
    lock (from.Sync)
    lock (to.Sync)
    {
        from.Balance -= amount;
        to.Balance += amount;
    }
}

// GOOD: всегда бери lock в одинаковом глобальном порядке (здесь — по id).
public static void Transfer(Account from, Account to, decimal amount)
{
    var (first, second) = from.Id.CompareTo(to.Id) < 0 ? (from, to) : (to, from);
    lock (first.Sync)
    lock (second.Sync)
    {
        from.Balance -= amount;
        to.Balance += amount;
    }
}
```

Другие способы защиты: удерживай только один lock за раз; никогда не вызывай неизвестный код, удерживая lock; используй timeout (`Monitor.TryEnter(obj, timeout)`, `SemaphoreSlim.WaitAsync(timeout)`), чтобы deadlock становился явной ошибкой, а не тихим зависанием.

**То же самое правило работает и для распределенных lock.** Если операция берет lock для проекта, а затем lock для задачи, каждый путь выполнения кода должен брать их именно в таком порядке.

### 11.2 Livelock и starvation

- **Livelock**: thread не заблокированы, но они постоянно реагируют друг на друга и не продвигаются вперед. Пример: два воркера обнаруживают конфликт, оба ждут ровно 100 мс и затем одновременно делают retry. Решение: **random jitter** (случайный разброс) в retry.
- **Starvation** (голодание): thread так и не получает ресурс, потому что другие всегда побеждают (например, читатели, которые никогда не останавливаются на lock с приоритетом читателя). Starvation в thread-pool мы разобрали в главе 03.

## 12. Потокобезопасность DI синглтонов

**Концепция.** Синглтон — это один инстанс на весь процесс. Каждый запрос, каждый консьюмер и каждый фоновый воркер используют его **в одно и то же время**. Любое изменяемое поле в синглтоне — это общее изменяемое состояние (shared mutable state).

```csharp
// BAD: синглтон с состоянием на уровне запроса в поле.
public sealed class QuoteCalculator(IRateSource rates)
{
    private decimal _currentRate;                    // общее для всех параллельных запросов

    public async Task<decimal> CalculateAsync(Quote quote, CancellationToken ct)
    {
        _currentRate = await rates.GetRateAsync(quote.Currency, ct);
        return quote.Words * _currentRate;           // может использовать rate из другого запроса
    }
}

// GOOD: храни состояние вызова в локальных переменных; синглтоны содержат только неизменяемый конфиг и потокобезопасные зависимости.
public sealed class QuoteCalculator(IRateSource rates)
{
    public async Task<decimal> CalculateAsync(Quote quote, CancellationToken ct)
    {
        var rate = await rates.GetRateAsync(quote.Currency, ct);
        return quote.Words * rate;
    }
}
```

**Чеклист для синглтона:**

- Поля помечены как `readonly` и хранят неизменяемые данные или потокобезопасные объекты.
- Внутренние кеши — это конкурентные коллекции или подмена снапшотов (snapshot swaps).
- В конструкторе нет scoped зависимостей («захваченная зависимость» / captive dependency; правило A1 — это BLOCKER в Smartcat).
- В полях не хранится состояние запроса через `IHttpContextAccessor` (правила A1, A23).

**В Smartcat.** Правило A23 (MAJOR) срабатывает на синглтон, который читает или пишет в поле `AsyncLocal<T>`, либо сохраняет состояние из `IHttpContextAccessor.HttpContext` в поле. Обязательное исправление — явный контракт `AsyncLocal` с комментарием, плюс интеграционный тест, показывающий, что два параллельных запроса не видят состояние друг друга.

## 13. ThreadStatic против AsyncLocal

### 13.1 ThreadStatic

`[ThreadStatic] static T _value;` дает каждому **thread** собственную копию. Тут есть две ловушки:

- Инициализатор поля запускается только один раз, в первом thread. В остальных thread поле инициализируется значением `default`.
- Он не следует за асинхронным кодом. После `await` продолжение может запуститься в другом thread и увидеть другое значение. Thread из пула переиспользуются, поэтому значение, оставленное одним запросом, будет видно следующему.

`ThreadLocal<T>` — это классовая форма с фабрикой на каждый thread. И то и другое полезно только для строго синхронных кешей на уровне thread (например, переиспользуемый буфер).

### 13.2 AsyncLocal

`AsyncLocal<T>` хранит значение в `ExecutionContext`, который передается через `await`, `Task.Run` и рабочие элементы thread-pool. Он следует за **логическим** потоком выполнения, а не за thread.

Ключевая семантика:

- Дочерний поток выполнения видит значение родительского в момент своего запуска.
- Когда асинхронный метод задает значение, это изменение **не** видно вызывающему коду после того, как метод возвращает управление. Рантайм восстанавливает контекст вызывающего кода.
- `ExecutionContext` использует copy-on-write только для **ссылки**. Если значение — это изменяемый объект, то все потоки выполнения, которые его захватили, будут делить **один и тот же объект**.

### 13.3 Изменяемый AsyncLocal: правило Smartcat S5

```csharp
// BAD: статичный, публично доступный для записи AsyncLocal, хранящий изменяемый объект.
public static class RequestState
{
    public static readonly AsyncLocal<Dictionary<string, string>> Current = new();
}

// В запросе:
RequestState.Current.Value ??= new Dictionary<string, string>();
RequestState.Current.Value["workspaceId"] = workspaceId;   // изменяет словарь, который фоновая работа, запущенная
                                                           // из этого запроса, тоже содержит
```

Что идет не так: фоновая задача, запущенная из запроса, захватила тот же самый словарь. Последующая запись в запросе (или в задаче) меняет то, что видит другая сторона. Если значение задается без четкого владельца области видимости (scope owner), оно также может остаться привязанным к потокам выполнения, для которых никогда не предназначалось. С данными тенанта, такими как `workspaceId`, это приводит к утечке данных между тенантами — вот почему review-security рассматривает это как правило безопасности.

В Smartcat правило S5 (MAJOR) срабатывает на `static readonly AsyncLocal<T>` с публичным сеттером, а также на классы ambient-контекста, у которых нет владельца scope. Правильные решения — это scoped DI (`AddScoped<T>`) или `HttpContext.Items["key"]`, заданные один раз на запрос.

Когда ambient-значение действительно необходимо (например, в фоновом процессе без `HttpContext`), у него должен быть **scope owner**, который задает его и затем восстанавливает предыдущее значение. Реальный пример, `smartcat-ai-agents/src/Module/Agents/ClientToolsAmbientContext.cs`:

```csharp
internal static class ClientToolsAmbientContext
{
    private static readonly AsyncLocal<ClientToolsProvider?> _current = new();

    public static ClientToolsProvider? Current => _current.Value;   // нет публичного сеттера

    public static IDisposable Bind(ClientToolsProvider provider)
    {
        var previous = _current.Value;
        _current.Value = provider;
        return new Restore(previous);                                 // владелец восстанавливает значение при Dispose
    }

    private sealed class Restore : IDisposable
    {
        private readonly ClientToolsProvider? _previous;
        public Restore(ClientToolsProvider? previous) => _previous = previous;
        public void Dispose() => _current.Value = _previous;
    }
}
```

Класс помечен как `internal`, сеттер приватный, значение задается одним владельцем в начале выполнения с помощью `using (ClientToolsAmbientContext.Bind(provider))`, а предыдущее значение возвращается при dispose. Калибровочные заметки review-security также гласят, что `HttpContext.Items["ag_ui_thread_id"]`, используемый как фоллбек для thread id, не является антипаттерном `AsyncLocal`.

| | `[ThreadStatic]` / `ThreadLocal<T>` | `AsyncLocal<T>` | Scoped DI |
|---|---|---|---|
| Следует за `await` | Нет | Да | Да (ты передаешь объект) |
| Видно вызывающему коду после возврата | Да | Нет | Да |
| Явно указано в сигнатурах | Нет | Нет | **Да** |
| Выбор по умолчанию для состояния на уровне запроса | Никогда | Только со scope owner | **Да** |
## 14. Неизменяемость как инструмент работы с конкурентностью

**Идея.** Объект, который никогда не меняется после создания, является потокобезопасным (thread-safe) без всяких lock-ов. Делись им свободно; чтобы «изменить» его, создай новый и подмени ссылку.

```csharp
public sealed record PricingSnapshot(FrozenDictionary<string, ModelPrice> Prices, DateTimeOffset LoadedAt);

private PricingSnapshot _snapshot = PricingSnapshot.Empty;

public ModelPrice? Find(string model) => Volatile.Read(ref _snapshot).Prices.GetValueOrDefault(model);

public void Replace(PricingSnapshot next) => Interlocked.Exchange(ref _snapshot, next);
```

Инструменты: `record` / `record struct` с `init`-свойствами и `with`, `ImmutableArray<T>`, `ImmutableDictionary<K,V>`, `FrozenDictionary<K,V>`, `IReadOnlyList<T>` для API (обрати внимание: read-only интерфейсы не делают сам объект под ними неизменяемым).

В Smartcat правило ревью D6 (глава 03) отдает предпочтение `sealed record X(...)` с `With*`-методами для данных, которые пересекают границы `await`, а правило D16 рекомендует `required` + `init` для свойств сущностей Mongo.

## Часть 2. Конкурентность между подами

## 15. Почему in-process примитивов недостаточно

**Идея.** Сервис Smartcat работает в виде нескольких подов (а во время canary или rolling deploy — как две версии одновременно). У каждого пода своя память. Любой `lock`, `SemaphoreSlim`, `ConcurrentDictionary` или `IMemoryCache` существует **только в рамках одного пода**.

```mermaid
flowchart LR
    subgraph PodA[Под A]
        LA[lock / SemaphoreSlim]
        CA[IMemoryCache]
    end
    subgraph PodB[Под B]
        LB[lock / SemaphoreSlim]
        CB[IMemoryCache]
    end
    K[Партиция Kafka / HTTP балансировщик] --> PodA
    K --> PodB
    PodA -->|read-modify-write| M[(Документ MongoDB)]
    PodB -->|read-modify-write| M
```

Общий ресурс — это документ в базе данных. Инструменты, которые работают между подами, живут в общем хранилище или координируются им:

| Проблема | Инструмент | Раздел |
|---|---|---|
| Потерянное обновление одного документа (lost update) | Атомарное обновление (`$inc`, `$set` с фильтром, `FindOneAndUpdate`) | 16 |
| Потерянное обновление при сложном редактировании | Оптимистичная конкурентность (optimistic concurrency) с полем версии | 17 |
| Создание дубликатов | Уникальный индекс (+ тенант в ключе) | 18 |
| Несколько документов для одного действия | `UpdateMany` / транзакция | 19 |
| Только один воркер (worker) работает с ресурсом одновременно | Распределенный lock / lease, или захват задачи | 20, 21 |
| Устаревшее или неконсистентное состояние в кэше | Чтение из достоверного источника (authoritative store) или `IDistributedCache` | 22 |
| Одно и то же сообщение обрабатывается дважды | Ключ идемпотентности (idempotency key) | 23 |

## 16. Атомарные обновления в Mongo против read-modify-write

**Идея.** «Прочитать документ, изменить его в C#, записать обратно» — это гонка (race) между подами: второй писатель перезаписывает изменения первого (это **потерянное обновление**, или **lost update**). Обновление одного документа в MongoDB атомарно. Выражай изменение через оператор обновления, чтобы база данных сама его применила.

```csharp
// BAD: потерянное обновление, когда два пода делают это одновременно.
var scope = await _scopes.Find(s => s.Id == scopeId).SingleAsync(ct);
scope.Progress += increment;
await _scopes.ReplaceOneAsync(s => s.Id == scopeId, scope, cancellationToken: ct);

// GOOD: одна атомарная операция на сервере.
var updated = await _scopes.FindOneAndUpdateAsync(
    Builders<Scope>.Filter.Eq(s => s.Id, scopeId),
    Builders<Scope>.Update.Inc(s => s.Progress, increment),
    new FindOneAndUpdateOptions<Scope> { ReturnDocument = ReturnDocument.After },
    ct);
```

**В Smartcat.** `project-tasks-service/src/ProjectTasks.Module/DAL/ScopeRepository.cs` увеличивает прогресс scope с помощью `Update.Inc(s => s.Progress, progressIncrement)` внутри `FindOneAndUpdateAsync`, а также делает `.Inc(s => s.ProgressVersion, 1)`, чтобы читатели могли понять, что прогресс сдвинулся. Условная форма («обновлять, только если состояние все еще X») отправляется в **фильтр**:

```csharp
var result = await _tasks.UpdateOneAsync(
    Builders<ExportTask>.Filter.Eq(t => t.Id, id) & Builders<ExportTask>.Filter.Eq(t => t.Status, ExportStatus.Pending),
    Builders<ExportTask>.Update.Set(t => t.Status, ExportStatus.Running),
    cancellationToken: ct);

var weWon = result.ModifiedCount == 1;   // другой под видит 0 и останавливается
```

Использование оператора `&` вместо `Filter.And(a, b)` следует правилу стиля Smartcat D23 (перегрузка операторов для фильтров с двумя аргументами).

## 17. Оптимистичная конкурентность с полем версии

**Идея.** Когда изменение нельзя выразить одним оператором обновления (пользователь редактирует сложный документ), храни номер `Version`. Прочитай его, собери новый документ и запиши **только в том случае, если версия осталась той же, что ты прочитал**. Если запись ничего не нашла, значит, победил кто-то другой: перезагрузи и сделай retry, либо сообщи пользователю о конфликте.

**В Smartcat.** Реальный пример из `smartcat-ai-agents/src/Module/Infrastructure/Dispatch/MongoBriefTemplates.cs` (сокращено):

```csharp
var written = next with { Version = expectedVersion + 1, UpdatedAt = DateTimeOffset.UtcNow };

// Версия живет в фильтре, а не только в чтении выше: два редактора, прочитавшие одну
// и ту же версию, оба проходят проверку, и побеждает только тот, чей replace совпадет.
var guarded = Builders<OverrideDoc>.Filter.And(
    Builders<OverrideDoc>.Filter.Eq(d => d.Id, DocId(current.Scope, current.ScopeId)),
    Builders<OverrideDoc>.Filter.Eq(d => d.Version, expectedVersion));

var result = await _overrides.ReplaceOneAsync(guarded, ToDoc(written), (ReplaceOptions?)null, ct);

if (result.MatchedCount == 0)
    throw new BriefTemplateConflictException("... moved past version ... re-read them and rebuild the delta.");
```

Комментарий формулирует ключевую идею: проверки `if (current.Version != expected)` в C# недостаточно, потому что два писателя могут пройти ее одновременно. Только **фильтр** делает проверку и запись одним атомарным шагом.

**Оптимистичный подход против пессимистичного.**

| | Оптимистичный (версия) | Пессимистичный (lock / lease) |
|---|---|---|
| Цена, когда нет конфликта | Одна условная запись | Round trips на acquire + release |
| При конфликте | Retry или сообщение пользователю | Остальные ждут |
| Подходит для | Пользовательских правок, низкой конкуренции (contention) | Долгих операций, высокой конкуренции (contention), внешних сайд-эффектов |

**Правило A10 (MINOR).** Когда ты добавляешь поле версии в существующую коллекцию, у старых документов его нет. `Filter.Eq(d => d.Version, 0)` не найдет документ с отсутствующим полем. Либо заполни их (backfill) в миграции, либо фильтруй через `Or(Eq(Version, current), Exists(Version, false))`. Правило T4 требует написать тест на проверку null против отсутствующего поля против нуля (глава 09, Модели MongoDB, индексы и безопасные миграции).

## 18. TOCTOU и уникальный индекс

**Идея.** TOCTOU означает «time of check to time of use» (время от проверки до использования): ты проверяешь условие, а оно меняется до того, как ты совершаешь действие. Классический случай — «проверить, что имя свободно, а затем сделать insert».

```csharp
// BAD (правило A28): два пода оба видят "не существует" и оба делают insert.
if (await _glossaries.ExistsAsync(workspaceId, name, ct))
    throw new GlossaryNameTakenException(name);
await _glossaries.InsertAsync(new Glossary(workspaceId, name), ct);

// GOOD: пусть решает уникальный индекс; смапь ошибку duplicate-key в доменную ошибку.
try
{
    await _glossaries.InsertAsync(new Glossary(workspaceId, name), ct);
}
catch (MongoWriteException exception) when (exception.WriteError.Category == ServerErrorCategory.DuplicateKey)
{
    throw new GlossaryNameTakenException(name);
}
```

**В Smartcat.**

- Правило A28 (MINOR): убери предварительную проверку (pre-check) на пути, защищенном уникальным индексом; полагайся на ошибку `DuplicateKey`. (Оставить pre-check ради более красивого сообщения об ошибке нормально, только если окончательное решение все равно принимает индекс).
- Правило A27 (MINOR): уникальный индекс только по `Name` или `Key` является глобальным. Он должен включать в себя тенант: `(workspaceId, name)` или `(accountId, key)`.
- Правило A26 (MINOR): новый уникальный индекс по nullable-полю, которое заполняется (backfill) позже, требует частичного фильтра (partial filter), исключающего `null`, пока backfill не завершится.
## 19. Несколько документов, одно намерение

**Концепция.** MongoDB атомарна на уровне документа. Цикл вызовов `UpdateOneAsync` для одной доменной операции может прерваться на середине (под убит, exception), и другие читатели увидят наполовину готовое состояние.

В Smartcat, правило A22 (MAJOR) помечает `foreach (...) await collection.UpdateOneAsync(...)` для одной доменной операции. Исправления:

- `UpdateManyAsync` с фильтром или с `ArrayFilters` для элементов внутри массивов;
- транзакция Mongo (`IClientSessionHandle`), когда несколько коллекций должны измениться вместе;
- или редизайн, чтобы намерение укладывалось в один документ (иногда это лучшее решение), не забывая про лимит в 16 МБ на документ (правило A29).

Обрати внимание на параметр `IClientSessionHandle session` в `ScopeRepository.IncrementProgress`: PTS передает сессию, чтобы обновление прогресса могло быть частью бОльшей транзакции.

## 20. Распределенные lock и lease

### 20.1 Что должен делать распределенный lock

Распределенный lock — это запись в общем хранилище (в Smartcat это обычно MongoDB), которая говорит: "владелец H владеет ресурсом R до времени T". Он должен:

1. **Браться атомарно (acquire)**: один условный update, никогда не read-then-write.
2. **Истекать (expire)**: если владелец умирает, lock должен освободиться сам (через TTL или дедлайн `expiresAt`). Lock без срока действия — это вечный outage после первого же краша.
3. **Использовать одни часы**: время сервера базы данных, а не часы каждого пода, чтобы избежать рассинхронизации (clock skew).
4. **Продлеваться (renew)** для долгих операций: heartbeat сдвигает дедлайн, пока идет работа.
5. **Сообщать владельцу о потере lease**, чтобы он прекратил работу, а не продолжал без защиты.
6. **Освобождаться (release)** на всех путях выхода (`await using`).

### 20.2 В Smartcat: распределенный семафор FDA

`filedisassembling/src/Module/DistributedLock/` содержит полную, хорошо откомментированную реализацию. Стоит прочитать целиком. Главные идеи:

**Атомарный acquire с серверным временем** (`DefaultMongoDbDistributedSemaphoreRepository.TryAcquire`): один `FindOneAndUpdateAsync` с update pipeline, который (1) удаляет просроченных владельцев и любые устаревшие копии этого holder id, используя `$$NOW` (время сервера), и (2) добавляет нового владельца, только если есть место. Успех — это "мой holder id есть в возвращенном документе". Новый holder id на каждый acquire делает повторный acquire идемпотентным.

**Токен для lease** (`DistributedSemaphore.createLease`):

```csharp
// The slot-lifetime deadline with the caller's cancellation folded in.
var tokenSource = new CancellationTokenSource(_lockLifetime);
var callerRegistration = cancellationToken.Register(
    static state => ((CancellationTokenSource)state).Cancel(),
    tokenSource);
```

Защищенная операция получает `lease.Token`. Он отменяется, когда истекает время жизни, когда отменяет вызывающая сторона, или когда renewal обнаруживает, что слот потерян.

**Цикл renew, который классифицирует ошибки** (`runKeepAlive`, сокращенно):

```csharp
while (true)
{
    try
    {
        await Task.Delay(renewInterval, stop);

        var stillHeld = await _repository.Renew(Id, holderId, _lockLifetime, stop);
        if (!stillHeld)
        {
            tokenSource.Cancel();        // logical loss: stop the guarded work
            return;
        }

        tokenSource.CancelAfter(_lockLifetime);   // push the local deadline forward
    }
    catch (OperationCanceledException) when (stop.IsCancellationRequested)
    {
        return;                          // normal stop on release
    }
    catch (Exception exception)
    {
        // Transient failure (for example a Mongo blip): the server-side TTL is the safety net,
        // so log and try again on the next tick instead of giving up the slot.
        _logger.Warn(exception, "Failed to renew the distributed semaphore {semaphoreId} holder {holderId}", Id, holderId);
    }
}
```

Это именно то, чего требует правило A11 (MAJOR): **"lock потерян" (логический) и "инфраструктурный сбой" (transient) — это разные исходы.** Renewer, который ловит `Exception` и относится к нему как к "lock потерян", будет прерывать здоровую работу при каждом моргании сети. Renewer, который относится к реальной потере как к сбою, продолжит работу без защиты. Конструктор также валидирует, что `renewInterval < lockLifetime`, поэтому каждый renewal происходит до предыдущего дедлайна.

### 20.3 В Smartcat: lock и timeout в PTS

Project Tasks Service получает lock'и через `IDistributedLockService` (из `Smartcat.MongoDBPersistence.DistributedLock`) с помощью небольших хелперов в `project-tasks-service/src/ProjectTasks.Module/Extensions/DistributedLockServiceExtensions.cs`:

```csharp
var lockId = new DistributedLockId($"ProjectTask_{projectTask.Id}");
return lockService.Acquire(lockId, cancellationToken: ct);      // Task<IAsyncDisposable>
```

Вызывающий код использует `await using`, а `VolumeScopeManager` превращает timeout ожидания lock'а в результат "пойти по другому пути" вместо ошибки (глава 03, раздел 8.3).

### 20.4 Ключ для lock должен быть стабильным между подами

Lock работает, только если каждый под вычисляет **одинаковый ключ** для одного и того же ресурса. `string.GetHashCode()` и `System.HashCode.Combine` **рандомизируются для каждого процесса** в .NET Core: один и тот же инпут дает разное число в каждом поде и после каждого рестарта.

В том же файле хелпера есть второй метод:

```csharp
var lockId = new DistributedLockId($"Project_{projectId}_{stage.GetHashCode()}");
```

`StageInfo.GetHashCode()` возвращает `HashCode.Combine(TargetLanguageId, StageId, StageType, StageNumber)`, поэтому этот ключ, скорее всего, будет отличаться в разных подах, и два пода не будут исключать друг друга. На момент написания у метода вроде бы нет вызывающего кода, поэтому это скрытая ловушка, а не живой баг; проверь это, прежде чем что-то менять. Фикс — это ключ, собранный из стабильных значений: `$"Project_{projectId}_{stage.StageId}_{stage.TargetLanguageId}_{stage.StageNumber}"`.

Правило A3 (MAJOR) покрывает это же семейство: object identity, замыкания (closures) и хэш-коды, используемые как идентификаторы между подами. Правило T18 просит писать межпроцессный (cross-process) тест для нового кода хэширования, который работает с общим стейтом (shared state).

### 20.5 Предел любого lease: паузы

Lease не может защитить от владельца, который **ставится на паузу** дольше, чем длится lease (долгий GC, зависший контейнер, медленная сеть), а затем продолжает писать после того, как другой под забрал lease. Токен lease помогает, только если код проверяет его перед каждой записью. Для записей, которые никогда не должны пересекаться, комбинируй lease с проверкой **fencing** в хранилище: каждый acquire получает всё большее число, а записи включают фильтр "только если мое число всё еще текущее" (та же идея, что и поле версии в разделе 17).

## 21. Захват задачи как lock: фреймворк TaskProcessing

**Концепция.** Фреймворк `Smartcat.TaskProcessing` в Smartcat (глава 08) сам по себе является механизмом распределенной конкурентности (distributed concurrency). Под **захватывает** (capture) задачу атомарным update, который переводит ее из `Sleep` в `InProgress` и записывает новый `CaptureKey` и будущий `UpTime`. Другие поды не захватят ее, пока она in progress. Если под умирает, захват истекает, и другой под захватывает ее заново, вплоть до лимита перезахватов.

Первая "частая ошибка" в скилле — это правило конкурентности:

```csharp
// WRONG: concurrent modification possible
var task = await _manager.GetById(taskId);
task.ProcessedCount++;
await _manager.Update(task);

// CORRECT: only the capturing pod changes the task.
var task = await _manager.Capture(TimeSpan.FromMinutes(5));
if (task != null)
{
    task.ProcessedCount++;
    await ToSleep(task, TimeSpan.FromMinutes(1), "Updated");
}
```

Варианты: **Singleton** задачи (одна на `Name`, обеспечивается уникальным индексом `UDX_Name`) для scheduled jobs, и **Sticky** задачи, которые предпочитают один и тот же под (`StickMarker`, `StickTimeout`) для affinity. Внутри одной захваченной задачи работа над общим project task всё еще может требовать распределенного lock'а, как показывает `VendorAssignmentFixTaskProcessor`.
## 22. Ловушки IMemoryCache на уровне пода

**Концепция.** `IMemoryCache` живет в одном поде. При N подах у тебя будет N независимых кэшей:

- **Несогласованные ответы**: под A имеет новое значение, под B отдает старое на время TTL.
- **Инвалидация не доходит до других подов**: `cache.Remove(key)` после записи очищает только локальный под.
- **Ошибки после рестарта или failover** для любого флоу, который ожидает, что закэшированное состояние будет доступно на другом поде.

В Smartcat правило A18 (MAJOR) запрещает `IMemoryCache` в критичных для checkpoint или межподовых флоу (сохранение состояния, инъекции агентов, фоновые запуски). Исправление — использовать `IDistributedCache` (Redis) или отказаться от кэша вообще: читай из авторитетного источника.

**Когда кэш на уровне пода — это ок:** для справочных данных, которые в основном читаются (read-mostly), где короткое окно неактуальности допустимо и задокументировано. `SubscriptionPackageResolver` кэширует подписку workspace в `IMemoryCache` на 10 минут (`_subscriptionCacheLifetime`, именованная константа по правилу A38): если тарифный план меняется, новые лимиты применяются в течение 10 минут на каждом поде. Это продуктовое решение, а не случайность; так его и задокументируй. Правило A39 требует задокументированного контракта (кто пишет, кто читает, максимальное время устаревания, поведение при падении) для любого поля с TTL.

## 23. Ключи идемпотентности

**Концепция.** В распределенной системе доставки «ровно один раз» (exactly once) на практике не существует. Консьюмеры Kafka получают сообщение снова после ребалансировки; HTTP-клиенты делают retry после timeout; пользователи кликают дважды. Проектируй каждый обработчик так, чтобы обработка одного и того же входа дважды давала тот же эффект, что и один раз.

**Техники.**

- **Естественная идемпотентность**: `$set Status = Done` идемпотентно; `$inc Count` — нет.
- **Ключ идемпотентности + уникальный индекс**: сохраняй message id / request id / confirmation id вместе с побочным эффектом под уникальным индексом. Дубликат упадет с `DuplicateKey` и будет обработан как «уже сделано».
- **Условные переходы состояний**: `UpdateOne(filter: Status == Pending, set: Status = Running)` (раздел 16) позволяет продолжить работу только первой попытке.
- **Outbox** для сценария «записать в базу и опубликовать событие» как единой транзакции (глава 07, Доменные события, паттерн outbox и Kafka).

```csharp
public async Task HandleAsync(InvoicePaid message, CancellationToken ct)
{
    try
    {
        await _processed.InsertOneAsync(new ProcessedMessage(message.MessageId, DateTime.UtcNow), cancellationToken: ct);
    }
    catch (MongoWriteException exception) when (exception.WriteError.Category == ServerErrorCategory.DuplicateKey)
    {
        return;   // already handled
    }

    await _subscriptions.ExtendAsync(message.AccountId, message.Period, ct);
}
```

У этой простой формы есть пробел: если процесс умрет между вставкой и `ExtendAsync`, retry увидит «уже обработано», и продление потеряется. Закрой эту уязвимость, поместив обе записи в одну транзакцию или сделав сам побочный эффект условным по message id.

**В Smartcat.**

- Правило A34 (BLOCKER): workflow или запуск агента с побочными эффектами, стартующий из UI confirmation, должен передавать `idempotencyKey`, полученный из confirmation id, а бэкенд должен его дедублицировать.
- Правило T14 (MAJOR): фиксы логики обновления состояния или работы с очередями требуют **replay test**: обработай один и тот же вход дважды и сделай assert на единственный побочный эффект.
- Семафор FDA делает захват идемпотентным благодаря уникальному holder id на каждый acquire (раздел 20.2).

## 24. Чек-лист: выбор примитива

| Потребность | В одном процессе | Между подами |
|---|---|---|
| Защитить короткую синхронную критическую секцию | `lock` / `Lock` | (неприменимо) |
| Защитить секцию с `await` | `SemaphoreSlim(1, 1)` | Распределенный lock / lease |
| Посчитать или атомарно заменить одно значение | `Interlocked` | `$inc`, `$set` с фильтром |
| Общие данные (в основном для чтения) | Неизменяемый снепшот + `Volatile` | Авторитетное хранилище, `IDistributedCache` |
| Key-value кэш / работа в процессе выполнения | `ConcurrentDictionary<K, Lazy<Task<V>>>` | Redis, уникальный индекс, ключ идемпотентности |
| Продюсер/консьюмер | `Channel<T>` (ограниченный) | Kafka, persisted tasks |
| Сложное редактирование пользователями | Lock (редко) | Поле Version (оптимистичный lock) |
| Создание «только один раз» | `Lazy<T>`, `TryAdd` | Уникальный индекс |
| CPU-bound параллельная работа | `Parallel.For`, PLINQ | Разбить на таски |

## 25. Тестирование конкурентного кода

### 25.1 Правило T3: тест с намеренной конкуренцией

В Smartcat правило T3 (MAJOR) требует как минимум один тест, который проверяет конкурентные вызовы для каждого нового `lock`, `SemaphoreSlim` или `Monitor`, используя `Task.WhenAll` или `Parallel.ForEachAsync` с намеренной конкуренцией (deliberate contention). Тест ниже — это набросок в стиле `CachedModelPriceProvider`; реальный интерфейс репозитория может отличаться. (В тексте скилла упоминается xUnit, потому что он был написан для `smartcat-ai-agents`; большинство бэкендов в Smartcat используют NUnit и FakeItEasy, глава 10.)

```csharp
[Test]
public async Task Should_load_prices_once_when_many_callers_miss_the_cache_at_the_same_time()
{
    // Arrange
    var release = new TaskCompletionSource<Dictionary<string, ModelPrice>>(TaskCreationOptions.RunContinuationsAsynchronously);
    var repository = A.Fake<IModelPriceRepository>();
    A.CallTo(() => repository.ReadAllAsync(A<CancellationToken>._)).Returns(release.Task);
    var sut = CreateProvider(repository);

    // Act
    var callers = Enumerable.Range(0, 50).Select(_ => sut.PriceForAsync("model-a", CancellationToken.None)).ToList();
    release.SetResult(new() { ["model-a"] = new ModelPrice(1m) });
    var prices = await Task.WhenAll(callers);

    // Assert
    A.CallTo(() => repository.ReadAllAsync(A<CancellationToken>._)).MustHaveHappenedOnceExactly();
    Assert.That(prices, Has.All.Not.Null);
}
```

Почему этот тест детерминирован: все 50 вызывающих потоков стартуют, пока операция загрузки **удерживается открытой** с помощью `TaskCompletionSource`, поэтому они все упираются в этот шлюз одновременно при каждом запуске. Затем тест отпускает загрузку. Никаких sleep-ов, никакой зависимости от удачных таймингов. Assert на количество вызовов проверяет здесь само поведение («загрузить один раз»), и он идет в паре с assert-ом состояния, как того требует правило T5.

### 25.2 Техники для детерминированного порядка выполнения

- **Шлюзы на базе TaskCompletionSource** в фейках: сам решай, когда именно завершится каждая зависимость.
- **Barrier или CountdownEvent**: отпускай N потоков (threads) в один и тот же момент для теста на конкуренцию.
- **FakeTimeProvider**: управляй арендами (leases), их продлением, TTL и timeout-ами без использования реального времени (правило T8).
- **Replay-тесты** (правило T14): вызывай обработчик дважды с одним и тем же входом; делай assert на единственный побочный эффект.
- **Эфемерная MongoDB** (Testcontainers) для проверок атомарных апдейтов, работы с версиями и уникальными индексами: фейковый репозиторий не сможет доказать, что твой фильтр атомарен.
- **Стресс-циклы** (запусти тест на конкуренцию 1 000 раз в цикле локально), чтобы найти редкие состояния гонки перед тем как делать commit; не вставляй цикл на 1 000 итераций в CI.

**Частая ошибка.** Использовать `Thread.Sleep(50)` или `Task.Delay(50)`, чтобы «дать другому потоку (thread) выполниться первым». Это работает локально, но будет моргать (flake) в CI. Вместо этого используй шлюзы или `FakeTimeProvider.Advance`.
## В Smartcat

| Правило | Строгость | Что отлавливает | Раздел |
|---|---|---|---|
| A1 | BLOCKER | Singleton со scoped-зависимостью; `IHttpContextAccessor` в фоновых singleton-ах | 12 |
| A3 | MAJOR | Замыкания, object identity или хэш-коды в качестве cross-pod идентификаторов | 20.4 |
| A10 | MINOR | Поле версии: не обработана разница между null и отсутствием поля | 17 |
| A11 | MAJOR | Продление lock'а (renewal), которое не различает потерю ("lost") и временный сбой ("glitch") | 20.2 |
| A18 | MAJOR | `IMemoryCache` внутри пода для cross-pod или критичных к чекпоинтам флоу | 22 |
| A22 | MAJOR | Несколько обновлений отдельных документов ради одного намерения | 19 |
| A23 | MAJOR | Singleton с неявным состоянием на уровне запроса (`AsyncLocal`, `HttpContext`) | 12 |
| A27 / A28 | MINOR | Уникальный индекс без тенанта; предварительная проверка TOCTOU перед вставкой | 18 |
| A34 | BLOCKER | Выполнение с сайд-эффектами из UI-подтверждения без ключа идемпотентности | 23 |
| A38 / A39 | MINOR / MAJOR | Длительность аренды (lease) и TTL как магические числа; недокументированные контракты TTL | 20, 22 |
| S5 | MAJOR | Изменяемый (mutable) `AsyncLocal` для состояния запроса | 13.3 |
| T3 | MAJOR | Конкурентный код без теста на состояние гонки (contention) | 25.1 |
| T8 | MINOR | Реальные часы вместо внедренного `TimeProvider` | 25.2 |
| T14 | MAJOR | Исправление обновления состояния без replay-теста | 23, 25.2 |
| Task skill | — | Никогда не модифицируй задачу (task) без ее предварительного захвата | 21 |

## Уголок собеседований

### В роли кандидата

**1. В чем разница между thread, thread pool и task?**
Сильный ответ включает:
- Thread = поток ОС, которым ты владеешь; pool = общие переиспользуемые воркеры; task = единица работы или промис.
- Task'и можно комбинировать (результаты, исключения, отмена); I/O task'и не занимают thread во время ожидания.
- Блокировка thread'ов пула вредит всему процессу.

**2. Почему `count++` не потокобезопасен и как это исправить?**
Сильный ответ включает:
- Чтение, сложение, запись: два thread'а могут прочитать одно и то же значение (потерянное обновление).
- `Interlocked.Increment`, либо lock, если задействованы другие поля.

**3. Что гарантирует `volatile`, а что нет?**
Сильный ответ включает:
- Acquire при чтении, release при записи, никакого кеширования в регистрах.
- Не делает атомарным чтение-модификацию-запись; не предотвращает переупорядочивание (reordering) типа store-load.
- Модель памяти ARM64 слабее, чем x86, поэтому пропущенные барьеры становятся там заметны.

**4. Почему паттерн double-checked locking коварен и что использовать вместо него?**
Сильный ответ включает:
- Нужны две проверки; возможна публикация наполовину сконструированного объекта на слабых моделях памяти; легко сломать.
- `Lazy<T>` с правильным `LazyThreadSafetyMode`; нужно знать, что по умолчанию он кеширует исключения.

**5. Почему нельзя делать `await` внутри `lock`? Что использовать вместо этого?**
Сильный ответ включает:
- `Monitor` привязан к thread'у (thread-affine); продолжение может возобновиться в другом thread'е; удерживать lock во время I/O — плохая идея.
- `SemaphoreSlim(1, 1)`: `WaitAsync` перед блоком `try`, `Release` в `finally`, он не реентерабелен.

**6. В чем ловушка `ConcurrentDictionary.GetOrAdd`?**
Сильный ответ включает:
- Фабрика выполняется вне lock'а и может запуститься больше одного раза; сохранится только одно значение.
- Используй значения `Lazy<T>` / `Lazy<Task<T>>`, если у фабрики есть сайд-эффекты или она "тяжелая".

**7. Когда ты используешь `Channel<T>` и почему именно bounded (ограниченный)?**
Сильный ответ включает:
- Для асинхронного паттерна producer/consumer; bounded дает backpressure; нужно учитывать режимы переполнения (full modes).
- Воркер как `BackgroundService`, новый DI scope на каждый элемент, `catch` на каждый элемент; элементы в памяти теряются при рестарте.

**8. Как ты предотвращаешь взаимные блокировки (deadlock)?**
Сильный ответ включает:
- Четыре условия; фиксированный порядок взятия lock'ов; не больше одного lock'а за раз; никакого неизвестного кода под lock'ом; timeout'ы.
- То же самое применимо и к распределенным lock'ам.

**9. `ThreadStatic` или `AsyncLocal`?**
Сильный ответ включает:
- На thread против на логический поток выполнения (logical flow); ThreadStatic ломается через `await` и течет через пулы thread'ов.
- Изменения AsyncLocal не возвращаются к вызывающему коду; изменяемые значения шарятся; отдавай предпочтение scoped DI.

**10. Два пода обновляют один и тот же документ в Mongo. Как ты избегаешь потерянных обновлений?**
Сильный ответ включает:
- Атомарные операторы обновления (`$inc`, фильтр с условием, `FindOneAndUpdate`).
- Поле версии в фильтре для сложных правок; проверяй `MatchedCount`; делай retry или сообщай о конфликте.

**11. Как сделать "create if not exists" безопасным между подами?**
Сильный ответ включает:
- Уникальный индекс (с тенантом в ключе) и перехват `DuplicateKey`; не используй предварительную проверку в качестве защиты.

**12. Спроектируй распределенный lock для 20-минутной задачи.**
Сильный ответ включает:
- Атомарный захват (acquire) с серверным временем; срок действия (expiry); продление (renewal) с интервалом меньше времени жизни.
- Токен аренды (lease token), который отменяется при потере lock'а; классификация потерянных lock'ов в сравнении с временными (transient) ошибками.
- Освобождение через `await using`; стабильный ключ lock'а; ограждение (fencing) для записи, которая никогда не должна пересекаться.

**13. Почему `IMemoryCache` рискован в multi-pod сервисах?**
Сильный ответ включает:
- Своя копия в каждом поде, противоречивые ответы, инвалидация только локально.
- Подходит для задокументированных справочных данных с коротким TTL; в остальных случаях — Redis или авторитетное хранилище.

### В роли интервьюера

**Что спрашивать.** Дай небольшой класс-singleton с кешем и попроси кандидата сделать его корректным для (a) множества thread'ов, затем (b) множества подов. Второй шаг покажет, кто умеет думать дальше обычного `lock`.

**Проверки глубины знаний.**

- "Твоя фабрика в `GetOrAdd` вызывает HTTP API. Что произойдет при состоянии гонки (contention)?"
- "Твой механизм продления lock'а ловит `MongoConnectionException`. Lock потерян?"
- "GC ставит твой процесс на паузу на 40 секунд, пока тот удерживает lease на 30 секунд. Что произойдет?"
- "Почему в этом ключе lock'а используется `GetHashCode()`? Что произойдет на другом поде?"
- "Сообщение из Kafka доставлено дважды. Какая строчка в твоем обработчике делает это безопасным?"
- "Как ты докажешь в тесте, что два конкурентных запроса не видят состояние `AsyncLocal` друг друга?"

**Зеленые флаги.**

- Начинает с вопроса "что здесь общее (shared) и изменяемое (mutable)?".
- Понимает разницу между атомарностью, видимостью и упорядочиванием (ordering).
- Переходит от in-process инструментов к cross-pod решениям без подсказок.
- Помещает условия в фильтр к БД, а не в `if` перед записью.
- Упоминает идемпотентность и replay-тесты для консюмеров.
- Пишет тесты с использованием gate'ов (синхронизационных барьеров) и fake time, а не через sleep'ы.

**Красные флаги.**

- Ответ "добавить `lock` везде" или "сделать его `volatile`" на любые состояния гонки.
- Костыли для `await` внутри `lock` (`.Result`, ручное управление `Monitor`).
- Распределенный lock без времени жизни (expiry) или с привязкой к локальным часам пода.
- Чтение-проверка-запись в коде C# в качестве защиты для уникальности.
- Инвалидация `IMemoryCache` после записи в предположении, что она дойдет до всех подов.
- Тесты на конкурентность, основанные на `Thread.Sleep`.

**Матрица оценки.**

| Уровень | Сигналы |
|---|---|
| Junior | Знает `lock` и что общее состояние нуждается в защите; использует конкурентные коллекции |
| Senior | Объясняет `Interlocked`, асинхронный локинг через `SemaphoreSlim`, ловушку `GetOrAdd`, каналы с backpressure, порядок взятия lock'ов для предотвращения deadlock'ов, семантику `AsyncLocal`; использует атомарные обновления БД и уникальные индексы |
| Staff | Рассуждает о модели памяти и ARM; проектирует аренду (leases) с продлением, классификацией ошибок, стабильными ключами и ограждением (fencing); проектирует идемпотентных консюмеров; знает об ограничениях кеша внутри пода; превращает все это в детерминированные тесты и правила ревью |
## Упражнения

1. **Сделай это потокобезопасным.** Этот singleton используется во всех запросах. Найди каждую проблему
   и исправь её без глобального lock на каждое чтение:

   ```csharp
   public sealed class GlossaryCache(IGlossaryStore store)
   {
       private Dictionary<Guid, Glossary> _items = new();
       private DateTime _loadedAt;

       public async Task<Glossary?> GetAsync(Guid id, CancellationToken ct)
       {
           if (DateTime.UtcNow - _loadedAt > TimeSpan.FromMinutes(5))
           {
               _loadedAt = DateTime.UtcNow;
               _items = new Dictionary<Guid, Glossary>();
               foreach (var glossary in await store.ReadAllAsync(ct))
                   _items[glossary.Id] = glossary;
           }
           return _items.GetValueOrDefault(id);
       }
   }
   ```

2. **Сделай ревью `PackageIntakeInFlight`.** Прочитай `smartcat-ai-agents/src/Module/Agents/PackageIntake/Detection/PackageIntakeInFlight.cs`.
   При каком чередовании потоков может произойти так, что (a) для одного файла запустятся две пробы, (b) завершённая
   проба навсегда останется в dictionary, (c) очистка одной пробы удалит запись другой? Предложи фикс и
   детерминированный тест.

3. **Оптимистичное обновление с retry.** Напиши `RenameProjectAsync(Guid id, string newName, CancellationToken ct)`
   для документа с полем `Version`. Сделай максимум 3 retry при конфликте, затем бросай доменное
   исключение конфликта. Учти старые документы, у которых нет поля `Version`.

4. **Спроектируй lease.** Singleton джоба пересобирает поисковый индекс 20–40 минут. Спроектируй lock:
   структуру коллекции, апдейты для acquire и renew, время жизни и интервал обновления, что делает джоба, когда
   renew возвращает "not held", что она делает при `MongoConnectionException`, и как бы ты протестировал это
   с помощью `FakeTimeProvider`.

5. **Идемпотентный консьюмер.** Kafka-хендлер для `WordsPurchased { MessageId, AccountId, Words }`
   сейчас делает `$inc Balance`. Сообщения доставляются at least once. Сделай его идемпотентным и объясни,
   как ты закрываешь окно между "пометить как обработанное" и "применить инкремент". Напиши replay-тест (T14).

<details>
<summary>Ответы</summary>

1. Проблемы: проверка свежести и перезагрузка образуют race (многие потоки начинают перезагрузку одновременно); `_loadedAt`
   устанавливается до того, как данные готовы, поэтому другие пропускают перезагрузку и читают пустой или наполовину заполненный
   dictionary; dictionary мутирует, пока другие потоки его читают (`Dictionary` не потокобезопасен для
   одновременного чтения и записи); нет барьера памяти при публикации; `DateTime.UtcNow` вместо
   `TimeProvider` (T8); магические `5` минут (A38). Фикс: шлюз на `SemaphoreSlim(1, 1)` с двойной проверкой (double check);
   собирай новый `FrozenDictionary` локально; публикуй его через `Volatile.Write` (или record-снапшот через
   `Interlocked.Exchange`); устанавливай таймстемп **после** публикации; читатели используют `Volatile.Read` и
   никогда не берут lock. Сравни с `CachedModelPriceProvider`. Добавь contention-тест T3.

2. (a) Два потока получают miss одновременно; обе фабрики запускают `run(id, start)`; обе пробы стартуют; обе видят
   `started = true`. (b) Если `start()` завершается синхронно, блок `finally` внутри `run` вызывает `TryRemove`
   до того, как `GetOrAdd` сохранит таску, и завершённая таска затем сохраняется и никогда не удаляется.
   (c) Блок `finally` проигравшей пробы удаляет ключ, который теперь указывает на таску победителя. Фикс: сохраняй
   `Lazy<Task<...>>`, запускай только `lazy.Value` сохранённой записи, и удаляй через
   `TryRemove(KeyValuePair.Create(key, lazy))`, чтобы удалять только свою запись. Тест: фейковый `start`,
   который блокируется на `TaskCompletionSource`, вызови `TryStart` из двух тасок, отпускаемых через `Barrier`,
   проверь (assert) один старт и одно `true`. Также учти, что `Task.WhenAny(task, Task.Delay(...))` оставляет таймер
   задержки работать; `task.WaitAsync(timeout, ct)` проще. Пометь всё это как "to verify".

3. Цикл до 3 раз: прочитай документ (считай отсутствующий `Version` нулём); собери новое состояние;
   `ReplaceOne` (или `UpdateOne` с `$set Name` и `$inc Version`) с фильтром
   `Id == id & (Version == read | (read == 0 & Version does not exist))`; если `MatchedCount == 1` возвращай управление;
   иначе перезагружай. После 3 конфликтов бросай `ProjectConflictException`. Тесты с ephemeral Mongo:
   конкурентные переименования (побеждает один за раунд), и документ, вставленный как сырой BSON без `Version` (T4,
   T13).

4. Документ `{ _id: resourceKey, holderId, expiresAt }`. Acquire: `FindOneAndUpdate` с фильтром
   `_id == key & (expiresAt < $$NOW | holderId == me)` и upsert, устанавливай `holderId = me`,
   `expiresAt = $$NOW + lifetime` (лови `DuplicateKey` от гонки upsert как "not acquired").
   Время жизни 5 мин, renew каждые 1 мин (интервал значительно меньше времени жизни; именованные опции, A38). Renew:
   апдейт с фильтром `_id == key & holderId == me & expiresAt > $$NOW`; `MatchedCount == 0` означает, что lease
   потерян: отменяй lease-токен и останавливай джобу (её перехватят). `MongoConnectionException`
   или timeout: логируй, делай retry на следующем тике, продолжай работать, пока локальный дедлайн не истёк
   (A11). Записи джобы проверяют lease-токен и, в идеале, fencing-номер. Тест: фейковый репозиторий
   + `FakeTimeProvider`; прокручивай время за каждый renew; один раз верни "not held" и проверь, что токен
   отменён; один раз брось транзиентное исключение и проверь, что токен не отменён.

5. Сохраняй `MessageId` с уникальным индексом в коллекции `processedMessages`, и применяй инкремент
   **в той же Mongo-транзакции**; или клади обработанные id в документ аккаунта и делай апдейт с
   фильтром `AccountId == x & ProcessedMessageIds does not contain MessageId`, `$inc Balance`,
   `$push ProcessedMessageIds` (ограниченный размер, правило A29: храни только недавние id или используй отдельную коллекцию).
   Replay-тест: вызови хендлер дважды с одним и тем же сообщением; проверь, что баланс увеличился один раз.

</details>

## Итоги

- Сначала найди, что здесь **shared and mutable**. Нет shared mutable state — нет гонки.
- Атомарность, видимость (visibility) и упорядочивание (ordering) — это разные проблемы; `volatile` решает только видимость и
  упорядочивание для простой публикации; ARM64 обнажает пропущенные барьеры.
- Предпочитай `Lazy<T>` написанному вручную double-checked locking; помни, что по умолчанию он кеширует исключения.
- `lock` / `System.Threading.Lock` для коротких секций синхронизации; `SemaphoreSlim(1, 1)`, когда нужен `await`
  (ожидай до `try`, отпускай в `finally`, не re-entrant).
- Фабрики `GetOrAdd` могут запуститься дважды; сохраняй `Lazy<Task<T>>`, когда у фабрики есть сайд-эффекты.
- Ограниченные (bounded) каналы дают backpressure; воркеры создают DI-скоуп на каждый элемент и делают catch на каждый элемент.
- `AsyncLocal` следует за логическим потоком, но шарит изменяемые значения; **в Smartcat** используй scoped DI или
  ambient-значение с владельцем скоупа (правило S5).
- Между подами выноси условие в базу данных: атомарные апдейты, фильтры по версии, уникальные индексы.
- Lease требует expiry, серверного времени, renew с классификацией ошибок (A11), стабильных ключей и, для
  критичных записей, fencing.
- Кеши на уровне пода неконсистентны by design (A18); делай каждого консьюмера идемпотентным (A34, T14); тестируй
  с помощью шлюзов (gates) и фейкового времени, никогда не используй sleep (T3, T8).

Колода Anki: anki/04-multithreading.txt
