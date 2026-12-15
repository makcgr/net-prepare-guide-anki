<!-- src-sha256: 6d1bdc99f082 -->
# 07. Domain events, паттерн outbox и Kafka

## Почему эта глава важна

Почти на каждом backend-собеседовании на senior-позицию есть часть про распределенные системы (distributed systems). Вопросы звучат просто: «Как опубликовать событие после сохранения заказа?» или «Что будет, если consumer упадет?». Но честные ответы совсем не просты. Они затрагивают проблему dual-write, доставку at-least-once, идемпотентность, ordering и dead letter queues (DLQ). Интервьюеры задают эти вопросы, чтобы понять, эксплуатировал ли ты реальную event-driven систему или только читал о ней.

В Smartcat это повседневная работа. Сервисы вроде Project Tasks (PTS), Work Orders (WOS) и монолит общаются друг с другом в основном через события в Kafka. Ошибочный `Set` вместо `PushEach`, или неидемпотентный обработчик, и вот ты уже получаешь потерянные или задвоенные бизнес-действия в production.

## Что ты сможешь делать

- Объяснять, почему события разделяют bounded contexts, и в каких случаях событие — это неподходящий инструмент.
- Объяснять проблему dual-write и показывать, как паттерн outbox ее решает, включая его ограничения.
- Писать domain event для Smartcat, сущность, которая его порождает, и репозиторий, который безопасно его сохраняет.
- Отвечать на вопросы по Kafka, которые всегда задают на собеседованиях: партиции, ключи, ordering, consumer groups, offsets, rebalancing, retention и delivery semantics.
- Проектировать идемпотентные обработчики, политику retry и стратегию DLQ, а также объяснять, как их мониторить.
- Развивать контракт события, не ломая consumer-ов, и проектировать сагу с правильной компенсацией.

---

## 1. Зачем нужны события

### Концепция

**Domain event** — это факт о том, что уже произошло в домене:
`ProjectTaskStatusChanged`, `IndividualAssignmentCreated`, `UserDeleted`. Оно называется в прошедшем времени. Это не запрос («пожалуйста, сделай X»). Запрос — это **command** (команда).

Разница имеет значение:

| | Command | Event |
|---|---|---|
| Смысл | «Сделай это» | «Это произошло» |
| Количество получателей | Ровно один владелец | Ноль, один или много |
| Можно ли отклонить | Да | Нет, это уже свершившийся факт |
| Связанность (Coupling) | Отправитель знает получателя | Отправитель не знает, кто его слушает |
| Типичный транспорт | HTTP-вызов, задача в очереди | Kafka topic |

### Зачем

События дают тебе три вида слабой связанности (decoupling):

1. **Логическое разделение между bounded contexts.** PTS публикует `ProjectTaskStatusChanged`. Он не знает, что уведомления, биллинг и поиск реагируют на это. Новому consumer-у не нужны изменения в PTS.
   (Bounded contexts подробно разбираются в главе 06 «Архитектурные паттерны в Smartcat».)
2. **Временнóе разделение (temporal decoupling).** Consumer может лежать десять минут. События просто будут ждать в Kafka. В случае синхронного HTTP-вызова producer бы упал или потребовал бы собственной логики retry.
3. **Read models.** Сервис может хранить собственную копию нужных ему данных, построенную на основе событий. Например, PTS публикует `ProjectTaskSummaryChanged`, чтобы consumer-ы могли показывать статусы «overdue / unassigned / stalled» без необходимости делать запрос в PTS для каждого проекта в списке.

Есть два стиля полезной нагрузки (payload) у событий:

- **Notification event**: только id. «Задача 42 изменилась». Consumer делает обратный вызов (callback), чтобы получить данные. События получаются маленькими, но возникает дополнительная нагрузка на producer-а и состояние гонки (race condition): данные могут снова измениться до того, как произойдет вызов.
- **Event-carried state transfer**: событие несет в себе данные, которые нужны consumer-ам. События большего размера, зато consumer-ы могут строить read models без обратных вызовов. Большинство событий в контрактах Smartcat именно такого типа.

### Пример на C#

```csharp
[MqEvent("Project.TaskSummaryChanged", nameof(OrderGroupKey))]
public class ProjectTaskSummaryChanged : EventWithIdempotencyKeyBase
{
    public ProjectTaskSummaryChanged(Guid projectId, Guid accountId, int openTaskCount, DateTime computedAt)
    {
        OrderGroupKey = projectId.ToString();
        ProjectId = projectId;
        AccountId = accountId;
        OpenTaskCount = openTaskCount;
        ComputedAt = computedAt;
    }

    public string OrderGroupKey { get; set; }
    public Guid ProjectId { get; set; }
    public Guid AccountId { get; set; }
    public int OpenTaskCount { get; set; }

    /// <summary>A consumer that already holds a newer summary ignores this one</summary>
    public DateTime ComputedAt { get; set; }
}
```

Это сокращенная форма реального события из
`project-tasks-service/src/Contracts.Events/Projects/ProjectTaskSummaryChanged.cs`.

### Когда событие — неподходящий инструмент

- Вызывающей стороне нужен ответ прямо сейчас («разрешен ли доступ этому пользователю?»). Используй запрос (HTTP/gRPC).
- Действие должно произойти ровно один раз, и вызывающая сторона должна знать, если оно упало (например, списание с карты). Используй command с явным результатом или задачу со стейт-машиной (см. главу 08 про фоновый процессинг задач).
- Тебе нужен строгий инвариант (strong invariant) между двумя сервисами в один момент времени. События дают только eventual consistency. Если тебе необходим инвариант, то, скорее всего, эти два куска данных принадлежат одному bounded context.

**Частая ошибка:** называть command как событие. `SendInvoiceEmailEvent` — это замаскированный command. У него есть ровно один ожидаемый получатель, и producer от него зависит. Назови это фактом (`InvoiceIssued`), и пусть email-сервис сам решает, что делать.

**Совет:** на собеседовании скажи: «события — это факты в прошедшем времени; команды (commands) — это запросы с одним владельцем». Это короткая фраза, которая показывает, что ты понимаешь разницу.

---

## 2. Проблема dual-write

### Концепция

Тебе нужно изменить данные в базе и заодно сообщить миру об этом изменении. Это две разные системы: MongoDB и Kafka. Между ними нет общей транзакции.

```csharp
// BAD: dual write
public async Task CompleteTask(ProjectTask task)
{
    task.Complete();
    await _repository.Save(task);                            // 1. write to MongoDB
    await _producer.Publish(new ProjectTaskCompleted(task.Id)); // 2. write to Kafka
}
```

### Почему это не работает

При любом порядке этих двух записей есть окно для сбоя (failure window):

| Порядок | Точка сбоя | Результат |
|---|---|---|
| Сохранение, затем публикация | После сохранения, но до публикации (под убит, Kafka лежит) | Данные изменились, событие **потеряно** навсегда. Consumer-ы никогда о нем не узнают. |
| Публикация, затем сохранение | После публикации, но до сохранения (ошибка БД, конфликт) | Событие опубликовано для изменения, которого **никогда не было**. |
| Сохранение, публикация, retry при ошибке | Публикация отвалилась по timeout, но на самом деле прошла успешно | Событие опубликовано **дважды**. |

Рестарта пода во время deploy достаточно, чтобы попасть в первую строку. И это не редкий случай. В системе с тысячами записей в минуту это происходит каждый день.

### Почему не распределенная транзакция

- Two-phase commit (2PC — протокол, в котором координатор просит каждого участника сделать «prepare», а затем «commit») не поддерживается между MongoDB и Kafka.
- Транзакции в Kafka существуют, но они покрывают только запись в саму Kafka и consumer offsets. Они не включают в себя твою запись в MongoDB.
- К тому же 2PC удерживает блокировки (locks) сразу в нескольких системах и делает так, что самая медленная система определяет твой latency.

Отраслевой стандарт ответа звучит так: **запиши событие в ту же базу данных, в той же атомарной операции, что и изменение состояния, а опубликуй его позже.** Это и есть паттерн outbox.

