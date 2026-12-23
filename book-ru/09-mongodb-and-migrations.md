<!-- src-sha256: d69a516df1c6 -->
# 09. Модели MongoDB, индексы и безопасные миграции

## Почему эта глава важна

Каждый сервис Smartcat хранит свое состояние в MongoDB, поэтому большинство багов бэкенда, доходящих до продакшена, так или иначе затрагивают Mongo: потерянный апдейт, отсутствующий индекс, слишком разросшийся документ, миграция, запущенная не в той фазе. На собеседованиях это проверяют двумя способами. Во-первых, как общие знания: «embed или reference?», «как спроектировать compound индекс?», «как избежать race condition без lock'ов?». Во-вторых, как эксплуатационную зрелость (operations maturity): «как добавить обязательное поле в коллекцию из 50 миллионов документов с zero downtime?». Уверенный ответ на второй вопрос — это то, что отличает сеньора от человека, который использовал только ORM (object-relational mapper) на небольшой базе данных.

## Что ты сможешь делать

- Писать модель Mongo в стиле Smartcat: `required` + `init`, `[BsonElement]`, правильное представление Guid и enum.
- Выбирать между embedding и referencing, и избегать лимита в 16 МБ на документ.
- Заменять read-modify-write на атомарные апдейты и добавлять optimistic concurrency там, где это необходимо.
- Проектировать compound, partial, unique и TTL индексы по правилу ESR и правильно их называть.
- Выкатывать индекс с помощью паттерна two-place и менять схему через expand/contract миграции.
- Писать батчевую, троттлированную миграцию данных со своей собственной BSON-моделью и тестировать её на ephemeral Mongo.

---

## 1. C#-драйвер и BSON-маппинг

**Концепция.** MongoDB хранит BSON (бинарный JSON). Официальный C#-драйвер мапит твои классы в BSON с помощью *class maps*, которые строятся на основе атрибутов (`[BsonElement]`, `[BsonId]`, ...) или кода. Ты работаешь с `IMongoDatabase`, `IMongoCollection<T>` и типизированными билдерами `Builders<T>.Filter`, `.Update`, `.Sort`, `.Projection`, `.IndexKeys`.

**В Smartcat** база данных инжектится с атрибутом, который задает имя хранилища из конфига:

```csharp
public MyRepository([DefaultStorage] IMongoDatabase database)
{
    _collection = database.GetCollection<MyDocument>("MyFeature.Documents");
}
```

### Стандартный паттерн модели

**В Smartcat** (скилл codestyle):

```csharp
public sealed class MyDocument
{
    [BsonId, BsonRequired]
    public required ObjectId Id { get; init; }

    [BsonElement("accountId"), BsonRequired]
    public required Guid AccountId { get; init; }

    [BsonElement("name"), BsonRequired]
    public required string Name { get; init; }

    [BsonElement("status"), BsonRepresentation(BsonType.String)]
    public required DocumentStatus Status { get; init; }

    [BsonElement("comment"), BsonIgnoreIfDefault]
    public string? Comment { get; init; }

    [BsonElement("createdAt"), BsonRequired]
    public required DateTime CreatedAt { get; init; }
}
```

| Element | Why |
|---|---|
| `required` + `init` | Компилятор заставляет вызывающий код задавать обязательные поля; объект становится иммутабельным после создания. |
| `[BsonElement("camelCase")]` | Имя поля в базе задано явно и не меняется. Переименование свойства в C# не переименует поле в БД. |
| `[BsonRequired]` | Десериализация громко падает, если поле отсутствует, вместо тихого дефолтного значения. |
| `[BsonIgnoreIfDefault]` | Опциональные поля не записываются, если они пустые: документы получаются меньше, а старые документы без этого поля нормально читаются. |
| `[BsonRepresentation(BsonType.String)]` на enum'ах | Хранится как `"Completed"`, а не `2`. Изменение порядка или добавление новых элементов в enum не приведет к тихому изменению смысла, а данные легко читать в консоли. |
| Раздельные модели | Сущность БД, API-запрос и API-ответ — это разные классы. Переименование поля в БД никогда не должно менять твой публичный API. |

Многие доменные сущности в старом коде используют приватные сеттеры и конструктор вместо `required` + `init` (например, `Scope` в PTS). Подстраивайся под стиль файла, который ты редактируешь; для новых моделей используй стандартный паттерн. Имена полей часто хранят во вложенном классе констант `Fields`, чтобы запросы, индексы и миграции использовали одни и те же строки:

```csharp
// project-tasks-service/src/ProjectTasks.Module/DAL/Schema/Scope.cs (abbreviated)
[BsonKnownTypes(typeof(VolumeScope), typeof(DocumentScope))]
public abstract class Scope : DomainEntityV2Migrating, IConcurrentUpdatable<Guid>
{
    internal class Fields
    {
        public const string AccountId = "accountId";
        public const string ProjectTaskId = "projectTaskId";
        public const string ProgressVersion = "progressVersion";
        // ...
    }

    [BsonId]
    public Guid Id { get; protected set; }

    [BsonElement(Fields.AccountId), BsonRequired]
    public Guid AccountId { get; private set; }
}
```

`[BsonKnownTypes]` включает полиморфизм: драйвер пишет поле-дискриминатор `_t`, поэтому одна коллекция может хранить документы `VolumeScope` и `DocumentScope`. Ты даже можешь повесить индекс на `_t`.

### Представление Guid

**Концепция.** У BSON есть несколько способов хранения UUID. Исторический формат C#-драйвера — это BinData subtype 3 ("CSharpLegacy"); стандартный формат — это subtype 4. Один и тот же Guid в этих двух форматах имеет разные байты, поэтому фильтр в одном формате не найдет данные в другом.

**В Smartcat** (правила для монолита): C# Guid'ы хранятся как **BinData subtype 3 (CSharpLegacy, "CSUUID")**, зарегистрированные глобально. Последствия:

- В коде всегда фильтруй через типизированные билдеры (`Builders<T>.Filter.Eq(d => d.AccountId, id)`), чтобы использовался зарегистрированный сериализатор. **Никогда не собирай `BsonBinaryData` руками**; такой фильтр тихо ничего не найдет.
- В консоли или MCP-инструменте для запросов пиши `CSUUID('<guid>')`.
- Читай Guid из сырого `BsonDocument` с помощью платформенного хелпера `.ToCSharpLegacyGuid()`.
- В тестах на ephemeral Mongo **регистрируй сериализаторы** (`DefaultSerializers.Register()`), иначе фильтры по типизированным ID и Guid тихо не совпадут.

Также обрати внимание: `DocumentId` в монолите — это **не Guid**. Старые записи хранят `int32`, новые — `ObjectId`, с помощью кастомного сериализатора. Строго типизированные ID (`FileId`, `UserId`, ...) поставляются каждый со своим `*.CustomBsonSerializer.cs`.

**Частая ошибка.** Написание миграции с `new BsonBinaryData(guid.ToByteArray(), BsonBinarySubType.UuidStandard)` в качестве фильтра. Она выполняется, находит ноль документов и рапортует об успехе.

**Совет.** Когда запрос «должен» что-то найти, но возвращает пустоту, в первую очередь проверь подтип (subtype) Guid. Это самая частая причина.
## 2. Дизайн документов: embed или reference

**Концепция.** В Mongo нет join'ов в реляционном смысле (`$lookup` существует, но он дорогой и не подходит для hot path). Ты проектируешь документы вокруг того, **как ты их читаешь и обновляешь**.

| Embed (вложенный документ или массив внутри родителя) | Reference (отдельная коллекция, храним id) |
|---|---|
| Данные читаются вместе с родителем | Данные читаются отдельно или множеством родителей |
| Ограниченный размер (несколько элементов) | Неограниченный или быстрорастущий |
| Меняется вместе с родителем (одна атомарная запись) | Меняется по своему собственному расписанию |
| Пример: deadline, языки, статус для task | Пример: scope для task (PTS хранит документы `Scope` с `projectTaskId`) |

