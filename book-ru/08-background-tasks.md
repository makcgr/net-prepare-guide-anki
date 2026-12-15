<!-- src-sha256: 82631a0a5c83 -->
# 08. Обработка фоновых задач: стейт-машина, fairness, canary

## Почему эта глава важна

«Как запустить фоновую работу?» — звучит как простой вопрос. Ответ джуна: «использовать `BackgroundService`» или «взять Hangfire». Ответ сеньора — это вопросы в ответ: что произойдет, если под упадет на середине процесса, как сделать retry, как не дать одному клиенту заблокировать работу остальных, и как безопасно выкатить новую версию обработки? На собеседованиях это спрашивают, потому что именно в фоновых задачах продакшен-системы незаметно теряют данные.

В Smartcat большая часть долгой или тяжелой работы выполняется как **задачи, хранящиеся в MongoDB**: экспорт документов, QA-проверки, разборка файлов (file disassembly), шаблоны assignment, уведомления о дедлайнах, очистки и сверки. Библиотека `Smartcat.TaskProcessing` дает тебе стейт-машину, аренду (leases), retry, честную очередь (fair ordering) и canary маршрутизацию. Ты должен знать её правила, потому что ошибки в них отлично компилируются и падают только под нагрузкой.

## Чему ты научишься

- Сравнивать фоновую работу in-process, очередь задач на базе БД, Kafka, Hangfire, Quartz и облачные очереди, и осознанно выбирать нужный инструмент.
- Рисовать стейт-машину задачи и объяснять каждый переход, включая повторный захват (recapture) после падения.
- Выбирать между Ordinary task, Singleton task и Sticky task и уметь реализовать каждую из них.
- Объяснять семантику захвата (capture) и аренды (lease), и почему нельзя менять задачу, не захватив её.
- Настраивать retry, экспоненциальный backoff, fairness и canary маршрутизацию с правильными индексами.
- Менять модель задачи, не ломая задачи, которые уже лежат в очереди, и мониторить задачи на проде.

---

## 1. Зачем нужна очередь задач и какую выбрать

### Проблема

Некоторая работа не укладывается в HTTP-запрос или обработчик Kafka:

- она долгая (экспорт проекта на 2 ГБ);
- она должна пережить deploy или падение пода;
- ей нужен retry с задержкой (внешнее API лежит уже час);
- она должна запускаться по расписанию (рассылать напоминания о дедлайнах каждые пару минут);
- она должна быть честной (fairness) (один клиент загружает 10 000 файлов, но остальные всё равно должны получать обслуживание).

### Варианты

| Вариант | Надежность (Durable) | Retries | Расписание | Fairness | Видимость | Типичное применение |
|---|---|---|---|---|---|---|
| `BackgroundService` + `Channel<T>` в памяти | Нет, теряется при рестарте | Пишешь сам | Пишешь сам | Пишешь сам | Только логи | Прогрев кэша, fire-and-forget метрики |
| Очередь задач в БД (Smartcat `TaskProcessing`) | Да | Встроены | `UpTime` (запуск после) | Хэш fairness | Запросы к коллекции | Бизнес-задачи, долгая обработка |
| Топик Kafka | Да (retention) | DLQ, проектируешь сам | Без задержек | Только внутри партиции | Метрики лага | События между сервисами (глава 07) |
| Hangfire | Да (SQL/Redis) | Встроены, автоматически | Cron, отложенные задачи | Очереди по имени | Дашборд | Общие фоновые задачи .NET |
| Quartz.NET | Опционально (хранилище задач) | Политики misfire | Строгий cron | Нет | Ограниченная | Расписания, календари |
| Azure Service Bus / AWS SQS | Да | Счетчик доставок, DLQ | Отложенные сообщения, таймаут видимости | Сессии / группы сообщений | Облачная консоль | Кросс-сервисные команды в облачном масштабе |

### Почему Smartcat использует очередь на базе MongoDB

- **Надежность без новой инфраструктуры.** MongoDB — это уже основная база данных. Задача — это документ; она переживает рестарты.
- **Атомарное создание вместе с бизнес-данными.** Задачу можно вставить в той же транзакции Mongo, что и бизнес-изменения (`InsertTaskAsync(session, task)`). С внешней очередью ты снова столкнешься с проблемой dual-write (см. главу 07, Domain events, паттерн outbox и Kafka).
- **Задача — это еще и состояние.** Документ задачи может хранить прогресс (`NextIteration`, `ProcessedCount`), поэтому долгая работа продолжается с того места, где остановилась. Сообщение в очереди обычно иммутабельно.
- **Операции через запросы.** Поддержка может найти зависшие задачи, задачи в ручном режиме или задачи конкретного аккаунта с помощью запроса к Mongo.
- **Фичи платформы**: fairness, canary по аккаунту, телеметрия, ответственные команды (ResponsibleTeams).

Цена этого: нагрузка на MongoDB из-за поллинга (polling), необходимость в правильных индексах и пропускная способность ниже, чем у выделенного брокера.

### Почему бы не использовать просто BackgroundService

```csharp
// BAD for business work: the queue lives in memory
public class ExportWorker : BackgroundService
{
    private readonly Channel<ExportRequest> _queue = Channel.CreateUnbounded<ExportRequest>();

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        await foreach (var request in _queue.Reader.ReadAllAsync(stoppingToken))
            await Export(request, stoppingToken);
    }
}
```

Deploy рестартует под, и каждый экспорт в очереди теряется. При наличии трех подов у каждого из них своя очередь, поэтому никакой другой под не сможет перехватить задачу. Здесь нет retry, нет видимости и нет fairness. `BackgroundService` по-прежнему остается правильным **хостом** для цикла поллинга; проблема именно в хранении **очереди** в памяти.

**Частая ошибка:** «Kafka — это очередь, поэтому я закину джобы в Kafka». В Kafka нет задержки на уровне отдельного сообщения, нет состояния retry для конкретного сообщения, а медленная джоба блокирует свою партицию. Kafka создана для событий (events); задачи (tasks) — для работы.

**Совет:** отвечай на вопрос «какую очередь выбрать?» начиная с требований: durability, retries с задержкой, расписание, fairness, видимость, пропускная способность. И только потом называй инструмент.

---

## 2. Задача — это документ: BaseAsyncTask

В Smartcat модель задачи наследуется от `BaseAsyncTask` (из `Smartcat.TaskProcessing.Persistence.Models`).

| Поле | Имя в BSON | Значение |
|---|---|---|
| `Id` | `_id` | Id задачи |
| `State` | `state` | Значение стейт-машины (раздел 3) |
| `UpTime` | `upTime` | Когда задачу можно будет захватить в следующий раз; а также время окончания аренды (lease), пока она захвачена |
| `CaptureKey` | `captureKey` | Случайный ключ текущего захвата («токен аренды») |
| `Created` | `created` | Время вставки |
| `Reason` | `reason` | Читабельная причина последнего перехода |
| `FairnessHash` | `fairnessHash` | Байты, используемые для честной сортировки (раздел 7) |
| `TierKey` | не хранится | Вычисляемый ключ для canary маршрутизации (раздел 8) |
| `IsCanary` | `isCanary` | Устанавливается при вставке во время canary rollout |
| `RecaptureCount` | `recaptureCount` | Сколько раз истекала аренда без перехода состояния |
| `RetriesCount` | `retriesCount` | Сколько раз обработка падала с исключением |
| `RequiresCompleteRestart` | `requiresCompleteRestart` | Начать всё заново, сбросить промежуточное состояние |
| `CapturedAt`, `TotalCapturedTime`, `TotalCaptureCount` | телеметрия | Потраченное время и количество захватов |
| `ActivityTraceId` | `activityTraceId` | Связывает задачу с трейсом, который её создал |
| `ResponsibleTeams` | `responsibleTeams` | Владелец для алертов |

Реальная модель (`project-tasks-service/src/AssignmentTemplates.Module/TaskProcessing/ApplyAssignmentTemplate/ApplyAssignmentTemplateTask.cs`), в сокращенном виде:

```csharp
internal class ApplyAssignmentTemplateTask : BaseAsyncTask
{
    [BsonElement("accountId"), BsonRequired]
    public Guid AccountId { get; set; }

    [BsonElement("projectTaskId"), BsonRequired]
    public Guid ProjectTaskId { get; set; }

    [BsonElement("nextIteration"), BsonRequired]
    public int NextIteration { get; set; }

    [BsonElement("isFinished"), BsonIgnoreIfDefault]
    public bool IsFinished { get; set; }

    [BsonElement("cancellationIsRequested"), BsonIgnoreIfDefault]
    public bool CancellationIsRequested { get; set; }

    public override string TierKey => AccountId.ToString();
}
```

Обрати внимание на три идеи в этом небольшом классе:

- `NextIteration` — это **чекпоинт** (checkpoint). Задача приглашает supplier'ов группами и запоминает, какая группа следующая. После падения она продолжается, а не начинается заново.
- `TierKey` — это аккаунт, поэтому canary маршрутизация работает по аккаунтам (раздел 8).
- `CancellationIsRequested` — это флаг, который устанавливает другой код, а обработчик читает (раздел 4).

---
## 3. Машина состояний

| State | Value | Meaning |
|---|---|---|
| `Sleep` | 0 | Ожидает. Может быть захвачен, когда `upTime <= now` |
| `InProgress` | 1 | Захвачен worker-ом. Аренда (lease) заканчивается в `upTime` |
| `Closed` | 2 | Завершен. Терминальное состояние |
| `Manual` | 3 | Остановлен, нужен человек |
| `Suspended` | 4 | Намеренно поставлен на паузу; можно возобновить в `Sleep` |
| `ManualKnownIssue` | 5 | Как manual, но alert-ы подавлены, потому что проблема известна |

```mermaid
stateDiagram-v2
    [*] --> Sleep: InsertTaskAsync
    Sleep --> InProgress: Capture when upTime is due
    InProgress --> Sleep: ToSleep(delay) / error with retries left
    InProgress --> Closed: ToComplete
    InProgress --> Manual: ToManualMode / retry or recapture limit
    InProgress --> ManualKnownIssue: ToManualModeWithKnownIssue
    InProgress --> Suspended: ToSuspended
    InProgress --> InProgress: lease expired, recaptured by another worker (recaptureCount + 1)
    Suspended --> Sleep: resume
    Manual --> Sleep: human fix and restart
    Closed --> [*]
```

### Методы жизненного цикла

| Method | New state | Notes |
|---|---|---|
| `ToSleep(task, delay, reason)` | `Sleep` | Устанавливает `upTime = now + delay`, сбрасывает `RecaptureCount`, очищает захват |
| `ToComplete(task, reason)` | `Closed` | Логирует статистику завершения |
| `ToManualMode(task, reason)` | `Manual` | Больше не захватывается автоматически; отправляет alert-ы |
| `ToManualModeWithKnownIssue(task, reason)` | `ManualKnownIssue` | Как manual, но без alert-ов |
| `ToSuspended(task, reason)` | `Suspended` | Поставлен на паузу |
| `UpdateCapture(task, captureTime)` | остается `InProgress` | Продлевает аренду (lease) (heartbeat) |

### Правило: каждый путь заканчивается явным переходом

```csharp
protected override async Task ProcessTaskItemImpl(MyTask task, CancellationToken ct)
{
    var document = await _documents.Find(task.DocumentId, ct);
    if (document == null)
    {
        await TasksManager.ToComplete(task, "Document was deleted");
        return;
    }

    await _exporter.ExportNextBatch(task, ct);

    if (task.ProcessedCount >= task.TotalCount)
        await TasksManager.ToComplete(task, "Export finished");
    else
        await TasksManager.ToSleep(task, TimeSpan.FromSeconds(5), "Next batch");
}
```

Если путь возвращает управление без перехода, задача остается в `InProgress`, пока не истечет lease. Затем другой worker снова захватывает ее, `RecaptureCount` растет, и после достижения лимита задача падает, хотя ничего плохого не произошло. В чек-листе ревью Smartcat это звучит как «таски всегда вызывают `Completed`». В зависимости от версии библиотеки и репозитория, API может быть `ToComplete`/`ToSleep` у менеджера (PTS) или использовать объекты результатов, такие как `Completed.Now()`, `Completed.After(delay)` и `Rescheduled(reason)`. Правило остается тем же.

Каждая терминальная причина (reason) должна быть предложением, которое инженер поддержки поймет в 3 часа ночи. Причины в PTS выглядят так: `"Targeting rule not found."` или `"Cancellation requested: the project no longer takes suppliers."`.

**Частая ошибка:** бросать исключение (exception) для ожидаемого бизнес-результата («документ удален»). Это считается ошибкой, тратит retry-и и может закончиться статусом `Manual` с alert-ом. Завершай задачу с указанием причины (reason).

**Совет:** на ревью читай каждый `return` в процессоре и спрашивай себя: «какой переход произошел перед этим?».

---

## 4. Семантика захвата (capture) и аренды (lease)

### Концепция

Многие поды (pods) поллят (poll) одну и ту же коллекцию. Только один может обрабатывать конкретную задачу в данный момент времени. Библиотека делает это с помощью **аренды (lease)**, которая называется захватом (capture):

1. Worker выполняет один атомарный `findOneAndUpdate`, концептуально:
   фильтр `state = Sleep and upTime <= now` (плюс условия canary и справедливости),
   обновление `state = InProgress, captureKey = new Guid, upTime = now + captureTime`.
2. Только один worker может выиграть это обновление для конкретного документа. MongoDB делает обновление одного документа атомарным.
3. Worker обрабатывает задачу и заканчивает переходом. Переходы записываются для захваченной задачи (библиотека знает, какой capture key она взяла).
4. Если worker умирает, никто не вызывает переход. Когда `upTime` проходит, задача может быть снова захвачена другим worker-ом. Это **recapture** (повторный захват), и `RecaptureCount` увеличивается.

```mermaid
sequenceDiagram
    participant A as Worker pod A
    participant DB as MongoDB
    participant B as Worker pod B
    A->>DB: findOneAndUpdate(Sleep, upTime due) to InProgress, captureKey=K1, upTime=now+50s
    DB-->>A: task
    A->>DB: UpdateCapture (heartbeat) upTime=now+50s
    Note over A: pod A is killed by a deploy
    B->>DB: capture again after upTime passed, captureKey=K2, recaptureCount+1
    DB-->>B: task (continues from checkpoint)
    B->>DB: ToComplete
```

### Длина lease и heartbeat-ы

Время захвата (`CaptureDelay` в процессорах) должно быть больше одной единицы работы. Для долгих циклов продлевай lease. `DeadlineNotificationProcessor` в PTS делает именно так:

```csharp
protected override async Task DoProcessTaskItem(DeadlineNotificationTask taskItem)
{
    while (await _deadlineNotificationService.PostPendingDeadlineNotifications(_batchSize, Token))
    {
        await UpdateCaptureAsync(taskItem, CaptureDelay);
    }

    await SleepAsync(taskItem, _sleepTime, "No more pending tasks");
}

protected override TimeSpan CaptureDelay => TimeSpan.FromMinutes(1);
```

Слишком короткий lease: здоровый worker теряет задачу, пока еще работает над ней, и два worker-а выполняют ее одновременно. Слишком длинный lease: после падения задача долго ждет, прежде чем другой worker возьмет ее.

### Лимит повторных захватов (Recapture limit)

У `RecaptureCount` есть лимит (6 в платформе). После этого выбрасывается исключение `RecaptureCountLimitExceededException` и задача останавливается. Почему: задача, которая каждый раз убивает свой worker (out of memory на огромном файле, stack overflow), иначе убивала бы поды вечно. `ToSleep` сбрасывает счетчик, поэтому долгая джоба, которая продвигается вперед и спит (sleep) между шагами, никогда не достигнет его.