**Частая ошибка:** «Я оберну это в `try/catch` и опубликую еще раз». Retry не поможет, если процесс будет убит. Событие живет только в памяти, поэтому оно просто исчезнет.

**Совет:** когда интервьюер спрашивает «как опубликовать событие после сохранения?», начни ответ со слов «это проблема dual-write». Затем объясни таблицу сбоев. А после этого — паттерн outbox.

---
## 3. Паттерн outbox

### Концепция

1. В той же атомарной записи, которая меняет сущность (entity), сохраняй и событие (тот самый outbox).
2. Отдельный **relay** (его ещё называют pump или outbox-процессор) читает сохранённые события, паблишит их в Kafka, а затем удаляет из outbox.

```mermaid
sequenceDiagram
    participant API as Service code
    participant DB as MongoDB (entity + outbox)
    participant Relay as Outbox relay
    participant K as Kafka
    participant C as Consumer

    API->>DB: UpdateOne: $set state + $push event (one atomic write)
    DB-->>API: ack
    loop every few ms
        Relay->>DB: find documents with pending events (index on mqEvents.rev)
        DB-->>Relay: events ordered by revision
        Relay->>K: produce(key = orderGroupKey, payload)
        K-->>Relay: ack (acks=all)
        Relay->>DB: remove published events
    end
    K-->>C: deliver (at-least-once)
    C->>C: idempotency check, handle, commit offset
```

### Почему это работает

- Изменение стейта и событие — это **одна запись** (write) в один документ, поэтому они атомарны. Либо сохранится всё, либо ничего. Никаких потерянных или фантомных событий.
- Relay может упасть в любой момент. Худший сценарий: он отправил событие в Kafka и упал до того, как удалил его из outbox. После рестарта он отправит его снова. Так что outbox даёт тебе гарантию паблишинга **at-least-once**, и никогда "at-most-once".
- Именно поэтому каждый консьюмер должен быть идемпотентным (раздел 8). Outbox и идемпотентные консьюмеры — это один паттерн. Одно не может существовать без другого.

### Варианты, которые нужно знать

| Вариант | Как работает | Трейд-офф |
|---|---|---|
| Polling outbox (Smartcat) | Relay поллит коллекцию по индексу | Простой, нужен индекс, есть небольшая задержка при поллинге |
| Отдельная коллекция outbox | Событие пишется в коллекцию `outbox` внутри транзакции БД | Требует транзакций для нескольких документов (multi-document transactions) |
| Change Data Capture (CDC) | Тула читает лог БД (Debezium, Mongo change streams) | Никакого поллинга, но нужно больше инфраструктуры |
| Listen to yourself | Сначала паблишишь, а стейт обновляешь в своём же консьюмере | Обновление стейта становится асинхронным и для писателя |

**Частая ошибка:** думать, что outbox даёт exactly-once delivery. Он даёт только at-least-once publishing. Эффект exactly-once — это то, что ты строишь в самом консьюмере с помощью идемпотентности.

**Совет:** называй всю цепочку: «атомарная запись стейта и события, relay с at-least-once, идемпотентный консьюмер». Именно такой ответ ждут интервьюеры.

---

## 4. Outbox в Smartcat

**В Smartcat**: outbox работает через платформенную библиотеку `Smartcat.DomainEvents`. Тебе не нужно писать relay самому. Просто следуй четырём правилам.

### Правило 1. Сущность наследует `DomainEntity` и создаёт события через `AddEvents`

`DomainEntity` хранит список новых событий. В MongoDB они лежат в поле-массиве `mqEvents` в том же самом документе. В C# это свойство `NewEvents`.

```csharp
[CollectionName("AssignmentTemplates")]
internal class AssignmentTemplate : DomainEntity
{
    public Guid Id { get; private set; }
    public Guid AccountId { get; private set; }
    public bool IsDeleted { get; private set; }

    public bool TryMarkDeleted()
    {
        if (IsDeleted)
            return false;

        IsDeleted = true;
        AddEvents(new AssignmentTemplateDeleted(Id, AccountId));
        return true;
    }
}
```

Это очень похоже на `project-tasks-service/src/AssignmentTemplates.Module/DAL/Schema/AssignmentTemplate.cs`. Обрати внимание на дизайн: сущность генерирует событие в том же методе, который меняет её стейт. Ты не сможешь забыть про событие или сгенерировать его без изменения стейта.

### Правило 2. Репозиторий добавляет события через `PushEach`, и никогда через `Set`

```csharp
// BAD: overwrites the array
var update = Builders<ProjectTask>.Update
    .Set(t => t.Status, task.Status)
    .Set(t => t.NewEvents, task.NewEvents);

// GOOD: appends atomically
var update = Builders<ProjectTask>.Update
    .Set(t => t.Status, task.Status)
    .PushEach(t => t.NewEvents, task.NewEvents);

await _collection.UpdateOneAsync(t => t.Id == task.Id, update, cancellationToken: ct);
```

Почему `Set` теряет события: два писателя (writers) загружают один и тот же документ. Писатель A добавляет событие E1, писатель B добавляет событие E2. У каждого писателя в памяти `NewEvents` содержит только его собственное событие. С `Set` запись B полностью заменяет массив, поэтому E1 исчезает, даже если relay ещё не успел его отправить. Кроме того, если relay запаблишил и удалил какие-то события в промежутке между твоим чтением и записью, `Set` может вернуть уже опубликованные события. Оператор `$push` вместе с `$each` добавляет (appends) элементы к тому, что лежит в базе прямо в момент записи, так что оба события выживут.

**В Smartcat** репозитории PTS добавляют второе предупреждение в комментариях к коду (`project-tasks-service/src/ProjectTasks.Module/DAL/ProjectTaskRepository.cs`): всегда пушь именно собственные `NewEvents` сущности, так как это обёрнутые «сохранённые события» (stored events), которые содержат **ревизию** (revision) для сортировки в outbox. Если ты запушишь голый объект события, в нём не будет ревизии, и relay не сможет его прочитать, поэтому ничего не доставится. Ни эксепшена, ни лога. Событие просто никогда не покинет базу данных.

### Правило 3. На коллекции есть индекс для outbox

```javascript
// partial index: holds only documents with pending events
{ "mqEvents.rev": 1 }
// partialFilterExpression: { "mqEvents.rev": { "$exists": true } }
```

Relay поллит коллекцию с помощью `Filter.Exists("mqEvents.rev")`. Без индекса каждый поллинг будет делать full collection scan по многу раз в секунду. Так как этот индекс частичный (partial), в состоянии покоя он почти пустой. Он практически ничего не стоит. Нейминг: новые индексы используют префиксы `IDX_` (неуникальные) или `UDX_` (уникальные); старые имена `IX_` нужно сохранять, чтобы избежать их перестроения (rebuild) (смотри главу 02, Code style, и главу 09, Модели MongoDB, индексы и безопасные миграции). Реальный пример — миграция `project-tasks-service/src/Migrations/Migration-2026-1/Before/CreateAssignmentTemplateOutboxIndex.cs`.

### Правило 4. Репозиторий зарегистрирован как `IOutboxEventRepository`

```csharp
services.AddSingleton<IOutboxEventRepository, ProjectTaskRepository>();
services.AddSingleton<IOutboxEventRepository, AssignmentRepository>();
```

Каждый из них имеет уникальный `Name` и реализует `GetEvents(limit)`. Если ты забудешь про регистрацию, события будут сохраняться, но никогда не будут паблишиться.

### Два поколения outbox

**В Smartcat** ты встретишь оба:

| | Встроенный outbox (`DomainEntity`) | Отдельный outbox (`OutboxEventRepositoryV2`) |
|---|---|---|
| Где живут события | Массив `mqEvents` внутри документа сущности | Отдельная коллекция outbox |
| Откуда атомарность | Атомарный апдейт одного документа | Транзакция MongoDB для нескольких документов |
| Паттерн записи | `PushEach(x => x.NewEvents, ...)` | `WithTransaction(session => { insert/update; AddEvents(session, events); })` |
| Пример | `ProjectTaskRepository`, `AssignmentTemplateRepository` | `ScopeRepository`, `ProjectTaskTagRepository` |