Запись одного документа в Mongo атомарна. Поэтому встраивание (embedding) — это еще и инструмент консистентности: если два поля должны меняться вместе, храни их в одном документе, и тебе не понадобится транзакция.

### Лимит в 16 МБ и растущие массивы

BSON-документ не может превышать **16 MB**. Звучит как что-то большое, но массив, который растет на каждого пользователя, на каждый run или на каждое событие, в конечном итоге достигнет этого предела. Задолго до 16 MB большой документ замедляет каждое чтение, запись и репликацию, а каждый индекс массива на нем становится больше.

```csharp
// BAD (review-architecture A29): один документ на аккаунт, массив, который растет вечно
public sealed class AccountActivity
{
    [BsonId] public required Guid AccountId { get; init; }
    [BsonElement("entries")] public List<ActivityEntry> Entries { get; init; } = [];
}
// update: Builders<AccountActivity>.Update.Push(a => a.Entries, entry)

// GOOD: один документ на запись, с индексом по (accountId, createdAt)
public sealed class ActivityEntryDocument
{
    [BsonId] public required ObjectId Id { get; init; }
    [BsonElement("accountId")] public required Guid AccountId { get; init; }
    [BsonElement("createdAt")] public required DateTime CreatedAt { get; init; }
    [BsonElement("kind"), BsonRepresentation(BsonType.String)] public required ActivityKind Kind { get; init; }
}
```

Если тебе нужна группировка, используй *bucket pattern*: один документ на (аккаунт, день) с ограниченным массивом.

### Ловушка 16 МБ в агрегациях

В Smartcat (инцидент DEV-13826, правила для репозитория монолит): никогда не делай `$push` объектов из каждого документа в `$group`, сгруппированный по полю с низкой кардинальностью. Единственный сгруппированный выходной документ растет вместе с количеством входных документов и пересекает отметку в 16 MB (`BSONObj size ... is invalid`). Ограничивай аккумулятор кардинальностью домена, например, используй `$addToSet` для небольших тегированных пар поверх потока после `$unwind`.

**`AllowDiskUse` не решает эту проблему.** Он позволяет блокирующему stage сбросить свой working set размером 100 MB на диск. Но это не увеличивает лимит на размер документа в 16 MB.

**Совет.** Для каждого поля с массивом задавай вопрос: «какова максимальная длина, и кто это гарантирует?». Если ответ «никто», то это отдельная коллекция.

---

## 3. Атомарные обновления против read-modify-write

**Концепция.** *Read-modify-write* означает: загрузить документ, изменить его в C#, записать обратно. Между чтением и записью другой процесс может изменить этот же документ. Более поздняя запись перезапишет более раннюю: это **lost update**.

```csharp
// BAD: read-modify-write, два одновременных события прогресса теряют один инкремент
var scope = await _collection.Find(s => s.Id == id).SingleAsync(ct);
scope.Progress += increment;
await _collection.ReplaceOneAsync(s => s.Id == id, scope, cancellationToken: ct);
```

Операторы обновления Mongo выполняются атомарно на сервере, на одном документе:

| Оператор | Использование |
|---|---|
| `$set` / `$unset` | Установить или удалить поля |
| `$inc` | Счетчики, прогресс, версии |
| `$push` + `$each` | Добавить несколько элементов в массив за одну операцию |
| `$addToSet` | Добавить, только если элемента еще нет (семантика множества) |
| `$pull` | Удалить совпадающие элементы |
| `$min` / `$max` | Оставить меньшее / большее значение (например, "самый свежий timestamp") |

```csharp
// GOOD: атомарный инкремент на сервере, возвращает документ после обновления
// project-tasks-service/src/ProjectTasks.Module/DAL/ScopeRepository.cs (сокращено)
public async Task<Scope> IncrementProgress(IClientSessionHandle session, Guid scopeId, int progressIncrement,
    bool markProgress, CancellationToken ct)
{
    var update = withProgressTracking(Builders<Scope>.Update.Inc(s => s.Progress, progressIncrement), markProgress);
    var options = new FindOneAndUpdateOptions<Scope> { ReturnDocument = ReturnDocument.After };

    return await _collection.FindOneAndUpdateAsync<Scope>(session, s => s.Id == scopeId, update, options, ct);
}
```

`FindOneAndUpdate` делает обновление и возвращает документ (до или после) за один атомарный шаг. Используй его, когда тебе нужно новое состояние, вместо "update, потом find".

### События outbox: `PushEach`, никогда не `Set`

В Smartcat сущности, которые испускают доменные события, хранят их в массиве `mqEvents` того же документа (outbox, см. главу 07). Репозиторий должен **добавлять (append)** их:

```csharp
// WRONG: Set перезаписывает массив; события от конкурентного писателя теряются
.Set(u => u.NewEvents, user.NewEvents)

// CORRECT: PushEach добавляет атомарно
.PushEach(u => u.NewEvents, user.NewEvents)
```

### Атомарность для нескольких документов

Атомарный оператор покрывает один документ. Если одна доменная операция меняет несколько документов, цикл вызовов `UpdateOneAsync` может остановиться на полпути (review-architecture A22). Варианты:

1. Изменить дизайн так, чтобы инвариант жил в одном документе (часто это лучший ответ).
2. `UpdateManyAsync` с фильтром (и `ArrayFilters` для элементов массива), когда одно и то же изменение применяется ко многим документам.
3. Транзакция (`IClientSessionHandle`), когда разные документы должны меняться вместе.

Для транзакций нужен **replica set**. В Smartcat методы записи принимают опциональный `IClientSessionHandle session = null` и вызывают перегрузку с session, когда она присутствует. PTS пишет сущность и ее события внутри `_collection.WithTransaction(...)`.

**Частая ошибка.** Использовать транзакцию, чтобы "починить" дизайн, в котором хватило бы одного документа. Транзакции стоят latency, удерживают lock'и и прерываются (abort) при конфликтах записи; это инструмент, а не поведение по умолчанию.

---
## 4. Оптимистичная блокировка с полем версии

**Концепция.** Иногда изменение слишком сложное для операторов обновления: доменный метод с правилами должен выполниться в C#. В таком случае используй *optimistic concurrency control* (OCC): прочитай документ с его версией, примени изменение и запиши его, только если версия осталась прежней. Если нет, значит, кто-то другой успел раньше — прочитай заново и сделай retry.

В Smartcat PTS использует Guid `ChangeStamp` в качестве версии:

```csharp
// project-tasks-service/src/Common/Concurrency/MongoCollectionOccExtensions.cs (сокращено)
public static async Task UpdateWithOcc<T, TId>(this IMongoCollection<T> collection, T entity,
    FilterDefinition<T> customFilter, UpdateDefinition<T> update,
    IClientSessionHandle session = null, CancellationToken ct = default)
    where T : class, IConcurrentUpdatable<TId>
{
    var filter = Builders<T>.Filter.Eq(a => a.Id, entity.Id)
               & Builders<T>.Filter.Eq(a => a.ChangeStamp, entity.ChangeStamp)
               & customFilter;

    update = update.Set(a => a.ChangeStamp, Guid.NewGuid());   // новая версия при каждой записи
    var options = new FindOneAndUpdateOptions<T> { ReturnDocument = ReturnDocument.Before };

    var before = session == null
        ? await collection.FindOneAndUpdateAsync(filter, update, options, ct)
        : await collection.FindOneAndUpdateAsync(session, filter, update, options, ct);

    if (before == null)
        throw new ConcurrencyException($"Concurrent modification of entity, type: {entity.GetType().Name}, id: {entity.Id}");
}
```

При конфликте хелпер перечитывает и заново применяет изменение:

```csharp
// project-tasks-service/src/ProjectTasks.Module/DAL/ScopeRepository.cs (сокращено)
public async Task<Scope> UpdateScope(Scope scope, Action<Scope> modifier, CancellationToken ct = default)
{
    return await ConcurrencyHelper.RetryAsync(
        modifier,                                                      // доменное изменение
        () => _collection.Find(s => s.Id == scope.Id).SingleAsync(ct), // перечитываем при конфликте
        async s =>
        {
            var updates = getCommonUpdates(s);
            await _collection.WithTransaction(async session =>
            {
                await _collection.UpdateWithOcc<Scope, Guid>(s, updates, session, ct: ct);
                await AddEvents(session, s.NewEvents);                 // outbox в той же транзакции
            }, ct: ct);
        },
        scope);
}
```

**Почему stamp на Guid, а не счетчик?** Работают оба варианта. Счетчик (`$inc`) дополнительно показывает, *сколько* изменений произошло, что помогает, когда ты сравниваешь: «изменилось ли что-то с тех пор, как я проверял?». PTS использует счетчик именно для этого в другом месте: `ProgressVersion` инкрементируется при каждой записи прогресса, а sweep снимает флаг «dirty» только в том случае, если версия не изменилась:

```csharp
// Сравнивай версию, а не таймстемп: запись, которая стала видна после чтения при sweep-е,
// проскользнет под фильтр таймстемпа "<=" и потеряет свой флаг вместе с событием
new UpdateOneModel<Scope>(
    Builders<Scope>.Filter.Eq(s => s.Id, scope.ScopeId)
    & Builders<Scope>.Filter.Eq(s => s.ProgressVersion, scope.ProgressVersion),
    Builders<Scope>.Update.Unset(s => s.ProgressDirty));
```

В этом комментарии есть важное правило: **таймстемпы — плохой токен конкурентного доступа**. Время на разных подах расходится, а таймстемп устанавливается до commit-а транзакции. Используй версию.

**Null против missing (review-architecture A10).** Если ты добавляешь поле версии в существующую коллекцию, в старых документах его нет. `Filter.Eq(x => x.Version, 0)` не найдет отсутствующее поле (missing). Либо сделай backfill в миграции, либо фильтруй через `Or(Eq(Version, current), Exists(Version, false))`.

**Частая ошибка.** Бесконечный retry. Всегда ограничивай retries (`retryLimit`) и возвращай понятную ошибку. Бесконечные retries при высокой конкуренции превращают race condition в проблему с CPU.

---

## 5. Чтение на масштабе: N+1, неограниченные сканирования, проекции, пагинация

### N+1 (review-architecture A20)

```csharp
// BAD: по одному сетевому запросу (round trip) на каждый id
foreach (var id in netRateIds)
    result.Add(await _collection.Find(r => r.Id == id).FirstOrDefaultAsync());

// GOOD: один запрос с $in, затем склеиваем результаты обратно
// smartcat/Features/Cat/Core.Cat.Module/NetRates/ClientNetRatesRepository.cs
public async Task<IReadOnlyCollection<ClientNetRate>> Get(IReadOnlyCollection<ObjectId> ids)
    => await _collection.Find(Builders<ClientNetRate>.Filter.In(r => r.Id, ids)).ToListAsync();
```

### Неограниченные сканирования (review-architecture A21)

Эндпоинты с `Find(Filter.Empty).ToListAsync()` и `GetAll()`, а также `GroupBy` в памяти по всей коллекции работают в development-среде, но падают в production, когда коллекция становится большой. Делай пагинацию или переноси фильтрацию и группировку в pipeline агрегации, который начинается с индексированного `$match`.

### Пагинации нужен строгий порядок (total order)

В Smartcat (документация PTS): чтение списков возвращает страницы в стабильном **строгом порядке (total order)**: ключ сортировки плюс **уникальный tiebreaker** (обычно `_id`). Без tiebreaker-а документы с одинаковым значением сортировки могут появиться на двух страницах или вообще ни на одной. Индекс для сортировки должен присутствовать и в репозитории, и в миграции (раздел 8). Не возвращай методы типа fetch-all; старый метод «все tasks в одном ответе» считается deprecated.

```csharp
var page = await _collection
    .Find(filter)
    .Sort(Builders<ProjectTask>.Sort.Descending(t => t.Deadline).Ascending(t => t.Id))
    .Limit(pageSize + 1)   // один лишний элемент подскажет, есть ли следующая страница
    .ToListAsync(ct);
```

Для глубоких страниц предпочитай *keyset пагинацию* («дай мне элементы после (deadline, id) = (X, Y)»), а не `Skip`: `Skip(100000)` всё равно пройдет по 100 000 записей в индексе.

### Узкие проекции

Не загружай сущность целиком ради двух полей. Делай проекцию в небольшую read-модель:

```csharp
var names = await _collection
    .Find(s => s.ProjectTaskId == taskId)
    .Project(s => new ScopeNameDto(s.Id, s.DocumentName))
    .ToListAsync(ct);
```

### Особенности монолита

- Репозитории содержат **`CollectionWithDeletableFlag<T>`**: каждое чтение автоматически добавляет `IsDeleted == false`. Не добавляй этот фильтр руками повторно. `AsMongoCollection()` возвращает сырую коллекцию **без** фильтра soft-delete; если используешь его, применяй фильтр сам.
- Read-only пути могут читать с **secondary** (`database.AsSecondary()`). Никогда не читай свою же запись с secondary: из-за отставания репликации (replication lag) ты получишь устаревшие данные.
- Тяжелые агрегации живут в статическом query-классе (`internal static class XQuery` с методом `Run`), а не прямо в коде репозитория на 3 000 строк. Собирай первый `$match` из типизированного, отрендеренного фильтра, чтобы Guid-ы сохраняли свое представление и использовался индекс.

---
## 6. Проектирование индексов

**Концепция.** Индекс — это отсортированная структура (B-дерево) по одному или нескольким полям. Без подходящего
индекса Mongo сканирует всю коллекцию (`COLLSCAN`). Если индексов слишком много, каждая запись обновляет их все,
а память забивается страницами индексов. Создавай индексы для **запросов**, а не для полей.

### Составные индексы и правило ESR

Составной индекс `{ a: 1, b: 1, c: 1 }` обслуживает запросы по *префиксам* `a`, `a,b`, `a,b,c`. Сортируй
поля по **правилу ESR**:

1. Сначала поля точного совпадения (**E**quality) (`accountId = X`, `state = Sleep`),
2. затем поля сортировки (**S**ort) (`ORDER BY upTime`),
3. и в конце поля диапазона (**R**ange) (`createdAt > T`, `$in` по множеству значений часто ведет себя как диапазон для сортировки).

```csharp
// Запрос: задачи в одном state, отсортированные по upTime, upTime <= now
// filter: { state: 0, upTime: { $lte: now } }   sort: { upTime: 1 }
// Индекс: точное совпадение (state) затем сортировка/диапазон (upTime) -> IDX_State_UpTime
Builders<MyTask>.IndexKeys.Ascending(x => x.State).Ascending(x => x.UpTime);
```

Почему именно такой порядок: точное совпадение (equality) сужает поиск до одного непрерывного участка B-дерева; внутри него записи уже
отсортированы по полю сортировки, поэтому in-memory сортировка не нужна; затем диапазон (range) отсекает нужную часть этого отсортированного списка. Если поставить
range перед sort, Mongo придется выполнять сортировку в памяти (стадия `SORT`, с ограниченной памятью).

*Покрывающий запрос* (covered query) читает только те поля, которые есть в индексе, поэтому Mongo вообще не загружает документы. PTS
имеет явно «покрывающие» индексы для запросов статистики, с комментариями, указывающими, какой запрос они
обслуживают:

```csharp
// NOTE: покрывающий индекс для GetScopesStatisticByStatus
_collection.SafeCreateIndex(
    Builders<Scope>.IndexKeys.Ascending(a => a.ProjectTaskId).Ascending(a => a.Status).Ascending(a => a.IsDeleted),
    new CreateIndexOptions<Scope>
    {
        Name = "IX_TaskId_Status_NonDeleted",
        PartialFilterExpression = Builders<Scope>.Filter.Where(s => s.IsDeleted == false),
    });
```

**Совет.** Всегда оставляй комментарий с названием запроса, который обслуживает индекс. Неиспользуемые индексы обходятся дорого,
а без комментария никто не рискнет их удалить.