### Никогда не модифицируй задачу без её захвата

```csharp
// BAD: read-modify-write without a lease
var task = await _manager.GetById(taskId);
task.ProcessedCount++;
await _manager.Update(task);
```

Worker мог захватить задачу между твоим чтением и записью. Твоя запись перезапишет его прогресс, либо его переход перезапишет твой. Это также может вернуть задачу из `Closed` к жизни.

```csharp
// GOOD: change the task only while you hold the capture
var task = await _manager.Capture(TimeSpan.FromMinutes(5));
if (task != null)
{
    task.ProcessedCount++;
    await TasksManager.ToSleep(task, TimeSpan.FromMinutes(1), "Updated");
}
```

### Как же тогда внешние участники общаются с задачей?

Через узкие обновления полей, которые процессор только **читает**. PTS отменяет задачи ApplyAssignmentTemplateTask вот так (`ApplyAssignmentTemplateTaskManager.RequestCancellation`):

```csharp
await _collection.UpdateManyAsync(
    filter.In(t => t.ProjectTaskId, projectTaskIds) & filter.In(t => t.State, _pendingStates),
    Builders<ApplyAssignmentTemplateTask>.Update.Set(t => t.CancellationIsRequested, true));
```

Процессор проверяет флаг в начале и перед каждым сайд-эффектом (side effect), и сам завершает задачу.
Обновление затрагивает только одно поле, поэтому оно не конфликтует с записями процессора (вероятно, в этом причина такого дизайна; процессор не пишет в это поле). Владельцем переходов между состояниями по-прежнему остается процессор.

**Частая ошибка:** эндпоинт "cancel", который напрямую устанавливает `state = Closed`. Если worker держит задачу, его следующий `ToSleep` вернет задачу в состояние `Sleep`, и отмена будет потеряна.

**Совет:** запомни: «захват — это аренда (lease) с токеном; только владелец lease меняет состояние; остальные отправляют сигналы через поля, которые владелец читает».
## 5. Типы задач: Ordinary, Singleton, Sticky

| Тип | Экземпляры | Fairness hash | Canary | Retry | Для чего использовать |
|---|---|---|---|---|---|
| Ordinary | Много | Да | Да (`TierKey`) | `RetriesCount` до `MaxRetriesCount`; лимит recapture | Одна задача на единицу работы: экспорт, проверка QA, применение шаблона |
| Singleton | Одна на `Name` | Нет (`BsonIgnore`) | Нет | `FailureCount` с exponential backoff | Задачи по расписанию, sweeps, агрегации |
| Sticky | Много | Да | Да | Как Ordinary + stick marker | Долгая работа с affinity к одному воркеру |

### Ordinary

Модель (смотри раздел 2), менеджер, процессор и конфиг:

```csharp
internal class ApplyAssignmentTemplateTaskManager : BaseAsyncTasksManager<ApplyAssignmentTemplateTask>
{
    public ApplyAssignmentTemplateTaskManager(
        [DefaultStorage] IMongoDatabase database,
        IOrdinaryAsyncTasksManagerContext context,
        ITaskCompletionStatisticsRepository completionStatistics)
        : base("AsyncTasks.ApplyAssignmentTemplates", database, context,
               ResponsibleTeams.AssignmentsExperience, completionStatistics)
    {
    }
}

internal class ApplyAssignmentTemplateTaskProcessor : OrdinaryTaskProcessorBase<ApplyAssignmentTemplateTask>
{
    protected override TimeSpan CaptureDelay { get; } = TimeSpan.FromSeconds(50);

    protected override async Task ProcessTaskItemImpl(ApplyAssignmentTemplateTask task, CancellationToken ct)
    {
        if (task.CancellationIsRequested)
        {
            await TasksManager.ToComplete(task, "Cancellation requested");
            return;
        }

        // приглашаем следующую группу supplier, затем sleep до следующей группы или завершения
    }
}
```

```json
"ApplyAssignmentTemplateTaskProcessor": {
  "runDelay": "00:00:01",
  "maxTasks": 1,
  "maxRetriesCount": 3
}
```

- `runDelay`: как часто процессор делает poll.
- `maxTasks`: сколько задач один экземпляр обрабатывает параллельно.
- `maxRetriesCount`: сколько необработанных исключений допускается, прежде чем задача перейдет в ручной режим.

Некоторые репозитории (монолит) используют XML формат конфига с теми же именами
(`<MyFeatureTaskProcessor RunDelay="0:0:30" MaxTasks="10" MaxRetriesCount="3" />`).

### Singleton

Один документ на `Name` (уникальный индекс). Используется для "одна джоба на всю систему", например
`DeadlineNotificationTask`, `ScopeProgressSweepTask` и `ProjectTaskSummarySweepTask` в PTS. Это
пустые классы в PTS, потому что они не несут никаких данных:

```csharp
internal class DeadlineNotificationTask : SingletonTask
{
}
```

Singleton с состоянием:

```csharp
[CollectionName("AsyncTasks.DailyAggregation")]
public class DailyAggregationTask : SingletonTask
{
    [BsonElement("lastProcessedDate")]
    public DateTime? LastProcessedDate { get; set; }
}

public class DailyAggregationProcessor : SingletonTaskProcessorBase<DailyAggregationTask>
{
    protected override async Task ProcessTaskItemImpl(DailyAggregationTask task, CancellationToken ct)
    {
        var today = DateTime.UtcNow.Date;
        if (task.LastProcessedDate != today)
        {
            await Aggregate(today, ct);
            task.LastProcessedDate = today;
        }

        await ToSleep(task, TimeSpan.FromHours(24), "Waiting for next day");
    }
}
```

Обрати внимание: singleton — это "одна **задача**", а не "один **под**". Capture дает mutual exclusion между подами, поэтому
тебе не нужен отдельный распределенный lock (глава 04, Многопоточность, concurrency и распределенные
lock).

### Sticky

Sticky задача предпочитает того воркера, который обрабатывал ее до этого. Она хранит `StickMarker` (какой воркер) и
`StickTimeout` (до какого времени действует affinity).

```csharp
public class LongRunningExportTask : BaseAsyncTask, IStickyTask
{
    [BsonElement("stickMarker")]
    public string StickMarker { get; set; }

    [BsonElement("stickTimeout")]
    public DateTime StickTimeout { get; set; }
}

public class LongRunningExportTasksManager : BaseStickyTasksManager<LongRunningExportTask>
{
    protected override TimeSpan StickTimeout => TimeSpan.FromMinutes(30);
    public override bool CanStickTask => true;
}
```

Приоритет capture для воркера:

1. свои собственные задачи (тот же `StickMarker`);
2. новые задачи (нет `StickMarker`);
3. задачи, у которых истек `StickTimeout` (владелец, скорее всего, отвалился).

Зачем: воркер держит локально что-то, что дорого пересобирать, например скачанный исходный файл или
прогретую in-memory модель. В монолите `DisassembleSourceFileTask` и
`ImportSourceFileToStringsTableTask` сделаны sticky (`smartcat/Features/Cat/Core.Contract/DocumentProcessing/TaskEntities/`);
скорее всего, причина как раз в данных файла на воркере. Stickiness — это **оптимизация**, а не гарантия
корректности: после таймаута задачу заберет другой воркер, поэтому она должна уметь работать и без локальных данных.

### Как выбрать

- Одна задача на единицу работы, много параллельных: **Ordinary**. Это вариант по умолчанию.
- Ровно одна джоба на всю систему, часто периодическая: **Singleton**.
- Много задач с дорогим локальным стейтом, где работу должен продолжить тот же воркер: **Sticky**.

**Частая ошибка:** singleton, который обрабатывает всё для всех аккаунтов в одном огромном цикле без
чекпоинтов. Один проблемный аккаунт фейлит всю джобу, и backoff задерживает все остальные аккаунты. Используй singleton
как **селектор**, который создает ordinary задачи на каждый аккаунт (в PTS есть такое разделение, например
`BrokenAcceptedInvitationSelectorTask` и `CancelBrokenAcceptedInvitationTask`).