```csharp
public async Task Insert(Scope scope, CancellationToken ct = default)
{
    await _collection.WithTransaction(async session =>
    {
        await _collection.InsertOneAsync(session, scope, cancellationToken: ct);
        await AddEvents(session, scope.NewEvents);
    }, ct: ct);
}
```

Вторая форма полезна, когда одна доменная операция меняет много документов, или когда событие не принадлежит какой-то одной сущности (например, событие "deleted" для документа, который ты удаляешь).

**Частые ошибки (В Smartcat):**

- `Set` для `NewEvents` вместо `PushEach`.
- Сущность не наследует `DomainEntity`, поэтому поля `mqEvents` нет.
- Нет частичного индекса `mqEvents.rev`, из-а чего relay сканирует всю коллекцию.
- Событие запушено как голый объект, без обёртки сохранённого события (stored-event envelope).
- Цикл из вызовов `UpdateOneAsync` для одной бизнес-операции, с событиями на каждый вызов. Это ломает атомарность (review rule A22, multi-document mutation without atomicity). Используй один апдейт, `UpdateMany` с фильтрами массивов или транзакцию.

**Совет:** на код-ревью ищи в diff вызов `.Set(` рядом с `NewEvents`. Это самая быстрая и полезная проверка в merge request с событиями.
## 5. `MqEventAttribute` и контракты событий

### Концепция

В Smartcat каждый класс события Kafka имеет `[MqEvent(discriminator, orderGroupProperty)]`:

- `discriminator`: уникальное, стабильное имя типа события, например `"IndividualAssignment.Created"`. Сторона consumer маршрутизирует по этой строке, а не по имени класса C#.
- `orderGroupProperty`: имя свойства, значение которого становится **ключом сообщения** Kafka. Сообщения с одинаковым ключом попадают в одну партицию, поэтому они обрабатываются по порядку.
- `obsolete`: опциональный флаг, который помечает событие как устаревшее.

```csharp
[MqEvent("IndividualAssignment.Created", nameof(OrderGroupKey))]
public class IndividualAssignmentCreated : EventWithIdempotencyKeyBase
{
    public IndividualAssignmentCreated(Guid id, Guid projectTaskId, Guid accountId)
    {
        Id = id;
        OrderGroupKey = id.ToString();
        ProjectTaskId = projectTaskId;
        AccountId = accountId;
    }

    public string OrderGroupKey { get; set; }
    public Guid Id { get; set; }
    public Guid ProjectTaskId { get; set; }
    public Guid AccountId { get; set; }
}
```

`EventWithIdempotencyKeyBase` генерирует уникальный id события. Идемпотентные обработчики используют его как ключ дедупликации (раздел 8).

### Зачем

- Без этого атрибута нет информации для маршрутизации и нет ключа сортировки. Событие нельзя корректно опубликовать.
- Discriminator — это часть публичного контракта. Если ты его переименуешь, каждый consumer, который маршрутизирует по старому имени, молча перестанет получать событие. В PTS есть тест, который это фиксирует (`project-tasks-service/src/Tests/Events/ProjectStatusChangedContractTests.cs`):

```csharp
[Test]
public void Should_route_on_the_unchanged_event_discriminator()
{
    // Arrange
    var type = typeof(ProjectStatusChanged);

    // Act
    var attribute = type.GetCustomAttribute<MqEventAttribute>();

    // Assert
    Assert.That(attribute, Is.Not.Null);
    Assert.That(attribute.Discriminator, Is.EqualTo("ProjectStatus.Changed"));
}
```

(Чтение атрибута — это проверка структуры, а не рефлексия в приватные члены, поэтому в тестах это нормально.)

**Частая ошибка:** выбирать ключ сортировки по привычке (`AccountId`), не подумав. Тогда крупный аккаунт становится «горячей» партицией, и одно медленное событие для этого аккаунта блокирует все остальные его события (смотри раздел 10).

**Совет:** выбирай ключ сортировки как «наименьшую сущность, чьи события должны идти по порядку». Для событий assignment это id assignment. Для сводки проекта это id проекта.

---

## 6. Основы Kafka, которые спрашивают на собеседованиях

Тебе не нужно быть администратором Kafka. Тебе нужно уметь ясно объяснять эти термины и связывать их со своими архитектурными решениями.

### Словарь

| Термин | Что это | Почему это важно |
|---|---|---|
| Topic | Именованный лог сообщений | Один топик на семейство событий, например `user-events` |
| Partition | Одна упорядоченная часть топика, работающая только на добавление (append-only) | Порядок гарантируется **только внутри одной партиции** |
| Key | Значение, используемое для выбора партиции (хэш ключа по модулю количества партиций) | Одинаковый ключ — одинаковая партиция, отсюда порядок по ключу |
| Offset | Позиция сообщения в партиции | «Закладка» consumer-а |
| Consumer group | Набор consumer-ов, которые делят между собой работу над топиком | Каждая партиция достается одному consumer-у в группе |
| Commit | Сохранение offset для группы | Определяет, что будет доставлено повторно после падения (crash) |
| Rebalance | Перемещение партиций между consumer-ами в группе | Происходит при deploy, масштабировании, падении или медленном poll |
| Retention | Как долго Kafka хранит сообщения (по времени или размеру) | Определяет, как долго consumer может быть недоступен |
| Compaction | Kafka хранит только самое свежее сообщение для каждого ключа | Хорошо подходит для топиков «последнего состояния» |
| Replication factor | Количество копий каждой партиции на брокерах | Позволяет пережить потерю брокера |
| `acks=all` | Producer ждет все in-sync реплики | Нет потерь при падении брокера |

### Параллелизм

Внутри одной consumer group **максимальный параллелизм равен количеству партиций**. При 12 партициях и 20 подах, 8 подов будут простаивать для этого топика. При 12 партициях и 3 подах, каждый под читает 4 партиции. Ты не можешь легко уменьшить количество партиций позже, а добавление партиций меняет то, на какую партицию мапится ключ (поэтому порядок для существующих ключей может сломаться во время изменения). Выбирай количество с учетом будущего роста.

### Семантика доставки

| Семантика | Как ее получить | Риск |
|---|---|---|
| At-most-once | Сделать commit offset **до** обработки | При падении сообщение теряется |
| At-least-once | Сделать commit offset **после** обработки | При падении происходит повторная доставка, отсюда дубликаты |
| Exactly-once | Транзакции Kafka, только для Kafka-to-Kafka | Не покрывает сайд-эффекты в твоей базе данных или по HTTP |

В Smartcat и в большинстве реальных систем: at-least-once плюс идемпотентные обработчики. Это дает **эффект** exactly-once.

### Rebalance и `max.poll.interval`

Если consumer не делает poll в течение `max.poll.interval.ms`, Kafka считает его мертвым и отдает его партиции другому consumer-у. Медленный consumer при этом может все равно завершить свою работу, а новый владелец обработает те же самые сообщения заново. Это еще один источник дубликатов. Долгие обработчики должны либо стать быстрыми, либо выносить долгую работу в background task (глава 08) и только фиксировать намерение в обработчике.

### Конфигурация Smartcat

```json
{
  "kafka": {
    "producers": {
      "user-events": { "topic": "user-events", "partitions": 12, "replicationFactor": 3 }
    },
    "consumerSets": {
      "user-events-handler": {
        "topicTags": [ "user-events" ],
        "groupId": "my-service.user-events",
        "sessionTimeout": "0:0:10",
        "maxPollInterval": "0:5:0",
        "crashRecoveryInterval": "0:0:10",
        "partitionPauseInterval": "0:1:0",
        "enabled": true
      }
    }
  }
}
```

- `groupId` задается на каждый сервис и цель. Два сервиса с одинаковым group id будут **разделять** сообщения между собой, вместо того чтобы каждый получал их все. Это классический баг.
- `topicTags` может перечислять несколько топиков для одного обработчика. Тогда обработчик фильтрует по типу события, а не по топику.

**Частая ошибка:** «Kafka гарантирует порядок». Только в рамках партиции, и только если producer использует один и тот же ключ и не меняет порядок при retry (настройка идемпотентного producer-а защищает от этого).