### Частичные индексы

Частичный индекс содержит только те документы, которые попадают под фильтр. Он маленький и дешевый в поддержке.

```csharp
// Индекс для отправки из Outbox: в покое очередь пуста, поэтому индекс ничего не содержит
await _collection.EnsureIndexAsync(
    Builders<BsonDocument>.IndexKeys.Ascending("mqEvents.rev"),
    new CreateIndexOptions<BsonDocument>
    {
        Name = "IX_events",
        Background = true,
        PartialFilterExpression = Builders<BsonDocument>.Filter.Exists("mqEvents.rev", true),
    });
```

Хитрый пример из PTS: частичный индекс по флагу «грязно» `progressDirty: true` включает `_id` вторым ключом. Почему? «Каждый ключ в частичном индексе по одиночному флагу со значением true идентичен, поэтому
у процесса очистки (sweep) нет порядка для постраничного обхода». Поле `_id` дает стабильный порядок для пагинации.

**Запрос должен соответствовать частичному фильтру.** Mongo использует частичный индекс, только если фильтр твоего запроса
подразумевает фильтр индекса. Запрос без `isDeleted: false` не сможет использовать индекс, который является частичным по
`isDeleted: false`.

### Уникальные индексы и scope тенанта

Уникальный индекс обеспечивает уникальность на уровне базы данных, которую ни одна проверка в приложении не может надежно гарантировать при
concurrency.

- **Ограничивай уникальность рамками тенанта (Scope uniqueness by tenant)** (review-architecture A27). Уникальный индекс только по полю `name` означает, что два
  клиента не смогут создать rate с названием "Standard". Используй `(accountId, name)`:

  ```csharp
  // smartcat/Features/Cat/Core.Cat.Module/NetRates/ClientNetRatesRepository.cs
  _collection.SafeCreateIndex(warmUpOperationInitializer,
      Builders<ClientNetRate>.IndexKeys.Ascending(r => r.AccountId).Ascending(r => r.Name),
      IndexOptions.SetName("IX_AccountId_Name").SetUnique(true));
  ```

- **Комбинируй с soft delete через частичный фильтр.** PTS разрешает один *живой* scope на
  (задачу, документ): уникальный индекс, частичный по `isDeleted == false`, чтобы удаленные строки не блокировали создание новых.

  ```csharp
  new CreateIndexOptions<Scope>
  {
      Name = "IX_TaskId_DocumentId_NonDeleted",
      Unique = true,
      PartialFilterExpression = Builders<Scope>.Filter.Where(s => s.IsDeleted == false),
  }
  ```

- **Никаких TOCTOU pre-checks** (review-architecture A28). TOCTOU = time of check to time of use.

  ```csharp
  // BAD: оба запроса проходят проверку, затем один insert всё равно падает (или оба проходят, если индекса нет)
  if (await _repository.ExistsAsync(accountId, name)) throw new DuplicateNameException(name);
  await _repository.InsertAsync(rate);

  // GOOD: полагаемся на уникальный индекс и мапим ошибку в доменную
  try
  {
      await _collection.InsertOneAsync(rate, cancellationToken: ct);
  }
  catch (MongoWriteException ex) when (ex.WriteError.Category == ServerErrorCategory.DuplicateKey)
  {
      throw new DuplicateNameException(rate.Name);
  }
  ```

- **Новый уникальный индекс на поле, которое сейчас заполняется (backfill)** (A26): добавляй его с частичным фильтром, который
  исключает `null`, пока backfill не завершится, а затем удали фильтр в следующей миграции. Иначе
  все еще не заполненные документы столкнутся из-за `null`.

### TTL-индексы

TTL-индекс (time to live) автоматически удаляет документы по истечении времени, основываясь на поле `DateTime`
field. Фоновый thread запускается примерно раз в минуту, поэтому удаление происходит не мгновенно.

```csharp
// smartcat/Features/Cat/Core.Contract/DocumentProcessing/FullAutotranslatedLogsRepository.cs
_collection.SafeCreateIndex(warmUpOperationInitializer,
    Builders<FullAutotranslatedLogEntry>.IndexKeys.Ascending(e => e.StartTime),
    new CreateIndexOptions<FullAutotranslatedLogEntry> { Name = "IX_TTL", ExpireAfter = TimeSpan.FromDays(30) });
```

Здесь применимы правила review-architecture A38 и A39: дай продолжительности имя (константа или конфиг, а не магическое
число) и задокументируй контракт очистки прямо у поля: кто его пишет, кто полагается на эту очистку,
какова максимальная задержка (worst-case staleness) и что произойдет при падении (crash).

### Именование индексов

**В Smartcat**:

| Тип | Префикс | Пример |
|---|---|---|
| Уникальный | `UDX_` | `UDX_AccountId_Name` |
| Неуникальный | `IDX_` | `IDX_State_UpTime` |

**Оставляй существующие имена `IX_`.** Многие старые индексы используют `IX_`. Переименование индекса означает его удаление и
перестроение (rebuild): это долгая операция на большой коллекции, а для уникального индекса — это еще и окно, в котором
уникальность не гарантируется. Имя — это косметика, а rebuild — нет.

**Частая ошибка.** Добавлять индекс «на всякий случай» для каждого поля, по которому ты фильтруешь. Каждый индекс стоит
write latency, места на диске и RAM. Используй `explain()` на реальном запросе и проверяй `IXSCAN` против
`COLLSCAN`, а также in-memory `SORT`.

---
## 7. Паттерн индекса в двух местах

**Концепция.** **В Smartcat** индекс объявляется в **двух местах**:

1. **В миграции** с помощью `EnsureIndexAsync`: создает индекс в существующих, заполненных базах данных (production, staging). Идемпотентно: если индекс уже существует, ничего не делает.
2. **В конструкторе репозитория** с помощью `SafeCreateIndex`: создает индекс в свежих, пустых базах данных (локальная разработка, тесты, новое окружение). Он **бросает исключение на непустой коллекции** ("Can't create index because collection is not empty. You should write proper migration script.").

```csharp
// 1. Миграция (BeforeRelease) - существующие окружения
internal sealed class AddStateUpTimeIndex : BaseMigration
{
    private readonly IMongoCollection<BsonDocument> _collection;

    public AddStateUpTimeIndex([DefaultStorage] IMongoDatabase database, IServiceProvider serviceProvider)
        : base(serviceProvider)
        => _collection = database.GetCollection<BsonDocument>("AsyncTasks.MyFeature");

    public override async Task Run()
    {
        await _collection.EnsureIndexAsync(
            Builders<BsonDocument>.IndexKeys.Ascending("state").Ascending("upTime"),
            new CreateIndexOptions { Name = "IDX_State_UpTime", Background = true });
    }
}

// 2. Конструктор репозитория - свежие окружения
public MyTaskRepository([DefaultStorage] IMongoDatabase database, IWarmUpOperationInitializer warmUp)
{
    _collection = database.GetCollection<MyTask>("AsyncTasks.MyFeature");
    _collection.SafeCreateIndex(warmUp,
        Builders<MyTask>.IndexKeys.Ascending(x => x.State).Ascending(x => x.UpTime),
        IndexOptions.SetName("IDX_State_UpTime"));
}
```

| Объявлено только в... | Что ломается |
|---|---|
| Репозитории | deploy на production: `SafeCreateIndex` бросает исключение на заполненной коллекции |
| Миграции | Новые окружения и тесты: в них нет индекса (свежие сетапы не прогоняют все старые миграции) |
| Обоих местах, с разными ключами или именами | Окружения разъезжаются: на prod и локально будут разные индексы под одним именем |

**Почему два места, а не один умный метод?** Построение индекса на большой, живой коллекции — это операция, которую нужно *планировать*: в фазе миграции, с учетом репликации, до того, как этот код начнет его использовать. Если создавать его неявно в конструкторе при старте на production, это заблокирует или перегрузит primary-узлы в самый неподходящий момент (во время deploy). Исключение из `SafeCreateIndex` — это защита, которая заставляет тебя написать миграцию.