**Совет:** "Singleton для расписания, Ordinary для работы" — хорошее короткое правило.

---
## 6. Retries, backoff и ручной режим

### Два счетчика для Ordinary tasks

| Счетчик | Когда растет | Лимит | Что потом |
|---|---|---|---|
| `RetriesCount` | Обработка выбрасывает необработанное исключение | `MaxRetriesCount` (в конфиге) | `Manual` |
| `RecaptureCount` | Аренда (lease) истекла без перехода статуса | 6 (платформа) | Исключение, задача останавливается |

`HandleError` (или `HandleProcessingException` в новых версиях) позволяет тебе решить, что значит конкретная ошибка:

```csharp
protected override Task HandleError(MyFeatureTask task, string errorMessage)
{
    return TasksManager.ToSleep(task, TimeSpan.FromMinutes(1), $"Error: {errorMessage}");
}
```

### Singleton: exponential backoff

Singleton-задачи считают ошибки подряд в `FailureCount` и ждут дольше после каждой следующей:

```json
"DailyAggregationProcessor": {
  "runDelay": "0:1:0",
  "maxTasks": 1,
  "maxFailureCount": 10,
  "initialRecoveryTime": "0:0:30",
  "recoveryGrowthFactor": 2.0,
  "maxRecoveryTime": "1:0:0"
}
```

Задержка после n-го сбоя равна `min(initialRecoveryTime * growthFactor^n, maxRecoveryTime)`: 30 с, 60 с, 120 с,
240 с... максимум до 1 часа. `maxFailureCount = -1` означает retry бесконечно.

Зачем нужен exponential backoff: когда зависимость падает, быстрые retries с фиксированным интервалом создают нагрузку ровно тогда,
когда зависимость наиболее уязвима. Растущие задержки дают ей время на восстановление. В системах с большим количеством воркеров добавляй
**jitter** (случайную часть задержки), чтобы все воркеры не делали retry в один и тот же момент.

### Классификация ошибок

Те же классы, что и для обработчиков Kafka (глава 07):

| Ошибка | Действие |
|---|---|
| Ожидаемый бизнес-результат (сущность удалена, фича выключена) | `ToComplete` с указанием причины |
| Временная (timeout, 503, lock потерян из-за проблем с инфраструктурой) | Retry с backoff |
| Постоянная, но известная (кривой формат файла клиента) | `ToManualModeWithKnownIssue` или завершение с указанием причины |
| Неизвестный баг | Дать упасть; retries; затем `Manual` с алертом |
| Состояние сломано, нужно начать заново | `TaskRequiresCompleteRestartException` / `RequiresCompleteRestart` |