**Совет:** когда спрашивают, «как масштабировать consumer-а?», отвечай: «добавлять поды вплоть до количества партиций; сверх этого — добавлять партиции или делать обработку каждого сообщения дешевле; проверять consumer lag».

---
## 7. Обработчики в Smartcat

### Концепция

В Smartcat Kafka-консьюмер — это **обработчик сообщений** (message handler), привязанный к **ConsumerSet** в конфигурации.

```csharp
public class UserEmailChangedHandler : IMessageHandler
{
    public MessageHandlerId Id => new("user-events-handler"); // must equal the ConsumerSet key

    public bool CanHandle(Message message) => true;

    public async Task Handle(Message message, CancellationToken ct = default)
    {
        var envelope = InboxContainer.Parse(message.Payload);
        if (envelope.Type != "user-email-changed")
            return;

        var evt = JsonConvert.DeserializeObject<UserEmailChangedEvent>(envelope.Message);
        await _emailService.SendConfirmation(evt.NewEmail, ct);
    }
}
```

### Ловушка с несовпадением ID обработчика

Ключ ConsumerSet в JSON (`"user-events-handler"`) и `MessageHandlerId Id` должны быть одной и той же строкой.
Связывание происходит в рантайме. Если они отличаются, билд зеленый и сервис запускается, а потом ты
получаешь `message handler user-events-handler not found`, и ни одно сообщение не обрабатывается. Твой lag
консьюмера растет, пока кто-нибудь это не заметит.

### Типизированные обработчики и Dispatcher

PTS использует конструкцию уровнем выше: несколько Dispatcher реализуют `IMessageHandler`, а бизнесовые
обработчики реализуют `IEventHandler<TEvent>`:

```csharp
internal class UserDeletedHandler : IEventHandler<UserDeleted>
{
    private readonly IAssignmentsEventHandlerService _service;

    public UserDeletedHandler(IAssignmentsEventHandlerService service) => _service = service;

    public Task Handle(UserDeleted eventValue, CancellationToken ct) =>
        _service.ProcessUserDeleted(eventValue, ct);

    public ResponsibleTeams ResponsibleTeams => ResponsibleTeams.AssignmentsExperience;
}
```

Регистрация живет в `project-tasks-service/src/ConsumerModule/Module.cs`. Комментарии в коде PTS описывают
реальную ловушку: `IEventHandler<>`, который никто не регистрирует, или тип события, отсутствующий в
списке Dispatcher (`LocalDomainEventsDispatcher.GetHandledEventTypes`) — это **ни ошибка компиляции, ни ошибка в рантайме**.
Обработчик просто никогда не вызывается, и read model протухает. PTS починили один из таких случаев,
собирая регистрации из списка интерфейсов самого обработчика.

### Батч-обработчики

Для высоконагруженных событий (например, прогресс сегментов) обработчик может принимать батч:

```csharp
public class SegmentsProgressBatchHandler : IMessageBatchHandler
{
    public MessageHandlerId Id => new("segments-progress-batch");

    public async Task Handle(IList<Message> messages, CancellationToken ct)
    {
        var latestPerDocument = messages
            .Select(m => Parse(m))
            .GroupBy(e => e.DocumentId)
            .Select(g => g.MaxBy(e => e.Version)!);

        await _progressService.Apply(latestPerDocument, ct);
    }
}
```

Зачем: один поход в базу на 500 сообщений вместо 500 походов, и ты можешь схлопнуть много
обновлений одной и той же сущности в одно. Цена: одно плохое сообщение может завалить весь батч, и
идемпотентность должна работать для каждого элемента, а не для батча в целом.

**Частая ошибка:** делать тяжелую работу (обработка файлов, внешние API-вызовы с длинными timeout) внутри
обработчика. Это превышает poll interval, вызывает ребалансировки и дубликаты. Зафиксируй намерение (создай
таску) и выходи.

**Совет:** на ревью открой конфиг и обработчик бок о бок и сравни ID символ за символом. Это занимает десять секунд.

---

## 8. Идемпотентные обработчики

### Концепция

Обработчик **идемпотентен**, когда двукратная обработка одного и того же сообщения дает тот же результат,
что и однократная. При доставке at-least-once дубликаты — это норма, а не исключение. Они берутся из:

- падения outbox relay после публикации, но до очистки;
- падения консьюмера после сайд-эффекта, но до commit оффсета;
- ребалансировок после медленного poll;
- ручного replay из DLQ.

### Техники

| Техника | Как это работает | Для чего подходит |
|---|---|---|
| Естественная идемпотентность | Операция идемпотентна по своей природе: `$set status = Completed`, upsert по id | Обновления состояния |
| Хранилище дедупликации | Сохранять (handlerName, eventId) с уникальным индексом; пропускать, если уже есть | Сайд-эффекты: письма, платежи, создание тасок |
| Проверка версии / таймстемпа | Игнорировать событие старше того состояния, которое у тебя хранится | Read models, события не по порядку |
| Уникальный бизнес-ключ | Уникальный индекс на том, что ты создаешь; перехват duplicate key | Создание сущностей или тасок |

### Smartcat: `SingleEventWithIdempotencyKeyProcessorBase`

```csharp
public class UserEmailChangedIdempotentHandler
    : SingleEventWithIdempotencyKeyProcessorBase<UserEmailChangedEvent>
{
    public UserEmailChangedIdempotentHandler(IMongoDatabase database)
        : base(database, "processedEvents.userEmailChanged", "user-email-changed-handler")
    {
    }

    protected override TimeSpan Ttl => TimeSpan.FromDays(7);

    protected override async Task HandleUnprocessed(
        IClientSessionHandle session,
        UserEmailChangedEvent evt,
        CancellationToken ct)
    {
        await _users.MarkEmailConfirmationSent(session, evt.UserId, ct);
    }
}
```

Как это работает:

1. Ищем (handlerName, eventId) в коллекции обработанных событий.
2. Если нашли — пропускаем.
3. Если не нашли, то в **одной транзакции MongoDB**: запускаем `HandleUnprocessed` с этой сессией и
   вставляем запись об успешной обработке.

Обязательные индексы для коллекции processed-events: уникальный `{ eventId: 1, handlerName: 1 }`
(`UDX_EventId_HandlerName`) и TTL-индекс на `{ expireTime: 1 }`. PTS оборачивает это в свой собственный базовый класс,
`project-tasks-service/src/ConsumerModule/EventWithIdempotencyHandler.cs`, с одной общей
коллекцией `ProcessedEvents`.

### Два тонких момента, которые обожают интервьюеры

1. **Используй сессию.** Гарантия работает только для записей, сделанных **через сессию**, переданную в
   `HandleUnprocessed`. Запись без сессии, HTTP-вызов или отправка письма — всё это находится вне
   транзакции. Если транзакция прервется после отправки письма, retry отправит второе письмо. Для
   внешних сайд-эффектов передавай event id как ключ идемпотентности во внешнюю систему, либо превращай
   сайд-эффект в таску, у которой есть свой собственный уникальный ключ.
2. **TTL — это компромисс.** Запись дедупликации протухает (по умолчанию через один день). Дубликат, который
   придет после TTL, будет обработан снова. Replay из DLQ после недельного инцидента могут оказаться старше,
   чем TTL. Выбирай TTL на основе самого длинного реалистичного окна для replay и делай бизнес-операцию
   естественно идемпотентной там, где это возможно.

### Проверка версии для read models

`ProjectTaskSummaryChanged` несет в себе `ComputedAt`, и его контракт гласит: "Консьюмер, у которого
есть более свежая сводка, должен проигнорировать эту". Это делает консьюмер идемпотентным и
защищенным от нарушения порядка (reordering):

```csharp
var filter = Builders<ProjectView>.Filter.Eq(v => v.Id, evt.ProjectId)
           & Builders<ProjectView>.Filter.Lt(v => v.ComputedAt, evt.ComputedAt);

var update = Builders<ProjectView>.Update
    .Set(v => v.OpenTaskCount, evt.OpenTaskCount)
    .Set(v => v.ComputedAt, evt.ComputedAt);

await _views.UpdateOneAsync(filter, update, cancellationToken: ct);
```