В монолите `SafeCreateIndex` принимает `IWarmUpOperationInitializer`: создание индекса является частью фазы прогрева (warm-up) при старте. Локально задай `warmUpOperationInitializer.delayEnabled` в значение `"false"` в `override.dev.json` (из заметок по настройке монолита).

### Правила владения: текст ревью и канон

Навыки для миграций, правила платформы монолита и документация PTS говорят одно и то же: **каждый индекс живет в обоих местах**, с одинаковыми ключами и одинаковым именем. review-architecture A25 (MAJOR) ругается на индекс в миграции без записи `SafeCreateIndex` ("fresh-env breaker").

review-architecture A24 (MINOR) сформулировано как "warmup repo XOR migration, не оба сразу". Если читать буквально, это противоречит A25 и канону. Безопасное прочтение: A24 говорит про **одно логическое определение**. Не создавай *разные* версии одного и того же индекса в двух местах, и не добавляй второе, дублирующее определение в другую миграцию. Когда встречаешь это противоречие на ревью, следуй канону (оба места, идентичное определение) и так и напиши в ответе.

**Тесты (review-tests-backend T15, MINOR).** У нового индекса должен быть тест на каждый сценарий: сценарий чистого окружения (репозиторий создает его на пустой коллекции) и сценарий обновления (миграция создает его на заполненной коллекции). Обычно это один интеграционный тест с ephemeral-Mongo на каждый сценарий.
## 8. Миграции: Before/After release и двухфазный deploy

### Жизненный цикл

```mermaid
flowchart LR
    IB[InitBeforeRelease<br/>идемпотентно] --> B[BeforeRelease<br/>трекается, выполняется один раз]
    B --> D[Deploy кода<br/>rolling update]
    D --> IA[InitAfterRelease<br/>идемпотентно]
    IA --> A[AfterRelease<br/>трекается, выполняется один раз]
```

| Фаза | Для чего нужна | Пример |
|---|---|---|
| `InitBeforeRelease` | Идемпотентная подготовка, можно перезапускать | Создание коллекций, заливка начальных данных (seed) |
| `BeforeRelease` | Подготовка схемы **до** запуска нового кода | Создание индексов, добавление полей, нужных новому коду |
| `InitAfterRelease` | Идемпотентная пост-настройка | Проверка целостности |
| `AfterRelease` | Изменение данных **после** отключения старого кода | Backfill, очистка, удаление старых коллекций |

Фазы `Init*` трекаются через upsert (их можно перезапускать). `Before`/`After` трекаются через insert (выполняются один раз).

**Ключевой факт: во время rolling update старый и новый код работают одновременно с одной и той же базой данных.** BeforeRelease выполняется, когда работает только старый код, поэтому её изменения должны быть безопасны для старого кода. AfterRelease выполняется, когда работает только новый код, поэтому в ней можно удалять то, что было нужно старому коду.

Реальный пример из PTS, показывающий логику "After":

```csharp
/// <summary>
/// Удаляет коллекцию завершённой одноразовой миграции ... её процессор удалён, поэтому ничто
/// больше не читает эту коллекцию. Выполняется после релиза, так как под предыдущего релиза
/// мог бы снова создать таску этой миграции
/// </summary>
internal sealed class DropSwitchDriveDocumentTasksToRocketTasks : BaseMigration
{
    public override async Task Run() => await _database.DropCollectionAsync(_collectionName);
}
```

Если бы это выполнилось *до* релиза (before), старый под, который всё ещё работает, пересоздал бы эту коллекцию.

### Регистрация паков (Pack)

Миграции группируются в паки, по одному на период (`Migrations/Migration-YYYY-N/`), с папками `Before/` и `After/` и файлом `Pack.cs`. Незарегистрированная миграция никогда не выполнится:

```csharp
// project-tasks-service/src/Migrations/Migration-2026-1/Pack.cs
internal sealed class Pack : MigrationPack
{
    public Pack(IServiceProvider serviceProvider) : base(serviceProvider)
    {
        BeforeRelease.Add<CreateAssignmentTemplateOutboxIndex>();

        AfterRelease.Add<DropSwitchDriveDocumentTasksToRocketTasks>();
    }
}
```

Миграции могут быть ограничены скоупом: `.Add<AddFairnessHashMigration>("fairness")` выполнится только с `dotnet run before fairness`. CLI мигратора поддерживает `before`, `after`, `all`, `List`. **В Smartcat** монолит хранит миграции **централизованно** в `smartcat/Migrations/` (а не по фичам) и запускает их через глагол `migrate` того же бинарника; PTS запускает `dotnet run --project src/Service -- migrate all`. `Migration-Cleanup` в PTS **удаляет и сбрасывает** базу данных: это нужно только для первого локального запуска.

### Expand / contract (двухфазный deploy)

**Концепция.** Чтобы изменить схему с zero downtime, разбей изменение на шаги, каждый из которых совместим с кодом до и после него:

1. **Expand**: добавь новую сущность (поле, индекс, коллекцию) так, чтобы старый код это переварил.
2. **Migrate**: пиши в обоих форматах, сделай backfill старых данных.
3. **Switch**: читай в новом формате.
4. **Contract**: удали старый формат в одном из следующих релизов.

Пример с fairness из скилла по миграциям:

```csharp
// Релиз 1.2.0 - подготовка
// BeforeRelease: создаём индекс, который нужен новому запросу
await _collection.EnsureIndexAsync(
    Builders<BsonDocument>.IndexKeys.Ascending("state").Ascending("fairnessHash").Ascending("upTime"),
    new CreateIndexOptions { Name = "IDX_State_FairnessHash_UpTime" });

// Код: начинаем писать поле, но пока его не используем
protected override bool UseFairOrder => false;
task.SetCompoundFairnessHash(new[] { task.AccountId });

// Релиз 1.3.0 - включение (теперь у каждой таски есть этот хэш)
protected override bool UseFairOrder => true;
```

### Скрытая ловушка: неизвестные поля ломают старые поды

**В Smartcat** многие доменные модели **не** игнорируют неизвестные BSON-элементы. Комментарий в PTS объясняет последствия: "rolling update запускает предыдущий билд с той же самой базой данных, поэтому под, запущенный до появления этих полей, не сможет десериализовать scope, в который их записал более новый под". Так что "просто добавить поле" не всегда безопасно:

- Релиз N должен уметь *читать* это поле (или игнорировать лишние элементы) **до** того, как какой-либо релиз начнёт его писать.
- Либо закрой первую запись за чем-то, что произойдёт после выката (PTS закрывает это фичефлагом на workspace: "первая запись происходит, когда workspace активируется, а это точно произойдёт после выката").

### Правила Additive-only (только добавление)

**В Smartcat** (правила платформы): изменения в Mongo вносятся **только на добавление (additive only)**:

- Новые поля должны быть nullable или с `[BsonIgnoreIfDefault]`; опциональному полю со значением по умолчанию миграция не нужна (старые документы прочитаются как `default`).
- Никогда не переименовывай, не меняй тип и не переиспользуй поле за один шаг. Переименование — это expand/contract: добавь новое поле, пиши в оба, сделай backfill, переключи чтение, удали старое поле позже.
- Чтение должно переваривать документы в старом формате (review-tests-backend T13: тестируй путь чтения на **немигрированном** сыром BSON).

**Частая ошибка.** Запихнуть backfill в BeforeRelease, "чтобы данные были готовы". Старый код всё ещё работает и всё ещё пишет документы в старом формате после того, как твой backfill завершился. Делай backfill в AfterRelease, когда пишет только новый код, и сделай так, чтобы новый код писал в новом формате с первого же дня.
## 9. Миграции данных: батчами, с троттлингом, наблюдаемые

**Концепция.** Миграция данных затрагивает множество документов в рабочей базе данных. Она не должна перегружать primary, должна поддерживать перезапуск и показывать прогресс.

Хороший реальный пример из монолита:

```csharp
// smartcat/Migrations/Migration-2024-1/After/BackfillGlossaryTypeForDefaultGlossaries.cs
public class BackfillGlossaryTypeForDefaultGlossaries : BaseMigration
{
    private const string _collectionName = "LingvoPro.Glossaries";
    private readonly IMongoCollection<BsonDocument> _collection;

    public BackfillGlossaryTypeForDefaultGlossaries([DefaultStorage] IMongoDatabase database,
        IServiceProvider serviceProvider) : base(serviceProvider)
        => _collection = database.GetCollection<BsonDocument>(_collectionName);

    public override async Task Run()
    {
        var filter = Builders<BsonDocument>.Filter.Eq("isDefault", true)
                   & Builders<BsonDocument>.Filter.Not(Builders<BsonDocument>.Filter.Exists("glossaryType"));

        var count = await _collection.CountDocumentsAsync(filter);
        var progressReporter = new ProgressReporter(count, DateTime.UtcNow, _collectionName);

        var cursor = await _collection
            .Find(filter, new FindOptions { BatchSize = 100 })
            .Project(Builders<BsonDocument>.Projection.Include("_id"))
            .ToCursorAsync();

        while (await cursor.MoveNextAsync())
        {
            var ids = cursor.Current.Select(d => d["_id"]).ToArray();
            if (ids.Length == 0)
                continue;

            await _collection.UpdateManyAsync(
                Builders<BsonDocument>.Filter.In("_id", ids),
                Builders<BsonDocument>.Update.Set("glossaryType", 0));

            progressReporter.IncreaseProcessedCount(ids.Length);
            await Throtle();
        }
    }
}
```

Что делает его хорошим:

| Фича | Почему |
|---|---|
| Фильтр выбирает только **немигрированные** документы (`Exists("glossaryType") == false`) | Перезапуск после падения продолжает с того места, где остановился: идемпотентность |
| Курсор с `BatchSize = 100` | Ограниченное потребление памяти; никаких `ToList()` для всей коллекции |
| Проекция только на `_id` | Меньший объем передачи по сети |
| Один `UpdateManyAsync` на батч через `$in` | Один round trip на 100 документов, а не на каждый документ |
| `ProgressReporter` | Пишет в лог "processed X out of Y (Z%), ETA ...", чтобы дежурные видели, что процесс жив |
| `await Throtle()` на каждый батч | Дает базе подышать; имя метода пишется именно так в API платформы |

**Частые ошибки** (из скилла по миграциям): нет `Throtle()` (перегрузка базы), нет репорта прогресса (дежурные не могут отличить медленную миграцию от зависшей), нет `[BsonIgnoreExtraElements]` на типизированных моделях миграции (десериализация падает на полях, которые ты не объявил).

### Много индексов в одной миграции: replication guard

Создание индексов один за другим в replica set может выжрать CPU реплик на 100%. Оборачивай последовательные создания индексов в `MongoIndexReplicationGuard`:

```csharp
public override async Task Run()
{
    await using var guard = new MongoIndexReplicationGuard(replicaCount: 3);

    await _collection.EnsureIndexAsync(
        Builders<BsonDocument>.IndexKeys.Ascending("field1"), new CreateIndexOptions { Name = "IDX_Field1" });
    await _collection.EnsureIndexAsync(
        Builders<BsonDocument>.IndexKeys.Ascending("field2"), new CreateIndexOptions { Name = "IDX_Field2" });
}
```

Используй `Background = true` для индексов на больших коллекциях. Удаляй через `Indexes.DropOneIfExistsAsync`, чтобы перезапуск не бросал исключений.

### BSON-модели внутри миграций: никогда не переиспользуй доменные модели

Используй `BsonDocument` или **минимальную приватную модель**, объявленную прямо внутри миграции и помеченную `[BsonIgnoreExtraElements]`:

```csharp
[BsonIgnoreExtraElements]
private sealed class GlossaryRow
{
    [BsonId] public ObjectId Id { get; set; }
    [BsonElement("isDefault")] public bool IsDefault { get; set; }
    [BsonElement("glossaryType"), BsonIgnoreIfNull] public int? GlossaryType { get; set; }
}
```

Почему нельзя брать доменную модель:

1. **Миграция описывает данные в конкретный момент времени.** Доменная модель постоянно меняется. Когда кто-то переименует свойство в следующем году, старая миграция на основе доменной модели скомпилируется в *другой* запрос или сломается, когда свежее окружение запустит её в следующий раз.
2. **Доменные модели насаждают сегодняшние правила.** Конструкторы, поля `[BsonRequired]` и инварианты закладываются на новую структуру. Документы, которые ты мигрируешь, по определению имеют старую форму, поэтому десериализация упадет или тихо подставит дефолты.
3. **Coupling.** Проект миграций будет ссылаться на внутренности фичи, что ломает границы модуля (глава 06, правило 2).
4. **Лишние элементы.** Доменные модели часто не игнорируют неизвестные поля; миграция, которая читает целые документы через них, упадет на любом поле, о котором модель не знает.

---
## 10. Тестирование кода Mongo

**Концепция.** Фейки (fakes) отлично подходят для бизнес-логики, но фильтры, апдейты, индексы и сериализаторы можно проверить только на настоящей Mongo. В Smartcat используются эфемерные базы данных, а не общие.

В Smartcat:

- **Монолит:** `MongoTest` / `LegacyBaseTest` (`smartcat/Core/Tests.Common/`) запускают собственный эфемерный **replica-set** `mongod`, без использования Docker. При первом запуске скачиваются бинарники (тихая пауза на несколько минут). Тег `[Category("DockerBasedTests")]` на многих тестах — это легаси-название; Docker им не нужен. Медленные и объемные тесты Mongo помечаются как `[Explicit]`.
- **PTS:** интеграционные тесты (`[Category("Integration")]`, `BaseDockerMongoFixtureTest`) запускают replica-set Mongo через Testcontainers. Задай `SC_TESTS_MONGO_CONNSTR`, чтобы переиспользовать существующий replica-set (CI так и делает); `scripts/run-tests.ps1` поднимает одну общую Mongo для всех фикстур.
- **Регистрируй сериализаторы** в фикстуре, иначе фильтры по Guid и типизированным ID втихую ничего не найдут.

```csharp
public sealed class ClientNetRatesRepositoryTests : MongoTest
{
    [Test]
    public async Task Should_reject_duplicate_name_when_same_account()
    {
        // Arrange
        var repository = new ClientNetRatesRepository(MongoDatabase, new ImmediateWarmUp());
        var accountId = Guid.NewGuid();
        await repository.Add(NewRate(accountId, "Standard"));

        // Act
        Func<Task> act = () => repository.Add(NewRate(accountId, "Standard"));

        // Assert
        Assert.That(act, Throws.InstanceOf<MongoWriteException>());
    }
}
```

(`ImmediateWarmUp` и `NewRate` — это тестовые хелперы; используй те, что есть в твоем тестовом проекте.) Этот тест доказывает, что уникальный индекс существует и работает в рамках тенанта, чего не сможет доказать ни один mock. Глава 10 (Юнит- и интеграционное тестирование) рассказывает о структуре AAA и правилах именования.

**Что проверяет review-tests-backend:**

| Правило | Строгость | Что тестировать |
|---|---|---|
| T2 | MAJOR | Изменение схемы или новая миграция покрыты тестом с эфемерной Mongo: вставь документ в **старом формате**, прочитай его новым кодом, обнови и проверь новое поле |
| T4 | MINOR | Фильтры по nullable-полям покрывают значения **null, отсутствие поля (missing) и ноль** (вставь сырой BSON, чтобы сэмулировать "missing") |
| T13 | MAJOR | Фолбэк для чтения легаси-данных протестирован на **немигрированном** сыром BSON |
| T14 | MAJOR | Фикс обновления состояния протестирован двойной обработкой одних и тех же входных данных (идемпотентность) |
| T15 | MINOR | Новый индекс протестирован как для пути с чистым окружением (репозиторий), так и для пути обновления (миграция) |