Правило ревью A11 (продление распределенного lock'а без классификации исключений) — это та же идея для lock'ов:
"lock потерян" (логическая ошибка, стоп) отличается от "моргнул коннект к Mongo" (retry).

`ManualKnownIssue` существует для того, чтобы известный, допустимый сбой не будил никого по ночам алертами. Используй его
со ссылкой на тикет в причине, а не для того, чтобы прятать баги.

**Частая ошибка:** делать retry для не-transient ошибок. Задача, падающая на битом файле, будет падать при каждом
retry. Она тратит время воркера, задерживает другие задачи и всё равно в итоге попадает в `Manual`.

**Совет:** правило ревью T17 (тест на лимит retry, когда фикс добавляет retry): каждый новый цикл retry требует
теста, который симулирует N+1 падений и проверяет, что он останавливается.

---

## 7. Fairness hash

### Концепция

Без fairness воркеры захватывают задачи по `upTime`: первым пришел — первым ушел (FIFO). Один клиент добавляет 10 000
задач в 10:00. Другой клиент добавляет одну задачу в 10:01. Второй клиент будет ждать завершения всех 10 000.
Это проблема **noisy neighbour** (шумного соседа).

Fairness hash группирует задачи так, чтобы захват шел по принципу round-robin по группам, а не строго по времени.

```csharp
public ExportDocumentAsyncTask(Guid accountId, ...)
{
    AccountId = accountId;
    SetCompoundFairnessHash(AccountId);
}
```

Это из `smartcat/Features/Cat/Core.Contract/DocumentExport/TaskEntities/ExportDocumentAsyncTask.cs`.
С составным ключом:

```csharp
task.SetCompoundFairnessHash(new object[] { task.AccountId, task.DocumentId });
// fair between accounts first; inside one account, round-robin by document
```

### Включение

```csharp
public class MyFeatureTasksManager : BaseAsyncTasksManager<MyFeatureTask>
{
    protected override bool UseFairOrder => true; // requires the fairness index
}
```

Требуемый индекс: `{ state: 1, fairnessHash: 1, upTime: 1 }` (`IDX_State_FairnessHash_UpTime`).

### Включение fair order на существующей очереди: две фазы

Документация библиотеки говорит прямо: ты должен задавать хэш для всех новых задач и создать индекс в миграции,
**до** того как включишь fair ordering.

1. **Фаза 1 (один релиз):** начни задавать `FairnessHash` для новых задач; добавь индекс в "before" миграции;
   опционально заполни (backfill) хэш для задач, которые уже лежат в очереди.
2. **Фаза 2 (следующий релиз):** установи `UseFairOrder = true`.

Если ты сначала включишь fair order, запросы на захват будут выполняться без индекса, а задачи без хэша могут
быть отсортированы непредсказуемым образом.

### Никогда с Singleton

`SingletonTask.FairnessHash` помечен как `BsonIgnore`. Вызов `SetCompoundFairnessHash()` на синглтоне не даст никакого эффекта.
И это логично: задача всего одна, так что распределять по справедливости не между чем.

**Частая ошибка:** выбирать id пользователя в качестве ключа fairness для процесса, где в одном аккаунте много
пользователей. Аккаунт всё равно зафлудит очередь. Используй границу тенанта (аккаунт) как первый ключ.

**Совет:** вопрос на ревью звучит так: "может ли один тенант перегрузить эту очередь?". Если да, задай fairness hash.

---
## 8. Canary deployment по аккаунтам

### Концепция

Canary релиз сначала запускает новую версию кода на небольшой доле работы. Для задач это
означает: некоторые задачи обрабатываются только новой версией (canary подами), остальные — старой.

Как это работает в Smartcat:

1. Во время активного canary rollout, в момент **insert** менеджер вычисляет тир (tier) для задачи из
   её `TierKey`, через `ITaskTierDefiner`, и сохраняет `isCanary = true` для canary доли.
2. Canary инстансы захватывают только задачи с `isCanary == true`.
3. Обычные инстансы захватывают задачи с `isCanary != true`.

```csharp
public class MyTask : BaseAsyncTask
{
    [BsonElement("accountId")]
    public Guid AccountId { get; set; }

    public override string TierKey => AccountId.ToString(); // same account, same tier
}
```

Дефолтный `TierKey` — это id задачи. Это распределяет задачи случайно, поэтому у одного клиента половина
экспортов может идти через новый код, а половина через старый. Переопределение `TierKey` на account id даёт консистентный
опыт для каждого клиента, и если canary сломан, это увидят только несколько клиентов, а не все понемногу.

```csharp
public class MyTaskTierDefiner : ITaskTierDefiner
{
    private readonly ICanaryTierInfoService _tierInfo;

    public async Task<CanaryTier> Define(string tierKey)
    {
        var info = await _tierInfo.GetCurrentCanaryInfo();
        if (!info.IsActive)
            return CanaryTier.Standard;

        var bucket = StableBucket(tierKey); // 0..99
        return bucket < info.CanaryPercent ? CanaryTier.Canary : CanaryTier.Standard;
    }

    private static int StableBucket(string key)
    {
        var bytes = MD5.HashData(Encoding.UTF8.GetBytes(key));
        return (int)(BinaryPrimitives.ReadUInt32LittleEndian(bytes) % 100);
    }
}
```

### TierKey нет в базе данных

`TierKey` — это `BsonIgnore`. Он вычисляется в C#. Никогда не пиши Mongo запрос с `tierKey`; он ничего
не найдет. Вместо этого запрашивай `isCanary`.

### Хэш должен быть стабильным между процессами

В референсе скилла показано `Math.Abs(tierKey.GetHashCode()) % 100`. Будь осторожен: в .NET Core и новее,
`string.GetHashCode()` **рандомизируется для каждого процесса**. Два пода вычислят разные значения для одного и того же
аккаунта. Каждая задача всё ещё консистентна (флаг вычисляется один раз при insert и сохраняется), но две задачи
одного аккаунта, вставленные двумя разными подами, могут попасть в разные тиры, поэтому гарантия "same account, same
tier" не соблюдается. Используй стабильный хэш (MD5, SHA-256, XxHash), когда реализуешь tier definer.
Это именно тот баг, для которого существует правило ревью T18 (cross-pod тест для кода, зависящего от хэширования).
Библиотека ожидает, что каждый сервис предоставит свой `ITaskTierDefiner`, поэтому проверь реализацию в
своём репозитории.

**Частая ошибка:** добавить новое поле в задачу и читать его только в новой версии. Во время
canary старые поды обрабатывают задачи стандартного тира, вставленные новыми подами (или наоборот). Смотри
раздел 10 про совместимость.

**Совет:** сделай запрос распределения canary, прежде чем повышать процент:
`db["AsyncTasks.X"].aggregate([{ $group: { _id: "$isCanary", count: { $sum: 1 } } }])`.

---

## 9. Обязательные индексы

| Тип задачи | Индекс | Имя | Зачем |
|---|---|---|---|
| Ordinary, FIFO | `{ state: 1, upTime: 1 }` | `IDX_State_UpTime` | Запрос на захват |
| Ordinary, fair | `{ state: 1, fairnessHash: 1, upTime: 1 }` | `IDX_State_FairnessHash_UpTime` | Честный захват |
| Ordinary with events | `{ hasNewEvents: -1 }`, sparse | `IDX_HasNewEvents_Sparse` | Отслеживание событий (outbox-like) |
| Singleton | `{ name: 1 }`, unique | `UDX_Name` | Одна задача на имя |
| Singleton | `{ state: 1, upTime: 1 }` | `IDX_State_UpTime` | Захват |
| Sticky | `{ state: 1, stickMarker: 1, upTime: 1 }` | | Захват своих задач |
| Sticky | `{ state: 1, stickTimeout: 1, upTime: 1 }` | | Захват протухших задач |

Плюс бизнес-индексы. PTS использует **partial unique index**, чтобы сделать создание задачи идемпотентным:

```csharp
_collection.SafeCreateIndex(
    Builders<ApplyAssignmentTemplateTask>.IndexKeys.Ascending(t => t.ProjectTaskId),
    new CreateIndexOptions<ApplyAssignmentTemplateTask>
    {
        Unique = true,
        Name = "IX_ProjectTaskId",
        PartialFilterExpression = Builders<ApplyAssignmentTemplateTask>.Filter.Where(t => t.IsFinished == false)
    });
```

Может существовать только одна незавершённая задача на project task. Дублирующий insert бросает ошибку duplicate-key,
которую `TryAddTask` ловит и возвращает `false`. Это правильный паттерн вместо "проверь, существует ли,
затем сделай insert" (правило ревью A28, TOCTOU pre-check перед записью в unique-index). Partial фильтр разрешает
новую задачу после того, как старая завершится.

Где живут индексы: `SafeCreateIndex` в конструкторе менеджера создаёт их на свежих окружениях;
существующим коллекциям нужна миграция (`EnsureIndexAsync`). Смотри главу 09 (модели MongoDB, индексы и
безопасные миграции).

**Частая ошибка:** новая коллекция задач с `UseFairOrder = true`, но только с `IDX_State_UpTime`. Каждый
poll каждого пода становится медленным запросом, и при большой очереди это грузит весь кластер.

---

## 10. Обратная совместимость при изменении моделей задач

Задачи живут минуты, дни или недели. Во время deploy (и во время canary) старый и новый код читают одни и те же
документы. Поэтому модель задачи — это **persisted contract**, как и event (глава 07).

| Изменение | Безопасный способ |
|---|---|
| Добавить поле | `[BsonIgnoreIfDefault]` или nullable; код обрабатывает дефолтное значение для старых задач |
| Переименовать поле | Добавь новое, читай оба, пиши новое; удали старое позже |
| Удалить поле | Сначала перестань читать; удали свойство в более позднем релизе. Проверь, игнорирует ли модель лишние элементы, или старые документы падают при десериализации (скорее всего, это покрыто конвенциями, но проверь) |
| Изменить смысл поля | Вместо этого заведи новое поле |
| Новый индекс | В две фазы: сначала миграция (смотри главу 09) |
| Включить fair order | В две фазы: сначала хэш + индекс, затем `UseFairOrder` |
| Изменить тип задачи (Ordinary на Singleton) | Новая коллекция, мигрируй данные, переключи процессор |
| Изменить шаги обработки | Новый код должен продолжать задачи, которые начал старый код (`NextIteration`, записанный старой логикой) |

Последняя строка — та, о которой часто забывают. Если ты меняешь "приглашать группами по 5" на "группами по 10", задача,
которую старый код оставил на `NextIteration = 3`, всё равно должна интерпретироваться корректно.

**Частая ошибка:** новое обязательное поле, которое новый процессор читает через `.Value`. Первая же старая задача
в очереди падает с `InvalidOperationException`, исчерпывает свои retry и переходит в `Manual`.

**Совет:** при каждом изменении модели задачи спрашивай себя: "что новый код делает с задачей, созданной вчера
старым кодом, и что старый код делает с задачей, созданной сегодня новым кодом?".

---
## 11. Идемпотентность процессоров

### Почему процессор запускается больше одного раза

Очередь задач работает по принципу **at-least-once** (как минимум один раз):

- воркер выполнил сайд-эффект и упал до вызова `ToComplete`; lease истекает, и другой воркер повторяет этот шаг;
- lease был слишком коротким, и второй воркер перехватил задачу, пока первый всё ещё работал;
- retry после исключения повторяет работу до упавшей строки.

Поэтому каждый шаг процессора должно быть безопасно повторять.

### Техники

- **Делай чекпоинт после каждого шага** (`NextIteration`, `LastProcessedDate`), затем отправляй задачу в sleep. При повторе выполнится только последний шаг.
- **Сделай сам шаг идемпотентным**: устанавливай значения, а не инкрементируй; делай upsert по естественному ключу; делай внешние вызовы с ключом идемпотентности.
- **Уникальные индексы** на то, что создает шаг (например, один invitation на каждого supplier в задаче).
- **Перечитывай стейт перед действием.** PTS: «Повтор первой итерации снова записывает то же самое значение, что ничего не меняет и ничего не паблишит» (`ApplyAssignmentTemplateTaskProcessor`, шаг с дедлайном).

```csharp
// BAD: not repeatable
account.Credits += task.Amount;
await _accounts.Save(account);
await TasksManager.ToComplete(task, "Credited");

// GOOD: the credit is keyed by the task id
await _ledger.InsertIfAbsent(new LedgerEntry(task.Id, task.AccountId, task.Amount)); // unique on task id
await TasksManager.ToComplete(task, "Credited");
```

**Частая ошибка:** `processedCount++` в копии в памяти, затем сайд-эффект, затем `ToSleep`. Если мы упадем между сайд-эффектом и `ToSleep`, сайд-эффект повторится, а вот счетчик так и не был сохранен.

**Совет:** посмотри правило ревью T14 (тест на replay-идемпотентность): запусти один и тот же шаг задачи дважды в тесте и проверь (assert), что эффект применился ровно один раз.

---

## 12. Ловушки кросс-под стейта

Процессор крутится на множестве подов, и задача в любой момент может переехать с одного пода на другой. Всё, что лежит только в памяти одного пода, ненадежно.

| Ловушка | Пример | Решение | Правило |
|---|---|---|---|
| Кэш на уровне пода в кросс-под флоу | `IMemoryCache` с "уже обработанными" id | Читать из авторитетного источника или распределенного кэша | A18 (IMemoryCache внутри пода в критичном для чекпоинтов флоу) |
| Object identity (идентичность объекта) как ключ | Лямбда или `Func<>` используется как id узла workflow | Стабильные строковые имена | A3 (кросс-под стейт в object identity) |
| Нестабильное хеширование | `string.GetHashCode()` для тиров или бакетов | Стабильный хеш (MD5, XxHash) | T18 (кросс-под тест для кода хеширования) |
| Тенант не в ключе | Фоновый стейт ищется только по `runId` | Всегда включай `(accountId, workspaceId)` | A4 (пересечение workspace в фоновых запусках) |
| Статические мутабельные поля | `static int _processed` как прогресс | Храни прогресс в самой задаче | |
| Локальный диск | Временный файл пишется на шаге 1, читается на шаге 2 | Храни в S3/FMS, либо используй Sticky-задачу и обрабатывай timeout | |
| Продление lock | Любое исключение трактуется как «lock потерян» | Разделяй логическую потерю и инфраструктурный сбой (glitch) | A11 |
| Снапшот HTTP-контекста | Фича-флаги копируются в задачу при ее создании | Храни id, заново резолви флаги в воркере | A9 (снапшот стейта HttpContext) |

```csharp
// BAD: different pods give different answers
private readonly IMemoryCache _seen;

if (_seen.TryGetValue(task.DocumentId, out _))
    return; // another pod has not seen it and processes it again
```

**Частая ошибка:** тест проходит на одной машине, но ничего не доказывает про работу на множестве подов. Если логика завязана на хеширование или object identity, тестируй её значениями, созданными в разных процессах (T18).

**Совет:** задай себе вопрос: «если эта задача прямо сейчас переедет на другой под, что мы потеряем?» При хорошем дизайне ответ — «ничего, документ задачи содержит всё необходимое».

---

## 13. Мониторинг

### Запросы

```javascript
// stuck: InProgress long after the lease should have ended
db["AsyncTasks.MyFeature"].find({ "state": 1, "upTime": { "$lt": ISODate("2026-10-21T08:00:00Z") } })

// tasks that keep losing their lease (crashing workers, too short capture time)
db["AsyncTasks.MyFeature"].find({ "recaptureCount": { "$gte": 5 } })

// stopped tasks: Manual (3), Suspended (4), ManualKnownIssue (5)
db["AsyncTasks.MyFeature"].find({ "state": { "$in": [3, 4, 5] } })

// queue depth that is ready to run now
db["AsyncTasks.MyFeature"].countDocuments({ "state": 0, "upTime": { "$lte": new Date() } })

// canary distribution
db["AsyncTasks.MyFeature"].aggregate([{ "$group": { "_id": "$isCanary", "count": { "$sum": 1 } } }])

// which account floods the queue
db["AsyncTasks.MyFeature"].aggregate([
  { "$match": { "state": 0 } },
  { "$group": { "_id": "$accountId", "count": { "$sum": 1 } } },
  { "$sort": { "count": -1 } }, { "$limit": 10 }
])
```

### На что смотреть

- **Размер и возраст ready очереди** (самый старый `upTime` среди готовых задач): справляются ли воркеры?
- **Количество задач в Manual** в разрезе `responsibleTeams`: кому нужно вмешаться?
- **Recapture rate (частота перехватов)**: падающие воркеры или неверный `CaptureDelay`.
- **Поля телеметрии** `totalCapturedTime`, `totalCaptureCount`: какие задачи обходятся дорого.
- **`activityTraceId`**: открой трейс реквеста, который создал странную задачу.

**Совет:** во время инцидента сначала читай `reason`. Хороший reason расскажет тебе всю историю без логов. Именно поэтому причины (reasons) должны быть понятными предложениями.

---

## 14. Частые ошибки (чек-лист)

- Изменение задачи без ее захвата (capture).
- Ветка в процессоре, которая делает return без перехода (transition).
- Бросание исключений в случае ожидаемых бизнес-результатах вместо `ToComplete` с reason.
- Retry перманентных ошибок; отсутствие теста на retry budget.
- Вызов `SetCompoundFairnessHash` для singleton-задачи (нет эффекта).
- Включение `UseFairOrder` до того, как будут готовы индекс и хеши.
- Запросы по `tierKey` в MongoDB (он там не хранится).
- Использование `string.GetHashCode()` для любых данных, общих между подами.
- Чтение нового поля задачи как обязательного, в то время как в очереди еще лежат старые задачи.
- Долгий цикл без `UpdateCapture`; или огромный `CaptureDelay`, откладывающий восстановление после сбоя.
- Кэши на уровне пода, статика или локальные файлы в качестве стейта задачи.
- Паттерн «проверь, затем вставь» вместо уникального индекса для логики «одна задача на сущность».
- Один singleton, который делает всю работу для всех аккаунтов, вместо задач под каждый аккаунт.

---

## 15. Тестирование задач

| Что | Как |
|---|---|
| Каждая ветка завершается правильным переходом (transition) | Юнит-тест с fake-менеджером: проверяй (assert) `ToComplete`/`ToSleep` и reason |
| Флаг отмены | Задача с `CancellationIsRequested = true` завершается без сайд-эффектов |
| Безопасность повторов | Запусти один и тот же шаг дважды, проверь (assert), что эффект применился ровно один раз (T14) |
| Retry budget | Спровоцируй падение N+1 раз, проверь переход в manual / отказ от повторов (T17) |
| Старый формат задачи | Вставь сырой BSON-документ в старом формате в эфемерную Mongo, запусти новый процессор (T13, многоэтапная раскатка схемы) |
| Стабильное хеширование | Тир/бакет, вычисленный в отдельном процессе, равен локальному (T18) |

```csharp
[Test]
public async Task Should_complete_without_inviting_when_cancellation_is_requested()
{
    // Arrange
    var task = new ApplyAssignmentTemplateTask { CancellationIsRequested = true };
    var manager = AddFake<IApplyAssignmentTemplateTaskManager>();
    var assignments = AddFake<IAssignmentsService>();
    var processor = Get<ApplyAssignmentTemplateTaskProcessor>();

    // Act
    await processor.Process(task, CancellationToken.None);

    // Assert
    A.CallTo(() => manager.ToComplete(task, A<string>.That.Contains("Cancellation"),
            null, null, null, null))
        .MustHaveHappenedOnceExactly();
    A.CallTo(assignments).MustNotHaveHappened();
}
```

(`Process` — это любая публичная точка входа, которую предоставляет твой базовый класс процессора. Не вызывай `ProcessTaskItemImpl` через рефлексию: этот метод защищен (protected), а тест, который лезет в непубличные члены, жестко привязывается к реализации (pins the implementation). Тестируй через публичный API, либо выноси логику шага в сервис, который можно протестировать напрямую.)

---
## Сравнение с индустриальными стандартами для интервью

| Вопрос | Smartcat TaskProcessing | Hangfire | Quartz.NET | Service Bus / SQS |
|---|---|---|---|---|
| Lease / visibility | Capture через `upTime` и ключ захвата | Получение джоба с invisibility timeout | Состояние триггера в job store | Peek-lock / visibility timeout |
| Retries | `MaxRetriesCount`, лимит перезахватов, backoff для singleton | Атрибут автоматических retry, экспоненциальный по умолчанию | Инструкции misfire, вручную | Макс. количество доставок, затем DLQ |
| Отложенный запуск | `ToSleep(delay)` | `Schedule(..., delay)` | Триггеры | Scheduled сообщения |
| Периодические (recurring) | Singleton, который засыпает | `RecurringJob.AddOrUpdate(cron)` | Cron-триггеры (самые мощные) | Не встроено |
| Fairness | Fairness хэш | Отдельные именованные очереди | Нет | Сессии / группы сообщений FIFO |
| Canary | Встроено через `TierKey` | Нет | Нет | Отдельные очереди/подписки |
| Состояние прогресса | В документе таски | Аргументы джоба иммутабельны; стейт нужно хранить отдельно | `JobDataMap` | Сообщение иммутабельно |
| Транзакционный enqueue с бизнес-данными | Да (в той же Mongo) | Да, при SQL-хранилище в той же БД | С JDBC store | Нет (dual write, нужен outbox) |

Сбалансированный ответ на интервью: «Для .NET-сервиса с SQL Server отличным выбором по умолчанию будет Hangfire. Для строгих расписаний и календарей — Quartz. Для межсервисного взаимодействия в облачных масштабах — managed-очередь вместе с outbox. В Smartcat мы используем очередь поверх Mongo, потому что Mongo — это наше основное хранилище. Это дает нам транзакционный enqueue, task-as-state и встроенные fairness и canary».

---

## В Smartcat: быстрая карта

| Тема | Где посмотреть |
|---|---|
| Ordinary task, менеджер с уникальным partial индексом, флаг отмены | `project-tasks-service/src/AssignmentTemplates.Module/TaskProcessing/ApplyAssignmentTemplate/*` |
| Singleton с продлением lease | `project-tasks-service/src/ProjectTasks.Module/TaskProcessing/DeadlineNotificationProcessor.cs` |
| Singleton-свиперы | `ProjectTasks.Module/TaskProcessing/ScopeProgressSweepProcessor.cs`, `ProjectTaskSummarySweepProcessor.cs` |
| Singleton-селектор + воркеры в виде Ordinary task | `ProjectTasks.Module/TaskProcessing/CancelBrokenAcceptedInvitations/*` |
| Конфиг процессора | `project-tasks-service/.configurations/common.json` (`runDelay`, `maxTasks`, `maxRetriesCount`) |
| Fairness хэш | `smartcat/Features/Cat/Core.Contract/DocumentExport/TaskEntities/ExportDocumentAsyncTask.cs`, `QACheck/*` |
| Sticky tasks | `smartcat/Features/Cat/Core.Contract/DocumentProcessing/TaskEntities/DisassembleSourceFileTask.cs`, `Core.Cat.Module/DocumentProcessing/TaskManagers/ImportSourceFileToStringsTableTasksManager.cs` |
| Процессоры Ordinary task в монолите | `smartcat/Features/Cat/DocumentProcessing.TaskModule/*` |

Чек-лист для код-ревью (из чеклиста код-ревью в Smartcat): каждый путь выполнения завершается или уходит в reschedule; выбран правильный тип таски; установлен fairness хэш, если таска может перегрузить тенанта; установлен `TierKey` для постепенного rollout; настроена retry-политика для транзитных ошибок; изменения модели обратно совместимы (backward compatible); индексы присутствуют.
## Уголок интервью

### Ты на месте кандидата

**1. Как бы ты запустил долгую задачу экспорта в ASP.NET Core сервисе?**
Хороший ответ включает:
- Не в рамках HTTP-запроса; и не просто в in-memory очереди.
- Durable queue (в БД, Hangfire или брокер) с lease, retry и состоянием (state).
- Checkpoints для прогресса, явное конечное состояние и способ отслеживать зависшие задачи.

**2. Что произойдет, если worker pod упадет прямо посередине выполнения задачи?**
Хороший ответ включает:
- Истекает lease (`upTime`); другой worker делает recapture задачи.
- Растет `RecaptureCount`; есть лимит, чтобы останавливать poison tasks.
- Шаг может выполниться дважды, поэтому он должен быть идемпотентным и сохранять checkpoints.

**3. Почему ни в коем случае нельзя менять задачу, не сделав ей capture?**
Хороший ответ включает:
- Какой-то worker может сейчас держать задачу; возникает состояние гонки (read-modify-write).
- Потерянные апдейты (lost updates), или же закрытая задача внезапно оживает.
- Внешние акторы ставят флаг, который читает обработчик; обработчик сам управляет переходами состояний.

**4. В чем разница между Ordinary, Singleton и Sticky задачами?**
Хороший ответ включает:
- Ordinary task: много задач, по умолчанию, есть fairness и canary.
- Singleton task: одна на имя, для расписаний или подчистки, есть экспоненциальный backoff, без fairness.
- Sticky task: affinity к локальному состоянию, приоритет own/new/expired, никогда не требуются для корректности алгоритма.

**5. Что такое fairness hash и когда он нужен?**
Хороший ответ включает:
- Проблема noisy neighbour; round-robin по группам вместо FIFO.
- Tenant в качестве первого ключа; составные ключи.
- `UseFairOrder` требует индекса; включать нужно в две фазы.

**6. Как работает canary deploy для задач?**
Хороший ответ включает:
- `IsCanary` вычисляется при вставке из `TierKey` с помощью `ITaskTierDefiner`.
- Canary pod-ы делают capture только для canary задач.
- Аккаунт в качестве `TierKey` для консистентности в рамках клиента; сам `TierKey` не хранится.
- Стабильное хеширование (stable hashing) между pod-ами.

**7. Объясни экспоненциальный backoff. Зачем нужен jitter?**
Хороший ответ включает:
- Задержка растет с определенным множителем, есть лимит; нужно знать формулу.
- Защищает зависимость, которая сейчас восстанавливается от нагрузки.
- Jitter размазывает retry, чтобы worker-ы не ломились всем скопом в один и тот же момент.

**8. Как убедиться, что на одну сущность существует только одна задача?**
Хороший ответ включает:
- Уникальный (или частичный) индекс по ключу сущности, перехват ошибки duplicate key.
- Никаких "проверил, потом вставил" (TOCTOU).
- Частичный фильтр (partial filter), чтобы разрешить новую задачу после завершения старой.

**9. Как безопасно поменять модель задачи?**
Хороший ответ включает:
- Старые задачи все еще лежат в очереди; старый и новый код работают одновременно.
- Опциональные поля, чтение обоих имен полей, создание новой коллекции при смене типа.
- Новый код должен уметь продолжать задачи, запущенные старым кодом.

**10. Какое состояние не должно жить в памяти обработчика (processor)?**
Хороший ответ включает:
- Прогресс, set-ы для дедупликации, кеши для принятия решений, локальные файлы, статика.
- Нестабильные хеш-коды и object identities.

**11. Hangfire vs Quartz vs облачная очередь vs твоя собственная очередь на Mongo?**
Хороший ответ включает:
- Сначала собираем требования: надежность (durability), retry, расписания, fairness, наблюдаемость (visibility), транзакционное добавление в очередь.
- Сильные стороны каждого инструмента (смотри таблицу сравнения).

**12. Очередь растет. Как будешь расследовать?**
Хороший ответ включает:
- Глубина готовых к выполнению задач и их возраст; возможно, один аккаунт флудит (сделать group by account); включен или выключен fairness.
- Рейт recapture и счетчик manual задач; количество worker-ов и `maxTasks`; тормозящая зависимость.
- Отсутствующий индекс на запросе capture.

### Ты на месте интервьюера

**О чем спрашивать:** "Спроектируй обработку для 'экспорта проекта в ZIP'. Проекты могут содержать по 50 000 документов. Сервис крутится на 6 pod-ах и на него проходит deploy по несколько раз на дню." А затем набрасывай условия: "один pod умирает прямо посередине процесса", "один клиент запускает 3 000 экспортов", "API хранилища отдает 503 в течение 20 минут", "мы хотим попробовать новую ZIP-библиотеку на 5% клиентов".

**Вопросы на глубину:**
- "Где живет прогресс? Что с ним случится, если убить pod?"
- "Какой длины у тебя lease, и что если один батч займет больше времени?"
- "Твой шаг загрузил файл, а затем pod умер, и ты не успел пометить его как done. Что дальше?"
- "Как canary понимает, что клиент X попал в эти 5%? Это решение одинаково на всех pod-ах?"
- "Ты меняешь размер батча в новой версии. Что произойдет с задачами, которые были запущены старой версией?"
- "Саппорт хочет отменить один экспорт. Что конкретно пишет эндпоинт отмены?"

**Зеленые флаги:**
- Сам заводит речь о lease и recapture без подсказок.
- Разделяет планировщик (Singleton task) и саму работу (Ordinary tasks).
- Задумывается о fairness для tenant-ов и консистентности canary для конкретного клиента.
- Делает шаги идемпотентными, используя checkpoints и уникальные ключи.
- Упоминает мониторинг: зависшие задачи, manual задачи, причины (reasons), владельцы (owners).

**Красные флаги:**
- Использует `Task.Run` или in-memory `Channel` для критичной для бизнеса работы.
- "Возьмем distributed lock на всю задачу целиком", при этом вообще не думая об истечении lease.
- Отмена, которая просто пишет напрямую `state = Closed`.
- Retry без лимита или без классификации ошибок.
- Использование `GetHashCode()` для роутинга между pod-ами.

**Критерии оценки:**

| Уровень | Сигналы |
|---|---|
| Junior | Называет `BackgroundService` или Hangfire; не думает о сценариях падения. |
| Senior | Durable queue, lease и retry, явный state machine, идемпотентные шаги, правильный тип задачи, индексы. |
| Staff | Добавляет архитектуру с fairness и canary, думает о совместимости моделей между версиями, знает о ловушках при работе с несколькими pod-ами (хеширование, кеши), лимитах для poison tasks, мониторинге и ownership, а также умеет сравнивать инструменты исходя из требований. |

---
## Упражнения

1. **Найди баг.** Админский эндпоинт делает retry ручной задачи с помощью:
   `var t = await _collection.Find(x => x.Id == id).FirstAsync(); t.State = TaskState.Sleep; t.RetriesCount = 0; await _collection.ReplaceOneAsync(x => x.Id == id, t);`.
   Что может пойти не так, и как это должно работать?
2. **Выбери тип.** Для каждого случая выбери Ordinary, Singleton или Sticky и объясни почему: (a) ночная очистка
   просроченных invitations; (b) QA-проверка на каждый документ; (c) импорт большого исходного файла, который скачивается
   на локальный диск и парсится в несколько шагов.
3. **Fairness.** Один аккаунт вставляет 20 000 задач `ExportDocumentAsyncTask`. Остальные жалуются. Опиши,
   как включить fair ordering на "живой" коллекции от релиза к релизу.
4. **Баг в canary.** Коллега пишет tier definer с помощью `Math.Abs(accountId.ToString().GetHashCode()) % 100`.
   Объясни, в чём баг, и напиши тест, который бы его поймал.
5. **Идемпотентный шаг.** Задача рассылает пачку invitations за итерацию, а затем вызывает
   `ToSleep`. Покажи, как сделать так, чтобы итерацию было безопасно повторить после падения (crash).
6. **Совместимость.** Ты добавляешь `[BsonElement("format")] public ExportFormat Format { get; set; }` в
   существующую задачу, и новый процессор делает по ней switch. Что произойдет с задачами, которые уже лежат в очереди, и
   как это исправить?

<details>
<summary>Ответы</summary>

1. Задачу может захватить worker (к моменту выполнения replace она может даже перестать быть `Manual`).
   `ReplaceOne` перезаписывает документ целиком, включая capture key и прогресс worker-а, и создает состояние гонки (race)
   с переходом (transition) worker-а. Используй API менеджера для перехода с фильтрацией по ожидаемому состоянию
   (`state = Manual`) как одно атомарное обновление только нужных полей. В библиотеке есть метод для перевода
   приостановленных задач обратно в `Sleep` с опциональным условием; используй API платформы, а не сырой replace.
2. (a) Singleton, который спит до следующей ночи, или Singleton-селектор, который создает Ordinary задачи, если
   объем работы большой. (b) Ordinary, с fairness по аккаунту (в монолите `QACheckDocumentAsyncTask`
   проставляет fairness hash). (c) Sticky, потому что локальный файл дорого скачивать заново; при этом задача должна
   всё равно корректно отработать после `StickTimeout` на другом worker-е (скачать файл ещё раз).
3. Релиз 1: вызывать `SetCompoundFairnessHash(AccountId)` для новых задач; миграция "before" создает
   `IDX_State_FairnessHash_UpTime`; опционально делаем бэкфилл хэша для задач в очереди. Релиз 2: включаем
   `UseFairOrder = true`. Проверяем запросом "какой аккаунт флудит в очередь" и метрикой задержки захвата (capture latency).
4. `string.GetHashCode()` рандомизируется на процесс, поэтому поды (pods) разойдутся во мнениях о tier аккаунта. Задачи одного
   аккаунта, вставленные разными подами, получат разные значения `IsCanary`. Тест: вычислить бакет в дочернем
   процессе (`Process.Start` небольшой утилиты, или тест, который запускает tier definer в двух процессах) и проверить
   их на равенство; либо проверить, что бакет равен известной константе для фиксированного ключа, что обязательно упадет
   с рандомизированным хэшем. Исправление: MD5/XxHash от UTF-8 байтов.
5. Перед отправкой прочитай, кто уже получил invitations для этой задачи, и пропусти их; полагайся на уникальный индекс по
   (projectTask, supplier) и считай duplicate key успехом; запиши `NextIteration + 1` и переход в sleep в
   одной транзакции (transition). Тогда при повторе отправятся только недостающие invitations.
6. В старых документах нет `format`, поэтому он десериализуется как дефолтное значение enum (0). Если 0 — это реальное значение, старые
   задачи молча его используют; если процессор падает на неизвестных значениях, они упадут (fail), сделают retry и уйдут в Manual.
   Исправление: сделать поле nullable (`ExportFormat?`) с `BsonIgnoreIfNull`, считать `null` старым поведением и
   убирать этот fallback только после того, как в очереди не останется старых задач.

</details>

---

## Итоги

- Фоновой бизнес-логике нужна надежная (durable) очередь с арендами (leases), retry-ями и видимым состоянием; in-memory
  очередь теряет работу на каждый deploy.
- Smartcat использует очередь на базе Mongo: транзакционное добавление (enqueue), документ задачи хранит прогресс, fairness
  и canary встроены из коробки.
- Состояния: Sleep 0, InProgress 1, Closed 2, Manual 3, Suspended 4, ManualKnownIssue 5. Любой путь в процессоре
  заканчивается явным переходом (transition) с понятной причиной.
- Захват (capture) — это аренда (`captureKey`, `upTime`). Продлевай её для долгой работы; после падения (crash) задачу перехватывает
  другой worker; `RecaptureCount` останавливает "отравленные" задачи (poison tasks).
- Никогда не изменяй задачу, не захватив её. Внешние акторы ставят флаг, который затем читает процессор.
- Ordinary — тип по умолчанию; Singleton — это одна задача на имя с экспоненциальным backoff; Sticky добавляет worker
  affinity как оптимизацию.
- Fairness hash не дает шумному тенанту (noisy tenant) заморить голодом остальных; включай `UseFairOrder` только после того, как индекс
  и хэши созданы. Никогда не используй на Singleton-задачах.
- Canary: `IsCanary` проставляется при вставке на основе `TierKey` (не сохраняется в базу); используй аккаунт в качестве `TierKey` и
  стабильный хэш.
- Задачи работают по модели at-least-once: делай checkpoint, делай шаги идемпотентными, используй уникальные индексы вместо check-then-insert.
- Модель задачи — это персистентный контракт: старый и новый код читают одни и те же документы во время deploy-ев и canary.

Anki колода: anki/08-background-tasks.txt