(Если view отсутствует, нужен upsert; с upsert и таким фильтром старое событие может словить duplicate key на
`_id`, который ты можешь перехватить и проигнорировать. Держи эту деталь в уме, если интервьюер спросит.)

**Частая ошибка:** "Проверить, обработано ли, затем обработать" без уникального индекса или транзакции. Два
консьюмера (во время ребалансировки) оба видят "not processed" и оба выполняются. Check-then-act без
атомарной защиты — это race (правило ревью A28 обсуждает ту же проблему TOCTOU для уникальных записей).

**Совет:** говори "дубликаты — это норма, поэтому идемпотентность — это требование, а не оптимизация".

---
## 9. Ошибки, retry и DLQ

### Три класса ошибок

| Ошибка | Пример | Что делать |
|---|---|---|
| Валидация (постоянная, плохое сообщение) | Неизвестное значение enum, нет обязательного поля, сущность никогда не будет существовать | Залогировать и **пропустить** (skip). Делать retry бесполезно. |
| Временная (transient, мир временно сломался) | Timeout, 503, выборы primary в Mongo | **Retry** с backoff, затем DLQ |
| Неизвестная / баг | `NullReferenceException` в твоем коде | **DLQ**, чтобы человек мог посмотреть, починить и сделать replay |

В Smartcat:

```csharp
if (!IsValid(evt))
    throw new ValidationException("Invalid payload");          // logged and skipped, no DLQ

if (!await _externalApi.IsAvailable(ct))
    throw new TransientException("External API unavailable"); // retried, then DLQ

// any other exception: DLQ
```

### DLQ в Smartcat

Dead letter queue (DLQ) — это место, где сообщения, которые не удалось обработать, ждут человека или replay.

DLQ в Smartcat — это не одна глобальная очередь. Она шардируется по ключу **(messageHandlerId, topicId, orderGroupKey)**:

- Когда хендлер падает с ошибкой, обертка (`DeadLetterQueueMessageHandler`) ловит ее и создает DLQ для этого ключа.
- **Последующие сообщения с тем же order group key попадают в ту же DLQ**, даже если они могли бы обработаться успешно.
- Сообщения с другими ключами продолжают идти как обычно.

Зачем: гарантия порядка. Если событие 1 для assignment A падает, а событие 2 для assignment A проходит успешно, стейт consumer будет "событие 2 применено без события 1". Удерживая все последующие события того же ключа позади упавшего, мы сохраняем порядок в рамках ключа. Блокируется только один ключ, а не вся партиция.

```mermaid
flowchart TD
    M[Message from Kafka] --> D{DLQ exists for handler + topic + orderGroupKey?}
    D -- yes --> Q[Append to that DLQ, keep order]
    D -- no --> H[Run handler]
    H -- success --> C[Commit offset]
    H -- ValidationException --> L[Log and skip] --> C
    H -- TransientException --> R{Retries left?}
    R -- yes --> W[Wait with backoff] --> H
    R -- no --> N[Create DLQ for this key]
    H -- other exception --> N
    N --> A[Alert responsible team]
    Q --> C
    N --> C
    A --> F[Human fixes cause, replays DLQ in offset order]
```

### Хранение и поля

```
messageQueues.dlq.v2            one DLQ task per (handler, topic, orderGroupKey)
messageQueues.dlq.v2.messages   failed and queued messages, with offsets
```

| Поле | Значение |
|---|---|
| `deadLetterQueueId.messageHandlerId` | Какой хендлер упал |
| `deadLetterQueueId.topicId` | Какой топик |
| `deadLetterQueueId.orderGroupKey` | Ключ Kafka, который заблокирован |
| `messageCount` | Сколько сообщений ждет в этой DLQ |
| `reason` | Причина первого падения |
| `responsibleTeams` | Кто получит алерт |
| `state` | Состояние таски DLQ; `2` означает закрыта |

Уникальный индекс: `{ deadLetterQueueId.messageHandlerId: 1, deadLetterQueueId.topicId: 1, deadLetterQueueId.orderGroupKey: 1 }`.

### Запросы для мониторинга

```javascript
// open DLQs
db["messageQueues.dlq.v2"].find({ "state": { "$ne": 2 } })

// DLQs of one handler
db["messageQueues.dlq.v2"].find({ "deadLetterQueueId.messageHandlerId": "user-events-handler" })

// total waiting messages per handler
db["messageQueues.dlq.v2"].aggregate([
  { "$group": { "_id": "$deadLetterQueueId.messageHandlerId", "total": { "$sum": "$messageCount" } } }
])

// messages of one key, in replay order
db["messageQueues.dlq.v2.messages"].find({
  "deadLetterQueueId.messageHandlerId": "user-events-handler",
  "deadLetterQueueId.orderGroupKey": "12345"
}).sort({ "message.offset": 1 })
```

### Алерты для ответственной команды

DLQ, в которую никто не смотрит — это медленная потеря данных. В Smartcat хендлер объявляет своего владельца, и исключения могут передавать его:

```csharp
catch (Exception e)
{
    throw new EventHandlerException(new[] { ResponsibleTeams.Integration }, e);
}
```

Хендлеры PTS переопределяют `ResponsibleTeams` (например, `ResponsibleTeams.WorkflowExperience`). Это значение попадает в запись DLQ, поэтому алерт уходит команде, которая может починить код, а не в общий канал.

**Частые ошибки:**

- Кидать базовый exception на плохой инпут. DLQ забивается сообщениями, которые никогда не обработаются успешно, и ключ блокируется навсегда.
- Ловить все exception и логировать их, «чтобы consumer не упал». Сообщение теряется молча.
- Считать каждый exception временным (transient) и делать retry бесконечно. Одно ядовитое сообщение (poison message) намертво блокирует ключ.
- Делать replay DLQ не в порядке оффсетов.

**Совет:** на интервью скажи: «Я классифицирую ошибки: постоянные пропускаются и логируются, для временных делается retry с бюджетом, неизвестные отправляются в DLQ с владельцем и алертом».

---

## 10. Гарантии порядка

### Что ты получаешь на самом деле

- Kafka: порядок в рамках партиции.
- Smartcat: ключ сортировки (`orderGroupProperty`) определяет партицию, поэтому ты получаешь **порядок в рамках ключа**.
- DLQ сохраняет порядок для ключа, складывая в очередь последующие сообщения упавшего ключа.
- Relay для outbox публикует события одного документа в порядке ревизий.

### Чего ты не получаешь

- Никакого порядка между разными ключами. `ProjectCreated` (ключ: project id) и `ProjectTaskCreated` (ключ: task id) могут прийти в любом порядке. Consumer, которому сначала нужен проект, должен уметь обрабатывать ситуацию «родитель еще не известен»: сделать retry, создать плейсхолдер или сохранить в базу и применить позже.
- Никакого порядка между разными топиками.
- Никакого глобального порядка. Если кто-то его просит, честный ответ — «одна партиция», что означает отсутствие параллелизма.

### Выбор ключа

| Ключ | Область порядка | Риск |
|---|---|---|
| Id сущности (assignment id) | В рамках сущности | Нет порядка между сущностями одного проекта |
| Id aggregate root (project id) | В рамках проекта | Большой проект становится горячим ключом (hot key) |
| Account id | В рамках аккаунта | Горячая партиция для крупных аккаунтов, одно падение блокирует весь аккаунт в DLQ |
| Случайный / отсутствует | Нет | Максимальный параллелизм, порядка нет вообще |

**Частая ошибка:** полагаться на таймстемпы от разных producer, чтобы восстановить порядок. Часы разъезжаются (clocks drift). Используй номер версии или ревизии, который задается единственным писателем (single writer) этой сущности.

**Совет:** проектируй consumer так, чтобы они толерантно относились к изменению порядка, где это возможно (проверки версий, `ComputedAt`). Тогда выбор ключа становится решением о производительности, а не решением о корректности.

---
## 11. Версионирование событий и эволюция схемы

### Концепция