```csharp
[Test]
public async Task Should_read_old_shape_document_when_glossary_type_missing()
{
    // Arrange: raw BSON in the OLD shape, exactly as production has it
    var raw = MongoDatabase.GetCollection<BsonDocument>("LingvoPro.Glossaries");
    await raw.InsertOneAsync(new BsonDocument { { "_id", ObjectId.GenerateNewId() }, { "isDefault", true } });

    // Act
    var glossaries = await _repository.GetDefaults();

    // Assert
    Assert.That(glossaries.Single().GlossaryType, Is.EqualTo(GlossaryType.Default));
}
```

**Совет.** Вставляй тестовые данные как сырой `BsonDocument`, когда тестируешь обратную совместимость. Если делать вставку через новую модель, ты дважды протестируешь новый формат и ни разу — старый.

---

## В Smartcat: краткий справочник

| Тема | Правило | Где искать |
|---|---|---|
| Модель | `required` + `init`, `[BsonElement("camelCase")]`, enums как строки, раздельные модели для БД и API | скилл codestyle |
| Guid | BinData subtype 3 (CSUUID); только типизированные фильтры | `smartcat/.claude/rules/mongo.md` |
| Soft delete | `CollectionWithDeletableFlag<T>`; `AsMongoCollection()` сбрасывает фильтр | репозитории монолита |
| outbox | События через `PushEach`; частичный индекс по `mqEvents.rev` | глава 07 |
| OCC | `ChangeStamp` + `UpdateWithOcc` + `ConcurrencyHelper.RetryAsync` | `project-tasks-service/src/Common/Concurrency/` |
| Имена индексов | `IDX_` / `UDX_`; оставляй существующие `IX_` | скилл codestyle |
| Размещение индексов | Миграция (`EnsureIndexAsync`) **и** репозиторий (`SafeCreateIndex`) | скиллы миграций |
| Фазы | Индекс -> BeforeRelease; бэкфилл/очистка -> AfterRelease | скиллы миграций |
| Пакеты | `Migration-YYYY-N/Pack.cs`, `Before/`, `After/` | `smartcat/Migrations/`, `project-tasks-service/src/Migrations/` |
| Миграция данных | Батчи через курсор, `UpdateManyAsync`, `ProgressReporter`, `Throtle()`, приватные модели `[BsonIgnoreExtraElements]` | скиллы миграций |
| Тесты | Эфемерная replica-set Mongo; регистрируй сериализаторы | `smartcat/Core/Tests.Common/MongoTest.cs` |

---
## Уголок собеседований

### Если собеседуют тебя

**1. Embed или reference: как ты решаешь?**
Хороший ответ включает:
- Сначала паттерны чтения и записи; используй embed для того, что читается и меняется вместе и имеет ограниченный размер.
- Используй reference для того, что бесконтрольно растёт или переиспользуется.
- Атомарность одного документа как инструмент проектирования; лимит в 16 МБ.

**2. Что такое lost update и как его предотвратить в Mongo?**
Хороший ответ включает:
- Состояние гонки (race condition) при read-modify-write.
- Атомарные операторы (`$inc`, `$set`, `$push`), `findOneAndUpdate`.
- OCC с полем версии, если логика должна выполняться в приложении; ограниченное количество retry.

**3. Объясни правило ESR на примере.**
Хороший ответ включает:
- Equality, затем Sort, затем Range.
- Почему так: непрерывный диапазон в B-дереве, отсутствие in-memory сортировки.
- Проверка через `explain()`: этап `IXSCAN`, отсутствие этапа `SORT`.

**4. Когда ты используешь partial index?**
Хороший ответ включает:
- Разреженные данные или данные на основе состояний (флаги очередей, неудалённые записи).
- Уникальность среди "живых" записей при soft delete.
- Запрос должен неявно включать фильтр partial-индекса, чтобы он применился.

**5. Почему уникальный индекс часто должен включать tenant id?**
Хороший ответ включает:
- Уникальность — это бизнес-правило *в рамках одного tenant*.
- Глобальная уникальность создаёт утечки между клиентами и блокирует валидные данные.
- Ограничения на уровне БД надёжнее проверок в приложении (TOCTOU).

**6. Как добавить обязательное поле в коллекцию из 50 миллионов документов без даунтайма?**
Хороший ответ включает:
- Паттерн expand/contract через несколько релизов; сначала поле делается опциональным.
- Старые поды должны игнорировать это поле (rolling update).
- Идемпотентный backfill батчами с троттлингом и сохранением прогресса в миграции AfterRelease.
- Переключение чтения, затем поле делается обязательным; тесты на старом формате документов.

**7. В чём разница между миграциями BeforeRelease и AfterRelease?**
Хороший ответ включает:
- Before: старый код ещё работает; подготовка схемы, например, создание индексов; должно быть безопасно для старого кода.
- After: работает только новый код; backfill, очистка, удаление полей и таблиц.
- Фазы инициализации идемпотентны и могут перезапускаться.

**8. Почему в Smartcat индекс объявляется в двух местах?**
Хороший ответ включает:
- Миграция — для уже заполненных баз данных, репозиторий — для чистых.
- `SafeCreateIndex` намеренно бросает исключение на непустых коллекциях.
- Что сломается, если оставить только одно место; идентичные имена и ключи.

**9. Почему миграция не должна использовать доменную модель?**
Хороший ответ включает:
- Миграции заморожены во времени; доменные модели меняются.
- Данные в старом формате против новых инвариантов и обязательных полей.
- Зацепление (coupling) за внутренности модуля; минимальные модели с `[BsonIgnoreExtraElements]` или `BsonDocument`.

**10. Фильтр по Guid ничего не возвращает, хотя документ существует. Что ты проверишь?**
Хороший ответ включает:
- Представление Guid (subtype 3 против 4).
- Собранный вручную `BsonBinaryData` против типизированного билдера.
- Регистрацию сериализатора в тестах.

**11. Как правильно пагинировать большой список?**
Хороший ответ включает:
- Строгий порядок с уникальным полем для разрешения коллизий (tiebreaker).
- Keyset-пагинация вместо глубокого `Skip`.
- Индекс, который покрывает и фильтр, и сортировку.

**12. Когда ты используешь транзакцию в Mongo?**
Хороший ответ включает:
- Несколько документов должны измениться вместе, и архитектура не позволяет объединить их в один документ.
- Требуется replica set; высокая стоимость и поведение при прерывании (abort).
- События outbox пишутся в той же транзакции, что и изменение состояния.

### Если собеседуешь ты

**Что спросить.** Дай небольшую схему и запрос ("задачи аккаунта, по статусу, сначала новые дедлайны, по 50 на страницу") и попроси написать для него индекс. Затем спроси, как они доставят этот индекс на production и как добавят новое поле, которое нужно для запроса.

**Вопросы для погружения.**
- "Два пода обрабатывают одно и то же событие Kafka одновременно. Покажи, где твой update может потерять данные."
- "Твой backfill упал на 60%. Что произойдет, если запустить его снова?"
- "Старый и новый код работают вместе 20 минут во время deploy. Какие из твоих изменений небезопасны в этот промежуток?"
- "Тебе нужно переименовать поле, которое используют три сервиса. Проведи меня по шагам релизов."
- "Эта агрегация падает с ошибкой `BSONObj size is invalid`. Поможет ли тут `AllowDiskUse`?"

**Зелёные флаги.**
- Сначала думает в терминах *формы запроса* (query shapes), а уже потом про индексы.
- Упоминает окно rolling update без подсказок.
- По умолчанию использует атомарные операторы, а OCC — когда нужна логика.
- Делает миграции идемпотентными и наблюдаемыми.
- Тестирует совместимость на сыром BSON в старом формате.

**Красные флаги.**
- "Просто добавим индекс на каждое поле."
- Выполнение backfill одним `UpdateMany` по всей коллекции без троттлинга или загрузка всех документов через `ToList()`.
- Read-modify-write без какого-либо контроля конкурентного доступа.
- Переименование поля в один релиз.
- Использование `AllowDiskUse` как решение ошибки лимита в 16 МБ.