Контракт события — это публичный API. Старые сообщения остаются в Kafka (retention) и в DLQ. deploy консьюмеров происходит не одновременно с продюсерами. Поэтому в любой момент времени старые и новые структуры существуют вместе.

### Безопасные и небезопасные изменения

| Изменение | Безопасно? | Почему |
|---|---|---|
| Добавление опционального поля | Да | Старые консьюмеры игнорируют его; новые консьюмеры должны обрабатывать `null` из старых сообщений |
| Удаление поля, которое читают консьюмеры | Нет | Старые консьюмеры ломаются |
| Переименование поля | Нет | Это равносильно удалению + добавлению |
| Изменение типа поля (с int на string) | Нет | Десериализация падает, сообщение улетает в DLQ |
| Изменение значений enum | Рискованно | Старые консьюмеры могут не знать нового значения |
| Переименование дискриминатора | Нет | Роутинг тихо перестает работать |
| Изменение ключа сортировки (order key) | Рискованно | Порядок ломается во время перехода |

### Как внести обратно несовместимое изменение (breaking change)

1. Добавь новое событие с новым дискриминатором (`Project.TaskSummaryChanged.V2`) или новые опциональные поля.
2. Какое-то время публикуй оба события: старое и новое.
3. Переводи консьюмеров на новое событие по одному.
4. Пометь старое событие как `obsolete` в `MqEvent`, затем прекрати его публикацию после того, как все консьюмеры перейдут, а старые сообщения исчезнут по истечении retention и из DLQ.

Это паттерн "расширение и сжатие" (expand and contract). Миграции используют ту же идею (смотри главу 09, Модели MongoDB, индексы и безопасные миграции).

### Толерантный читатель (Tolerant reader)

Консьюмеры должны читать только те поля, которые им нужны, игнорировать неизвестные поля и нормально относиться к отсутствующим опциональным полям. PTS фиксирует это с помощью контрактных тестов, которые десериализуют **payload старого формата** и проверяют, что старые свойства читаются так же, а новые равны `null` (`project-tasks-service/src/Tests/Events/ProjectStatusChangedContractTests.cs`). Комментарий к тесту объясняет почему: общий пакет контрактов не имеет собственных тестов, поэтому без этой проверки ломающее изменение ушло бы в продакшен.

**Частая ошибка:** делать новое поле обязательным (non-nullable без значения по умолчанию) в консьюмере. Все сообщения, опубликованные до изменения, теперь будут падать.

**Совет:** порядок deploy для аддитивных изменений — сначала консьюмеры, которые умеют читать новое поле, затем продюсер, который его пишет.

---

## 12. Саги и компенсации

### Концепция

**Сага** — это длительный бизнес-процесс, затрагивающий несколько сервисов и состоящий из локальных транзакций. Каждый шаг делает commit самостоятельно. Если последующий шаг падает, ты запускаешь **компенсирующие действия** (возврат средств, отмену) для предыдущих шагов, потому что ты не можешь сделать rollback для commit в другом сервисе.

| Стиль | Как работает | Плюсы | Минусы |
|---|---|---|---|
| Хореография | Каждый сервис реагирует на события и генерирует новые | Нет центрального владельца, слабая связанность (loose coupling) | Процесс сложно увидеть целиком и дебажить |
| Оркестрация | Один координатор (задача, Workflow Engine) отправляет команды и отслеживает состояние | Процесс явный, его легко мониторить | Координатор становится центральной зависимостью |

В Smartcat долгие процессы часто оркестрируются фоновой задачей со стейт-машиной (глава 08) или сервисом Workflow Engine, в то время как шаги общаются через события.

### Компенсация должна знать, почему она запускается

Правило ревью A7 (логика компенсации без различения отмены пользователем и инфраструктурной ошибки) — это реальный урок:

- **Отмена пользователем (User cancel)**: пользователь хочет остановиться. Сделай компенсацию (освободи зарезервированных supplier, отправь уведомление) и пометь запуск как отмененный. Не делай retry.
- **Инфраструктурная ошибка (Infrastructure failure)**: pod умер или lock был потерян. Пользователь всё ещё ждет результат. Сделай retry или возобнови работу. **Не** делай компенсацию, иначе ты отменишь ту работу, которую ожидает пользователь.

```csharp
// BAD: one path for two different reasons
catch (OperationCanceledException)
{
    await CompensateAll(run);
}

// GOOD: the reason is explicit
catch (OperationCanceledException) when (run.CancellationReason == CancellationReason.UserRequested)
{
    await CompensateAll(run);
    await MarkCancelled(run);
}
catch (WorkerLostException)
{
    await ScheduleResume(run);
}
```

### Идемпотентность триггеров саги

Правило ревью A34 (триггер workflow без ключа идемпотентности) касается старта саги: если подтверждение в UI запускает workflow, передай ID подтверждения в качестве ключа идемпотентности. Двойной клик или клиентский retry не должны запускать два workflow. Та же идея применима к каждому шагу саги: каждый шаг должен быть безопасен для повторного запуска, потому что события, которые им управляют, доставляются как минимум один раз (at least once).

**Частая ошибка:** писать неидемпотентные компенсации. Компенсация также может быть доставлена дважды: "вернуть деньги дважды" хуже, чем "не вернуть деньги никогда".

**Совет:** для каждого шага саги подготовь три ответа: "что, если он запустится дважды?", "что, если он никогда не запустится?", "какова компенсация и идемпотентна ли она?".

---

## 13. Тестирование event-driven кода

### Что тестировать

| Слой | Тест | Пример |
|---|---|---|
| Сущность (Entity) | Изменение состояния генерирует правильное событие | `TryMarkDeleted` добавляет `AssignmentTemplateDeleted` один раз, и не добавляет при втором вызове |
| Репозиторий | События добавляются через `PushEach`, конкурентная запись сохраняет оба события | Эфемерный тест Mongo с двумя обновлениями |
| Обработчик (Handler) | Бизнес-эффект для валидного события | Проверяй (assert) состояние, а не количество вызовов mock |
| Обработчик | **Replay (Повтор)**: одно и то же событие дважды дает один эффект | Правило ревью T14 (тест идемпотентности при повторе) |
| Обработчик | Ошибки валидации пропускаются, при временных (transient) ошибках делается retry, бюджет заканчивается | Правило ревью T17 (тест на бюджет retry) |
| Контракт | Дискриминатор не изменился; старый payload всё ещё читается | `ProjectStatusChangedContractTests` |

### Тест на replay (повтор)

```csharp
[Test]
public async Task Should_create_one_assignment_when_same_event_is_handled_twice()
{
    // Arrange
    var evt = new TemplateApplied(Guid.NewGuid(), Guid.NewGuid());
    var handler = Get<TemplateAppliedHandler>();

    // Act
    await handler.Handle(evt);
    await handler.Handle(evt);

    // Assert
    var assignments = await _assignments.GetByProjectTask(evt.ProjectTaskId);
    Assert.That(assignments, Has.Count.EqualTo(1));
}
```

Почему этот тест важен: фикс в обновлении состояния или логике очередей, у которого нет replay-теста — частый источник дубликатов на проде. Тест дешевый в написании и падает абсолютно понятно.

### Тест на бюджет retry

```csharp
[Test]
public void Should_stop_retrying_when_retry_budget_is_exhausted()
{
    // Arrange
    var api = AddFake<IExternalApi>();
    A.CallTo(() => api.Send(A<Request>._)).Throws(new TimeoutException());
    var sender = Get<RetryingSender>(); // budget: 3 attempts

    // Act
    Func<Task> act = () => sender.Send(new Request());

    // Assert
    Assert.That(act, Throws.TypeOf<RetryBudgetExceededException>());
    A.CallTo(() => api.Send(A<Request>._)).MustHaveHappened(3, Times.Exactly);
}
```

**Частая ошибка:** тест, который проверяет только то, что "обработчик вызвал сервис один раз". Это доказывает связность кода (wiring), а не поведение. Делай assert итогового состояния (правило ревью T5).

**Совет:** если код на ревью добавляет retry, спроси: "где тест на N+1 падений?". Если он меняет обработку состояния для сообщения, спроси: "где replay-тест?".
## В Smartcat: быстрая карта

| Тема | Где искать |
|---|---|
| Контракты событий с `MqEvent` | `project-tasks-service/src/Contracts.Events/**` |
| Сущность, генерирующая события | `project-tasks-service/src/AssignmentTemplates.Module/DAL/Schema/AssignmentTemplate.cs` |
| `PushEach` с оберткой для сохраненного события | `project-tasks-service/src/ProjectTasks.Module/DAL/ProjectTaskRepository.cs`, `ProjectSummaryRepository.cs` |
| Транзакционный outbox (V2) | `project-tasks-service/src/ProjectTasks.Module/DAL/ScopeRepository.cs` |
| Миграция индекса outbox | `project-tasks-service/src/Migrations/Migration-2026-1/Before/CreateAssignmentTemplateOutboxIndex.cs` |
| Регистрация outbox | `project-tasks-service/src/ProjectTasks.Module/Module.cs` (`IOutboxEventRepository`) |
| Регистрация обработчиков и диспетчеров | `project-tasks-service/src/ConsumerModule/Module.cs`, `ConsumerModule/Dispatchers/*` |
| Базовый класс идемпотентного обработчика | `project-tasks-service/src/ConsumerModule/EventWithIdempotencyHandler.cs` |
| Пакетные обработчики | `smartcat/Features/Cat/Core.Cat.Module/Progress/SegmentsEventsHandlers/*` |
| Контрактные тесты | `project-tasks-service/src/Tests/Events/*ContractTests.cs` |

Чек-лист ревью для MR с событиями (из чек-листа код-ревью Smartcat):

- События добавляются через `PushEach`, никогда не через `Set`.
- Класс события имеет атрибут `[MqEvent]` и наследует `EventWithIdempotencyKeyBase`, если обработчикам нужна дедупликация.
- Сущность наследует `DomainEntity`; коллекция имеет частичный индекс `mqEvents.rev`.
- ID обработчика совпадает с ключом ConsumerSet.
- Обработчик идемпотентен, и для него есть replay-тест.
- Стратегия обработки ошибок задана явно: валидация, transient, DLQ, ответственная команда.
- Пакетные обработчики: проверяй количество ключей идемпотентности на сообщение и на весь пакет.

Примечание: чек-лист ревью показывает некоторые конструкции в сокращенном виде (например, атрибут обработчика `[MqEvent(typeof(...), ConsumerSet = ...)]` и `_outbox.PushEach(...)`). В реальном коде PTS атрибут `[MqEvent]` вешается на класс события, а обработчики связываются через DI и конфиг ConsumerSet. Следуй формату репозитория, в котором ты работаешь.

---
## Уголок интервью

### В роли кандидата

**1. Как надежно опубликовать событие после сохранения данных?**
Сильный ответ включает:
- Называет проблему dual-write и три варианта сбоев (потерянное, фантомное, дублирующееся событие).
- Объясняет outbox: состояние и событие пишутся одной атомарной операцией, затем relay публикует событие.
- Говорит, что relay работает с гарантией at-least-once, поэтому consumer-ы должны быть идемпотентными.
- Упоминает альтернативы: CDC, транзакция с отдельной коллекцией для outbox.

**2. Почему `PushEach`, а не `Set` для массива событий?**
Сильный ответ включает:
- `Set` перезаписывает массив копией из памяти, поэтому события от параллельной записи теряются.
- `$push/$each` атомарно добавляет элементы к текущему значению в базе.
- Упоминает, что `Set` также может воскресить события, которые relay уже удалил.

**3. Что Kafka гарантирует в плане порядка?**
Сильный ответ включает:
- Порядок гарантируется только внутри одной partition; partition определяется ключом.
- Нет гарантий порядка между разными ключами, partition или topic.
- Retry и rebalance все равно могут вызывать дубликаты, но не нарушение порядка внутри partition, если используется идемпотентный producer.
- Как выбрать ключ и что такое hot key.

**4. Объясни группы consumer-ов и offset-ы.**
Сильный ответ включает:
- Каждую partition читает только один consumer из группы; параллелизм ограничен количеством partition.
- Offset-ы коммитятся (commit) в разрезе группы и partition.
- Commit после обработки дает гарантию at-least-once.
- Разным сервисам нужны разные group id.

**5. Что такое rebalance и почему тебя это должно волновать?**
Сильный ответ включает:
- Partition переезжают при deploy, масштабировании, падении или пропущенном интервале poll.
- Сообщения, находящиеся в обработке (in flight), могут быть обработаны дважды.
- Долгая работа в handler-е вызывает rebalance; такую работу нужно выносить в фоновую задачу (task).

**6. Как сделать handler идемпотентным?**
Сильный ответ включает:
- Естественная идемпотентность, хранилище для dedup с уникальным индексом, проверки версий, уникальные бизнес-ключи.
- Dedup-запись пишется в той же транзакции, что и сам эффект.
- Внешние сайд-эффекты находятся вне транзакции; используй ключ идемпотентности при работе с внешней системой.
- TTL для dedup-записей и окно для replay.

**7. Что такое exactly-once на практике?**
Сильный ответ включает:
- Гарантия exactly-once в Kafka покрывает только сценарии Kafka-to-Kafka с использованием транзакций.
- Реальные системы используют at-least-once плюс идемпотентность, чтобы получить эффект exactly-once.

**8. Что такое DLQ и как устроена DLQ в Smartcat?**
Сильный ответ включает:
- Хранилище для сообщений, которые завершились ошибкой, для анализа и replay.
- В Smartcat ключом для нее выступают handler, topic и ключ группы порядка (order group key).
- Последующие сообщения с тем же ключом ставятся в очередь, чтобы сохранить порядок; сообщения с другими ключами продолжают обрабатываться.
- Мониторинг, алерты ответственной команде, replay в порядке offset-ов.

**9. Какие ошибки должны попадать в DLQ?**
Сильный ответ включает:
- Ошибки валидации: пропускаем и логируем, никогда не отправляем в DLQ.
- Временные ошибки (transient): делаем retry с backoff и бюджетом попыток, затем отправляем в DLQ.
- Неизвестные ошибки: в DLQ вместе с алертом.

**10. Как безопасно изменить контракт события?**
Сильный ответ включает:
- Добавление новых, опциональных полей; паттерн tolerant reader.
- Breaking change: новое событие или дискриминатор, dual publish, миграция consumer-ов, затем вывод старого контракта из эксплуатации (retire).
- Старые сообщения продолжают жить в retention и DLQ; нужны контрактные тесты со старыми payload.

**11. Хореография или оркестрация для саги?**
Сильный ответ включает:
- Компромиссы: наглядность против связанности (coupling).
- Компенсации, их идемпотентность и разница между отменой пользователем и инфраструктурным сбоем.

**12. У consumer растет lag. Что ты будешь проверять?**
Сильный ответ включает:
- Привязан ли вообще handler (не совпадает ID handler-а, consumer выключен)?
- Ошибки и рост DLQ, наличие poison message.
- Медленный handler, частые rebalance, интервал poll, соотношение количества partition и количества pod-ов, hot key.

**13. Почему бы просто не вызвать другой сервис по HTTP?**
Сильный ответ включает:
- Временная связанность (temporal coupling): вызов упадет, если другой сервис недоступен.
- Producer-у пришлось бы знать всех своих consumer-ов.
- HTTP подходит, когда ответ нужен прямо сейчас; события подходят для того, чтобы сказать «это произошло».

### В роли интервьюера

**О чем спрашивать:** начни с: «Мы сохраняем заказ и нам нужно уведомить биллинг. Расскажи, как это будет работать». Позволь кандидату вести рассказ. Затем добавляй сбои один за другим: «здесь умирает pod», «Kafka недоступна целый час», «в handler биллинга вылетает исключение», «одно и то же сообщение приходит дважды», «биллинг делает deploy нового контракта».