**Критерии оценки.**

| Уровень | Сигналы |
|---|---|
| Junior | Знает CRUD и что индексы ускоряют запросы. Использует ORM-подобный подход "загрузил, изменил, сохранил". |
| Senior | Проектирует составные индексы с помощью ESR; использует атомарные обновления и OCC; понимает уникальность в рамках tenant; пишет идемпотентные миграции батчами; знает разницу между Before и After. |
| Staff | Рассуждает об окне rolling-update и паттерне expand/contract в несколько релизов; планирует построение индексов на живых replica set; проектирует с учётом дрейфа данных (версии, фоновые зачистки); делает совместимость тестируемой (тесты на старом BSON); аргументированно взвешивает стоимость записи в индекс против выигрыша при чтении. |
## Упражнения

1. **Проектирование индекса.** Запрос: `{ accountId: A, status: "Active", deadline: { $lt: T } }`, сортировка по `createdAt` по убыванию, 50 на страницу. Спроектируй индекс, назови его и скажи, где он должен быть.

2. **Найди баг.**

   ```csharp
   public async Task AddTag(Guid taskId, string tag)
   {
       var task = await _collection.Find(t => t.Id == taskId).SingleAsync();
       if (!task.Tags.Contains(tag))
           task.Tags.Add(tag);
       await _collection.ReplaceOneAsync(t => t.Id == taskId, task);
   }
   ```

3. **План миграции.** Тебе нужно переименовать `vendorId` в `supplierId` в коллекции, которую читает твой сервис и в которую пишут два обработчика Kafka. Напиши план релиза.

4. **Уникальный индекс во время backfill'а.** Ты добавляешь `externalKey` (nullable) и хочешь, чтобы он был уникальным для каждого аккаунта после backfill'а. Какой индекс ты создашь сначала, а какой потом?

5. **Сделай ревью миграции.**

   ```csharp
   public override async Task Run()
   {
       var all = await _collection.Find(_ => true).ToListAsync();
       foreach (var doc in all)
           await _collection.UpdateOneAsync(d => d.Id == doc.Id,
               Builders<ProjectTask>.Update.Set(d => d.Priority, 1));
   }
   ```

6. **Проектирование тестов.** Напиши названия и шаг Arrange для двух тестов нового индекса `IDX_AccountId_Status` (создание с нуля и путь обновления).

<details>
<summary>Заметки к ответам</summary>

1. Сначала поля точного совпадения (`accountId`, `status`), затем сортировка (`createdAt` по убыванию), затем диапазон (`deadline`): `{ accountId: 1, status: 1, createdAt: -1, deadline: 1 }`. Добавь `_id`, если делаешь пагинацию по keyset с уникальным tiebreaker'ом. Имя: `IDX_AccountId_Status_CreatedAt_Deadline`. Объяви его в миграции BeforeRelease (`EnsureIndexAsync`, `Background = true`) **и** в конструкторе репозитория (`SafeCreateIndex`), добавив комментарий с названием запроса. Если `deadline` имеет высокую селективность, проверь через `explain()`, не будет ли дешевле использовать `{ accountId, status, deadline }` плюс сортировку небольшого результата в памяти; правило ESR — это значение по умолчанию, а не закон.

2. Состояние гонки read-modify-write: два параллельных вызова читают старый список тегов, и второй replace затирает первый тег. `ReplaceOne` также перезапишет любые другие поля, которые изменились в промежутке. Исправление: `UpdateOneAsync(t => t.Id == taskId, Builders<ProjectTask>.Update.AddToSet(t => t.Tags, tag))`. Если сущность генерирует события, используй метод обновления репозитория с `PushEach` для `mqEvents`.

3. Релиз 1: добавь `supplierId` (опционально); код пишет **оба** поля, читает `supplierId ?? vendorId`; все модели могут прочитать новое поле (сначала проверь толерантность к неизвестным элементам). AfterRelease первого релиза: backfill батчами с троттлингом, копирующий `vendorId` в `supplierId` там, где его нет; добавь индексы на `supplierId` в BeforeRelease, если они нужны для запросов. Релиз 2: читай только `supplierId`, перестань писать `vendorId`. Релиз 3: AfterRelease удаляет `vendorId` (и его индекс). Тесты вставляют сырой BSON только с `vendorId` и проверяют fallback-чтение. Если это поле читают другие сервисы, изменение контракта должно пройти и через их релизы тоже.

4. Сначала: уникальный `(accountId, externalKey)` с частичным фильтром — `externalKey` существует и не равен null (A26), чтобы документы без backfill'а не конфликтовали. После backfill'а: замени его финальным индексом (новое имя поможет избежать переопределения индекса под именем, которое MongoDB уже заняла) в более поздней миграции, и обнови `SafeCreateIndex` в репозитории.

5. Проблемы: загружает всю коллекцию в память (`ToListAsync`), один round trip на каждый документ, нет троттлинга, нет репортинга прогресса, не идемпотентно (нет фильтра "еще не мигрировано"), использует доменную модель `ProjectTask`. Исправление: фильтр `Exists("priority", false)`, курсор с `BatchSize`, проекция `_id`, `UpdateManyAsync` с `$in` на каждый батч, `ProgressReporter`, `await Throtle()`, `BsonDocument` или приватная модель с `[BsonIgnoreExtraElements]`. Запускай это в AfterRelease.

6. `Should_create_IDX_AccountId_Status_when_repository_starts_on_empty_collection` (Arrange: пустая эфемерная база данных, конструирование репозитория). `Should_create_IDX_AccountId_Status_when_migration_runs_on_populated_collection` (Arrange: сначала вставляем сырые BSON-документы, затем запускаем миграцию). Оба теста проверяют, что индекс существует, запрашивая список индексов и сверяя имя и ключи.

</details>

---

## Итоги

- Модели Smartcat: `required` + `init`, явный `[BsonElement("camelCase")]`, `[BsonRequired]`, `[BsonIgnoreIfDefault]` для опциональных полей, enums как строки, раздельные модели для БД и API.
- Значения Guid хранятся как BinData подтипа 3 (CSUUID). Фильтруй их с помощью типизированных билдеров; регистрируй сериализаторы в тестах.
- Встраивай (embed) то, что ограничено в размерах (bounded) и меняется вместе; ссылайся (reference) на то, что постоянно растет. Помни про лимит в 16 МБ для документов **и** для результатов `$group`. `AllowDiskUse` эту проблему не решает.
- Отдавай предпочтение атомарным операторам и `FindOneAndUpdate` вместо read-modify-write. Используй OCC с полем версии и ограниченным количеством retry, если логика должна выполняться в C#. События outbox: только `PushEach`, никогда не `Set`.
- Никаких N+1, никаких сканов без ограничений (unbounded scans); делай пагинацию с уникальным tiebreaker'ом; используй узкие проекции.
- Строй индексы для запросов по правилу ESR; осознанно используй частичные (partial), уникальные для тенанта (unique-with-tenant) и TTL-индексы. Называй новые индексы `IDX_` / `UDX_`; для существующих сохраняй имена `IX_`.
- Каждый индекс живет в **двух местах**: в миграции (`EnsureIndexAsync`) и в репозитории (`SafeCreateIndex`), с одинаковым именем и ключами.
- BeforeRelease = подготовка схемы, безопасная для старого кода; AfterRelease = backfill и очистка, когда работает только новый код. Меняй схемы через expand/contract; старые pod'ы могут не переварить неизвестные поля.
- Миграции данных: батчи через курсор, `UpdateManyAsync`, `ProgressReporter`, `Throtle()`, идемпотентные фильтры, приватные модели с `[BsonIgnoreExtraElements]`, никогда не доменные модели. Регистрируй их в `Pack.cs`.
- Тестируй на эфемерной MongoDB в режиме replica-set с сырыми BSON-документами старого формата (T2, T13, T15).

Колода Anki: anki/09-mongodb-and-migrations.txt