**Вопросы для погружения:**
- «Твой relay упал после публикации, но до очистки. Что произойдет дальше?»
- «Почему твоя dedup-запись находится в той же транзакции? Что *не* покрывается ею?»
- «Два писателя обновляют один и тот же документ одновременно. Покажи update, который ты напишешь.»
- «Твой ключ порядка — это account id. Что произойдет с клиентом, у которого 10 миллионов задач?»
- «Одно сообщение для ключа K падает с ошибкой. Что будет со следующим сообщением для ключа K? А для ключа L?»
- «Как долго ты хранишь dedup-записи, и почему именно столько?»
- «Пользователь нажимает Cancel в тот момент, когда умирает worker-pod. Что делает твоя компенсация в каждом из этих случаев?»

**Зеленые флаги:**
- Называет проблему dual-write без подсказок.
- Говорит «at-least-once» и «идемпотентный» вместе и к месту.
- Говорит о ключе порядка как об архитектурном решении, у которого есть своя цена.
- Классифицирует ошибки и говорит про алертинг и зоны ответственности, а не только про код.
- Упоминает контрактные тесты и старые payload.

**Красные флаги:**
- «Kafka гарантирует exactly-once, поэтому дубликаты — не проблема».
- «Я публикую в том же блоке `try` после вызова `SaveChanges`».
- «Отлавливаем все исключения и логируем их, чтобы consumer не останавливался».
- «Kafka сохраняет порядок» без уточнения «внутри partition».
- Нет идей, как найти застрявшее сообщение в продакшене.

**Критерии оценки:**

| Уровень | Сигналы |
|---|---|
| Junior | Знает про topic и consumer-ы. Публикует после сохранения. Не задумывался о дубликатах. |
| Senior | Объясняет outbox, at-least-once, идемпотентные handler-ы, partition и ключи, а также DLQ. Пишет правильный `PushEach`. |
| Staff | Объясняет ограничения каждой из гарантий (окно TTL, сайд-эффекты вне транзакции, hot keys, rebalance), проектирует владение DLQ и алертинг, планирует эволюцию контрактов и компенсации саг в зависимости от причины отмены, и задает вопросы про эксплуатацию: lag, replay, мониторинг. |

---
## Упражнения

1. **Найди баг.** Метод репозитория обновляет project task так:
   `Builders<ProjectTask>.Update.Set(t => t.Status, s).Set(t => t.NewEvents, task.NewEvents)`.
   Опиши конкретную последовательность из двух запросов, при которой теряется событие.
2. **Спроектируй outbox.** Ты работаешь над сервисом без библиотеки Smartcat, на PostgreSQL. Спроектируй outbox-таблицу, запрос для релея (relay) и то, как релей избегает публикации одной и той же строки двумя инстансами одновременно.
3. **Идемпотентный email.** Напиши обработчик для `InvoiceIssued`, который отправляет ровно одно письмо на каждый инвойс, даже при дубликатах и падениях. Провайдер email поддерживает заголовок с ключом идемпотентности (idempotency key).
4. **Инцидент с DLQ.** Утро понедельника, в `messageQueues.dlq.v2` висит 40 открытых DLQ для одного обработчика, все с причиной `Unknown enum value 'onHold'`. Объясни, что, скорее всего, произошло, как ты это исправишь и как будешь делать replay.
5. **Ключ сортировки (order key).** Выбери ключ для `ScopeStatusChanged`, `ProjectTaskStatusChanged` и `ProjectTaskSummaryChanged`. Объясни компромиссы для каждого.
6. **Сага.** Процесс массового назначения supplier-ов (bulk assign suppliers) приглашает supplier-ов группами, с ожиданием между ними. Спроектируй флоу отмены (cancel path) для сценариев «пользователь отменяет проект» и «pod воркера убит».

<details>
<summary>Ответы</summary>

1. Запрос A и запрос B загружают таску с `NewEvents = []`. A меняет статус и добавляет E1. B меняет дедлайн и добавляет E2. A пишет: `mqEvents = [E1]`. B пишет: `mqEvents = [E2]`. E1 пропадает до того, как релей его увидел. С `PushEach` результат будет `[E1, E2]`. Также стоит упомянуть, что запись B может затереть изменение статуса от A; оптимистичная блокировка (concurrency) через штамп изменений (change stamp) — это отдельный фикс.
2. Таблица `outbox(id, aggregate_id, revision, type, payload, created_at, published_at null)`. Делай insert в той же транзакции, что и бизнес-строку. Релей: `SELECT ... WHERE published_at IS NULL ORDER BY id LIMIT 100 FOR UPDATE SKIP LOCKED`, публикует, затем обновляет `published_at` или удаляет строку. `SKIP LOCKED` не дает двум релеям взять одни и те же строки. Для сохранения порядка по aggregate нужен один релей на aggregate или сортировка по revision внутри ключа. Это всё ещё at-least-once.
3. Унаследуйся от идемпотентной базы. В `HandleUnprocessed` не отправляй письмо напрямую; либо вызывай провайдера с `Idempotency-Key: invoiceId` (чтобы провайдер дедуплицировал retry после падения), либо создай таску «отправить email» с уникальным индексом по invoice id. Сама по себе запись для дедупликации не покрывает внешний вызов.
4. Продюсер добавил новое значение enum и задеплоил раньше консьюмера. Консьюмер падает при десериализации, поэтому каждый затронутый ключ улетает в DLQ. Фикс: сделай консьюмер толерантным (неизвестное значение мапится в дефолтное или как-то обрабатывается), задеплой, затем сделай replay для каждой DLQ в порядке offset. Профилактика: сначала деплоим консьюмеров, пишем contract-тесты и относимся к неизвестным значениям enum как к ошибкам валидации, только если скипать их действительно безопасно.
5. `ScopeStatusChanged`: id для scope или project task, в зависимости от того, нужен ли консьюмерам порядок между scope одной таски. `ProjectTaskStatusChanged`: id таски. `ProjectTaskSummaryChanged`: id проекта (PTS использует его). Более широкие ключи дают больше порядка, но и больше риска горячих ключей (hot keys) и более масштабных блокировок DLQ.
6. Храни флаг `CancellationIsRequested`, который выставляется запросом на отмену (PTS делает это в `ApplyAssignmentTemplateTaskManager.RequestCancellation`). Таска проверяет этот флаг перед каждой группой и завершается, не рассылая новые приглашения. При убийстве пода срок аренды (lease) таски истекает, другой pod перехватывает её и продолжает с `NextIteration`. При убийстве пода нет никаких компенсаций (compensation). При отмене пользователем нужно освободить или отменить ожидающие приглашения, и сделать эту компенсацию идемпотентной.

</details>

---

## Итоги

- События (events) — это свершившиеся факты в прошедшем времени; команды (commands) — это запросы с одним владельцем.
- Раздельная запись в базу данных и в Kafka — это проблема двойной записи (dual-write problem): потерянные, фантомные или дублирующиеся события.
- Паттерн outbox сохраняет событие в той же атомарной записи, что и состояние; релей публикует его at least once.
- В Smartcat: наследуй `DomainEntity`, вызывай `AddEvents`, добавляй через `PushEach` (никогда не `Set`), добавь частичный индекс `mqEvents.rev`, зарегистрируй `IOutboxEventRepository`.
- У каждого класса события есть `[MqEvent(discriminator, orderGroupProperty)]`; discriminator — это публичный контракт.
- Kafka гарантирует порядок сообщений только внутри партиции; ключ выбирает партицию; параллелизм ограничен количеством партиций.
- Дубликаты — это нормально. Обработчики должны быть идемпотентными: запись для дедупликации в той же транзакции, проверки версий, уникальные ключи.
- Ошибки валидации пропускаются, временные ошибки (transient errors) уходят в retry с учетом бюджета, неизвестные ошибки отправляются в DLQ, у которой есть владелец.
- DLQ в Smartcat ключуется по обработчику, топику и ключу сортировки (order key), и она ставит в очередь последующие сообщения с тем же ключом, чтобы сохранить порядок.
- Развивай контракты аддитивно, тестируй старые пейлоады (payloads), а в сагах делай компенсацию при отмене юзером, но продолжай работу при падениях инфраструктуры.

Колода Anki: anki/07-events-outbox-kafka.txt
